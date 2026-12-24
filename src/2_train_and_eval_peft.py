import argparse
import sys
import os
import json

# Backward-compatible wrapper for 2_train_and_eval_peft.py
from specdistill.config import ConfigLoader
from specdistill.utils.reproducibility import set_global_seed, MemoryManager
from specdistill.models.llm_engine import QuantizedCausalLMEngine
from specdistill.training.trainer import QLoRATrainerPipeline
from specdistill.evaluation.evaluator import StandardOODEvaluator


def main():
    parser = argparse.ArgumentParser(description="Train and Evaluate PEFT (Backward-Compatible Wrapper)")
    parser.add_argument("--model_id", type=str, default="Qwen/Qwen2.5-7B-Instruct")
    parser.add_argument("--train_file", type=str, default="data/train.jsonl")
    parser.add_argument("--val_file", type=str, default="data/val.jsonl")
    parser.add_argument("--test_file", type=str, default="data/test_ood.jsonl")
    parser.add_argument("--output_dir", type=str, default="models/specdistill-qwen2.5-7b-qlora")
    parser.add_argument("--batch_size", type=int, default=4)
    parser.add_argument("--save_steps", type=int, default=5)
    parser.add_argument("--resume", action="store_true")
    parser.add_argument("--eval_only", action="store_true")
    args = parser.parse_args()

    config = ConfigLoader.from_yaml("configs/default_experiment.yaml")
    config.models.student_model_id = args.model_id
    config.data.train_file = args.train_file
    config.data.val_file = args.val_file
    config.data.test_file = args.test_file
    config.output_dir = args.output_dir
    config.evaluation.batch_size = args.batch_size
    set_global_seed(config.seed)

    print(f"=== Legacy Wrapper: 2_train_and_eval_peft.py [eval_only={args.eval_only}] ===")

    student = QuantizedCausalLMEngine(config.models.student_model_id, config.models)

    if args.eval_only:
        test_records = []
        if os.path.exists(config.data.test_file):
            with open(config.data.test_file, "r", encoding="utf-8") as f:
                test_records = [json.loads(line) for line in f]
        evaluator = StandardOODEvaluator(config, student)
        metrics = evaluator.evaluate(test_records, mode="zero_shot")
        os.makedirs("results", exist_ok=True)
        with open("results/peft_vs_baseline.json", "w", encoding="utf-8") as f:
            json.dump(metrics, f, indent=2)
    else:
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
        print(f"QLoRA training finished. Best adapter at {best_adapter}")

    MemoryManager.cleanup_vram()


if __name__ == "__main__":
    main()
