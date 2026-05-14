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
            "Fetch an http:// or https:// URL and return its extracted text "
            "content. Use this for any web URL the user mentions (blog post, "
            "documentation page, HuggingFace model card, GitHub README, etc.). "
            "ONLY http(s) URLs are supported — do NOT pass `file://`, local "
            "paths, or workspace-relative paths here; use `read_file` for "
            "local files on the user's machine. For arXiv PDF URLs use "
            "`download_and_read` instead. Large pages should be read chunk by "
            "chunk using `offset`+`limit`; previous chunks stay in context so "
            "the agent can reason across them. Set `summarize=true` on the "
            "first call to get a quick overview before deciding whether to "
            "read chunks."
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

    scheme = url.split(":", 1)[0].lower() if ":" in url else ""
    if scheme not in ("http", "https"):
        return (
            f"Error: read_url only supports http(s) URLs (got scheme '{scheme or '<none>'}'). "
            f"To read a local file on the user's machine, call `read_file` with the path instead."
        )

    # Hard cap — protects the observation buffer
    limit = max(200, min(int(limit or 4000), 16000))
    offset = max(0, int(offset or 0))

    loop = asyncio.get_event_loop()
    text = await loop.run_in_executor(None, functools.partial(_tavily_extract, url))
    source = "tavily"
    if not text:
        text = await loop.run_in_executor(None, functools.partial(_fallback_fetch, url))
        source = "raw"

    # Surface HTTP errors instead of returning the error page's HTML body.
    # Without this, a 404 page like Google's docs "Page Not Found" came back
    # as a small chunk of styled HTML that looked like real content, sending
    # the agent down the wrong path. The agent now sees a clean error and
    # can pick a different URL.
    if isinstance(text, str) and text.startswith("__HTTP_ERROR__:"):
        detail = text[len("__HTTP_ERROR__:"):]
        return (
            f"Error: {url} returned HTTP {detail}. "
            "The URL may be wrong or the page was removed — try a different URL "
            "(check the site's docs index, or search for the resource by name)."
        )

    if not text:
        return f"Error: could not fetch content from {url}."

    total = len(text)

    # Persist a record of every URL the agent fetched, so exploration's
    # _save_stage_context can write a "## URLs consulted" section into
    # .noteweave/context_exploration.md. Without this, read_url results
    # only existed in the LLM tool observation and vanished once the chat
    # ended. We store only the URL + a thin preview (the agent's actual
    # tool observation has the full chunk).
    try:
        existing = session.state.setdefault("urls_read", [])
        # Dedupe on URL — later reads of the same URL overwrite the
        # preview with the most recent fetch.
        existing[:] = [r for r in existing if r.get("url") != url]
        existing.append({
            "url": url,
            "source": source,
            "total_chars": total,
            "preview": text[:300].strip(),
        })
        # Keep the list bounded so the context file doesn't blow up on
        # long sessions where the agent reads many URLs.
        if len(existing) > 25:
            del existing[: len(existing) - 25]
    except Exception:
        pass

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
    """Last-ditch raw fetch — strips HTML tags crudely. Good enough for plain text pages.

    Returns either the extracted text, or a sentinel string starting with
    `__HTTP_ERROR__:` when the server returned a 4xx/5xx (so the caller can
    surface the status instead of treating the error page's body as content).
    Previously a 404 page (e.g. Google docs returning their styled "Page Not
    Found") came back as ~1.6KB of HTML that looked like a successful fetch,
    sending the agent down the wrong path.
    """
    try:
        # `-w "\n%{http_code}"` appends the final status after redirects so
        # we can read it from the same buffer without a second request.
        # `-L` follows redirects; we still want the FINAL status, not 3xx.
        out = subprocess.check_output(
            ["curl", "-sL", "-A", "Mozilla/5.0 (Noteweave read_url)",
             "--max-time", "15", "-w", "\n__HTTP_STATUS__:%{http_code}", url],
            timeout=20,
        ).decode(errors="replace")
    except Exception as e:
        return f"__HTTP_ERROR__:fetch failed: {e}"
    if not out:
        return ""

    status = ""
    marker = out.rfind("\n__HTTP_STATUS__:")
    if marker >= 0:
        status = out[marker + len("\n__HTTP_STATUS__:"):].strip()
        out = out[:marker]

    if status and (status.startswith("4") or status.startswith("5")):
        return f"__HTTP_ERROR__:{status}"

    import re
    # Strip scripts/styles then tags then collapse whitespace
    out = re.sub(r"<(script|style)[^>]*>.*?</\1>", " ", out, flags=re.DOTALL | re.IGNORECASE)
    out = re.sub(r"<[^>]+>", " ", out)
    out = re.sub(r"\s+", " ", out).strip()
    return out
