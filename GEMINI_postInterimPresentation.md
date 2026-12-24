# SpecDistill — Modular OOP Refactoring, YAML Configs & Equivalence Verification Spec

## Context & Current Repository State
You are refactoring the **SpecDistill** research repository (`LLM_Class_Project-SpecDistill`) from monolithic scripts into an extensible, Object-Oriented (OOP) Python package driven by external YAML configuration files (`configs/`), while preserving **100% functional and numerical equivalence** with the existing code.

### Protected Directories & Artifacts (DO NOT MODIFY OR OVERWRITE)
- `data/*.jsonl`, `data/*.csv`, `data/Draft/` (Existing 2,700-sample dataset, counterfactual pairs, and human eval files MUST remain untouched)
- `models/specdistill-qwen2.5-7b-qlora/`, `models/specdistill-qwen2.5-7b-lora/`
- `results/*.json`
- `Slides/`, `notebooks/`

---

## Execution Protocol: Two-Phase Gated Workflow

### PHASE 1: Archive Legacy Code, Build YAML Configs & Modular Package (Execute Immediately)

#### Step 1.1: Preserve Original Code in `old_code_vault/`
Create `old_code_vault/` at the repository root and copy all 5 original scripts from `src/` into `old_code_vault/`:
- `old_code_vault/1_generate_and_eval_baselines.py`
- `old_code_vault/2_train_and_eval_peft.py`
- `old_code_vault/eval_counterfactual.py`
- `old_code_vault/extract_qualitative_wins.py`
- `old_code_vault/generate_cot_comparison.py`

#### Step 1.2: Create YAML Experiment Configurations (`configs/`)
Create a `configs/` directory with `PyYAML` support (add `pyyaml` to `requirements.txt` if missing):
1. `configs/default_experiment.yaml`:
   - `experiment`: `name: "specdistill_qwen2.5_7b_qlora"`, `seed: 42`, `output_dir: "models/specdistill-qwen2.5-7b-qlora"`
   - `models`:
     - `teacher_model_id: "meta-llama/Llama-3.1-8B-Instruct"`
     - `student_model_id: "Qwen/Qwen2.5-7B-Instruct"`
     - `quantization`: `{load_in_4bit: true, bnb_4bit_quant_type: "nf4", bnb_4bit_compute_dtype: "bfloat16", bnb_4bit_use_double_quant: true}`
   - `data`:
     - `train_file: "data/train.jsonl"`, `val_file: "data/val.jsonl"`, `test_file: "data/test_ood.jsonl"`
     - `counts`: `{train: 2000, val: 300, test: 400}`
     - `generation`: `{batch_size: 4, max_new_tokens: 360, temperature: 0.75, top_p: 0.9, max_length: 1280}`
     - `counterfactual`: `{enabled: false, augment_ratio: 1.0, pairs_file: "data/counterfactual_minimal_pairs.jsonl"}`
   - `training`:
     - `strategy: "label_only_sft"` (supported extensible modes: `"label_only_sft"`, `"multitask_cot_sft"`, `"dpo_preference"`)
     - `lora`: `{r: 16, lora_alpha: 32, lora_dropout: 0.05, target_modules: ["q_proj", "k_proj", "v_proj", "o_proj", "gate_proj", "up_proj", "down_proj"]}`
     - `hyperparams`: `{num_train_epochs: 2, per_device_train_batch_size: 1, gradient_accumulation_steps: 16, max_length: 352, learning_rate: 2.0e-4, lr_scheduler_type: "cosine", warmup_ratio: 0.05, optim: "paged_adamw_8bit", save_steps: 5}`
   - `evaluation`:
     - `batch_size: 4`, `max_new_tokens_label: 30`, `max_new_tokens_cot: 180`
   - `multimodal_hook`:
     - `enabled: false`, `vision_backbone: "google/vit-base-patch16-224"` (placeholder for future seller-image vs. text condition verification)
2. `configs/templates/` (ready-to-use templates for upcoming Git branches):
   - `configs/templates/exp_counterfactual_sft.yaml` (enables full-dataset counterfactual pair injection)
   - `configs/templates/exp_multitask_cot.yaml` (switches `training.strategy` to `"multitask_cot_sft"` using agreement-filtered `explanation` traces)
   - `configs/templates/exp_dpo_alignment.yaml` (switches `training.strategy` to `"dpo_preference"` for DPO/DPA preference optimization)

#### Step 1.3: Create Modular Package `src/specdistill/`
Build a clean, class-based architecture driven by `ConfigLoader.from_yaml(config_path)` (with CLI overrides):

1. `src/specdistill/config.py`:
   - `ConfigLoader` + typed dataclasses (`ProjectConfig`, `DataConfig`, `ModelConfig`, `TrainConfig`, `EvalConfig`, `MultimodalConfig`) that load `configs/default_experiment.yaml` and allow CLI argument overrides.
   - Centralized domain constants (`LABELS`, `LABEL_DEFINITIONS`, `LABEL_TEACHER_GUIDES`, `IN_DOMAIN`, `OOD`, `CATEGORY_KEYWORDS`, `FORBIDDEN_CROSS_TOKENS`, `ACCESSORY_KEYWORDS`, `ISO_KEYWORDS`, `PERSONAS`, `LABEL_TRAPS`, `PRICE_CUE_DIRECTIVES`, `FEW_SHOT_TURNS`, `SYS_PROMPT`, `COT_SYSTEM_PROMPT`).
