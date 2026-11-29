import argparse
import gc
import json
import os
import re
import torch
from peft import PeftModel
from sklearn.feature_extraction.text import TfidfVectorizer
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import accuracy_score, f1_score
from tqdm import tqdm
from transformers import AutoModelForCausalLM, AutoTokenizer, BitsAndBytesConfig

LABELS = ["EXACT_MATCH", "PARTIAL_OR_NEGOTIABLE", "CONSTRAINT_VIOLATION", "IRRELEVANT"]

SYS_PROMPT = (
    "You are a strict C2C marketplace constraint-matching classifier. "
    "Classify the pair of [Buyer Request] and [C2C Listing] into EXACTLY ONE label:\n"
    "- EXACT_MATCH: Satisfies ALL explicit and implicit buyer constraints.\n"
    "- PARTIAL_OR_NEGOTIABLE: Core item fits, no hard violation, but price is 10-15% over (flexible/OBO) or a secondary detail is missing.\n"
    "- CONSTRAINT_VIOLATION: Same item category, but explicitly or implicitly violates a hard buyer constraint.\n"
    "- IRRELEVANT: Accessory/part only, different product category, or 'Looking to Buy' post.\n"
    "Output ONLY the exact label name and nothing else."
)

# Curated OOD Minimal Pairs (E-Bikes, Cameras/Lenses, Baby Gear).
# Each tuple has an EXACT_MATCH listing and a minimally perturbed CONSTRAINT_VIOLATION listing
# where >95% of words remain identical and only a unit, number, or negation flips the label.
CURATED_OOD_MINIMAL_PAIRS = [
    {
        "pair_id": "ebike_unit_length_1",
        "category": "Electric Bikes & Scooters",
        "trap_type": "unit_conversion_mm_vs_cm",
        "buyer_request": "Looking for a folding e-bike under $800, folded length max 95 cm so it fits in my car trunk, battery must hold charge.",
        "exact_listing": "Selling my folding commuter e-bike, folded length is 880 mm, battery holds full charge, asking $720 pickup.",
        "violation_listing": "Selling my folding commuter e-bike, folded length is 1080 mm, battery holds full charge, asking $720 pickup.",
    },
    {
        "pair_id": "ebike_weight_lbs_vs_kg_2",
        "category": "Electric Bikes & Scooters",
        "trap_type": "unit_conversion_kg_vs_lbs",
        "buyer_request": "Need a lightweight electric scooter for apartment stairs, max weight 35 lbs, budget $450, working brakes.",
        "exact_listing": "Commuter electric scooter in great shape, weighs 14 kg, brakes adjusted recently, $400 cash.",
        "violation_listing": "Commuter electric scooter in great shape, weighs 19 kg, brakes adjusted recently, $400 cash.",
    },
    {
        "pair_id": "ebike_negation_battery_3",
        "category": "Electric Bikes & Scooters",
        "trap_type": "negation_polarity_flip",
        "buyer_request": "Want a 48V city e-bike under $900, must include charger and have zero battery issues.",
        "exact_listing": "48V city e-bike with original charger included, no battery issues at all, ready to ride, $820.",
        "violation_listing": "48V city e-bike with original charger included, has battery issues after 5 miles, ready to ride, $820.",
    },
    {
        "pair_id": "ebike_hidden_repair_math_4",
        "category": "Electric Bikes & Scooters",
        "trap_type": "indirect_budget_math",
        "buyer_request": "Looking for a fat-tire electric bike, total budget $1,000 max including any needed parts.",
        "exact_listing": "Fat-tire e-bike running smoothly, needs a $80 replacement rear tire, selling bike for $850.",
        "violation_listing": "Fat-tire e-bike running smoothly, needs a $250 replacement rear hub motor, selling bike for $850.",
    },
    {
        "pair_id": "ebike_voltage_compat_5",
        "category": "Electric Bikes & Scooters",
        "trap_type": "implicit_spec_compatibility",
        "buyer_request": "ISO 500W hub-drive e-bike under $650 with at least 40 km range per charge.",
        "exact_listing": "500W rear hub e-bike, 30 miles range per charge, clean frame and tires, asking $600.",
        "violation_listing": "500W rear hub e-bike, 18 miles range per charge, clean frame and tires, asking $600.",
    },
    {
        "pair_id": "ebike_floor_negation_6",
        "category": "Electric Bikes & Scooters",
        "trap_type": "negation_logistics_flip",
        "buyer_request": "Want a step-through e-bike under $750, cannot carry up stairs so must be ground floor or elevator pickup.",
        "exact_listing": "Step-through cruiser e-bike $690. Not ground floor, 4th floor with wide service elevator.",
        "violation_listing": "Step-through cruiser e-bike $690. Not ground floor, 4th floor walk-up with no elevator.",
    },
    {
        "pair_id": "camera_mount_compat_7",
        "category": "DSLR/Mirrorless Cameras & Lenses",
        "trap_type": "implicit_mount_compatibility",
        "buyer_request": "Looking for a fast prime lens for my Sony A7 III full-frame E-mount body, under $450, clean glass.",
        "exact_listing": "Sony FE 50mm f/1.8 full-frame prime lens, clean glass with no scratches, $210 pickup.",
        "violation_listing": "Canon EF 50mm f/1.8 full-frame prime lens, clean glass with no scratches, $210 pickup.",
    },
    {
        "pair_id": "camera_negation_fungus_8",
        "category": "DSLR/Mirrorless Cameras & Lenses",
        "trap_type": "negation_polarity_flip",
        "buyer_request": "Need a 24-70mm f/2.8 zoom lens under $950, glass must be completely free of fungus or haze.",
        "exact_listing": "24-70mm f/2.8 lens in clean condition, no fungus or haze inside elements, $890.",
        "violation_listing": "24-70mm f/2.8 lens in clean condition, slight fungus and haze inside elements, $890.",
    },
    {
        "pair_id": "camera_unit_filter_mm_9",
        "category": "DSLR/Mirrorless Cameras & Lenses",
        "trap_type": "unit_conversion_cm_vs_mm",
        "buyer_request": "Looking for a compact mirrorless camera body under $700, body width max 13.5 cm to fit my sling bag.",
        "exact_listing": "Compact mirrorless camera body in great working order, width is 126 mm, shutter count 8k, $640.",
        "violation_listing": "Compact mirrorless camera body in great working order, width is 148 mm, shutter count 8k, $640.",
    },
    {
        "pair_id": "camera_shutter_limit_10",
        "category": "DSLR/Mirrorless Cameras & Lenses",
        "trap_type": "numeric_threshold_flip",
        "buyer_request": "Want a used Nikon D750 DSLR body under $650 with shutter count under 30,000.",
        "exact_listing": "Nikon D750 DSLR camera body with charger and strap, 18,500 shutter actuations, $590.",
        "violation_listing": "Nikon D750 DSLR camera body with charger and strap, 68,500 shutter actuations, $590.",
    },
    {
        "pair_id": "camera_budget_math_11",
        "category": "DSLR/Mirrorless Cameras & Lenses",
        "trap_type": "indirect_budget_math",
        "buyer_request": "Looking for a Fujifilm X-T3 body with battery and charger, max total spend $800.",
        "exact_listing": "Fujifilm X-T3 body only in mint shape for $730; brand new OEM battery + charger bundle costs $55.",
        "violation_listing": "Fujifilm X-T3 body only in mint shape for $730; brand new OEM battery + charger bundle costs $120.",
    },
    {
        "pair_id": "camera_aperture_spec_12",
        "category": "DSLR/Mirrorless Cameras & Lenses",
        "trap_type": "numeric_threshold_flip",
        "buyer_request": "ISO 35mm lens for street photography, must be f/2.0 or brighter (smaller f-number), budget $400.",
        "exact_listing": "35mm f/1.8 prime lens, crisp autofocus and smooth focus ring, $340.",
        "violation_listing": "35mm f/3.5 prime lens, crisp autofocus and smooth focus ring, $340.",
    },
    {
        "pair_id": "baby_stroller_unit_width_13",
        "category": "Baby Strollers & Cribs",
        "trap_type": "unit_conversion_inches_vs_cm",
        "buyer_request": "Looking for a double stroller under $350, width must be at most 30 inches to pass standard doorways.",
        "exact_listing": "Side-by-side double stroller in clean fabric, total width is 73 cm, folds flat, $290.",
        "violation_listing": "Side-by-side double stroller in clean fabric, total width is 84 cm, folds flat, $290.",
    },
    {
        "pair_id": "baby_crib_unit_length_14",
        "category": "Baby Strollers & Cribs",
        "trap_type": "unit_conversion_m_vs_mm",
        "buyer_request": "Need a wooden baby crib under $220, max length 1.40 m for our nursery nook, hardware included.",
        "exact_listing": "Solid wood baby crib with all bolts included, outer length is 1340 mm, clean finish, $180.",
        "violation_listing": "Solid wood baby crib with all bolts included, outer length is 1480 mm, clean finish, $180.",
    },
    {
        "pair_id": "baby_negation_smoke_pets_15",
        "category": "Baby Strollers & Cribs",
        "trap_type": "negation_polarity_flip",
        "buyer_request": "Want a travel stroller under $250, must come from a smoke-free home with no torn fabric.",
        "exact_listing": "Lightweight travel stroller, smoke-free home, no torn fabric anywhere, $210.",
        "violation_listing": "Lightweight travel stroller, smoke-free home, small torn fabric patch on canopy, $210.",
    },
    {
        "pair_id": "baby_stroller_weight_16",
        "category": "Baby Strollers & Cribs",
        "trap_type": "unit_conversion_kg_vs_lbs",
        "buyer_request": "Looking for an overhead-bin travel stroller under $280, must weigh under 16 lbs.",
        "exact_listing": "Compact cabin-approved travel stroller with carry bag, weighs 6.4 kg, $240.",
        "violation_listing": "Compact cabin-approved travel stroller with carry bag, weighs 9.2 kg, $240.",
    },
    {
        "pair_id": "baby_budget_mattress_math_17",
        "category": "Baby Strollers & Cribs",
        "trap_type": "indirect_budget_math",
        "buyer_request": "ISO convertible crib with mattress included, total budget $250 max.",
        "exact_listing": "Convertible white crib for $190 plus optional matching waterproof crib mattress for $40.",
        "violation_listing": "Convertible white crib for $190 plus required matching waterproof crib mattress for $95.",
    },
    {
        "pair_id": "baby_recall_negation_18",
        "category": "Baby Strollers & Cribs",
        "trap_type": "negation_polarity_flip",
        "buyer_request": "Need a full-size baby crib under $200, must not be a drop-side model and all slats intact.",
        "exact_listing": "Sturdy fixed-side baby crib (not drop-side), all slats intact and tight, $165.",
        "violation_listing": "Sturdy drop-side baby crib, all slats intact and tight, $165.",
    },
]


