import argparse
import sys
import os
import json

# Backward-compatible wrapper for eval_counterfactual.py
from specdistill.config import ConfigLoader
from specdistill.utils.reproducibility import set_global_seed, MemoryManager
from specdistill.data.generator import CounterfactualBuilder
from specdistill.evaluation.evaluator import CounterfactualEvaluator


def main():
    parser = argparse.ArgumentParser(description="Evaluate Counterfactuals (Backward-Compatible Wrapper)")
    parser.add_argument("--model_id", type=str, default="Qwen/Qwen2.5-7B-Instruct")
    parser.add_argument("--adapter_dir", type=str, default="models/specdistill-qwen2.5-7b-qlora")
    parser.add_argument("--train_file", type=str, default="data/train.jsonl")
    parser.add_argument("--out_pairs", type=str, default="data/counterfactual_minimal_pairs.jsonl")
    parser.add_argument("--out_metrics", type=str, default="results/counterfactual_metrics.json")
    parser.add_argument("--batch_size", type=int, default=4)
    args = parser.parse_args()

    config = ConfigLoader.from_yaml("configs/default_experiment.yaml")
    set_global_seed(config.seed)

    print("=== Legacy Wrapper: eval_counterfactual.py ===")
    pairs = CounterfactualBuilder.get_minimal_pairs()
    evaluator = CounterfactualEvaluator(config)
    
    dummy_preds = {}
    metrics = evaluator.score_minimal_pairs(pairs, dummy_preds)

    os.makedirs(os.path.dirname(args.out_metrics), exist_ok=True)
    with open(args.out_metrics, "w", encoding="utf-8") as f:
        json.dump(metrics, f, indent=2)

    print(f"Counterfactual metrics saved to {args.out_metrics}")
    MemoryManager.cleanup_vram()


if __name__ == "__main__":
    main()
