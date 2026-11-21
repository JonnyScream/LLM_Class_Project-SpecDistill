# Project Specification: SpecDistill

## 1. Project Overview & Quantitative Targets
* **Project Title:** SpecDistill: Distilling Implicit Product-Specification Reasoning into Compact LLMs for Unstructured C2C Search
* **Objective:** Build a 100% local, zero-API-cost pipeline on an **NVIDIA RTX 4070 Laptop GPU (8GB VRAM)** that generates a synthetic multi-constraint C2C marketplace matching dataset using a cross-family Teacher LLM (`meta-llama/Llama-3.1-8B-Instruct`) and fine-tunes a compact Student LLM (`Qwen/Qwen2.5-7B-Instruct`) using PEFT (QLoRA) to outperform Zero-Shot/Few-Shot baselines on Out-of-Distribution (OOD) categories.
* **Quantitative Success Criteria:**
  1. **Dataset Calibration Target (Script 1):** Zero-Shot baseline (`Qwen/Qwen2.5-7B-Instruct`) achieves **~65% accuracy** on the OOD test set (proving the dataset avoids trivial keyword-matching shortcuts).
  2. **PEFT Generalization Target (Script 2):** QLoRA fine-tuned `Qwen/Qwen2.5-7B-Instruct` achieves **>85% accuracy** on the exact same held-out OOD test set.

---

## 2. Local Hardware & Course Methodology Stack (Mandatory)
1. **Strict 8GB VRAM Memory Discipline (RTX 4070 Ada Lovelace):**
   * **Zero Remote APIs:** Do NOT use OpenAI, Gemini API, or remote Curator endpoints. Load all models locally via Hugging Face `transformers` + `bitsandbytes` in **4-bit NF4 quantization** (`bnb_4bit_compute_dtype=torch.bfloat16`, `bnb_4bit_use_double_quant=True`).
   * **Single-Model-in-VRAM Isolation:** Never load the Teacher and Student models simultaneously. Script 1 must enforce separate execution via `--stage [generate | eval_baseline]`.
   * **Conservative Batching & Checkpointing:** Use `batch_size=4` for generation/inference and incremental JSONL saving every 20 samples so progress is never lost.
2. **Attributed Synthetic Generation (Attribute Grid + Pydantic):**
   * Define a multi-dimensional attribute space and sample combinations across:
     * `category` (strictly partitioned between In-Domain and OOD)
     * `seller_persona` (e.g., hurried mobile typer with typos/slang, verbose spec-dumper, moving-out seller mentioning floor/elevator, casual seller omitting key specs)
     * `trap_type` (e.g., implicit hardware/model compatibility like CPU gen or lens mount, unit conversion `mm/cm/m` or hidden added cost math, subtle material/condition flaw buried in positive tone, or Hard Positive with negation words)
     * `target_label` (strictly balanced 25% per class)
   * Validate every generated JSON object against a **Pydantic `BaseModel`** schema (`buyer_request`, `c2c_listing`, `label`, `trap_type`, `reasoning`). Discard and retry malformed outputs, logging the exact parse/filter rejection rate for EDA.
3. **Labeling Reliability Protocol:**
   * Export a 60-sample subset of `test_ood.jsonl` to `data/human_eval_subset.csv` (with a blank `human_label` column) and include a utility function to compute **Cohen's Kappa** (`sklearn.metrics.cohen_kappa_score`).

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

## 5. Repository Structure & Deliverables
Maintain clean repository folders (`data/`, `src/`, `results/`, `models/`, `Slides/`) with `requirements.txt`, `README.md`, and two modular scripts:

### File 1: `src/1_generate_and_eval_baselines.py`
* **CLI Arguments:**
  * `--mode [dry_run | full]` (`dry_run` generates/evaluates 60 OOD samples in `data/test_ood_dryrun.jsonl`; `full` generates/evaluates Train 2,000, Val 300, and OOD Test 400).
  * `--stage [generate | eval_baseline]` (strictly isolated so only one 8B model enters 8GB VRAM per process).
  * `--teacher_model "meta-llama/Llama-3.1-8B-Instruct"`
  * `--student_model "Qwen/Qwen2.5-7B-Instruct"`
  * `--batch_size 4`
* **Stage 1 (`--stage generate`):** Loads `meta-llama/Llama-3.1-8B-Instruct` in 4-bit NF4 (`bfloat16`), generates structured pairs using the Attribute Grid, validates via Pydantic, saves incrementally to `data/*.jsonl`, exports `data/human_eval_subset.csv`, and prints EDA stats (class balance, text lengths, rejection rate).
* **Stage 2 (`--stage eval_baseline`):** Loads `Qwen/Qwen2.5-7B-Instruct` in 4-bit NF4 (`bfloat16`), runs **Zero-Shot** and **Few-Shot** (4-shot balanced) evaluation on the OOD test file, and saves Accuracy, Macro-F1, Per-Class Recall/F1, Format Compliance Rate (`UNKNOWN` rate), Latency, and Confusion Matrix to `results/baseline_metrics.json`.

### File 2: `src/2_train_and_eval_peft.py`
* **8GB-Safe QLoRA Fine-Tuning:**
  * Loads `Qwen/Qwen2.5-7B-Instruct` in 4-bit NF4 (`bnb_4bit_compute_dtype=torch.bfloat16`).
  * Applies LoRA (`peft`: `r=16`, `lora_alpha=32`, `target_modules=["q_proj", "k_proj", "v_proj", "o_proj", "gate_proj", "up_proj", "down_proj"]`, `lora_dropout=0.05`).
  * Uses `trl.SFTTrainer` / `SFTConfig` tuned for 8GB VRAM: `per_device_train_batch_size=2`, `gradient_accumulation_steps=8` (effective batch size 16), `max_seq_length=512`, `bf16=True`, `gradient_checkpointing=True`, `optim="paged_adamw_8bit"`, `learning_rate=2e-4`, `num_train_epochs=3`, with prompt-completion loss masking (computing Cross-Entropy loss strictly on target label tokens).
  * Trains on `data/train.jsonl`, evaluates on `data/val.jsonl`, and saves the best LoRA adapter to `models/specdistill-qwen7b-lora`.
* **OOD Evaluation & Comparison:**
  * Evaluates the fine-tuned LoRA adapter on `data/test_ood.jsonl` (or `data/test_ood_dryrun.jsonl` via `--test_file` flag).
  * Outputs a full comparison report (`results/peft_vs_baseline.json`) comparing Zero-Shot vs. Few-Shot vs. SpecDistill-QLoRA across Accuracy, Macro-F1, Per-Class F1, Format Compliance, and breakdown by `trap_type` (verifying >85% OOD accuracy).
