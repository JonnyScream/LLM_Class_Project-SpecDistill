import argparse
import json
import os
import random
import pandas as pd
import numpy as np
from typing import List, Optional
from pydantic import BaseModel, Field
from bespokelabs import curator
from sklearn.metrics import accuracy_score, f1_score, classification_report, confusion_matrix
import torch
from transformers import AutoModelForCausalLM, AutoTokenizer, BitsAndBytesConfig
from tqdm import tqdm

# --- Configuration & Constants ---
LABELS = ["EXACT_MATCH", "PARTIAL_OR_NEGOTIABLE", "CONSTRAINT_VIOLATION", "IRRELEVANT"]

IN_DOMAIN_CATEGORIES = [
    "Living Room Furniture (Sofas, Desks, Tables)",
    "Laptops & PC Hardware",
    "Home Appliances (Dryers, Refrigerators, Coffee Machines)",
    "Musical Instruments (Guitars, Keyboards)"
]

OOD_CATEGORIES = [
    "Electric Bikes & Scooters",
    "DSLR/Mirrorless Cameras & Lenses",
    "Baby Strollers & Cribs"
]

SELLER_PERSONAS = [
    "hurried mobile typer with typos/slang",
    "verbose spec-dumper",
    "moving-out seller mentioning floor/elevator",
    "casual seller omitting key specs"
]

TRAP_TYPES = [
    "implicit hardware/model compatibility (e.g. CPU gen or lens mount)",
    "unit conversion (mm/cm/m) or hidden added cost math",
    "subtle material/condition flaw buried in positive tone",
    "Hard Positive with negation words"
]

# --- Pydantic Models ---
class MarketPair(BaseModel):
    category: str
    seller_persona: str
    trap_type: str
    target_label: str
    buyer_request: str = Field(description="A natural language request with 3-4 explicit/implicit constraints.")
    c2c_listing: str = Field(description="A noisy, unstructured, slang-heavy C2C listing.")
    explanation: str = Field(description="Brief explanation of why this pair fits the label and trap type.")

class FilterResult(BaseModel):
    is_valid: bool
    reason: str

# --- Curator Components ---
class SpecDistillGenerator(curator.LLM):
    def prompt(self, input: dict) -> str:
        return f"""
        Generate a synthetic C2C marketplace pair based on the following attributes:
        Category: {input['category']}
        Seller Persona: {input['seller_persona']}
        Trap Type: {input['trap_type']}
        Target Label: {input['target_label']}

        The pair consists of a 'buyer_request' (3-4 constraints) and a 'c2c_listing' (noisy/unstructured).
        Strictly follow the label definitions:
        - EXACT_MATCH: All constraints satisfied.
        - PARTIAL_OR_NEGOTIABLE: Core matches, no violation, but price is 10-15% over (OBO) or missing non-contradictory detail.
        - CONSTRAINT_VIOLATION: High overlap but violates at least one hard constraint.
        - IRRELEVANT: Different category or accessory only.

        Ensure the 'trap_type' is subtly implemented to challenge an LLM.
        """

    def parse(self, response: str) -> MarketPair:
        # Note: bespokelabs-curator handles structured output if response_format is set in __init__ or via backend.
        # For simplicity in this script, we assume the backend handles the Pydantic parsing.
        return MarketPair.model_validate_json(response)

class QualityFilter(curator.LLM):
    def prompt(self, input: MarketPair) -> str:
        return f"""
        Evaluate the following C2C marketplace pair for quality and consistency.
        Buyer Request: {input.buyer_request}
        C2C Listing: {input.c2c_listing}
        Intended Label: {input.target_label}
        Trap Type: {input.trap_type}

        Check for:
        1. Label Leakage: Does the listing explicitly mention the label or violation? (Discard if yes)
        2. Logical Consistency: Does the pair actually match the intended label and trap?
        3. Realism: Is the listing noisy and realistic for a C2C platform?

        Return is_valid=True if it's a high-quality sample, otherwise False.
        """

    def parse(self, response: str) -> FilterResult:
        return FilterResult.model_validate_json(response)

