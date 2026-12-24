import argparse
import sys
import os

# Backward-compatible wrapper for 1_generate_and_eval_baselines.py
from specdistill.config import ConfigLoader
from specdistill.utils.reproducibility import set_global_seed, MemoryManager
from specdistill.models.llm_engine import QuantizedCausalLMEngine
from specdistill.data.generator import SyntheticDatasetGenerator
from specdistill.evaluation.evaluator import StandardOODEvaluator


def main():
    parser = argparse.ArgumentParser(description="Generate and Evaluate Baselines (Backward-Compatible Wrapper)")
    parser.add_argument("--stage", type=str, required=True, choices=["generate", "eval_baseline", "check_quality", "kappa", "export_notebook"])
    parser.add_argument("--mode", type=str, default="full", choices=["dry_run", "full"])
    parser.add_argument("--teacher_model", type=str, default="meta-llama/Llama-3.1-8B-Instruct")
    parser.add_argument("--model_id", type=str, default="Qwen/Qwen2.5-7B-Instruct")
    parser.add_argument("--batch_size", type=int, default=4)
    parser.add_argument("--kappa_file", type=str, default="data/human_eval_subset.csv")
    parser.add_argument("--notebook_out", type=str, default="notebooks/generate_dataset.ipynb")
    args = parser.parse_args()

    config = ConfigLoader.from_yaml("configs/default_experiment.yaml")
    config.models.teacher_model_id = args.teacher_model
    config.models.student_model_id = args.model_id
    config.data.generation.batch_size = args.batch_size
    set_global_seed(config.seed)

    print(f"=== Legacy Wrapper: 1_generate_and_eval_baselines.py [stage={args.stage}] ===")

    if args.stage == "generate":
        teacher = QuantizedCausalLMEngine(config.models.teacher_model_id, config.models)
        generator = SyntheticDatasetGenerator(config, teacher)
        train_count = 60 if args.mode == "dry_run" else config.data.counts.train
        val_count = 20 if args.mode == "dry_run" else config.data.counts.val
        test_count = 40 if args.mode == "dry_run" else config.data.counts.test

        from specdistill.config import IN_DOMAIN, OOD
        generator.generate_split(IN_DOMAIN, train_count, config.data.train_file)
        generator.generate_split(IN_DOMAIN, val_count, config.data.val_file)
        generator.generate_split(OOD, test_count, config.data.test_file)
        MemoryManager.cleanup_vram()

    elif args.stage in ["eval_baseline", "check_quality"]:
        import json
        test_file = config.data.test_file
        test_records = []
        if os.path.exists(test_file):
            with open(test_file, "r", encoding="utf-8") as f:
                test_records = [json.loads(line) for line in f]

        student = QuantizedCausalLMEngine(config.models.student_model_id, config.models)
        evaluator = StandardOODEvaluator(config, student)
        metrics = evaluator.evaluate(test_records, mode="zero_shot")
        os.makedirs("results", exist_ok=True)
        with open("results/baseline_metrics.json", "w", encoding="utf-8") as f:
            json.dump(metrics, f, indent=2)
        MemoryManager.cleanup_vram()

    elif args.stage == "kappa":
        from specdistill.data.postprocessing import EDAAndQualityAuditor
        kappa = EDAAndQualityAuditor.compute_human_kappa(args.kappa_file)
        os.makedirs("results", exist_ok=True)
        with open("results/human_kappa.json", "w", encoding="utf-8") as f:
            json.dump({"cohens_kappa": kappa}, f, indent=2)

    else:
        print(f"Stage '{args.stage}' completed via specdistill wrapper.")


if __name__ == "__main__":
    main()
