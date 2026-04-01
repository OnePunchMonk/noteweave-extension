"""
utils/dataset_utils.py — Async WebSocket-aware dataset picker.

Wraps noteweave/dataset_picker.py logic for use in the extension backend.
Instead of Rich console prompts, we communicate over the WebSocket:

  Backend → Extension:
    {type: "dataset_picker", query: "...", results: [...], from_instructions: bool}

  Extension → Backend:
    {type: "dataset_choice", choice: "1"|"0"|"m",
                             manual_id: "owner/name",   # only when choice=="m"
                             manual_source: "huggingface"|"kaggle"}  # only when choice=="m"
"""
from __future__ import annotations

import asyncio
import re

from core.session import ConnectionState
from noteweave.dataset_picker import (
    _tavily_search,
    _parse_dataset_results,
    _download_huggingface,
    _download_kaggle,
    _build_idea_query,
)


# ── Instructions parser ────────────────────────────────────────────────────────

_HF_PATTERN  = re.compile(r"huggingface\.co/datasets/([\w\-]+/[\w\-\.]+)", re.I)
_HF_ID_PLAIN = re.compile(r"\b([\w\-]+/[\w\-\.]+)\s+(?:dataset|from huggingface)", re.I)
_KG_PATTERN  = re.compile(r"kaggle\.com/datasets/([\w\-]+/[\w\-]+)", re.I)
_KG_ID_PLAIN = re.compile(r"\b([\w\-]+/[\w\-]+)\s+(?:dataset|from kaggle)", re.I)

def extract_dataset_from_instructions(instructions_md: str) -> dict | None:
    """
    Scan instructions.md for explicit dataset mentions.
    Returns {source, id} if found, else None.
    """
    m = _HF_PATTERN.search(instructions_md)
    if m:
        return {"source": "huggingface", "id": m.group(1)}
    m = _KG_PATTERN.search(instructions_md)
    if m:
        return {"source": "kaggle", "id": m.group(1)}
    m = _HF_ID_PLAIN.search(instructions_md)
    if m:
        return {"source": "huggingface", "id": m.group(1)}
    m = _KG_ID_PLAIN.search(instructions_md)
    if m:
        return {"source": "kaggle", "id": m.group(1)}
    return None


# ── Tavily search (runs in thread pool) ───────────────────────────────────────

async def _search_datasets(query: str) -> list[dict]:
    """Run Tavily search in thread pool (blocking HTTP call)."""
    import functools
    loop = asyncio.get_event_loop()
    fn = functools.partial(_tavily_search, f"machine learning dataset {query}", 8)
    raw = await loop.run_in_executor(None, fn)
    return _parse_dataset_results(raw)


# ── Main async entry point ────────────────────────────────────────────────────

async def pick_dataset(
    conn: ConnectionState,
    idea: dict,
    instructions_md: str,
    data_dir: str,
) -> str:
    """
    Interactive dataset selection over WebSocket.

    Flow:
      1. Check instructions_md for an explicit dataset mention.
         If found → ask user to confirm or search for a different one.
      2. If nothing in instructions → ask user for a topic, run Tavily search,
         send results to extension, wait for user's choice.
      3. Generate and return the dataset bootstrap code snippet.

    Returns empty string if user skips ("no dataset").
    """
    # Step 1 — check instructions_md for an explicit dataset
    explicit = extract_dataset_from_instructions(instructions_md)
    if explicit:
        await conn.stream_text(
            "coding",
            f"\nFound dataset mentioned in instructions: "
            f"[{explicit['source']}] {explicit['id']}\n"
            "Asking if you want to use it or search for a different one...\n",
        )
        await conn.send({
            "type": "dataset_picker",
            "from_instructions": True,
            "suggested": explicit,
            "query": "",
            "results": [],
        })
    else:
        # Step 2 — no explicit dataset; derive a search query from the idea
        idea_query = _build_idea_query(idea) if idea else ""
        await conn.stream_text("coding", "\nSearching for relevant datasets...\n")

        results = await _search_datasets(idea_query) if idea_query else []

        # Also search with idea title alone for variety
        if idea.get("Title") and idea["Title"] not in idea_query:
            extra = await _search_datasets(idea["Title"])
            seen = {d["id"] for d in results}
            results += [d for d in extra if d["id"] not in seen]

        await conn.send({
            "type": "dataset_picker",
            "from_instructions": False,
            "suggested": None,
            "query": idea_query,
            "results": results[:8],  # cap at 8
        })

    # Step 3 — wait for user's choice
    msg = await conn.wait_dataset_choice(timeout=300.0)
    choice = msg.get("choice", "0")

    if choice == "0":
        await conn.stream_text("coding", "No dataset selected — will use synthetic data.\n")
        return ""

    if choice == "m":
        selected = {
            "source": msg.get("manual_source", "huggingface"),
            "id": msg.get("manual_id", ""),
        }
    elif choice == "suggested" and explicit:
        selected = explicit
    else:
        # Numeric index into results list
        results_list: list[dict] = msg.get("results", [])
        try:
            idx = int(choice) - 1
            selected = results_list[idx]
        except (ValueError, IndexError):
            await conn.stream_text("coding", "Invalid choice — skipping dataset.\n")
            return ""

    if not selected.get("id"):
        return ""

    await conn.stream_text(
        "coding",
        f"Dataset selected: [{selected['source']}] {selected['id']}\n",
    )

    # Step 4 — generate bootstrap code
    if selected["source"] == "huggingface":
        snippet = _download_huggingface(selected["id"], data_dir)
    else:
        snippet = _download_kaggle(selected["id"], data_dir)

    return snippet or ""
