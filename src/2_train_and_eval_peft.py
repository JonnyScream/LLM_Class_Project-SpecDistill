import argparse
import gc
import json
import os
import shutil
import time
import torch
from datasets import load_dataset
from peft import LoraConfig, PeftModel, get_peft_model, prepare_model_for_kbit_training
from sklearn.metrics import accuracy_score, classification_report, confusion_matrix
from tqdm import tqdm
from transformers import AutoModelForCausalLM, AutoTokenizer, BitsAndBytesConfig, TrainerCallback
from trl import SFTConfig, SFTTrainer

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


def load_base_model(model_id: str, for_training: bool = True):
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
    tokenizer.padding_side = "right" if for_training else "left"

    model = AutoModelForCausalLM.from_pretrained(
        model_id,
        quantization_config=bnb_config,
        device_map={"": 0},
        dtype=torch.bfloat16,
    )
    if for_training:
        model.config.use_cache = False
        model = prepare_model_for_kbit_training(model)
    else:
        model.eval()
    return model, tokenizer


def format_chat_example(example: dict) -> dict:
    user_content = f"Buyer Request: {example['buyer_request']}\nC2C Listing: {example['c2c_listing']}\nLabel:"
    return {
        "messages": [
            {"role": "system", "content": SYS_PROMPT},
            {"role": "user", "content": user_content},
            {"role": "assistant", "content": example["target_label"]},
        ]
    }


def evaluate_model(model, tokenizer, samples: list[dict], batch_size: int = 4, desc: str = "Eval") -> dict:
    model.eval()
    orig_padding = tokenizer.padding_side
    tokenizer.padding_side = "left"

    if samples and torch.cuda.is_available():
        warm_msgs = [
            {"role": "system", "content": SYS_PROMPT},
            {
                "role": "user",
                "content": f"Buyer Request: {samples[0]['buyer_request']}\nC2C Listing: {samples[0]['c2c_listing']}\nLabel:",
            },
        ]
        warm_prompt = tokenizer.apply_chat_template(warm_msgs, tokenize=False, add_generation_prompt=True)
        warm_in = tokenizer([warm_prompt], return_tensors="pt", truncation=True, max_length=512).to(model.device)
        with torch.inference_mode():
            _ = model.generate(**warm_in, max_new_tokens=30, do_sample=False, pad_token_id=tokenizer.pad_token_id)
        torch.cuda.synchronize()

    preds, golds, per_trap = [], [], {}
    total_infer_sec = 0.0

    for i in tqdm(range(0, len(samples), batch_size), desc=desc):
        batch = samples[i : i + batch_size]
        prompts = []
        for s in batch:
            msgs = [
                {"role": "system", "content": SYS_PROMPT},
                {
                    "role": "user",
                    "content": f"Buyer Request: {s['buyer_request']}\nC2C Listing: {s['c2c_listing']}\nLabel:",
                },
            ]
            prompts.append(tokenizer.apply_chat_template(msgs, tokenize=False, add_generation_prompt=True))
            golds.append(s["target_label"])

        inputs = tokenizer(prompts, return_tensors="pt", padding=True, truncation=True, max_length=512).to(model.device)
        in_len = inputs.input_ids.shape[1]

        if torch.cuda.is_available():
            torch.cuda.synchronize()
        t0 = time.perf_counter()
        with torch.inference_mode():
            outputs = model.generate(
                **inputs,
                max_new_tokens=30,
                do_sample=False,
                pad_token_id=tokenizer.pad_token_id,
            )
        if torch.cuda.is_available():
            torch.cuda.synchronize()
        total_infer_sec += time.perf_counter() - t0

        for s, seq in zip(batch, outputs):
            raw = tokenizer.decode(seq[in_len:], skip_special_tokens=True).strip().upper()
            pred = next((lbl for lbl in LABELS if lbl in raw), "UNKNOWN")
            preds.append(pred)
            trap = s.get("trap_type", "general")
            per_trap.setdefault(trap, {"correct": 0, "total": 0})
            per_trap[trap]["total"] += 1
            if pred == s["target_label"]:
                per_trap[trap]["correct"] += 1

    tokenizer.padding_side = orig_padding

    acc = accuracy_score(golds, preds)
    unknown_rate = preds.count("UNKNOWN") / max(len(preds), 1)
    all_labels = LABELS + (["UNKNOWN"] if "UNKNOWN" in preds else [])
    report = classification_report(golds, preds, labels=all_labels, output_dict=True, zero_division=0)
    cm = confusion_matrix(golds, preds, labels=LABELS).tolist()
    trap_acc = {k: round(v["correct"] / max(v["total"], 1), 4) for k, v in per_trap.items()}
    sec_per_sample = total_infer_sec / max(len(samples), 1)

    return {
        "accuracy": acc,
        "macro_f1": report["macro avg"]["f1-score"],
        "unknown_rate": unknown_rate,
        "latency_sec_per_sample": sec_per_sample,
        "latency_ms_per_sample": round(sec_per_sample * 1000.0, 2),
        "confusion_matrix_labels": LABELS,
        "confusion_matrix": cm,
        "per_trap_accuracy": trap_acc,
        "report": report,
    }


