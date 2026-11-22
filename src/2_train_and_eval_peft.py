import argparse
import gc
import json
import os
import time
from collections import defaultdict
import torch
from datasets import load_dataset
from transformers import AutoModelForCausalLM, AutoTokenizer, BitsAndBytesConfig, TrainerCallback
from peft import LoraConfig, PeftModel
from trl import SFTTrainer, SFTConfig
from sklearn.metrics import accuracy_score, classification_report, confusion_matrix
from tqdm import tqdm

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


def build_prompt_text(tokenizer, buyer_request: str, c2c_listing: str) -> str:
    messages = [
        {"role": "system", "content": SYS_PROMPT},
        {"role": "user", "content": f"Buyer Request: {buyer_request}\nC2C Listing: {c2c_listing}\nLabel:"},
    ]
    return tokenizer.apply_chat_template(messages, tokenize=False, add_generation_prompt=True)


def evaluate_samples(model, tokenizer, samples: list[dict], batch_size: int = 4, desc: str = "Evaluating"):
    orig_padding_side = tokenizer.padding_side
    tokenizer.padding_side = "left"
    model.eval()

    preds, golds, unknown_raw = [], [], []
    trap_stats = defaultdict(lambda: {"correct": 0, "total": 0})

    # Warmup single batch for accurate latency measurement
    if samples:
        warm_prompts = [build_prompt_text(tokenizer, samples[0]["buyer_request"], samples[0]["c2c_listing"])]
        warm_inputs = tokenizer(warm_prompts, return_tensors="pt", padding=True, truncation=True, max_length=512).to(model.device)
        with torch.no_grad():
            _ = model.generate(**warm_inputs, max_new_tokens=30, do_sample=False, pad_token_id=tokenizer.pad_token_id)
        if torch.cuda.is_available():
            torch.cuda.synchronize()

    t0 = time.perf_counter()
    for i in tqdm(range(0, len(samples), batch_size), desc=desc):
        batch = samples[i : i + batch_size]
        prompts = [build_prompt_text(tokenizer, s["buyer_request"], s["c2c_listing"]) for s in batch]
        inputs = tokenizer(prompts, return_tensors="pt", padding=True, truncation=True, max_length=512).to(model.device)
        input_len = inputs.input_ids.shape[1]

        with torch.no_grad():
            outputs = model.generate(
                **inputs,
                max_new_tokens=30,
                do_sample=False,
                pad_token_id=tokenizer.pad_token_id,
            )

        for s, seq in zip(batch, outputs):
            resp = tokenizer.decode(seq[input_len:], skip_special_tokens=True).strip().upper()
            pred = next((lbl for lbl in LABELS if lbl in resp), "UNKNOWN")
            if pred == "UNKNOWN":
                unknown_raw.append(resp)
            gold = s["target_label"]
            preds.append(pred)
            golds.append(gold)

            trap = s.get("trap_type", "general")
            trap_stats[trap]["total"] += 1
            if pred == gold:
                trap_stats[trap]["correct"] += 1

    if torch.cuda.is_available():
        torch.cuda.synchronize()
    elapsed_sec = time.perf_counter() - t0

    tokenizer.padding_side = orig_padding_side

    acc = float(accuracy_score(golds, preds))
    unknown_rate = float(preds.count("UNKNOWN") / max(len(preds), 1))
    all_labels = LABELS + (["UNKNOWN"] if "UNKNOWN" in preds else [])
    report = classification_report(golds, preds, labels=all_labels, output_dict=True, zero_division=0)
    cm = confusion_matrix(golds, preds, labels=LABELS).tolist()
    latency_sec = elapsed_sec / max(len(samples), 1)

    trap_breakdown = {
        k: {"accuracy": v["correct"] / v["total"], "correct": v["correct"], "total": v["total"]}
        for k, v in trap_stats.items()
    }

    return {
        "accuracy": acc,
        "macro_f1": float(report["macro avg"]["f1-score"]),
        "unknown_rate": unknown_rate,
        "unknown_samples": unknown_raw[:10],
        "latency_sec_per_sample": latency_sec,
        "latency_ms_per_sample": latency_sec * 1000.0,
        "confusion_matrix_labels": LABELS,
        "confusion_matrix": cm,
        "trap_type_breakdown": trap_breakdown,
        "report": report,
    }


class EpochMacroF1Callback(TrainerCallback):
    """Logs per-epoch validation Macro-F1 & Accuracy alongside cross-entropy loss."""

    def __init__(self, val_samples: list[dict], tokenizer, batch_size: int = 4):
        self.val_samples = val_samples
        self.tokenizer = tokenizer
        self.batch_size = batch_size
        self.epoch_history = []
        self.train_loss_history = []

    def on_log(self, args, state, control, logs=None, **kwargs):
        if logs and "loss" in logs:
            self.train_loss_history.append({
                "step": int(state.global_step),
                "epoch": round(float(state.epoch or 0.0), 3),
                "train_loss": float(logs["loss"]),
                "learning_rate": float(logs.get("learning_rate", 0.0)),
            })

    def on_evaluate(self, args, state, control, model=None, metrics=None, **kwargs):
        if model is None or not self.val_samples:
            return
        eval_metrics = evaluate_samples(
            model,
            self.tokenizer,
            self.val_samples,
            batch_size=self.batch_size,
            desc=f"Val Macro-F1 (Epoch {state.epoch:.1f})",
        )
        model.train()

        entry = {
            "epoch": round(float(state.epoch or 0.0), 2),
            "step": int(state.global_step),
            "eval_loss": float(metrics.get("eval_loss", 0.0)) if metrics else None,
            "val_accuracy": eval_metrics["accuracy"],
            "val_macro_f1": eval_metrics["macro_f1"],
            "val_unknown_rate": eval_metrics["unknown_rate"],
        }
        self.epoch_history.append(entry)
        print(
            f"\n[Epoch {entry['epoch']:.1f}] Eval Loss: {entry['eval_loss']:.4f} | "
            f"Val Acc: {entry['val_accuracy']:.2%} | Val Macro-F1: {entry['val_macro_f1']:.4f} | "
            f"UNKNOWN: {entry['val_unknown_rate']:.2%}"
        )


