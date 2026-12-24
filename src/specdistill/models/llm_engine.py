import torch
from abc import ABC, abstractmethod
from typing import List, Dict, Any, Optional, Union
from transformers import AutoModelForCausalLM, AutoTokenizer, BitsAndBytesConfig
from peft import PeftModel, LoraConfig, get_peft_model
from ..config import ModelConfig, ProjectConfig


class BaseLLMEngine(ABC):
    @abstractmethod
    def generate(self, prompts: List[str], max_new_tokens: int, temperature: float = 0.75, top_p: float = 0.9) -> List[str]:
        pass


class QuantizedCausalLMEngine(BaseLLMEngine):
    def __init__(self, model_id: str, config: Optional[ModelConfig] = None, is_teacher: bool = False):
        self.model_id = model_id
        self.config = config or ModelConfig()
        self.is_teacher = is_teacher
        self.device = "cuda" if torch.cuda.is_available() else "cpu"
        self._load_model_and_tokenizer()

    def _load_model_and_tokenizer(self) -> None:
        compute_dtype = torch.bfloat16 if self.config.quantization.bnb_4bit_compute_dtype == "bfloat16" else torch.float16
        
        bnb_config = BitsAndBytesConfig(
            load_in_4bit=self.config.quantization.load_in_4bit,
            bnb_4bit_quant_type=self.config.quantization.bnb_4bit_quant_type,
            bnb_4bit_compute_dtype=compute_dtype,
            bnb_4bit_use_double_quant=self.config.quantization.bnb_4bit_use_double_quant,
        )

        self.tokenizer = AutoTokenizer.from_pretrained(self.model_id, trust_remote_code=True)
        if self.tokenizer.pad_token is None:
            self.tokenizer.pad_token = self.tokenizer.eos_token
        self.tokenizer.padding_side = "left"

        self.model = AutoModelForCausalLM.from_pretrained(
            self.model_id,
            quantization_config=bnb_config if self.device == "cuda" else None,
            device_map="auto" if self.device == "cuda" else None,
            torch_dtype=compute_dtype if self.device == "cuda" else torch.float32,
            trust_remote_code=True,
        )

    def generate(self, prompts: List[str], max_new_tokens: int = 360, temperature: float = 0.75, top_p: float = 0.9) -> List[str]:
        self.model.eval()
        inputs = self.tokenizer(prompts, return_tensors="pt", padding=True, truncation=True).to(self.device)
        
        with torch.no_grad():
            outputs = self.model.generate(
                **inputs,
                max_new_tokens=max_new_tokens,
                temperature=temperature if temperature > 0 else 0.01,
                top_p=top_p if temperature > 0 else 1.0,
                do_sample=temperature > 0,
                pad_token_id=self.tokenizer.pad_token_id,
                eos_token_id=self.tokenizer.eos_token_id,
            )

        results = []
        for i, out in enumerate(outputs):
            input_len = inputs["input_ids"][i].shape[0]
            gen_tokens = out[input_len:]
            text = self.tokenizer.decode(gen_tokens, skip_special_tokens=True)
            results.append(text)
        return results


class BaseVisionVerifier(ABC):
    @abstractmethod
    def verify_listing_image(self, image_path: str, listing_text: str) -> float:
        pass


class ViTConditionVerifierHook(BaseVisionVerifier):
    def __init__(self, vision_backbone: str = "google/vit-base-patch16-224"):
        self.vision_backbone = vision_backbone
        # Placeholder implementation for future multimodal C2C condition verification

    def verify_listing_image(self, image_path: str, listing_text: str) -> float:
        # Returns a consistency score in [0.0, 1.0]
        return 1.0
