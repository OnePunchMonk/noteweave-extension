"""
services/tools/datasets.py — Dataset search tool (Tavily → HuggingFace/Kaggle).
"""
from __future__ import annotations

import asyncio
import functools

from services.agents.types import Tool


def search_datasets_tool(agent_name: str) -> Tool:
    """Search HuggingFace + Kaggle for ML datasets."""
    async def _search_datasets(session, query: str = "") -> str:
        if not query:
            return "Error: query is required"

        # Tool-call row already shows "Searching datasets" status; no need
        # to also stream it as assistant text.

        from services.tools.dataset_utils import _tavily_search, _parse_dataset_results
        loop = asyncio.get_event_loop()
        fn = functools.partial(_tavily_search, f"machine learning dataset {query}", 8)
        raw = await loop.run_in_executor(None, fn)
        datasets = _parse_dataset_results(raw)

        if not datasets:
            return "No datasets found. Ask the user to specify a dataset manually."

        lines = [f"Found {len(datasets)} datasets:\n"]
        for i, d in enumerate(datasets, 1):
            # Bold-N format (not list marker) so the markdown renderer doesn't
            # restart numbering on each item. Continuation lines indent by 4.
            lines.append(f"**{i}.** [{d['source']}] {d['id']}")
            if d.get('title'):
                lines.append(f"    {d['title'][:80]}")
            if d.get('snippet'):
                lines.append(f"    {d['snippet'][:120]}")

        session.state["dataset_search_results"] = datasets
        return "\n".join(lines) + "\n\nAsk the user which dataset to use (by number), or if they want to specify a custom one."

    return Tool(
        name="search_datasets",
        description=(
            "Search for datasets on HuggingFace and Kaggle using Tavily. "
            "Returns a list of matching datasets with source, id, title, snippet."
        ),
        parameters={
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Search query (e.g. 'crowd counting NWPU')"},
            },
            "required": ["query"],
        },
        execute=_search_datasets,
    )
