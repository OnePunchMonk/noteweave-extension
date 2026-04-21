"""
routes/transcribe.py — Voice transcription endpoint using Sarvam's batch STT.

Flow per request:
  1. `create_job(model, mode, language_code)` → returns a fresh job id.
  2. `get_upload_links(job_id, files=[name])` → signed PUT URL per file.
  3. HTTP PUT the audio bytes to that URL.
  4. `start(job_id)` → begin processing.
  5. Poll `get_status(job_id)` until completed / failed.
  6. `get_download_links(job_id, files=[name])` → signed GET URL.
  7. HTTP GET the result JSON, parse the transcript.

Why batch instead of the legacy 30s /transcribe endpoint:
  - No 30-second cap (that endpoint errored out for longer clips).
Why batch instead of streaming STT:
  - Simpler client: record-then-upload, no WebSocket, no race on stop click,
    no live partials to synchronize.

Response shape kept compatible with the old endpoint so the extension doesn't
need to special-case: `{text, language}` on success,
`{text: "", language: "", error: "…"}` on failure.
"""
from __future__ import annotations

import asyncio
import logging
import os
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any

import httpx
from fastapi import APIRouter, Depends, File, Query, UploadFile
from routes._deps import require_auth

logger = logging.getLogger(__name__)
router = APIRouter(tags=["transcribe"])


# Sarvam's batch API misbehaves on non-16kHz input (tested empirically — a
# 48 kHz clip transcribed as a totally unrelated phrase, while the same clip
# resampled to 16 kHz transcribed perfectly). Normalize inbound audio through
# ffmpeg before uploading.
_TARGET_SAMPLE_RATE = 16000
_TARGET_CHANNELS = 1
_FFMPEG = shutil.which("ffmpeg")


def _normalize_audio(input_path: str) -> str:
    """Run the input through ffmpeg → 16kHz mono WAV. Returns the new path.

    Falls back to returning the original path unchanged if ffmpeg isn't
    available or the conversion fails — Sarvam may still handle some formats.
    """
    if not _FFMPEG:
        logger.warning("[transcribe] ffmpeg not on PATH; skipping normalization")
        return input_path
    out = tempfile.NamedTemporaryFile(suffix=".wav", delete=False).name
    try:
        subprocess.run(
            [
                _FFMPEG, "-loglevel", "error", "-y",
                "-i", input_path,
                "-ar", str(_TARGET_SAMPLE_RATE),
                "-ac", str(_TARGET_CHANNELS),
                "-acodec", "pcm_s16le",
                out,
            ],
            check=True, capture_output=True, timeout=60,
        )
        return out
    except Exception as e:
        logger.warning("[transcribe] ffmpeg normalize failed: %s; using original", e)
        try:
            Path(out).unlink(missing_ok=True)
        except Exception:
            pass
        return input_path


# ── Language mapping (accepts legacy aliases) ────────────────────────────────

_SARVAM_CODES = {
    "unknown", "hi-IN", "bn-IN", "kn-IN", "ml-IN", "mr-IN", "od-IN", "pa-IN",
    "ta-IN", "te-IN", "en-IN", "gu-IN", "as-IN", "ur-IN", "ne-IN", "kok-IN",
    "ks-IN", "sd-IN", "sa-IN", "sat-IN", "mni-IN", "brx-IN", "mai-IN", "doi-IN",
}

# Sarvam auto-detect (language_code="unknown") is unreliable on short
# English clips — it has misclassified English as Odia. Default to en-IN for
# "auto" / unspecified; let callers pass "hi" / "hi-IN" when they want Hindi
# or Hinglish (saaras:v3 handles English↔Hindi code-mix under hi-IN).
_LANG_ALIASES = {
    "auto": "en-IN", "": "en-IN", "unknown": "en-IN",
    "en": "en-IN", "english": "en-IN",
    "hi": "hi-IN", "hindi": "hi-IN", "hinglish": "hi-IN",
    "ta": "ta-IN", "te": "te-IN", "bn": "bn-IN", "mr": "mr-IN", "gu": "gu-IN",
    "kn": "kn-IN", "ml": "ml-IN", "pa": "pa-IN", "ur": "ur-IN",
}


def _normalize_lang(code: str | None) -> str:
    if not code:
        return "en-IN"
    c = code.strip()
    if c in _SARVAM_CODES and c != "unknown":
        return c
    return _LANG_ALIASES.get(c.lower(), "en-IN")


# ── Job polling config ───────────────────────────────────────────────────────

_POLL_INTERVAL_SECONDS = 1.5
_POLL_MAX_SECONDS = 120  # 2 minutes hard cap; batch jobs usually finish in 5-15s


