"""
services/tools/exploration_tools.py — Granular tools for the Exploration agent.

Tools:
  - search_papers:      Fusion search across 12 providers, pill-routed.
                        Calls services.search.fusion.fusion_search, then
                        reranks with gpt-5-nano.
  - download_and_read:  Source-agnostic PDF fetch + PyMuPDF extract. Looks
                        up the paper in session state by doi / arxiv_id /
                        pdf_url / title (fuzzy).
  - deep_analysis:      E3 two-pass critic with pill-mapped persona (skips
                        Pass 1 when a persona matches the pill).
  - write_instructions: Generate experimental plan from analyzed papers
"""
from __future__ import annotations

import asyncio
import functools
import json
import logging
import os
import uuid
from pathlib import Path

from services.agents.types import Tool

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# search_papers — fusion across all 12 providers, pill-routed
# ---------------------------------------------------------------------------

def _dedup_key_for(paper: dict) -> str:
    """Stable key for accumulating papers in session.state['found_papers']."""
    doi = (paper.get("doi") or "").strip().lower()
    if doi:
        return f"doi:{doi}"
    aid = (paper.get("arxiv_id") or "").strip().lower()
    if aid:
        return f"arxiv:{aid}"
    title = (paper.get("title") or "").strip().lower()
    return f"t:{title}"


def _paper_to_found_dict(p: dict) -> dict:
    """Uniform-paper → the shape `found_papers` has historically used.

    Downstream code (download_and_read, write_instructions, restore views)
    indexes by this shape — keep it stable while fusion brings richer data.
    """
    authors = p.get("authors") or []
    author_names = [a.get("name") for a in authors if isinstance(a, dict) and a.get("name")]
    return {
        "title": p.get("title", ""),
        "year": p.get("publication_year"),
        "abstract": (p.get("abstract") or "")[:800],
        "authors": author_names[:10],
        "arxiv_id": p.get("arxiv_id"),
        "doi": p.get("doi"),
        "url": p.get("url"),
        "pdf_url": p.get("pdf_url"),
        "source": p.get("source"),
        "citation_count": p.get("citation_count") or 0,
        "category": p.get("category"),
        "dedup_key": _dedup_key_for(p),
    }


