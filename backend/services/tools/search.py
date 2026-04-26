"""
services/tools/search.py — Paper search pipeline tool.

Wraps the resxiv Orchestrator.run() into a single tool call.
"""
from __future__ import annotations

import asyncio
import functools
import json
import logging

from services.agents.types import Tool

logger = logging.getLogger(__name__)


def search_papers_tool() -> Tool:
    """Full resxiv pipeline: search → rerank → select → download → E3 analysis → recommendation."""
    return Tool(
        name="run_full_pipeline",
        description=(
            "Run the full paper search pipeline: search S2+arXiv → rerank → "
            "select papers → download PDFs → E3 deep analysis → trust ranking → "
            "experimental plan generation. Takes the ResearchBrief and returns everything."
        ),
        parameters={
            "type": "object",
            "properties": {
                "brief_json": {"type": "string", "description": "ResearchBrief as JSON string"},
            },
            "required": ["brief_json"],
        },
        execute=_run_full_pipeline,
    )


async def _run_full_pipeline(session, brief_json: str = "") -> str:
    """Run resxiv Orchestrator.run() — the full end-to-end pipeline."""
    from services.search.orchestrator import Orchestrator
    from services.search.models import ResearchBrief

    brief_data = session.state.get("brief", {})

    if not brief_data.get("system_description") and brief_json:
        try:
            raw = json.loads(brief_json)
            field_map = {
                "research_domain": "domain",
                "task_or_problem": "system_description",
                "task_description": "system_description",
                "key_objective": "system_description",
                "metric": "primary_metric",
                "target_metric": "primary_metric",
            }
            for wrong, right in field_map.items():
                if wrong in raw and right not in raw:
                    raw[right] = raw.pop(wrong)
            if raw.get("system_description"):
                brief_data = raw
        except (json.JSONDecodeError, ValueError):
            pass

    if not brief_data.get("system_description"):
        desc_parts = [
            brief_data.get("task_or_problem", ""),
            brief_data.get("task_description", ""),
            brief_data.get("research_domain", ""),
            brief_data.get("key_objective", ""),
        ]
        combined = ". ".join(p for p in desc_parts if p)
        if combined:
            brief_data["system_description"] = combined

    if not brief_data.get("system_description"):
        return "Error: No valid ResearchBrief found. Ensure the planner has run and produced a brief with 'system_description'."

    brief = ResearchBrief(
        system_description=brief_data.get("system_description", ""),
        primary_metric=brief_data.get("primary_metric", "performance"),
        current_value=float(brief_data.get("current_value", 0.0)),
        target_value=float(brief_data.get("target_value", 0.0)),
        dataset=brief_data.get("dataset", ""),
        tried_so_far=brief_data.get("tried_so_far", ""),
        prior_results=brief_data.get("prior_results", ""),
        hardware=brief_data.get("hardware", "1x GPU"),
        timeline_days=int(brief_data.get("timeline_days", 14)),
        failure_condition=brief_data.get("failure_condition", "No improvement"),
    )
    for field in ("current_method", "current_library", "domain", "falsifiable_question"):
        if brief_data.get(field):
            setattr(brief, field, brief_data[field])

    await session.send_stream(
        "hypothesis",
        "Running full search pipeline: search → rerank → select → download → "
        "deep analysis → recommendation...\nThis may take a few minutes.\n",
    )

    from services.search.config import SearchConfig, RetrievalConfig, SourcesConfig
    from utils.llm_utils import _resolve_key

    cfg = SearchConfig()
    cfg.semantic_scholar_key = _resolve_key("s2_api_key", "S2_API_KEY")
    cfg.openai_key = _resolve_key("openai_api_key", "OPENAI_API_KEY")
    cfg.retrieval = RetrievalConfig(results_per_query=10, top_n_after_rerank=8)
    cfg.sources = SourcesConfig(semantic_scholar=True, arxiv=True)

    loop = asyncio.get_event_loop()
    orchestrator = Orchestrator(cfg=cfg)

    try:
        query_session = await loop.run_in_executor(
            None, functools.partial(orchestrator.run, brief),
        )
    except Exception as exc:
        logger.exception("Search orchestrator failed")
        return f"Pipeline failed: {type(exc).__name__}: {exc}"

    num_candidates = len(query_session.all_candidates) if hasattr(query_session, 'all_candidates') else 0
    selected = query_session.selected_papers if hasattr(query_session, 'selected_papers') else []
    records = query_session.paper_records if hasattr(query_session, 'paper_records') else []

    analyzed = sum(1 for r in records if r.analysis_complete) if records else 0
    downloaded = sum(1 for r in records if r.pdf_downloaded) if records else 0

    # Load recommendation markdown
    instructions_md = ""
    try:
        from pathlib import Path
        sid = str(query_session.session_id)
        results_dir = Path(orchestrator._cfg.output.results_dir).resolve()
        manifest_path = results_dir / f"session_{sid}.json"
        if manifest_path.exists():
            import json as _json
            manifest = _json.loads(manifest_path.read_text())
            rec_path = manifest.get("recommendation", {}).get("path")
            if rec_path and Path(rec_path).exists():
                instructions_md = Path(rec_path).read_text(encoding="utf-8")

        if not instructions_md:
            rec_cfg = getattr(orchestrator._cfg, 'recommendation', None)
            rec_output = getattr(rec_cfg, 'output_dir', None) if rec_cfg else None
            rec_dir = Path(rec_output or 'search_results').resolve()
            for pattern in [f"{sid}.md", f"*{sid}*.md"]:
                for f in rec_dir.glob(pattern):
                    instructions_md = f.read_text(encoding="utf-8")
                    break
                if instructions_md:
                    break

        if not instructions_md:
            for d in [results_dir, Path("search_results").resolve()]:
                if d.is_dir():
                    md_files = sorted(d.glob("*.md"), key=lambda f: f.stat().st_mtime, reverse=True)
                    if md_files:
                        instructions_md = md_files[0].read_text(encoding="utf-8")
                        break
    except Exception as e:
        logger.warning("Could not load recommendation plan: %s", e)

    session.state["instructions_md"] = instructions_md

    await session.send_stream(
        "hypothesis",
        f"\nPipeline complete:\n"
        f"  Papers found: {num_candidates}\n"
        f"  Selected: {len(selected)}\n"
        f"  Downloaded: {downloaded}\n"
        f"  Analyzed (E3 critic): {analyzed}\n"
        f"  Instructions/plan: {'loaded' if instructions_md else 'not generated'}\n",
    )

    session.state["query_session_id"] = str(query_session.session_id) if hasattr(query_session, 'session_id') else ""
    session.state["papers"] = [
        {
            "title": getattr(p, 'title', ''),
            "year": getattr(p, 'year', None),
            "abstract": getattr(p, 'abstract', '')[:500],
            "authors": getattr(p, 'authors', [])[:3],
            "rerank_score": getattr(p, 'rerank_score', None),
        }
        for p in selected
    ]
    session.state["paper_records"] = [
        {
            "title": r.title,
            "slug": r.slug,
            "analysis_complete": r.analysis_complete,
            "analysis_summary": r.analysis_summary if hasattr(r, 'analysis_summary') else {},
        }
        for r in records
    ]

    # Copy results to client and clean up server
    await _copy_results_to_client(session, records, instructions_md, str(query_session.session_id), orchestrator)

    paper_list = "\n".join(
        f"**{i}.** {p['title']} ({p.get('year', '?')})"
        for i, p in enumerate(session.state["papers"], 1)
    )
    return (
        f"Pipeline complete. {len(selected)} papers selected and analyzed.\n"
        f"Papers:\n{paper_list}\n"
        f"Session ID: {session.state['query_session_id']}\n"
        f"Results saved to .noteweave/papers/ and .noteweave/recommendations/ on your machine."
    )


