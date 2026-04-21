"""
services/tools/exploration_tools.py — Granular tools for the Exploration agent.

Tools:
  - search_papers: Single-query search against S2 + arXiv
  - download_and_read: Download PDF + extract text with PyMuPDF
  - deep_analysis: E3 two-pass critic on paper text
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
# search_papers — single query, S2 + arXiv
# ---------------------------------------------------------------------------

def search_papers_tool(agent_name: str) -> Tool:
    """Search Semantic Scholar and/or arXiv with a single query."""

    async def _search_papers(
        session, query: str = "", source: str = "all"
    ) -> str:
        if not query:
            return "Error: query is required."

        # Only annotate source when user explicitly picked one — "all" is the
        # default and shows up as uninteresting noise in the chat stream.
        suffix = f" (source={source})" if source and source != "all" else ""
        await session.send_stream(
            agent_name, f"\nSearching papers: \"{query}\"{suffix}...\n"
        )

        from services.search.s2_client import search as s2_search
        from services.search.arxiv_client import search as arxiv_search
        from services.search.config import FilterConfig

        filters = FilterConfig()
        s2_key = os.environ.get("S2_API_KEY", "")
        results = []

        loop = asyncio.get_event_loop()

        if source in ("all", "s2"):
            try:
                s2_papers = await loop.run_in_executor(
                    None,
                    functools.partial(
                        s2_search, query, s2_key, filters, 10
                    ),
                )
                results.extend(s2_papers)
            except Exception as e:
                logger.warning("S2 search failed: %s", e)

        if source in ("all", "arxiv"):
            try:
                arxiv_papers = await loop.run_in_executor(
                    None,
                    functools.partial(arxiv_search, query, filters, 10),
                )
                results.extend(arxiv_papers)
            except Exception as e:
                logger.warning("arXiv search failed: %s", e)

        # Deduplicate and relevance-filter
        query_tokens = {
            t.lower() for t in query.split()
            if len(t) >= 3 and t.lower() not in {
                "the", "and", "for", "with", "from", "that", "this",
                "are", "was", "were", "been", "being", "have", "has",
                "its", "can", "will", "how", "what", "find", "papers",
                "about", "using", "based", "into", "over", "new",
            }
        }

        def _relevance_score(paper) -> int:
            """Count how many query tokens appear in title + abstract."""
            text = f"{paper.title} {paper.abstract or ''}".lower()
            return sum(1 for t in query_tokens if t in text)

        seen = set()
        unique = []
        for p in results:
            key = p.dedup_key()
            if key not in seen and p.passed_filters:
                # Require at least 1 query keyword in title or abstract
                if query_tokens and _relevance_score(p) == 0:
                    continue
                seen.add(key)
                unique.append(p)

        # Sort by relevance (most keyword matches first)
        unique.sort(key=lambda p: _relevance_score(p), reverse=True)

        # Accumulate in session state
        existing = session.state.get("found_papers", [])
        existing_keys = {fp.get("dedup_key", "") for fp in existing}
        new_papers = []
        for p in unique:
            key = p.dedup_key()
            if key not in existing_keys:
                paper_dict = {
                    "title": p.title,
                    "year": p.year,
                    "abstract": p.abstract[:500] if p.abstract else "",
                    "authors": p.authors[:5],
                    "arxiv_id": p.arxiv_id,
                    "doi": p.doi,
                    "url": p.url,
                    "pdf_url": p.pdf_url,
                    "source": p.source,
                    "citation_count": p.citation_count,
                    "dedup_key": key,
                }
                new_papers.append(paper_dict)
                existing_keys.add(key)

        session.state["found_papers"] = existing + new_papers

        if not unique:
            return f"No papers found for query: \"{query}\""

        lines = [f"Found {len(unique)} papers ({len(new_papers)} new):"]
        for i, p in enumerate(unique[:15], 1):
            year = p.year or "?"
            cites = f", {p.citation_count} cites" if p.citation_count else ""
            arxiv = f", arxiv:{p.arxiv_id}" if p.arxiv_id else ""
            abstract_preview = (p.abstract or "")[:150].replace("\n", " ")
            lines.append(
                f"  {i}. {p.title} ({year}{cites}{arxiv})"
            )
            if abstract_preview:
                lines.append(f"     {abstract_preview}...")

        total = len(session.state["found_papers"])
        lines.append(f"\nTotal papers accumulated: {total}")
        return "\n".join(lines)

    return Tool(
        name="search_papers",
        description=(
            "Search for academic papers with a single query. Call multiple times "
            "with different queries for broader coverage. Sources: S2 (Semantic Scholar), "
            "arXiv, or both."
        ),
        parameters={
            "type": "object",
            "properties": {
                "query": {
                    "type": "string",
                    "description": "Search query string",
                },
                "source": {
                    "type": "string",
                    "description": "Search source: 'all' (default), 's2', or 'arxiv'",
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
    """Download a paper's PDF and extract text with PyMuPDF."""

    async def _download_and_read(
        session,
        title: str = "",
        arxiv_id: str = "",
        pdf_url: str = "",
    ) -> str:
        if not title:
            return "Error: title is required."

        await session.send_stream(
            agent_name, f"\nDownloading and reading: {title}...\n"
        )

        from services.search.models import Paper, PaperRecord
        from services.search.download_manager import DownloadManager
        from services.search.config import SearchConfig

        # Resolve the requested paper from the agent's previous search results.
        # Match order: (1) exact arxiv_id, (2) case-insensitive title equality,
        # (3) fuzzy title ratio >= 0.75. Keeps the happy path cheap but tolerant
        # of minor wording drift when the LLM paraphrases the title.
        paper = None
        found = session.state.get("found_papers", [])

        def _norm(s: str) -> str:
            return " ".join((s or "").lower().split())

        if arxiv_id:
            for fp in found:
                if fp.get("arxiv_id") == arxiv_id:
                    paper = Paper(
                        paper_id=fp.get("arxiv_id") or fp.get("doi") or fp.get("title", ""),
                        title=fp.get("title", title),
                        abstract=fp.get("abstract", ""),
                        arxiv_id=fp.get("arxiv_id"),
                        doi=fp.get("doi"),
                        url=fp.get("url"),
                        pdf_url=fp.get("pdf_url") or pdf_url,
                        authors=fp.get("authors", []),
                        year=fp.get("year"),
                        citation_count=fp.get("citation_count", 0),
                        source=fp.get("source", ""),
                    )
                    break

        if paper is None and title:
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
                fp = best[1]
                paper = Paper(
                    paper_id=fp.get("arxiv_id") or fp.get("doi") or fp.get("title", ""),
                    title=fp.get("title", title),
                    abstract=fp.get("abstract", ""),
                    arxiv_id=fp.get("arxiv_id"),
                    doi=fp.get("doi"),
                    url=fp.get("url"),
                    pdf_url=fp.get("pdf_url") or pdf_url,
                    authors=fp.get("authors", []),
                    year=fp.get("year"),
                    citation_count=fp.get("citation_count", 0),
                    source=fp.get("source", ""),
                )

        if paper is None:
            paper = Paper(
                paper_id=arxiv_id or title,
                title=title,
                arxiv_id=arxiv_id or None,
                pdf_url=pdf_url or None,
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
            "Download a paper's PDF and extract its full text using PyMuPDF. "
            "Pass the title from a prior search_papers result (near-matches are fine — the tool "
            "does fuzzy lookup). Optionally pass arxiv_id or pdf_url. "
            "Returns extracted text (truncated). Full text is stored in session for deep_analysis."
        ),
        parameters={
            "type": "object",
            "properties": {
                "title": {
                    "type": "string",
                    "description": "Paper title, taken from a prior search_papers result.",
                },
                "arxiv_id": {
                    "type": "string",
                    "description": "arXiv ID (e.g. '2401.12345'). Optional.",
                },
                "pdf_url": {
                    "type": "string",
                    "description": "Direct PDF URL. Optional.",
                },
            },
            "required": ["title"],
        },
        execute=_download_and_read,
    )


# ---------------------------------------------------------------------------
# deep_analysis — E3 two-pass critic
# ---------------------------------------------------------------------------

def deep_analysis_tool(agent_name: str) -> Tool:
    """Run E3 enhanced two-pass critic on paper text."""

    async def _deep_analysis(
        session, title: str = "", domain: str = "auto", text: str = ""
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

        from services.agents.tools_e3 import run_e3_critic

        # Patch the agent name for streaming (tools_e3 hardcodes "reviewer")
        original_send = session.send_stream

        async def _patched_send(name, msg):
            return await original_send(agent_name, msg)

        session.send_stream = _patched_send
        try:
            review_text = await run_e3_critic(
                session, text=text, domain=domain, title=title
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
            "Returns a structured 13-section review."
        ),
        parameters={
            "type": "object",
            "properties": {
                "title": {
                    "type": "string",
                    "description": "Paper title (must match a previously downloaded paper, or provide text)",
                },
                "domain": {
                    "type": "string",
                    "description": "Research domain: 'auto', 'nlp', 'cv', 'rl', etc.",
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
