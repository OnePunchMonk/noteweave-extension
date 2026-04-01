"""
review_synthesizer.py — Pass 2 + Pass 3:
  Pass 2: Synthesize condensed paragraphs + full text into a written analysis.
  Pass 3: Self-reflect on the draft — find undefined terms, lost nuances,
          lossy compressions, factual errors — and rewrite.

Output is a markdown-formatted written analysis.
Uses GPT-5-mini via async OpenAI client. OpenAI's automatic prompt caching
reduces cost when the system prompt prefix repeats across calls.
"""

import asyncio
import traceback

from .openai.client import call_openai_chat_async, DEFAULT_MODEL
from noteweave.prompts.extractor import (
    REVIEW_SYNTHESIZER_SYSTEM,
    REVIEW_SYNTHESIZER_USER,
    REFLECTION_SYSTEM,
    REFLECTION_USER,
)


def _format_condensed_for_prompt(condensed_paragraphs: list[dict]) -> str:
    """Format the list of condensed paragraphs into a readable block for the prompt."""
    lines = []
    for entry in condensed_paragraphs:
        idx = entry.get("_paragraph_index", "?")
        messages = entry.get("take_home_messages", [])
        assumption = entry.get("assumption", "")
        repercussion = entry.get("repercussion", "")
        notes = entry.get("special_notes", "")

        block = f"[Paragraph {idx}]\n"
        for j, msg in enumerate(messages, 1):
            block += f"  Takeaway {j}: {msg}\n"
        block += f"  Assumption: {assumption}\n"
        block += f"  Repercussion: {repercussion}\n"
        if notes:
            block += f"  Red Flags: {notes}\n"
        lines.append(block)

    return "\n".join(lines)


def _truncate_text(text: str, max_chars: int = 100_000) -> str:
    """Truncate full text if it's too long for context window, keeping beginning and end."""
    if len(text) <= max_chars:
        return text
    half = max_chars // 2
    return (
        text[:half]
        + f"\n\n[... {len(text) - max_chars} chars truncated for context limit ...]\n\n"
        + text[-half:]
    )


async def _call_llm_async(system: str, user: str, label: str) -> str | None:
    """Single async LLM call with retries. Returns text or None."""
    MAX_RETRIES = 3

    for attempt in range(MAX_RETRIES):
        try:
            raw = await call_openai_chat_async(
                messages=[
                    {"role": "system", "content": system},
                    {"role": "user", "content": user},
                ],
                model=DEFAULT_MODEL,
                max_completion_tokens=200_000,
            )

            if not raw:
                print(f"  [{label}] Empty response (attempt {attempt+1}), retrying ...")
                raise ValueError("Empty response from model")

            word_count = len(raw.split())
            if word_count < 150:
                print(f"  [{label}] Response too short ({word_count} words), retrying ...")
                raise ValueError(f"Response too short: {word_count} words")

            print(f"[{label}] Done. {word_count} words.")
            return raw

        except Exception as e:
            print(f"  [{label}] Error (attempt {attempt+1}): {e}")
            traceback.print_exc()
            await asyncio.sleep(5 * (attempt + 1))

    print(f"[{label}] FAILED after all retries.")
    return None


async def synthesize_review_async(
    condensed_paragraphs: list[dict], ocr_text: str
) -> str | None:
    """
    Pass 2 + Pass 3 (async):
      Pass 2: Generate initial analysis from condensed intel + full text.
      Pass 3: Self-reflect on the draft — find gaps, fix, rewrite.

    Returns the final analysis as a markdown string, or None on failure.
    """
    formatted = _format_condensed_for_prompt(condensed_paragraphs)
    full_text = _truncate_text(ocr_text)

    # -- Pass 2: Initial synthesis
    print(f"[pass-2] Generating initial analysis ...")
    user_msg = REVIEW_SYNTHESIZER_USER.format(
        condensed_paragraphs=formatted,
        full_text=full_text,
    )
    print(f"[pass-2] Prompt size: ~{len(user_msg)} chars")

    draft = await _call_llm_async(REVIEW_SYNTHESIZER_SYSTEM, user_msg, "pass-2")
    if draft is None:
        print("[pass-2] Initial synthesis failed completely.")
        return None

    # -- Pass 3: Self-reflection & rewrite
    print(f"\n[pass-3] Self-reflecting on draft — checking for undefined terms, lost nuances, errors ...")
    reflection_msg = REFLECTION_USER.format(
        draft=draft,
        condensed_paragraphs=formatted,
        full_text=full_text,
    )
    print(f"[pass-3] Prompt size: ~{len(reflection_msg)} chars")

    final = await _call_llm_async(REFLECTION_SYSTEM, reflection_msg, "pass-3")
    if final is None:
        print("[pass-3] Reflection failed, using Pass 2 draft as final output.")
        return draft

    return final


def synthesize_review(condensed_paragraphs: list[dict], ocr_text: str) -> str | None:
    """Sync wrapper — runs the async version in an event loop."""
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        loop = None

    if loop and loop.is_running():
        import concurrent.futures
        with concurrent.futures.ThreadPoolExecutor() as pool:
            return pool.submit(
                asyncio.run, synthesize_review_async(condensed_paragraphs, ocr_text)
            ).result()
    else:
        return asyncio.run(synthesize_review_async(condensed_paragraphs, ocr_text))
