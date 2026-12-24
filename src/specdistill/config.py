import os
import yaml
from dataclasses import dataclass, field
from typing import Dict, Any, List, Optional
from pydantic import BaseModel, model_validator

LABELS = ["EXACT_MATCH", "PARTIAL_OR_NEGOTIABLE", "CONSTRAINT_VIOLATION", "IRRELEVANT"]

LABEL_DEFINITIONS = {
    "EXACT_MATCH": (
        "The listing is for the EXACT requested product category and strictly satisfies ALL buyer constraints: "
        "price <= max budget, dimensions strictly <= max limits (even when converted between mm/cm/m or inches/ft), "
        "compatible model/specs, condition >= requested condition, and pickup/delivery logistics satisfied."
    ),
    "PARTIAL_OR_NEGOTIABLE": (
        "The listing is for the EXACT requested product category and violates ZERO hard physical/technical constraints "
        "(keep ALL dimensions, weight, battery, and specs strictly within buyer limits!), EXCEPT either (a) asking price is "
        "10-15% above buyer's max budget while seller signals flexibility ('OBO', 'negotiable', 'open to offers'), "
        "OR (b) one secondary non-fatal specification requested by the buyer is omitted from the listing and requires clarification."
    ),
    "CONSTRAINT_VIOLATION": (
        "The listing is for the SAME product category with high keyword overlap, but explicitly or implicitly violates at least one "
        "hard buyer constraint: e.g., converted dimension exceeds max limit, incompatible hardware/mount/voltage/model generation, "
        "missing essential part or repair cost pushing total price over budget, or a forbidden material/condition/stairs dealbreaker."
    ),
    "IRRELEVANT": (
        "The listing is NOT a valid product for sale matching the requested item: either (a) an accessory, case, bag, charger, "
        "battery, or spare part ONLY rather than the main product, (b) a completely different product category sharing surface keywords, "
        "or (c) a wanted post where the author is seeking to buy the item rather than selling one."
    ),
}

LABEL_TEACHER_GUIDES = {
    "EXACT_MATCH": (
        "BLUEPRINT: Write a natural second-hand sale post for the exact requested item where EVERY number (price, weight, "
        "dimensions, battery, specs) strictly obeys the buyer's limits. Vary your wording naturally and do NOT repeat boilerplate phrases."
    ),
    "PARTIAL_OR_NEGOTIABLE": (
        "BLUEPRINT: Keep EVERY physical/technical spec (weight, dimensions, capacity, battery, condition, pickup) 100% IDENTICAL "
        "or strictly within buyer limits so NOTHING violates! ONLY make the price 10-15% higher than budget with 'OBO'/'negotiable', "
        "OR omit one minor secondary detail while staying within budget."
    ),
    "CONSTRAINT_VIOLATION": (
        "BLUEPRINT: Keep the same product category and overlapping keywords, but introduce ONE clear hard dealbreaker: "
        "either a converted dimension over max limit, an incompatible model/mount/voltage, a missing part cost pushing price over budget, "
        "or a forbidden material/stairs dealbreaker."
    ),
    "IRRELEVANT": (
        "BLUEPRINT: Follow ONLY the assigned Required Scenario below. Do NOT sell the requested main product, and do NOT use "
        "wanted/seeking phrasing unless the Required Scenario specifically asks for a buyer wanted post."
    ),
}

IN_DOMAIN = [
    "Living Room Furniture (Sofas, Desks, Tables)",
    "Laptops & PC Hardware",
    "Home Appliances (Dryers, Refrigerators, Coffee Machines)",
    "Musical Instruments (Guitars, Keyboards)",
]

OOD = [
    "Electric Bikes & Scooters",
    "DSLR/Mirrorless Cameras & Lenses",
    "Baby Strollers & Cribs",
]

CATEGORY_KEYWORDS = {
    "Living Room Furniture (Sofas, Desks, Tables)": ["sofa", "couch", "desk", "table", "chair", "sectional", "loveseat", "coffee table", "dining"],
    "Laptops & PC Hardware": ["laptop", "notebook", "macbook", "thinkpad", "pc", "desktop", "gpu", "cpu", "ram", "ssd", "monitor"],
    "Home Appliances (Dryers, Refrigerators, Coffee Machines)": ["dryer", "washer", "fridge", "refrigerator", "coffee", "espresso", "microwave", "dishwasher", "vacuum"],
    "Musical Instruments (Guitars, Keyboards)": ["guitar", "keyboard", "piano", "synth", "amp", "amplifier", "bass", "drum", "violin"],
    "Electric Bikes & Scooters": ["bike", "e-bike", "ebike", "scooter", "bicycle", "motor", "battery", "throttle", "unicycle"],
    "DSLR/Mirrorless Cameras & Lenses": ["camera", "dslr", "mirrorless", "lens", "canon", "nikon", "sony", "fuji", "megapixel", "mp", "sensor"],
    "Baby Strollers & Cribs": ["stroller", "crib", "bassinet", "pram", "car seat", "toddler", "infant", "baby", "harness"],
}

