"""
Dataset picker for NoteWeave coding agent.
Searches Tavily for HuggingFace / Kaggle datasets, lets user pick one,
downloads it, and returns a code snippet that the coding agent injects.
"""
from __future__ import annotations
import os
import subprocess
import json
from typing import Optional


# ── Tavily search ─────────────────────────────────────────────────────────────

def _tavily_search(query: str, max_results: int = 8) -> list[dict]:
    """Call Tavily search API.  Returns list of {title, url, content} dicts."""
    api_key = os.environ.get("TAVILY_API_KEY", "")
    if not api_key:
        return []

    payload = json.dumps({
        "api_key": api_key,
        "query": query,
        "max_results": max_results,
        "search_depth": "basic",
        "include_answer": False,
        "include_domains": ["huggingface.co", "kaggle.com"],
    })
    cmd = [
        "curl", "-s", "-X", "POST",
        "https://api.tavily.com/search",
        "-H", "Content-Type: application/json",
        "-d", payload,
    ]
    try:
        out = subprocess.check_output(cmd, timeout=15).decode()
        data = json.loads(out)
        return data.get("results", [])
    except Exception:
        return []


def _parse_dataset_results(results: list[dict]) -> list[dict]:
    """Extract HuggingFace and Kaggle dataset hits from Tavily results."""
    datasets = []
    for r in results:
        url = r.get("url", "")
        title = r.get("title", "")
        snippet = r.get("content", "")[:200]

        source = None
        if "huggingface.co/datasets" in url:
            source = "huggingface"
            # Extract dataset id from URL: huggingface.co/datasets/owner/name
            parts = url.rstrip("/").split("/datasets/")
            ds_id = parts[1].split("?")[0].split("#")[0] if len(parts) > 1 else ""
        elif "kaggle.com/datasets" in url:
            source = "kaggle"
            parts = url.rstrip("/").split("/datasets/")
            ds_id = parts[1].split("?")[0].split("#")[0] if len(parts) > 1 else ""
        else:
            continue

        if ds_id:
            datasets.append({
                "source": source,
                "id": ds_id,
                "title": title,
                "snippet": snippet,
                "url": url,
            })

    return datasets


# ── Download helpers ──────────────────────────────────────────────────────────

def _download_huggingface(ds_id: str, data_dir: str) -> Optional[str]:
    """Download HuggingFace dataset using datasets library. Returns code snippet."""
    try:
        import importlib
        importlib.import_module("datasets")
    except ImportError:
        subprocess.run(["pip", "install", "-q", "datasets"], check=False)

    code = f"""# ── Dataset: {ds_id} (HuggingFace) ──────────────────────────────────────────
import os
from datasets import load_dataset

_HF_DATASET_ID = "{ds_id}"
_DATA_DIR = "{data_dir}"
os.makedirs(_DATA_DIR, exist_ok=True)

print(f"Loading HuggingFace dataset: {{_HF_DATASET_ID}}")
_dataset = load_dataset(_HF_DATASET_ID, cache_dir=_DATA_DIR)
print(f"Dataset splits: {{list(_dataset.keys())}}")
print(f"First split size: {{len(_dataset[list(_dataset.keys())[0]])}}")
# Use _dataset['train'], _dataset['test'], etc. in your code
"""
    return code


def _download_kaggle(ds_id: str, data_dir: str) -> Optional[str]:
    """Return code snippet to download a Kaggle dataset at runtime."""
    code = f"""# ── Dataset: {ds_id} (Kaggle) ───────────────────────────────────────────────
import os, subprocess

_KAGGLE_DATASET_ID = "{ds_id}"
_DATA_DIR = os.path.join("{data_dir}", "kaggle_{ds_id.replace('/','_')}")
os.makedirs(_DATA_DIR, exist_ok=True)

# Requires KAGGLE_USERNAME and KAGGLE_KEY env vars (set in .env)
print(f"Downloading Kaggle dataset: {{_KAGGLE_DATASET_ID}}")
subprocess.run(
    ["kaggle", "datasets", "download", "-d", _KAGGLE_DATASET_ID,
     "-p", _DATA_DIR, "--unzip"],
    check=True
)
print(f"Dataset downloaded to {{_DATA_DIR}}")
# Load from _DATA_DIR — inspect CSV/image files inside
import glob
_files = glob.glob(os.path.join(_DATA_DIR, "**", "*"), recursive=True)
print(f"Files: {{_files[:10]}}")
"""
    return code


# ── Main entry point ─────────────────────────────────────────────────────────

