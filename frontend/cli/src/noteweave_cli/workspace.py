"""Workspace summary — sent with each pipeline message.

Mirrors AgentClient._scanWorkspace + _listNoteweaveTree (TS lines 334-402).
The agent's prompts depend on the .noteweave/ tree being present and capped at
~80 entries; without it the model hallucinates files.
"""
from __future__ import annotations

from pathlib import Path

_STAGES = ("plan", "hypothesis", "coding", "draft", "review")
_MAX_ENTRIES = 80


def scan(workspace: str) -> str:
    root = Path(workspace).resolve()
    lines: list[str] = [f"## Workspace: {root}\n"]
    ntw = root / ".noteweave"

    found_stages: list[str] = []
    for stage in _STAGES:
        f = ntw / f"context_{stage}.md"
        if f.exists():
            found_stages.append(stage)
            try:
                snippet = f.read_text("utf-8")[:500]
                lines.append(f"### Prior {stage} context\n{snippet}\n")
            except OSError:
                pass

    if found_stages:
        lines.insert(1, f"**Prior work found:** {', '.join(found_stages)}\n")
    else:
        lines.insert(1, "**Fresh workspace** — no prior Noteweave context.\n")

    tree = _list_noteweave_tree(ntw)
    if tree:
        lines.append(
            "### .noteweave/ contents (live index — paths NOT in this list do "
            f"not exist on disk)\n```\n{tree}\n```\n"
        )
    else:
        lines.append("### .noteweave/ contents\n_(empty — no files have been written yet this session)_\n")
    return "\n".join(lines)


def _list_noteweave_tree(ntw: Path) -> str:
    if not ntw.exists() or not ntw.is_dir():
        return ""
    out: list[str] = []

    def walk(d: Path, rel: str) -> None:
        if len(out) >= _MAX_ENTRIES:
            return
        try:
            entries = sorted(d.iterdir(), key=lambda p: p.name.lower())
        except OSError:
            return
        for e in entries:
            if len(out) >= _MAX_ENTRIES:
                break
            name = e.name
            child_rel = f"{rel}/{name}" if rel else f".noteweave/{name}"
            if e.is_dir():
                walk(e, child_rel)
            elif name.lower().endswith(".pdf"):
                continue
            else:
                out.append(child_rel)

    walk(ntw, "")
    if len(out) >= _MAX_ENTRIES:
        out.append(f"(...truncated at {_MAX_ENTRIES} entries)")
    return "\n".join(sorted(out))
