"""
voice/whisper_service.py — Sarvam speech-to-text service.

Singleton wrapper around sarvamai.AsyncSarvamAI.speech_to_text.transcribe.
Replaces the previous faster-whisper / Oriserve Swift local model so we can
ship Hindi / Hinglish / English support without bundling a 300MB+ model.

The client is async and is safe to share across requests. We instantiate it
lazily on first call so import of this module stays cheap.

Language codes accepted by Sarvam: "unknown" (auto-detect), "hi-IN", "en-IN",
"bn-IN", "ta-IN", etc. We map the common legacy values we used to pass to
faster-whisper ("auto", "en", "hi") onto Sarvam codes in _map_language.

Models available: "saarika:v2.5" (transcribe-only, no translation) and
"saaras:v3" (supports translate + code-mix). We default to saarika for pure
transcription; callers can override via the `model` arg.
"""
from __future__ import annotations

import logging
import os
import threading
from typing import Any

logger = logging.getLogger(__name__)


# ── Language mapping (legacy → Sarvam) ───────────────────────────────────────

_SARVAM_CODES = {
    "unknown", "hi-IN", "bn-IN", "kn-IN", "ml-IN", "mr-IN", "od-IN", "pa-IN",
    "ta-IN", "te-IN", "en-IN", "gu-IN", "as-IN", "ur-IN", "ne-IN", "kok-IN",
    "ks-IN", "sd-IN", "sa-IN", "sat-IN", "mni-IN", "brx-IN", "mai-IN", "doi-IN",
}

_LANG_ALIASES = {
    "auto": "unknown",
    "": "unknown",
    "en": "en-IN",
    "english": "en-IN",
    "hi": "hi-IN",
    "hindi": "hi-IN",
    "hinglish": "hi-IN",  # Sarvam handles code-mix with saaras:v3 if mode=translate
    "ta": "ta-IN",
    "te": "te-IN",
    "bn": "bn-IN",
    "mr": "mr-IN",
    "gu": "gu-IN",
    "kn": "kn-IN",
    "ml": "ml-IN",
    "pa": "pa-IN",
    "ur": "ur-IN",
}


def _map_language(language: str | None) -> str:
    """Map a caller-supplied language to a Sarvam language_code."""
    if not language:
        return "unknown"
    lang = language.strip().lower()
    if lang in _SARVAM_CODES:
        return lang
    if lang.upper() in _SARVAM_CODES:
        return lang.upper()
    return _LANG_ALIASES.get(lang, "unknown")


# ── Codec inference from filename/extension ──────────────────────────────────

_CODEC_MAP = {
    "wav": "wav", "wave": "wav",
    "webm": "webm",
    "mp3": "mp3",
    "mp4": "mp4", "m4a": "x-m4a",
    "ogg": "ogg", "opus": "opus",
    "flac": "flac",
    "aac": "aac",
    "aiff": "aiff",
}


def _infer_codec(filename: str | None) -> str | None:
    if not filename:
        return None
    ext = filename.rsplit(".", 1)[-1].lower() if "." in filename else ""
    return _CODEC_MAP.get(ext)


# ── Singleton service ────────────────────────────────────────────────────────

_lock = threading.Lock()


class WhisperService:
    """Historical name kept so callers (routes/transcribe.py) don't need to
    change. Internally this is now a thin Sarvam wrapper."""

    _instance: "WhisperService | None" = None

    @classmethod
    def get(cls) -> "WhisperService":
        if cls._instance is None:
            with _lock:
                if cls._instance is None:
                    cls._instance = cls()
        return cls._instance

    def __init__(self) -> None:
        from sarvamai import AsyncSarvamAI

        api_key = os.environ.get("SARVAM_API_KEY") or ""
        if not api_key:
            # Defer the failure to request time so server can still boot.
            logger.warning("SARVAM_API_KEY is not set; /transcribe will return an error.")

        # A single AsyncSarvamAI client is safe to reuse across requests; it
        # holds an httpx.AsyncClient internally with its own connection pool.
        self._client = AsyncSarvamAI(api_subscription_key=api_key) if api_key else None
        self._api_key_present = bool(api_key)
        logger.info("Sarvam STT service initialised (api_key_present=%s)", self._api_key_present)

    async def atranscribe(
        self,
        audio_path: str,
        language: str | None = None,
        filename: str | None = None,
        model: str = "saarika:v2.5",
    ) -> dict[str, Any]:
        """Async transcribe. Returns {"text": str, "language": str}."""
        if not self._client:
            return {"text": "", "language": "", "error": "SARVAM_API_KEY not set on backend"}

        language_code = _map_language(language)
        codec = _infer_codec(filename or audio_path)

        logger.info(
            "Sarvam STT request: path=%s language=%s codec=%s model=%s",
            audio_path, language_code, codec, model,
        )

        try:
            with open(audio_path, "rb") as fh:
                kwargs: dict[str, Any] = {
                    "file": fh,
                    "model": model,
                    "language_code": language_code,
                }
                if codec:
                    kwargs["input_audio_codec"] = codec
                response = await self._client.speech_to_text.transcribe(**kwargs)
        except Exception as e:
            logger.exception("Sarvam STT call failed")
            return {"text": "", "language": "", "error": f"{type(e).__name__}: {e}"}

        # Response is a pydantic model; pull text + detected language defensively.
        text = getattr(response, "transcript", None) or getattr(response, "text", "") or ""
        detected = (
            getattr(response, "language_code", None)
            or getattr(response, "detected_language_code", None)
            or language_code
            or ""
        )
        logger.info("Sarvam STT result: lang=%s len=%d text=%r", detected, len(text), text[:200])
        return {"text": text, "language": detected}

    # Sync wrapper retained for any caller that can't go async — not used by
    # the current route but kept so the switch is backward-compatible.
    def transcribe(self, audio_path: str, language: str | None = None, filename: str | None = None) -> dict[str, Any]:
        import asyncio

        return asyncio.get_event_loop().run_until_complete(
            self.atranscribe(audio_path, language=language, filename=filename)
        )
