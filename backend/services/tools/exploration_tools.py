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
import re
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
    """Routed paper search.

    Three branches inside fusion_search():
      - Default (no providers, no venue): gemini grounded + native local arXiv
        (BM25 + MiniLM RRF). Race-with-grace: native lands first (~3s), gemini
        gets 10s grace before we ship native alone.
      - venue=... → ES-cached venue filter, falls back to live S2 on miss.
      - providers=... → explicit provider list (s2, openalex, pubmed, ...).
        Honors user intent literally; gemini/native skipped.
    """

    async def _search_papers(
        session,
        query: str = "",
        pill: str = "",
        per_provider: int = 10,
        year_from: int | None = None,
        year_to: int | None = None,
        sort: str = "relevance",
        providers: str = "",
        venue: str = "",
    ) -> str:
        if not query:
            return "Error: query is required."

        # Resolve pill: arg → session default → general
        pill = (pill or "").strip() or session.state.get("current_pill", "") or "general"
        session.state["current_pill"] = pill

        # Resolve providers filter:
        #   1. explicit `providers` arg on this call (LLM passed something) → use it
        #   2. else fall back to scope_brief.providers (set by scoping when the
        #      user said e.g. "arxiv only") → use that
        #   3. else None → fusion uses the pill's full default set
        providers_filter = None
        if providers:
            providers_filter = [p.strip() for p in providers.split(",") if p.strip()]
        else:
            preferred = session.state.get("preferred_providers") or []
            if isinstance(preferred, list) and preferred:
                providers_filter = list(preferred)

        # Resolve venue similarly: explicit arg wins, else session default
        # set by scoping. Empty string = no venue filter.
        venue_arg = venue.strip() or None
        if not venue_arg:
            preferred_venue = session.state.get("preferred_venue")
            if preferred_venue:
                venue_arg = str(preferred_venue).strip() or None

        # No status stream here — the tool-call row the webview renders on
        # `action`/`tool_call` events already shows "Searching papers" with
        # a spinner. Re-streaming the same status as assistant text causes
        # a race with the goofy phrase rotator and double-flashes.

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
                venue=venue_arg,
            )
        except Exception as e:
            logger.exception("fusion_search failed")
            return f"Error: fusion search failed ({e.__class__.__name__}: {e})"

        if not raw:
            # Observation goes back to the LLM (which DOES need the query
            # echoed for context to retry with a different angle), but no
            # pill leak — the model can find the pill in session state if
            # it cares.
            return f"No papers found for query: \"{query}\"."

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

        # Display (cap at 15 for chat readability).
        # NOTE: this string is a *tool observation* the LLM consumes, then the
        # LLM writes its own user-facing summary. We still keep the internal
        # `domain` label (was "pill") and `sources` breakdown technical — they
        # help the LLM contextualize results — but never use raw internal
        # jargon ("Pill", "fusion", "providers") that could leak into the
        # final user-facing reply.
        lines = [f"Found {len(ranked)} papers ({len(new_papers)} new). Research domain: {pill}."]
        by_source: dict[str, int] = {}
        for d in all_current:
            by_source[d.get("source") or "?"] = by_source.get(d.get("source") or "?", 0) + 1
        lines.append("Sources: " + ", ".join(f"{k}={v}" for k, v in sorted(by_source.items())))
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
            "Search academic papers. Default behavior: gemini grounded search "
            "(authoritative web-grounded results) + native local arXiv hybrid "
            "(BM25 + MiniLM vector RRF), merged via Reciprocal Rank Fusion. "
            "Native always returns within ~3s; gemini gets a 10s grace window "
            "after native, then we ship — so paper search is fast even when "
            "gemini is slow or down. "
            "Override the default by setting `venue` (e.g. 'NeurIPS') or "
            "`providers` (e.g. 'arxiv,s2,openalex'). Call multiple times with "
            "different queries for broader coverage. Results accumulate in "
            "session state; use download_and_read to fetch PDFs."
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
                        "Research domain pill. Known keys: general, "
                        "artificial_intelligence, computer_science, data_science, "
                        "molecular_cellular_biology, systems_biology, neuroscience_cognition, "
                        "cancer_oncology, clinical_medicine, mental_health, public_health, "
                        "pharmacology_drug_development, physics, astronomy_astrophysics, "
                        "chemistry, materials_science, mathematics, statistics, "
                        "economics_finance, social_sciences, psychology_behavior. "
                        "Defaults to session current_pill, then 'general'. "
                        "Mainly affects category hints when explicit providers are used."
                    ),
                },
                "per_provider": {
                    "type": "integer",
                    "description": "Max papers per retriever (default 10). Final list is RRF-merged + deduped.",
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
                        "Comma-separated provider whitelist (e.g. 'arxiv,s2,openalex'). "
                        "When set, search uses ONLY those providers — gemini and native "
                        "are skipped. Use this only if the user explicitly named sources. "
                        "Leave empty for the default gemini + native hybrid."
                    ),
                },
                "venue": {
                    "type": "string",
                    "description": (
                        "Conference or journal name when the user wants papers from a "
                        "specific venue (e.g. 'NeurIPS', 'CVPR 2023', 'Nature Medicine'). "
                        "Filters the local enriched ES index by venue, falling back to "
                        "live S2 on cache miss. Defaults to session preferred_venue."
                    ),
                },
            },
            "required": ["query"],
        },
        execute=_search_papers,
        # Paper list is the most useful skim signal in the loop — let it
        # keep up to 4K chars (~1K tokens) so the model sees titles,
        # years, citations, and a 150-char abstract preview for ~15 papers.
        obs_chars=4000,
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

        # Do NOT echo the paper body back into the agent's message history.
        # The full text is already in session.state["paper_texts"][slug] and
        # `deep_analysis` reads it from there. The model doesn't need 6K chars
        # of paper PDF in its context — it just needs to know the download
        # succeeded and which slug to reference next. Keeping the body inline
        # was costing ~1.5K tokens per paper × 5 papers per turn = 7.5K
        # tokens of dead weight in `thorough` mode.
        abstract = (record.abstract or "").strip()
        abstract_preview = (abstract[:400] + "…") if len(abstract) > 400 else abstract
        return (
            f"Downloaded: {record.title}\n"
            f"Slug: {record.slug} | Pages: {num_pages} | Chars: {char_count}\n"
            f"{f'Abstract: {abstract_preview}' if abstract_preview else ''}\n\n"
            f"Full text stored in session under slug `{record.slug}`. "
            f"Call `deep_analysis(title=\"{record.title}\")` (or pass the slug) "
            f"to run the critic — it will load the text from session state."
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
        # Pointer + abstract preview only — full text is in session state.
        obs_chars=1500,
    )


