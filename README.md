# SpecDistill

Distilling Implicit Product-Specification Reasoning into Compact LLMs for Unstructured C2C Search.

## Overview
SpecDistill is an end-to-end repository for generating a synthetic multi-constraint C2C marketplace matching dataset and fine-tuning a compact LLM (`Qwen/Qwen2.5-7B-Instruct`) using PEFT (QLoRA).

## Repository Structure
- `data/`: Contains generated datasets (`train.jsonl`, `val.jsonl`, `test_ood.jsonl`).
- `src/`: Core Python scripts.
  - `1_generate_and_eval_baselines.py`: Synthetic data generation and baseline evaluation.
  - `2_train_and_eval_peft.py`: LoRA fine-tuning and OOD evaluation.
- `results/`: Metric logs and comparison reports.
- `models/`: Saved LoRA adapters.

## Setup
1. Install dependencies:
   ```bash
   pip install -r requirements.txt
   ```
2. Set up your OpenAI API key for data generation:
   ```bash
   export OPENAI_API_KEY='your-api-key'
   ```

## Usage
### 1. Data Generation & Baselines
Run the dry-run to generate 60 samples and verify baseline accuracy (~65%):
```bash
python src/1_generate_and_eval_baselines.py --mode dry_run
```
To generate the full dataset (2,300 train/val + 400 OOD):
```bash
python src/1_generate_and_eval_baselines.py --mode full
```

### 2. PEFT Fine-Tuning
Fine-tune the model using QLoRA and evaluate on OOD categories:
```bash
python src/2_train_and_eval_peft.py
```

## Quantitative Success Criteria
1. **Zero-Shot Baseline:** ~65% accuracy on OOD test set.
2. **SpecDistill (QLoRA):** >85% accuracy on OOD test set.
