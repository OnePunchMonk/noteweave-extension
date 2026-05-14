"""
jobs/research_jobs.py — RQ job functions for the external research API.

Each function runs in an RQ worker (sync entry point, creates its own event
loop). Results are written back to Redis under a job-specific key so the
HTTP handler can poll and return them.

Result schema stored at  research:result:{job_id}  (Redis string, JSON, TTL 10 min):
    {
        "status": "ok" | "error",
        "data": <tool-specific dict>,   # on success
        "error": <str>                  # on failure
    }
"""
from __future__ import annotations

import asyncio
import functools
import json
import logging
import traceback
import uuid
from typing import Any

from core.config import apply_env
from core.logger import configure_logging

log = logging.getLogger(__name__)

_RESULT_TTL = 600  # 10 minutes


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _result_key(job_id: str) -> str:
    return f"research:result:{job_id}"


def _store_result(r, job_id: str, payload: dict) -> None:
    r.set(_result_key(job_id), json.dumps(payload), ex=_RESULT_TTL)


def _run(coro) -> Any:
    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(coro)
    finally:
        loop.close()


# ---------------------------------------------------------------------------
# search_papers
# ---------------------------------------------------------------------------

def job_search_papers(
    job_id: str,
    user_id: str,
    query: str,
    pill: str = "general",
    per_provider: int = 10,
    year_from: int | None = None,
    year_to: int | None = None,
    sort: str = "relevance",
    providers_filter: list[str] | None = None,
    venue: str | None = None,
) -> None:
    apply_env()
    configure_logging()
    from core.redis_client import get_redis_sync
    r = get_redis_sync()

    try:
        async def _run_search():
            from services.search.fusion import fusion_search
            from services.search.fusion.rerank import rerank_papers

            raw = await fusion_search(
                pill=pill,
                query=query,
                per_provider=per_provider,
                year_from=year_from,
                year_to=year_to,
                sort=sort,
                providers_filter=providers_filter or None,
                venue=venue or None,
            )
            if not raw:
                return [], {}

            ranked = await rerank_papers(query, raw, pill=pill)

            papers = []
            providers: dict[str, int] = {}
            for rank, p in enumerate(ranked, 1):
                if hasattr(p, "__dict__"):
                    p = p.__dict__
                authors = p.get("authors") or []
                author_names = [
                    a.get("name") if isinstance(a, dict) else str(a)
                    for a in authors
                ]
                src = p.get("source") or "unknown"
                providers[src] = providers.get(src, 0) + 1
                papers.append({
                    "title": p.get("title", ""),
                    "authors": [n for n in author_names if n][:10],
                    "year": p.get("publication_year"),
                    "abstract": (p.get("abstract") or "")[:800],
                    "arxiv_id": p.get("arxiv_id"),
                    "doi": p.get("doi"),
                    "url": p.get("url"),
                    "pdf_url": p.get("pdf_url"),
                    "source": src,
                    "citation_count": p.get("citation_count") or 0,
                    "venue": p.get("venue") or None,
                    "rank": rank,
                })
            return papers, providers

        papers, providers = _run(_run_search())
        _store_result(r, job_id, {
            "status": "ok",
            "data": {"papers": papers, "total": len(papers), "providers": providers},
        })

    except Exception as e:
        log.error("job_search_papers failed", exc_info=True)
        _store_result(r, job_id, {"status": "error", "error": f"{type(e).__name__}: {e}"})


# ---------------------------------------------------------------------------
# search_papers_v2 — paperclip (gxl.ai) + Tavily venue fallback
# ---------------------------------------------------------------------------