class BestValAndHistoryCallback(TrainerCallback):
    def __init__(self, model, tokenizer, val_samples, output_dir, batch_size=4):
        self.model = model
        self.tokenizer = tokenizer
        self.val_samples = val_samples
        self.output_dir = output_dir
        self.best_dir = os.path.join(output_dir, "best_adapter")
        self.state_file = os.path.join(output_dir, "best_val_state.json")
        self.batch_size = batch_size
        self.history = []
        self.best_eval_loss = float("inf")

        if os.path.exists(self.state_file):
            try:
                with open(self.state_file, "r", encoding="utf-8") as f:
                    saved = json.load(f)
                self.best_eval_loss = float(saved.get("best_eval_loss", float("inf")))
                self.history = saved.get("history", [])
            except Exception:
                pass

    def on_evaluate(self, args, state, control, metrics=None, **kwargs):
        epoch_num = round(float(state.epoch or 0.0), 2)
        eval_loss = metrics.get("eval_loss") if metrics else None
        train_loss = None
        for entry in reversed(state.log_history):
            if "loss" in entry:
                train_loss = entry["loss"]
                break

        val_res = evaluate_model(
            self.model,
            self.tokenizer,
            self.val_samples,
            batch_size=self.batch_size,
            desc=f"Val Epoch {epoch_num}",
        )
        self.model.train()
        self.model.config.use_cache = False

        is_best = False
        if eval_loss is not None and eval_loss < self.best_eval_loss:
            self.best_eval_loss = float(eval_loss)
            is_best = True
            os.makedirs(self.best_dir, exist_ok=True)
            self.model.save_pretrained(self.best_dir)
            self.tokenizer.save_pretrained(self.best_dir)

        record = {
            "epoch": epoch_num,
            "step": int(state.global_step),
            "train_loss": train_loss,
            "eval_loss": eval_loss,
            "is_best_val_loss": is_best,
            "val_accuracy": val_res["accuracy"],
            "val_macro_f1": val_res["macro_f1"],
            "val_unknown_rate": val_res["unknown_rate"],
        }
        self.history.append(record)
        print(
            f"\n[EPOCH {epoch_num} VAL] Loss: {eval_loss:.4f} {'(NEW BEST)' if is_best else ''} | "
            f"Acc: {val_res['accuracy']:.2%} | Macro-F1: {val_res['macro_f1']:.4f} | "
            f"UNKNOWN: {val_res['unknown_rate']:.2%}"
        )

        os.makedirs("results", exist_ok=True)
        os.makedirs(self.output_dir, exist_ok=True)
        with open("results/training_history.json", "w", encoding="utf-8") as f:
            json.dump(self.history, f, indent=2)
        with open(self.state_file, "w", encoding="utf-8") as f:
            json.dump({"best_eval_loss": self.best_eval_loss, "history": self.history}, f, indent=2)