def search_papers_tool(agent_name: str) -> Tool:
    """Fusion search across 12 providers, routed by pill."""

    async def _search_papers(
        session,
        query: str = "",
        pill: str = "",
        per_provider: int = 10,
        year_from: int | None = None,
        year_to: int | None = None,
        sort: str = "relevance",
        providers: str = "",
    ) -> str:
        if not query:
            return "Error: query is required."

        # Resolve pill: arg → session default → general
        pill = (pill or "").strip() or session.state.get("current_pill", "") or "general"
        session.state["current_pill"] = pill

        providers_filter = None
        if providers:
            providers_filter = [p.strip() for p in providers.split(",") if p.strip()]

        await session.send_stream(
            agent_name,
            f"\nSearching papers (pill={pill}): \"{query}\"...\n",
        )

        from services.search.fusion import fusion_search
        from services.search.fusion.rerank import rerank_papers

        try:
            raw = await fusion_search(
                pill=pill,
                query=query,
                per_provider=per_provider,
                year_from=year_from,
                year_to=year_to,
                sort=sort,
                providers_filter=providers_filter,
            )
        except Exception as e:
            logger.exception("fusion_search failed")
            return f"Error: fusion search failed ({e.__class__.__name__}: {e})"

        if not raw:
            return f"No papers found for query: \"{query}\" (pill={pill})"

        # LLM rerank — returns the full list, reordered. Best-effort.
        ranked = await rerank_papers(query, raw, pill=pill)

        # Convert + accumulate into session state
        existing = session.state.get("found_papers", [])
        existing_keys = {fp.get("dedup_key", "") for fp in existing}
        new_papers = []
        all_current = []
        for p in ranked:
            d = _paper_to_found_dict(p)
            all_current.append(d)
            if d["dedup_key"] not in existing_keys:
                new_papers.append(d)
                existing_keys.add(d["dedup_key"])

        session.state["found_papers"] = existing + new_papers

        # Display (cap at 15 for chat readability)
        lines = [f"Found {len(ranked)} papers via fusion ({len(new_papers)} new). Pill: {pill}."]
        by_source: dict[str, int] = {}
        for d in all_current:
            by_source[d.get("source") or "?"] = by_source.get(d.get("source") or "?", 0) + 1
        lines.append("Providers: " + ", ".join(f"{k}={v}" for k, v in sorted(by_source.items())))
        lines.append("")
        for i, d in enumerate(all_current[:15], 1):
            year = d.get("year") or "?"
            cites = f", {d['citation_count']} cites" if d.get("citation_count") else ""
            aid = f", arxiv:{d['arxiv_id']}" if d.get("arxiv_id") else ""
            doi = f", doi:{d['doi']}" if d.get("doi") and not aid else ""
            abstract_preview = (d.get("abstract") or "")[:150].replace("\n", " ")
            # Use **N.** (bold, not an ordered-list marker) so the webview
            # markdown renderer doesn't treat each entry as a fresh nested
            # sublist and reset numbering to 1 each time.
            lines.append(f"**{i}.** [{d.get('source')}] {d.get('title', '')} ({year}{cites}{aid}{doi})")
            if abstract_preview:
                lines.append(f"    {abstract_preview}...")

        total = len(session.state["found_papers"])
        lines.append(f"\nTotal papers accumulated: {total}")
        return "\n".join(lines)

    return Tool(
        name="search_papers",
        description=(
            "Search for academic papers via fusion (arXiv + S2 + OpenAlex + PubMed + "
            "EuropePMC + bioRxiv + medRxiv + ChemRxiv + HuggingFace + ClinicalTrials + "
            "ISRCTN + PubChem, pill-routed). Returns a ranked, deduped list. Call "
            "multiple times with different queries for broader coverage. "
            "Results are accumulated in session state; use download_and_read to fetch PDFs."
        ),
        parameters={
            "type": "object",
            "properties": {
                "query": {
                    "type": "string",
                    "description": "Search query string (free text).",
                },
                "pill": {
                    "type": "string",
                    "description": (
                        "Research domain pill (routes the search). Known keys include: "
                        "general, artificial_intelligence, computer_science, data_science, "
                        "molecular_cellular_biology, systems_biology, neuroscience_cognition, "
                        "cancer_oncology, clinical_medicine, mental_health, public_health, "
                        "pharmacology_drug_development, physics, astronomy_astrophysics, "
                        "chemistry, materials_science, mathematics, statistics, "
                        "economics_finance, social_sciences, psychology_behavior, and more. "
                        "Defaults to the session's current_pill, then to 'general'."
                    ),
                },
                "per_provider": {
                    "type": "integer",
                    "description": "Max papers per provider (default 10). Fusion dedupes across.",
                },
                "year_from": {"type": "integer", "description": "Inclusive lower bound."},
                "year_to": {"type": "integer", "description": "Inclusive upper bound."},
                "sort": {
                    "type": "string",
                    "description": "relevance (default) | latest | top_cited | new",
                },
                "providers": {
                    "type": "string",
                    "description": (
                        "Comma-separated provider whitelist. Leave empty to use all "
                        "providers selected by the pill. E.g. 'arxiv,s2,openalex'."
                    ),
                },
            },
            "required": ["query"],
        },
        execute=_search_papers,
    )


# ---------------------------------------------------------------------------
# download_and_read — download PDF + PyMuPDF extraction
# ---------------------------------------------------------------------------

