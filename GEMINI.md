# Project Specification: SpecDistill

## 1. Project Overview & Quantitative Targets
* **Project Title:** SpecDistill: Distilling Implicit Product-Specification Reasoning into Compact LLMs for Unstructured C2C Search
* **Objective:** Build a 100% local, zero-API-cost pipeline on an **NVIDIA RTX 4070 Laptop GPU (8GB VRAM)** that generates a synthetic multi-constraint C2C marketplace matching dataset using a cross-family Teacher LLM (`meta-llama/Llama-3.1-8B-Instruct`) and fine-tunes a compact Student LLM (`Qwen/Qwen2.5-7B-Instruct`) using PEFT (QLoRA) to outperform Zero-Shot and 4-Shot baselines on Out-of-Distribution (OOD) categories.
* **Quantitative Success Criteria:**
  1. **Dataset Calibration & Quality Gates (Script 1):**
     * Zero-Shot Student baseline (`Qwen/Qwen2.5-7B-Instruct`) achieves **~60%–65% accuracy** on the OOD test set (proving non-trivial reasoning difficulty and exposing Over-Rejection Bias + subword spelling drift).
     * **TF-IDF Anti-Shortcut Gate:** 5-fold cross-validated TF-IDF + Logistic Regression accuracy stays **<= 45%** (ensuring no keyword/boilerplate leakage).
     * **Labeling Reliability Gate:** Human verification subset (`60` OOD rows) achieves **Cohen's Kappa >= 0.85**.
  2. **PEFT Generalization Target (Script 2):**
     * QLoRA fine-tuned Student LLM achieves **> 85% accuracy** (and strong Macro-F1 gains) on the exact same held-out OOD test set with **0% `UNKNOWN` format drift**.

---

## 2. Local Hardware & Course Methodology Stack (Mandatory)
1. **Strict 8GB VRAM Memory Discipline (RTX 4070 Ada Lovelace):**
   * **Zero Remote APIs:** Load all models locally via Hugging Face `transformers` + `bitsandbytes` in **4-bit NF4 quantization** (`bnb_4bit_compute_dtype=torch.bfloat16`, `bnb_4bit_use_double_quant=True`).
   * **Single-Model-in-VRAM Isolation:** Never load the Teacher and Student models simultaneously. Script 1 enforces separate execution via `--stage [generate | eval_baseline | check_quality | kappa]`.
   * **Conservative Batching & Incremental Checkpointing:** Use `batch_size=4` and line-by-line JSONL flushing so long runs (`~6h` for full 2,700 samples) can stop and resume safely at any point.
2. **De-Templated Attributed Synthetic Generation & Consistency Filtering:**
   * **Label-Conditioned Attribute Grid:**
     * `category` (strictly partitioned between In-Domain and OOD, guarded by `CATEGORY_KEYWORDS` and `FORBIDDEN_CROSS_TOKENS` to prevent cross-domain hallucinations).
     * `seller_persona` (4 realistic C2C seller personas).
     * `trap_type` (sampled strictly from `LABEL_TRAPS[target_label]` using abstract, de-templated blueprints without quoted boilerplate phrases).
     * `price_cue` (`PRICE_CUE_DIRECTIVES` balanced across classes so `"OBO"` / negotiation cues do not leak labels).
     * `target_label` (strictly balanced **25.0% per class** via per-class quota tracking).
   * **CoT-First Pydantic Schema & Consistency Gate:**
     * Teacher generates `explanation` **before** `buyer_request` and `c2c_listing`.
     * `MarketPair` (`pydantic.BaseModel`) validates non-empty string fields, and `is_consistent_sample()` programmatically filters role-inverted buyer requests, cross-domain leaks, Teacher self-contradictions, and non-matching `IRRELEVANT` / `PARTIAL_OR_NEGOTIABLE` pairs.

---

## 3. Task Definition & Labels
* **Input:** `(buyer_request, c2c_listing)`
  * `buyer_request`: Buyer post with 3–4 explicit/implicit constraints (budget, dimensions, technical/SKU compatibility, condition, pickup logistics).
  * `c2c_listing`: Noisy, unstructured, slang-heavy C2C listing.
