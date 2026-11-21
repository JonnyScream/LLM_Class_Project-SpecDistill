import argparse
import gc
import json
import os
import torch
from collections import defaultdict
from datasets import load_dataset
from transformers import AutoModelForCausalLM, AutoTokenizer, BitsAndBytesConfig
from peft import LoraConfig, PeftModel
from trl import SFTTrainer, SFTConfig
from sklearn.metrics import accuracy_score, classification_report, confusion_matrix
from tqdm import tqdm

LABELS = ["EXACT_MATCH", "PARTIAL_OR_NEGOTIABLE", "CONSTRAINT_VIOLATION", "IRRELEVANT"]

SYS_PROMPT = (
    "You are a strict C2C marketplace constraint-matching classifier. "
    "Classify the pair of [Buyer Request] and [C2C Listing] into EXACTLY ONE label:\n"
    "- EXACT_MATCH: Satisfies ALL buyer constraints.\n"
    "- PARTIAL_OR_NEGOTIABLE: Core item fits, no hard violation, but price slightly over (flexible) or detail missing.\n"
    "- CONSTRAINT_VIOLATION: Same item type, but explicitly or implicitly violates a hard buyer constraint.\n"
    "- IRRELEVANT: Different product or accessory only.\n"
    "Output ONLY the exact label name and nothing else."
)


def build_prompt_text(tokenizer, buyer_request: str, c2c_listing: str) -> str:
    messages = [
        {"role": "system", "content": SYS_PROMPT},
        {"role": "user", "content": f"Buyer Request: {buyer_request}\nC2C Listing: {c2c_listing}\nLabel:"},
    ]
    return tokenizer.apply_chat_template(messages, tokenize=False, add_generation_prompt=True)


def run_training(model_id: str, train_file: str, val_file: str, output_dir: str):
    print(f"Starting 8GB-VRAM QLoRA PEFT training on {model_id}...")

    tokenizer = AutoTokenizer.from_pretrained(model_id)
    if tokenizer.pad_token is None:
        tokenizer.pad_token = tokenizer.eos_token
    tokenizer.padding_side = "right"

    bnb_config = BitsAndBytesConfig(
        load_in_4bit=True,
        bnb_4bit_use_double_quant=True,
        bnb_4bit_quant_type="nf4",
        bnb_4bit_compute_dtype=torch.bfloat16,
    )

    model = AutoModelForCausalLM.from_pretrained(
        model_id,
        quantization_config=bnb_config,
        device_map="auto",
        dtype=torch.bfloat16,
    )
    model.config.use_cache = False

    lora_config = LoraConfig(
        r=16,
        lora_alpha=32,
        target_modules=["q_proj", "k_proj", "v_proj", "o_proj", "gate_proj", "up_proj", "down_proj"],
        lora_dropout=0.05,
        bias="none",
        task_type="CAUSAL_LM",
    )

    raw_ds = load_dataset("json", data_files={"train": train_file, "validation": val_file})

    def to_prompt_completion(sample):
        return {
            "prompt": build_prompt_text(tokenizer, sample["buyer_request"], sample["c2c_listing"]),
            "completion": f" {sample['target_label']}{tokenizer.eos_token}",
        }

    train_ds = raw_ds["train"].map(to_prompt_completion, remove_columns=raw_ds["train"].column_names)
    val_ds = raw_ds["validation"].map(to_prompt_completion, remove_columns=raw_ds["validation"].column_names)

    sft_config = SFTConfig(
        output_dir=output_dir,
        per_device_train_batch_size=2,
        per_device_eval_batch_size=2,
        gradient_accumulation_steps=8,
        gradient_checkpointing=True,
        gradient_checkpointing_kwargs={"use_reentrant": False},
        optim="paged_adamw_8bit",
        learning_rate=2e-4,
        lr_scheduler_type="cosine",
        warmup_ratio=0.05,
        num_train_epochs=3,
        max_length=512,
        bf16=True,
        logging_steps=15,
        eval_strategy="epoch",
        save_strategy="epoch",
        load_best_model_at_end=True,
        metric_for_best_model="eval_loss",
        save_total_limit=1,
        completion_only_loss=True,
        report_to="none",
    )

    trainer = SFTTrainer(
        model=model,
        args=sft_config,
        train_dataset=train_ds,
        eval_dataset=val_ds,
        processing_class=tokenizer,
        peft_config=lora_config,
    )

    trainer.train()
    trainer.model.save_pretrained(output_dir)
    tokenizer.save_pretrained(output_dir)
    print(f"Best LoRA adapter saved to {output_dir}")

    del trainer, model
    gc.collect()
    torch.cuda.empty_cache()


