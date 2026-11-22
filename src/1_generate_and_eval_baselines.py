import argparse
import gc
import inspect
import json
import os
import random
import re
import time
from collections import Counter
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

LABEL_DEFINITIONS = {
    "EXACT_MATCH": (
        "The listing is for the EXACT requested product category and strictly satisfies ALL buyer constraints: "
        "price <= max budget, dimensions strictly <= max limits (even when converted between mm/cm/m or inches/ft), "
        "compatible model/specs, condition >= requested condition, and pickup/delivery logistics satisfied."
    ),
    "PARTIAL_OR_NEGOTIABLE": (
        "The listing is for the EXACT requested product category and violates ZERO hard physical/technical constraints "
        "(keep ALL dimensions, weight, battery, and specs strictly within buyer limits!), EXCEPT either (a) asking price is "
        "10-15% above buyer's max budget while seller signals flexibility ('OBO', 'negotiable', 'open to offers'), "
        "OR (b) one secondary non-fatal specification requested by the buyer is omitted from the listing and requires clarification."
    ),
    "CONSTRAINT_VIOLATION": (
        "The listing is for the SAME product category with high keyword overlap, but explicitly or implicitly violates at least one "
        "hard buyer constraint: e.g., converted dimension exceeds max limit, incompatible hardware/mount/voltage/model generation, "
        "missing essential part or repair cost pushing total price over budget, or a forbidden material/condition/stairs dealbreaker."
    ),
    "IRRELEVANT": (
        "The listing is NOT a valid product for sale matching the requested item: either (a) an accessory, case, bag, charger, "
        "battery, or spare part ONLY rather than the main product, (b) a completely different product category sharing surface keywords, "
        "or (c) a wanted post where the author is seeking to buy the item rather than selling one."
    ),
}

LABEL_TEACHER_GUIDES = {
    "EXACT_MATCH": (
        "BLUEPRINT: Write a natural second-hand sale post for the exact requested item where EVERY number (price, weight, "
        "dimensions, battery, specs) strictly obeys the buyer's limits. Vary your wording naturally and do NOT repeat boilerplate phrases."
    ),
    "PARTIAL_OR_NEGOTIABLE": (
        "BLUEPRINT: Keep EVERY physical/technical spec (weight, dimensions, capacity, battery, condition, pickup) 100% IDENTICAL "
        "or strictly within buyer limits so NOTHING violates! ONLY make the price 10-15% higher than budget with 'OBO'/'negotiable', "
        "OR omit one minor secondary detail while staying within budget."
    ),
    "CONSTRAINT_VIOLATION": (
        "BLUEPRINT: Keep the same product category and overlapping keywords, but introduce ONE clear hard dealbreaker: "
        "either a converted dimension over max limit, an incompatible model/mount/voltage, a missing part cost pushing price over budget, "
        "or a forbidden material/stairs dealbreaker."
    ),
    "IRRELEVANT": (
        "BLUEPRINT: Follow ONLY the assigned Required Scenario below. Do NOT sell the requested main product, and do NOT use "
        "wanted/seeking phrasing unless the Required Scenario specifically asks for a buyer wanted post."
    ),
}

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

CATEGORY_KEYWORDS = {
    "Living Room Furniture (Sofas, Desks, Tables)": ["sofa", "couch", "desk", "table", "chair", "sectional", "loveseat", "coffee table", "dining"],
    "Laptops & PC Hardware": ["laptop", "notebook", "macbook", "thinkpad", "pc", "desktop", "gpu", "cpu", "ram", "ssd", "monitor"],
    "Home Appliances (Dryers, Refrigerators, Coffee Machines)": ["dryer", "washer", "fridge", "refrigerator", "coffee", "espresso", "microwave", "dishwasher", "vacuum"],
    "Musical Instruments (Guitars, Keyboards)": ["guitar", "keyboard", "piano", "synth", "amp", "amplifier", "bass", "drum", "violin"],
    "Electric Bikes & Scooters": ["bike", "e-bike", "ebike", "scooter", "bicycle", "motor", "battery", "throttle", "unicycle"],
    "DSLR/Mirrorless Cameras & Lenses": ["camera", "dslr", "mirrorless", "lens", "canon", "nikon", "sony", "fuji", "megapixel", "mp", "sensor"],
    "Baby Strollers & Cribs": ["stroller", "crib", "bassinet", "pram", "car seat", "toddler", "infant", "baby", "harness"],
}