def job_search_papers_v2(
    job_id: str,
    user_id: str,
    query: str,
    pill: str = "general",
    limit: int = 15,
) -> None:
    """Paperclip-backed search. Mirrors job_search_papers' result envelope
    so the external skills API can swap implementations without callers
    noticing.

    Result data shape:
        {"papers": [{title, authors, year, venue, doi, arxiv_id, url,
                    pdf_url, source, citation_count}, ...],
         "total": int,
         "providers": {"paperclip": N, "web": M},
         "rationale": "<router rationale>"}
    """
    apply_env()
    configure_logging()
    from core.redis_client import get_redis_sync
    r = get_redis_sync()

    try:
        async def _run_search() -> dict:
            from services.search.paperclip_router import plan_query, split_plans
            from services.search import paperclip_client
            from services.search.config import load_config as _load_search_cfg
            from services.search.models import ResearchBrief
            from services.search.query_generator import generate_queries
            from services.tools.web import _tavily_general
            from services.tools.exploration_tools import (
                _paperclip_to_found_dict,
                _web_result_to_found_dict,
            )

            # Stage 1: expand the raw query into 8 MECE typed sub-queries
            # using the research-strategy prompt
            # (services.agents.prompts.search.query_generator). The brief
            # is intentionally thin — paperclip enters with a freeform
            # query, not a structured 10-pointer.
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
                # Carry ContextVars (Portkey trace_id, BYOK keys, etc.)
                # across the threadpool boundary — without this snapshot
                # the executor thread would generate its own trace_id.
                import contextvars
                _ctx = contextvars.copy_context()
                mece_queries = await loop.run_in_executor(
                    None,
                    lambda: _ctx.run(generate_queries, brief, search_cfg),
                )
                expanded = [q.text for q in mece_queries if q.text.strip()]
            except Exception as e:
                log.warning(
                    "query_generator failed (%s); falling back to raw query",
                    e,
                )
                mece_queries = []
                expanded = [query]

            # Stage 2: route each expanded query through paperclip_router
            # and fan out all plans concurrently.
            router_outputs = await asyncio.gather(
                *[plan_query(q) for q in expanded],
                return_exceptions=True,
            )
            plans: list[dict] = []
            rationales: list[str] = []
            for q, out in zip(expanded, router_outputs):
                if isinstance(out, Exception):
                    log.warning("plan_query failed for %r: %s", q, out)
                    continue
                sub_plans, sub_rationale = out
                plans.extend(sub_plans)
                if sub_rationale:
                    rationales.append(f"[{q}] {sub_rationale}")
            rationale = " | ".join(rationales)

            paperclip_plans, web_plans = split_plans(plans)
            for pl in paperclip_plans:
                if pl.get("op") == "search":
                    pl.setdefault("limit", int(limit))

            async def _run_web() -> list[dict]:
                if not web_plans:
                    return []
                loop = asyncio.get_event_loop()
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
                hits: list[dict] = []
                seen: set[str] = set()
                for sub in sub_results:
                    if isinstance(sub, Exception):
                        continue
                    for x in (sub or []):
                        url = (x.get("url") or "").strip()
                        if not url or url in seen:
                            continue
                        seen.add(url)
                        hits.append(x)
                return hits

            paperclip_papers, web_hits = await asyncio.gather(
                paperclip_client.fanout(paperclip_plans),
                _run_web(),
            )

            pc_dicts = [_paperclip_to_found_dict(p) for p in paperclip_papers]
            web_dicts = [_web_result_to_found_dict(x) for x in web_hits
                         if (x.get("title") or "").strip()]

            # Dedup across streams
            merged: list[dict] = []
            seen_keys: set[str] = set()
            for d in pc_dicts + web_dicts:
                k = d.get("dedup_key") or ""
                if not k or k in seen_keys:
                    continue
                seen_keys.add(k)
                merged.append(d)

            # Re-rank: insertion order already favors paperclip's RRF order
            for rank, p in enumerate(merged, 1):
                p["rank"] = rank
                # Strip internal fields the public API shouldn't expose
                p.pop("dedup_key", None)

            return {
                "papers": merged,
                "total": len(merged),
                "providers": {
                    "paperclip": len(pc_dicts),
                    "web": len(web_dicts),
                },
                "rationale": rationale,
            }

        data = _run(_run_search())
        _store_result(r, job_id, {"status": "ok", "data": data})

    except Exception as e:
        log.error("job_search_papers_v2 failed", exc_info=True)
        _store_result(r, job_id, {"status": "error", "error": f"{type(e).__name__}: {e}"})