def load_local_model(model_id: str, adapter_dir: str | None = None):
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
    if adapter_dir:
        model = PeftModel.from_pretrained(model, adapter_dir)
    model.eval()
    return model, tokenizer


def predict_llm(model, tokenizer, records: list[dict], batch_size: int = 4, desc: str = "Eval") -> list[str]:
    preds = []
    for i in tqdm(range(0, len(records), batch_size), desc=desc):
        batch = records[i : i + batch_size]
        msgs_list = [
            [
                {"role": "system", "content": SYS_PROMPT},
                {"role": "user", "content": f"Buyer Request: {r['buyer_request']}\nC2C Listing: {r['c2c_listing']}\nLabel:"},
            ]
            for r in batch
        ]
        prompts = [tokenizer.apply_chat_template(m, tokenize=False, add_generation_prompt=True) for m in msgs_list]
        inputs = tokenizer(prompts, return_tensors="pt", padding=True, truncation=True, max_length=512).to(model.device)
        in_len = inputs.input_ids.shape[1]
        with torch.no_grad():
            outputs = model.generate(**inputs, max_new_tokens=30, do_sample=False, pad_token_id=tokenizer.pad_token_id)
        for seq in outputs:
            raw = tokenizer.decode(seq[in_len:], skip_special_tokens=True).strip().upper()
            pred = next((lbl for lbl in LABELS if lbl in raw), "UNKNOWN")
            preds.append(pred)
    return preds


