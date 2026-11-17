# Project Specification: SpecDistill

## 1. Project Overview & Quantitative Targets
* **Project Title:** SpecDistill: Distilling Implicit Product-Specification Reasoning into Compact LLMs for Unstructured C2C Search
* **Objective:** Build an end-to-end repository that generates a synthetic multi-constraint C2C marketplace matching dataset and fine-tunes a compact LLM (`Qwen/Qwen2.5-7B-Instruct`) using PEFT (QLoRA) to outperform Zero-Shot/Few-Shot baselines on Out-of-Distribution (OOD) categories.
* **Quantitative Success Criteria:**
  1. **Dataset Calibration Target (Script 1):** Zero-Shot baseline (`Qwen/Qwen2.5-7B-Instruct`) achieves **~65% accuracy** on the OOD test set (proving the dataset avoids trivial keyword-matching shortcuts).
  2. **PEFT Generalization Target (Script 2):** QLoRA fine-tuned `Qwen/Qwen2.5-7B-Instruct` achieves **>85% accuracy** on the exact same held-out OOD test set.

---

## 2. Course Methodology & Tooling Stack (Mandatory)
Based on the course lectures (`Synthetic Data Generation` & `Labeling`), adhere strictly to these patterns:
1. **Structured Synthetic Generation (`bespokelabs-curator` + `Pydantic`):**
   * Use `bespokelabs.curator.LLM` subclassing (`prompt()`, `parse()`, `response_format=BaseModel`) for parallelized, schema-enforced structured data generation (with a clean fallback to standard `openai` structured outputs if needed).
2. **Attributed Synthetic Generation (Attribute Grid):**
   * To ensure diversity and avoid repetitive phrasing, define a multi-dimensional attribute space and sample combinations across:
     * `category` (strictly partitioned between In-Domain and OOD)
     * `seller_persona` (e.g., hurried mobile typer with typos/slang, verbose spec-dumper, moving-out seller mentioning floor/elevator, casual seller omitting key specs)
     * `trap_type` (e.g., implicit hardware/model compatibility like CPU gen or lens mount, unit conversion `mm/cm/m` or hidden added cost math, subtle material/condition flaw buried in positive tone, or Hard Positive with negation words)
     * `target_label` (strictly balanced 25% per class)
3. **Automated Quality Filtering (LLM-as-a-Judge):**
   * Include a verification/filtering step (following Curator's `FilterWithPrompt` pattern) to discard malformed records, label leakage (e.g., explicitly writing "violation" inside the ad), or logically inconsistent pairs, logging the exact filter rate for EDA.
4. **Labeling Reliability Protocol:**
   * Export a 60-sample subset of `test_ood.jsonl` to `data/human_eval_subset.csv` (with blank `human_label` column) and include a utility function to compute **Cohen's Kappa** (`sklearn.metrics.cohen_kappa_score`).

---

## 3. Task Definition & Labels
* **Input:** `(buyer_request, c2c_listing)`
  * `buyer_request`: Natural language request with 3–4 explicit/implicit constraints (budget, dimensions, technical/SKU compatibility, condition, pickup logistics).
  * `c2c_listing`: Noisy, unstructured, slang-heavy C2C listing.
* **Target Labels (4 Balanced Classes):**
  1. `EXACT_MATCH`: Satisfies ALL buyer constraints (including Hard Positives with negation words or different measurement units that fit).
  2. `PARTIAL_OR_NEGOTIABLE`: Core item matches and no hard constraint is violated, but price is 10–15% over budget with seller stating flexibility (*"OBO" / "גמיש"*) OR a non-contradictory required detail is missing and needs clarification.
  3. `CONSTRAINT_VIOLATION`: Same product category (high lexical overlap), but explicitly or implicitly violates at least one hard buyer constraint.
  4. `IRRELEVANT`: Different product category, accessory/part only, or "ISO / Looking to Buy" post.

---

## 4. Data Splits (Strict OOD Separation)
* **In-Domain Categories (Train: 2,000 | Val: 300):**
  * `Living Room Furniture (Sofas, Desks, Tables)`
  * `Laptops & PC Hardware`
  * `Home Appliances (Dryers, Refrigerators, Coffee Machines)`
  * `Musical Instruments (Guitars, Keyboards)`
* **Out-of-Distribution (OOD) Categories (Test: 400):**
  * `Electric Bikes & Scooters`
  * `DSLR/Mirrorless Cameras & Lenses`
  * `Baby Strollers & Cribs`

---

## 5. Repository Structure & Deliverables to Generate Now
Generate the complete repository skeleton (`README.md`, `requirements.txt`, `data/`, `src/`, `results/`, `models/`) with both core scripts ready to run on **Google Colab (T4 GPU, 16GB VRAM)**:

### File 1: `src/1_generate_and_eval_baselines.py`
* **CLI Arguments:** `--mode [dry_run | full | eval_only]`, `--model_id "Qwen/Qwen2.5-7B-Instruct"`, `--teacher_model "gpt-4o-mini"`.
  * `--mode dry_run`: Generates 60 OOD test samples (`data/test_ood_dryrun.jsonl`) + runs Zero-Shot & Few-Shot baselines to verify baseline accuracy is ~65%.
  * `--mode full`: Generates full `data/train.jsonl` (2,000), `data/val.jsonl` (300), `data/test_ood.jsonl` (400), exports `data/human_eval_subset.csv`, logs EDA stats (length distribution, filter rate, class balance), and runs baselines.
* **Baseline Evaluation:** Runs `Qwen/Qwen2.5-7B-Instruct` (4-bit NF4 via `bitsandbytes`) in **Zero-Shot** and **Few-Shot** (4-shot balanced) modes. Prints and saves (`results/baseline_metrics.json`) Accuracy, Macro-F1, Per-Class Recall/F1, Format Compliance Rate (`UNKNOWN` rate), and Confusion Matrix.

### File 2: `src/2_train_and_eval_peft.py`
* **PEFT / QLoRA Fine-Tuning:**
  * Loads `Qwen/Qwen2.5-7B-Instruct` in 4-bit NF4 (`BitsAndBytesConfig`).
  * Applies LoRA (`peft`: `r=16`, `lora_alpha=32`, `target_modules=["q_proj", "k_proj", "v_proj", "o_proj", "gate_proj", "up_proj", "down_proj"]`, `lora_dropout=0.05`).
  * Uses `trl.SFTTrainer` with prompt-completion loss masking (computing Cross-Entropy loss strictly on the target label tokens).
  * Trains on `data/train.jsonl`, evaluates on `data/val.jsonl`, saves best LoRA adapter to `models/specdistill-qwen7b-lora`.
* **OOD Evaluation & Comparison:**
  * Evaluates the fine-tuned LoRA adapter on `data/test_ood.jsonl` (or `data/test_ood_dryrun.jsonl` via `--test_file` flag).
  * Outputs a full comparison report (`results/peft_vs_baseline.json`) showing Zero-Shot vs. Few-Shot vs. SpecDistill-QLoRA across Accuracy, Macro-F1, Per-Class F1, and breakdown by `trap_type` (verifying >85% OOD accuracy).
