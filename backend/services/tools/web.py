"""
services/tools/web.py — General web search + URL read tools (Tavily).
"""
from __future__ import annotations

import asyncio
import functools
import json
import os
import subprocess

from services.agents.types import Tool


def web_search_tool() -> Tool:
    """Search the web via Tavily."""
    return Tool(
        name="web_search",
        description="Search the web via Tavily for conference templates, guidelines, etc.",
        parameters={
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Search query"},
                "max_results": {"type": "integer", "description": "Max results (default 5)"},
            },
            "required": ["query"],
        },
        execute=_web_search,
    )


async def _web_search(session, query: str = "", max_results: int = 5) -> str:
    loop = asyncio.get_event_loop()
    results = await loop.run_in_executor(None, functools.partial(_tavily_general, query, max_results))

    if not results:
        return "(no results found)"

    formatted = []
    for r in results:
        formatted.append(f"Title: {r.get('title', '')}\nURL: {r.get('url', '')}\nContent: {r.get('content', '')[:300]}")
    return "\n---\n".join(formatted)


def _tavily_general(query: str, max_results: int = 5) -> list[dict]:
    api_key = os.environ.get("TAVILY_API_KEY", "")
    if not api_key:
        return []
    payload = json.dumps({
        "api_key": api_key, "query": query, "max_results": max_results,
        "search_depth": "basic", "include_answer": False,
    })
    try:
        out = subprocess.check_output(
            ["curl", "-s", "-X", "POST", "https://api.tavily.com/search",
             "-H", "Content-Type: application/json", "-d", payload],
            timeout=15,
        ).decode()
        return json.loads(out).get("results", [])
    except Exception:
        return []


# ---------------------------------------------------------------------------
# read_url — fetch a URL's content (Tavily /extract primary, raw fetch fallback)
# ---------------------------------------------------------------------------

def read_url_tool() -> Tool:
    """Read a URL's content. Returns a chunk (offset/limit) of the extracted text."""
    return Tool(
        name="read_url",
        description=(
            "Fetch a URL and return its extracted text content. Use this for "
            "any URL the user mentions (blog post, documentation page, "
            "HuggingFace model card, GitHub README, etc.). For arXiv PDF URLs "
            "use `download_and_read` instead. Large pages should be read "
            "chunk by chunk using `offset`+`limit`; previous chunks stay in "
            "context so the agent can reason across them. Set "
            "`summarize=true` on the first call to get a quick overview "
            "before deciding whether to read chunks."
        ),
        parameters={
            "type": "object",
            "properties": {
                "url": {"type": "string", "description": "The URL to read."},
                "offset": {
                    "type": "integer",
                    "description": "Character offset into the extracted text (default 0).",
                },
                "limit": {
                    "type": "integer",
                    "description": "Max characters to return (default 4000, hard cap 16000).",
                },
                "summarize": {
                    "type": "boolean",
                    "description": (
                        "If true, return a short LLM-free heuristic summary "
                        "(first N paragraphs + headers) instead of raw text. "
                        "Useful on the first read of a long page."
                    ),
                },
            },
            "required": ["url"],
        },
        execute=_read_url,
        # read_url already does its own offset/limit chunking with a 16K
        # internal cap; trust the chunk size the LLM picked. Above the cap
        # we still trim for safety.
        obs_chars=16500,
    )


async def _read_url(
    session,
    url: str = "",
    offset: int = 0,
    limit: int = 4000,
    summarize: bool = False,
) -> str:
    if not url:
        return "Error: url is required."

    # Hard cap — protects the observation buffer
    limit = max(200, min(int(limit or 4000), 16000))
    offset = max(0, int(offset or 0))

    loop = asyncio.get_event_loop()
    text = await loop.run_in_executor(None, functools.partial(_tavily_extract, url))
    source = "tavily"
    if not text:
        text = await loop.run_in_executor(None, functools.partial(_fallback_fetch, url))
        source = "raw"

    if not text:
        return f"Error: could not fetch content from {url}."

    total = len(text)

    if summarize:
        # Cheap, deterministic summary: first heading-ish paragraph + first ~1500 chars.
        head = text[:1500].strip()
        return (
            f"URL: {url}\n"
            f"Source: {source} | Total chars: {total}\n\n"
            f"{head}\n\n"
            f"(Call again with summarize=false and offset/limit to read the full page.)"
        )

    end = offset + limit
    chunk = text[offset:end]
    truncated = end < total
    header = (
        f"URL: {url}\n"
        f"Source: {source} | Total chars: {total} | Showing {offset}..{min(end, total)}\n\n"
    )
    footer = (
        f"\n\n(Next chunk: call read_url again with offset={end}.)"
        if truncated
        else ""
    )
    return header + chunk + footer


def _tavily_extract(url: str) -> str:
    """Tavily /extract endpoint — cleaner than raw HTML for article-style pages."""
    api_key = os.environ.get("TAVILY_API_KEY", "")
    if not api_key:
        return ""
    payload = json.dumps({
        "api_key": api_key,
        "urls": [url],
        "include_images": False,
    })
    try:
        out = subprocess.check_output(
            ["curl", "-s", "-X", "POST", "https://api.tavily.com/extract",
             "-H", "Content-Type: application/json", "-d", payload],
            timeout=20,
        ).decode()
        data = json.loads(out)
        results = data.get("results") or []
        if results and isinstance(results[0], dict):
            return results[0].get("raw_content") or results[0].get("content") or ""
    except Exception:
        pass
    return ""


def _fallback_fetch(url: str) -> str:
    """Last-ditch raw fetch — strips HTML tags crudely. Good enough for plain text pages."""
    try:
        out = subprocess.check_output(
            ["curl", "-sL", "-A", "Mozilla/5.0 (Noteweave read_url)",
             "--max-time", "15", url],
            timeout=20,
        ).decode(errors="replace")
    except Exception:
        return ""
    if not out:
        return ""
    import re
    # Strip scripts/styles then tags then collapse whitespace
    out = re.sub(r"<(script|style)[^>]*>.*?</\1>", " ", out, flags=re.DOTALL | re.IGNORECASE)
    out = re.sub(r"<[^>]+>", " ", out)
    out = re.sub(r"\s+", " ", out).strip()
    return out
