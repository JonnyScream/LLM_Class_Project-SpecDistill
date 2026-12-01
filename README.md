# SpecDistill

**Distilling Implicit Product-Specification & Unit-Math Reasoning into Compact LLMs for Noisy C2C Marketplace Search**

## Overview
**SpecDistill** is a 100% local, zero-API-cost knowledge distillation pipeline engineered for a single **NVIDIA RTX 4070 Laptop GPU (8GB VRAM)**. It uses a cross-family Teacher LLM (`meta-llama/Llama-3.1-8B-Instruct` in 4-bit NF4) to synthesize multi-constraint peer-to-peer (C2C) marketplace pairs across strict In-Domain and Out-of-Distribution (OOD) splits, and fine-tunes a compact Student LLM (`Qwen/Qwen2.5-7B-Instruct`) using PEFT (**QLoRA**).

The task classifies `(buyer_request, c2c_listing)` pairs into four fine-grained decision classes:
- `EXACT_MATCH`: Core item matches and all explicit/implicit buyer constraints are satisfied (budget, converted dimensions, hardware compatibility, condition, and pickup logistics).
- `PARTIAL_OR_NEGOTIABLE`: Core item matches with no hard violations, except either (a) asking price is 10–15% over budget with flexibility (`OBO` / `negotiable`) or (b) one secondary non-contradictory detail is omitted.
- `CONSTRAINT_VIOLATION`: Same core product category with high lexical overlap, but explicitly or implicitly violates at least one hard buyer constraint (unit conversion overflow, hidden repair cost, incompatible mount/spec, or buried defect/stairs dealbreaker).
- `IRRELEVANT`: Accessory/spare part only, wrong product category sharing keywords, or a `"Looking to Buy / ISO"` post.

---

