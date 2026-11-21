import argparse
import gc
import json
import os
import random
import time
import pandas as pd
import torch
import re
from pydantic import BaseModel, field_validator, model_validator
from tqdm import tqdm
from transformers import AutoModelForCausalLM, AutoTokenizer, BitsAndBytesConfig
from sklearn.metrics import accuracy_score, classification_report, confusion_matrix

LABELS = ["EXACT_MATCH", "PARTIAL_OR_NEGOTIABLE", "CONSTRAINT_VIOLATION", "IRRELEVANT"]

IN_DOMAIN = [
    "Living Room Furniture (Sofas, Desks, Tables)",
    "Laptops & PC Hardware",
    "Home Appliances (Dryers, Refrigerators, Coffee Machines)",
    "Musical Instruments (Guitars, Keyboards)"
]

OOD = [
    "Electric Bikes & Scooters",
    "DSLR/Mirrorless Cameras & Lenses",
    "Baby Strollers & Cribs"
]

PERSONAS = [
    "hurried mobile typer with slang, abbreviations, and minimal punctuation",
    "verbose spec-dumper listing messy technical details in one block",
    "moving-out seller mentioning floor number, stairs, or elevator constraints",
    "casual private seller omitting one or two secondary specifications"
]

TRAPS = [
    "implicit hardware or model compatibility (e.g., CPU generation, lens mount, battery voltage)",
    "unit conversion or indirect math (e.g., mm vs meters, or base price + missing part cost exceeding budget)",
    "subtle material, defect, or logistical dealbreaker buried inside an enthusiastic listing",
    "hard positive with negation words or different units that actually satisfies all constraints"
]

FEW_SHOT_EXAMPLES = (
    "Example 1:\n"
    "Buyer Request: Looking for a standing desk, max width 140cm, under $250, motor must work smoothly.\n"
    "C2C Listing: Electric standing desk 1600x800mm, motor works great! $200 pickup only.\n"
    "Label: CONSTRAINT_VIOLATION\n\n"
    "Example 2:\n"
    "Buyer Request: Need iPhone 13 128GB, factory unlocked, zero screen scratches, budget $350.\n"
    "C2C Listing: Selling iPhone 13 128gb unlocked, screen is mint, asking $380 OBO flexible.\n"
    "Label: PARTIAL_OR_NEGOTIABLE\n\n"
    "Example 3:\n"
    "Buyer Request: Want a 3-seater fabric sofa (no leather), width 200-230cm, under $500, elevator required.\n"
    "C2C Listing: Comfy microfiber 3-seater couch 215cm wide, $450. Not ground floor, 4th floor with wide elevator.\n"
    "Label: EXACT_MATCH\n\n"
    "Example 4:\n"
    "Buyer Request: Looking for a Sony A7 III mirrorless camera body under $1,100.\n"
    "C2C Listing: Padded DSLR camera backpack and 2 extra batteries for Sony A7 series, $60.\n"
    "Label: IRRELEVANT"
)


class MarketPair(BaseModel):
    buyer_request: str
    c2c_listing: str
    explanation: str = ""

    @model_validator(mode="before")
    @classmethod
    def normalize_keys(cls, data):
        if not isinstance(data, dict):
            return data
        # Map common key variations Llama-3.1-8B might output
        if "buyer" in data and "buyer_request" not in data:
            data["buyer_request"] = data["buyer"]
        if "listing" in data and "c2c_listing" not in data:
            data["c2c_listing"] = data["listing"]
        if "reasoning" in data and "explanation" not in data:
            data["explanation"] = data["reasoning"]
        # Reject nested dicts cleanly instead of crashing unexpectedly
        for k in ("buyer_request", "c2c_listing", "explanation"):
            if k in data and isinstance(data[k], dict):
                raise ValueError(f"Nested dict not allowed for {k}")
        return data

    @field_validator("buyer_request", "c2c_listing")
    @classmethod
    def not_empty(cls, v: str) -> str:
        if not v or len(v.strip()) < 15:
            raise ValueError("Field too short")
        return v.strip()


def load_local_model(model_id: str):
    print(f"Loading {model_id} in 4-bit NF4 (bfloat16)...")
    bnb_config = BitsAndBytesConfig(
        load_in_4bit=True,
        bnb_4bit_use_double_quant=True,
        bnb_4bit_quant_type="nf4",
        bnb_4bit_compute_dtype=torch.bfloat16,
    )
    tokenizer = AutoTokenizer.from_pretrained(model_id)
    if tokenizer.pad_token is None:
        tokenizer.pad_token = tokenizer.eos_token
    tokenizer.padding_side = "left"

    model = AutoModelForCausalLM.from_pretrained(
        model_id,
        quantization_config=bnb_config,
        device_map="auto",
        dtype=torch.bfloat16,
    )
    model.eval()
    return model, tokenizer