def run_evaluation(model_id: str, adapter_path: str, test_file: str, batch_size: int = 4):
    print(f"Evaluating PEFT model ({adapter_path}) on {test_file}...")

    tokenizer = AutoTokenizer.from_pretrained(model_id)
    if tokenizer.pad_token is None:
        tokenizer.pad_token = tokenizer.eos_token
    tokenizer.padding_side = "left"

    bnb_config = BitsAndBytesConfig(
        load_in_4bit=True,
        bnb_4bit_use_double_quant=True,
        bnb_4bit_quant_type="nf4",
        bnb_4bit_compute_dtype=torch.bfloat16,
    )

    base_model = AutoModelForCausalLM.from_pretrained(
        model_id,
        quantization_config=bnb_config,
        device_map="auto",
        dtype=torch.bfloat16,
    )
    model = PeftModel.from_pretrained(base_model, adapter_path)
    model.eval()

    with open(test_file, "r", encoding="utf-8") as f:
        test_samples = [json.loads(line) for line in f]

    preds, golds = [], []
    trap_stats = defaultdict(lambda: {"correct": 0, "total": 0})

    for i in tqdm(range(0, len(test_samples), batch_size), desc="Evaluating OOD PEFT"):
        batch = test_samples[i : i + batch_size]
        prompts = [build_prompt_text(tokenizer, s["buyer_request"], s["c2c_listing"]) for s in batch]
        inputs = tokenizer(prompts, return_tensors="pt", padding=True, truncation=True, max_length=512).to(model.device)
        input_len = inputs.input_ids.shape[1]

        with torch.no_grad():
            outputs = model.generate(
                **inputs,
                max_new_tokens=15,
                do_sample=False,
                pad_token_id=tokenizer.pad_token_id,
            )

        for s, seq in zip(batch, outputs):
            resp = tokenizer.decode(seq[input_len:], skip_special_tokens=True).strip().upper()
            pred = next((lbl for lbl in LABELS if lbl in resp), "UNKNOWN")
            gold = s["target_label"]
            preds.append(pred)
            golds.append(gold)

            trap = s.get("trap_type", "general")
            trap_stats[trap]["total"] += 1
            if pred == gold:
                trap_stats[trap]["correct"] += 1

    acc = accuracy_score(golds, preds)
    unknown_rate = preds.count("UNKNOWN") / len(preds)
    all_labels = LABELS + (["UNKNOWN"] if "UNKNOWN" in preds else [])
    report = classification_report(golds, preds, labels=all_labels, output_dict=True, zero_division=0)
    cm = confusion_matrix(golds, preds, labels=LABELS).tolist()

    trap_breakdown = {
        k: {"accuracy": v["correct"] / v["total"], "correct": v["correct"], "total": v["total"]}
        for k, v in trap_stats.items()
    }

    print(f"\n[SpecDistill-QLoRA OOD] Accuracy: {acc:.2%} | Macro-F1: {report['macro avg']['f1-score']:.4f} | UNKNOWN Rate: {unknown_rate:.2%}")
    for trap, stats in trap_breakdown.items():
        print(f"  - Trap '{trap}': {stats['accuracy']:.2%} ({stats['correct']}/{stats['total']})")

    os.makedirs("results", exist_ok=True)
    results = {
        "peft_metrics": {
            "accuracy": acc,
            "macro_f1": report["macro avg"]["f1-score"],
            "unknown_rate": unknown_rate,
            "confusion_matrix_labels": LABELS,
            "confusion_matrix": cm,
            "trap_type_breakdown": trap_breakdown,
            "report": report,
        }
    }

    if os.path.exists("results/baseline_metrics.json"):
        with open("results/baseline_metrics.json", "r", encoding="utf-8") as f:
            baseline = json.load(f)
        results["comparison"] = {
            "zero_shot_acc": baseline["zero_shot"]["accuracy"],
            "few_shot_acc": baseline["few_shot"]["accuracy"],
            "peft_acc": acc,
            "gain_over_zero_shot": acc - baseline["zero_shot"]["accuracy"],
        }

    with open("results/peft_vs_baseline.json", "w", encoding="utf-8") as f:
        json.dump(results, f, indent=2)
    print("Saved full comparison report to results/peft_vs_baseline.json")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--model_id", default="Qwen/Qwen2.5-7B-Instruct")
    parser.add_argument("--train_file", default="data/train.jsonl")
    parser.add_argument("--val_file", default="data/val.jsonl")
    parser.add_argument("--test_file", default="data/test_ood.jsonl")
    parser.add_argument("--output_dir", default="models/specdistill-qwen7b-lora")
    parser.add_argument("--eval_only", action="store_true")
    parser.add_argument("--batch_size", type=int, default=4)
    args = parser.parse_args()

    if not args.eval_only:
        if not os.path.exists(args.train_file):
            raise FileNotFoundError(f"Train file {args.train_file} not found. Run Script 1 with --mode full first.")
        run_training(args.model_id, args.train_file, args.val_file, args.output_dir)

    target_test = args.test_file if os.path.exists(args.test_file) else "data/test_ood_dryrun.jsonl"
    run_evaluation(args.model_id, args.output_dir, target_test, args.batch_size)