FORBIDDEN_CROSS_TOKENS = {
    "Electric Bikes & Scooters": ["windows 11", "windows 10", "core i5", "core i7", "dslr", "baby stroller", "crib"],
    "DSLR/Mirrorless Cameras & Lenses": ["windows 11", "windows 10", "core i5", "core i7", "baby stroller", "crib", "e-bike", "ebike"],
    "Baby Strollers & Cribs": ["windows 11", "windows 10", "core i5", "core i7", "dslr", "mirrorless", "e-bike", "ebike"],
    "Living Room Furniture (Sofas, Desks, Tables)": ["windows 11", "dslr", "stroller", "e-bike"],
    "Laptops & PC Hardware": ["stroller", "crib", "e-bike", "sofa", "couch"],
    "Home Appliances (Dryers, Refrigerators, Coffee Machines)": ["windows 11", "dslr", "stroller", "e-bike"],
    "Musical Instruments (Guitars, Keyboards)": ["windows 11", "dslr", "stroller", "e-bike"],
}

ACCESSORY_KEYWORDS = (
    "bag", "case", "charger", "battery", "mount", "organizer", "cover", "strap",
    "protector", "stand", "holder", "cable", "adapter", "hood", "cap", "manual",
    "box only", "shell", "pedal", "tire", "wheel", "rain cover", "cup holder"
)

ISO_KEYWORDS = ("iso", "looking to buy", "looking for", "wanted", "wtb", "in search of", "anyone selling")

PERSONAS = [
    "hurried mobile typer with casual slang, abbreviations, and minimal punctuation",
    "verbose spec-dumper listing messy technical numbers and features in one dense block",
    "moving-out seller mentioning apartment floor number, stairs, or elevator access",
    "casual private seller writing a natural, slightly unstructured second-hand listing",
]

LABEL_TRAPS = {
    "EXACT_MATCH": [
        "hard positive using negation phrasing that actually satisfies the buyer's alternative logistics or condition rule (e.g., upper floor with elevator access, or explicitly stating everything works cleanly without defects)",
        "hard positive with mixed measurement units (mm vs cm/m, or cm vs inches) where the listing's converted dimension is strictly SMALLER than the buyer's maximum limit",
        "implicit model-number match where the listing states only a real product model/trim from this exact category that satisfies the buyer's technical requirement",
    ],
    "PARTIAL_OR_NEGOTIABLE": [
        "asking price is 10-15% above the buyer's maximum budget while EVERY physical, dimensional, and technical constraint passes identically, and seller signals flexibility ('OBO' / 'negotiable')",
        "price and all stated specs strictly pass, EXCEPT seller omits one secondary detail requested by the buyer (e.g., exact weight, usage hours/cycles, or building elevator status)",
        "mixed measurement units that fit strictly inside buyer limits, paired with a slightly over-budget asking price (+10% to +15%) marked negotiable",
    ],
    "CONSTRAINT_VIOLATION": [
        "implicit technical or model incompatibility within this category (e.g., incompatible mount/voltage/generation/series inferred from the model name)",
        "unit conversion overflow or hidden-cost math trap (e.g., listing dimension in mm/cm exceeds buyer's m/inch max limit, OR base price + required missing part exceeds buyer's total budget)",
        "subtle material, defect, or pickup dealbreaker buried inside an enthusiastic listing (e.g., forbidden material trim, broken latch/part, or walk-up stairs when elevator/ground floor required)",
    ],
    "IRRELEVANT": [
        "accessory, carrying bag/case, charger, spare battery, mount, or replacement part ONLY rather than the actual main product requested by the buyer",
        "completely different product type for sale that shares a few surface keywords (e.g., monitor, stand, cover, or unrelated gear) instead of the requested product",
        "wanted post where the author is seeking to buy the item rather than offering one for sale",
    ],
}

PRICE_CUE_DIRECTIVES = [
    "Include 'OBO' or 'open to offers' next to the seller's price in c2c_listing (while keeping the actual price logic strictly consistent with Target Label).",
    "State a firm asking price without using the letters 'OBO' or 'negotiable' (unless Target Label requires signaling price flexibility).",
    "Mention 'cash or Venmo, price firm' or 'quick pickup' in c2c_listing while strictly obeying Target Label.",
]

