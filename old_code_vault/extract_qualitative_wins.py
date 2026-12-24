import argparse
import gc
import json
import os
import re
from collections import defaultdict

import torch
from peft import PeftModel
from tqdm import tqdm
from transformers import AutoModelForCausalLM, AutoTokenizer, BitsAndBytesConfig

LABELS = [
    "EXACT_MATCH",
    "PARTIAL_OR_NEGOTIABLE",
    "CONSTRAINT_VIOLATION",
    "IRRELEVANT",
]

SYS_PROMPT = (
    "You are an expert C2C marketplace search evaluator. Classify the match between "
    "the buyer's request and the seller's listing into EXACTLY ONE of these 4 labels:\n"
    "- EXACT_MATCH: Satisfies ALL explicit and implicit buyer constraints (budget, units, negation, specs, logistics).\n"
    "- PARTIAL_OR_NEGOTIABLE: Core item matches and zero hard constraints are violated, EXCEPT price is 10-15% over budget with flexibility ('OBO'/'negotiable') OR one secondary detail is omitted.\n"
    "- CONSTRAINT_VIOLATION: Same product category, but violates at least one hard buyer constraint (size/unit overflow, hidden defect, incompatible model/voltage, or dealbreaker logistics).\n"
    "- IRRELEVANT: Accessory/part only, completely different product category, or a 'Wanted / ISO' post.\n"
    "Output ONLY the exact label name and nothing else."
)


def parse_label(raw_text: str) -> str:
    cleaned = raw_text.strip().upper()
    for lbl in LABELS:
        if re.search(rf"\b{lbl}\b", cleaned):
            return lbl
    first_line = raw_text.strip().splitlines()[0][:40] if raw_text.strip() else "EMPTY"
    return f"UNKNOWN ({first_line})"


def load_base_model(model_id: str):
    print(f"Loading base model {model_id} pinned strictly to GPU 0 (4-bit NF4)...")
    bnb_config = BitsAndBytesConfig(
        load_in_4bit=True,
        bnb_4bit_quant_type="nf4",
        bnb_4bit_compute_dtype=torch.bfloat16,
        bnb_4bit_use_double_quant=True,
    )
    tokenizer = AutoTokenizer.from_pretrained(model_id)
    tokenizer.padding_side = "left"
    if tokenizer.pad_token is None:
        tokenizer.pad_token = tokenizer.eos_token

    model = AutoModelForCausalLM.from_pretrained(
        model_id,
        quantization_config=bnb_config,
        device_map={"": 0},
    )
    model.eval()
    return model, tokenizer


def run_predictions(model, tokenizer, samples, batch_size: int, desc: str):
    preds = []
    raw_outputs = []
    for i in tqdm(range(0, len(samples), batch_size), desc=desc):
        batch = samples[i : i + batch_size]
        prompts = []
        for r in batch:
            messages = [
                {"role": "system", "content": SYS_PROMPT},
                {
                    "role": "user",
                    "content": (
                        f"Buyer Request:\n{r['buyer_request']}\n\n"
                        f"Seller Listing:\n{r['c2c_listing']}\n\n"
                        "Classification:"
                    ),
                },
            ]
            prompts.append(
                tokenizer.apply_chat_template(
                    messages, tokenize=False, add_generation_prompt=True
                )
            )

        inputs = tokenizer(
            prompts,
            return_tensors="pt",
            padding=True,
            truncation=True,
            max_length=512,
        ).to("cuda:0")

        with torch.inference_mode():
            outputs = model.generate(
                **inputs,
                max_new_tokens=30,
                do_sample=False,
                pad_token_id=tokenizer.pad_token_id,
            )

        prompt_len = inputs["input_ids"].shape[1]
        for j in range(len(batch)):
            gen_text = tokenizer.decode(
                outputs[j][prompt_len:], skip_special_tokens=True
            ).strip()
            raw_outputs.append(gen_text)
            preds.append(parse_label(gen_text))

    return preds, raw_outputs