* **Target Labels (4 Strictly Balanced Classes — 25% Each):**
  1. `EXACT_MATCH`: Satisfies ALL buyer constraints (including Hard Positives with negation words or mixed measurement units that strictly fit within limits).
  2. `PARTIAL_OR_NEGOTIABLE`: Core item matches and zero hard constraints are violated, EXCEPT asking price is 10–15% over budget with seller signaling flexibility (`"OBO"` / `"negotiable"`) OR one secondary non-fatal detail is omitted.
  3. `CONSTRAINT_VIOLATION`: Same product category with high lexical overlap, but explicitly or implicitly violates at least one hard buyer constraint.
  4. `IRRELEVANT`: Accessory/part only, completely different product category sharing surface keywords, or an `"ISO / Looking to Buy / Wanted"` post.

---

## 4. Data Splits (Strict OOD Separation)
* **In-Domain Categories (Train: 2,000 [500/class] | Val: 300 [75/class]):**
  * `Living Room Furniture (Sofas, Desks, Tables)`
  * `Laptops & PC Hardware`
  * `Home Appliances (Dryers, Refrigerators, Coffee Machines)`
  * `Musical Instruments (Guitars, Keyboards)`
* **Out-of-Distribution (OOD) Categories (Test: 400 [100/class]):**
  * `Electric Bikes & Scooters`
  * `DSLR/Mirrorless Cameras & Lenses`
  * `Baby Strollers & Cribs`

---

## 5. Repository Structure & Deliverables
Maintain clean repository folders (`data/`, `src/`, `results/`, `models/`, `Slides/`) with `requirements.txt`, `README.md`, `gemini.md`, and two modular scripts:

### File 1: `src/1_generate_and_eval_baselines.py`
* **CLI Arguments:**
  * `--stage [generate | eval_baseline | check_quality | kappa]` (required)
  * `--mode [dry_run | full]` (`dry_run`: 60 OOD samples in `data/test_ood_dryrun.jsonl`; `full`: Train 2,000, Val 300, OOD Test 400)
  * `--teacher_model "meta-llama/Llama-3.1-8B-Instruct"`
  * `--model_id "Qwen/Qwen2.5-7B-Instruct"` (Student model ID — must match Script 2)
  * `--batch_size 4`
  * `--kappa_file "data/human_eval_subset.csv"`
* **Outputs:** `data/train.jsonl`, `data/val.jsonl`, `data/test_ood.jsonl`, `data/human_eval_subset.csv`, `results/data_quality_report.json`, `results/human_kappa.json`, and `results/baseline_metrics.json` (Zero-Shot & multi-turn 4-Shot with `max_new_tokens=30`).

### File 2: `src/2_train_and_eval_peft.py`
* **CLI Arguments:**
  * `--model_id "Qwen/Qwen2.5-7B-Instruct"` (must match Student `--model_id` from Script 1)
  * `--train_file "data/train.jsonl"`
  * `--val_file "data/val.jsonl"`
  * `--test_file "data/test_ood.jsonl"`
  * `--output_dir "models/specdistill-qwen7b-lora"`
  * `--batch_size 4`
  * `--eval_only` (optional flag to skip training and evaluate existing adapter)
* **8GB-Safe QLoRA Fine-Tuning & Callback Logging:**
  * Loads `--model_id` in 4-bit NF4 (`bnb_4bit_compute_dtype=torch.bfloat16`).
  * Applies LoRA (`r=16`, `lora_alpha=32`, `target_modules=["q_proj", "k_proj", "v_proj", "o_proj", "gate_proj", "up_proj", "down_proj"]`, `lora_dropout=0.05`).
  * Uses `trl.SFTTrainer` / `SFTConfig` (`per_device_train_batch_size=2`, `gradient_accumulation_steps=8`, `max_length=512`, `bf16=True`, `gradient_checkpointing=True`, `optim="paged_adamw_8bit"`, `learning_rate=2e-4`, `num_train_epochs=3`, `completion_only_loss=True`).
  * `EpochMacroF1Callback` logs per-epoch validation Accuracy, Macro-F1, `UNKNOWN` rate, and training/val loss curves to `results/training_history.json`.
* **OOD Evaluation & Comparison (`results/peft_vs_baseline.json`):**
  * Evaluates the fine-tuned LoRA adapter on `data/test_ood.jsonl` with GPU-synchronized warmup and latency logging (`ms/pair`), saving head-to-head comparisons against `results/baseline_metrics.json` and per-`trap_type` accuracy breakdowns.