FORBIDDEN_CROSS_TOKENS = {
    "Electric Bikes & Scooters": ["windows 11", "windows 10", "core i5", "core i7", "dslr", "baby stroller", "crib"],
    "DSLR/Mirrorless Cameras & Lenses": ["windows 11", "windows 10", "core i5", "core i7", "baby stroller", "crib", "e-bike", "ebike"],
    "Baby Strollers & Cribs": ["windows 11", "windows 10", "core i5", "core i7", "dslr", "mirrorless", "e-bike", "ebike"],
    "Living Room Furniture (Sofas, Desks, Tables)": ["windows 11", "dslr", "stroller", "e-bike"],
    "Laptops & PC Hardware": ["stroller", "crib", "e-bike", "sofa", "couch"],
    "Home Appliances (Dryers, Refrigerators, Coffee Machines)": ["windows 11", "dslr", "stroller", "e-bike"],
    "Musical Instruments (Guitars, Keyboards)": ["windows 11", "dslr", "stroller", "e-bike"],
}

ACCESSORY_KEYWORDS = (
    "bag", "case", "charger", "battery", "mount", "organizer", "cover", "strap",
    "protector", "stand", "holder", "cable", "adapter", "hood", "cap", "manual",
    "box only", "shell", "pedal", "tire", "wheel", "rain cover", "cup holder"
)

ISO_KEYWORDS = ("iso", "looking to buy", "looking for", "wanted", "wtb", "in search of", "anyone selling")

PERSONAS = [
    "hurried mobile typer with casual slang, abbreviations, and minimal punctuation",
    "verbose spec-dumper listing messy technical numbers and features in one dense block",
    "moving-out seller mentioning apartment floor number, stairs, or elevator access",
    "casual private seller writing a natural, slightly unstructured second-hand listing",
]

# De-templated abstract trap descriptions (zero quoted boilerplate n-grams)
LABEL_TRAPS = {
    "EXACT_MATCH": [
        "hard positive using negation phrasing that actually satisfies the buyer's alternative logistics or condition rule (e.g., upper floor with elevator access, or explicitly stating everything works cleanly without defects)",
        "hard positive with mixed measurement units (mm vs cm/m, or cm vs inches) where the listing's converted dimension is strictly SMALLER than the buyer's maximum limit",
        "implicit model-number match where the listing states only a real product model/trim from this exact category that satisfies the buyer's technical requirement",
    ],
    "PARTIAL_OR_NEGOTIABLE": [
        "asking price is 10-15% above the buyer's maximum budget while EVERY physical, dimensional, and technical constraint passes identically, and seller signals flexibility ('OBO' / 'negotiable')",
        "price and all stated specs strictly pass, EXCEPT seller omits one secondary detail requested by the buyer (e.g., exact weight, usage hours/cycles, or building elevator status)",
        "mixed measurement units that fit strictly inside buyer limits, paired with a slightly over-budget asking price (+10% to +15%) marked negotiable",
    ],
    "CONSTRAINT_VIOLATION": [
        "implicit technical or model incompatibility within this category (e.g., incompatible mount/voltage/generation/series inferred from the model name)",
        "unit conversion overflow or hidden-cost math trap (e.g., listing dimension in mm/cm exceeds buyer's m/inch max limit, OR base price + required missing part exceeds buyer's total budget)",
        "subtle material, defect, or pickup dealbreaker buried inside an enthusiastic listing (e.g., forbidden material trim, broken latch/part, or walk-up stairs when elevator/ground floor required)",
    ],
    "IRRELEVANT": [
        "accessory, carrying bag/case, charger, spare battery, mount, or replacement part ONLY rather than the actual main product requested by the buyer",
        "completely different product type for sale that shares a few surface keywords (e.g., monitor, stand, cover, or unrelated gear) instead of the requested product",
        "wanted post where the author is seeking to buy the item rather than offering one for sale",
    ],
}

