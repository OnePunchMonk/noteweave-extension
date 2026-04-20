"""
routes/transcribe.py — Voice transcription endpoint.

Accepts audio file uploads and returns transcribed text using Sarvam
(sarvamai.AsyncSarvamAI) — replaces the former faster-whisper stack so we
can support Hindi / Hinglish / English cleanly without bundling a local model.

Endpoint shape is intentionally unchanged so the VS Code extension's mic
button does not need to change.
"""
from __future__ import annotations

import logging
import tempfile
from pathlib import Path

from fastapi import APIRouter, Depends, File, Query, UploadFile
from routes._deps import require_auth

logger = logging.getLogger(__name__)
router = APIRouter(tags=["transcribe"])


@router.post("/transcribe")
async def transcribe_audio(
    file: UploadFile = File(...),
    language: str = Query("auto"),
    user: dict = Depends(require_auth),
):
    """Transcribe an audio file to text.

    Accepts any audio format Sarvam supports (WAV, MP3, WebM, OGG, M4A, ...).
    Returns {"text": "...", "language": "<code>"}.
    """
    audio_bytes = await file.read()
    if not audio_bytes:
        return {"text": "", "language": "", "error": "Empty audio file"}

    # Sarvam's SDK accepts a file handle, so we still stage to a temp file
    # so the service reads from a stable path (WebM streams have no seekable
    # length until flushed).
    suffix = Path(file.filename or "audio.wav").suffix or ".wav"
    with tempfile.NamedTemporaryFile(suffix=suffix, delete=False) as tmp:
        tmp.write(audio_bytes)
        tmp_path = tmp.name

    try:
        from voice.whisper_service import WhisperService

        service = WhisperService.get()
        return await service.atranscribe(
            tmp_path,
            language=language,
            filename=file.filename or None,
        )

    except Exception as e:
        logger.exception("Transcription failed")
        return {"text": "", "language": "", "error": str(e)}

    finally:
        Path(tmp_path).unlink(missing_ok=True)