## Repository Structure
- `data/`:
  - `train.jsonl` (2,000 In-Domain pairs — 500/class across *Furniture, Laptops/PCs, Home Appliances, Musical Instruments*).
  - `val.jsonl` (300 In-Domain pairs — 75/class across the 4 In-Domain categories).
  - `test_ood.jsonl` (400 held-out OOD pairs — 100/class across *Electric Bikes & Scooters, DSLR/Mirrorless Cameras & Lenses, Baby Strollers & Cribs*).
  - `test_ood_dryrun.jsonl` (60 OOD calibration pairs).
  - `counterfactual_minimal_pairs.jsonl` (40 OOD minimal pairs / 80 instances perturbing only numbers, units, or negation cues).
  - `human_eval_subset.csv` (60-sample OOD human audit sheet for Cohen's Kappa verification).
  - `backup_pre_debias/` (untouched backup snapshots created by `debias_dataset.py`).
- `src/`:
  - `1_generate_and_eval_baselines.py`: Local 4-bit Teacher generation with CoT-first Pydantic schema validation, buyer-role & consistency filtering, TF-IDF anti-shortcut gate, Cohen's Kappa computation, Zero-Shot/4-Shot chat baseline evaluation, and remote notebook export (`--stage export_notebook`).
  - `2_train_and_eval_peft.py`: 8GB-VRAM-safe QLoRA SFT training (`r=16, alpha=32`) with `BestValAndHistoryCallback`, per-step checkpointing (`--save_steps`), `--resume` recovery, and `--eval_only` isolated evaluation (preventing WSL2 VRAM-to-RAM paging).
  - `eval_counterfactual.py`: 40-pair Counterfactual Minimal-Pair perturbation benchmark comparing TF-IDF + Logistic Regression, Zero-Shot `Qwen2.5-7B`, and `SpecDistill QLoRA`.
  - `debias_dataset.py`: Post-processing lexical parity utility and 4-Class / Hard-Slice TF-IDF diagnostic script with automatic data backup.
- `notebooks/`:
  - `generate_dataset.ipynb`: Self-contained Colab/server notebook (T4 `float16` + Google Drive auto-resume) exported via `--stage export_notebook`.
- `results/`:
  - `baseline_metrics.json`: Zero-Shot and 4-Shot OOD evaluation metrics, confusion matrices, and latency benchmarks.
  - `data_quality_report.json`: 5-fold TF-IDF lexical leakage diagnostics.
  - `human_kappa.json`: Inter-annotator agreement (`Cohen's Kappa`) report.
  - `training_history.json`: Training loss, validation loss, and per-epoch validation Macro-F1 logs.
  - `peft_vs_baseline.json`: Full head-to-head OOD comparison across Zero-Shot, 4-Shot, and `SpecDistill QLoRA`, including per-trap accuracy breakdowns.
  - `counterfactual_metrics.json`: Instance accuracy, pairwise flip accuracy, and blind invariant rates on the 40 OOD minimal pairs.
- `models/`:
  - `specdistill-qwen2.5-7b-qlora/`: Saved QLoRA adapter checkpoints and `best_adapter/` selected by lowest validation loss.

---

## Setup
1. Install dependencies:
   ```bash
   pip install -r requirements.txt
   ```
2. Authenticate with Hugging Face CLI (required for gated `Llama-3.1-8B-Instruct` weights):
   ```bash
   huggingface-cli login
   ```

---

## Execution Pipeline (Single-Model-in-VRAM Isolation)

### 1. Dry-Run Calibration (60 OOD Samples)
```bash
python src/1_generate_and_eval_baselines.py --mode dry_run --stage generate --batch_size 4
python src/1_generate_and_eval_baselines.py --mode dry_run --stage eval_baseline --batch_size 4
```

### 2. Full Dataset Generation (2,000 Train / 300 Val / 400 OOD Test)
Run locally on RTX 4070 (supports automatic per-sample resume if interrupted):
```bash
python src/1_generate_and_eval_baselines.py --mode full --stage generate --batch_size 4
```
*(Optional)* Export a self-contained Jupyter notebook for remote server/Colab generation:
```bash
python src/1_generate_and_eval_baselines.py --mode full --stage export_notebook --batch_size 8
```

### 3. Full OOD Baseline Evaluation (Zero-Shot & 4-Shot)
```bash
python src/1_generate_and_eval_baselines.py --mode full --stage eval_baseline --batch_size 4
```

### 4. Human Labeling Audit & Cohen's Kappa (`>= 0.85` Target)
Fill in the `human_label` column in `data/human_eval_subset.csv`, then run:
```bash
python src/1_generate_and_eval_baselines.py --stage kappa
```

### 5. QLoRA Fine-Tuning & OOD Evaluation (8GB WSL2-Optimized)
Configured for 8GB VRAM (`per_device_train_batch_size=1`, `gradient_accumulation_steps=16`, `max_length=352`, `2` epochs, `r=16`, `alpha=32`):
```bash
# Train QLoRA Student (saves checkpoints every 5 steps + tracks best_adapter)
python src/2_train_and_eval_peft.py --batch_size 4

# Resume from latest checkpoint if interrupted
python src/2_train_and_eval_peft.py --batch_size 4 --resume

# Run clean isolated OOD evaluation on best_adapter (avoids WSL2 VRAM paging)
python src/2_train_and_eval_peft.py --eval_only --batch_size 4
```

### 6. Counterfactual Minimal-Pair Reasoning Evaluation (OOD)
```bash
python src/eval_counterfactual.py --batch_size 4 --adapter_dir models/specdistill-qwen2.5-7b-qlora
```

---

## Empirical Results & Key Findings

### 1. Out-of-Distribution (OOD) Benchmark (`n = 400` Unseen Domain Pairs)
| Model / Method | OOD Accuracy | Macro-F1 | `PARTIAL_OR_NEGOT.` Recall / F1 | `UNKNOWN` Drift | Latency (`ms/pair`) |
| :--- | :---: | :---: | :---: | :---: | :---: |
| **Zero-Shot (`Qwen2.5-7B-Instruct`)** | 66.00% | 0.5399 | 24.0% / 0.3810 | 11.75% (47/400) | 266.8 ms |
| **4-Shot Chat ICL (`Qwen2.5-7B-Instruct`)** | 57.25% | 0.5383 | 9.0% / 0.1593 | 0.00% (0/400) | 415.5 ms |
| **SpecDistill QLoRA (`r=16`, Ours)** | **93.00% (+27.0%)** | **0.9303 (+0.390)** | **92.0% / 0.9388** | **0.00% (0/400)** | **402.7 ms** |

- **Zero Generalization Gap:** Validation accuracy (`93.00%` on In-Domain `val.jsonl`) transferred with zero drop to unseen OOD categories (`93.00%` on `test_ood.jsonl`).
- **Over-Rejection Bias Solved:** Eliminated both Zero-Shot subword spelling drift (`PARTIAL_OR_NEGIABLE`) and 4-Shot defensive over-rejection (`CONSTRAINT_VIOLATION` predicted on 61.8% of pairs), boosting `PARTIAL_OR_NEGOTIABLE` recall from `24.0%` to `92.0%`.
- **Strong Trap-Slice Performance:** Achieved `92.5%–92.9%` on unit conversions (`mm`/`cm`/`m`/`in`), `92.0%` on negation phrasing, `94.3%` on implicit model compatibility, and `97.2%` on buried dealbreakers.

### 2. Counterfactual Minimal-Pair Probe (`40` Pairs / `80` OOD Instances)
While supervised TF-IDF + Logistic Regression scores `90.45%` CV accuracy on raw Teacher-generated text due to recurring trap topics (e.g., `"battery life"`, `"stairs"`), perturbing **only a number, unit, or negation cue** (keeping >95% of surface words identical) exposes lexical shortcutting vs. genuine reasoning:

| Model | Instance Accuracy | Pairwise Flip Accuracy | Blind Invariant Rate |
| :--- | :---: | :---: | :---: |
| **TF-IDF + Logistic Regression** | 41.25% | **0.00% (0/40)** | **97.50% (39/40)** |
| **Zero-Shot (`Qwen2.5-7B-Instruct`)** | 76.25% | 57.50% (23/40) | 30.00% |
| **SpecDistill QLoRA (Ours)** | **77.50%** | **55.00% (22/40)** | 32.50% |