def build_auto_ood_perturbations(test_ood_path: str, max_pairs: int = 22) -> list[dict]:
    if not os.path.exists(test_ood_path):
        return []
    with open(test_ood_path, "r", encoding="utf-8") as f:
        rows = [json.loads(line) for line in f if line.strip()]

    pairs = []
    for idx, r in enumerate(rows):
        if r.get("target_label") != "EXACT_MATCH":
            continue
        buyer = r["buyer_request"]
        listing = r["c2c_listing"]

        # Look for an explicit price in listing ($XXX) and buyer max budget ($YYY)
        b_prices = [int(x.replace(",", "")) for x in re.findall(r"\$([0-9,]+)", buyer)]
        l_prices = [int(x.replace(",", "")) for x in re.findall(r"\$([0-9,]+)", listing)]
        if len(b_prices) == 1 and len(l_prices) == 1 and l_prices[0] <= b_prices[0]:
            over_price = int(b_prices[0] * 1.35) + 25
            viol_listing = re.sub(r"\$[0-9,]+", f"${over_price} firm", listing, count=1)
            if viol_listing != listing:
                pairs.append(
                    {
                        "pair_id": f"ood_auto_price_{idx}",
                        "category": r.get("category", "OOD"),
                        "trap_type": "numeric_budget_perturbation",
                        "buyer_request": buyer,
                        "exact_listing": listing,
                        "violation_listing": viol_listing,
                    }
                )
        if len(pairs) >= max_pairs:
            break
    return pairs


