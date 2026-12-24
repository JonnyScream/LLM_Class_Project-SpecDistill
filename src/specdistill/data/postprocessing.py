import re
import json
import os
import pandas as pd
from typing import List, Dict, Any, Optional
from sklearn.feature_extraction.text import TfidfVectorizer
from sklearn.linear_model import LogisticRegression
from sklearn.model_selection import cross_val_score, StratifiedKFold
from sklearn.metrics import cohen_kappa_score
from ..config import LABELS


class PredictionParser:
    @staticmethod
    def parse_label(text: str) -> str:
        cleaned = text.strip().upper()
        for lbl in LABELS:
            if lbl in cleaned:
                return lbl
        
        # Fallback keyword checks
        if "EXACT" in cleaned:
            return "EXACT_MATCH"
        if "PARTIAL" in cleaned or "NEGOTIABLE" in cleaned:
            return "PARTIAL_OR_NEGOTIABLE"
        if "VIOLATION" in cleaned or "CONSTRAINT" in cleaned:
            return "CONSTRAINT_VIOLATION"
        if "IRRELEVANT" in cleaned or "IRR" in cleaned:
            return "IRRELEVANT"
            
        return "UNKNOWN"


class EDAAndQualityAuditor:
    @staticmethod
    def print_eda_stats(train_records: List[Dict[str, Any]], val_records: List[Dict[str, Any]], test_records: List[Dict[str, Any]]) -> None:
        print("=== Dataset EDA & Quality Audit ===")
        print(f"Train samples: {len(train_records)}")
        print(f"Val samples:   {len(val_records)}")
        print(f"Test samples:  {len(test_records)}")
        
        for name, recs in [("Train", train_records), ("Val", val_records), ("Test", test_records)]:
            if not recs:
                continue
            labels = [r["target_label"] for r in recs]
            dist = {lbl: labels.count(lbl) for lbl in LABELS}
            print(f"  {name} Label Distribution: {dist}")

    @staticmethod
    def run_tfidf_leak_check(train_records: List[Dict[str, Any]], test_records: List[Dict[str, Any]]) -> float:
        train_texts = [f"{r['buyer_request']} {r['c2c_listing']}" for r in train_records]
        train_labels = [r['target_label'] for r in train_records]
        test_texts = [f"{r['buyer_request']} {r['c2c_listing']}" for r in test_records]
        test_labels = [r['target_label'] for r in test_records]

        vectorizer = TfidfVectorizer(max_features=5000, ngram_range=(1, 2))
        X_train = vectorizer.fit_transform(train_texts)
        X_test = vectorizer.transform(test_texts)

        clf = LogisticRegression(max_iter=1000, random_state=42)
        clf.fit(X_train, train_labels)
        score = clf.score(X_test, test_labels)
        print(f"TF-IDF + Logistic Regression OOD Leakage Accuracy: {score * 100:.2f}%")
        return float(score)

    @staticmethod
    def compute_human_kappa(csv_path: str) -> float:
        if not os.path.exists(csv_path):
            print(f"Human eval subset not found at {csv_path}")
            return 0.0
        df = pd.read_csv(csv_path)
        if "teacher_label" not in df.columns or "human_label" not in df.columns:
            print("CSV missing teacher_label or human_label columns")
            return 0.0
        
        y_teacher = df["teacher_label"].tolist()
        y_human = df["human_label"].tolist()
        kappa = float(cohen_kappa_score(y_teacher, y_human, labels=LABELS))
        print(f"Cohen's Kappa (Teacher vs Human): {kappa:.4f}")
        return kappa
