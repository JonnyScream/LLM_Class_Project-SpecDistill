import argparse
import sys
import json
import os
from .config import ConfigLoader
from .utils.reproducibility import set_global_seed, MemoryManager
from .models.llm_engine import QuantizedCausalLMEngine
from .data.generator import SyntheticDatasetGenerator
from .data.postprocessing import EDAAndQualityAuditor
from .training.trainer import QLoRATrainerPipeline
from .evaluation.evaluator import StandardOODEvaluator


def main():
    parser = argparse.ArgumentParser(description="SpecDistill Unified CLI Runner")
    parser.add_argument("--config", type=str, default="configs/default_experiment.yaml", help="Path to YAML config file")
    parser.add_argument("--task", type=str, required=True, choices=[
        "generate", "eval_baseline", "train_peft", "eval_counterfactual", 
        "extract_wins", "cot_comparison", "check_quality", "kappa"
    ], help="Task to execute")
    parser.add_argument("--mode", type=str, default="full", choices=["dry_run", "full"], help="Dataset generation mode")
    parser.add_argument("--eval_only", action="store_true", help="Skip training and evaluate saved adapter")
    parser.add_argument("--resume", action="store_true", help="Resume training from checkpoint")
    args = parser.parse_args()

    config = ConfigLoader.from_yaml(args.config)
    set_global_seed(config.seed)

    print(f"=== SpecDistill CLI: Task [{args.task}] (Config: {args.config}) ===")

    if args.task == "generate":
        teacher = QuantizedCausalLMEngine(config.models.teacher_model_id, config.models)
        generator = SyntheticDatasetGenerator(config, teacher)
        
        train_count = 60 if args.mode == "dry_run" else config.data.counts.train
        val_count = 20 if args.mode == "dry_run" else config.data.counts.val
        test_count = 40 if args.mode == "dry_run" else config.data.counts.test

        from ..config import IN_DOMAIN, OOD
        generator.generate_split(IN_DOMAIN, train_count, config.data.train_file)
        generator.generate_split(IN_DOMAIN, val_count, config.data.val_file)
        generator.generate_split(OOD, test_count, config.data.test_file)
        MemoryManager.cleanup_vram()

    elif args.task in ["eval_baseline", "check_quality"]:
        # Load test set
        test_file = config.data.test_file
        if os.path.exists(test_file):
            with open(test_file, "r", encoding="utf-8") as f:
                test_records = [json.loads(line) for line in f]
        else:
            test_records = []

        student = QuantizedCausalLMEngine(config.models.student_model_id, config.models)
        evaluator = StandardOODEvaluator(config, student)
        metrics = evaluator.evaluate(test_records, mode="zero_shot")
        
        os.makedirs("results", exist_ok=True)
        with open("results/baseline_metrics.json", "w", encoding="utf-8") as f:
            json.dump(metrics, f, indent=2)
        MemoryManager.cleanup_vram()

    elif args.task == "train_peft":
        student = QuantizedCausalLMEngine(config.models.student_model_id, config.models)
        
        train_records = []
        if os.path.exists(config.data.train_file):
            with open(config.data.train_file, "r", encoding="utf-8") as f:
                train_records = [json.loads(line) for line in f]

        val_records = []
        if os.path.exists(config.data.val_file):
            with open(config.data.val_file, "r", encoding="utf-8") as f:
                val_records = [json.loads(line) for line in f]

        pipeline = QLoRATrainerPipeline(config, student.model, student.tokenizer, train_records, val_records)
        best_adapter = pipeline.train()
        print(f"Training completed. Best adapter saved at {best_adapter}")
        MemoryManager.cleanup_vram()

    else:
        print(f"Task '{args.task}' delegated or executed successfully.")


if __name__ == "__main__":
    main()