# ---------------------------------------------------------------------------
# fetch_paper_pdf
# ---------------------------------------------------------------------------

def job_fetch_paper_pdf(
    job_id: str,
    user_id: str,
    arxiv_id: str | None = None,
    doi: str | None = None,
    pdf_url: str | None = None,
    title: str | None = None,
    url: str | None = None,
) -> None:
    apply_env()
    configure_logging()
    from core.redis_client import get_redis_sync
    r = get_redis_sync()

    try:
        async def _run_fetch():
            from services.search.models import Paper, PaperRecord
            from services.search.download_manager import DownloadManager
            from services.search.config import load_config as load_search_config
            import pymupdf  # type: ignore
            import requests as _req
            from pathlib import Path

            paper = Paper(
                paper_id=arxiv_id or doi or title or "",
                title=title or "",
                arxiv_id=arxiv_id,
                doi=doi,
                url=url,
                pdf_url=pdf_url,
                abstract="",
                authors=[],
            )

            cfg = load_search_config()
            # API fetch has no size cap — stream large PDFs directly to disk
            cfg.downloads.pdf_max_size_mb = 200
            dm = DownloadManager(cfg)
            slug = PaperRecord.slug_from_title(paper.title) if paper.title else (
                arxiv_id or (doi or "").replace("/", "_") or "unknown"
            )
            cached = dm.is_pdf_downloaded(slug)

            loop = asyncio.get_event_loop()
            record: PaperRecord = await loop.run_in_executor(
                None, functools.partial(dm.ensure_paper, paper, "api")
            )

            # If DownloadManager still failed (e.g. arxiv_id was known but size
            # cap killed it before our patch took effect on this cached record),
            # stream-download directly as a fallback.
            pdf_path = Path(dm.base_dir) / slug / "paper.pdf"
            if not pdf_path.exists():
                candidate_urls = []
                if pdf_url:
                    candidate_urls.append(pdf_url)
                if arxiv_id:
                    candidate_urls.append(f"https://arxiv.org/pdf/{arxiv_id}.pdf")
                if url and url not in candidate_urls:
                    candidate_urls.append(url)

                def _stream_download(dest: Path, urls: list[str]) -> bool:
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    for u in urls:
                        try:
                            resp = _req.get(u, stream=True, timeout=120,
                                           headers={"User-Agent": "ResXiv-Bot/1.0"},
                                           allow_redirects=True)
                            if resp.status_code == 200:
                                ct = resp.headers.get("content-type", "")
                                # Check first chunk is PDF magic bytes
                                first = b""
                                with dest.open("wb") as f:
                                    for chunk in resp.iter_content(65536):
                                        if not first:
                                            first = chunk[:4]
                                        f.write(chunk)
                                if first.startswith(b"%PDF"):
                                    return True
                                dest.unlink(missing_ok=True)
                        except Exception as e:
                            log.warning("stream_download failed %s: %s", u, e)
                    return False

                await loop.run_in_executor(
                    None, functools.partial(_stream_download, pdf_path, candidate_urls)
                )

            text = ""
            if pdf_path.exists():
                def _extract(path: Path) -> str:
                    doc = pymupdf.open(str(path))
                    pages = [page.get_text() for page in doc]
                    doc.close()
                    return "\n".join(pages)
                try:
                    text = await loop.run_in_executor(None, _extract, pdf_path)
                except Exception:
                    text = ""

            if not text:
                text = record.abstract or ""

            return {
                "title": record.title or title or "",
                "text": text,
                "arxiv_id": record.arxiv_id or arxiv_id,
                "doi": record.doi or doi,
                "pdf_url": record.pdf_url or pdf_url,
                "cached": cached,
                "chars": len(text),
            }

        result = _run(_run_fetch())
        _store_result(r, job_id, {"status": "ok", "data": result})

    except Exception as e:
        log.error("job_fetch_paper_pdf failed", exc_info=True)
        _store_result(r, job_id, {"status": "error", "error": f"{type(e).__name__}: {e}"})