PRICE_CUE_DIRECTIVES = [
    "Include 'OBO' or 'open to offers' next to the seller's price in c2c_listing (while keeping the actual price logic strictly consistent with Target Label).",
    "State a firm asking price without using the letters 'OBO' or 'negotiable' (unless Target Label requires signaling price flexibility).",
    "Mention 'cash or Venmo, price firm' or 'quick pickup' in c2c_listing while strictly obeying Target Label.",
]

FEW_SHOT_TURNS = [
    (
        "Buyer Request: Looking for a standing desk, max width 1.45m, under $250, motor must work smoothly.\n"
        "C2C Listing: Electric standing desk solid oak top 1600x800mm, motor works great! $200 OBO pickup only.\n"
        "Label:",
        "CONSTRAINT_VIOLATION",
    ),
    (
        "Buyer Request: Need iPhone 13 128GB, factory unlocked, zero screen scratches, budget $350.\n"
        "C2C Listing: Selling iPhone 13 128gb unlocked, screen is mint, asking $385 OBO flexible for serious buyers.\n"
        "Label:",
        "PARTIAL_OR_NEGOTIABLE",
    ),
    (
        "Buyer Request: Want a 3-seater fabric sofa (no leather), width 200-230cm, under $500, elevator or ground floor required.\n"
        "C2C Listing: Comfy microfiber 3-seater couch 2150mm wide, $450 OBO. Not ground floor, 4th floor with wide freight elevator.\n"
        "Label:",
        "EXACT_MATCH",
    ),
    (
        "Buyer Request: Looking for a Sony A7 III mirrorless camera body under $1,100.\n"
        "C2C Listing: Padded DSLR camera backpack and 2 extra NP-FZ100 batteries for Sony A7 series, $60 OBO.\n"
        "Label:",
        "IRRELEVANT",
    ),
]


class MarketPair(BaseModel):
    explanation: str
    buyer_request: str
    c2c_listing: str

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

    @field_validator("buyer_request", "c2c_listing", "explanation")
    @classmethod
    def not_empty(cls, v: str) -> str:
        if not v or len(v.strip()) < 15:
            raise ValueError("Field too short")
        return v.strip()


def is_consistent_sample(parsed: dict, category: str, target_label: str, trap_type: str) -> bool:
    buyer_lower = parsed["buyer_request"].lower()
    listing_lower = parsed["c2c_listing"].lower()
    exp_lower = parsed["explanation"].lower()

    # 1. Reject role-inverted buyer requests (written as seller ads)
    seller_starts = ("gotta sell", "selling my", "for sale", "up for sale", "up for grabs")
    if any(buyer_lower.startswith(prefix) for prefix in seller_starts):
        return False

    # 2. Reject label leakage inside buyer_request or c2c_listing
    for lbl in LABELS:
        if lbl.lower() in buyer_lower or lbl.lower() in listing_lower:
            return False

    # 3. Domain sanity check: ensure buyer_request mentions the assigned category & no leaked cross-domain nouns
    forbidden = FORBIDDEN_CROSS_TOKENS.get(category, [])
    if any(tok in buyer_lower or tok in listing_lower for tok in forbidden):
        return False

    cat_keywords = CATEGORY_KEYWORDS.get(category, [])
    if cat_keywords and not any(kw in buyer_lower for kw in cat_keywords):
        return False

    # 4. Programmatic label-specific consistency & anti-boilerplate checks
    violation_cues = (
        "exceeds the buyer",
        "exceeds buyer",
        "over budget",
        "above the buyer",
        "violates",
        "dealbreaker",
        "deal-breaker",
        "incompatible",
        "does not match",
        "doesn't match",
        "fails to meet",
    )

    if target_label == "EXACT_MATCH":
        if any(cue in exp_lower for cue in violation_cues):
            return False

    elif target_label == "PARTIAL_OR_NEGOTIABLE":
        if any(cue in exp_lower for cue in ("dealbreaker", "deal-breaker", "incompatible", "violates")):
            return False
        if "10-15%" in trap_type or "over-budget" in trap_type:
            if not any(cue in listing_lower for cue in ("obo", "negotiable", "offer", "flexible")):
                return False

    elif target_label == "IRRELEVANT":
        if any(cue in exp_lower for cue in ("satisfies all", "meets all the buyer", "exact match")):
            return False
        is_wanted_trap = "wanted post" in trap_type
        has_iso_cue = any(cue in listing_lower for cue in ISO_KEYWORDS)
        if is_wanted_trap and not has_iso_cue:
            return False
        # Prevent Teacher from stamping 'ISO:' onto accessory or wrong-category sale ads
        if not is_wanted_trap and listing_lower.startswith(("iso:", "iso ", "wtb:", "wanted:")):
            return False
        if "accessory" in trap_type:
            first_60 = listing_lower[:60]
            if not any(acc in listing_lower for acc in ACCESSORY_KEYWORDS):
                return False
            if re.match(r"^(for sale:?\s*)?(20\d\d\s+)?(used\s+|gently used\s+)?(canon|sony|nikon|specialized|haibike|graco|uppababy|britax)\b", first_60):
                if not any(acc in first_60 for acc in ACCESSORY_KEYWORDS):
                    return False

    return True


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


