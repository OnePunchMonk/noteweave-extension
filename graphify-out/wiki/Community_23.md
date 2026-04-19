# Community 23

> 11 nodes · cohesion 0.20

## Key Concepts

- **WhisperService** (5 connections) — `backend/voice/whisper_service.py`
- **whisper_service.py** (3 connections) — `backend/voice/whisper_service.py`
- **transcribe.py** (2 connections) — `backend/routes/transcribe.py`
- **routes/transcribe.py — Voice transcription endpoint.  Accepts audio file uploads** (2 connections) — `backend/routes/transcribe.py`
- **Transcribe an audio file to text.      Accepts any audio format supported by ffm** (2 connections) — `backend/routes/transcribe.py`
- **transcribe_audio()** (2 connections) — `backend/routes/transcribe.py`
- **.transcribe()** (2 connections) — `backend/voice/whisper_service.py`
- **get()** (1 connections) — `backend/voice/whisper_service.py`
- **voice/whisper_service.py — Singleton wrapper around faster-whisper.  Uses Oriser** (1 connections) — `backend/voice/whisper_service.py`
- **Transcribe an audio file. Returns {"text": str, "language": str}.** (1 connections) — `backend/voice/whisper_service.py`
- **.__init__()** (1 connections) — `backend/voice/whisper_service.py`

## Relationships

- No strong cross-community connections detected

## Source Files

- `backend/routes/transcribe.py`
- `backend/voice/whisper_service.py`

## Audit Trail

- EXTRACTED: 18 (82%)
- INFERRED: 4 (18%)
- AMBIGUOUS: 0 (0%)

---

*Part of the graphify knowledge wiki. See [[index]] to navigate.*