async def _copy_results_to_client(session, records, instructions_md: str, session_id: str, orchestrator) -> None:
    """Copy papers, analyses, and recommendations to client workspace, then clean up server."""
    from pathlib import Path
    import shutil

    await session.send_stream("hypothesis", "\nCopying results to your workspace...\n")

    for r in records:
        slug = r.slug
        server_dir = Path(orchestrator._dm.base_dir) / slug
        if not server_dir.is_dir():
            continue

        for fname in ["analysis.txt", "analysis.md"]:
            fpath = server_dir / fname
            if fpath.exists():
                try:
                    text = fpath.read_text(encoding="utf-8")
                    await session.send_action("hypothesis", "write_file", {
                        "path": f".noteweave/papers/{slug}/{fname}",
                        "content": text,
                    })
                    await session.wait_observation("write_file", timeout=10)
                except Exception as e:
                    logger.warning("Failed to copy %s/%s to client: %s", slug, fname, e)

        meta_path = server_dir / "metadata.json"
        if meta_path.exists():
            try:
                text = meta_path.read_text(encoding="utf-8")
                await session.send_action("hypothesis", "write_file", {
                    "path": f".noteweave/papers/{slug}/metadata.json",
                    "content": text,
                })
                await session.wait_observation("write_file", timeout=10)
            except Exception as e:
                logger.warning("Failed to copy %s/metadata.json to client: %s", slug, e)

    if instructions_md:
        try:
            await session.send_action("hypothesis", "write_file", {
                "path": f".noteweave/recommendations/{session_id}.md",
                "content": instructions_md,
            })
            await session.wait_observation("write_file", timeout=10)
            await session.send_action("hypothesis", "write_file", {
                "path": ".noteweave/instructions.md",
                "content": instructions_md,
            })
            await session.wait_observation("write_file", timeout=10)
        except Exception as e:
            logger.warning("Failed to copy recommendation to client: %s", e)

    try:
        results_dir = Path(orchestrator._cfg.output.results_dir).resolve()
        manifest_path = results_dir / f"session_{session_id}.json"
        if manifest_path.exists():
            text = manifest_path.read_text(encoding="utf-8")
            await session.send_action("hypothesis", "write_file", {
                "path": f".noteweave/sessions/{session_id}.json",
                "content": text,
            })
            await session.wait_observation("write_file", timeout=10)
    except Exception as e:
        logger.warning("Failed to copy manifest to client: %s", e)

    try:
        for r in records:
            server_dir = Path(orchestrator._dm.base_dir) / r.slug
            if server_dir.is_dir():
                shutil.rmtree(server_dir, ignore_errors=True)
        results_dir = Path(orchestrator._cfg.output.results_dir).resolve()
        manifest_path = results_dir / f"session_{session_id}.json"
        if manifest_path.exists():
            manifest_path.unlink()
        rec_cfg = getattr(orchestrator._cfg, 'recommendation', None)
        rec_output = getattr(rec_cfg, 'output_dir', None) if rec_cfg else None
        if rec_output:
            rec_path = Path(rec_output).resolve() / f"{session_id}.md"
            if rec_path.exists():
                rec_path.unlink()
    except Exception as e:
        logger.warning("Server cleanup failed (non-critical): %s", e)

    await session.send_stream("hypothesis", "  Results copied to workspace.\n")