def _build_idea_query(idea: dict) -> str:
    """Build a rich search query from the full idea dict."""
    parts = []
    if idea.get("Title"):
        parts.append(idea["Title"])
    if idea.get("Short Hypothesis"):
        parts.append(idea["Short Hypothesis"][:200])
    if idea.get("Experiments"):
        exps = idea["Experiments"]
        if isinstance(exps, list):
            parts.append(exps[0][:150] if exps else "")
        elif isinstance(exps, str):
            parts.append(exps[:150])
    return " ".join(p for p in parts if p).strip()


def pick_dataset_interactively(idea_context: "str | dict", data_dir: str, console=None) -> Optional[str]:
    """
    Ask user about dataset, search Tavily, show options, download chosen one.
    idea_context: full idea dict (preferred) or plain string fallback.
    Returns a Python code snippet (str) to prepend to the coding agent's script,
    or None if user wants no specific dataset.
    """
    try:
        from rich.prompt import Prompt, Confirm
        from rich.table import Table
        from rich.console import Console as RichConsole
        _console = console or RichConsole()
    except ImportError:
        return None

    # Build idea-derived query from full JSON if available
    if isinstance(idea_context, dict):
        idea_query = _build_idea_query(idea_context)
        title_hint = idea_context.get("Title", "")[:80]
    else:
        idea_query = str(idea_context)
        title_hint = str(idea_context)[:80]

    _console.print("\n[bold cyan]Dataset Selection[/bold cyan]")
    _console.print("[dim]The coding agent can download a specific dataset for your experiment.[/dim]")

    if not Confirm.ask("Do you want to specify a dataset?", default=True):
        return None

    topic = Prompt.ask(
        "Describe the dataset you need",
        default=title_hint if title_hint else "machine learning dataset"
    )

    # Search Tavily: run two queries and merge — one on user's typed topic, one on full idea context
    tavily_key = os.environ.get("TAVILY_API_KEY", "")
    if not tavily_key:
        _console.print("[yellow]TAVILY_API_KEY not set — skipping search, enter dataset manually.[/yellow]")
        datasets = []
    else:
        with _console.status("[cyan]Searching Tavily for datasets...[/cyan]"):
            # Query 1: what the user actually typed
            results = _tavily_search(f"machine learning dataset {topic}", max_results=8)
            datasets = _parse_dataset_results(results)

            # Query 2: always also search using the full idea context (deduplicated by id)
            if idea_query and idea_query != topic:
                idea_results = _tavily_search(f"machine learning dataset {idea_query[:300]}", max_results=8)
                seen_ids = {d["id"] for d in datasets}
                for d in _parse_dataset_results(idea_results):
                    if d["id"] not in seen_ids:
                        datasets.append(d)
                        seen_ids.add(d["id"])

    if datasets:
        table = Table(title="Found Datasets", show_lines=True)
        table.add_column("#", style="bold", width=3)
        table.add_column("Source", width=12)
        table.add_column("ID", style="cyan")
        table.add_column("Description")

        for i, d in enumerate(datasets[:8], 1):
            badge = "[green]HuggingFace[/green]" if d["source"] == "huggingface" else "[yellow]Kaggle[/yellow]"
            table.add_row(str(i), badge, d["id"], d["snippet"][:80])

        table.add_row("m", "[dim]manual[/dim]", "Enter manually", "")
        table.add_row("0", "[dim]skip[/dim]", "No dataset / use synthetic", "")
        _console.print(table)

        choice = Prompt.ask(
            "Select dataset",
            default="1"
        )
    else:
        _console.print("[dim]No datasets found via search.[/dim]")
        choice = "m"

    # Handle choice
    if choice == "0":
        return None

    if choice == "m" or not datasets:
        manual = Prompt.ask("Enter dataset ID (e.g. 'mnist', 'owner/repo' for HuggingFace or 'user/dataset' for Kaggle)")
        source = Prompt.ask("Source", choices=["huggingface", "kaggle"], default="huggingface")
        selected = {"source": source, "id": manual}
    else:
        try:
            idx = int(choice) - 1
            selected = datasets[idx]
        except (ValueError, IndexError):
            _console.print("[yellow]Invalid choice — skipping dataset.[/yellow]")
            return None

    _console.print(f"\n[green]Selected:[/green] [{selected['source']}] {selected['id']}")

    # Generate download code snippet
    if selected["source"] == "huggingface":
        code = _download_huggingface(selected["id"], data_dir)
    else:
        code = _download_kaggle(selected["id"], data_dir)

    if code:
        _console.print(f"[dim]Dataset bootstrap code will be injected into the coding agent.[/dim]")

    return code