def generate_chat_batch(model, tokenizer, messages_list, max_new_tokens=360, do_sample=True, temperature=0.75):
    prompts = [
        tokenizer.apply_chat_template(msgs, tokenize=False, add_generation_prompt=True)
        for msgs in messages_list
    ]
    inputs = tokenizer(prompts, return_tensors="pt", padding=True, truncation=True, max_length=1280).to(model.device)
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
        "You are an expert dataset creator for second-hand peer-to-peer (C2C) marketplaces (like Facebook Marketplace).\n"
        "Generate realistic, non-trivial pairs of (buyer_request, c2c_listing) strictly within the assigned Product Category and Target Label.\n"
        "CRITICAL RULES:\n"
        "1. Stay 100% within the assigned Product Category. NEVER mention unrelated categories.\n"
        "2. 'buyer_request' MUST be written from a BUYER looking to purchase an item, with 3-4 specific constraints (max budget, max/min dimensions, specs, condition, pickup logistics). NEVER write a seller ad in 'buyer_request'.\n"
        "3. 'c2c_listing' MUST be a realistic second-hand seller post matching the Seller Persona and Label Blueprint. Use natural, varied phrasing without repetitive boilerplate.\n"
        "4. Check ALL numbers carefully: for EXACT_MATCH and PARTIAL_OR_NEGOTIABLE, NEVER accidentally change a weight, dimension, or spec to violate the buyer's limit!\n"
        "5. 'explanation' MUST be generated FIRST in the JSON and logically verify every constraint against the Target Label.\n"
        "6. Output ONLY valid JSON with plain string values:\n"
        '{"explanation": "...", "buyer_request": "...", "c2c_listing": "..."}'
    )

    def generate_split(categories, target_count, out_path):
        assert target_count % len(LABELS) == 0, f"target_count ({target_count}) must be divisible by {len(LABELS)}"
        per_class_quota = target_count // len(LABELS)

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
        class_counts = Counter(r["target_label"] for r in data)
        attempts, rejected = 0, 0
        pbar = tqdm(total=target_count, initial=len(data), desc=f"Generating {os.path.basename(out_path)}")

        with open(out_path, "a", encoding="utf-8") as f_out:
            while len(data) < target_count:
                needed_labels = []
                for lbl in LABELS:
                    rem = max(0, per_class_quota - class_counts[lbl])
                    needed_labels.extend([lbl] * rem)
                if not needed_labels:
                    break
                random.shuffle(needed_labels)

                cur_batch = min(batch_size, len(needed_labels))
                batch_attrs, batch_msgs = [], []
                for j in range(cur_batch):
                    target_lbl = needed_labels[j]
                    cat = random.choice(categories)
                    trap = random.choice(LABEL_TRAPS[target_lbl])
                    persona = random.choice(PERSONAS)
                    price_cue = (
                        PRICE_CUE_DIRECTIVES[0]
                        if target_lbl == "PARTIAL_OR_NEGOTIABLE"
                        else random.choice(PRICE_CUE_DIRECTIVES)
                    )
                    attr = {
                        "category": cat,
                        "seller_persona": persona,
                        "trap_type": trap,
                        "target_label": target_lbl,
                    }
                    batch_attrs.append(attr)
                    user_msg = (
                        f"Product Category (STRICT): {cat}\n"
                        f"Target Label: {target_lbl}\n"
                        f"Strict Label Definition: {LABEL_DEFINITIONS[target_lbl]}\n"
                        f"{LABEL_TEACHER_GUIDES[target_lbl]}\n"
                        f"Seller Persona: {persona}\n"
                        f"Required Scenario / Trap: {trap}\n"
                        f"Pricing Style Cue: {price_cue}\n"
                        "Return ONLY valid JSON."
                    )
                    batch_msgs.append([{"role": "system", "content": sys_prompt}, {"role": "user", "content": user_msg}])

                attempts += cur_batch
                raw_outputs = generate_chat_batch(model, tokenizer, batch_msgs, max_new_tokens=360, do_sample=True)
                for attr, raw in zip(batch_attrs, raw_outputs):
                    lbl = attr["target_label"]
                    if class_counts[lbl] >= per_class_quota:
                        continue
                    parsed = extract_valid_json(raw)
                    if parsed and is_consistent_sample(parsed, attr["category"], lbl, attr["trap_type"]) and len(data) < target_count:
                        record = {
                            "category": attr["category"],
                            "seller_persona": attr["seller_persona"],
                            "trap_type": attr["trap_type"],
                            "target_label": lbl,
                            "buyer_request": parsed["buyer_request"],
                            "c2c_listing": parsed["c2c_listing"],
                            "explanation": parsed["explanation"],
                        }
                        data.append(record)
                        class_counts[lbl] += 1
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