def run_training(model_id: str, train_file: str, val_file: str, output_dir: str, eval_batch_size: int = 4):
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
    with open(val_file, "r", encoding="utf-8") as f:
        val_samples = [json.loads(line) for line in f if line.strip()]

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

    f1_callback = EpochMacroF1Callback(val_samples=val_samples, tokenizer=tokenizer, batch_size=eval_batch_size)

    trainer = SFTTrainer(
        model=model,
        args=sft_config,
        train_dataset=train_ds,
        eval_dataset=val_ds,
        processing_class=tokenizer,
        peft_config=lora_config,
        callbacks=[f1_callback],
    )

    trainer.train()
    trainer.model.save_pretrained(output_dir)
    tokenizer.save_pretrained(output_dir)
    print(f"Best LoRA adapter saved to {output_dir}")

    os.makedirs("results", exist_ok=True)
    history_payload = {
        "model_id": model_id,
        "train_samples": len(train_ds),
        "val_samples": len(val_ds),
        "epoch_validation_metrics": f1_callback.epoch_history,
        "train_loss_curve": f1_callback.train_loss_history,
    }
    with open("results/training_history.json", "w", encoding="utf-8") as f:
        json.dump(history_payload, f, indent=2)
    print("Saved per-epoch validation Macro-F1 & loss curves to results/training_history.json")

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
        test_samples = [json.loads(line) for line in f if line.strip()]

    peft_metrics = evaluate_samples(model, tokenizer, test_samples, batch_size=batch_size, desc="Evaluating OOD PEFT")

    print(
        f"\n[SpecDistill-QLoRA OOD] Accuracy: {peft_metrics['accuracy']:.2%} | "
        f"Macro-F1: {peft_metrics['macro_f1']:.4f} | "
        f"UNKNOWN Rate: {peft_metrics['unknown_rate']:.2%} | "
        f"Latency: {peft_metrics['latency_ms_per_sample']:.1f} ms/pair"
    )
    for trap, stats in peft_metrics["trap_type_breakdown"].items():
        print(f"  - Trap '{trap[:55]}': {stats['accuracy']:.2%} ({stats['correct']}/{stats['total']})")

    os.makedirs("results", exist_ok=True)
    results = {
        "test_file": test_file,
        "n_test_samples": len(test_samples),
        "peft_metrics": peft_metrics,
    }

    if os.path.exists("results/baseline_metrics.json"):
        with open("results/baseline_metrics.json", "r", encoding="utf-8") as f:
            baseline = json.load(f)
        zs = baseline.get("zero_shot", {})
        fs = baseline.get("few_shot", {})
        results["comparison"] = {
            "zero_shot": {
                "accuracy": zs.get("accuracy"),
                "macro_f1": zs.get("macro_f1"),
                "unknown_rate": zs.get("unknown_rate"),
                "latency_ms_per_sample": (zs.get("latency_sec_per_sample", 0.0) * 1000.0),
            },
            "few_shot": {
                "accuracy": fs.get("accuracy"),
                "macro_f1": fs.get("macro_f1"),
                "unknown_rate": fs.get("unknown_rate"),
                "latency_ms_per_sample": (fs.get("latency_sec_per_sample", 0.0) * 1000.0),
            },
            "specdistill_qlora": {
                "accuracy": peft_metrics["accuracy"],
                "macro_f1": peft_metrics["macro_f1"],
                "unknown_rate": peft_metrics["unknown_rate"],
                "latency_ms_per_sample": peft_metrics["latency_ms_per_sample"],
            },
            "gain_over_zero_shot_acc": peft_metrics["accuracy"] - zs.get("accuracy", 0.0),
            "gain_over_few_shot_acc": peft_metrics["accuracy"] - fs.get("accuracy", 0.0),
            "gain_over_zero_shot_macro_f1": peft_metrics["macro_f1"] - zs.get("macro_f1", 0.0),
            "gain_over_few_shot_macro_f1": peft_metrics["macro_f1"] - fs.get("macro_f1", 0.0),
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
            raise FileNotFoundError(f"Train file {args.train_file} not found. Run Script 1 with --mode full --stage generate first.")
        run_training(args.model_id, args.train_file, args.val_file, args.output_dir, eval_batch_size=args.batch_size)

    target_test = args.test_file if os.path.exists(args.test_file) else "data/test_ood_dryrun.jsonl"
    run_evaluation(args.model_id, args.output_dir, target_test, args.batch_size)
