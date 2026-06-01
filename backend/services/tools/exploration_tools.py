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
# Title resolution helper — used by download_and_read so the UI never
# shows a bare arxiv_id ("Downloading and reading: 2406.07822...") when
# the title can be resolved.
#
# found_papers in session.state is per-pipeline-turn, so cross-turn ID
# references (model reads .noteweave/papers_found.md from a previous
# turn, then downloads by arxiv_id) always missed the in-memory lookup.
# Fall back to the local Elasticsearch `arxiv_papers` index — same one
# search_papers_v2 enriches against — which holds title metadata for
# all arXiv papers the local index has ingested.
# ---------------------------------------------------------------------------

def _lookup_title_in_es(arxiv_id: str) -> str:
    """Resolve an arxiv_id → paper title via the local ES `arxiv_papers`
    index. Returns "" on miss or any failure (ES down, package missing,
    index empty). Cheap (single _get by _id)."""
    aid = (arxiv_id or "").strip()
    if not aid:
        return ""
    try:
        from services.search.fusion.providers.arxiv import _get_client
        client = _get_client()
        if not client:
            return ""
        # Try the raw id first, then the versionless form (2406.07822v1 → 2406.07822).
        candidates = [aid]
        if "v" in aid:
            candidates.append(aid.split("v", 1)[0])
        for cand in candidates:
            try:
                doc = client.get(index="arxiv_papers", id=cand, source_includes=["title"])
                title = (doc.get("_source") or {}).get("title") or ""
                title = " ".join(title.split())  # collapse whitespace
                if title:
                    return title
            except Exception:
                continue
    except Exception as e:  # noqa: BLE001
        logger.debug("ES title lookup failed for %s: %s", aid, e)
    return ""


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
# OA PDF discovery — Europe PMC + Unpaywall fallbacks
# ---------------------------------------------------------------------------

# Polite contact for Unpaywall (their TOS requires an email). Used for OA
# PDF lookup only — never sent to any LLM provider.
_UNPAYWALL_EMAIL = os.environ.get("UNPAYWALL_EMAIL", "team@noteweave.io")

# Tight timeout per OA lookup. Both APIs are usually <1s; we cap at 3s so
# the user doesn't pay for a slow-responding mirror when paperclip's
# canonical URL would have worked.
_OA_LOOKUP_TIMEOUT_S = 3.0