def export_generation_notebook(notebook_path: str, mode: str, teacher_model: str, batch_size: int):
    """Exports a self-contained Jupyter Notebook (.ipynb) to run Teacher dataset generation on a remote/cloud GPU server."""
    out_dir = os.path.dirname(notebook_path)
    if out_dir:
        os.makedirs(out_dir, exist_ok=True)

    constants_block = "

".join([
        f"LABELS = {json.dumps(LABELS, indent=4)}",
        f"LABEL_DEFINITIONS = {json.dumps(LABEL_DEFINITIONS, indent=4)}",
        f"LABEL_TEACHER_GUIDES = {json.dumps(LABEL_TEACHER_GUIDES, indent=4)}",
        f"IN_DOMAIN = {json.dumps(IN_DOMAIN, indent=4)}",
        f"OOD = {json.dumps(OOD, indent=4)}",
        f"CATEGORY_KEYWORDS = {json.dumps(CATEGORY_KEYWORDS, indent=4)}",
        f"FORBIDDEN_CROSS_TOKENS = {json.dumps(FORBIDDEN_CROSS_TOKENS, indent=4)}",
        f"ACCESSORY_KEYWORDS = {repr(ACCESSORY_KEYWORDS)}",
        f"ISO_KEYWORDS = {repr(ISO_KEYWORDS)}",
        f"PERSONAS = {json.dumps(PERSONAS, indent=4)}",
        f"LABEL_TRAPS = {json.dumps(LABEL_TRAPS, indent=4)}",
        f"PRICE_CUE_DIRECTIVES = {json.dumps(PRICE_CUE_DIRECTIVES, indent=4)}",
    ])

    helper_sources = "


