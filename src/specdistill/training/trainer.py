import os
import json
import torch
from abc import ABC, abstractmethod
from typing import Dict, Any, List, Optional
from transformers import TrainerCallback, TrainingArguments, TrainerState, TrainerControl
from trl import SFTTrainer, SFTConfig
from peft import LoraConfig, get_peft_model, prepare_model_for_kbit_training
from ..config import ProjectConfig, LABELS
from ..data.preprocessing import ChatPromptFormatter
from ..data.postprocessing import PredictionParser
from sklearn.metrics import accuracy_score, f1_score


class BestValAndHistoryCallback(TrainerCallback):
    def __init__(self, trainer_pipeline: Any, output_dir: str):
        self.trainer_pipeline = trainer_pipeline
        self.output_dir = output_dir
        self.best_eval_loss = float("inf")
        self.history = []

    def on_evaluate(self, args: TrainingArguments, state: TrainerState, control: TrainerControl, metrics: Dict[str, Any] = None, **kwargs) -> None:
        if metrics is None:
            metrics = {}
        eval_loss = metrics.get("eval_loss", float("inf"))
        epoch = state.epoch

        history_entry = {
            "epoch": epoch,
            "eval_loss": eval_loss,
            "metrics": metrics
        }
        self.history.append(history_entry)

        history_path = os.path.join(self.output_dir, "training_history.json")
        os.makedirs(self.output_dir, exist_ok=True)
        with open(history_path, "w", encoding="utf-8") as f:
            json.dump(self.history, f, indent=2)

        if eval_loss < self.best_eval_loss:
            self.best_eval_loss = eval_loss
            best_adapter_dir = os.path.join(self.output_dir, "best_adapter")
            os.makedirs(best_adapter_dir, exist_ok=True)
            if self.trainer_pipeline.model:
                self.trainer_pipeline.model.save_pretrained(best_adapter_dir)
                print(f"Saved new best adapter to {best_adapter_dir} (eval_loss: {eval_loss:.4f})")


class BaseTrainingStrategy(ABC):
    @abstractmethod
    def prepare_dataset(self, raw_records: List[Dict[str, Any]], tokenizer: Any) -> Any:
        pass


class LabelOnlySFTStrategy(BaseTrainingStrategy):
    def __init__(self, max_length: int = 352):
        self.max_length = max_length

    def prepare_dataset(self, raw_records: List[Dict[str, Any]], tokenizer: Any) -> Any:
        formatted_texts = []
        for r in raw_records:
            prompt = ChatPromptFormatter.format_student_sft_prompt(r["buyer_request"], r["c2c_listing"], r["target_label"])
            formatted_texts.append(prompt + tokenizer.eos_token)
        
        # Returns dataset format suitable for SFTTrainer
        return formatted_texts


class MultiTaskCoTSFTStrategy(BaseTrainingStrategy):
    def __init__(self, max_length: int = 512):
        self.max_length = max_length

    def prepare_dataset(self, raw_records: List[Dict[str, Any]], tokenizer: Any) -> Any:
        formatted_texts = []
        for r in raw_records:
            text = (
                f"Explanation:\n{r.get('explanation', '')}\n\n"
                f"Buyer Request:\n{r['buyer_request']}\n\n"
                f"C2C Listing:\n{r['c2c_listing']}\n\n"
                f"Label: {r['target_label']}" + tokenizer.eos_token
            )
            formatted_texts.append(text)
        return formatted_texts


class DPOPreferenceStrategy(BaseTrainingStrategy):
    def __init__(self, max_length: int = 352):
        self.max_length = max_length

    def prepare_dataset(self, raw_records: List[Dict[str, Any]], tokenizer: Any) -> Any:
        # Placeholder for DPO preference pairs
        return []


class QLoRATrainerPipeline:
    def __init__(self, config: ProjectConfig, base_model: Any, tokenizer: Any, train_records: List[Dict[str, Any]], val_records: List[Dict[str, Any]]):
        self.config = config
        self.model = base_model
        self.tokenizer = tokenizer
        self.train_records = train_records
        self.val_records = val_records

    def train(self) -> str:
        self.model = prepare_model_for_kbit_training(self.model)

        lora_cfg = self.config.training.lora
        peft_config = LoraConfig(
            r=lora_cfg.r,
            lora_alpha=lora_cfg.lora_alpha,
            target_modules=lora_cfg.target_modules,
            lora_dropout=lora_cfg.lora_dropout,
            bias="none",
            task_type="CAUSAL_LM",
        )

        hp = self.config.training.hyperparams
        strategy_name = self.config.training.strategy

        if strategy_name == "multitask_cot_sft":
            strat = MultiTaskCoTSFTStrategy(max_length=hp.max_length)
        else:
            strat = LabelOnlySFTStrategy(max_length=hp.max_length)

        train_texts = strat.prepare_dataset(self.train_records, self.tokenizer)
        val_texts = strat.prepare_dataset(self.val_records, self.tokenizer)

        from datasets import Dataset
        train_dataset = Dataset.from_dict({"text": train_texts})
        val_dataset = Dataset.from_dict({"text": val_texts})

        training_args = SFTConfig(
            output_dir=self.config.output_dir,
            per_device_train_batch_size=hp.per_device_train_batch_size,
            gradient_accumulation_steps=hp.gradient_accumulation_steps,
            learning_rate=hp.learning_rate,
            logging_steps=1,
            eval_strategy="epoch",
            save_strategy="epoch",
            num_train_epochs=hp.num_train_epochs,
            weight_decay=0.01,
            warmup_ratio=hp.warmup_ratio,
            lr_scheduler_type=hp.lr_scheduler_type,
            optim=hp.optim,
            bf16=True,
            gradient_checkpointing=True,
            max_seq_length=hp.max_length,
            dataset_text_field="text",
            packing=False,
            report_to="none",
        )

        callback = BestValAndHistoryCallback(self, self.config.output_dir)

        trainer = SFTTrainer(
            model=self.model,
            train_dataset=train_dataset,
            eval_dataset=val_dataset,
            peft_config=peft_config,
            tokenizer=self.tokenizer,
            args=training_args,
            callbacks=[callback],
        )

        trainer.train(resume_from_checkpoint=False)
        best_adapter_path = os.path.join(self.config.output_dir, "best_adapter")
        return best_adapter_path