FEW_SHOT_TURNS = [
    (
        "Buyer Request: Looking for a standing desk, max width 1.45m, under $250, motor must work smoothly.\n"
        "C2C Listing: Electric standing desk solid oak top 1600x800mm, motor works great! $200 OBO pickup only.\n"
        "Label:",
        "CONSTRAINT_VIOLATION",
    ),
    (
        "Buyer Request: Need iPhone 13 128GB, factory unlocked, zero screen scratches, budget $350.\n"
        "C2C Listing: Selling iPhone 13 128gb unlocked, screen is mint, asking $385 OBO flexible for serious buyers.\n"
        "Label:",
        "PARTIAL_OR_NEGOTIABLE",
    ),
    (
        "Buyer Request: Want a 3-seater fabric sofa (no leather), width 200-230cm, under $500, elevator or ground floor required.\n"
        "C2C Listing: Comfy microfiber 3-seater couch 2150mm wide, $450 OBO. Not ground floor, 4th floor with wide freight elevator.\n"
        "Label:",
        "EXACT_MATCH",
    ),
    (
        "Buyer Request: Looking for a Sony A7 III mirrorless camera body under $1,100.\n"
        "C2C Listing: Padded DSLR camera backpack and 2 extra NP-FZ100 batteries for Sony A7 series, $60 OBO.\n"
        "Label:",
        "IRRELEVANT",
    ),
]

SYS_PROMPT = (
    "You are an expert C2C marketplace evaluator and data synthesis engine. "
    "Your output MUST be valid JSON matching the requested Pydantic schema exactly."
)

COT_SYSTEM_PROMPT = (
    "You are an expert C2C marketplace reasoning engine. "
    "You analyze buyer constraints and unstructured listings step by step."
)


@dataclass
class QuantizationConfig:
    load_in_4bit: bool = True
    bnb_4bit_quant_type: str = "nf4"
    bnb_4bit_compute_dtype: str = "bfloat16"
    bnb_4bit_use_double_quant: bool = True


@dataclass
class ModelConfig:
    teacher_model_id: str = "meta-llama/Llama-3.1-8B-Instruct"
    student_model_id: str = "Qwen/Qwen2.5-7B-Instruct"
    quantization: QuantizationConfig = field(default_factory=QuantizationConfig)


@dataclass
class DataCountsConfig:
    train: int = 2000
    val: int = 300
    test: int = 400


@dataclass
class GenerationConfig:
    batch_size: int = 4
    max_new_tokens: int = 360
    temperature: float = 0.75
    top_p: float = 0.9
    max_length: int = 1280


@dataclass
class CounterfactualConfig:
    enabled: bool = False
    augment_ratio: float = 1.0
    pairs_file: str = "data/counterfactual_minimal_pairs.jsonl"


@dataclass
class DataConfig:
    train_file: str = "data/train.jsonl"
    val_file: str = "data/val.jsonl"
    test_file: str = "data/test_ood.jsonl"
    counts: DataCountsConfig = field(default_factory=DataCountsConfig)
    generation: GenerationConfig = field(default_factory=GenerationConfig)
    counterfactual: CounterfactualConfig = field(default_factory=CounterfactualConfig)


@dataclass
class LoRAConfig:
    r: int = 16
    lora_alpha: int = 32
    lora_dropout: float = 0.05
    target_modules: List[str] = field(default_factory=lambda: [
        "q_proj", "k_proj", "v_proj", "o_proj", "gate_proj", "up_proj", "down_proj"
    ])


@dataclass
class HyperparamsConfig:
    num_train_epochs: int = 2
    per_device_train_batch_size: int = 1
    gradient_accumulation_steps: int = 16
    max_length: int = 352
    learning_rate: float = 2.0e-4
    lr_scheduler_type: str = "cosine"
    warmup_ratio: float = 0.05
    optim: str = "paged_adamw_8bit"
    save_steps: int = 5


@dataclass
class TrainConfig:
    strategy: str = "label_only_sft"
    lora: LoRAConfig = field(default_factory=LoRAConfig)
    hyperparams: HyperparamsConfig = field(default_factory=HyperparamsConfig)


@dataclass
class EvalConfig:
    batch_size: int = 4
    max_new_tokens_label: int = 30
    max_new_tokens_cot: int = 180


@dataclass
class MultimodalConfig:
    enabled: bool = False
    vision_backbone: str = "google/vit-base-patch16-224"