def main():
    parser = argparse.ArgumentParser(
        description="Extract qualitative Zero-Shot failure vs. QLoRA win examples across all 12 traps."
    )
    parser.add_argument("--model_id", type=str, default="Qwen/Qwen2.5-7B-Instruct")
    parser.add_argument(
        "--adapter_dir",
        type=str,
        default="models/specdistill-qwen2.5-7b-qlora/best_adapter",
    )
    parser.add_argument("--test_file", type=str, default="data/test_ood.jsonl")
    parser.add_argument(
        "--out_file", type=str, default="results/qualitative_wins_per_trap.json"
    )
    parser.add_argument("--batch_size", type=int, default=4)
    parser.add_argument("--max_per_trap", type=int, default=10)
    args = parser.parse_args()

    adapter_path = args.adapter_dir
    if not os.path.exists(adapter_path):
        fallback = "models/specdistill-qwen2.5-7b-qlora"
        if os.path.exists(fallback):
            adapter_path = fallback
        else:
            raise FileNotFoundError(
                f"Could not find adapter at {args.adapter_dir} or {fallback}"
            )

    with open(args.test_file, "r", encoding="utf-8") as f:
        samples = [json.loads(line) for line in f if line.strip()]
    print(f"Loaded {len(samples)} OOD test samples from {args.test_file}")

    model, tokenizer = load_base_model(args.model_id)
    zs_preds, zs_raw = run_predictions(
        model, tokenizer, samples, args.batch_size, desc="1/2 Zero-Shot"
    )

    print(f"Attaching QLoRA adapter from {adapter_path} in-place on GPU 0...")
    model = PeftModel.from_pretrained(model, adapter_path)
    model.eval()
    qlora_preds, qlora_raw = run_predictions(
        model, tokenizer, samples, args.batch_size, desc="2/2 SpecDistill QLoRA"
    )

    del model
    gc.collect()
    torch.cuda.empty_cache()

    zs_correct = sum(1 for r, p in zip(samples, zs_preds) if p == r["target_label"])
    qlora_correct = sum(
        1 for r, p in zip(samples, qlora_preds) if p == r["target_label"]
    )
    overall_zs_acc = zs_correct / len(samples)
    overall_qlora_acc = qlora_correct / len(samples)

    by_trap = defaultdict(list)
    for idx, (r, zs_p, zs_r, ql_p, ql_r) in enumerate(
        zip(samples, zs_preds, zs_raw, qlora_preds, qlora_raw)
    ):
        by_trap[r["trap_type"]].append(
            {
                "ood_row_index": idx,
                "category": r["category"],
                "seller_persona": r.get("seller_persona", ""),
                "ground_truth": r["target_label"],
                "zero_shot_pred": zs_p,
                "zero_shot_raw": zs_r,
                "qlora_pred": ql_p,
                "qlora_raw": ql_r,
                "buyer_request": r["buyer_request"],
                "c2c_listing": r["c2c_listing"],
                "teacher_explanation": r.get("explanation", ""),
            }
        )

    trap_summaries = []
    for trap_name, items in by_trap.items():
        n = len(items)
        zs_hits = sum(1 for x in items if x["zero_shot_pred"] == x["ground_truth"])
        ql_hits = sum(1 for x in items if x["qlora_pred"] == x["ground_truth"])
        wins = [
            x
            for x in items
            if x["qlora_pred"] == x["ground_truth"]
            and x["zero_shot_pred"] != x["ground_truth"]
        ]
        # Prefer diverse OOD categories and non-UNKNOWN failure modes first
        wins_sorted = sorted(
            wins,
            key=lambda x: (
                1 if x["zero_shot_pred"].startswith("UNKNOWN") else 0,
                x["category"],
            ),
        )
        trap_summaries.append(
            {
                "trap_type": trap_name,
                "total_samples": n,
                "zero_shot_accuracy": round(zs_hits / n, 4),
                "qlora_accuracy": round(ql_hits / n, 4),
                "accuracy_gain": round((ql_hits - zs_hits) / n, 4),
                "total_qlora_wins_over_zs": len(wins),
                "examples": wins_sorted[: args.max_per_trap],
            }
        )

    trap_summaries.sort(key=lambda x: x["accuracy_gain"], reverse=True)

    os.makedirs(os.path.dirname(args.out_file) or ".", exist_ok=True)
    report = {
        "total_ood_samples": len(samples),
        "overall_zero_shot_acc": round(overall_zs_acc, 4),
        "overall_qlora_acc": round(overall_qlora_acc, 4),
        "traps": trap_summaries,
    }
    with open(args.out_file, "w", encoding="utf-8") as f:
        json.dump(report, f, indent=2, ensure_ascii=False)

    print("\n" + "=" * 95)
    print(f"OVERALL OOD ACCURACY -> Zero-Shot: {overall_zs_acc:.2%} | SpecDistill QLoRA: {overall_qlora_acc:.2%}")
    print("=" * 95)
    print(f"{'TRAP TYPE (SHORT)':52s} | {'N':>3s} | {'ZS ACC':>7s} | {'QLoRA':>7s} | {'GAIN':>7s} | {'WINS':>4s}")
    print("=" * 95)
    for t in trap_summaries:
        short_name = t["trap_type"][:52]
        print(
            f"{short_name:52s} | {t['total_samples']:3d} | "
            f"{t['zero_shot_accuracy']*100:6.1f}% | {t['qlora_accuracy']*100:6.1f}% | "
            f"{t['accuracy_gain']*100:+6.1f}% | {t['total_qlora_wins_over_zs']:4d}"
        )
    print("=" * 95)
    print(f"Saved full per-trap comparison & up to {args.max_per_trap} win examples/trap to {args.out_file}")


if __name__ == "__main__":
    main()