async def _discover_oa_pdf_urls(doi: str) -> list[str]:
    """Query Europe PMC + Unpaywall in parallel for OA PDF URLs.

    Used as a fallback when paperclip's canonical pdf_url 403s (e.g. the
    bioRxiv Cloudflare challenge or PMC's proof-of-work gate). Many DOIs
    have copies on hosts that don't bot-wall — Europe PMC's open archive
    when `inEPMC=Y, hasPDF=Y`, or alt mirrors that Unpaywall has indexed.

    Returns a list of additional candidate PDF URLs (may be empty). Order
    matters: caller appends to its existing candidate list, so OA URLs
    are tried AFTER paperclip's primary URL. Never raises.
    """
    if not doi:
        return []
    doi = doi.strip()
    if not doi:
        return []

    import httpx
    found: list[str] = []
    seen: set[str] = set()
    def _add(u: str | None) -> None:
        if u and u not in seen:
            seen.add(u)
            found.append(u)

    async def _europepmc() -> None:
        try:
            url = (
                "https://www.ebi.ac.uk/europepmc/webservices/rest/search"
                f"?query=DOI:{doi}&format=json&resultType=core"
            )
            async with httpx.AsyncClient(timeout=_OA_LOOKUP_TIMEOUT_S) as c:
                resp = await c.get(url)
            if resp.status_code != 200:
                return
            data = resp.json() or {}
            results = (data.get("resultList") or {}).get("result") or []
            if not results:
                return
            p = results[0]
            pmcid = (p.get("pmcid") or "").strip()
            in_epmc = (p.get("inEPMC") or "").upper() == "Y"
            has_pdf = (p.get("hasPDF") or "").upper() == "Y"
            # EPMC hosts PMC-mirror'd PDFs at this endpoint when both flags are Y.
            # The `?pdf=render` URL serves the open-access PDF directly without
            # NIH's proof-of-work gate.
            if pmcid and in_epmc and has_pdf:
                _add(f"https://europepmc.org/articles/{pmcid}?pdf=render")
            # fullTextUrlList sometimes carries a direct PDF
            for fu in (p.get("fullTextUrlList") or {}).get("fullTextUrl", []):
                if (fu.get("documentStyle") or "").lower() == "pdf":
                    _add(fu.get("url"))
            logger.info(
                "[oa_discovery] europepmc doi=%s pmcid=%s inEPMC=%s hasPDF=%s urls_added=%d",
                doi, pmcid or "-", in_epmc, has_pdf, len(found),
            )
        except Exception as e:
            logger.warning("[oa_discovery] europepmc lookup failed for %s: %s", doi, e)

    async def _unpaywall() -> None:
        try:
            url = f"https://api.unpaywall.org/v2/{doi}?email={_UNPAYWALL_EMAIL}"
            async with httpx.AsyncClient(timeout=_OA_LOOKUP_TIMEOUT_S) as c:
                resp = await c.get(url)
            if resp.status_code != 200:
                return
            data = resp.json() or {}
            if not data.get("is_oa"):
                return
            n_before = len(found)
            for loc in (data.get("oa_locations") or []):
                _add((loc.get("url_for_pdf") or "").strip() or None)
            # `best_oa_location` is usually already in oa_locations, but
            # add it last as belt-and-suspenders.
            best = data.get("best_oa_location") or {}
            _add((best.get("url_for_pdf") or "").strip() or None)
            logger.info(
                "[oa_discovery] unpaywall doi=%s is_oa=Y locations=%d urls_added=%d",
                doi, len(data.get("oa_locations") or []), len(found) - n_before,
            )
        except Exception as e:
            logger.warning("[oa_discovery] unpaywall lookup failed for %s: %s", doi, e)

    await asyncio.gather(_europepmc(), _unpaywall(), return_exceptions=True)
    return found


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

        # Resolve the human-readable title BEFORE streaming the status so the
        # UI never shows "Downloading and reading: 2401.12345…" when we can
        # find the real title. Resolution order:
        #   1. title arg if the model passed one
        #   2. session.state["found_papers"] keyed by arxiv_id / doi
        #   3. local Elasticsearch `arxiv_papers` index (covers papers from
        #      previous sessions that the model picked off
        #      `.noteweave/papers_found.md` — found_papers is per-pipeline-turn,
        #      so cross-turn ID-only refs always missed before)
        # Last resort: show "arxiv:<id>" / "doi:<id>" instead of a bare number.
        found_papers = session.state.get("found_papers", []) or []
        display_title = title.strip() if title else ""
        if not display_title:
            for fp in found_papers:
                if doi and (fp.get("doi") or "").strip().lower() == doi.strip().lower():
                    display_title = fp.get("title") or ""
                    break
                if arxiv_id and fp.get("arxiv_id") == arxiv_id:
                    display_title = fp.get("title") or ""
                    break

        if not display_title and arxiv_id:
            display_title = _lookup_title_in_es(arxiv_id)

        if not display_title:
            if arxiv_id:
                display_title = f"arxiv:{arxiv_id}"
            elif doi:
                display_title = f"doi:{doi}"
            else:
                display_title = url or pdf_url or "(unknown paper)"

        await session.send_stream(
            agent_name, f"\nDownloading and reading: {display_title}...\n"
        )

        from services.search.models import Paper, PaperRecord
        from services.search.download_manager import DownloadManager
        from services.search.config import SearchConfig

        # Resolve from session.state["found_papers"] by strongest key first.
        # DOI > arxiv_id > title-fuzzy. Accept external args as a fallback
        # for hand-typed queries.
        paper = None
        found = found_papers

        def _norm(s: str) -> str:
            return " ".join((s or "").lower().split())

        def _as_paper(fp: dict, default_title: str = "") -> Paper:
            # For ctg/pmc/fda/openreview rows, document_id is the source-of-
            # truth identifier (NCT id / PMCxxx / openreview note id) and
            # the downstream URL builders need it — thread it through
            # paper_id when no arxiv_id/doi exists.
            ident = (
                fp.get("arxiv_id")
                or fp.get("doi")
                or fp.get("document_id")
                or fp.get("title", "")
                or default_title
            )
            return Paper(
                paper_id=ident,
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

        # Explicit identifier = caller-supplied arxiv_id / doi / pdf_url / url.
        # When present, the user (or the model relaying a user-typed URL)
        # is naming a specific paper, so we should fetch it directly even
        # if it isn't in found_papers. Only a bare `title` arg is treated
        # as hallucination-risk and gated on found_papers membership.
        has_explicit_id = bool(arxiv_id or doi or pdf_url or url)

        if paper is None:
            # Bare title with a populated found_papers list and no fuzzy hit
            # ≥0.75 → model is hallucinating. Refuse and surface candidates.
            if found and not has_explicit_id:
                top = found[:10]
                lines = [
                    "Error: no paper in found_papers matches the given "
                    f"title (title={title!r}).",
                    "Pick one of these exact entries instead:",
                ]
                for i, fp in enumerate(top, 1):
                    t = fp.get("title", "Untitled")
                    ax = fp.get("arxiv_id") or ""
                    d = fp.get("doi") or ""
                    ident = f" arxiv_id={ax}" if ax else (f" doi={d}" if d else "")
                    lines.append(f"  {i}. {t}{ident}")
                return "\n".join(lines)

            # Explicit identifier path (or no prior search at all) — allow
            # bare-args download. DownloadManager tries pdf_url first, then
            # arXiv/DOI title-search fallbacks. Cheap sanity check on
            # arxiv_id format to catch obvious placeholders like 2401.00001
            # that the model invents.
            if arxiv_id:
                ax_clean = arxiv_id.strip()
                # Reject the .0000N pattern (real arxiv IDs start at .00001
                # of a month but for 24xx.xxxxx forms the suffix is 5 digits
                # and effectively never the literal placeholder string).
                if re.fullmatch(r"\d{4}\.0{4}\d", ax_clean):
                    return (
                        f"Error: arxiv_id {arxiv_id!r} looks like a placeholder, "
                        "not a real ID. Search for the paper first via "
                        "search_papers_v2 and use the arxiv_id it returns."
                    )

            paper = Paper(
                paper_id=arxiv_id or doi or title or (pdf_url or url) or "unknown",
                title=title or (doi or arxiv_id or ""),
                arxiv_id=arxiv_id or None,
                doi=doi or None,
                pdf_url=pdf_url or None,
                url=url or None,
            )

        # Routing — three paths:
        #   1. arXiv          → DownloadManager (existing server-side path)
        #   2. OR/Anthology/CVF/FDA → direct_fetch (server-side httpx)
        #   3. bioRxiv/medRxiv/PMC → client-side fetch_pdf (needs residential IP
        #      because Cloudflare 403s our EC2)
        from services.search.direct_fetch import is_server_fetchable
        _is_arxiv_paper = bool(paper.arxiv_id) or (
            (paper.pdf_url or "").startswith("https://arxiv.org/")
            or (paper.url or "").startswith("https://arxiv.org/")
        )
        _server_fetchable = (not _is_arxiv_paper) and is_server_fetchable(
            paper.source, paper.url or paper.pdf_url
        )

        cfg = SearchConfig()
        dm = DownloadManager(cfg)
        loop = asyncio.get_event_loop()

        if _is_arxiv_paper:
            try:
                record = await loop.run_in_executor(
                    None,
                    functools.partial(dm.ensure_paper, paper, ""),
                )
            except Exception as e:
                logger.exception("Download failed for %s", title)
                return f"Error downloading paper: {e}"
        elif _server_fetchable:
            # Server-side direct fetch for clean sources.
            from services.search.models import PaperRecord
            from services.search.direct_fetch import fetch_pdf_bytes
            slug_source = paper.title or paper.doi or paper.paper_id or "paper"
            slug = PaperRecord.slug_from_title(slug_source) or "paper"

            candidates: list[str] = []
            def _add_srv(u: str | None) -> None:
                if u and u not in candidates:
                    candidates.append(u)

            _add_srv(paper.pdf_url)
            url_str = (paper.url or "").strip()
            src_str = (paper.source or "").lower()
            if src_str == "openreview" or "openreview.net" in url_str:
                if "openreview.net" in url_str:
                    _add_srv(url_str.replace("/forum?id=", "/pdf?id="))
            if "aclanthology.org" in url_str and not url_str.endswith(".pdf"):
                _add_srv(url_str.rstrip("/") + ".pdf")
            _add_srv(url_str if url_str.endswith(".pdf") else None)

            if not candidates:
                return (
                    f"Error: could not derive a PDF URL for `{display_title}` "
                    f"(source={paper.source!r}). Try a different paper."
                )

            pdf_bytes, url_used, attempts = await fetch_pdf_bytes(candidates)
            if pdf_bytes is None:
                attempts_str = "\n".join(
                    f"  - {a.get('url', '?')} → {a.get('status', '?')} "
                    f"{a.get('error', '')}".rstrip()
                    for a in attempts[:6]
                )
                return (
                    f"Error: could not download `{display_title}` from any "
                    f"candidate URL.\nAttempted:\n{attempts_str or '  (none)'}"
                )

            server_dir = Path(dm.base_dir) / slug
            server_dir.mkdir(parents=True, exist_ok=True)
            (server_dir / "paper.pdf").write_bytes(pdf_bytes)

            record = PaperRecord(
                title=paper.title or display_title,
                slug=slug,
                arxiv_id=paper.arxiv_id,
                doi=paper.doi,
                url=paper.url,
                pdf_url=url_used or paper.pdf_url,
                authors=paper.authors or [],
                year=paper.year,
                venue=getattr(paper, "venue", "") or "",
                citation_count=paper.citation_count or 0,
                abstract=paper.abstract or "",
                pdf_downloaded=True,
            )
        else:
            # Build a PaperRecord-shape stub so the rest of the pipeline
            # (extract → paper_texts → client copy) works uniformly.
            from services.search.models import PaperRecord
            slug_source = paper.title or paper.doi or paper.paper_id or "paper"
            slug = PaperRecord.slug_from_title(slug_source) or "paper"

            # Compose candidate URLs the client should try in order. paperclip
            # already gives us the canonical pdf_url; we add source-specific
            # fallbacks (DOI versioning, OpenReview/ACL conversions) here.
            candidates: list[str] = []
            def _add(u: str | None) -> None:
                if u and u not in candidates:
                    candidates.append(u)

            _add(paper.pdf_url)

            doi_str = (paper.doi or "").strip()
            src_str = (paper.source or "").lower()
            url_str = (paper.url or "").strip()

            if src_str in ("biorxiv", "medrxiv") and doi_str:
                host = "www.biorxiv.org" if src_str == "biorxiv" else "www.medrxiv.org"
                # bioRxiv/medRxiv only host papers with 10.1101/ DOIs.
                # paperclip occasionally tags Wiley/Elsevier/Nature articles
                # as "biorxiv" — gate the URL synthesis on the canonical
                # prefix so we don't generate URLs that 404 by construction.
                if doi_str.startswith("10.1101/"):
                    _add(f"https://{host}/content/{doi_str}.full.pdf")
                    _add(f"https://{host}/content/{doi_str}v1.full.pdf")
                    _add(f"https://{host}/content/{doi_str}v2.full.pdf")

            _add(url_str if url_str.endswith(".pdf") else None)

            # OA-mirror fallback (Europe PMC + Unpaywall). Runs for every
            # paper with a DOI, not just bioRxiv — many publishers' canonical
            # PDF URLs sit behind anti-bot walls (Cloudflare challenges,
            # NIH proof-of-work) that the extension's PdfFetcher can't
            # bypass. EPMC and Unpaywall surface alt mirrors (CDN-hosted,
            # institutional repos, preprint mirrors) that usually aren't
            # gated. ~3s timeout per API, parallel — never blocks the user
            # noticeably even when both miss.
            if doi_str:
                try:
                    oa_urls = await _discover_oa_pdf_urls(doi_str)
                    for u in oa_urls:
                        _add(u)
                except Exception as e:
                    logger.warning("[oa_discovery] gather failed for %s: %s", doi_str, e)

            if not candidates:
                return (
                    f"Error: could not derive a PDF URL for `{display_title}` "
                    f"(source={paper.source!r}, doi={paper.doi!r}). "
                    "Search again with search_papers_v2 or pick a different paper."
                )

            try:
                await session.send_action(agent_name, "fetch_pdf", {
                    "urls": candidates,
                    "slug": slug,
                    "source": src_str,
                    "doi": doi_str,
                    "paper_title": paper.title or display_title,
                })
                obs_raw = await session.wait_observation("fetch_pdf", timeout=90)
            except Exception as e:
                logger.exception("fetch_pdf action failed for %s", display_title)
                return f"Error fetching paper: {e}"

            try:
                obs = json.loads(obs_raw) if isinstance(obs_raw, str) else (obs_raw or {})
            except Exception:
                obs = {}

            if not obs.get("ok"):
                attempts = obs.get("attempts") or []
                attempts_str = "\n".join(
                    f"  - {a.get('url', '?')} → "
                    f"{a.get('status', '?')} {a.get('error', '')}".rstrip()
                    for a in attempts[:6]
                )
                return (
                    f"Error: could not download `{display_title}` from any "
                    f"candidate URL.\nAttempted:\n{attempts_str or '  (none)'}"
                )

            # Client wrote the PDF to the workspace already; we still need
            # the bytes server-side for extraction. Decode base64 into our
            # temp dir using the same layout DownloadManager would produce.
            import base64
            try:
                pdf_bytes = base64.b64decode(obs.get("bytes_base64") or "")
            except Exception as e:
                return f"Error: invalid PDF bytes from client: {e}"
            if not pdf_bytes or not pdf_bytes.startswith(b"%PDF"):
                return f"Error: client returned non-PDF bytes for `{display_title}`."

            server_dir = Path(dm.base_dir) / slug
            server_dir.mkdir(parents=True, exist_ok=True)
            (server_dir / "paper.pdf").write_bytes(pdf_bytes)

            record = PaperRecord(
                title=paper.title or display_title,
                slug=slug,
                arxiv_id=paper.arxiv_id,
                doi=paper.doi,
                url=paper.url,
                pdf_url=obs.get("url_used") or paper.pdf_url,
                authors=paper.authors or [],
                year=paper.year,
                venue=getattr(paper, "venue", "") or "",
                citation_count=paper.citation_count or 0,
                abstract=paper.abstract or "",
                pdf_downloaded=True,
            )

        # If we streamed an ID-shaped placeholder earlier ("arxiv:2406.07822"
        # or "2406.07822") but the download manager has now resolved the
        # real paper title (e.g. via arXiv API metadata), emit a follow-up
        # stream so the UI shows the human-readable name. Skip when our
        # original display_title already was the real title.
        real_title = " ".join((record.title or "").split())
        placeholder_shapes = {display_title, display_title.replace("arxiv:", ""),
                              display_title.replace("doi:", "")}
        if real_title and real_title not in placeholder_shapes and (
            display_title.startswith("arxiv:")
            or display_title.startswith("doi:")
            or display_title == arxiv_id
            or display_title == doi
            or display_title == (url or pdf_url)
        ):
            await session.send_stream(
                agent_name, f"  → {real_title}\n"
            )

        if not record.pdf_downloaded:
            return f"Could not download PDF for: {title}"

        # Extract text via docling (rich markdown with tables + figure
        # captions + RapidOCR) when this worker holds a docling slot;
        # PyMuPDF otherwise. See services/search/pdf_extract.py for the
        # winner/loser policy.
        pdf_path = Path(dm.base_dir) / record.slug / "paper.pdf"
        if not pdf_path.exists():
            return f"PDF file not found at {pdf_path}"

        from services.search.pdf_extract import extract_paper_text
        full_text = extract_paper_text(pdf_path)

        if not full_text.strip():
            return f"No text could be extracted from PDF: {title}"

        # Store in session state — key by BOTH the record slug (arxiv-id-
        # derived when called as `download_and_read(arxiv_id=...)`) AND the
        # title-derived slug. deep_analysis_batch only knows the title and
        # re-derives slug via PaperRecord.slug_from_title(); without the
        # second key, that lookup misses and the tool returns "No text
        # found" even though the paper was downloaded.
        paper_texts = session.state.get("paper_texts", {})
        paper_texts[record.slug] = full_text
        if record.title:
            title_slug = PaperRecord.slug_from_title(record.title)
            if title_slug and title_slug != record.slug:
                paper_texts[title_slug] = full_text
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
        # via the write_file_binary action. Skip when the client-side
        # fetch_pdf path was taken — the extension already wrote the file
        # during fetch. arXiv + server-direct both need this push.
        try:
            if _is_arxiv_paper or _server_fetchable:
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

        try:
            import pymupdf  # type: ignore
            with pymupdf.open(str(pdf_path)) as _doc:
                num_pages = _doc.page_count
        except Exception:
            num_pages = 0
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

        # Pick the best title we have for downstream use. record.title is
        # often the bare arxiv_id when DownloadManager fell back to that —
        # prefer the human-readable display_title (from ES / found_papers)
        # in that case so the agent's reply uses real names, not IDs.
        rec_title = (record.title or "").strip()
        looks_like_id = bool(re.fullmatch(r"\d{4}\.\d{4,5}(?:v\d+)?", rec_title)) or rec_title.startswith("arxiv:")
        # Prefer the human-readable display_title (from ES / found_papers)
        # when record.title is just an arxiv_id. display_title may itself
        # be an "arxiv:<id>" placeholder; only swap if it's a real title.
        display_is_real = display_title and not display_title.startswith("arxiv:") and not display_title.startswith("doi:") and display_title != record.arxiv_id
        best_title = display_title if (looks_like_id and display_is_real) else rec_title

        # Build a canonical paper link so the LLM can hyperlink it in its
        # reply to the user. Priority: arxiv > doi > raw url.
        paper_link = ""
        if record.arxiv_id:
            paper_link = f"https://arxiv.org/abs/{record.arxiv_id}"
        elif record.doi:
            paper_link = f"https://doi.org/{record.doi}"
        elif url:
            paper_link = url

        lines = [
            f"Downloaded: {best_title}",
            f"Slug: {record.slug} | Pages: {num_pages} | Chars: {char_count}",
        ]
        if paper_link:
            lines.append(f"Link: {paper_link}")
        if abstract_preview:
            lines.append(f"Abstract: {abstract_preview}")
        lines.append("")
        lines.append(
            f"Full text stored in session under slug `{record.slug}`. "
            f"Call `deep_analysis(title=\"{best_title}\")` (or pass the slug) "
            f"to run the critic — it will load the text from session state."
        )
        if paper_link:
            lines.append(
                f"When citing this paper to the user, hyperlink it as "
                f"`[{best_title}]({paper_link})` — never reference the slug or bare arxiv id."
            )
        return "\n".join(lines)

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
    defer_write: bool = False,
    model_override: str | None = None,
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
        model_override=model_override,
    )

    analyses = session.state.get("analyses", {})
    analyses[title] = review_text
    session.state["analyses"] = analyses

    md_path = f".noteweave/papers/{slug}/analysis.md"

    # Batch mode defers the write so the caller can emit write_file + CTA
    # sequentially per paper (write → CTA → write → CTA). Doing the writes
    # inside the concurrent gather would interleave N of them into a single
    # workspace-files dropdown, which the user can't tell apart.
    if defer_write:
        return review_text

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
        model_override = (session.state.get("model_overrides") or {}).get(agent_name, "").strip() or None
        review_text = await _run_deep_analysis_for_paper(
            session, agent_name,
            title=title, text=text, domain=domain, pill=pill,
            suppress_token_stream=False,
            model_override=model_override,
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
        model_override = (session.state.get("model_overrides") or {}).get(agent_name, "").strip() or None
        tasks = [
            asyncio.create_task(
                _run_deep_analysis_for_paper(
                    session, agent_name, title=t,
                    pill=pill, domain=domain,
                    suppress_token_stream=True,
                    defer_write=True,
                    model_override=model_override,
                ),
                name=f"e3:{t[:40]}",
            )
            for t in unique_titles
        ]

        # return_exceptions=True so one failed paper doesn't kill the others.
        results = await asyncio.gather(*tasks, return_exceptions=True)

        from services.search.models import PaperRecord

        ok_titles: list[str] = []
        failed: list[tuple[str, str]] = []
        for title, result in zip(unique_titles, results):
            if isinstance(result, Exception):
                failed.append((title, str(result)))
            elif isinstance(result, str) and result.startswith("Error:"):
                failed.append((title, result))
            else:
                ok_titles.append(title)
                # Sequential write → CTA per paper so the FE renders the
                # pair together: [Workspace files dropdown] then
                # [Read paper analysis CTA], repeated per paper. We emit the
                # CTA EXPLICITLY here (not via the 3s debounced inline-CTA
                # path) — the debounce batched all 3 CTAs to fire at once
                # ~3s after the writes, which detached them from their
                # dropdowns. Marking the path as already-emitted suppresses
                # the debounced duplicate.
                slug = PaperRecord.slug_from_title(title)
                md_path = f".noteweave/papers/{slug}/analysis.md"
                review_text = result if isinstance(result, str) else ""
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
                # Immediate, paired CTA (no debounce). Suppress the debounced
                # emitter for this path so it doesn't double-fire later.
                try:
                    scoped = session._fe_scoped_path(md_path)
                    if not hasattr(session, "_inline_cta_emitted"):
                        session._inline_cta_emitted = set()
                    session._inline_cta_emitted.add(scoped)
                    label = f"Read analysis: {title}" if title else "Read the paper analysis"
                    await session.send_suggested_actions("inline", [{
                        "label": label,
                        "path": md_path,
                        "hint": md_path,
                    }])
                except Exception:
                    logger.warning("per-paper CTA emit failed for %s", title, exc_info=True)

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
            "Run E3 deep analysis on 2+ papers concurrently — prefer this over "
            "looping deep_analysis. Papers must have been download_and_read "
            "first. Reviews land in .noteweave/papers/<slug>/analysis.md."
        ),
        parameters={
            "type": "object",
            "properties": {
                "titles": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Titles of previously-downloaded papers.",
                },
                "pill": {
                    "type": "string",
                    "description": "Reviewer persona pill; defaults to session current_pill.",
                },
                "domain": {
                    "type": "string",
                    "description": "(Legacy) domain hint.",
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

        # Single streamed LLM call. The papers are ALREADY deeply analyzed
        # (E3 critique in analysis_text), so the recommender's old Phase-1
        # trust-ranking pass is redundant — the analysis already evaluated
        # each paper. We go straight to plan generation and stream it live
        # so the user watches the plan render instead of staring at a frozen
        # "Generating..." for 1-2 min. (The two-phase RecommenderEngine is
        # retained only for the legacy raw-papers path elsewhere.)
        session_id = str(uuid.uuid4())
        try:
            instructions_md = await _generate_instructions_direct(
                session, brief_text, papers_for_rec, agent_name,
            )
        except Exception:
            logger.exception("Direct instructions generation failed, using fallback")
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
        # Plan is written to disk + session state; the LLM only needs the
        # header line + file pointer in context, not the full preview.
        obs_chars=1500,
    )


async def _generate_instructions_direct(
    session, brief_text: str, papers: list, agent_name: str
) -> str:
    """Generate instructions.md in ONE streamed LLM call from already-analyzed
    papers. Streams live to the user so the plan renders as it's written.

    Uses the full E3 analysis_text per paper (the deep critique) rather than
    re-ranking — the analysis already did the evaluation work.
    """
    from services.llm.client import LLM
    from utils.llm_utils import GENERAL_MODEL
    from core.byok_context import get_byok

    # Resolve the session's selected model (same precedence as elsewhere)
    _overrides = session.state.get("model_overrides") or {}
    model = (
        _overrides.get("_global")
        or _overrides.get("lead")
        or _overrides.get("exploration")
        or ""
    ).strip()
    if not model:
        _byok = get_byok()
        if _byok and _byok.is_active() and _byok.anthropic and not _byok.openai:
            model = "claude-haiku-4-5"
        else:
            model = GENERAL_MODEL

    paper_blocks = []
    for p in papers:
        analysis = (p.get("analysis_text", "") or "").strip()
        authors = ", ".join(p.get("authors", [])[:3])
        meta = f"({p.get('year', '?')})" + (f" — {authors}" if authors else "")
        paper_blocks.append(f"### {p['title']} {meta}\n\n{analysis}")

    prompt = f"""Generate a comprehensive, actionable experimental plan in Markdown
based on the research brief and the deeply-analyzed papers below.

## Research Brief
{brief_text}

## Analyzed Papers (full deep-analysis critiques)
{chr(10).join(paper_blocks)}

Produce a plan with these sections:
1. Executive Summary
2. Recommended Strategy (grounded in the papers above — cite them by title)
3. Dataset & Evaluation Setup
4. Implementation Steps (concrete, ordered)
5. Hyperparameter Reference (pull specifics from the analyses)
6. Risk Analysis & Mitigations
7. Timeline

Be specific and reference the actual methods from the analyzed papers.
"""

    async def _on_chunk(chunk: str) -> None:
        try:
            await session.send_stream(agent_name, chunk)
        except Exception:
            pass

    plan = await LLM(model, temperature=0.2, max_tokens=12000).stream(
        system="You are a research planning expert. Generate actionable, paper-grounded experimental plans in clean Markdown.",
        user=prompt,
        on_chunk=_on_chunk,
        label="exploration.write_instructions",
    )
    return plan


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
        from services.tools.web import _tavily_general

        # Query enrichment. Users paste messy queries with typos, filler
        # ("help me find…"), and redundant synonyms. A tiny LLM pass
        # rewrites into a focused keyword query without adding terms or
        # intent beyond the input. The enriched query is used for
        # paperclip retrieval + routing; the original is saved for display.
        original_query = query
        search_query = query
        try:
            from services.llm.client import LLM
            from core.byok_context import pick_infra_model
            _enrich_model = pick_infra_model("gpt-5-nano")
            cleaned = await LLM(_enrich_model, timeout=10.0).complete(
                system=(
                    "Rewrite the user's research query into a focused "
                    "keyword search query for an academic paper engine. "
                    "Rules:\n"
                    "1. Fix typos. Drop conversational filler. Collapse "
                    "redundant synonyms.\n"
                    "2. PRESERVE EVERY TECHNICAL TERM, ACRONYM, AND "
                    "ABBREVIATION exactly as written, even if you don't "
                    "recognize it. These are critical disambiguators "
                    "and rare-token matches in the search index. Never "
                    "drop, expand, or paraphrase them.\n"
                    "3. Keep all named entities: datasets, methods, "
                    "venues, years, model names, gene/protein names.\n"
                    "4. Use ONLY information present in the input. Do not "
                    "add terms, topics, paraphrases, broader fields, or "
                    "inferred intent beyond what the user stated. Never "
                    "invent years, venues, or methods they did not mention.\n"
                    "5. Output ONLY the rewritten query — no explanation, "
                    "no quotes, no prefix. 5-12 words."
                ),
                user=query,
                reasoning_effort="minimal",
                label="search_papers_v2.enrich",
            )
            cleaned = (cleaned or "").strip().strip('"').strip()
            if cleaned and 4 <= len(cleaned.split()) <= 40:
                search_query = cleaned
                logger.info(
                    "[search_papers_v2] enriched query: %r -> %r",
                    original_query[:120], search_query,
                )
        except Exception as e:
            logger.warning("[search_papers_v2] query enrichment failed (%s); using raw", e)
        query = search_query  # downstream router + paperclip use the enriched version

        # Single-query, retrieval-only strategy. Paperclip's hybrid
        # (BM25 + vector) RRF ordering at limit=100 is the final ranking.
        # We previously ran an LLM rerank on top but it routinely demoted
        # the right paper for "find me the paper that proves X" queries —
        # the LLM rewarded broader/more-cited surveys over precise
        # theorem papers, and silently dropped candidates it judged
        # off-topic. Paperclip's order is more predictable, and the user
        # sees all 40 results anyway. Router gives us:
        #   - Bare-identifier fast-path (arxiv-id / DOI / PMID → lookup)
        #   - Topical search at limit=100 (truncated to 40 below)
        #   - Web fallback for CS/AI venues (NeurIPS / ACL / ICML) via
        #     split_plans → web_plans
        _DEEP_LIMIT = 100
        try:
            sub_plans, rationale = await plan_query(query)
        except Exception as e:
            logger.exception("paperclip router failed")
            return f"Error: paperclip router failed ({e.__class__.__name__}: {e})"

        buckets = split_plans(sub_plans)
        logger.info(
            "[search_papers_v2] q=%r pc=%d web=%d or=%d anthology=%d cvf=%d fda=%d",
            query, len(buckets["paperclip"]), len(buckets["web"]),
            len(buckets["openreview"]), len(buckets["anthology"]),
            len(buckets["cvf"]), len(buckets["fda"]),
        )

        # Force the search plans to deep-pool (limit=100). The LLM rerank
        # then runs over the full 100 to surface the sharpest paper at top.
        for pl in buckets["paperclip"]:
            if pl.get("op") == "search":
                pl["limit"] = max(int(pl.get("limit", _DEEP_LIMIT)), _DEEP_LIMIT)

        async def _run_web_plans() -> list[dict]:
            web_plans = buckets["web"]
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

        async def _run_openreview_plans() -> list[dict]:
            if not buckets["openreview"]:
                return []
            from services.search import openreview_client
            return await openreview_client.fanout_openreview(buckets["openreview"])

        async def _run_anthology_plans() -> list[dict]:
            if not buckets["anthology"]:
                return []
            from services.search import anthology_client
            return await anthology_client.fanout_anthology(buckets["anthology"])

        async def _run_cvf_plans() -> list[dict]:
            if not buckets["cvf"]:
                return []
            from services.search import cvf_client
            return await cvf_client.fanout_cvf(buckets["cvf"])

        async def _run_fda_plans() -> list[dict]:
            if not buckets["fda"]:
                return []
            from services.search import fda_client
            return await fda_client.fanout_fda(buckets["fda"])

        try:
            (
                paperclip_papers, web_hits, openreview_papers,
                anthology_papers, cvf_papers, fda_papers,
            ) = await asyncio.gather(
                paperclip_client.fanout(buckets["paperclip"]),
                _run_web_plans(),
                _run_openreview_plans(),
                _run_anthology_plans(),
                _run_cvf_plans(),
                _run_fda_plans(),
            )
        except Exception as e:
            logger.exception("search_papers_v2 fan-out failed")
            return f"Error: search_papers_v2 failed ({e.__class__.__name__}: {e})"

        pc_dicts = [_paperclip_to_found_dict(p) for p in paperclip_papers]
        or_dicts = [_paperclip_to_found_dict(p) for p in openreview_papers]
        an_dicts = [_paperclip_to_found_dict(p) for p in anthology_papers]
        cv_dicts = [_paperclip_to_found_dict(p) for p in cvf_papers]
        fd_dicts = [_paperclip_to_found_dict(p) for p in fda_papers]
        web_dicts = [_web_result_to_found_dict(r) for r in web_hits if (r.get("title") or "").strip()]

        # Merge order matters:
        #   - If the router emitted a venue-specific plan (OR/Anthology/CVF
        #     /FDA), the user named a venue and those hits are the
        #     authoritative match. Put venue results FIRST so they fill the
        #     top of the shortlist before paperclip's broad arxiv pool.
        #   - Within "venue first": dedup against paperclip so the arxiv
        #     mirror of an ICLR paper merges INTO the OpenReview row
        #     (venue wins for the user-visible row, but we stash the arxiv
        #     pdf_url + abstract as a fallback for download_and_read).
        venue_emitted = bool(
            buckets["openreview"] or buckets["anthology"]
            or buckets["cvf"] or buckets["fda"]
        )
        venue_dicts = or_dicts + an_dicts + cv_dicts + fd_dicts
        if venue_emitted:
            primary, secondary = venue_dicts, pc_dicts
        else:
            primary, secondary = pc_dicts, venue_dicts

        merged: list[dict] = []
        by_key: dict[str, dict] = {}
        for d in primary + secondary + web_dicts:
            k = d.get("dedup_key") or ""
            if not k:
                continue
            if k in by_key:
                # Duplicate: keep the earlier (higher-priority) row but
                # backfill missing fields from this one. Crucially: if the
                # primary row has no pdf_url but the duplicate does (e.g.
                # OpenReview row lacks PDF, arxiv mirror has one), bring it
                # over as a fallback. Same for arxiv_id, doi, abstract.
                prev = by_key[k]
                for field in ("pdf_url", "arxiv_id", "doi", "url"):
                    if not (prev.get(field) or "").strip() and (d.get(field) or "").strip():
                        prev[field] = d[field]
                # Prefer the longer abstract — paperclip's are truncated
                # AI summaries, sometimes shorter than the venue snippet.
                if len((d.get("abstract") or "")) > len((prev.get("abstract") or "")):
                    prev["abstract"] = d["abstract"]
                continue
            by_key[k] = d
            merged.append(d)

        # 3a. Truncate to top 40 — paperclip's hybrid (BM25 + vector) RRF
        # order is the final ranking. Empirically: paperclip's order is
        # consistent with what the user wants, and the LLM rerank we
        # used to run on top of this frequently demoted the right answer
        # (e.g. for a "find me the paper that proves X" query, the rerank
        # rewarded broader/more-cited surveys over the precise theorem
        # paper). Keeping retrieval-only ordering is more predictable.
        _SHOW_TOP = 40
        merged = merged[:_SHOW_TOP]

        # 3b. Enrich abstracts from local arxiv ES index. Paperclip ships
        # AI-summarized 200-char abstracts that drop specific results
        # (e.g. Fortnow-Rogers 1998's paperclip abstract mentions
        # "BQP is low for PP" but cuts the actual oracle separation
        # result). Our local ES at :9200 has the real arxiv abstracts —
        # typically 600-1500 chars, free, no rate-limit pressure. Batch
        # mget for the top-40 we're returning.
        try:
            from elasticsearch import AsyncElasticsearch
            _es = AsyncElasticsearch("http://localhost:9200")
            ids_to_lookup: list[str] = []
            for d in merged:
                aid = (d.get("arxiv_id") or "").strip()
                if aid:
                    ids_to_lookup.append(aid)
            if ids_to_lookup:
                resp = await _es.mget(
                    index="arxiv_papers",
                    body={"ids": ids_to_lookup},
                )
                by_id = {}
                for doc in resp.get("docs", []):
                    if doc.get("found"):
                        by_id[doc["_id"]] = doc["_source"]
                enriched_count = 0
                for d in merged:
                    aid = (d.get("arxiv_id") or "").strip()
                    if aid in by_id:
                        es_ab = (by_id[aid].get("abstract") or "").strip()
                        pc_ab = (d.get("abstract") or "").strip()
                        if es_ab and len(es_ab) > len(pc_ab):
                            d["abstract"] = es_ab
                            enriched_count += 1
                logger.info(
                    "[search_papers_v2] enriched %d/%d abstracts from local ES",
                    enriched_count, len(ids_to_lookup),
                )
            await _es.close()
        except Exception as e:
            logger.warning("[search_papers_v2] ES enrichment failed (%s); using paperclip abstracts", e)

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

        # 5. Write .noteweave/papers_found.md — the canonical workspace
        # index of every paper we surfaced this turn. Each chat-sidebar
        # entry links to an anchor in this file so the user can jump from
        # a one-line summary in the chat to the full title + abstract +
        # arxiv URL on disk.
        def _slug(d: dict) -> str:
            """Stable anchor id per paper. Prefer arxiv_id, then doi,
            then a sanitized title fragment."""
            for k in ("arxiv_id", "doi"):
                v = (d.get(k) or "").strip()
                if v:
                    return re.sub(r"[^a-z0-9]+", "-", v.lower()).strip("-")
            t = (d.get("title") or "")[:40].lower()
            return re.sub(r"[^a-z0-9]+", "-", t).strip("-") or "paper"

        # Use the SESSION-CUMULATIVE found_papers list, not just this
        # call's `merged`. Without this, every subsequent search_papers_v2
        # call in the same turn overwrites papers_found.md with ONLY its
        # own results — so a query that doesn't surface a key paper (rank
        # 5 in q1, missing in q3) erases the prior file. Empirically seen:
        # in ext_1779091731036 the user did 3 searches; q1+q2 had the
        # target paper, q3 didn't, and q3 won the file. Now the file
        # shows the de-duped union of all turn's searches, capped to
        # _SHOW_TOP for readability.
        accumulated = session.state.get("found_papers") or []
        shortlist = accumulated[:_SHOW_TOP]
        try:
            md_lines: list[str] = [
                f"# Search results: \"{original_query}\"",
                "",
                f"_Generated by search_papers_v2 — {len(shortlist)} papers shown._",
                f"_Search query (cleaned): `{query}`_" if query != original_query else "",
                "",
            ]
            for i, d in enumerate(shortlist, 1):
                slug = _slug(d)
                title = (d.get("title") or "").strip() or "(untitled)"
                year = d.get("year") or "?"
                venue = (d.get("venue") or "").strip() or "?"
                authors = ", ".join((d.get("authors") or [])[:6])
                if d.get("authors") and len(d["authors"]) > 6:
                    authors += ", …"
                url = (d.get("url") or "").strip()
                if not url and d.get("arxiv_id"):
                    url = f"https://arxiv.org/abs/{d['arxiv_id']}"
                pdf_url = (d.get("pdf_url") or "").strip()
                abstract = (d.get("abstract") or "").strip() or "_(no abstract)_"

                md_lines.append(f"## {i}. {title}")
                md_lines.append("")
                md_lines.append(f'<a id="paper-{slug}"></a>')
                md_lines.append("")
                md_lines.append(f"- **Year:** {year}")
                md_lines.append(f"- **Venue:** {venue}")
                if authors:
                    md_lines.append(f"- **Authors:** {authors}")
                if url:
                    md_lines.append(f"- **Link:** [{url}]({url})")
                if pdf_url and pdf_url != url:
                    md_lines.append(f"- **PDF:** [{pdf_url}]({pdf_url})")
                md_lines.append("")
                md_lines.append("**Abstract:**")
                md_lines.append("")
                md_lines.append(abstract)
                md_lines.append("")
                md_lines.append("---")
                md_lines.append("")
            md_content = "\n".join(md_lines)
            await session.send_action(agent_name, "write_file", {
                "path": ".noteweave/papers_found.md",
                "content": md_content,
            })
            try:
                await session.wait_observation("write_file", timeout=10)
            except Exception:
                pass
        except Exception as e:
            logger.warning("[search_papers_v2] papers_found.md write failed: %s", e)

        # 6. Render observation. Show all 40 papers — agent and chat
        # sidebar both see the full shortlist (no LLM rerank truncation).
        # Each line links into papers_found.md so the user can click
        # through to the full abstract.
        # Per-source counts — emit every bucket that contributed papers
        # so the agent (and our logs) can see which backends actually
        # returned results. Empty buckets are omitted to keep the line
        # compact.
        source_counts = [
            ("paperclip", len(pc_dicts)),
            ("openreview", len(or_dicts)),
            ("anthology", len(an_dicts)),
            ("cvf", len(cv_dicts)),
            ("fda", len(fd_dicts)),
            ("web", len(web_dicts)),
        ]
        source_blurb = ", ".join(f"{name}={n}" for name, n in source_counts if n > 0) or "none"
        lines = [
            f"Found {len(merged)} papers ({source_blurb}, new={len(new_papers)}). "
            f"Full list saved to `.noteweave/papers_found.md`. "
            f"Plan: {rationale[:120]}"
        ]
        by_venue: dict[str, int] = {}
        for d in merged:
            v = d.get("venue") or "?"
            by_venue[v] = by_venue.get(v, 0) + 1
        top_venues = sorted(by_venue.items(), key=lambda kv: -kv[1])[:6]
        lines.append("Venues: " + ", ".join(f"{k}={v}" for k, v in top_venues))
        lines.append("")
        # Inline guidance for the LLM: each paper row now carries an
        # external URL (arxiv abs / doi). When the model summarizes papers
        # to the user it MUST hyperlink the title to this URL — otherwise
        # users see prose with no clickable references.
        lines.append(
            "Format for citing these papers in your reply: "
            "`[Title](external_url)` — use the `url:` field from each row. "
            "Never paste a bare arxiv id or doi as the visible text."
        )
        lines.append("")
        for i, d in enumerate(shortlist, 1):
            slug = _slug(d)
            year = d.get("year") or "?"
            venue = d.get("venue") or "?"
            authors_blurb = ""
            if d.get("authors"):
                first = d["authors"][0]
                more = " et al." if len(d["authors"]) > 1 else ""
                authors_blurb = f" — {first}{more}"
            # External URL the agent should hyperlink the title to.
            # Priority: arxiv abs > doi.org > raw url field.
            ext_url = ""
            if d.get("arxiv_id"):
                ext_url = f"https://arxiv.org/abs/{d['arxiv_id']}"
            elif d.get("doi"):
                ext_url = f"https://doi.org/{d['doi']}"
            elif d.get("url"):
                ext_url = d["url"]
            # No abstract preview — was costing ~16K chars (~4k tokens) per
            # search call. Title + venue + year + author is enough signal for
            # the agent to pick which paper to download. Full abstracts live
            # in `.noteweave/papers_found.md`; the agent can `read_file` that
            # if it needs more before downloading.
            details_link = f" ([details](.noteweave/papers_found.md#paper-{slug}))"
            url_field = f" url:{ext_url}" if ext_url else ""
            lines.append(f"**{i}.** [{venue}] {d.get('title', '')} ({year}){authors_blurb}{details_link}{url_field}")

        total = len(session.state["found_papers"])
        lines.append(f"\nTotal papers accumulated: {total}")
        lines.append(
            "Need an abstract before deciding which paper to download? "
            "`read_file` `.noteweave/papers_found.md` — full abstracts are there."
        )
        return "\n".join(lines)

    return Tool(
        name="search_papers_v2",
        description=(
            "Search academic papers (biomedical + arXiv + OpenAlex; CS/AI venue "
            "names like NeurIPS/CVPR/ICML route via web). Include venue/author/"
            "year hints in the query — router infers filters. Results accumulate "
            "in session for download_and_read / deep_analysis. Call once per "
            "turn; re-call in a later iteration with a different angle if needed."
        ),
        parameters={
            "type": "object",
            "properties": {
                "query": {
                    "type": "string",
                    "description": "Research query; include venue/year hints inline.",
                },
                "pill": {
                    "type": "string",
                    "description": "Domain pill; defaults to session current_pill.",
                },
                "limit": {
                    "type": "integer",
                    "description": "Max papers per plan (default 15).",
                },
            },
            "required": ["query"],
        },
        execute=_search_papers_v2,
        # 40 papers × ~140 chars/entry (title + venue + year + author + url,
        # NO abstract preview) ≈ 6K. Was 20K with previews — abstracts now
        # live exclusively in .noteweave/papers_found.md; agent `read_file`s
        # if it needs them before download_and_read.
        obs_chars=7000,
    )
