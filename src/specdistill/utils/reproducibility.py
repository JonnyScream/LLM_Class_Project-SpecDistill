import os
import random
import numpy as np
import torch
import transformers
import gc


def set_global_seed(seed: int = 42) -> None:
    random.seed(seed)
    np.random.seed(seed)
    torch.manual_seed(seed)
    torch.cuda.manual_seed_all(seed)
    transformers.set_seed(seed)
    os.environ["PYTHONHASHSEED"] = str(seed)


class MemoryManager:
    @staticmethod
    def cleanup_vram() -> None:
        gc.collect()
        if torch.cuda.is_available():
            torch.cuda.empty_cache()
            torch.cuda.synchronize()
