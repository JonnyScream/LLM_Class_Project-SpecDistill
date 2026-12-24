import os
import json
import random
from typing import List, Dict, Any, Optional
from ..config import ProjectConfig, LABELS, IN_DOMAIN, OOD, PERSONAS, LABEL_TRAPS, PRICE_CUE_DIRECTIVES
from ..models.llm_engine import QuantizedCausalLMEngine
from .preprocessing import ChatPromptFormatter, DataCleanerAndValidator, MarketPair


class SyntheticDatasetGenerator:
    def __init__(self, config: ProjectConfig, teacher_engine: QuantizedCausalLMEngine):
        self.config = config
        self.teacher = teacher_engine

    def generate_split(self, categories: List[str], target_count: int, output_path: str) -> List[Dict[str, Any]]:
        os.makedirs(os.path.dirname(output_path), exist_ok=True)
        assert target_count % len(LABELS) == 0, f"target_count ({target_count}) must be divisible by {len(LABELS)}"
        per_class_quota = target_count // len(LABELS)

        records = []
        class_counts = {lbl: 0 for lbl in LABELS}
        category_counts = {cat: 0 for cat in categories}

        # Quota allocation per category
        cat_quota = target_count // len(categories)

        print(f"Generating {target_count} samples for {output_path} across categories {categories}...")
        
        batch_size = self.config.data.generation.batch_size
        max_tokens = self.config.data.generation.max_new_tokens
        temp = self.config.data.generation.temperature
        top_p = self.config.data.generation.top_p

        with open(output_path, "w", encoding="utf-8") as f:
            while len(records) < target_count:
                # Determine needed label and category
                needed_labels = [lbl for lbl, cnt in class_counts.items() if cnt < per_class_quota]
                if not needed_labels:
                    break
                target_label = random.choice(needed_labels)
                
                needed_cats = [c for c, cnt in category_counts.items() if cnt < target_count // len(categories)]
                category = random.choice(needed_cats if needed_cats else categories)

                persona = random.choice(PERSONAS)
                trap_type = random.choice(LABEL_TRAPS[target_label])
                price_cue = random.choice(PRICE_CUE_DIRECTIVES)

                prompt = ChatPromptFormatter.format_teacher_prompt(category, target_label, trap_type, persona, price_cue)
                
                raw_outputs = self.teacher.generate([prompt], max_new_tokens=max_tokens, temperature=temp, top_p=top_p)
                raw_text = raw_outputs[0]

                parsed_json = DataCleanerAndValidator.extract_valid_json(raw_text)
                if not parsed_json:
                    continue

                try:
                    pair = MarketPair(**parsed_json)
                except Exception:
                    continue

                sample = {
                    "category": category,
                    "target_label": target_label,
                    "explanation": pair.explanation,
                    "buyer_request": pair.buyer_request,
                    "c2c_listing": pair.c2c_listing,
                }

                if not DataCleanerAndValidator.is_consistent_sample(sample, target_label, category):
                    continue

                records.append(sample)
                class_counts[target_label] += 1
                category_counts[category] += 1

                f.write(json.dumps(sample, ensure_ascii=False) + "\n")
                f.flush()

                if len(records) % 50 == 0:
                    print(f"Generated {len(records)} / {target_count} samples...")

        print(f"Successfully saved {len(records)} samples to {output_path}")
        return records


class CounterfactualBuilder:
    CURATED_OOD_MINIMAL_PAIRS = [
        {
            "pair_id": "cf_ebike_01",
            "category": "Electric Bikes & Scooters",
            "instance_a": {
                "buyer_request": "Looking for commuter e-bike, max weight 22kg, top speed 25 km/h, under $800, range at least 40km.",
                "c2c_listing": "Foldable commuter e-bike 21.5kg total weight, 25kmh top speed, 45km range on full charge. $750 cash.",
                "target_label": "EXACT_MATCH"
            },
            "instance_b": {
                "buyer_request": "Looking for commuter e-bike, max weight 22kg, top speed 25 km/h, under $800, range at least 40km.",
                "c2c_listing": "Foldable commuter e-bike 23.8kg total weight, 25kmh top speed, 45km range on full charge. $750 cash.",
                "target_label": "CONSTRAINT_VIOLATION"
            }
        },
        {
            "pair_id": "cf_camera_01",
            "category": "DSLR/Mirrorless Cameras & Lenses",
            "instance_a": {
                "buyer_request": "Want mirrorless camera body under $900, sensor 24MP+, shutter count under 30k.",
                "c2c_listing": "Sony mirrorless camera body 24.2 megapixels, shutter count 18,500. $850 OBO.",
                "target_label": "EXACT_MATCH"
            },
            "instance_b": {
                "buyer_request": "Want mirrorless camera body under $900, sensor 24MP+, shutter count under 30k.",
                "c2c_listing": "Sony mirrorless camera body 24.2 megapixels, shutter count 45,000 clicks. $850 OBO.",
                "target_label": "CONSTRAINT_VIOLATION"
            }
        },
        {
            "pair_id": "cf_stroller_01",
            "category": "Baby Strollers & Cribs",
            "instance_a": {
                "buyer_request": "Looking for lightweight baby stroller, folded width under 60cm, weight max 9kg, under $300.",
                "c2c_listing": "Compact folding travel stroller 55cm width when folded, 8.2kg total weight. $270 cash.",
                "target_label": "EXACT_MATCH"
            },
            "instance_b": {
                "buyer_request": "Looking for lightweight baby stroller, folded width under 60cm, weight max 9kg, under $300.",
                "c2c_listing": "Compact folding travel stroller 65cm width when folded, 8.2kg total weight. $270 cash.",
                "target_label": "CONSTRAINT_VIOLATION"
            }
        }
    ]

    @classmethod
    def get_minimal_pairs(cls) -> List[Dict[str, Any]]:
        return cls.CURATED_OOD_MINIMAL_PAIRS
