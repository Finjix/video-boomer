"""Local speech recognition: Qwen3-ASR for the words, Qwen3-ForcedAligner for each character's time.

This is the reviewer's ear on any agent host. Transcription is blind (the script is never given as context), so a
result that matches the script was really heard. The models load once per process, on the GPU when there is one
(1.7B + aligner in bf16 fit in 8 GB). Each model is a local folder named by VIDEO_BOOMER_ASR_MODEL /
VIDEO_BOOMER_ASR_ALIGNER, else a repo id fetched into the ModelScope cache on first use (Hugging Face without
ModelScope).
"""
from __future__ import annotations

import os
import threading
from pathlib import Path

MODEL_ENV, ALIGNER_ENV = "VIDEO_BOOMER_ASR_MODEL", "VIDEO_BOOMER_ASR_ALIGNER"
DEFAULT_MODEL, DEFAULT_ALIGNER = "Qwen/Qwen3-ASR-1.7B", "Qwen/Qwen3-ForcedAligner-0.6B"
LANGUAGE = "Chinese"            # the films are in Mandarin; forcing it keeps noise from turning into English words
MIN_SECONDS = 0.5               # Qwen3-ASR does not take shorter input

_model = None
_lock = threading.Lock()


def _resolve(name: str) -> str:
    if Path(name).is_dir():
        return str(Path(name))
    try:
        from modelscope import snapshot_download
    except ImportError:
        return name
    try:
        return snapshot_download(name, local_files_only=True)      # no network once it is cached
    except Exception:
        return snapshot_download(name)


def _load():
    global _model
    if _model is None:
        try:
            import torch
            from qwen_asr import Qwen3ASRModel
        except ImportError as error:
            raise SystemExit("local listening needs `pip install qwen-asr modelscope` and PyTorch "
                             f"(CUDA build for a GPU): {error}") from None
        cuda = torch.cuda.is_available()
        kw = {"dtype": torch.bfloat16 if cuda else torch.float32, "device_map": "cuda:0" if cuda else "cpu"}
        _model = Qwen3ASRModel.from_pretrained(
            _resolve(os.environ.get(MODEL_ENV, DEFAULT_MODEL)),
            forced_aligner=_resolve(os.environ.get(ALIGNER_ENV, DEFAULT_ALIGNER)), forced_aligner_kwargs=kw,
            max_inference_batch_size=4, max_new_tokens=256, **kw)
    return _model


def _read(path: Path):
    import numpy as np
    import soundfile
    audio, rate = soundfile.read(str(path), dtype="float32", always_2d=True)
    return np.ascontiguousarray(audio.mean(axis=1)), int(rate)


def transcribe(files: list[Path]) -> list[dict]:
    """One {"text", "chars": [{"text", "start", "end"}]} per WAV, in order. Times are seconds into the file;
    a file shorter than MIN_SECONDS or without words gives empty text."""
    audios = [_read(f) for f in files]
    todo = [k for k, (audio, rate) in enumerate(audios) if len(audio) >= MIN_SECONDS * rate]
    out = [{"text": "", "chars": []} for _ in files]
    if not todo:
        return out
    with _lock:
        results = _load().transcribe(audio=[audios[k] for k in todo], language=LANGUAGE, return_time_stamps=True)
    for k, r in zip(todo, results):
        out[k] = {"text": r.text.strip(),
                  "chars": [{"text": c.text, "start": round(float(c.start_time), 3), "end": round(float(c.end_time), 3)}
                            for c in (r.time_stamps or [])]}
    return out