# --- Generation Logic ---
def generate_dataset(mode: str, teacher_model: str):
    print(f"Starting generation in {mode} mode using {teacher_model}...")
    
    if mode == "dry_run":
        counts = {"train": 0, "val": 0, "test": 60}
    else:
        counts = {"train": 2000, "val": 300, "test": 400}

    # Helper to generate a split
    def generate_split(categories, total_count, split_name):
        dataset = []
        # Sample combinations
        for _ in range(total_count):
            dataset.append({
                "category": random.choice(categories),
                "seller_persona": random.choice(SELLER_PERSONAS),
                "trap_type": random.choice(TRAP_TYPES),
                "target_label": random.choice(LABELS)
            })
        
        generator = SpecDistillGenerator(model_name=teacher_model, response_format=MarketPair)
        generated = generator(dataset)
        
        filterer = QualityFilter(model_name=teacher_model, response_format=FilterResult)
        valid_records = []
        for i, record in enumerate(generated):
            # In a real scenario, curator.FilterWithPrompt would be used.
            # Here we manually simulate the filtering for clarity.
            check = filterer([record])[0]
            if check.is_valid:
                valid_records.append(record.model_dump())
        
        print(f"Generated {len(valid_records)} valid records for {split_name} (Filter Rate: {(total_count - len(valid_records))/total_count:.2%})")
        return valid_records

    train_data = generate_split(IN_DOMAIN_CATEGORIES, counts["train"], "train") if counts["train"] > 0 else []
    val_data = generate_split(IN_DOMAIN_CATEGORIES, counts["val"], "val") if counts["val"] > 0 else []
    test_data = generate_split(OOD_CATEGORIES, counts["test"], "test_ood")

    # Save files
    if mode == "dry_run":
        with open("data/test_ood_dryrun.jsonl", "w") as f:
            for item in test_data: f.write(json.dumps(item) + "\n")
    else:
        for name, data in [("train", train_data), ("val", val_data), ("test_ood", test_data)]:
            with open(f"data/{name}.jsonl", "w") as f:
                for item in data: f.write(json.dumps(item) + "\n")
        
        # Export human eval subset
        subset = pd.DataFrame(test_data).head(60)
        subset["human_label"] = ""
        subset.to_csv("data/human_eval_subset.csv", index=False)

# --- Evaluation Logic ---
def run_evaluation(model_id: str, test_file: str):
    print(f"Running evaluation on {test_file} using {model_id}...")
    
    bnb_config = BitsAndBytesConfig(
        load_in_4bit=True,
        bnb_4bit_use_double_quant=True,
        bnb_4bit_quant_type="nf4",
        bnb_4bit_compute_dtype=torch.bfloat16
    )
    
    tokenizer = AutoTokenizer.from_pretrained(model_id)
    model = AutoModelForCausalLM.from_pretrained(
        model_id,
        quantization_config=bnb_config,
        device_map="auto"
    )

    with open(test_file, "r") as f:
        test_samples = [json.loads(line) for line in f]

    def get_prompt(sample, shots=None):
        prompt = "You are a C2C marketplace expert. Classify the matching between the Buyer Request and the C2C Listing into one of: EXACT_MATCH, PARTIAL_OR_NEGOTIABLE, CONSTRAINT_VIOLATION, IRRELEVANT.\n\n"
        if shots:
            for s in shots:
                prompt += f"Buyer Request: {s['buyer_request']}\nC2C Listing: {s['c2c_listing']}\nLabel: {s['target_label']}\n\n"
        
        prompt += f"Buyer Request: {sample['buyer_request']}\nC2C Listing: {sample['c2c_listing']}\nLabel:"
        return prompt

    results = {"zero_shot": [], "few_shot": []}
    
    # Simple balanced 4-shot examples (can be improved by using real examples if available)
    few_shot_examples = [] # In a real run, we might pull these from a separate pool or train set
    
    for mode in ["zero_shot", "few_shot"]:
        preds = []
        labels = []
        for sample in tqdm(test_samples, desc=f"Eval {mode}"):
            shots = few_shot_examples if mode == "few_shot" else None
            full_prompt = get_prompt(sample, shots)
            
            inputs = tokenizer(full_prompt, return_tensors="pt").to(model.device)
            with torch.no_grad():
                outputs = model.generate(**inputs, max_new_tokens=10, pad_token_id=tokenizer.eos_token_id)
            
            response = tokenizer.decode(outputs[0][inputs.input_ids.shape[1]:], skip_special_tokens=True).strip().upper()
            
            # Simple parsing
            pred = "UNKNOWN"
            for l in LABELS:
                if l in response:
                    pred = l
                    break
            
            preds.append(pred)
            labels.append(sample["target_label"])
        
        metrics = classification_report(labels, preds, target_names=LABELS + (["UNKNOWN"] if "UNKNOWN" in preds else []), output_dict=True)
        acc = accuracy_score(labels, preds)
        results[mode] = {"accuracy": acc, "metrics": metrics}

    print(f"Zero-Shot Accuracy: {results['zero_shot']['accuracy']:.2%}")
    print(f"Few-Shot Accuracy: {results['few_shot']['accuracy']:.2%}")
    
    with open("results/baseline_metrics.json", "w") as f:
        json.dump(results, f, indent=2)

if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--mode", choices=["dry_run", "full", "eval_only"], default="dry_run")
    parser.add_argument("--model_id", default="Qwen/Qwen2.5-7B-Instruct")
    parser.add_argument("--teacher_model", default="gpt-4o-mini")
    args = parser.parse_args()

    if args.mode != "eval_only":
        generate_dataset(args.mode, args.teacher_model)
    
    test_file = "data/test_ood_dryrun.jsonl" if args.mode == "dry_run" else "data/test_ood.jsonl"
    if os.path.exists(test_file):
        run_evaluation(args.model_id, test_file)
    else:
        print(f"Test file {test_file} not found. Skipping evaluation.")