def generate_chat_batch(model, tokenizer, messages_list, max_new_tokens=320, do_sample=True, temperature=0.75):
    prompts = [
        tokenizer.apply_chat_template(msgs, tokenize=False, add_generation_prompt=True)
        for msgs in messages_list
    ]
    inputs = tokenizer(prompts, return_tensors="pt", padding=True, truncation=True, max_length=1024).to(model.device)
    input_len = inputs.input_ids.shape[1]

    gen_kwargs = {
        "max_new_tokens": max_new_tokens,
        "pad_token_id": tokenizer.pad_token_id,
        "do_sample": do_sample,
    }
    if do_sample:
        gen_kwargs["temperature"] = temperature
        gen_kwargs["top_p"] = 0.9

    with torch.no_grad():
        outputs = model.generate(**inputs, **gen_kwargs)

    decoded = []
    for seq in outputs:
        decoded.append(tokenizer.decode(seq[input_len:], skip_special_tokens=True).strip())
    return decoded


def extract_valid_json(raw_text: str):
    start = raw_text.find("{")
    if start == -1:
        return None
    try:
        decoder = json.JSONDecoder()
        obj, _ = decoder.raw_decode(raw_text[start:])
        validated = MarketPair(**obj)
        return validated.model_dump()
    except Exception:
        return None


def run_generation(mode: str, teacher_id: str, batch_size: int):
    os.makedirs("data", exist_ok=True)
    counts = {"train": 2000, "val": 300, "test": 400} if mode == "full" else {"train": 0, "val": 0, "test": 60}
    model, tokenizer = load_local_model(teacher_id)

    sys_prompt = (
        "You are an expert dataset creator for second-hand peer-to-peer (C2C) marketplaces. "
        "Generate realistic, non-trivial pairs of (buyer_request, c2c_listing) matching the exact target label and trap type. "
        "The buyer_request must contain 3-4 specific constraints (budget, dimensions/specs, condition, pickup logistics). "
        "Never mention label names inside the listing or request. "
        "All JSON values MUST be plain strings (no nested objects or lists).\n"
        "Output ONLY valid JSON in this exact format:\n"
        '{"buyer_request": "...", "c2c_listing": "...", "explanation": "..."}'
    )


    def generate_split(categories, target_count, out_path):
        existing = []
        if os.path.exists(out_path):
            with open(out_path, "r", encoding="utf-8") as f:
                existing = [json.loads(line) for line in f]
        if len(existing) >= target_count:
            print(f"{out_path} already has {len(existing)} samples. Skipping.")
            return existing[:target_count]

        data = list(existing)
        attempts, rejected = 0, 0
        pbar = tqdm(total=target_count, initial=len(data), desc=f"Generating {os.path.basename(out_path)}")

        with open(out_path, "a", encoding="utf-8") as f_out:
            while len(data) < target_count:
                cur_batch = min(batch_size, target_count - len(data))
                batch_attrs, batch_msgs = [], []
                for j in range(cur_batch):
                    idx = len(data) + j
                    attr = {
                        "category": random.choice(categories),
                        "seller_persona": random.choice(PERSONAS),
                        "trap_type": random.choice(TRAPS),
                        "target_label": LABELS[idx % len(LABELS)],
                    }
                    batch_attrs.append(attr)
                    user_msg = (
                        f"Category: {attr['category']}\n"
                        f"Target Label: {attr['target_label']}\n"
                        f"Seller Persona: {attr['seller_persona']}\n"
                        f"Constraint Trap Type: {attr['trap_type']}\n"
                        "Return ONLY valid JSON."
                    )
                    batch_msgs.append([{"role": "system", "content": sys_prompt}, {"role": "user", "content": user_msg}])

                attempts += cur_batch
                raw_outputs = generate_chat_batch(model, tokenizer, batch_msgs, max_new_tokens=320, do_sample=True)
                for attr, raw in zip(batch_attrs, raw_outputs):
                    parsed = extract_valid_json(raw)
                    if parsed and len(data) < target_count:
                        record = {**attr, **parsed}
                        data.append(record)
                        f_out.write(json.dumps(record, ensure_ascii=False) + "\n")
                        f_out.flush()
                        pbar.update(1)
                    else:
                        rejected += 1
        pbar.close()
        rej_rate = (rejected / max(attempts, 1)) * 100
        print(f"Saved {len(data)} samples to {out_path} (Rejected: {rejected}/{attempts} = {rej_rate:.1f}%)")
        return data

    if counts["train"] > 0:
        generate_split(IN_DOMAIN, counts["train"], "data/train.jsonl")
        generate_split(IN_DOMAIN, counts["val"], "data/val.jsonl")

    test_path = "data/test_ood_dryrun.jsonl" if mode == "dry_run" else "data/test_ood.jsonl"
    test_data = generate_split(OOD, counts["test"], test_path)

    if mode == "full":
        subset = pd.DataFrame(test_data[:60])[["category", "trap_type", "buyer_request", "c2c_listing", "target_label"]]
        subset["human_label"] = ""
        subset.to_csv("data/human_eval_subset.csv", index=False)
        print("Exported 60-sample human verification file to data/human_eval_subset.csv")

    del model, tokenizer
    gc.collect()
    torch.cuda.empty_cache()


