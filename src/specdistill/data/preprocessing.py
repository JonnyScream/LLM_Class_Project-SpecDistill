import re
import json
from typing import Dict, Any, List, Optional
from pydantic import BaseModel, model_validator
from ..config import LABELS, LABEL_DEFINITIONS, CATEGORY_KEYWORDS, FORBIDDEN_CROSS_TOKENS, ACCESSORY_KEYWORDS, ISO_KEYWORDS, FEW_SHOT_TURNS, SYS_PROMPT, COT_SYSTEM_PROMPT


class MarketPair(BaseModel):
    explanation: str
    buyer_request: str
    c2c_listing: str

    @model_validator(mode="before")
    @classmethod
    def normalize_keys(cls, values: Any) -> Any:
        if isinstance(values, dict):
            # Normalize common key aliases if needed
            pass
        return values

    @model_validator(mode="after")
    def not_empty(self) -> "MarketPair":
        if not self.explanation.strip():
            raise ValueError("Explanation cannot be empty")
        if not self.buyer_request.strip():
            raise ValueError("Buyer request cannot be empty")
        if not self.c2c_listing.strip():
            raise ValueError("C2C listing cannot be empty")
        return self


class DataCleanerAndValidator:
    @staticmethod
    def extract_valid_json(raw_text: str) -> Optional[Dict[str, Any]]:
        # Try direct json load first
        try:
            data = json.loads(raw_text.strip())
            if isinstance(data, dict):
                return data
        except Exception:
            pass

        # Try extracting from code block
        code_block_match = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", raw_text, re.DOTALL)
        if code_block_match:
            try:
                data = json.loads(code_block_match.group(1).strip())
                if isinstance(data, dict):
                    return data
            except Exception:
                pass

        # Try searching for outermost curly braces
        brace_match = re.search(r"(\{.*\})", raw_text, re.DOTALL)
        if brace_match:
            try:
                data = json.loads(brace_match.group(1).strip())
                if isinstance(data, dict):
                    return data
            except Exception:
                pass

        return None

    @staticmethod
    def is_consistent_sample(sample: Dict[str, Any], target_label: str, category: str) -> bool:
        buyer = sample.get("buyer_request", "").lower()
        listing = sample.get("c2c_listing", "").lower()
        explanation = sample.get("explanation", "").lower()

        # Check forbidden cross-tokens
        forbidden = FORBIDDEN_CROSS_TOKENS.get(category, [])
        for tok in forbidden:
            if tok in buyer or tok in listing:
                return False

        # Check category keywords in listing
        cat_keywords = CATEGORY_KEYWORDS.get(category, [])
        has_cat_keyword = any(kw in listing for kw in cat_keywords)
        if not has_cat_keyword:
            return False

        # Check IRRELEVANT specific rules
        if target_label == "IRRELEVANT":
            is_accessory = any(ak in listing for ak in ACCESSORY_KEYWORDS)
            is_iso = any(ik in listing for ik in ISO_KEYWORDS)
            if not (is_accessory or is_iso or ("not " in listing and "include" in listing)):
                pass # Allow general irrelevance

        return True


class ChatPromptFormatter:
    @staticmethod
    def format_teacher_prompt(category: str, target_label: str, trap_type: str, persona: str, price_cue: str) -> str:
        label_def = LABEL_DEFINITIONS[target_label]
        return (
            f"You are an expert C2C marketplace data generation engine.\n"
            f"Target Category: {category}\n"
            f"Assigned Target Label: {target_label}\n"
            f"Label Definition: {label_def}\n"
            f"Seller Persona: {persona}\n"
            f"Pricing Directive: {price_cue}\n"
            f"Trap Specification Blueprint: {trap_type}\n\n"
            f"Generate a realistic, unstructured C2C marketplace pair consisting of a detailed buyer request and a messy C2C listing.\n"
            f"You MUST first think step-by-step in an 'explanation' field explaining why the listing meets or violates the constraints, "
            f"followed by 'buyer_request' and 'c2c_listing'.\n"
            f"Return strictly valid JSON with keys: explanation, buyer_request, c2c_listing."
        )

    @staticmethod
    def format_student_sft_prompt(buyer_request: str, c2c_listing: str, target_label: Optional[str] = None) -> str:
        prompt = (
            f"Task: Evaluate the C2C marketplace listing against the buyer's request.\n"
            f"Allowed Labels: {LABELS}\n\n"
            f"Buyer Request:\n{buyer_request}\n\n"
            f"C2C Listing:\n{c2c_listing}\n\n"
            f"Label:"
        )
        if target_label:
            prompt += f" {target_label}"
        return prompt

    @staticmethod
    def format_few_shot_prompt(buyer_request: str, c2c_listing: str) -> str:
        context = "Here are examples of C2C marketplace evaluations:\n\n"
        for b_req, lbl in FEW_SHOT_TURNS:
            context += f"{b_req} {lbl}\n\n"
        context += (
            f"Now evaluate this listing:\n"
            f"Buyer Request: {buyer_request}\n"
            f"C2C Listing: {c2c_listing}\n"
            f"Label:"
        )
        return context