def find_latest_checkpoint(output_dir: str):
    if not os.path.isdir(output_dir):
        return None
    ckpts = []
    for name in os.listdir(output_dir):
        if name.startswith("checkpoint-"):
            try:
                step = int(name.split("-")[-1])
                ckpts.append((step, os.path.join(output_dir, name)))
            except ValueError:
                pass
    if not ckpts:
        return None
    ckpts.sort(key=lambda x: x[0])
    return ckpts[-1][1]


def run_training(
    model_id: str,
    train_file: str,
    val_file: str,
    output_dir: str,
    eval_batch_size: int = 4,
    resume: bool = False,
    save_steps: int = 5,
):
    model, tokenizer = load_base_model(model_id, for_training=True)

    lora_config = LoraConfig(
        r=16,
        lora_alpha=32,
        target_modules=["q_proj", "k_proj", "v_proj", "o_proj", "gate_proj", "up_proj", "down_proj"],
        lora_dropout=0.05,
        bias="none",
        task_type="CAUSAL_LM",
    )
    model = get_peft_model(model, lora_config)
    model.print_trainable_parameters()

    ds = load_dataset("json", data_files={"train": train_file, "validation": val_file})
    train_ds = ds["train"].map(format_chat_example, remove_columns=ds["train"].column_names)
    val_ds = ds["validation"].map(format_chat_example, remove_columns=ds["validation"].column_names)

    with open(val_file, "r", encoding="utf-8") as f:
        val_samples = [json.loads(line) for line in f if line.strip()]

    num_epochs = 2
    per_device_bs = 1
    grad_accum = 16
    total_steps = max(1, (len(train_ds) // (per_device_bs * grad_accum)) * num_epochs)
    warmup_steps = max(1, int(0.05 * total_steps))

    sft_config = SFTConfig(
        output_dir=output_dir,
        per_device_train_batch_size=per_device_bs,
        per_device_eval_batch_size=per_device_bs,
        gradient_accumulation_steps=grad_accum,
        gradient_checkpointing=True,
        gradient_checkpointing_kwargs={"use_reentrant": False},
        optim="paged_adamw_8bit",
        learning_rate=2e-4,
        lr_scheduler_type="cosine",
        warmup_steps=warmup_steps,
        num_train_epochs=num_epochs,
        max_length=352,
        bf16=True,
        logging_steps=10,
        eval_strategy="epoch",
        save_strategy="steps",
        save_steps=save_steps,
        save_total_limit=2,
        load_best_model_at_end=False,
        completion_only_loss=True,
        report_to="none",
    )

    val_callback = BestValAndHistoryCallback(model, tokenizer, val_samples, output_dir, batch_size=eval_batch_size)

    trainer = SFTTrainer(
        model=model,
        args=sft_config,
        train_dataset=train_ds,
        eval_dataset=val_ds,
        processing_class=tokenizer,
        callbacks=[val_callback],
    )

    resume_ckpt = find_latest_checkpoint(output_dir) if resume else None
    if resume_ckpt:
        print(f"Resuming QLoRA training from {resume_ckpt} (total_steps={total_steps})...")
    else:
        print(f"Starting fast 8GB-VRAM QLoRA fine-tuning (total_steps={total_steps}, save_steps={save_steps})...")

    trainer.train(resume_from_checkpoint=resume_ckpt)

    best_dir = os.path.join(output_dir, "best_adapter")
    if os.path.isdir(best_dir) and os.listdir(best_dir):
        print(f"Copying best validation adapter (eval_loss={val_callback.best_eval_loss:.4f}) -> {output_dir}")
        for fname in os.listdir(best_dir):
            src_f = os.path.join(best_dir, fname)
            dst_f = os.path.join(output_dir, fname)
            if os.path.isfile(src_f):
                shutil.copy2(src_f, dst_f)
    else:
        trainer.model.save_pretrained(output_dir)
        tokenizer.save_pretrained(output_dir)

    print(f"Saved best QLoRA adapter to {output_dir}")

    del trainer, model
    gc.collect()
    torch.cuda.empty_cache()


def run_final_eval(model_id: str, adapter_dir: str, test_file: str, batch_size: int):
    if not os.path.exists(test_file):
        raise FileNotFoundError(f"OOD test file not found: {test_file}")

    with open(test_file, "r", encoding="utf-8") as f:
        samples = [json.loads(line) for line in f if line.strip()]
    if not samples:
        raise ValueError(f"{test_file} is empty.")

    base_model, tokenizer = load_base_model(model_id, for_training=False)
    model = PeftModel.from_pretrained(base_model, adapter_dir)
    model.eval()

    peft_res = evaluate_model(model, tokenizer, samples, batch_size=batch_size, desc="Eval SpecDistill QLoRA")

    os.makedirs("results", exist_ok=True)
    comparison = {"specdistill_qlora": peft_res}

    if os.path.exists("results/baseline_metrics.json"):
        with open("results/baseline_metrics.json", "r", encoding="utf-8") as f:
            baselines = json.load(f)
        comparison["zero_shot"] = baselines.get("zero_shot", {})
        comparison["few_shot"] = baselines.get("few_shot", {})

    with open("results/peft_vs_baseline.json", "w", encoding="utf-8") as f:
        json.dump(comparison, f, indent=2)

    print("\n================ FINAL OOD COMPARISON (n={}) ================".format(len(samples)))
    if "zero_shot" in comparison and comparison["zero_shot"]:
        zs = comparison["zero_shot"]
        print(
            f"[ZERO-SHOT BASELINE] Acc: {zs['accuracy']:.2%} | Macro-F1: {zs['macro_f1']:.4f} | "
            f"UNKNOWN: {zs['unknown_rate']:.2%} | Latency: {zs.get('latency_sec_per_sample', 0)*1000:.1f} ms/pair"
        )
    if "few_shot" in comparison and comparison["few_shot"]:
        fs = comparison["few_shot"]
        print(
            f"[FEW-SHOT BASELINE ] Acc: {fs['accuracy']:.2%} | Macro-F1: {fs['macro_f1']:.4f} | "
            f"UNKNOWN: {fs['unknown_rate']:.2%} | Latency: {fs.get('latency_sec_per_sample', 0)*1000:.1f} ms/pair"
        )
    print(
        f"[SPECDISTILL QLORA ] Acc: {peft_res['accuracy']:.2%} | Macro-F1: {peft_res['macro_f1']:.4f} | "
        f"UNKNOWN: {peft_res['unknown_rate']:.2%} | Latency: {peft_res['latency_ms_per_sample']:.1f} ms/pair"
    )
    print("===============================================================")
    print("Saved complete comparison to results/peft_vs_baseline.json")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--model_id", default="Qwen/Qwen2.5-7B-Instruct")
    parser.add_argument("--train_file", default="data/train.jsonl")
    parser.add_argument("--val_file", default="data/val.jsonl")
    parser.add_argument("--test_file", default="data/test_ood.jsonl")
    parser.add_argument("--output_dir", default="models/specdistill-qwen2.5-7b-qlora")
    parser.add_argument("--batch_size", type=int, default=4)
    parser.add_argument("--save_steps", type=int, default=5)
    parser.add_argument("--eval_only", action="store_true")
    parser.add_argument("--resume", action="store_true")
    args = parser.parse_args()

    if not args.eval_only:
        run_training(
            args.model_id,
            args.train_file,
            args.val_file,
            args.output_dir,
            eval_batch_size=args.batch_size,
            resume=args.resume,
            save_steps=args.save_steps,
        )
    run_final_eval(args.model_id, args.output_dir, args.test_file, args.batch_size)
