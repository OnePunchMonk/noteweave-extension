"""
paragraph_condenser.py — Pass 1: Break OCR text by double newlines,
condense each paragraph into 3 take-home messages + 2-3 holes (each with
a repercussion) + trust check + special notes.

Uses GPT-5-mini via async OpenAI client for all paragraphs concurrently.
OpenAI's automatic prompt caching kicks in since all calls share the same
system prompt (>1024 tokens) — cached_tokens reduce cost and latency.
"""

import asyncio
import json
import re
import sys
import time
import traceback

from . import config
from .openai.client import call_openai_chat_async, DEFAULT_MODEL
from noteweave.prompts.extractor import PARAGRAPH_CONDENSER_SYSTEM, PARAGRAPH_CONDENSER_USER

# Max concurrent paragraph calls to avoid rate limits
MAX_CONCURRENCY = 10


def _split_paragraphs(ocr_text: str, min_chars: int = 80) -> list[str]:
    """
    Split OCR text on double newlines.
    Merge very short chunks into the next paragraph to avoid noise.
    Filter out page delimiter lines.
    """
    raw_chunks = re.split(r"\n{2,}", ocr_text)
    paragraphs = []
    buffer = ""

    for chunk in raw_chunks:
        chunk = chunk.strip()
        if not chunk:
            continue
        # Skip page delimiters
        if re.match(r"^---\s*PAGE\s*\d+\s*---$", chunk):
            continue

        buffer += (" " + chunk) if buffer else chunk

        if len(buffer) >= min_chars:
            paragraphs.append(buffer.strip())
            buffer = ""

    if buffer.strip():
        paragraphs.append(buffer.strip())

    return paragraphs


def _extract_json(raw: str) -> dict:
    """Try to extract JSON from raw LLM output, handling markdown wrapping."""
    raw = raw.strip()
    if not raw:
        raise json.JSONDecodeError("Empty response", "", 0)
    # Strip <think>...</think> blocks
    raw = re.sub(r"<think>.*?</think>", "", raw, flags=re.DOTALL).strip()
    # Try direct parse first
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        pass
    # Try stripping markdown code fences
    match = re.search(r"```(?:json)?\s*\n?(.*?)\n?\s*```", raw, re.DOTALL)
    if match:
        return json.loads(match.group(1).strip())
    # Try finding first { ... } block
    start = raw.find("{")
    end = raw.rfind("}")
    if start != -1 and end != -1 and end > start:
        return json.loads(raw[start : end + 1])
    raise json.JSONDecodeError("No JSON found in response", raw, 0)


async def _condense_single_paragraph_async(
    paragraph: str, idx: int, total: int, semaphore: asyncio.Semaphore
) -> dict | None:
    """Send a single paragraph to GPT-5-mini for condensation (async)."""
    MAX_RETRIES = 3
    user_msg = PARAGRAPH_CONDENSER_USER.format(paragraph=paragraph)

    async with semaphore:
        for attempt in range(MAX_RETRIES):
            try:
                raw = await call_openai_chat_async(
                    messages=[
                        {"role": "system", "content": PARAGRAPH_CONDENSER_SYSTEM},
                        {"role": "user", "content": user_msg},
                    ],
                    model=DEFAULT_MODEL,
                    max_completion_tokens=200_000,
                )
                if not raw:
                    raise ValueError("Empty response")
                parsed = _extract_json(raw)
                print(f"  [condenser] Para {idx}/{total} done.")
                return parsed

            except json.JSONDecodeError as e:
                raw_preview = (raw[:200] + "...") if raw and len(raw) > 200 else (raw or "")
                print(f"  [condenser] Para {idx}/{total} — JSON parse error (attempt {attempt+1}): {e}")
                print(f"  [condenser]   raw: {repr(raw_preview)}")
            except Exception as e:
                print(f"  [condenser] Para {idx}/{total} — Error (attempt {attempt+1}): {e}")
                traceback.print_exc()

            await asyncio.sleep(2 * (attempt + 1))

    print(f"  [condenser] Para {idx}/{total} — FAILED after {MAX_RETRIES} attempts. Skipping.")
    return None


async def condense_paragraphs_async(ocr_text: str) -> list[dict]:
    """
    Pass 1: Split OCR text into paragraphs, condense ALL concurrently via GPT-5-mini.
    Returns list of condensation dicts (with original paragraph text attached).
    """
    paragraphs = _split_paragraphs(ocr_text)
    print(f"[condenser] Split into {len(paragraphs)} paragraphs. Processing concurrently (max {MAX_CONCURRENCY}) ...")

    semaphore = asyncio.Semaphore(MAX_CONCURRENCY)
    tasks = [
        _condense_single_paragraph_async(para, i, len(paragraphs), semaphore)
        for i, para in enumerate(paragraphs, 1)
    ]
    raw_results = await asyncio.gather(*tasks)

    results = []
    for i, condensed in enumerate(raw_results, 1):
        if condensed is not None:
            condensed["_paragraph_index"] = i
            condensed["_original_length"] = len(paragraphs[i - 1])
            results.append(condensed)

    print(f"[condenser] Condensed {len(results)}/{len(paragraphs)} paragraphs successfully.")
    return results


def condense_paragraphs(ocr_text: str) -> list[dict]:
    """Sync wrapper — runs the async version in an event loop."""
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        loop = None

    if loop and loop.is_running():
        # Already in an async context — create a new task
        import concurrent.futures
        with concurrent.futures.ThreadPoolExecutor() as pool:
            return pool.submit(asyncio.run, condense_paragraphs_async(ocr_text)).result()
    else:
        return asyncio.run(condense_paragraphs_async(ocr_text))
