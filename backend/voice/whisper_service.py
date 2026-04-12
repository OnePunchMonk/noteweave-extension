"""
voice/whisper_service.py — Singleton wrapper around faster-whisper.

Uses Oriserve/Whisper-Hindi2Hinglish-Swift for Hindi/Hinglish/English transcription.
Model is lazy-loaded on first call and reused across requests.
"""
from __future__ import annotations

import logging
import threading

logger = logging.getLogger(__name__)

_lock = threading.Lock()


class WhisperService:
    _instance: WhisperService | None = None

    @classmethod
    def get(cls) -> WhisperService:
        if cls._instance is None:
            with _lock:
                if cls._instance is None:
                    cls._instance = cls()
        return cls._instance

    def __init__(self) -> None:
        from faster_whisper import WhisperModel
        import torch

        device = "cuda" if torch.cuda.is_available() else "cpu"
        compute_type = "float16" if device == "cuda" else "int8"

        logger.info(
            "Loading Whisper model: Oriserve/Whisper-Hindi2Hinglish-Swift "
            "(device=%s, compute_type=%s)", device, compute_type,
        )
        self.model = WhisperModel(
            "Oriserve/Whisper-Hindi2Hinglish-Swift",
            device=device,
            compute_type=compute_type,
        )
        logger.info("Whisper model loaded.")

    def transcribe(self, audio_path: str, language: str | None = None) -> dict:
        """Transcribe an audio file. Returns {"text": str, "language": str}."""
        segments, info = self.model.transcribe(
            audio_path,
            language=language if language and language != "auto" else None,
            beam_size=5,
        )
        text = " ".join(seg.text.strip() for seg in segments if seg.text.strip())
        return {"text": text, "language": info.language}
