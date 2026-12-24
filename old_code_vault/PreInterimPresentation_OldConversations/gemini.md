# Project Specification: SpecDistill

## 1. Project Overview & Quantitative Outcomes
* **Project Title:** SpecDistill: Distilling Implicit Product-Specification Reasoning into Compact LLMs for Unstructured C2C Search
* **Objective:** Build a 100% local, zero-API-cost pipeline on an **NVIDIA RTX 4070 Laptop GPU (8GB VRAM)** that generates a synthetic multi-constraint C2C marketplace matching dataset using a cross-family Teacher LLM (`meta-llama/Llama-3.1-8B-Instruct`) and fine-tunes a compact Student LLM (`Qwen/Qwen2.5-7B-Instruct`) using PEFT (QLoRA) to outperform Zero-Shot and 4-Shot baselines on Out-of-Distribution (OOD) categories—verified via both held-out OOD categories and a Counterfactual Minimal-Pair perturbation probe.
* **Quantitative Success Criteria vs. Achieved Results:**
  1. **Dataset Calibration & Quality Gates (Script 1 & Script 3):**
     * **Zero-Shot Student Baseline (`Qwen/Qwen2.5-7B-Instruct`):** Target **~60%–65% accuracy** on OOD test set -> **Achieved `66.00%` accuracy** (`0.5399` Macro-F1, `11.75%` `PARTIAL_OR_NEGIABLE` subword spelling drift); **4-Shot Chat ICL** achieved **`57.25%` accuracy** (`0.00% UNKNOWN`, exposing Few-Shot Anchoring & Over-Rejection Bias).
     * **TF-IDF Lexical Leakage & Counterfactual Resolution:** Raw 4-class TF-IDF CV scored **`90.45%`** on Teacher text due to recurring trap topics (e.g., `"battery life"`, `"stairs"`). Resolved scientifically via `src/eval_counterfactual.py` (40 minimal pairs / 80 instances), where **TF-IDF collapsed to `0.00%` Pairwise Flip Accuracy (`97.50%` Blind Invariant Rate)** while **SpecDistill QLoRA achieved `77.50%` Instance Accuracy (`55.00%` Pairwise Flip Accuracy)**.
     * **Labeling Reliability Gate:** Human verification subset (`60` OOD rows in `data/human_eval_subset.csv`) evaluated via `--stage kappa` (target **Cohen's Kappa >= 0.85**).
  2. **PEFT Generalization Target (Script 2):**
     * **Target:** `> 85%` accuracy on held-out OOD test set with `0% UNKNOWN` format drift.
     * **Achieved:** **`93.00%` OOD accuracy (`+27.0%` over Zero-Shot)**, **`0.9303` Macro-F1 (`+0.390`)**, **`0.00%` `UNKNOWN` drift**, **`402.68 ms/sample`** latency, and **`0.00%` In-Domain-to-OOD generalization gap** (`93.00%` Val -> `93.00%` OOD).

---

## 2. Local Hardware & Course Methodology Stack (Mandatory)
1. **Strict 8GB VRAM Memory Discipline (RTX 4070 Ada Lovelace, WSL2-Safe):**
   * **Zero Remote APIs:** Load all models locally via Hugging Face `transformers` + `bitsandbytes` in **4-bit NF4 quantization** (`bnb_4bit_compute_dtype=torch.bfloat16`, `bnb_4bit_use_double_quant=True`).
   * **Single-Model-in-VRAM Isolation:** Never load Teacher and Student models simultaneously. Script 1 enforces separate stages via `--stage [generate | eval_baseline | check_quality | kappa | export_notebook]`, and Script 2 provides `--eval_only` to evaluate saved adapters in a clean VRAM process without post-training WSL2 RAM paging.
   * **WSL2 Activation-Memory Optimization (Script 2):** Use `per_device_train_batch_size=1`, `gradient_accumulation_steps=16` (effective batch size = `16`), `max_length=352`, `num_train_epochs=2` (`250` total steps), `warmup_steps=12` (replacing deprecated `warmup_ratio`), `gradient_checkpointing=True`, and `optim="paged_adamw_8bit"` to keep VRAM safely under `6.3 GB` (avoiding PCIe shared-RAM throttling).
   * **Incremental Checkpointing:** Line-by-line JSONL flushing during generation (`batch_size=4`) and frequent adapter checkpoints (`--save_steps 5` + `--resume` + `BestValAndHistoryCallback` saving `best_adapter/`).
2. **De-Templated Attributed Synthetic Generation & Consistency Filtering:**
   * **Label-Conditioned Attribute Grid:**
     * `category` (strictly partitioned between In-Domain and OOD, guarded by `CATEGORY_KEYWORDS` and `FORBIDDEN_CROSS_TOKENS` to prevent cross-domain hallucinations).
     * `seller_persona` (4 realistic C2C seller personas).
     * `trap_type` (sampled strictly from `LABEL_TRAPS[target_label]` using 12 abstract, de-templated blueprints without quoted boilerplate phrases).
     * `price_cue` (`PRICE_CUE_DIRECTIVES` balanced across classes so `"OBO"` / negotiation cues do not leak labels).
     * `target_label` (strictly balanced **25.0% per class** via per-class quota tracking).
   * **CoT-First Pydantic Schema & Consistency Gate:**
     * Teacher generates `explanation` **before** `buyer_request` and `c2c_listing`.
     * `MarketPair` (`pydantic.BaseModel`) validates non-empty string fields, and `is_consistent_sample()` programmatically filters role-inverted buyer requests, cross-domain leaks, Teacher self-contradictions, and non-matching `IRRELEVANT` / `PARTIAL_OR_NEGOTIABLE` pairs (`18.4%` overall rejection rate: `609 / 3,309` attempts).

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
* **Counterfactual Minimal-Pair Probe (`data/counterfactual_minimal_pairs.jsonl`):**
  * `40` minimal pairs (`80` instances) across the 3 OOD categories where `>95%` of surface tokens are identical and only a single number, unit (`mm`/`cm`/`in`, `kg`/`lbs`), or negation clause flips `EXACT_MATCH` <-> `CONSTRAINT_VIOLATION`.

---

## 5. Repository Structure & Deliverables
Maintain clean repository folders (`data/`, `src/`, `notebooks/`, `results/`, `models/`, `Slides/`) with `requirements.txt`, `README.md`, `gemini.md`, and modular scripts:

### File 1: `src/1_generate_and_eval_baselines.py`
* **CLI Arguments:**
  * `--stage [generate | eval_baseline | check_quality | kappa | export_notebook]` (required)
  * `--mode [dry_run | full]` (`dry_run`: 60 OOD samples in `data/test_ood_dryrun.jsonl`; `full`: Train 2,000, Val 300, OOD Test 400)
  * `--teacher_model "meta-llama/Llama-3.1-8B-Instruct"`
  * `--model_id "Qwen/Qwen2.5-7B-Instruct"` (Student model ID — must match Scripts 2 & 3)
  * `--batch_size 4`
  * `--kappa_file "data/human_eval_subset.csv"`
  * `--notebook_out "notebooks/generate_dataset.ipynb"`
* **Outputs:** `data/train.jsonl`, `data/val.jsonl`, `data/test_ood.jsonl`, `data/human_eval_subset.csv`, `notebooks/generate_dataset.ipynb`, `results/data_quality_report.json`, `results/human_kappa.json`, and `results/baseline_metrics.json` (Zero-Shot & multi-turn 4-Shot with `max_new_tokens=30`).

### File 2: `src/2_train_and_eval_peft.py`
* **CLI Arguments:**
  * `--model_id "Qwen/Qwen2.5-7B-Instruct"` (must match Student `--model_id` from Script 1)
  * `--train_file "data/train.jsonl"`
  * `--val_file "data/val.jsonl"`
  * `--test_file "data/test_ood.jsonl"`
  * `--output_dir "models/specdistill-qwen2.5-7b-qlora"`
  * `--batch_size 4` (evaluation batch size)
  * `--save_steps 5`
  * `--resume` (resume training from latest checkpoint in `--output_dir`)
  * `--eval_only` (skip training and evaluate saved `best_adapter/` in a clean VRAM process)
* **8GB-Safe QLoRA Fine-Tuning & Callback Logging:**
  * Loads `--model_id` in 4-bit NF4 (`bnb_4bit_compute_dtype=torch.bfloat16`).
  * Applies LoRA (`r=16`, `lora_alpha=32`, `target_modules=["q_proj", "k_proj", "v_proj", "o_proj", "gate_proj", "up_proj", "down_proj"]`, `lora_dropout=0.05`, `0.5273%` trainable parameters).
  * Uses `trl.SFTTrainer` / `SFTConfig` (`per_device_train_batch_size=1`, `gradient_accumulation_steps=16`, `max_length=352`, `bf16=True`, `gradient_checkpointing=True`, `optim="paged_adamw_8bit"`, `learning_rate=2e-4`, `lr_scheduler_type="cosine"`, `warmup_steps=12`, `num_train_epochs=2`, `completion_only_loss=True`).
  * `BestValAndHistoryCallback` logs per-epoch validation Accuracy, Macro-F1, `UNKNOWN` rate, and training/val loss curves to `results/training_history.json` while copying the lowest-`eval_loss` checkpoint to `models/specdistill-qwen2.5-7b-qlora/best_adapter/`.
* **OOD Evaluation & Comparison (`results/peft_vs_baseline.json`):**
  * Evaluates `best_adapter/` on `data/test_ood.jsonl` with GPU-synchronized warmup and latency logging (`ms/sample`), saving head-to-head comparisons against `results/baseline_metrics.json` and per-`trap_type` accuracy breakdowns.

### File 3: `src/eval_counterfactual.py`
* **CLI Arguments:**
  * `--model_id "Qwen/Qwen2.5-7B-Instruct"`
  * `--adapter_dir "models/specdistill-qwen2.5-7b-qlora"` (automatically resolves `best_adapter/` if present)
  * `--train_file "data/train.jsonl"` (used to fit the TF-IDF + Logistic Regression lexical baseline)
  * `--out_pairs "data/counterfactual_minimal_pairs.jsonl"`
  * `--out_metrics "results/counterfactual_metrics.json"`
  * `--batch_size 4`
* **Purpose & Metrics:**
  * Evaluates TF-IDF + Logistic Regression, Zero-Shot Base `Qwen2.5-7B-Instruct`, and fine-tuned `SpecDistill QLoRA` head-to-head on 40 OOD minimal pairs (`80` instances), logging `instance_accuracy`, `macro_f1_exact_vs_violation`, `pairwise_flip_accuracy`, and `blind_invariant_rate`.

### File 4: `src/debias_dataset.py` (Optional Utility)
* Creates a pre-debias backup in `data/backup_pre_debias/` and benchmarks 4-class vs. Hard-Slice (`EXACT_MATCH` vs. `CONSTRAINT_VIOLATION`) TF-IDF CV accuracy before/after surface `"OBO"` and boilerplate rebalancing.
