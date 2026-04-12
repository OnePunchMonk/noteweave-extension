"""
routes/transcribe.py — Voice transcription endpoint.

Accepts audio file uploads and returns transcribed text using faster-whisper
with the Oriserve/Whisper-Hindi2Hinglish-Swift model.
"""
from __future__ import annotations

import asyncio
import functools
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

    Accepts any audio format supported by ffmpeg (WebM, WAV, MP3, etc.).
    Returns {"text": "...", "language": "en/hi/..."}.
    """
    audio_bytes = await file.read()
    if not audio_bytes:
        return {"text": "", "language": "", "error": "Empty audio file"}

    # Save to temp file (faster-whisper needs a file path)
    suffix = Path(file.filename or "audio.webm").suffix or ".webm"
    with tempfile.NamedTemporaryFile(suffix=suffix, delete=False) as tmp:
        tmp.write(audio_bytes)
        tmp_path = tmp.name

    try:
        from voice.whisper_service import WhisperService

        service = WhisperService.get()
        loop = asyncio.get_event_loop()
        result = await loop.run_in_executor(
            None,
            functools.partial(
                service.transcribe,
                tmp_path,
                language=language,
            ),
        )
        return result

    except Exception as e:
        logger.exception("Transcription failed")
        return {"text": "", "language": "", "error": str(e)}

    finally:
        Path(tmp_path).unlink(missing_ok=True)
