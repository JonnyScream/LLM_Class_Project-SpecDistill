import argparse
import json
import os
import re
import torch
from tqdm import tqdm
from transformers import AutoModelForCausalLM, AutoTokenizer, BitsAndBytesConfig
from peft import PeftModel

LABELS = ["EXACT_MATCH", "PARTIAL_OR_NEGOTIABLE", "CONSTRAINT_VIOLATION", "IRRELEVANT"]

COT_SYSTEM_PROMPT = (
    "You are an expert C2C marketplace search evaluator. Analyze the buyer's request and the seller's listing "
    "across budget, unit conversions, negation, product identity, and logistics.\n"
    "First, write a very concise 1-to-2 sentence reasoning check (strictly under 40 words) starting with 'Rationale:'.\n"
    "Second, on a new line, output 'Label: <LABEL>' where <LABEL> is EXACTLY ONE of:\n"
    "- EXACT_MATCH: Satisfies ALL explicit and implicit buyer constraints.\n"
    "- PARTIAL_OR_NEGOTIABLE: Core item matches and zero hard constraints are violated, EXCEPT price is 10-15% over budget with flexibility ('OBO'/'negotiable') OR one secondary detail is omitted.\n"
    "- CONSTRAINT_VIOLATION: Same product category, but violates at least one hard buyer constraint.\n"
    "- IRRELEVANT: Accessory/part only, completely different product category, or a 'Wanted / ISO' post."
)


def parse_cot_output(raw_text: str):
    text = raw_text.strip()
    label = "UNKNOWN"
    m = re.search(r"Label\s*:\s*(EXACT_MATCH|PARTIAL_OR_NEGOTIABLE|CONSTRAINT_VIOLATION|IRRELEVANT)", text, re.IGNORECASE)
    if m:
        label = m.group(1).upper()
    else:
        upper = text.upper()
        for lbl in LABELS:
            if re.search(rf"\b{lbl}\b", upper):
                label = lbl
                break
    rationale = re.sub(r"Label\s*:.*$", "", text, flags=re.IGNORECASE | re.DOTALL).strip()
    rationale = re.sub(r"^Rationale\s*:\s*", "", rationale, flags=re.IGNORECASE).strip()
    return rationale, label


def run_cot_inference(model, tokenizer, items, batch_size=4, desc="CoT Eval"):
    results = []
    for i in tqdm(range(0, len(items), batch_size), desc=desc):
        batch = items[i : i + batch_size]
        prompts = []
        for item in batch:
            messages = [
                {"role": "system", "content": COT_SYSTEM_PROMPT},
                {
                    "role": "user",
                    "content": f"Buyer Request:\n{item['buyer_request']}\n\nSeller Listing:\n{item['c2c_listing']}\n\nRationale:",
                },
            ]
            prompts.append(tokenizer.apply_chat_template(messages, tokenize=False, add_generation_prompt=True))

        enc = tokenizer(prompts, return_tensors="pt", padding=True, truncation=True, max_length=512).to("cuda:0")
        with torch.inference_mode():
            out = model.generate(**enc, max_new_tokens=180, do_sample=False)

        for j in range(len(batch)):
            gen = tokenizer.decode(out[j][enc["input_ids"].shape[1] :], skip_special_tokens=True)
            rationale, label = parse_cot_output(gen)
            results.append({"rationale": rationale, "label": label, "raw": gen.strip()})
    return results


