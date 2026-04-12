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

        # Use CPU with int8 — CUDA driver may be too old
        device = "cpu"
        compute_type = "int8"

        # faster-whisper auto-downloads CTranslate2-converted models for
        # standard whisper sizes: "tiny", "base", "small", "medium", "large-v3"
        # Oriserve/Swift is not CTranslate2 format, so we use "base" for now.
        # "base" supports 99 languages including Hindi and English.
        model_name = "base"

        logger.info(
            "Loading Whisper model: %s (device=%s, compute_type=%s)",
            model_name, device, compute_type,
        )
        self.model = WhisperModel(
            model_name,
            device=device,
            compute_type=compute_type,
        )
        logger.info("Whisper model loaded.")

    def transcribe(self, audio_path: str, language: str | None = None) -> dict:
        """Transcribe an audio file. Returns {"text": str, "language": str}."""
        logger.info("Transcribing: %s (language=%s)", audio_path, language)

        # Check audio file
        import wave
        try:
            with wave.open(audio_path, 'rb') as w:
                n = w.getnframes()
                r = w.getframerate()
                logger.info("WAV: %d frames, %d Hz, %.1fs", n, r, n / r if r else 0)
        except Exception as e:
            logger.warning("Not a WAV or cannot read header: %s", e)

        segments, info = self.model.transcribe(
            audio_path,
            language=language if language and language != "auto" else None,
            beam_size=5,
            vad_filter=False,
        )
        seg_list = list(segments)
        text = " ".join(seg.text.strip() for seg in seg_list if seg.text.strip())
        logger.info("Result: lang=%s, segments=%d, text='%s'", info.language, len(seg_list), text[:200])
        return {"text": text, "language": info.language}