def score_minimal_pairs(pairs: list[dict], preds: list[str]) -> dict:
    golds = []
    for p in pairs:
        golds.extend(["EXACT_MATCH", "CONSTRAINT_VIOLATION"])

    instance_acc = float(accuracy_score(golds, preds))
    binary_f1 = float(f1_score(golds, preds, labels=["EXACT_MATCH", "CONSTRAINT_VIOLATION"], average="macro", zero_division=0))

    both_correct = 0
    same_pred_both = 0
    for i in range(len(pairs)):
        p_exact = preds[2 * i]
        p_viol = preds[2 * i + 1]
        if p_exact == "EXACT_MATCH" and p_viol == "CONSTRAINT_VIOLATION":
            both_correct += 1
        if p_exact == p_viol:
            same_pred_both += 1

    n_pairs = max(len(pairs), 1)
    return {
        "num_minimal_pairs": len(pairs),
        "num_total_instances": len(golds),
        "instance_accuracy": instance_acc,
        "macro_f1_exact_vs_violation": binary_f1,
        "pairwise_flip_accuracy": float(both_correct / n_pairs),
        "blind_invariant_rate": float(same_pred_both / n_pairs),
    }


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--model_id", default="Qwen/Qwen2.5-7B-Instruct")
    parser.add_argument("--adapter_dir", default="models/specdistill-qwen2.5-7b-lora")
    parser.add_argument("--train_file", default="data/train.jsonl")
    parser.add_argument("--test_ood_file", default="data/test_ood.jsonl")
    parser.add_argument("--batch_size", type=int, default=4)
    args = parser.parse_args()

    auto_pairs = build_auto_ood_perturbations(args.test_ood_file, max_pairs=22)
    all_pairs = CURATED_OOD_MINIMAL_PAIRS + auto_pairs

    os.makedirs("data", exist_ok=True)
    with open("data/counterfactual_minimal_pairs.jsonl", "w", encoding="utf-8") as f:
        for p in all_pairs:
            f.write(json.dumps(p, ensure_ascii=False) + "\n")
    print(f"Saved {len(all_pairs)} minimal pairs ({len(all_pairs)*2} instances) to data/counterfactual_minimal_pairs.jsonl")

    eval_records = []
    for p in all_pairs:
        eval_records.append({"buyer_request": p["buyer_request"], "c2c_listing": p["exact_listing"], "target_label": "EXACT_MATCH"})
        eval_records.append({"buyer_request": p["buyer_request"], "c2c_listing": p["violation_listing"], "target_label": "CONSTRAINT_VIOLATION"})

    results = {}

    # 1. TF-IDF + Logistic Regression Baseline (proves Bag-of-Words fails on minimal pairs)
    if os.path.exists(args.train_file):
        with open(args.train_file, "r", encoding="utf-8") as f:
            train_recs = [json.loads(line) for line in f if line.strip()]
        vec = TfidfVectorizer(ngram_range=(1, 2), max_features=3000, stop_words="english")
        X_tr = vec.fit_transform([f"{r['buyer_request']} [SEP] {r['c2c_listing']}" for r in train_recs])
        clf = LogisticRegression(max_iter=1000, random_state=42).fit(X_tr, [r["target_label"] for r in train_recs])
        X_cf = vec.transform([f"{r['buyer_request']} [SEP] {r['c2c_listing']}" for r in eval_records])
        tfidf_preds = clf.predict(X_cf).tolist()
        results["tfidf_bow"] = score_minimal_pairs(all_pairs, tfidf_preds)

    # 2. Zero-Shot Base Student Model
    base_model, base_tok = load_local_model(args.model_id, adapter_dir=None)
    zs_preds = predict_llm(base_model, base_tok, eval_records, batch_size=args.batch_size, desc="Minimal Pairs: Zero-Shot")
    results["zero_shot_base"] = score_minimal_pairs(all_pairs, zs_preds)
    del base_model, base_tok
    gc.collect()
    torch.cuda.empty_cache()

    # 3. SpecDistill QLoRA Student Model
    if os.path.exists(args.adapter_dir):
        peft_model, peft_tok = load_local_model(args.model_id, adapter_dir=args.adapter_dir)
        peft_preds = predict_llm(peft_model, peft_tok, eval_records, batch_size=args.batch_size, desc="Minimal Pairs: SpecDistill QLoRA")
        results["specdistill_qlora"] = score_minimal_pairs(all_pairs, peft_preds)
        del peft_model, peft_tok
        gc.collect()
        torch.cuda.empty_cache()
    else:
        print(f"Adapter directory {args.adapter_dir} not found yet. Run 2_train_and_eval_peft.py first.")

    os.makedirs("results", exist_ok=True)
    with open("results/counterfactual_metrics.json", "w", encoding="utf-8") as f:
        json.dump(results, f, indent=2)

    print("\n=======================================================")
    print("COUNTERFACTUAL MINIMAL-PAIR BENCHMARK (OOD)")
    print("=======================================================")
    for name, m in results.items():
        print(
            f"[{name.upper():<18}] Instance Acc: {m['instance_accuracy']:.2%} | "
            f"Pairwise Flip Acc: {m['pairwise_flip_accuracy']:.2%} | "
            f"Blind Invariant Rate: {m['blind_invariant_rate']:.2%}"
        )
    print("Saved detailed report to results/counterfactual_metrics.json")


if __name__ == "__main__":
    main()