def main():
    parser = argparse.ArgumentParser(description="Compare Zero-Shot vs QLoRA CoT rationales across all 12 traps without truncation.")
    parser.add_argument("--wins_file", default="results/qualitative_wins_per_trap.json")
    parser.add_argument("--model_id", default="Qwen/Qwen2.5-7B-Instruct")
    parser.add_argument("--adapter_dir", default="models/specdistill-qwen2.5-7b-qlora/best_adapter")
    parser.add_argument("--output_file", default="results/model_rationales_comparison.json")
    parser.add_argument("--max_per_trap", type=int, default=6)
    parser.add_argument("--batch_size", type=int, default=4)
    args = parser.parse_args()

    if not os.path.exists(args.adapter_dir):
        args.adapter_dir = "models/specdistill-qwen2.5-7b-qlora"

    with open(args.wins_file, "r", encoding="utf-8") as f:
        data = json.load(f)

    selected_items = []
    for trap_entry in data.get("traps", []):
        trap_name = trap_entry["trap_type"]
        for ex in trap_entry.get("examples", [])[: args.max_per_trap]:
            item = dict(ex)
            item["trap_type"] = trap_name
            selected_items.append(item)

    print(f"Selected {len(selected_items)} win examples across all {len(data.get('traps', []))} traps (up to {args.max_per_trap}/trap).")

    bnb_config = BitsAndBytesConfig(
        load_in_4bit=True,
        bnb_4bit_quant_type="nf4",
        bnb_4bit_compute_dtype=torch.bfloat16,
        bnb_4bit_use_double_quant=True,
    )
    tokenizer = AutoTokenizer.from_pretrained(args.model_id)
    tokenizer.padding_side = "left"
    if tokenizer.pad_token is None:
        tokenizer.pad_token = tokenizer.eos_token

    print(f"Loading {args.model_id} strictly pinned to GPU 0...")
    base_model = AutoModelForCausalLM.from_pretrained(
        args.model_id,
        quantization_config=bnb_config,
        device_map={"": 0},
    )
    base_model.eval()

    zs_outputs = run_cot_inference(base_model, tokenizer, selected_items, batch_size=args.batch_size, desc="1/2 Zero-Shot CoT")

    print(f"Attaching QLoRA adapter from {args.adapter_dir} in-place on GPU 0...")
    peft_model = PeftModel.from_pretrained(base_model, args.adapter_dir)
    peft_model.eval()

    peft_outputs = run_cot_inference(peft_model, tokenizer, selected_items, batch_size=args.batch_size, desc="2/2 SpecDistill QLoRA CoT")

    grouped = {}
    cot_clean_wins = 0
    zs_unknowns = 0
    qlora_unknowns = 0
    for item, zs, pf in zip(selected_items, zs_outputs, peft_outputs):
        trap = item["trap_type"]
        grouped.setdefault(trap, [])
        if zs["label"] == "UNKNOWN":
            zs_unknowns += 1
        if pf["label"] == "UNKNOWN":
            qlora_unknowns += 1
        record = {
            "ood_row_index": item.get("ood_row_index"),
            "category": item.get("category"),
            "ground_truth": item.get("ground_truth"),
            "buyer_request": item.get("buyer_request"),
            "c2c_listing": item.get("c2c_listing"),
            "label_only_zero_shot_pred": item.get("zero_shot_pred"),
            "label_only_qlora_pred": item.get("qlora_pred"),
            "cot_zero_shot_pred": zs["label"],
            "cot_zero_shot_rationale": zs["rationale"],
            "cot_qlora_pred": pf["label"],
            "cot_qlora_rationale": pf["rationale"],
        }
        grouped[trap].append(record)
        if pf["label"] == item.get("ground_truth") and zs["label"] != item.get("ground_truth"):
            cot_clean_wins += 1

    os.makedirs(os.path.dirname(args.output_file), exist_ok=True)
    summary = {
        "total_evaluated_examples": len(selected_items),
        "cot_strict_wins_zs_wrong_qlora_right": cot_clean_wins,
        "cot_zero_shot_unknowns": zs_unknowns,
        "cot_qlora_unknowns": qlora_unknowns,
        "by_trap": grouped,
    }
    with open(args.output_file, "w", encoding="utf-8") as f:
        json.dump(summary, f, indent=2, ensure_ascii=False)

    print(f"\nSaved CoT comparison for {len(selected_items)} examples across all 12 traps to {args.output_file}")
    print(f"UNKNOWN Counts -> Zero-Shot CoT: {zs_unknowns}/{len(selected_items)} | QLoRA CoT: {qlora_unknowns}/{len(selected_items)}")
    print(f"Strict CoT Wins (Zero-Shot CoT failed -> QLoRA CoT succeeded): {cot_clean_wins}/{len(selected_items)}")


if __name__ == "__main__":
    main()