".join([
        inspect.getsource(MarketPair),
        inspect.getsource(is_consistent_sample),
        inspect.getsource(load_local_model),
        inspect.getsource(generate_chat_batch),
        inspect.getsource(extract_valid_json),
        inspect.getsource(print_eda_stats),
        inspect.getsource(run_tfidf_leak_check),
        inspect.getsource(run_generation),
    ])

    md_cell = {
        "cell_type": "markdown",
        "metadata": {},
        "source": [
            "# SpecDistill — Remote GPU Synthetic Dataset Generator\n",
            "\n",
            "This self-contained notebook runs the **Teacher LLM (`Llama-3.1-8B-Instruct`)** dataset generation pipeline on a cloud/server GPU (Colab, Kaggle, RunPod, Lambda, or university cluster) so you don't exhaust your laptop GPU.\n",
            "\n",
            "### Outputs Generated\n",
            "- `data/train.jsonl` (2,000 In-Domain pairs — 500 per class)\n",
            "- `data/val.jsonl` (300 In-Domain pairs — 75 per class)\n",
            "- `data/test_ood.jsonl` (400 Out-of-Distribution pairs — 100 per class)\n",
            "- `data/human_eval_subset.csv` (60-sample human verification sheet for Cohen's Kappa)\n",
            "- `results/data_quality_report.json` (5-fold TF-IDF anti-shortcut gate report)\n",
            "\n",
            "> **Note:** Generation saves incrementally after every single sample. If a session disconnects, re-run Cell 3 and it will automatically resume from the last saved line."
        ],
    }

    setup_cell = {
        "cell_type": "code",
        "execution_count": None,
        "metadata": {},
        "outputs": [],
        "source": [
            "# Step 1: Install dependencies & authenticate with Hugging Face (required for gated Llama-3.1 weights)\n",
            "!pip install -q -U transformers accelerate bitsandbytes pydantic scikit-learn pandas numpy tqdm sentencepiece huggingface_hub\n",
            "\n",
            "import os\n",
            "from huggingface_hub import login\n",
            "\n",
            "# Option A: Set HF_TOKEN in environment/Colab Secrets, or Option B: paste interactively when prompted\n",
            "hf_token = os.environ.get('HF_TOKEN')\n",
            "if hf_token:\n",
            "    login(token=hf_token)\n",
            "else:\n",
            "    login()\n"
        ],
    }

    pipeline_code = (
        "# Step 2: Run SpecDistill Teacher Dataset Generation & Quality Gate\n"
        "import gc\n"
        "import json\n"
        "import os\n"
        "import random\n"
        "import re\n"
        "from collections import Counter\n"
        "import numpy as np\n"
        "import pandas as pd\n"
        "import torch\n"
        "from pydantic import BaseModel, field_validator, model_validator\n"
        "from tqdm.auto import tqdm\n"
        "from transformers import AutoModelForCausalLM, AutoTokenizer, BitsAndBytesConfig\n"
        "from sklearn.feature_extraction.text import TfidfVectorizer\n"
        "from sklearn.linear_model import LogisticRegression\n"
        "from sklearn.model_selection import StratifiedKFold, cross_val_score\n\n"
        f"{constants_block}\n\n"
        f"{helper_sources}\n\n"
        "# Server GPU Configuration (adjust BATCH_SIZE to 8 or 16 on GPUs with >= 16GB VRAM)\n"
        f"MODE = {repr(mode)}\n"
        f"TEACHER_MODEL = {repr(teacher_model)}\n"
        f"BATCH_SIZE = {int(batch_size)}\n\n"
        "print(f'Starting {MODE} generation with {TEACHER_MODEL} (batch_size={BATCH_SIZE})...')\n"
        "run_generation(MODE, TEACHER_MODEL, BATCH_SIZE)\n"
    )

    pipeline_cell = {
        "cell_type": "code",
        "execution_count": None,
        "metadata": {},
        "outputs": [],
        "source": [line + "
" for line in pipeline_code.splitlines()],
    }

    export_cell = {
        "cell_type": "code",
        "execution_count": None,
        "metadata": {},
        "outputs": [],
        "source": [
            "# Step 3: Package generated JSONL/CSV files into a single ZIP archive for download\n",
            "import shutil\n",
            "import os\n",
            "\n",
            "os.makedirs('export_bundle/data', exist_ok=True)\n",
            "os.makedirs('export_bundle/results', exist_ok=True)\n",
            "for fname in os.listdir('data'):\n",
            "    shutil.copy2(os.path.join('data', fname), os.path.join('export_bundle/data', fname))\n",
            "if os.path.exists('results/data_quality_report.json'):\n",
            "    shutil.copy2('results/data_quality_report.json', 'export_bundle/results/data_quality_report.json')\n",
            "\n",
            "zip_path = shutil.make_archive('specdistill_generated_dataset', 'zip', 'export_bundle')\n",
            "print(f'Created archive: {zip_path}')\n",
            "\n",
            "try:\n",
            "    from google.colab import files\n",
            "    files.download(zip_path)\n",
            "except ImportError:\n",
            "    print('Download specdistill_generated_dataset.zip from your Jupyter file browser and extract into your local project root.')\n"
        ],
    }

    notebook_obj = {
        "nbformat": 4,
        "nbformat_minor": 5,
        "metadata": {
            "kernelspec": {
                "display_name": "Python 3",
                "language": "python",
                "name": "python3",
            },
            "language_info": {
                "name": "python",
                "version": "3.11",
            },
        },
        "cells": [md_cell, setup_cell, pipeline_cell, export_cell],
    }

    with open(notebook_path, "w", encoding="utf-8") as f:
        json.dump(notebook_obj, f, indent=2, ensure_ascii=False)

    print(f"Exported self-contained generation notebook to {notebook_path}")
    print(f"Configured defaults -> mode='{mode}', teacher_model='{teacher_model}', batch_size={batch_size}")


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
        "- EXACT_MATCH: Satisfies ALL explicit and implicit buyer constraints.\n"
        "- PARTIAL_OR_NEGOTIABLE: Core item fits, no hard violation, but price is 10-15% over (flexible/OBO) or a secondary detail is missing.\n"
        "- CONSTRAINT_VIOLATION: Same item category, but explicitly or implicitly violates a hard buyer constraint.\n"
        "- IRRELEVANT: Accessory/part only, different product category, or 'Looking to Buy' post.\n"
        "Output ONLY the exact label name and nothing else."
    )

    os.makedirs("results", exist_ok=True)
    results = {}

    for eval_mode in ["zero_shot", "few_shot"]:
        preds, golds, unknown_raw = [], [], []
        t0 = time.time()
        for i in tqdm(range(0, len(samples), batch_size), desc=f"Eval {eval_mode}"):
            batch = samples[i : i + batch_size]
            msgs_list = []
            for s in batch:
                msgs = [{"role": "system", "content": sys_prompt}]
                if eval_mode == "few_shot":
                    for ex_user, ex_assistant in FEW_SHOT_TURNS:
                        msgs.append({"role": "user", "content": ex_user})
                        msgs.append({"role": "assistant", "content": ex_assistant})
                user_msg = f"Buyer Request: {s['buyer_request']}\nC2C Listing: {s['c2c_listing']}\nLabel:"
                msgs.append({"role": "user", "content": user_msg})
                msgs_list.append(msgs)
                golds.append(s["target_label"])

            raw_preds = generate_chat_batch(model, tokenizer, msgs_list, max_new_tokens=30, do_sample=False)
            for r in raw_preds:
                upper_r = r.upper()
                pred = next((lbl for lbl in LABELS if lbl in upper_r), "UNKNOWN")
                if pred == "UNKNOWN":
                    unknown_raw.append(r)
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
        if unknown_raw:
            print(f"  Sample UNKNOWN raw outputs: {unknown_raw[:5]}")

    with open("results/baseline_metrics.json", "w", encoding="utf-8") as f:
        json.dump(results, f, indent=2)
    print("\nSaved baseline metrics to results/baseline_metrics.json")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--stage",
        choices=["generate", "eval_baseline", "check_quality", "kappa", "export_notebook"],
        required=True,
    )
    parser.add_argument("--mode", choices=["dry_run", "full"], default="dry_run")
    parser.add_argument("--model_id", default="Qwen/Qwen2.5-7B-Instruct")
    parser.add_argument("--teacher_model", default="meta-llama/Llama-3.1-8B-Instruct")
    parser.add_argument("--batch_size", type=int, default=4)
    parser.add_argument("--kappa_file", default="data/human_eval_subset.csv")
    parser.add_argument("--notebook_out", default="notebooks/generate_dataset.ipynb")
    args = parser.parse_args()

    if args.stage == "generate":
        run_generation(args.mode, args.teacher_model, args.batch_size)
    elif args.stage == "export_notebook":
        export_generation_notebook(args.notebook_out, args.mode, args.teacher_model, args.batch_size)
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
