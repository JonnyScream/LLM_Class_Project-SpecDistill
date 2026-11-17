import argparse
import json
import os
import torch
from datasets import load_dataset
from transformers import (
    AutoModelForCausalLM,
    AutoTokenizer,
    BitsAndBytesConfig,
    TrainingArguments,
)
from peft import LoraConfig, get_peft_model, prepare_model_for_kbit_training
from trl import SFTTrainer, DataCollatorForCompletionOnlyLM
from sklearn.metrics import accuracy_score, classification_report
from tqdm import tqdm

def format_instruction(sample):
    return f"You are a C2C marketplace expert. Classify the matching between the Buyer Request and the C2C Listing into one of: EXACT_MATCH, PARTIAL_OR_NEGOTIABLE, CONSTRAINT_VIOLATION, IRRELEVANT.\n\nBuyer Request: {sample['buyer_request']}\nC2C Listing: {sample['c2c_listing']}\nLabel: {sample['target_label']}"

def run_training(model_id: str, train_file: str, val_file: str, output_dir: str):
    print(f"Starting PEFT training with {model_id}...")
    
    tokenizer = AutoTokenizer.from_pretrained(model_id)
    tokenizer.pad_token = tokenizer.eos_token
    
    bnb_config = BitsAndBytesConfig(
        load_in_4bit=True,
        bnb_4bit_use_double_quant=True,
        bnb_4bit_quant_type="nf4",
        bnb_4bit_compute_dtype=torch.bfloat16
    )
    
    model = AutoModelForCausalLM.from_pretrained(
        model_id,
        quantization_config=bnb_config,
        device_map="auto"
    )
    model = prepare_model_for_kbit_training(model)
    
    lora_config = LoraConfig(
        r=16,
        lora_alpha=32,
        target_modules=["q_proj", "k_proj", "v_proj", "o_proj", "gate_proj", "up_proj", "down_proj"],
        lora_dropout=0.05,
        bias="none",
        task_type="CAUSAL_LM"
    )
    model = get_peft_model(model, lora_config)
    
    dataset = load_dataset("json", data_files={"train": train_file, "validation": val_file})
    
    def preprocess(sample):
        sample["text"] = format_instruction(sample)
        return sample
    
    dataset = dataset.map(preprocess)
    
    response_template = "\nLabel:"
    collator = DataCollatorForCompletionOnlyLM(response_template, tokenizer=tokenizer)
    
    training_args = TrainingArguments(
        output_dir=output_dir,
        per_device_train_batch_size=4,
        gradient_accumulation_steps=4,
        learning_rate=2e-4,
        logging_steps=10,
        num_train_epochs=3,
        evaluation_strategy="epoch",
        save_strategy="epoch",
        bf16=True,
        push_to_hub=False,
        report_to="none"
    )
    
    trainer = SFTTrainer(
        model=model,
        train_dataset=dataset["train"],
        eval_dataset=dataset["validation"],
        dataset_text_field="text",
        max_seq_length=1024,
        data_collator=collator,
        args=training_args,
    )
    
    trainer.train()
    trainer.model.save_pretrained(output_dir)
    print(f"Model saved to {output_dir}")

def run_evaluation(model_id: str, adapter_path: str, test_file: str):
    print(f"Evaluating PEFT model on {test_file}...")
    
    tokenizer = AutoTokenizer.from_pretrained(model_id)
    bnb_config = BitsAndBytesConfig(
        load_in_4bit=True,
        bnb_4bit_use_double_quant=True,
        bnb_4bit_quant_type="nf4",
        bnb_4bit_compute_dtype=torch.bfloat16
    )
    
    model = AutoModelForCausalLM.from_pretrained(
        model_id,
        quantization_config=bnb_config,
        device_map="auto"
    )
    from peft import PeftModel
    model = PeftModel.from_pretrained(model, adapter_path)
    model.eval()

    with open(test_file, "r") as f:
        test_samples = [json.loads(line) for line in f]

    LABELS = ["EXACT_MATCH", "PARTIAL_OR_NEGOTIABLE", "CONSTRAINT_VIOLATION", "IRRELEVANT"]
    preds = []
    labels = []
    
    for sample in tqdm(test_samples, desc="Evaluating"):
        prompt = f"You are a C2C marketplace expert. Classify the matching between the Buyer Request and the C2C Listing into one of: EXACT_MATCH, PARTIAL_OR_NEGOTIABLE, CONSTRAINT_VIOLATION, IRRELEVANT.\n\nBuyer Request: {sample['buyer_request']}\nC2C Listing: {sample['c2c_listing']}\nLabel:"
        
        inputs = tokenizer(prompt, return_tensors="pt").to(model.device)
        with torch.no_grad():
            outputs = model.generate(**inputs, max_new_tokens=10, pad_token_id=tokenizer.eos_token_id)
        
        response = tokenizer.decode(outputs[0][inputs.input_ids.shape[1]:], skip_special_tokens=True).strip().upper()
        
        pred = "UNKNOWN"
        for l in LABELS:
            if l in response:
                pred = l
                break
        preds.append(pred)
        labels.append(sample["target_label"])
    
    acc = accuracy_score(labels, preds)
    report = classification_report(labels, preds, target_names=LABELS + (["UNKNOWN"] if "UNKNOWN" in preds else []), output_dict=True)
    
    print(f"PEFT OOD Accuracy: {acc:.2%}")
    
    results = {
        "peft_metrics": {
            "accuracy": acc,
            "report": report
        }
    }
    
    # Load baseline metrics if available
    if os.path.exists("results/baseline_metrics.json"):
        with open("results/baseline_metrics.json", "r") as f:
            baseline = json.load(f)
        results["comparison"] = {
            "zero_shot_acc": baseline["zero_shot"]["accuracy"],
            "few_shot_acc": baseline["few_shot"]["accuracy"],
            "peft_acc": acc
        }
    
    with open("results/peft_vs_baseline.json", "w") as f:
        json.dump(results, f, indent=2)

if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--model_id", default="Qwen/Qwen2.5-7B-Instruct")
    parser.add_argument("--train_file", default="data/train.jsonl")
    parser.add_argument("--val_file", default="data/val.jsonl")
    parser.add_argument("--test_file", default="data/test_ood.jsonl")
    parser.add_argument("--output_dir", default="models/specdistill-qwen7b-lora")
    parser.add_argument("--eval_only", action="store_true")
    args = parser.parse_args()

    if not args.eval_only:
        if os.path.exists(args.train_file):
            run_training(args.model_id, args.train_file, args.val_file, args.output_dir)
        else:
            print(f"Train file {args.train_file} not found. Skipping training.")

    if os.path.exists(args.test_file):
        run_evaluation(args.model_id, args.output_dir, args.test_file)
    else:
        # Fallback to dryrun if exists
        dry_run_test = "data/test_ood_dryrun.jsonl"
        if os.path.exists(dry_run_test):
            run_evaluation(args.model_id, args.output_dir, dry_run_test)
        else:
            print("No test file found for evaluation.")
