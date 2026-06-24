"""Audio-ASR backend settings (Qwen-audio + ms-swift + vLLM on ModelArts).

All values are env-overridable; defaults match the original ModelArts paths from
`Audio_asr.py` / `context_asr_twopass.py`, so on that box you only need to set
`ASR_AUDIO_ENABLED=1`. On a machine without the GPU stack the engine is never
loaded (the audio tools return a clear "not enabled" message instead).
"""
from __future__ import annotations

import os
from dataclasses import dataclass

# Defaults taken verbatim from the original scripts on the ModelArts notebook.
DEFAULT_MODEL_PATH = "/home/ma-user/work/dataset/sjk_data/sjk/model_demo/checkpoint-793-merged"
DEFAULT_AUDIO_DIR = "/home/ma-user/work/dataset/sjk_data/ASR_audio"
DEFAULT_GT_JSON = "/home/ma-user/work/dataset/sjk_data/ASR_audio/high_frequency_confusable_terms_diverse.json"
DEFAULT_OUT_DIR = "/home/ma-user/work/dataset/sjk_data/test_result/twopass_out"


def _truthy(value: str | None) -> bool:
    return (value or "").strip().lower() in {"1", "true", "yes", "on"}


@dataclass(frozen=True)
class AsrConfig:
    enabled: bool
    model_path: str
    audio_dir: str
    gt_json: str
    out_dir: str
    gpu: str
    max_model_len: int
    max_tokens: int
    default_top_k: int
    batch_size: int


def read_asr_config() -> AsrConfig:
    return AsrConfig(
        enabled=_truthy(os.getenv("ASR_AUDIO_ENABLED")),
        model_path=os.getenv("ASR_MODEL_PATH", DEFAULT_MODEL_PATH),
        audio_dir=os.getenv("ASR_AUDIO_DIR", DEFAULT_AUDIO_DIR),
        gt_json=os.getenv("ASR_GT_JSON", DEFAULT_GT_JSON),
        out_dir=os.getenv("ASR_OUT_DIR", DEFAULT_OUT_DIR),
        gpu=os.getenv("ASR_GPU", "0"),
        max_model_len=int(os.getenv("ASR_MAX_MODEL_LEN", "8192")),
        max_tokens=int(os.getenv("ASR_MAX_TOKENS", "512")),
        default_top_k=int(os.getenv("ASR_DEFAULT_TOPK", "30")),
        batch_size=int(os.getenv("ASR_BATCH_SIZE", "16")),
    )
