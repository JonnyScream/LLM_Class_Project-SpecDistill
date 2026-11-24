This is the data generation full terminal output with all the statistics.
SpecDistill$  /usr/bin/env /home/jomul/anaconda3_wsl/envs/specdistill/bin/python /home/jomul/.vscode-server/extensions/ms-python.debugpy-2026.6.0-linux-x64/bundled/libs/debugpy/adapter/../../debugpy/launcher 34855 -- /mnt/c/Documents\ and\ Settings/jomul/Bar_Ilan_Work/Classes/LLMs_And_Their_Applications/LLM_Class_Project-SpecDistill/src/1_generate_and_eval_baselines.py --mode full --stage generate --batch_size 4 
Loading meta-llama/Llama-3.1-8B-Instruct in 4-bit NF4 (bfloat16)...
Loading weights: 100%|███████████████████████████████████████████████████████████████████████████████████████████████| 291/291 [00:12<00:00, 23.01it/s]
Generating train.jsonl:   0%|                                                                                                 | 0/2000 [00:00<?, ?it/s]/home/jomul/anaconda3_wsl/envs/specdistill/lib/python3.11/site-packages/triton/knobs.py:504: UserWarning: TRITON_DEFAULT_FP_FUSION is unset: defaulting to FP fusion ENABLED for backward compatibility in Triton 3.9. The default will change to DISABLED in Triton 3.10; set TRITON_DEFAULT_FP_FUSION=1 to keep fusion enabled or =0 to adopt the new default early and silence this warning.
  warn_once(FP_FUSION_DEFAULT_WARNING)
[transformers] Ignoring clean_up_tokenization_spaces=True for BPE tokenizer TokenizersBackend. The clean_up_tokenization post-processing step is designed for WordPiece tokenizers and is destructive for BPE (it strips spaces before punctuation). Set clean_up_tokenization_spaces=False to suppress this warning, or set clean_up_tokenization_spaces_for_bpe_even_though_it_will_corrupt_output=True to force cleanup anyway.
Generating train.jsonl: 100%|███████████████████████████████████████████████████████| 2000/2000 [4:15:22<00:00,  7.66s/it, accepted=2000, rejected=426]
Saved 2000 samples to data/train.jsonl (Rejected: 426/2426 = 17.6%)

--- EDA Summary: train.jsonl (n=2000) ---
Class Distribution:
  - EXACT_MATCH           :  500 (25.0%)
  - PARTIAL_OR_NEGOTIABLE :  500 (25.0%)
  - CONSTRAINT_VIOLATION  :  500 (25.0%)
  - IRRELEVANT            :  500 (25.0%)
Avg Length -> Buyer: 50.0 words (261 chars) | Listing: 51.3 words (296 chars)
Trap Type Distribution:
  - completely different product type for sale th:  260 (13.0%)
  - subtle material, defect, or pickup dealbreake:  176 (8.8%)
  - implicit model-number match where the listing:  175 (8.8%)
  - asking price is 10-15% above the buyer's maxi:  175 (8.8%)
  - hard positive with mixed measurement units (m:  171 (8.6%)
  - unit conversion overflow or hidden-cost math :  170 (8.5%)
  - mixed measurement units that fit strictly ins:  164 (8.2%)
  - accessory, carrying bag/case, charger, spare :  162 (8.1%)
  - price and all stated specs strictly pass, EXC:  161 (8.1%)
  - implicit technical or model incompatibility w:  154 (7.7%)
  - hard positive using negation phrasing that ac:  154 (7.7%)
  - wanted post where the author is seeking to bu:   78 (3.9%)
Generating val.jsonl: 100%|███████████████████████████████████████████████████████████████| 300/300 [35:26<00:00,  7.09s/it, accepted=300, rejected=61]
Saved 300 samples to data/val.jsonl (Rejected: 61/361 = 16.9%)

--- EDA Summary: val.jsonl (n=300) ---
Class Distribution:
  - EXACT_MATCH           :   75 (25.0%)
  - PARTIAL_OR_NEGOTIABLE :   75 (25.0%)
  - CONSTRAINT_VIOLATION  :   75 (25.0%)
  - IRRELEVANT            :   75 (25.0%)
Avg Length -> Buyer: 49.0 words (258 chars) | Listing: 50.6 words (295 chars)
Trap Type Distribution:
  - completely different product type for sale th:   46 (15.3%)
  - unit conversion overflow or hidden-cost math :   35 (11.7%)
  - price and all stated specs strictly pass, EXC:   30 (10.0%)
  - hard positive using negation phrasing that ac:   28 (9.3%)
  - asking price is 10-15% above the buyer's maxi:   25 (8.3%)
  - implicit model-number match where the listing:   25 (8.3%)
  - hard positive with mixed measurement units (m:   22 (7.3%)
  - implicit technical or model incompatibility w:   21 (7.0%)
  - mixed measurement units that fit strictly ins:   20 (6.7%)
  - subtle material, defect, or pickup dealbreake:   19 (6.3%)
  - accessory, carrying bag/case, charger, spare :   19 (6.3%)
  - wanted post where the author is seeking to bu:   10 (3.3%)
Generating test_ood.jsonl: 100%|█████████████████████████████████████████████████████████| 400/400 [52:47<00:00,  7.92s/it, accepted=400, rejected=122]
Saved 400 samples to data/test_ood.jsonl (Rejected: 122/522 = 23.4%)

--- EDA Summary: test_ood.jsonl (n=400) ---
Class Distribution:
  - EXACT_MATCH           :  100 (25.0%)
  - PARTIAL_OR_NEGOTIABLE :  100 (25.0%)
  - CONSTRAINT_VIOLATION  :  100 (25.0%)
  - IRRELEVANT            :  100 (25.0%)
Avg Length -> Buyer: 53.7 words (280 chars) | Listing: 60.3 words (344 chars)
Trap Type Distribution:
  - completely different product type for sale th:   46 (11.5%)
  - unit conversion overflow or hidden-cost math :   42 (10.5%)
  - hard positive with mixed measurement units (m:   40 (10.0%)
  - price and all stated specs strictly pass, EXC:   38 (9.5%)
  - asking price is 10-15% above the buyer's maxi:   37 (9.2%)
  - subtle material, defect, or pickup dealbreake:   36 (9.0%)
  - implicit model-number match where the listing:   35 (8.8%)
  - accessory, carrying bag/case, charger, spare :   30 (7.5%)
  - mixed measurement units that fit strictly ins:   25 (6.2%)
  - hard positive using negation phrasing that ac:   25 (6.2%)
  - wanted post where the author is seeking to bu:   24 (6.0%)
  - implicit technical or model incompatibility w:   22 (5.5%)

Exported 60-sample human verification file to data/human_eval_subset.csv

--- TF-IDF Lexical Leakage Check (train.jsonl) ---
5-Fold CV Accuracy : 90.45% (Target: ~25%-40%, Gate: <=45%)
5-Fold CV Macro-F1 : 0.9042
Anti-Shortcut Gate : WARNING (High lexical leakage detected)
(big_brother_agentic_ai_env) jomul@Jonny-Laptop:/mnt/c/Documents and Settings/jomul/Bar_Ilan_Work/Classes/LLMs_And_Their_Applications/LLM_Class_Project-SpecDistill$  conda activate specdistill
(specdistill) jomul@Jonny-Laptop:/mnt/c/Documents and Settings/jomul/Bar_Ilan_Work/Classes/LLMs_And_Their_Applications/LLM_Class_Project-SpecDistill$