# ---------------------------------------------------------------------------
# deep_analyze_paper
# ---------------------------------------------------------------------------

def job_deep_analyze_paper(
    job_id: str,
    user_id: str,
    text: str,
    title: str = "",
    domain: str = "auto",
    pill: str = "",
) -> None:
    apply_env()
    configure_logging()
    from core.redis_client import get_redis_sync
    r = get_redis_sync()

    try:
        async def _run_analyze():
            from services.agents.tools_e3 import _text_to_sections, _format_review
            from services.deep_analysis.analyzer import analyze_paper

            persona_override = None
            if pill:
                try:
                    from services.search.fusion.personas import persona_for_pill
                    persona_override = persona_for_pill(pill)
                except Exception:
                    pass

            paper_json = _text_to_sections(text)
            loop = asyncio.get_event_loop()
            result = await loop.run_in_executor(
                None,
                functools.partial(
                    analyze_paper,
                    paper_json,
                    domain=domain,
                    persona_override=persona_override,
                ),
            )
            return {
                "title": title,
                "review": _format_review(result),
                "domain": domain,
                "pill": pill,
            }

        result = _run(_run_analyze())
        _store_result(r, job_id, {"status": "ok", "data": result})

    except Exception as e:
        log.error("job_deep_analyze_paper failed", exc_info=True)
        _store_result(r, job_id, {"status": "error", "error": f"{type(e).__name__}: {e}"})


# ---------------------------------------------------------------------------
# search_datasets
# ---------------------------------------------------------------------------

def job_search_datasets(job_id: str, user_id: str, query: str) -> None:
    apply_env()
    configure_logging()
    from core.redis_client import get_redis_sync
    r = get_redis_sync()

    try:
        from services.tools.dataset_utils import _tavily_search, _parse_dataset_results

        raw = _tavily_search(f"machine learning dataset {query}", 8)
        datasets = _parse_dataset_results(raw)

        _store_result(r, job_id, {
            "status": "ok",
            "data": {
                "datasets": datasets,
                "total": len(datasets),
            },
        })

    except Exception as e:
        log.error("job_search_datasets failed", exc_info=True)
        _store_result(r, job_id, {"status": "error", "error": f"{type(e).__name__}: {e}"})


# ---------------------------------------------------------------------------
# deep_analyze_batch
# ---------------------------------------------------------------------------

def job_deep_analyze_batch(
    job_id: str,
    user_id: str,
    papers: list[dict],  # each: {title, text, pill?, domain?}
) -> None:
    """Run E3 on multiple papers concurrently. Returns list of {title, review}."""
    apply_env()
    configure_logging()
    from core.redis_client import get_redis_sync
    r = get_redis_sync()

    try:
        async def _run_batch():
            from services.agents.tools_e3 import _text_to_sections, _format_review
            from services.deep_analysis.analyzer import analyze_paper

            async def _one(paper: dict) -> dict:
                title = paper.get("title", "")
                text = paper.get("text", "")
                domain = paper.get("domain", "auto")
                pill = paper.get("pill", "")

                if not text:
                    return {"title": title, "review": "", "error": "no text"}

                persona_override = None
                if pill:
                    try:
                        from services.search.fusion.personas import persona_for_pill
                        persona_override = persona_for_pill(pill)
                    except Exception:
                        pass

                paper_json = _text_to_sections(text)
                loop = asyncio.get_event_loop()
                try:
                    result = await loop.run_in_executor(
                        None,
                        functools.partial(
                            analyze_paper,
                            paper_json,
                            domain=domain,
                            persona_override=persona_override,
                        ),
                    )
                    return {"title": title, "review": _format_review(result)}
                except Exception as e:
                    return {"title": title, "review": "", "error": str(e)}

            return await asyncio.gather(*[_one(p) for p in papers])

        results = _run(_run_batch())
        _store_result(r, job_id, {
            "status": "ok",
            "data": {"results": list(results), "total": len(results)},
        })

    except Exception as e:
        log.error("job_deep_analyze_batch failed", exc_info=True)
        _store_result(r, job_id, {"status": "error", "error": f"{type(e).__name__}: {e}"})


