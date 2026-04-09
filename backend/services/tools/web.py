"""
services/tools/web.py — General web search tool (Tavily).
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