def download_and_read_tool(agent_name: str) -> Tool:
    """Download a paper's PDF and extract text with PyMuPDF.

    Source-agnostic: resolves the paper via (priority) doi → arxiv_id →
    pdf_url → fuzzy title against session.state['found_papers'].
    Any provider's pdf_url works — we pass it to the download manager
    which falls back to arXiv/DOI/title-search if the primary URL 404s.
    """

    async def _download_and_read(
        session,
        title: str = "",
        arxiv_id: str = "",
        pdf_url: str = "",
        doi: str = "",
        url: str = "",
    ) -> str:
        if not (title or arxiv_id or doi or pdf_url or url):
            return "Error: provide at least one of title/arxiv_id/doi/pdf_url/url."

        await session.send_stream(
            agent_name, f"\nDownloading and reading: {title or doi or arxiv_id}...\n"
        )

        from services.search.models import Paper, PaperRecord
        from services.search.download_manager import DownloadManager
        from services.search.config import SearchConfig

        # Resolve from session.state["found_papers"] by strongest key first.
        # DOI > arxiv_id > title-fuzzy. Accept external args as a fallback
        # for hand-typed queries.
        paper = None
        found = session.state.get("found_papers", [])

        def _norm(s: str) -> str:
            return " ".join((s or "").lower().split())

        def _as_paper(fp: dict, default_title: str = "") -> Paper:
            return Paper(
                paper_id=fp.get("arxiv_id") or fp.get("doi") or fp.get("title", "") or default_title,
                title=fp.get("title", default_title),
                abstract=fp.get("abstract", ""),
                arxiv_id=fp.get("arxiv_id"),
                doi=fp.get("doi"),
                url=fp.get("url") or url,
                pdf_url=fp.get("pdf_url") or pdf_url,
                authors=fp.get("authors", []),
                year=fp.get("year"),
                citation_count=fp.get("citation_count", 0),
                source=fp.get("source", ""),
            )

        if doi and paper is None:
            doi_norm = doi.strip().lower()
            for fp in found:
                if (fp.get("doi") or "").strip().lower() == doi_norm:
                    paper = _as_paper(fp, default_title=title)
                    break

        if arxiv_id and paper is None:
            for fp in found:
                if fp.get("arxiv_id") == arxiv_id:
                    paper = _as_paper(fp, default_title=title)
                    break

        if title and paper is None:
            from difflib import SequenceMatcher

            target = _norm(title)
            best: tuple[float, dict] | None = None
            for fp in found:
                cand = _norm(fp.get("title", ""))
                if not cand:
                    continue
                if cand == target:
                    best = (1.0, fp)
                    break
                score = SequenceMatcher(None, target, cand).ratio()
                if best is None or score > best[0]:
                    best = (score, fp)

            if best and best[0] >= 0.75:
                paper = _as_paper(best[1], default_title=title)

        if paper is None:
            # Nothing in session state — build a bare Paper from args. The
            # DownloadManager still tries pdf_url first, then arXiv/DOI
            # title-search fallbacks.
            paper = Paper(
                paper_id=arxiv_id or doi or title or (pdf_url or url) or "unknown",
                title=title or (doi or arxiv_id or ""),
                arxiv_id=arxiv_id or None,
                doi=doi or None,
                pdf_url=pdf_url or None,
                url=url or None,
            )

        cfg = SearchConfig()
        dm = DownloadManager(cfg)
        loop = asyncio.get_event_loop()

        try:
            record = await loop.run_in_executor(
                None,
                functools.partial(dm.ensure_paper, paper, ""),
            )
        except Exception as e:
            logger.exception("Download failed for %s", title)
            return f"Error downloading paper: {e}"

        if not record.pdf_downloaded:
            return f"Could not download PDF for: {title}"

        # Extract text with PyMuPDF
        pdf_path = Path(dm.base_dir) / record.slug / "paper.pdf"
        if not pdf_path.exists():
            return f"PDF file not found at {pdf_path}"

        try:
            import pymupdf

            doc = pymupdf.open(str(pdf_path))
            pages = []
            for i, page in enumerate(doc):
                text = page.get_text("text").strip()
                if text:
                    pages.append(f"--- PAGE {i + 1} ---\n{text}")
            doc.close()
            full_text = "\n\n".join(pages)
        except Exception as e:
            logger.exception("PyMuPDF extraction failed for %s", title)
            return f"Error reading PDF: {e}"

        if not full_text.strip():
            return f"No text could be extracted from PDF: {title}"

        # Store in session state
        paper_texts = session.state.get("paper_texts", {})
        paper_texts[record.slug] = full_text
        session.state["paper_texts"] = paper_texts

        # Copy metadata to client
        try:
            meta = {
                "title": record.title,
                "slug": record.slug,
                "arxiv_id": record.arxiv_id,
                "authors": record.authors,
                "year": record.year,
                "abstract": record.abstract,
                "pdf_downloaded": True,
            }
            await session.send_action(agent_name, "write_file", {
                "path": f".noteweave/papers/{record.slug}/metadata.json",
                "content": json.dumps(meta, indent=2),
            })
            await session.wait_observation("write_file", timeout=10)
        except Exception:
            pass

        # Copy the PDF itself to the client workspace so the user can open
        # it locally (and so any agent can re-read it later via read_file
        # on .noteweave/papers/<slug>/paper.pdf). We send bytes as base64
        # via the write_file_binary action.
        try:
            import base64
            pdf_bytes = pdf_path.read_bytes()
            await session.send_action(agent_name, "write_file_binary", {
                "path": f".noteweave/papers/{record.slug}/paper.pdf",
                "content": base64.b64encode(pdf_bytes).decode("ascii"),
            })
            await session.wait_observation("write_file_binary", timeout=30)
        except Exception as e:
            logger.warning("Failed to copy PDF to client for %s: %s", record.slug, e)

        # Clean up server-side PDF
        try:
            import shutil
            server_dir = Path(dm.base_dir) / record.slug
            if server_dir.is_dir():
                shutil.rmtree(server_dir, ignore_errors=True)
        except Exception:
            pass

        num_pages = len(pages)
        char_count = len(full_text)
        await session.send_stream(
            agent_name,
            f"  Read {num_pages} pages, {char_count} chars extracted.\n",
        )

        # Return truncated text (observation limit is 8000 chars in base.py)
        preview = full_text[:6000]
        if len(full_text) > 6000:
            preview += f"\n\n... (truncated, {char_count} chars total. Full text stored in session.)"

        return (
            f"Paper: {title}\n"
            f"Pages: {num_pages} | Characters: {char_count}\n"
            f"Slug: {record.slug}\n\n"
            f"{preview}"
        )

    return Tool(
        name="download_and_read",
        description=(
            "Download a paper's PDF and extract its full text with PyMuPDF. "
            "Source-agnostic: works for any provider fusion returns (arXiv, "
            "OpenAlex, bioRxiv, medRxiv, S2, etc.). Pass any of title / doi / "
            "arxiv_id / pdf_url / url from a prior search_papers result "
            "(title supports fuzzy match). Full text is stored in session for deep_analysis."
        ),
        parameters={
            "type": "object",
            "properties": {
                "title": {"type": "string", "description": "Paper title (fuzzy match against session papers)."},
                "doi":      {"type": "string", "description": "DOI (preferred — most unique)."},
                "arxiv_id": {"type": "string", "description": "arXiv ID (e.g. '2401.12345')."},
                "pdf_url":  {"type": "string", "description": "Direct PDF URL (fallback / manual)."},
                "url":      {"type": "string", "description": "Paper landing-page URL (fallback)."},
            },
            "required": [],
        },
        execute=_download_and_read,
    )