def run_baseline_eval(model_id: str, test_file: str, batch_size: int):
    if not os.path.exists(test_file):
        raise FileNotFoundError(f"Test file {test_file} not found. Run --stage generate first.")

    model, tokenizer = load_local_model(model_id)
    with open(test_file, "r", encoding="utf-8") as f:
        samples = [json.loads(line) for line in f]

    sys_prompt = (
        "You are a strict C2C marketplace constraint-matching classifier. "
        "Classify the pair of [Buyer Request] and [C2C Listing] into EXACTLY ONE label:\n"
        "- EXACT_MATCH: Satisfies ALL buyer constraints.\n"
        "- PARTIAL_OR_NEGOTIABLE: Core item fits, no hard violation, but price slightly over (flexible) or detail missing.\n"
        "- CONSTRAINT_VIOLATION: Same item type, but explicitly or implicitly violates a hard buyer constraint.\n"
        "- IRRELEVANT: Different product or accessory only.\n"
        "Output ONLY the exact label name and nothing else."
    )

    os.makedirs("results", exist_ok=True)
    results = {}

    for eval_mode in ["zero_shot", "few_shot"]:
        preds, golds = [], []
        t0 = time.time()
        for i in tqdm(range(0, len(samples), batch_size), desc=f"Eval {eval_mode}"):
            batch = samples[i : i + batch_size]
            msgs_list = []
            for s in batch:
                prefix = f"{FEW_SHOT_EXAMPLES}\n\n" if eval_mode == "few_shot" else ""
                user_msg = f"{prefix}Buyer Request: {s['buyer_request']}\nC2C Listing: {s['c2c_listing']}\nLabel:"
                msgs_list.append([{"role": "system", "content": sys_prompt}, {"role": "user", "content": user_msg}])
                golds.append(s["target_label"])

            raw_preds = generate_chat_batch(model, tokenizer, msgs_list, max_new_tokens=15, do_sample=False)
            for r in raw_preds:
                upper_r = r.upper()
                pred = next((lbl for lbl in LABELS if lbl in upper_r), "UNKNOWN")
                preds.append(pred)

        elapsed = time.time() - t0
        acc = accuracy_score(golds, preds)
        unknown_rate = preds.count("UNKNOWN") / len(preds)
        all_labels = LABELS + (["UNKNOWN"] if "UNKNOWN" in preds else [])
        report = classification_report(golds, preds, labels=all_labels, output_dict=True, zero_division=0)
        cm = confusion_matrix(golds, preds, labels=LABELS).tolist()

        results[eval_mode] = {
            "accuracy": acc,
            "macro_f1": report["macro avg"]["f1-score"],
            "unknown_rate": unknown_rate,
            "latency_sec_per_sample": elapsed / len(samples),
            "confusion_matrix_labels": LABELS,
            "confusion_matrix": cm,
            "report": report,
        }
        print(f"\n[{eval_mode.upper()}] Accuracy: {acc:.2%} | Macro-F1: {report['macro avg']['f1-score']:.4f} | UNKNOWN Rate: {unknown_rate:.2%}")

    with open("results/baseline_metrics.json", "w", encoding="utf-8") as f:
        json.dump(results, f, indent=2)
    print("\nSaved baseline metrics to results/baseline_metrics.json")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--stage", choices=["generate", "eval_baseline"], required=True)
    parser.add_argument("--mode", choices=["dry_run", "full"], default="dry_run")
    parser.add_argument("--model_id", default="Qwen/Qwen2.5-7B-Instruct")
    parser.add_argument("--teacher_model", default="meta-llama/Llama-3.1-8B-Instruct")
    parser.add_argument("--batch_size", type=int, default=4)
    args = parser.parse_args()

    if args.stage == "generate":
        run_generation(args.mode, args.teacher_model, args.batch_size)
    elif args.stage == "eval_baseline":
        fname = "data/test_ood_dryrun.jsonl" if args.mode == "dry_run" else "data/test_ood.jsonl"
        run_baseline_eval(args.model_id, fname, args.batch_size)