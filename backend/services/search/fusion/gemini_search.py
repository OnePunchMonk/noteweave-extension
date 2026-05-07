"""
Gemini grounded search → UniformPaper list.

Uses Gemini-3-flash-preview with Google Search grounding to fetch academic
papers for a query. Returns the same UniformPaper shape as fusion's other
providers.

Fail mode: gemini grounded search occasionally returns 0 papers (the model
hangs, returns empty JSON, or returns prose instead of structured data).
The eval showed ~36% failure rate. Callers should treat empty as "fall
back to another retriever" rather than "no results exist".

Env: GEMINI_API_KEY required.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import time
from typing import Optional

from services.search.fusion.normalizer import UniformPaper, empty_uniform

logger = logging.getLogger(__name__)


_MODEL_ID = os.environ.get("NW_GEMINI_MODEL", "gemini-3-flash-preview")
# Hard timeout. The eval saw a 270s outlier; even successful calls average
# ~50s. We don't want a single user query to wait 60s for gemini when
# native can serve a 3s answer. Cap at 30s — gemini either delivers within
# that window or we fall back. Override via NW_GEMINI_TIMEOUT_S.
_HARD_TIMEOUT_S = float(os.environ.get("NW_GEMINI_TIMEOUT_S", "30.0"))


_PROMPT_TMPL = (
    "You are a research librarian. Find the {top_k} most relevant academic "
    "papers for this query, prioritizing top-venue published work and "
    "influential preprints.\n\n"
    "Query: {query}\n\n"
    "Return ONLY a JSON array (no prose, no markdown fences). Each entry:\n"
    '- "title" (string)\n'
    '- "arxiv_id" (string or null — e.g. "2401.12345" or "cs/9811023")\n'
    '- "doi" (string or null)\n'
    '- "year" (integer or null)\n'
    '- "venue" (string or null — e.g. "NeurIPS 2023", "Nature 2024")\n'
    '- "authors" (array of strings)\n'
    '- "citation_count" (integer or null — best estimate)\n'
    '- "abstract" (string or null — 1-3 sentence summary if known)\n\n'
    "Aim for {top_k} entries. Real papers only — no hallucinations. "
    "Use Google Search to verify identifiers."
)


def _strip_fence(s: str) -> str:
    s = s.strip()
    if s.startswith("```"):
        s = re.sub(r"^```(?:json)?\s*", "", s)
        s = re.sub(r"\s*```$", "", s)
    return s.strip()


def _parse_json_array(text: str) -> list[dict]:
    cleaned = _strip_fence(text)
    try:
        data = json.loads(cleaned)
        if isinstance(data, list):
            return data
        if isinstance(data, dict) and isinstance(data.get("papers"), list):
            return data["papers"]
    except json.JSONDecodeError:
        pass
    m = re.search(r"\[[\s\S]*\]", cleaned)
    if not m:
        return []
    try:
        return json.loads(m.group(0))
    except json.JSONDecodeError:
        return []


def _to_uniform(p: dict) -> UniformPaper:
    arxiv_id = (p.get("arxiv_id") or "").strip() or None
    doi = (p.get("doi") or "").strip() or None
    year = p.get("year")
    if not isinstance(year, int):
        try:
            year = int(year) if year else None
        except (TypeError, ValueError):
            year = None

    authors_raw = p.get("authors") or []
    authors = [{"name": a} for a in authors_raw if isinstance(a, str) and a.strip()]

    cc = p.get("citation_count")
    if not isinstance(cc, int):
        try:
            cc = int(cc) if cc else 0
        except (TypeError, ValueError):
            cc = 0

    out = empty_uniform("gemini")
    out.update({
        "title": (p.get("title") or "").strip(),
        "abstract": (p.get("abstract") or "").strip(),
        "authors": authors,
        "publication_year": year,
        "published": (str(year) if year else None),
        "doi": doi,
        "arxiv_id": arxiv_id,
        "url": f"https://arxiv.org/abs/{arxiv_id}" if arxiv_id else None,
        "pdf_url": f"https://arxiv.org/pdf/{arxiv_id}.pdf" if arxiv_id else None,
        "citation_count": cc,
        "venue": p.get("venue") or None,
    })
    return out


async def search(query: str, top_k: int = 10) -> list[UniformPaper]:
    """Run gemini grounded search for `query`, return up to `top_k` UniformPaper.

    Returns [] on any failure (timeout, missing key, parse error, empty).
    Caller should treat empty as a fallback signal.
    """
    api_key = os.environ.get("GEMINI_API_KEY", "")
    if not api_key:
        logger.info("[gemini] GEMINI_API_KEY not set; skipping")
        return []
    try:
        from google import genai
        from google.genai import types as gtypes
    except ImportError:
        logger.warning("[gemini] google-genai not installed; skipping")
        return []

    client = genai.Client(api_key=api_key)
    prompt = _PROMPT_TMPL.format(query=query, top_k=top_k)

    def _sync_call() -> str:
        try:
            resp = client.models.generate_content(
                model=_MODEL_ID,
                contents=prompt,
                config=gtypes.GenerateContentConfig(
                    tools=[gtypes.Tool(google_search=gtypes.GoogleSearch())],
                    temperature=0.0,
                ),
            )
            return resp.text or ""
        except Exception as e:
            logger.warning("[gemini] generate_content failed: %s", e)
            return ""

    t0 = time.monotonic()
    try:
        raw = await asyncio.wait_for(asyncio.to_thread(_sync_call), timeout=_HARD_TIMEOUT_S)
    except asyncio.TimeoutError:
        logger.warning("[gemini] timed out after %.0fs", _HARD_TIMEOUT_S)
        return []
    dt_ms = int((time.monotonic() - t0) * 1000)

    parsed = _parse_json_array(raw)
    if not parsed:
        logger.info("[gemini] empty/unparseable response after %dms", dt_ms)
        return []

    out = [_to_uniform(p) for p in parsed[:top_k] if isinstance(p, dict)]
    out = [p for p in out if p.get("title")]  # drop entries without title
    logger.info("[gemini] returned %d papers in %dms", len(out), dt_ms)
    return out
