# Community 33

> 9 nodes

## Key Concepts

- **transcribe.py** (5 connections) — `backend/routes/transcribe.py`
- **transcribe_audio()** (5 connections) — `backend/routes/transcribe.py`
- **_normalize_audio()** (3 connections) — `backend/routes/transcribe.py`
- **_poll_until_done()** (3 connections) — `backend/routes/transcribe.py`
- **_normalize_lang()** (2 connections) — `backend/routes/transcribe.py`
- **routes/transcribe.py — Voice transcription endpoint using Sarvam's batch STT.  F** (1 connections) — `backend/routes/transcribe.py`
- **Run the input through ffmpeg → 16kHz mono WAV. Returns the new path.      Falls** (1 connections) — `backend/routes/transcribe.py`
- **Poll get_status until terminal. Returns the final status dict or None     on tim** (1 connections) — `backend/routes/transcribe.py`
- **Transcribe an audio file to text via Sarvam's batch STT.      Accepts any audio** (1 connections) — `backend/routes/transcribe.py`

## Relationships

- No strong cross-community connections detected

## Source Files

- `backend/routes/transcribe.py`

## Audit Trail

- EXTRACTED: 22 (100%)
- INFERRED: 0 (0%)
- AMBIGUOUS: 0 (0%)

---

*Part of the graphify knowledge wiki. See [[index]] to navigate.*