2. `src/specdistill/utils/reproducibility.py`:
   - `set_global_seed(seed: int = 42)` setting `random`, `numpy`, `torch`, `torch.cuda`, and `transformers.set_seed`.
   - `MemoryManager`: VRAM cleanup (`gc.collect()`, `torch.cuda.empty_cache()`) enforcing strict single-model-in-VRAM isolation for 8GB RTX 4070 WSL2 safety.
3. `src/specdistill/models/llm_engine.py`:
   - `BaseLLMEngine` (abstract interface) and `QuantizedCausalLMEngine`: encapsulates 4-bit NF4 `BitsAndBytesConfig`, tokenizer setup (left/right padding), `generate_batch()`, and `attach_peft_adapter()`. Swapping `Qwen2.5-7B-Instruct` for other baselines (e.g., Mistral, Gemma, Llama) requires only changing `student_model_id` in YAML.
   - `BaseVisionVerifier` & `ViTConditionVerifierHook` (clean interface stub for future seller-image verification).
4. `src/specdistill/data/preprocessing.py`:
   - `MarketPair` (Pydantic schema with `normalize_keys` and `not_empty`).
   - `DataCleanerAndValidator`: encapsulates `extract_valid_json()` and `is_consistent_sample()`.
   - `ChatPromptFormatter`: formats prompts for `label_only_sft`, `multitask_cot_sft`, `dpo_preference`, Zero-Shot, 4-Shot ICL, and Runtime CoT.
5. `src/specdistill/data/generator.py`:
   - `SyntheticDatasetGenerator`: generates balanced `(buyer_request, c2c_listing, explanation)` splits with incremental JSONL flushing and resume support.
   - `CounterfactualBuilder`: encapsulates `CURATED_OOD_MINIMAL_PAIRS`, `build_auto_ood_perturbations()`, and extensible methods to generate minimal pairs across all 2,700 existing records.
6. `src/specdistill/data/postprocessing.py`:
   - `PredictionParser`: strict label parsing (`parse_label()`, `parse_cot_output()`) and format-drift (`UNKNOWN`) tracking.
   - `EDAAndQualityAuditor`: `print_eda_stats()`, `run_tfidf_leak_check()`, and `compute_human_kappa()`.
7. `src/specdistill/training/trainer.py`:
   - `BaseTrainingStrategy` + concrete/extensible strategies (`LabelOnlySFTStrategy`, `MultiTaskCoTSFTStrategy`, `DPOPreferenceStrategy`).
   - `BestValAndHistoryCallback` and `QLoRATrainerPipeline` (preserving exact 8GB-VRAM hyperparameters from YAML).
8. `src/specdistill/evaluation/evaluator.py`:
   - `StandardOODEvaluator`: Zero-Shot, Few-Shot, and QLoRA OOD evaluation with synchronized GPU latency benchmarking.
   - `CounterfactualEvaluator`: `score_minimal_pairs()` comparing TF-IDF BoW, Base LLM, and QLoRA.
   - `QualitativeTrapAnalyzer`: per-trap win extraction and live CoT rationale comparison.
9. `src/specdistill/cli.py` + Backward-Compatible Entrypoints in `src/`:
   - Unified runner `python -m specdistill.cli --config configs/default_experiment.yaml --task [generate | eval_baseline | train_peft | eval_counterfactual | extract_wins | cot_comparison | check_quality | kappa]`.
   - Keep `src/1_generate_and_eval_baselines.py`, `src/2_train_and_eval_peft.py`, `src/eval_counterfactual.py`, `src/extract_qualitative_wins.py`, and `src/generate_cot_comparison.py` as thin wrappers calling `src/specdistill/` classes so existing commands work identically.

#### Step 1.4: STOP AND ASK FOR USER APPROVAL
Once Phase 1 files are created and syntax-checked (`py_compile`), **STOP execution and explicitly ask the user for permission** before running any GPU generation, training, or equivalence tests in Phase 2.

---

### PHASE 2: Deterministic Equivalence Verification (Execute ONLY After User Approves)

Create an isolated sandbox directory `verification_sandbox/` (never touching `data/`, `models/`, or `results/`) and run a 100-sample end-to-end equivalence check with fixed seed (`seed=42`):

1. **Deterministic Data Generation Equivalence (100 samples = 25 per class)**:
   - Run legacy `old_code_vault/1_generate_and_eval_baselines.py` logic with `seed=42` to generate `verification_sandbox/legacy_100.jsonl` (100 OOD samples).
   - Run modular `SyntheticDatasetGenerator` (loaded via `configs/default_experiment.yaml` with `seed=42`) to generate `verification_sandbox/modular_100.jsonl` (100 OOD samples).
   - Compare every record field-by-field (`category`, `target_label`, `buyer_request`, `c2c_listing`, `explanation`) and assert **100.0% exact match**.
2. **Deterministic QLoRA Training & Evaluation Equivalence (80 train / 20 val)**:
   - Split the 100 verified samples into `verification_sandbox/train_80.jsonl` and `verification_sandbox/val_20.jsonl`.
   - Train a 1-epoch QLoRA adapter using `old_code_vault/2_train_and_eval_peft.py` logic (`seed=42`) -> save to `verification_sandbox/legacy_adapter/` and evaluate on `val_20.jsonl` -> `verification_sandbox/legacy_metrics.json`.
   - Train a 1-epoch QLoRA adapter using modular `QLoRATrainerPipeline` (`seed=42`) -> save to `verification_sandbox/modular_adapter/` and evaluate on `val_20.jsonl` -> `verification_sandbox/modular_metrics.json`.
   - Assert **100.0% match** across predictions, accuracy, Macro-F1, and training loss logs, and print a clear side-by-side verification table.