@dataclass
class ProjectConfig:
    name: str = "specdistill_qwen2.5_7b_qlora"
    seed: int = 42
    output_dir: str = "models/specdistill-qwen2.5-7b-qlora"
    models: ModelConfig = field(default_factory=ModelConfig)
    data: DataConfig = field(default_factory=DataConfig)
    training: TrainConfig = field(default_factory=TrainConfig)
    evaluation: EvalConfig = field(default_factory=EvalConfig)
    multimodal_hook: MultimodalConfig = field(default_factory=MultimodalConfig)


class ConfigLoader:
    @staticmethod
    def from_yaml(config_path: str = "configs/default_experiment.yaml") -> ProjectConfig:
        if not os.path.exists(config_path):
            raise FileNotFoundError(f"Configuration file not found: {config_path}")
        with open(config_path, "r", encoding="utf-8") as f:
            raw = yaml.safe_load(f) or {}

        exp = raw.get("experiment", {})
        models = raw.get("models", {})
        quant = models.get("quantization", {})
        data = raw.get("data", {})
        counts = data.get("counts", {})
        gen = data.get("generation", {})
        cf = data.get("counterfactual", {})
        training = raw.get("training", {})
        lora = training.get("lora", {})
        hp = training.get("hyperparams", {})
        ev = raw.get("evaluation", {})
        mm = raw.get("multimodal_hook", {})

        return ProjectConfig(
            name=exp.get("name", "specdistill_qwen2.5_7b_qlora"),
            seed=exp.get("seed", 42),
            output_dir=exp.get("output_dir", "models/specdistill-qwen2.5-7b-qlora"),
            models=ModelConfig(
                teacher_model_id=models.get("teacher_model_id", "meta-llama/Llama-3.1-8B-Instruct"),
                student_model_id=models.get("student_model_id", "Qwen/Qwen2.5-7B-Instruct"),
                quantization=QuantizationConfig(
                    load_in_4bit=quant.get("load_in_4bit", True),
                    bnb_4bit_quant_type=quant.get("bnb_4bit_quant_type", "nf4"),
                    bnb_4bit_compute_dtype=quant.get("bnb_4bit_compute_dtype", "bfloat16"),
                    bnb_4bit_use_double_quant=quant.get("bnb_4bit_use_double_quant", True),
                ),
            ),
            data=DataConfig(
                train_file=data.get("train_file", "data/train.jsonl"),
                val_file=data.get("val_file", "data/val.jsonl"),
                test_file=data.get("test_file", "data/test_ood.jsonl"),
                counts=DataCountsConfig(
                    train=counts.get("train", 2000),
                    val=counts.get("val", 300),
                    test=counts.get("test", 400),
                ),
                generation=GenerationConfig(
                    batch_size=gen.get("batch_size", 4),
                    max_new_tokens=gen.get("max_new_tokens", 360),
                    temperature=gen.get("temperature", 0.75),
                    top_p=gen.get("top_p", 0.9),
                    max_length=gen.get("max_length", 1280),
                ),
                counterfactual=CounterfactualConfig(
                    enabled=cf.get("enabled", False),
                    augment_ratio=cf.get("augment_ratio", 1.0),
                    pairs_file=cf.get("pairs_file", "data/counterfactual_minimal_pairs.jsonl"),
                ),
            ),
            training=TrainConfig(
                strategy=training.get("strategy", "label_only_sft"),
                lora=LoRAConfig(
                    r=lora.get("r", 16),
                    lora_alpha=lora.get("lora_alpha", 32),
                    lora_dropout=lora.get("lora_dropout", 0.05),
                    target_modules=lora.get("target_modules", [
                        "q_proj", "k_proj", "v_proj", "o_proj", "gate_proj", "up_proj", "down_proj"
                    ]),
                ),
                hyperparams=HyperparamsConfig(
                    num_train_epochs=hp.get("num_train_epochs", 2),
                    per_device_train_batch_size=hp.get("per_device_train_batch_size", 1),
                    gradient_accumulation_steps=hp.get("gradient_accumulation_steps", 16),
                    max_length=hp.get("max_length", 352),
                    learning_rate=hp.get("learning_rate", 2.0e-4),
                    lr_scheduler_type=hp.get("lr_scheduler_type", "cosine"),
                    warmup_ratio=hp.get("warmup_ratio", 0.05),
                    optim=hp.get("optim", "paged_adamw_8bit"),
                    save_steps=hp.get("save_steps", 5),
                ),
            ),
            evaluation=EvalConfig(
                batch_size=ev.get("batch_size", 4),
                max_new_tokens_label=ev.get("max_new_tokens_label", 30),
                max_new_tokens_cot=ev.get("max_new_tokens_cot", 180),
            ),
            multimodal_hook=MultimodalConfig(
                enabled=mm.get("enabled", False),
                vision_backbone=mm.get("vision_backbone", "google/vit-base-patch16-224"),
            ),
        )