# ---------------------------------------------------------------------------
# deep_analysis — E3 two-pass critic
# ---------------------------------------------------------------------------

async def _run_deep_analysis_for_paper(
    session, agent_name: str, title: str,
    text: str = "", domain: str = "auto", pill: str = "",
    suppress_token_stream: bool = False,
) -> str:
    """Run E3 on a single paper. Emits paper_progress events and writes
    .noteweave/papers/<slug>/analysis.md. Returns the review text.

    Used by both `deep_analysis` (single paper, with token streaming) and
    `deep_analysis_batch` (parallel papers, with `suppress_token_stream=True`
    so multiple streams don't interleave in chat — the loading bars are
    the visual feedback instead).
    """
    if not title:
        return "Error: title is required."

    from services.search.models import PaperRecord

    slug = PaperRecord.slug_from_title(title)

    # Idempotency: if this paper was analyzed earlier in the session, return
    # the cached review instead of re-running E3. The user often follows up
    # with "open / tell me about that analysis" which used to spawn a fresh
    # deep_analysis loop, costing tokens AND wiping the existing tray card.
    cached_analyses = session.state.get("analyses", {}) or {}
    cached = cached_analyses.get(title)
    if cached:
        md_path = f".noteweave/papers/{slug}/analysis.md"
        await session.send_paper_progress(
            slug=slug, title=title, phase="done", percent=100, md_path=md_path,
        )
        return cached

    if not text:
        paper_texts = session.state.get("paper_texts", {})
        text = paper_texts.get(slug, "")

    if not text:
        await session.send_paper_progress(
            slug=slug, title=title, phase="error", percent=0,
        )
        return (
            f"Error: No text found for '{title}'. "
            f"Use download_and_read first to get the paper text."
        )

    resolved_pill = (pill or "").strip() or session.state.get("current_pill", "") or "general"
    from services.search.fusion.personas import persona_for_pill, persona_name_for_pill
    persona_text = persona_for_pill(resolved_pill)
    persona_name = persona_name_for_pill(resolved_pill)

    # Tray UI: announce the paper card.
    await session.send_paper_progress(
        slug=slug, title=title, phase="start", percent=5,
    )

    from services.agents.tools_e3 import run_e3_critic

    # Token streaming uses a paper-scoped `on_chunk` callback so concurrent
    # E3 runs (deep_analysis_batch fires N tasks in parallel) don't share
    # any mutable state. In single-paper mode `on_chunk` forwards each chunk
    # to `session.send_stream` so the user watches the review render live.
    # In batch mode we pass `on_chunk=None`, which drops chunks entirely —
    # N concurrent streams interleaving into one chat box produced mangled
    # markdown (see screenshot bug from 2026-05-01 where two reviews were
    # spliced character-by-character into a corrupt table).
    #
    # Tray paper_progress events fire on a separate ticker so the bar moves
    # whether or not chunks are streamed to chat.
    chunk_count = [0]

    async def _bump_progress():
        chunk_count[0] += 1
        if chunk_count[0] % 20 == 0:
            pct = min(90, 5 + (chunk_count[0] // 20) * 4)
            await session.send_paper_progress(
                slug=slug, title=title, phase="progress", percent=pct,
            )

    if suppress_token_stream:
        # Batch mode: no chat streaming. Chunks still drive the progress
        # bar but never reach `session.send_stream`.
        async def _on_chunk(chunk: str):
            await _bump_progress()
        # Pass None for the run_e3_critic greeting suppression — but we
        # still need the progress callback. Use a wrapper that flags
        # itself via `_silent` so the greeting branch can detect it.
        _on_chunk._silent = True  # type: ignore[attr-defined]
    else:
        # Single-paper mode: forward chunks live to chat.
        async def _on_chunk(chunk: str):
            await _bump_progress()
            await session.send_stream(agent_name, chunk)

    review_text = await run_e3_critic(
        session, text=text, domain=domain, title=title,
        persona_override=persona_text,
        on_chunk=_on_chunk,
    )

    analyses = session.state.get("analyses", {})
    analyses[title] = review_text
    session.state["analyses"] = analyses

    md_path = f".noteweave/papers/{slug}/analysis.md"
    try:
        await session.send_action(agent_name, "write_file", {
            "path": md_path,
            "content": f"# Analysis: {title}\n\n{review_text}",
        })
        await session.wait_observation("write_file", timeout=10)
    except Exception:
        pass

    await session.send_paper_progress(
        slug=slug, title=title, phase="done", percent=100, md_path=md_path,
    )

    return review_text


def deep_analysis_tool(agent_name: str) -> Tool:
    """Run E3 enhanced two-pass critic on paper text, with pill-specific persona."""

    async def _deep_analysis(
        session, title: str = "", domain: str = "auto", text: str = "", pill: str = "",
    ) -> str:
        review_text = await _run_deep_analysis_for_paper(
            session, agent_name,
            title=title, text=text, domain=domain, pill=pill,
            suppress_token_stream=False,
        )
        # If the helper short-circuited with an "Error: …" string, propagate
        # it verbatim — the LLM needs to see why and adjust.
        if review_text.startswith("Error:"):
            return review_text

        # The review was already streamed live to the user (chat panel) and
        # written to .noteweave/papers/<slug>/analysis.md. We do NOT need to
        # echo all 5-15K chars back into the agent's message history — by
        # the time the LLM iterates again, it's looking at this observation,
        # not re-reading the analysis. Return a compact pointer instead.
        from services.search.models import PaperRecord
        slug = PaperRecord.slug_from_title(title)
        head = (review_text or "").strip()[:600]
        if len(review_text) > 600:
            head = head.rstrip() + "…"
        return (
            f"Deep analysis complete: {title}\n"
            f"Review: {len(review_text)} chars, written to "
            f".noteweave/papers/{slug}/analysis.md and stored in session.\n\n"
            f"--- excerpt (first 600 chars) ---\n{head}"
        )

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
        # Pointer + 600-char excerpt — full review is on disk + in session state.
        obs_chars=1500,
    )


# ---------------------------------------------------------------------------
# deep_analysis_batch — run E3 on multiple papers in parallel
# ---------------------------------------------------------------------------

def deep_analysis_batch_tool(agent_name: str) -> Tool:
    """Run E3 on N papers concurrently. Tray UI shows progress per paper."""

    async def _deep_analysis_batch(
        session, titles: list | None = None, pill: str = "", domain: str = "auto",
    ) -> str:
        if not titles:
            return "Error: titles is required (list of paper titles)."
        if not isinstance(titles, list):
            return "Error: titles must be a list of strings."

        # Dedup while preserving order.
        seen: set[str] = set()
        unique_titles: list[str] = []
        for t in titles:
            tt = str(t).strip()
            if tt and tt not in seen:
                seen.add(tt)
                unique_titles.append(tt)

        if not unique_titles:
            return "Error: titles list is empty after cleanup."

        await session.send_stream(
            agent_name,
            f"\nStarting deep analysis on {len(unique_titles)} papers in parallel...\n",
        )

        # Fire all papers concurrently. Each task emits paper_progress events
        # (start/progress/done) which the tray UI renders as a loading bar.
        # Token streams are suppressed in batch mode — N interleaving streams
        # in one chat box would be unreadable; tray bars are the visual.
        tasks = [
            asyncio.create_task(
                _run_deep_analysis_for_paper(
                    session, agent_name, title=t,
                    pill=pill, domain=domain,
                    suppress_token_stream=True,
                ),
                name=f"e3:{t[:40]}",
            )
            for t in unique_titles
        ]

        # return_exceptions=True so one failed paper doesn't kill the others.
        results = await asyncio.gather(*tasks, return_exceptions=True)

        ok_titles: list[str] = []
        failed: list[tuple[str, str]] = []
        for title, result in zip(unique_titles, results):
            if isinstance(result, Exception):
                failed.append((title, str(result)))
            elif isinstance(result, str) and result.startswith("Error:"):
                failed.append((title, result))
            else:
                ok_titles.append(title)

        # Compose a terse summary observation. Per-paper details are in the
        # written .md files — agent shouldn't echo them; user sees the tray.
        lines = [f"Deep analysis complete on {len(ok_titles)}/{len(unique_titles)} paper(s)."]
        for t in ok_titles:
            from services.search.models import PaperRecord
            slug = PaperRecord.slug_from_title(t)
            lines.append(f"  - {t} -> .noteweave/papers/{slug}/analysis.md")
        if failed:
            lines.append(f"\nFailed: {len(failed)}")
            for t, err in failed:
                lines.append(f"  - {t}: {err[:160]}")

        return "\n".join(lines)

    return Tool(
        name="deep_analysis_batch",
        description=(
            "Run E3 deep analysis on MULTIPLE papers concurrently. Use this "
            "instead of calling deep_analysis N times in a row when you have "
            "2+ papers to analyze — it runs them in parallel (much faster) "
            "and renders a per-paper loading tray in the UI. The user sees "
            "progress bars they can click to open each paper's analysis.md "
            "when done. Per-paper text must already be in session state via "
            "prior download_and_read calls. Returns a one-line summary; the "
            "actual reviews are written to .noteweave/papers/<slug>/analysis.md."
        ),
        parameters={
            "type": "object",
            "properties": {
                "titles": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": (
                        "List of paper titles to analyze. Each must match a "
                        "paper previously downloaded via download_and_read."
                    ),
                },
                "pill": {
                    "type": "string",
                    "description": (
                        "Research domain pill — sets the reviewer persona "
                        "(same value for all papers in the batch). Defaults "
                        "to session's current_pill."
                    ),
                },
                "domain": {
                    "type": "string",
                    "description": "(Legacy) domain hint, stored in metadata only.",
                },
            },
            "required": ["titles"],
        },
        execute=_deep_analysis_batch,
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
            from services.llm.client import LLM
            from services.llm.config import load_config as _load_app_config

            app_config = _load_app_config()
            rec_llm_cfg = app_config.recommendation.llm
            from core.byok_context import pick_infra_model as _pim
            llm = LLM(
                model=_pim(rec_llm_cfg.model),
                temperature=rec_llm_cfg.temperature,
                max_tokens=rec_llm_cfg.max_tokens,
            )
            engine = RecommenderEngine(llm)

            session_id = str(uuid.uuid4())
            loop = asyncio.get_event_loop()
            # Carry ContextVars (Portkey trace_id, BYOK keys) across the
            # threadpool — the recommender makes multiple LLM calls and
            # we want them grouped under the chat's trace.
            import contextvars
            _ctx = contextvars.copy_context()
            result = await loop.run_in_executor(
                None,
                lambda: _ctx.run(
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
            preview += (
                f"\n\n... [PREVIEW ONLY — first 3000 of {len(instructions_md)} chars. "
                f"The COMPLETE plan is already saved to .noteweave/instructions.md "
                f"and the user can open it directly. Do NOT paste this preview to the user "
                f"as the final plan; tell them the file is ready.]"
            )
        return f"Experimental plan generated and saved to .noteweave/instructions.md ({len(instructions_md)} chars).\n\n{preview}"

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
    from services.llm.client import LLM
    from utils.llm_utils import GENERAL_MODEL
    from core.byok_context import pick_infra_model

    await session.send_stream(agent_name, "Drafting an experimental plan...\n")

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

    plan = await LLM(pick_infra_model(GENERAL_MODEL)).complete(
        system="You are a research planning expert. Generate actionable experimental plans.",
        user=prompt,
        label="exploration.fallback_instructions",
    )
    return plan


# ---------------------------------------------------------------------------
# search_papers_v2 — paperclip (gxl.ai) + Tavily venue fallback
# ---------------------------------------------------------------------------
#
# v2 routes the natural-language query through an LLM router that emits
# parallel plans against paperclip (~11M biomed+arXiv papers, hybrid BM25+
# vector search, native author/DOI/title/journal lookups). Because paperclip
# doesn't index CS/AI conference venues (NeurIPS / ACL / ICML / etc.) by
# name, the router emits a parallel "web" plan that is routed through
# Tavily, and the two result streams are merged and presented as one list.
#
# This tool returns papers normalized to the SAME shape as `search_papers`
# (the v1 fusion tool) so downstream consumers — download_and_read,
# deep_analysis, write_instructions, the webview restore — keep working.
#
# Title / authors / venue / year are GUARANTEED to be populated when the
# upstream service returned them (paperclip always supplies all four; web
# results carry title + venue + URL but year may be heuristic and authors
# may be empty — flagged in the abstract so the agent doesn't pretend).


# Year-extraction regex for web results: prefer 4-digit years in title or
# the first 300 chars of content; fall back to None.
_YEAR_IN_TEXT = re.compile(r"\b(19[7-9]\d|20[0-4]\d)\b")


def _year_from_web_result(r: dict) -> int | None:
    pub = r.get("published_date") or ""
    if isinstance(pub, str):
        m = _YEAR_IN_TEXT.search(pub)
        if m:
            return int(m.group(1))
    for field in ("title", "content"):
        text = r.get(field) or ""
        if isinstance(text, str):
            m = _YEAR_IN_TEXT.search(text[:300])
            if m:
                return int(m.group(1))
    return None


def _venue_from_url(url: str) -> str | None:
    """Best-effort venue label from a Tavily result URL — distinguishes
    arxiv.org / neurips.cc / aclanthology.org / openreview.net / etc."""
    if not isinstance(url, str):
        return None
    u = url.lower()
    for needle, label in (
        ("neurips.cc", "NeurIPS"),
        ("papers.neurips.cc", "NeurIPS"),
        ("nips.cc", "NeurIPS"),
        ("aclanthology.org", "ACL Anthology"),
        ("openreview.net", "OpenReview"),
        ("icml.cc", "ICML"),
        ("iclr.cc", "ICLR"),
        ("aaai.org", "AAAI"),
        ("ijcai.org", "IJCAI"),
        ("cvpr.thecvf.com", "CVPR"),
        ("eccv.ecva.net", "ECCV"),
        ("iccv.thecvf.com", "ICCV"),
        ("usenix.org", "USENIX"),
        ("siggraph.org", "SIGGRAPH"),
        ("arxiv.org", "arXiv preprint"),
        ("biorxiv.org", "bioRxiv preprint"),
        ("medrxiv.org", "medRxiv preprint"),
        ("nature.com", "Nature"),
        ("science.org", "Science"),
        ("cell.com", "Cell"),
        ("pubmed.ncbi.nlm.nih.gov", "PubMed"),
        ("ncbi.nlm.nih.gov/pmc", "PMC"),
    ):
        if needle in u:
            return label
    # Generic domain extraction as a last resort
    try:
        from urllib.parse import urlparse
        host = urlparse(url).hostname or ""
        return host.replace("www.", "") or None
    except Exception:
        return None


def _arxiv_id_from_url(url: str) -> str | None:
    """Pull '2401.12345' out of an arxiv.org URL, if present."""
    if not isinstance(url, str):
        return None
    m = re.search(r"arxiv\.org/(?:abs|pdf)/([\d.]+v?\d*)", url)
    if m:
        return m.group(1).rstrip("v0123456789").rstrip(".") if m.group(1).count(".") > 1 else m.group(1)
    return None


def _doi_from_text(text: str) -> str | None:
    if not isinstance(text, str):
        return None
    m = re.search(r"10\.\d{4,9}/[^\s\"',]+", text)
    return m.group(0) if m else None


def _paperclip_to_found_dict(p: dict, web_hint: bool = False) -> dict:
    """Normalize a paperclip Paper dict to the session.state['found_papers']
    shape. The session shape uses `year` (not `publication_year`) and
    `authors` as a list of strings — paperclip already gives us both."""
    authors = p.get("authors") or []
    if isinstance(authors, list):
        author_names = [a for a in authors if isinstance(a, str) and a.strip()]
    else:
        author_names = []
    abstract = (p.get("abstract") or "")[:800]
    if web_hint and not author_names:
        abstract = f"{abstract}\n\n(Source: web; authors may be incomplete.)" if abstract else "(Source: web; abstract and authors unavailable.)"
    return {
        "title": p.get("title", "") or "",
        "year": p.get("year"),
        "abstract": abstract,
        "authors": author_names[:10],
        "venue": p.get("venue"),
        "arxiv_id": p.get("arxiv_id"),
        "doi": p.get("doi"),
        "url": p.get("url"),
        "pdf_url": p.get("pdf_url"),
        # `source` is user-visible (UI, prompts) and intentionally never
        # says "paperclip". paperclip_client supplies a clean source label
        # (arxiv / pmc / biorxiv / medrxiv / openalex). Keep paperclip_source
        # for internal diagnostics only.
        "source": p.get("source") or "preprint",
        "paperclip_source": p.get("paperclip_source"),
        "document_id": p.get("document_id"),
        "citation_count": p.get("citation_count") or 0,
        "category": None,
        "dedup_key": _dedup_key_for(p),
    }


def _pdf_url_from_web_url(url: str) -> str | None:
    """Heuristically derive a downloadable PDF URL from a venue landing page.
    Returns None if we can't reliably guess one — download_and_read will
    fall back to title-based arXiv search in that case."""
    if not isinstance(url, str) or not url:
        return None
    u = url
    low = u.lower()
    if low.endswith(".pdf"):
        return u
    # arXiv abs page → pdf page
    m = re.match(r"^(https?://arxiv\.org)/abs/([^?#]+)", u, re.IGNORECASE)
    if m:
        return f"{m.group(1)}/pdf/{m.group(2)}.pdf"
    # ACL Anthology — e.g. https://aclanthology.org/2024.acl-long.123/ → /2024.acl-long.123.pdf
    m = re.match(r"^(https?://aclanthology\.org/[^?#]+?)/?$", u, re.IGNORECASE)
    if m and not m.group(1).endswith(".pdf"):
        return m.group(1) + ".pdf"
    # OpenReview — /forum?id=XYZ → /pdf?id=XYZ
    m = re.match(r"^(https?://openreview\.net)/forum\?id=([^&#]+)", u, re.IGNORECASE)
    if m:
        return f"{m.group(1)}/pdf?id={m.group(2)}"
    # papers.neurips.cc hash URLs are already .pdf; PMC handled separately.
    return None


def _web_result_to_found_dict(r: dict) -> dict:
    """Normalize a Tavily web result to a Paper dict. Title comes from
    Tavily; venue is derived from the URL; year is regex-extracted; authors
    are usually absent. We try to construct a `pdf_url` so the agent can
    pass the result straight to download_and_read."""
    title = (r.get("title") or "").strip()
    url = r.get("url") or ""
    content = r.get("content") or ""
    arxiv_id = _arxiv_id_from_url(url)
    doi = _doi_from_text(url) or _doi_from_text(content)
    venue = _venue_from_url(url) or "web"
    year = _year_from_web_result(r)
    pdf_url = _pdf_url_from_web_url(url)
    abstract = content[:800]
    if abstract:
        abstract = f"{abstract}\n\n(Source: web; authors unavailable.)"
    else:
        abstract = "(Source: web; abstract and authors unavailable.)"
    paper = {
        "title": title,
        "year": year,
        "venue": venue,
        "doi": doi,
        "arxiv_id": arxiv_id,
        "url": url,
        "pdf_url": pdf_url,
        # User-visible source. "web" makes downstream UI show a generic
        # globe icon; if we found an arXiv/PMC URL inside the web result,
        # surface that instead so the source matches the actual repository.
        "source": "arxiv" if arxiv_id else ("pmc" if (isinstance(url, str) and "/pmc/" in url.lower()) else "web"),
        "authors": [],
        "abstract": "",
        "citation_count": 0,
        "score": r.get("score"),
    }
    paper["abstract"] = abstract
    paper["dedup_key"] = _dedup_key_for(paper)
    return paper


def search_papers_v2_tool(agent_name: str) -> Tool:
    """Paperclip-backed paper search with a Tavily venue fallback.

    Routes the user's query through an LLM router that emits parallel plans:
      - paperclip search (hybrid BM25 + vector) with optional filters
      - paperclip lookup (DOI / PMID / arxiv id / author / title / journal)
      - Tavily web search (only when the query mentions a CS/AI conference
        like NeurIPS / ACL / ICML / etc. — paperclip can't filter on those)

    All plans run concurrently. Results are normalized to the same Paper
    shape as v1 (`title`, `authors`, `year`, `venue`, `doi`, `arxiv_id`,
    `url`, `pdf_url`, `abstract`, `dedup_key`) and accumulated into
    `session.state['found_papers']` so existing tools — download_and_read,
    deep_analysis, write_instructions — work unchanged.
    """

    async def _search_papers_v2(
        session,
        query: str = "",
        pill: str = "",
        limit: int = 15,
    ) -> str:
        if not query:
            return "Error: query is required."

        # Pill is informational only — paperclip doesn't take a pill arg,
        # but we still want to track it on the session for downstream tools.
        pill = (pill or "").strip() or session.state.get("current_pill", "") or "general"
        session.state["current_pill"] = pill

        # No status stream — the tool-call row already shows "Searching
        # papers" with a spinner. (Backend routing details which provider
        # serves the request stay internal anyway.)

        from services.search.paperclip_router import plan_query, split_plans
        from services.search import paperclip_client
        from services.search.config import load_config as _load_search_cfg
        from services.search.models import ResearchBrief
        from services.search.query_generator import generate_queries
        from services.tools.web import _tavily_general

        # 1a. MECE expansion: turn the raw user query into up to 8 typed
        # sub-queries (method / dataset / metric / contrarian / etc.) using
        # the research-strategy prompt at
        # services.agents.prompts.search.query_generator. Each sub-query
        # then goes through paperclip_router separately, dramatically
        # widening coverage compared to a single-shot plan_query call.
        #
        # Wrap the freeform user query in a thin ResearchBrief — the
        # query_generator just reads system_description for ideation, so
        # the other fields can stay "unspecified". On failure, fall back
        # to the raw query so search still works.
        brief = ResearchBrief(
            system_description=query,
            primary_metric="unspecified",
            current_value=0.0,
            target_value=0.0,
            dataset="unspecified",
            tried_so_far="unspecified",
            prior_results="unspecified",
            hardware="unspecified",
            timeline_days=0,
            failure_condition="unspecified",
        )
        try:
            search_cfg = _load_search_cfg()
            loop = asyncio.get_event_loop()
            # Capture the worker's ContextVar state BEFORE crossing the
            # threadpool boundary. asyncio's run_in_executor doesn't carry
            # context across; without this snapshot the executor thread
            # sees empty ContextVars and Portkey would mint a fresh
            # trace_id per generate_queries call (separating the MECE
            # expansion trace from the rest of the chat session).
            import contextvars
            _ctx = contextvars.copy_context()
            mece_queries = await loop.run_in_executor(
                None,
                lambda: _ctx.run(generate_queries, brief, search_cfg),
            )
            expanded = [q.text for q in mece_queries if q.text.strip()]
            if not expanded:
                expanded = [query]
        except Exception as e:
            logger.warning(
                "[search_papers_v2] query_generator failed (%s); falling back to raw query",
                e,
            )
            expanded = [query]

        # 1b. Route each expanded query through paperclip_router and
        # fan out all plans concurrently. paperclip_router itself emits
        # up to 3 plans per query, so 8 expanded queries × 3 plans = up
        # to 24 parallel search/lookup/web ops in the worst case.
        try:
            router_outputs = await asyncio.gather(
                *[plan_query(q) for q in expanded],
                return_exceptions=True,
            )
        except Exception as e:
            logger.exception("paperclip router fan-out failed")
            return f"Error: paperclip router failed ({e.__class__.__name__}: {e})"

        plans: list[dict] = []
        rationales: list[str] = []
        for q, out in zip(expanded, router_outputs):
            if isinstance(out, Exception):
                logger.warning("[search_papers_v2] plan_query(%r) failed: %s", q, out)
                continue
            sub_plans, sub_rationale = out
            plans.extend(sub_plans)
            if sub_rationale:
                rationales.append(f"[{q[:60]}] {sub_rationale}")
        rationale = " | ".join(rationales)
        paperclip_plans, web_plans = split_plans(plans)
        logger.info(
            "[search_papers_v2] q=%r expanded=%d paperclip_plans=%d web_plans=%d",
            query, len(expanded), len(paperclip_plans), len(web_plans),
        )

        # Honor caller-supplied limit on each plan
        for pl in paperclip_plans:
            if pl.get("op") == "search":
                pl.setdefault("limit", int(limit))

        # 2. Fan out paperclip + web in parallel
        async def _run_web_plans() -> list[dict]:
            if not web_plans:
                return []
            loop = asyncio.get_event_loop()
            all_hits: list[dict] = []
            seen_urls: set[str] = set()
            sub_results = await asyncio.gather(*[
                loop.run_in_executor(
                    None,
                    functools.partial(
                        _tavily_general,
                        pl.get("query") or "",
                        int(pl.get("limit", 8)),
                    ),
                )
                for pl in web_plans
            ], return_exceptions=True)
            for sub in sub_results:
                if isinstance(sub, Exception):
                    logger.warning("web plan failed: %s", sub)
                    continue
                for r in (sub or []):
                    url = (r.get("url") or "").strip()
                    if not url or url in seen_urls:
                        continue
                    seen_urls.add(url)
                    all_hits.append(r)
            return all_hits

        try:
            paperclip_papers, web_hits = await asyncio.gather(
                paperclip_client.fanout(paperclip_plans),
                _run_web_plans(),
            )
        except Exception as e:
            logger.exception("search_papers_v2 fan-out failed")
            return f"Error: search_papers_v2 failed ({e.__class__.__name__}: {e})"

        pc_dicts = [_paperclip_to_found_dict(p) for p in paperclip_papers]
        web_dicts = [_web_result_to_found_dict(r) for r in web_hits if (r.get("title") or "").strip()]

        # 3. Dedup across the two streams using dedup_key
        merged: list[dict] = []
        seen: set[str] = set()
        # paperclip first (richer metadata), then web
        for d in pc_dicts + web_dicts:
            k = d.get("dedup_key") or ""
            if not k or k in seen:
                continue
            seen.add(k)
            merged.append(d)

        # 3b. LLM rerank. Paperclip's RRF math rewards papers that match
        # MULTIPLE sub-queries — which penalizes precision papers that
        # only one sub-query angle surfaces. The LLM rerank applies a
        # semantic-fit pass over the top 40 RRF-merged candidates so that
        # a paper titled e.g. "Real-Time Detection of X" beats a generic
        # survey of X that scored higher in RRF only because three
        # paraphrase queries all picked it up.
        if len(merged) >= 3:
            try:
                from services.search.fusion.rerank import rerank_papers
                # rerank reads `publication_year` from the schema; our
                # found_dict shape uses `year`. Adapt in place for the
                # rerank call (does not mutate the persistence layer).
                rerank_in: list[dict] = []
                for d in merged:
                    view = dict(d)
                    view.setdefault("publication_year", d.get("year"))
                    rerank_in.append(view)
                ranked = await rerank_papers(query, rerank_in, pill=pill)
                # rerank returns the same dicts (with publication_year
                # added). Strip that extra key before persisting so
                # found_papers stays clean.
                merged = []
                for d in ranked:
                    d.pop("publication_year", None)
                    merged.append(d)
            except Exception as e:
                logger.warning("[search_papers_v2] rerank failed (%s); keeping RRF order", e)

        if not merged:
            err = paperclip_client.last_error()
            if err and err.kind == "rate_limit":
                return "Rate-limited by paperclip; retry shortly."
            if err and err.kind == "auth":
                return "paperclip auth failed — admin needs to refresh credentials."
            return f"No papers found for query: \"{query}\"."

        # 4. Accumulate into session.state['found_papers']
        existing = session.state.get("found_papers", [])
        existing_keys = {fp.get("dedup_key", "") for fp in existing}
        new_papers = [d for d in merged if d["dedup_key"] not in existing_keys]
        session.state["found_papers"] = existing + new_papers

        # 5. Render observation
        lines = [
            f"Found {len(merged)} papers via paperclip "
            f"(paperclip={len(pc_dicts)}, web={len(web_dicts)}, new={len(new_papers)}). "
            f"Plan: {rationale[:120]}"
        ]
        by_venue: dict[str, int] = {}
        for d in merged:
            v = d.get("venue") or "?"
            by_venue[v] = by_venue.get(v, 0) + 1
        # Show top 6 venues
        top_venues = sorted(by_venue.items(), key=lambda kv: -kv[1])[:6]
        lines.append("Venues: " + ", ".join(f"{k}={v}" for k, v in top_venues))
        lines.append("")
        for i, d in enumerate(merged[:15], 1):
            year = d.get("year") or "?"
            venue = d.get("venue") or "?"
            aid = f", arxiv:{d['arxiv_id']}" if d.get("arxiv_id") else ""
            doi = f", doi:{d['doi']}" if d.get("doi") and not aid else ""
            authors_blurb = ""
            if d.get("authors"):
                first = d["authors"][0]
                more = f" et al." if len(d["authors"]) > 1 else ""
                authors_blurb = f" — {first}{more}"
            abstract_preview = (d.get("abstract") or "")[:150].replace("\n", " ")
            lines.append(f"**{i}.** [{venue}] {d.get('title', '')} ({year}{aid}{doi}){authors_blurb}")
            if abstract_preview:
                lines.append(f"    {abstract_preview}...")

        total = len(session.state["found_papers"])
        lines.append(f"\nTotal papers accumulated: {total}")
        return "\n".join(lines)

    return Tool(
        name="search_papers_v2",
        description=(
            "Search academic papers via paperclip (gxl.ai) — a hybrid BM25+vector "
            "engine over ~11M biomedical + arXiv full-text papers and ~150M OpenAlex "
            "abstracts. An LLM router parses the user's query and fans out parallel "
            "calls: paperclip search (with optional filters: source, author, journal, "
            "year, since/recent, sort, ranking, metadata-only), paperclip metadata "
            "lookup (DOI / PMID / arxiv / author / title / journal), and — when the "
            "user names a CS/AI conference like NeurIPS / ACL / ICML / ICLR / CVPR / "
            "EMNLP / AAAI / KDD — a Tavily web search (because paperclip does not "
            "index those venues by name). Results are merged, deduped, and returned "
            "with title / authors / year / venue guaranteed when the source supplied "
            "them. Accumulates into session.state['found_papers']; downstream tools "
            "(download_and_read, deep_analysis) work unchanged. Call multiple times "
            "with different angles for broader coverage."
        ),
        parameters={
            "type": "object",
            "properties": {
                "query": {
                    "type": "string",
                    "description": (
                        "Natural-language research query. The router infers intent "
                        "and emits the right paperclip/web mix. Include the venue "
                        "name (e.g. 'in NeurIPS 2024') when the user wants venue "
                        "filtering — the router will route to Tavily for CS venues."
                    ),
                },
                "pill": {
                    "type": "string",
                    "description": (
                        "Research domain pill (informational only; tracked on the "
                        "session). Defaults to session current_pill or 'general'."
                    ),
                },
                "limit": {
                    "type": "integer",
                    "description": (
                        "Max papers per paperclip plan (default 15). Total merged "
                        "result can exceed this if multiple plans run."
                    ),
                },
            },
            "required": ["query"],
        },
        execute=_search_papers_v2,
        obs_chars=4000,
    )
