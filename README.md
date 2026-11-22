# SpecDistill

Distilling Implicit Product-Specification Reasoning into Compact LLMs for Unstructured C2C Search.

## Overview
SpecDistill is a 100% local, zero-API-cost pipeline engineered for an **NVIDIA RTX 4070 Laptop GPU (8GB VRAM)**. It uses a cross-family Teacher LLM (`meta-llama/Llama-3.1-8B-Instruct` in 4-bit NF4) to synthesize multi-constraint C2C marketplace pairs across strict In-Domain and Out-of-Distribution (OOD) splits, and fine-tunes a compact Student LLM (`Qwen/Qwen2.5-7B-Instruct`) using PEFT (QLoRA).

## Repository Structure
- `data/`: Synthetic datasets (`train.jsonl`, `val.jsonl`, `test_ood.jsonl`, `test_ood_dryrun.jsonl`) and human verification sheet (`human_eval_subset.csv`).
- `src/`: Core Python scripts:
  - `1_generate_and_eval_baselines.py`: Local Teacher data generation, Pydantic/consistency filtering, TF-IDF anti-shortcut gate, Cohen's Kappa calculation, and Zero-Shot/Few-Shot baseline evaluation.
  - `2_train_and_eval_peft.py`: 8GB-safe QLoRA SFT fine-tuning (`r=16, alpha=32`) with per-epoch validation Macro-F1 logging and OOD comparison reporting.
- `results/`: Metric logs (`baseline_metrics.json`, `data_quality_report.json`, `human_kappa.json`, `training_history.json`, `peft_vs_baseline.json`).
- `models/`: Saved LoRA adapters (`models/specdistill-qwen7b-lora`).

## Setup
1. Install dependencies:
   ```bash
   pip install -r requirements.txt
   ```
2. Log in to Hugging Face CLI (for gated Llama-3.1 weights):
   ```bash
   huggingface-cli login
   ```

## Execution Pipeline (Single-Model-in-VRAM Isolation)

### 1. Dry-Run Calibration (60 OOD Samples)
```bash
python src/1_generate_and_eval_baselines.py --mode dry_run --stage generate --batch_size 4
python src/1_generate_and_eval_baselines.py --mode dry_run --stage eval_baseline --batch_size 4
```

### 2. Full Dataset Generation (2,000 Train / 300 Val / 400 OOD Test)
```bash
python src/1_generate_and_eval_baselines.py --mode full --stage generate --batch_size 4
```

### 3. Full OOD Baseline Evaluation (Zero-Shot & 4-Shot)
```bash
python src/1_generate_and_eval_baselines.py --mode full --stage eval_baseline --batch_size 4
```

### 4. Human Labeling Audit & Cohen's Kappa (`>= 0.85`)
Fill in the `human_label` column in `data/human_eval_subset.csv`, then run:
```bash
python src/1_generate_and_eval_baselines.py --stage kappa
```

### 5. QLoRA Fine-Tuning & OOD Evaluation (`> 85%` Target)
```bash
python src/2_train_and_eval_peft.py --batch_size 4
```

## Quantitative Success Criteria
1. **Zero-Shot Baseline:** ~65% accuracy on OOD test set (with TF-IDF lexical leakage <= 45% and Cohen's Kappa >= 0.85).
2. **SpecDistill (QLoRA):** >85% accuracy on held-out OOD categories with 0% `UNKNOWN` format drift.
