import argparse
import gc
import json
import os
import random
import re
import time
import numpy as np
import pandas as pd
import torch
from pydantic import BaseModel, field_validator, model_validator
from tqdm import tqdm
from transformers import AutoModelForCausalLM, AutoTokenizer, BitsAndBytesConfig
from sklearn.feature_extraction.text import TfidfVectorizer
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import accuracy_score, classification_report, cohen_kappa_score, confusion_matrix
from sklearn.model_selection import StratifiedKFold, cross_val_score

LABELS = ["EXACT_MATCH", "PARTIAL_OR_NEGOTIABLE", "CONSTRAINT_VIOLATION", "IRRELEVANT"]

IN_DOMAIN = [
    "Living Room Furniture (Sofas, Desks, Tables)",
    "Laptops & PC Hardware",
    "Home Appliances (Dryers, Refrigerators, Coffee Machines)",
    "Musical Instruments (Guitars, Keyboards)",
]

OOD = [
    "Electric Bikes & Scooters",
    "DSLR/Mirrorless Cameras & Lenses",
    "Baby Strollers & Cribs",
]

PERSONAS = [
    "hurried mobile typer with slang, abbreviations, and minimal punctuation",
    "verbose spec-dumper listing messy technical details in one block",
    "moving-out seller mentioning floor number, stairs, or elevator constraints",
    "casual private seller omitting one or two secondary specifications",
]