# ---------------------------------------------------------------------------
# deep_analysis — E3 two-pass critic
# ---------------------------------------------------------------------------

def deep_analysis_tool(agent_name: str) -> Tool:
    """Run E3 enhanced two-pass critic on paper text, with pill-specific persona."""

    async def _deep_analysis(
        session, title: str = "", domain: str = "auto", text: str = "", pill: str = "",
    ) -> str:
        if not title:
            return "Error: title is required."

        # If no text provided, look up from session state by slug
        if not text:
            from services.search.models import PaperRecord

            slug = PaperRecord.slug_from_title(title)
            paper_texts = session.state.get("paper_texts", {})
            text = paper_texts.get(slug, "")

        if not text:
            return (
                f"Error: No text found for '{title}'. "
                f"Use download_and_read first to get the paper text."
            )

        # Resolve pill → persona (pill arg → session default → general)
        resolved_pill = (pill or "").strip() or session.state.get("current_pill", "") or "general"
        from services.search.fusion.personas import persona_for_pill, persona_name_for_pill
        persona_text = persona_for_pill(resolved_pill)
        persona_name = persona_name_for_pill(resolved_pill)
        await session.send_stream(
            agent_name,
            f"Deep analysis: persona={persona_name} (pill={resolved_pill})\n",
        )

        from services.agents.tools_e3 import run_e3_critic

        # Patch the agent name for streaming (tools_e3 hardcodes "reviewer")
        original_send = session.send_stream

        async def _patched_send(name, msg):
            return await original_send(agent_name, msg)

        session.send_stream = _patched_send
        try:
            review_text = await run_e3_critic(
                session, text=text, domain=domain, title=title,
                persona_override=persona_text,
            )
        finally:
            session.send_stream = original_send

        # Store in session state
        analyses = session.state.get("analyses", {})
        analyses[title] = review_text
        session.state["analyses"] = analyses

        # Copy analysis to client
        from services.search.models import PaperRecord

        slug = PaperRecord.slug_from_title(title)
        try:
            await session.send_action(agent_name, "write_file", {
                "path": f".noteweave/papers/{slug}/analysis.md",
                "content": f"# Analysis: {title}\n\n{review_text}",
            })
            await session.wait_observation("write_file", timeout=10)
        except Exception:
            pass

        return review_text

    return Tool(
        name="deep_analysis",
        description=(
            "Run E3 enhanced two-pass critic on a paper. "
            "If text is empty, uses the text stored by download_and_read. "
            "Uses a pill-specific reviewer persona (biologist for bio pills, "
            "ML reviewer for CS/AI pills, etc.) — skips E3 Pass 1, faster + "
            "more consistent. Returns a structured review."
        ),
        parameters={
            "type": "object",
            "properties": {
                "title": {
                    "type": "string",
                    "description": "Paper title (must match a previously downloaded paper, or provide text).",
                },
                "pill": {
                    "type": "string",
                    "description": (
                        "Research domain pill (e.g. artificial_intelligence, "
                        "molecular_cellular_biology, clinical_medicine, chemistry). "
                        "Determines the reviewer persona. Defaults to the session's "
                        "current_pill set by search_papers."
                    ),
                },
                "domain": {
                    "type": "string",
                    "description": "(Legacy) domain hint, stored in metadata only.",
                },
                "text": {
                    "type": "string",
                    "description": "Paper text to analyze. If empty, uses stored text from download_and_read.",
                },
            },
            "required": ["title"],
        },
        execute=_deep_analysis,
    )


