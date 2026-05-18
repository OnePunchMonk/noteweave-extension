"""
utils/dataset_utils.py — Async WebSocket-aware dataset picker.

All dataset search and download logic is self-contained here.
Communicates over the WebSocket instead of Rich console prompts:

  Backend → Extension:
    {type: "dataset_picker", query: "...", results: [...], from_instructions: bool}

  Extension → Backend:
    {type: "dataset_choice", choice: "1"|"0"|"m",
                             manual_id: "owner/name",   # only when choice=="m"
                             manual_source: "huggingface"|"kaggle"}  # only when choice=="m"
"""
from __future__ import annotations

import asyncio
import json
import os
import re
import subprocess
from typing import Optional

# ConnectionState imported lazily in pick_dataset() to avoid circular/missing import
# from core.session import ConnectionState


# ── Tavily search ──────────────────────────────────────────────────────────────

def _tavily_search(query: str, max_results: int = 8) -> list[dict]:
    """Call Tavily search API. Returns list of {title, url, content} dicts."""
    api_key = os.environ.get("TAVILY_API_KEY", "")
    if not api_key:
        return []
    from services.llm.usage import get_active_user_id
    from core.quota import check_web_search_allowed_sync, increment_web_searches_sync
    uid = get_active_user_id()
    if uid and not check_web_search_allowed_sync(uid):
        return []  # quota exhausted
    payload = json.dumps({
        "api_key": api_key,
        "query": query,
        "max_results": max_results,
        "search_depth": "basic",
        "include_answer": False,
        "include_domains": ["huggingface.co", "kaggle.com"],
    })
    cmd = ["curl", "-s", "-X", "POST", "https://api.tavily.com/search",
           "-H", "Content-Type: application/json", "-d", payload]
    try:
        out = subprocess.check_output(cmd, timeout=15).decode()
        results = json.loads(out).get("results", [])
        if results and uid:
            increment_web_searches_sync(uid)
        return results
    except Exception:
        return []


def _parse_dataset_results(results: list[dict]) -> list[dict]:
    """Extract HuggingFace and Kaggle dataset hits from Tavily results."""
    datasets = []
    for r in results:
        url = r.get("url", "")
        snippet = r.get("content", "")[:200]
        if "huggingface.co/datasets" in url:
            parts = url.rstrip("/").split("/datasets/")
            ds_id = parts[1].split("?")[0].split("#")[0] if len(parts) > 1 else ""
            source = "huggingface"
        elif "kaggle.com/datasets" in url:
            parts = url.rstrip("/").split("/datasets/")
            ds_id = parts[1].split("?")[0].split("#")[0] if len(parts) > 1 else ""
            source = "kaggle"
        else:
            continue
        if ds_id:
            datasets.append({"source": source, "id": ds_id,
                              "title": r.get("title", ""), "snippet": snippet, "url": url})
    return datasets


def _build_idea_query(idea: dict) -> str:
    """Build a rich search query from the idea dict."""
    parts = []
    if idea.get("Title"):
        parts.append(idea["Title"])
    if idea.get("Short Hypothesis"):
        parts.append(idea["Short Hypothesis"][:200])
    if idea.get("Experiments"):
        exps = idea["Experiments"]
        parts.append(exps[0][:150] if isinstance(exps, list) and exps else str(exps)[:150])
    return " ".join(p for p in parts if p).strip()


def _download_huggingface(ds_id: str, data_dir: str) -> Optional[str]:
    return f"""# ── Dataset: {ds_id} (HuggingFace) ──────────────────────────────────────────
import os
from datasets import load_dataset

_HF_DATASET_ID = "{ds_id}"
_DATA_DIR = "{data_dir}"
os.makedirs(_DATA_DIR, exist_ok=True)

print(f"Loading HuggingFace dataset: {{_HF_DATASET_ID}}")
_dataset = load_dataset(_HF_DATASET_ID, cache_dir=_DATA_DIR)
print(f"Dataset splits: {{list(_dataset.keys())}}")
# Use _dataset['train'], _dataset['test'], etc. in your code
"""


def _download_kaggle(ds_id: str, data_dir: str) -> Optional[str]:
    return f"""# ── Dataset: {ds_id} (Kaggle) ───────────────────────────────────────────────
import os, subprocess, glob

_KAGGLE_DATASET_ID = "{ds_id}"
_DATA_DIR = os.path.join("{data_dir}", "kaggle_{ds_id.replace('/','_')}")
os.makedirs(_DATA_DIR, exist_ok=True)

print(f"Downloading Kaggle dataset: {{_KAGGLE_DATASET_ID}}")
subprocess.run(["kaggle", "datasets", "download", "-d", _KAGGLE_DATASET_ID,
                "-p", _DATA_DIR, "--unzip"], check=True)
_files = glob.glob(os.path.join(_DATA_DIR, "**", "*"), recursive=True)
print(f"Files: {{_files[:10]}}")
"""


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
    conn,  # ConnectionState (imported lazily)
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

        # Emit tool_call event so UI shows what we're searching for
        await conn.send({
            "type": "tool_call",
            "agent": "coding",
            "tool": "search_datasets",
            "args": f"{idea_query[:120]}",
        })

        results = await _search_datasets(idea_query) if idea_query else []

        # Also search with idea title alone for variety
        if idea.get("Title") and idea["Title"] not in idea_query:
            extra = await _search_datasets(idea["Title"])
            seen = {d["id"] for d in results}
            results += [d for d in extra if d["id"] not in seen]

        # Emit tool_result showing what was found
        result_preview = ", ".join(f"{d['source']}/{d['id']}" for d in results[:4]) or "no results"
        await conn.send({
            "type": "tool_result",
            "agent": "coding",
            "tool": "search_datasets",
            "result": f"Found {len(results)} datasets: {result_preview}",
        })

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