TRAPS = [
    "implicit hardware or model compatibility (e.g., CPU generation, lens mount, battery voltage)",
    "unit conversion or indirect math (e.g., mm vs meters, or base price + missing part cost exceeding budget)",
    "subtle material, defect, or logistical dealbreaker buried inside an enthusiastic listing",
    "hard positive with negation words or different units that actually satisfies all constraints",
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
        if "buyer" in data and "buyer_request" not in data:
            data["buyer_request"] = data["buyer"]
        if "listing" in data and "c2c_listing" not in data:
            data["c2c_listing"] = data["listing"]
        if "reasoning" in data and "explanation" not in data:
            data["explanation"] = data["reasoning"]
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


def print_eda_stats(records: list[dict], split_name: str):
    if not records:
        return
    df = pd.DataFrame(records)
    df["buyer_words"] = df["buyer_request"].apply(lambda x: len(str(x).split()))
    df["listing_words"] = df["c2c_listing"].apply(lambda x: len(str(x).split()))
    df["buyer_chars"] = df["buyer_request"].apply(lambda x: len(str(x)))
    df["listing_chars"] = df["c2c_listing"].apply(lambda x: len(str(x)))

    print(f"\n--- EDA Summary: {split_name} (n={len(df)}) ---")
    print("Class Distribution:")
    for lbl in LABELS:
        cnt = int((df["target_label"] == lbl).sum())
        print(f"  - {lbl:<22}: {cnt:>4} ({cnt / len(df):.1%})")

    print(
        f"Avg Length -> Buyer: {df['buyer_words'].mean():.1f} words ({df['buyer_chars'].mean():.0f} chars) | "
        f"Listing: {df['listing_words'].mean():.1f} words ({df['listing_chars'].mean():.0f} chars)"
    )
    if "trap_type" in df.columns:
        print("Trap Type Distribution:")
        for trap, cnt in df["trap_type"].value_counts().items():
            print(f"  - {trap[:45]:<45}: {cnt:>4} ({cnt / len(df):.1%})")


def run_tfidf_leak_check(file_path: str) -> dict:
    if not os.path.exists(file_path):
        raise FileNotFoundError(f"File not found for TF-IDF check: {file_path}")

    with open(file_path, "r", encoding="utf-8") as f:
        records = [json.loads(line) for line in f if line.strip()]
    if len(records) < 12:
        raise ValueError(f"Need at least 12 samples in {file_path} for cross-validated TF-IDF check.")

    texts = [f"{r['buyer_request']} [SEP] {r['c2c_listing']}" for r in records]
    labels = [r["target_label"] for r in records]

    min_class_count = min(pd.Series(labels).value_counts())
    n_splits = min(5, int(min_class_count))
    if n_splits < 2:
        raise ValueError("Not enough samples per class for StratifiedKFold TF-IDF check.")

    vectorizer = TfidfVectorizer(ngram_range=(1, 2), max_features=3000, stop_words="english")
    X = vectorizer.fit_transform(texts)
    clf = LogisticRegression(max_iter=1000, random_state=42)

    cv = StratifiedKFold(n_splits=n_splits, shuffle=True, random_state=42)
    acc_scores = cross_val_score(clf, X, labels, cv=cv, scoring="accuracy")
    f1_scores = cross_val_score(clf, X, labels, cv=cv, scoring="f1_macro")

    mean_acc = float(np.mean(acc_scores))
    mean_f1 = float(np.mean(f1_scores))
    passed = mean_acc <= 0.45

    print(f"\n--- TF-IDF Lexical Leakage Check ({os.path.basename(file_path)}) ---")
    print(f"5-Fold CV Accuracy : {mean_acc:.2%} (Target: ~25%-40%, Gate: <=45%)")
    print(f"5-Fold CV Macro-F1 : {mean_f1:.4f}")
    print(f"Anti-Shortcut Gate : {'PASSED (No trivial keyword shortcuts)' if passed else 'WARNING (High lexical leakage detected)'}")

    return {
        "file": file_path,
        "n_samples": len(records),
        "tfidf_cv_accuracy": mean_acc,
        "tfidf_cv_macro_f1": mean_f1,
        "anti_shortcut_gate_passed": passed,
    }


def compute_human_kappa(csv_path: str = "data/human_eval_subset.csv") -> dict:
    if not os.path.exists(csv_path):
        raise FileNotFoundError(f"Human evaluation CSV not found: {csv_path}")

    df = pd.read_csv(csv_path)
    if "human_label" not in df.columns or "target_label" not in df.columns:
        raise ValueError("CSV must contain 'target_label' and 'human_label' columns.")

    annotated = df[df["human_label"].notna() & (df["human_label"].astype(str).str.strip() != "")].copy()
    if annotated.empty:
        print(f"\n[Cohen's Kappa] No annotated rows found in {csv_path}. Fill in the 'human_label' column first.")
        return {"annotated_count": 0, "cohens_kappa": None}

    y_teacher = annotated["target_label"].astype(str).str.strip().str.upper().tolist()
    y_human = annotated["human_label"].astype(str).str.strip().str.upper().tolist()

    invalid = [lbl for lbl in y_human if lbl not in LABELS]
    if invalid:
        raise ValueError(f"Invalid human_label values found: {set(invalid)}. Must be one of {LABELS}")

    kappa = float(cohen_kappa_score(y_teacher, y_human, labels=LABELS))
    raw_agree = float(accuracy_score(y_teacher, y_human))
    passed = kappa >= 0.85

    print(f"\n--- Labeling Reliability Protocol ({csv_path}) ---")
    print(f"Annotated Samples   : {len(annotated)} / {len(df)}")
    print(f"Raw Agreement       : {raw_agree:.2%}")
    print(f"Cohen's Kappa       : {kappa:.4f} (Target: >= 0.85)")
    print(f"Reliability Gate    : {'PASSED' if passed else 'BELOW TARGET (< 0.85)'}")

    os.makedirs("results", exist_ok=True)
    summary = {
        "csv_path": csv_path,
        "annotated_count": len(annotated),
        "total_rows": len(df),
        "raw_agreement": raw_agree,
        "cohens_kappa": kappa,
        "target_passed": passed,
    }
    with open("results/human_kappa.json", "w", encoding="utf-8") as f:
        json.dump(summary, f, indent=2)
    print("Saved Kappa report to results/human_kappa.json")
    return summary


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
                existing = [json.loads(line) for line in f if line.strip()]
        if len(existing) >= target_count:
            print(f"{out_path} already has {len(existing)} samples. Skipping.")
            records = existing[:target_count]
            print_eda_stats(records, os.path.basename(out_path))
            return records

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
                pbar.set_postfix(accepted=len(data), rejected=rejected)
        pbar.close()
        rej_rate = (rejected / max(attempts, 1)) * 100
        print(f"Saved {len(data)} samples to {out_path} (Rejected: {rejected}/{attempts} = {rej_rate:.1f}%)")
        print_eda_stats(data, os.path.basename(out_path))
        return data

    train_data = []
    if counts["train"] > 0:
        train_data = generate_split(IN_DOMAIN, counts["train"], "data/train.jsonl")
        generate_split(IN_DOMAIN, counts["val"], "data/val.jsonl")

    test_path = "data/test_ood_dryrun.jsonl" if mode == "dry_run" else "data/test_ood.jsonl"
    test_data = generate_split(OOD, counts["test"], test_path)

    subset_count = min(60, len(test_data))
    subset = pd.DataFrame(test_data[:subset_count])[["category", "trap_type", "buyer_request", "c2c_listing", "target_label"]]
    subset["human_label"] = ""
    subset.to_csv("data/human_eval_subset.csv", index=False)
    print(f"\nExported {subset_count}-sample human verification file to data/human_eval_subset.csv")

    del model, tokenizer
    gc.collect()
    torch.cuda.empty_cache()

    leak_target = "data/train.jsonl" if train_data else test_path
    leak_report = run_tfidf_leak_check(leak_target)
    os.makedirs("results", exist_ok=True)
    with open("results/data_quality_report.json", "w", encoding="utf-8") as f:
        json.dump(leak_report, f, indent=2)


def run_baseline_eval(model_id: str, test_file: str, batch_size: int):
    if not os.path.exists(test_file):
        raise FileNotFoundError(f"Test file {test_file} not found. Run --stage generate first.")

    with open(test_file, "r", encoding="utf-8") as f:
        samples = [json.loads(line) for line in f if line.strip()]
    if not samples:
        raise ValueError(f"{test_file} is empty (0 samples). Run --stage generate to completion first.")

    model, tokenizer = load_local_model(model_id)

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
    parser.add_argument("--stage", choices=["generate", "eval_baseline", "check_quality", "kappa"], required=True)
    parser.add_argument("--mode", choices=["dry_run", "full"], default="dry_run")
    parser.add_argument("--model_id", default="Qwen/Qwen2.5-7B-Instruct")
    parser.add_argument("--teacher_model", default="meta-llama/Llama-3.1-8B-Instruct")
    parser.add_argument("--batch_size", type=int, default=4)
    parser.add_argument("--kappa_file", default="data/human_eval_subset.csv")
    args = parser.parse_args()

    if args.stage == "generate":
        run_generation(args.mode, args.teacher_model, args.batch_size)
    elif args.stage == "eval_baseline":
        fname = "data/test_ood_dryrun.jsonl" if args.mode == "dry_run" else "data/test_ood.jsonl"
        run_baseline_eval(args.model_id, fname, args.batch_size)
    elif args.stage == "check_quality":
        fname = "data/test_ood_dryrun.jsonl" if args.mode == "dry_run" else "data/train.jsonl"
        with open(fname, "r", encoding="utf-8") as f:
            recs = [json.loads(line) for line in f if line.strip()]
        print_eda_stats(recs, os.path.basename(fname))
        run_tfidf_leak_check(fname)
    elif args.stage == "kappa":
        compute_human_kappa(args.kappa_file)