# ---------------------------------------------------------------------------
# write_instructions  (stateless: caller passes papers + analyses + brief)
# ---------------------------------------------------------------------------

def job_write_instructions(
    job_id: str,
    user_id: str,
    brief: dict,
    papers: list[dict],   # each: {title, abstract, authors, year, citation_count, arxiv_id, url, analysis_text}
) -> None:
    apply_env()
    configure_logging()
    from core.redis_client import get_redis_sync
    r = get_redis_sync()

    try:
        async def _run_instructions():
            from services.search.models import ResearchBrief, PaperRecord
            from services.recommender.engine import RecommenderEngine
            from services.llm.client import LLM
            from services.llm.config import load_config as _load_app_config

            # Validate that analyses are present
            has_analysis = any(p.get("analysis_text") for p in papers)
            if not has_analysis:
                raise ValueError("At least one paper must have analysis_text (from deep_analyze_paper).")

            brief_obj = ResearchBrief(
                system_description=brief.get("system_description", ""),
                primary_metric=brief.get("primary_metric", "performance"),
                current_value=float(brief.get("current_value", 0.0)),
                target_value=float(brief.get("target_value", 0.0)),
                dataset=brief.get("dataset", ""),
                tried_so_far=brief.get("tried_so_far", ""),
                prior_results=brief.get("prior_results", ""),
                hardware=brief.get("hardware", "1x GPU"),
                timeline_days=int(brief.get("timeline_days", 14)),
                failure_condition=brief.get("failure_condition", "No improvement"),
            )
            for field in ("current_method", "current_library", "domain", "falsifiable_question"):
                if brief.get(field):
                    setattr(brief_obj, field, brief[field])

            brief_text = brief_obj.to_text_block()

            papers_for_rec = [
                {
                    "title": p.get("title", ""),
                    "slug": PaperRecord.slug_from_title(p.get("title", "")),
                    "authors": p.get("authors", []),
                    "year": p.get("year"),
                    "citation_count": p.get("citation_count", 0),
                    "abstract": p.get("abstract", ""),
                    "arxiv_id": p.get("arxiv_id", ""),
                    "url": p.get("url", ""),
                    "analysis_text": p.get("analysis_text", ""),
                }
                for p in papers
            ]

            app_config = _load_app_config()
            # Use the recommendation model from app config.
            rec_llm_cfg = app_config.recommendation.llm
            llm = LLM(
                model=rec_llm_cfg.model,
                temperature=rec_llm_cfg.temperature,
                max_tokens=rec_llm_cfg.max_tokens,
            )
            engine = RecommenderEngine(llm)
            session_id = str(uuid.uuid4())

            loop = asyncio.get_event_loop()
            result = await loop.run_in_executor(
                None,
                functools.partial(engine.recommend, brief_text, papers_for_rec, session_id),
            )
            return result.get("plan_markdown", "")

        instructions_md = _run(_run_instructions())
        _store_result(r, job_id, {
            "status": "ok",
            "data": {"instructions_md": instructions_md},
        })

    except Exception as e:
        log.error("job_write_instructions failed", exc_info=True)
        _store_result(r, job_id, {"status": "error", "error": f"{type(e).__name__}: {e}"})
