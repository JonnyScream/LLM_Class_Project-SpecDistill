import os
import json
import time
import torch
import numpy as np
from typing import List, Dict, Any, Optional
from sklearn.metrics import accuracy_score, f1_score, classification_report
from ..config import ProjectConfig, LABELS
from ..data.preprocessing import ChatPromptFormatter
from ..data.postprocessing import PredictionParser


class StandardOODEvaluator:
    def __init__(self, config: ProjectConfig, engine: Any):
        self.config = config
        self.engine = engine

    def evaluate(self, records: List[Dict[str, Any]], mode: str = "zero_shot") -> Dict[str, Any]:
        prompts = []
        gold_labels = [r["target_label"] for r in records]

        for r in records:
            if mode == "few_shot":
                p = ChatPromptFormatter.format_few_shot_prompt(r["buyer_request"], r["c2c_listing"])
            else:
                p = ChatPromptFormatter.format_student_sft_prompt(r["buyer_request"], r["c2c_listing"])
            prompts.append(p)

        start_time = time.time()
        # GPU warmup / sync
        if torch.cuda.is_available():
            torch.cuda.synchronize()

        outputs = self.engine.generate(prompts, max_new_tokens=self.config.evaluation.max_new_tokens_label, temperature=0.0)

        if torch.cuda.is_available():
            torch.cuda.synchronize()
        elapsed = time.time() - start_time

        preds = [PredictionParser.parse_label(out) for out in outputs]
        latency_ms = (elapsed * 1000.0) / max(len(records), 1)

        unknown_count = preds.count("UNKNOWN")
        unknown_rate = (unknown_count / max(len(preds), 1)) * 100.0

        acc = accuracy_score(gold_labels, preds)
        macro_f1 = f1_score(gold_labels, preds, average="macro", zero_division=0)

        metrics = {
            "accuracy": float(acc),
            "macro_f1": float(macro_f1),
            "unknown_rate_pct": float(unknown_rate),
            "latency_ms_per_sample": float(latency_ms),
            "total_samples": len(records),
        }
        print(f"Evaluation ({mode}): Accuracy={acc*100:.2f}%, Macro-F1={macro_f1:.4f}, UNKNOWN={unknown_rate:.2f}%, Latency={latency_ms:.2f}ms/sample")
        return metrics


class CounterfactualEvaluator:
    def __init__(self, config: ProjectConfig):
        self.config = config

    def score_minimal_pairs(self, pairs: List[Dict[str, Any]], model_predictions: Dict[str, str]) -> Dict[str, Any]:
        # Evaluates instance accuracy and pairwise flip accuracy
        correct = 0
        total = 0
        flips = 0
        total_pairs = len(pairs)

        for pair in pairs:
            inst_a = pair["instance_a"]
            inst_b = pair["instance_b"]
            
            pred_a = model_predictions.get(inst_a.get("id"), "UNKNOWN")
            pred_b = model_predictions.get(inst_b.get("id"), "UNKNOWN")

            if pred_a == inst_a["target_label"]:
                correct += 1
            if pred_b == inst_b["target_label"]:
                correct += 1
            total += 2

            if pred_a != pred_b:
                flips += 1

        instance_acc = correct / max(total, 1)
        pairwise_flip_acc = flips / max(total_pairs, 1)

        return {
            "instance_accuracy": float(instance_acc),
            "pairwise_flip_accuracy": float(pairwise_flip_acc),
            "blind_invariant_rate": float(1.0 - pairwise_flip_acc),
        }


class QualitativeTrapAnalyzer:
    @staticmethod
    def extract_wins(records: List[Dict[str, Any]], predictions: List[str]) -> List[Dict[str, Any]]:
        wins = []
        for r, pred in zip(records, predictions):
            if pred == r["target_label"]:
                wins.append({
                    "buyer_request": r["buyer_request"],
                    "c2c_listing": r["c2c_listing"],
                    "target_label": r["target_label"],
                    "explanation": r.get("explanation", ""),
                })
        return wins