# ---------------------------------------------------------------------------
# write_instructions — generate experimental plan from analyses
# ---------------------------------------------------------------------------

def write_instructions_tool(agent_name: str) -> Tool:
    """Generate an experimental plan (instructions.md) from analyzed papers."""

    async def _write_instructions(session, brief_json: str = "") -> str:
        # Resolve brief
        brief_data = session.state.get("brief", {})
        if not brief_data and brief_json:
            try:
                brief_data = json.loads(brief_json)
            except (json.JSONDecodeError, ValueError):
                pass

        if not brief_data.get("system_description"):
            return (
                "Error: No ResearchBrief found. "
                "Use finalize_brief first or provide brief_json."
            )

        # Gather analyzed papers
        analyses = session.state.get("analyses", {})
        paper_texts = session.state.get("paper_texts", {})
        found_papers = session.state.get("found_papers", [])

        if not analyses:
            return (
                "Error: No analyzed papers found. "
                "Use deep_analysis on at least one paper first."
            )

        await session.send_stream(
            agent_name,
            f"\nGenerating experimental plan from {len(analyses)} analyzed papers...\n",
        )

        # Build paper dicts for recommender
        from services.search.models import ResearchBrief, PaperRecord

        papers_for_rec = []
        for title, analysis_text in analyses.items():
            slug = PaperRecord.slug_from_title(title)
            # Find metadata from found_papers
            meta = {}
            for fp in found_papers:
                if fp.get("title", "").lower() == title.lower():
                    meta = fp
                    break

            papers_for_rec.append({
                "title": title,
                "slug": slug,
                "authors": meta.get("authors", []),
                "year": meta.get("year"),
                "citation_count": meta.get("citation_count", 0),
                "abstract": meta.get("abstract", ""),
                "arxiv_id": meta.get("arxiv_id", ""),
                "url": meta.get("url", ""),
                "analysis_text": analysis_text,
            })

        # Build brief text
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

        brief_text = brief.to_text_block()

        # Call recommender
        try:
            from services.recommender.engine import RecommenderEngine
            from core.llm_provider import LLMProvider

            provider = LLMProvider()
            engine = RecommenderEngine(provider)

            session_id = str(uuid.uuid4())
            loop = asyncio.get_event_loop()
            result = await loop.run_in_executor(
                None,
                functools.partial(
                    engine.recommend,
                    brief_text,
                    papers_for_rec,
                    session_id,
                ),
            )

            instructions_md = result.get("plan_markdown", "")
        except Exception as e:
            logger.exception("Recommender failed, using fallback")
            # Fallback: generate a simpler plan via LLM
            instructions_md = await _fallback_instructions(
                session, brief_text, papers_for_rec, agent_name
            )

        if not instructions_md:
            return "Error: Failed to generate experimental plan."

        session.state["instructions_md"] = instructions_md
        session.state["query_session_id"] = session_id

        # Also populate papers/paper_records for downstream agents
        session.state["papers"] = [
            {
                "title": p["title"],
                "year": p.get("year"),
                "abstract": p.get("abstract", "")[:500],
                "authors": p.get("authors", [])[:3],
            }
            for p in papers_for_rec
        ]
        session.state["paper_records"] = [
            {
                "title": p["title"],
                "slug": p["slug"],
                "analysis_complete": True,
                "analysis_summary": {},
            }
            for p in papers_for_rec
        ]

        # Copy to client
        try:
            await session.send_action(agent_name, "write_file", {
                "path": f".noteweave/recommendations/{session_id}.md",
                "content": instructions_md,
            })
            await session.wait_observation("write_file", timeout=10)
            await session.send_action(agent_name, "write_file", {
                "path": ".noteweave/instructions.md",
                "content": instructions_md,
            })
            await session.wait_observation("write_file", timeout=10)
        except Exception:
            pass

        await session.send_stream(
            agent_name,
            f"  Experimental plan generated ({len(instructions_md)} chars).\n",
        )

        preview = instructions_md[:3000]
        if len(instructions_md) > 3000:
            preview += f"\n\n... (truncated, {len(instructions_md)} chars total)"
        return f"Experimental plan generated.\n\n{preview}"

    return Tool(
        name="write_instructions",
        description=(
            "Generate an experimental plan (instructions.md) from analyzed papers and the research brief. "
            "Requires at least one paper to have been analyzed with deep_analysis and a finalized brief."
        ),
        parameters={
            "type": "object",
            "properties": {
                "brief_json": {
                    "type": "string",
                    "description": "ResearchBrief as JSON string. Optional — uses session state if empty.",
                },
            },
            "required": [],
        },
        execute=_write_instructions,
    )


async def _fallback_instructions(
    session, brief_text: str, papers: list, agent_name: str
) -> str:
    """Fallback: generate instructions via direct LLM call if recommender fails."""
    from utils.llm_utils import llm_response

    await session.send_stream(agent_name, "Using LLM fallback for plan generation...\n")

    paper_summaries = []
    for p in papers:
        analysis = p.get("analysis_text", "")[:2000]
        paper_summaries.append(
            f"### {p['title']} ({p.get('year', '?')})\n{analysis}"
        )

    prompt = f"""Based on this research brief and analyzed papers, generate a detailed experimental plan.

## Research Brief
{brief_text}

## Analyzed Papers
{"".join(paper_summaries)}

Generate a comprehensive experimental plan in Markdown with:
1. Executive Summary
2. Recommended Strategy
3. Dataset & Evaluation Setup
4. Implementation Steps
5. Hyperparameter Reference
6. Risk Analysis
7. Timeline
"""

    plan, _ = await llm_response(
        prompt,
        "You are a research planning expert. Generate actionable experimental plans.",
    )
    return plan