async def _poll_until_done(client: Any, job_id: str) -> dict | None:
    """Poll get_status until terminal. Returns the final status dict or None
    on timeout. Never raises; callers inspect the returned dict's fields."""
    loop = asyncio.get_event_loop()
    started = loop.time()
    while True:
        elapsed = loop.time() - started
        if elapsed > _POLL_MAX_SECONDS:
            logger.warning("[transcribe] poll timeout after %.1fs for job=%s",
                           elapsed, job_id)
            return None
        try:
            status = await client.speech_to_text_job.get_status(job_id=job_id)
        except Exception as e:
            logger.warning("[transcribe] get_status failed for job=%s: %s", job_id, e)
            await asyncio.sleep(_POLL_INTERVAL_SECONDS)
            continue
        status_dict = status.model_dump() if hasattr(status, "model_dump") else dict(status)
        state = str(status_dict.get("job_state") or status_dict.get("status") or "").lower()
        logger.debug("[transcribe] job=%s state=%s after %.1fs", job_id, state, elapsed)
        if state in ("completed", "success", "succeeded", "done"):
            return status_dict
        if state in ("failed", "error", "errored"):
            return status_dict
        await asyncio.sleep(_POLL_INTERVAL_SECONDS)


# ── Endpoint ─────────────────────────────────────────────────────────────────


@router.post("/transcribe")
async def transcribe_audio(
    file: UploadFile = File(...),
    language: str = Query("auto"),
    user: dict = Depends(require_auth),
):
    """Transcribe an audio file to text via Sarvam's batch STT.

    Accepts any audio format Sarvam supports (WAV, MP3, WebM, OGG, M4A, ...).
    Returns `{text, language}` on success; `{text: "", error}` on failure.
    """
    audio_bytes = await file.read()
    if not audio_bytes:
        return {"text": "", "language": "", "error": "Empty audio file"}

    api_key = os.environ.get("SARVAM_API_KEY", "")
    if not api_key:
        return {"text": "", "language": "", "error": "SARVAM_API_KEY not set on backend"}

    language_code = _normalize_lang(language)
    suffix = Path(file.filename or "audio.wav").suffix or ".wav"
    # Sarvam job uploads expect a stable filename; we pin one so the download
    # lookup can use the same key.
    upload_filename = f"recording{suffix}"

    with tempfile.NamedTemporaryFile(suffix=suffix, delete=False) as tmp:
        tmp.write(audio_bytes)
        tmp_path = tmp.name

    # Normalize to 16kHz mono PCM WAV — Sarvam's batch STT gives wildly wrong
    # results on mismatched sample rates (e.g. 48kHz WAV) even though the file
    # header declares the rate. Downsampling first eliminates that failure mode.
    normalized_path = _normalize_audio(tmp_path)
    if normalized_path != tmp_path:
        audio_bytes = Path(normalized_path).read_bytes()
        upload_filename = "recording.wav"
        logger.info("[transcribe] normalized to 16kHz: %d bytes", len(audio_bytes))

    try:
        from sarvamai import AsyncSarvamAI

        client = AsyncSarvamAI(api_subscription_key=api_key)

        # 1. Create job
        logger.info("[transcribe] creating job lang=%s bytes=%d", language_code, len(audio_bytes))
        try:
            job = await client.speech_to_text_job.create_job(
                model="saarika:v2.5",
                mode="transcribe",
                language_code=language_code,
            )
        except Exception as e:
            logger.exception("[transcribe] create_job failed")
            return {"text": "", "language": "", "error": f"create_job: {type(e).__name__}: {e}"}

        job_id = getattr(job, "job_id", None) or getattr(job, "id", None)
        if not job_id:
            # Some SDK versions wrap this; try dict-style.
            try:
                job_id = job.model_dump().get("job_id")
            except Exception:
                job_id = None
        if not job_id:
            return {"text": "", "language": "", "error": "No job_id returned by Sarvam"}
        logger.info("[transcribe] job_id=%s", job_id)

        # 2. Get signed upload URL + 3. PUT the bytes
        try:
            links = await client.speech_to_text_job.get_upload_links(
                job_id=job_id, files=[upload_filename],
            )
        except Exception as e:
            logger.exception("[transcribe] get_upload_links failed")
            return {"text": "", "language": "", "error": f"get_upload_links: {e}"}
        links_dict = links.model_dump() if hasattr(links, "model_dump") else dict(links)
        # Sarvam shape: {'upload_urls': {'<filename>': {'file_url': '...', ...}}}
        upload_url = None
        up_urls = links_dict.get("upload_urls") or {}
        if isinstance(up_urls, dict):
            entry = up_urls.get(upload_filename) or next(iter(up_urls.values()), None)
            if isinstance(entry, dict):
                upload_url = entry.get("file_url") or entry.get("upload_url") or entry.get("url")
        if not upload_url:
            # Older SDK variants used a `files` list — fall back just in case.
            for entry in links_dict.get("files", []):
                if entry.get("file_name") == upload_filename:
                    upload_url = entry.get("upload_url") or entry.get("url")
                    break
        if not upload_url:
            return {"text": "", "language": "", "error": f"No upload URL in: {links_dict}"}

        async with httpx.AsyncClient(timeout=60.0) as http:
            # Azure Blob Storage requires this header on signed-SAS PUTs.
            resp = await http.put(
                upload_url,
                content=audio_bytes,
                headers={"x-ms-blob-type": "BlockBlob"},
            )
            if resp.status_code >= 400:
                logger.warning("[transcribe] upload PUT failed status=%d body=%s",
                               resp.status_code, resp.text[:200])
                return {"text": "", "language": "",
                        "error": f"upload failed: {resp.status_code}"}
        logger.info("[transcribe] uploaded %d bytes to signed URL", len(audio_bytes))

        # 4. Start the job
        try:
            await client.speech_to_text_job.start(job_id=job_id)
        except Exception as e:
            logger.exception("[transcribe] start failed")
            return {"text": "", "language": "", "error": f"start: {e}"}
        logger.info("[transcribe] job started, polling…")

        # 5. Poll until done
        final = await _poll_until_done(client, job_id)
        if final is None:
            return {"text": "", "language": "", "error": "Transcription timed out"}
        state = str(final.get("job_state") or final.get("status") or "").lower()
        if state not in ("completed", "success", "succeeded", "done"):
            logger.warning("[transcribe] job terminal state=%s final=%s", state, final)
            return {"text": "", "language": "",
                    "error": f"Transcription failed: {state}"}

        # Sarvam renames the transcript output — it's not `recording.wav`, it's
        # `<file_id>.json` (typically `0.json` for a one-file job). Pull the
        # real output filename out of job_details so the download link lookup
        # can succeed.
        output_filename = None
        for det in final.get("job_details", []) or []:
            for out in det.get("outputs", []) or []:
                fn = out.get("file_name") or ""
                if fn:
                    output_filename = fn
                    break
            if output_filename:
                break
        if not output_filename:
            # Fallback — try the input name, some SDK versions do mirror it.
            output_filename = upload_filename
        logger.info("[transcribe] output filename: %s", output_filename)

        # 6. Download results
        try:
            dl = await client.speech_to_text_job.get_download_links(
                job_id=job_id, files=[output_filename],
            )
        except Exception as e:
            logger.exception("[transcribe] get_download_links failed")
            return {"text": "", "language": "", "error": f"get_download_links: {e}"}
        dl_dict = dl.model_dump() if hasattr(dl, "model_dump") else dict(dl)
        # Shape: {'download_urls': {'<filename>': {'file_url': '...'}}}
        download_url = None
        dn_urls = dl_dict.get("download_urls") or {}
        if isinstance(dn_urls, dict):
            entry = dn_urls.get(output_filename) or next(iter(dn_urls.values()), None)
            if isinstance(entry, dict):
                download_url = entry.get("file_url") or entry.get("download_url") or entry.get("url")
        if not download_url:
            for entry in dl_dict.get("files", []):
                if entry.get("file_name") == output_filename:
                    download_url = entry.get("download_url") or entry.get("url")
                    break
        if not download_url:
            return {"text": "", "language": "",
                    "error": f"No download URL in: {dl_dict}"}

        # 7. Fetch the transcript JSON/text
        async with httpx.AsyncClient(timeout=60.0) as http:
            resp = await http.get(download_url)
            if resp.status_code >= 400:
                return {"text": "", "language": "",
                        "error": f"result fetch failed: {resp.status_code}"}
            try:
                result = resp.json()
            except Exception:
                # Some jobs return plain text.
                result = {"transcript": resp.text}
        text = (
            result.get("transcript")
            or result.get("text")
            or (result.get("transcripts") or [{}])[0].get("transcript")
            or ""
        )
        detected = (
            result.get("language_code")
            or result.get("detected_language_code")
            or language_code
            or ""
        )
        logger.info("[transcribe] done job=%s chars=%d lang=%s",
                    job_id, len(text), detected)
        return {"text": text, "language": detected}

    except Exception as e:
        logger.exception("[transcribe] unexpected failure")
        return {"text": "", "language": "", "error": str(e)}
    finally:
        Path(tmp_path).unlink(missing_ok=True)
        if normalized_path != tmp_path:
            Path(normalized_path).unlink(missing_ok=True)
