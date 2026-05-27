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

Surfaced jobs (called by routes/research.py):
    job_search_papers_v2     ← POST /research/search
    job_deep_analyze_paper   ← POST /research/e3_review
    job_deep_analyze_batch   ← POST /research/e3_review_batch
"""
from __future__ import annotations

import asyncio
import functools
import json
import logging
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
# search_papers_v2 — paperclip (gxl.ai) + Tavily venue fallback
# ---------------------------------------------------------------------------

def job_search_papers_v2(
    job_id: str,
    user_id: str,
    query: str,
    pill: str = "general",
    limit: int = 15,
) -> None:
    """Paperclip-backed search backing POST /research/search.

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

            buckets = split_plans(plans)
            for pl in buckets["paperclip"]:
                if pl.get("op") == "search":
                    pl.setdefault("limit", int(limit))

            async def _run_openreview() -> list[dict]:
                if not buckets["openreview"]:
                    return []
                from services.search import openreview_client
                return await openreview_client.fanout_openreview(buckets["openreview"])

            async def _run_anthology() -> list[dict]:
                if not buckets["anthology"]:
                    return []
                from services.search import anthology_client
                return await anthology_client.fanout_anthology(buckets["anthology"])

            async def _run_cvf() -> list[dict]:
                if not buckets["cvf"]:
                    return []
                from services.search import cvf_client
                return await cvf_client.fanout_cvf(buckets["cvf"])

            async def _run_fda() -> list[dict]:
                if not buckets["fda"]:
                    return []
                from services.search import fda_client
                return await fda_client.fanout_fda(buckets["fda"])

            async def _run_web() -> list[dict]:
                if not buckets["web"]:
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
                    for pl in buckets["web"]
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

            (
                paperclip_papers, web_hits, openreview_papers,
                anthology_papers, cvf_papers, fda_papers,
            ) = await asyncio.gather(
                paperclip_client.fanout(buckets["paperclip"]),
                _run_web(),
                _run_openreview(),
                _run_anthology(),
                _run_cvf(),
                _run_fda(),
            )

            pc_dicts = [_paperclip_to_found_dict(p) for p in paperclip_papers]
            or_dicts = [_paperclip_to_found_dict(p) for p in openreview_papers]
            an_dicts = [_paperclip_to_found_dict(p) for p in anthology_papers]
            cv_dicts = [_paperclip_to_found_dict(p) for p in cvf_papers]
            fd_dicts = [_paperclip_to_found_dict(p) for p in fda_papers]
            web_dicts = [_web_result_to_found_dict(x) for x in web_hits
                         if (x.get("title") or "").strip()]

            # Dedup across streams. Paperclip first (richest metadata),
            # venue-specific backends next, web last.
            merged: list[dict] = []
            seen_keys: set[str] = set()
            for d in pc_dicts + or_dicts + an_dicts + cv_dicts + fd_dicts + web_dicts:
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
                    "openreview": len(or_dicts),
                    "anthology": len(an_dicts),
                    "cvf": len(cv_dicts),
                    "fda": len(fd_dicts),
                    "web": len(web_dicts),
                },
                "rationale": rationale,
            }

        data = _run(_run_search())
        try:
            from core.quota import increment_web_searches_sync
            increment_web_searches_sync(user_id)
        except Exception:
            log.warning("web-search credit increment failed", exc_info=True)
        _store_result(r, job_id, {"status": "ok", "data": data})

    except Exception as e:
        log.error("job_search_papers_v2 failed", exc_info=True)
        _store_result(r, job_id, {"status": "error", "error": f"{type(e).__name__}: {e}"})


# ---------------------------------------------------------------------------
# deep_analyze_paper
# ---------------------------------------------------------------------------

def job_deep_analyze_paper(
    job_id: str,
    user_id: str,
    text: str = "",
    pdf_b64: str | None = None,
    title: str = "",
    domain: str = "auto",
    pill: str = "",
) -> None:
    """Backs POST /research/e3_review.

    Caller supplies EITHER pre-extracted `text` OR a base64-encoded PDF in
    `pdf_b64` (validated at the route layer; this job trusts the contract).
    When `pdf_b64` is set, we write to a NamedTemporaryFile and run
    pymupdf4llm — same extractor the WS chat path uses
    (services/search/pdf_extract.py), so REST output matches what users see
    in the chat UI.
    """
    apply_env()
    configure_logging()
    from core.redis_client import get_redis_sync
    r = get_redis_sync()

    try:
        # If a PDF came in, extract once before any LLM call. Doing it
        # here (RQ worker) instead of the route keeps the HTTP handler
        # async-only and lets the 50 MB worst case run on a worker, not
        # the uvicorn loop.
        if pdf_b64:
            import base64
            import tempfile
            from pathlib import Path
            from services.search.pdf_extract import extract_paper_text

            pdf_bytes = base64.b64decode(pdf_b64)
            with tempfile.NamedTemporaryFile(
                suffix=".pdf", delete=False
            ) as tmp:
                tmp.write(pdf_bytes)
                tmp_path = Path(tmp.name)
            try:
                extracted = extract_paper_text(tmp_path)
            finally:
                tmp_path.unlink(missing_ok=True)
            if not extracted.strip():
                _store_result(r, job_id, {
                    "status": "error",
                    "error": "Could not extract text from PDF (empty after pymupdf4llm).",
                })
                return
            text = extracted

        if not text or not text.strip():
            _store_result(r, job_id, {
                "status": "error",
                "error": "No text to analyze. Provide either `text` or `file` (PDF).",
            })
            return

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
        # Meter the deep-analysis credit on success. Mirrors the WS path
        # (run_e3_critic at services/agents/tools_e3.py:142) which calls
        # this same helper. Sync — uses its own psycopg2 connection, safe
        # from the RQ worker. PAYG overage rows are written inside.
        try:
            from core.quota import increment_analyses_sync
            increment_analyses_sync(user_id)
        except Exception:
            log.warning("analyses-credit increment failed", exc_info=True)
        _store_result(r, job_id, {"status": "ok", "data": result})

    except Exception as e:
        log.error("job_deep_analyze_paper failed", exc_info=True)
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
        # One credit per successful paper (no charge for ones that failed
        # or had no text). Single bulk increment is cheaper than N round
        # trips; PAYG zone math inside increment_analyses_sync handles
        # multi-unit overage correctly.
        try:
            ok_count = sum(1 for x in results if x and not x.get("error") and x.get("review"))
            if ok_count > 0:
                from core.quota import increment_analyses_sync
                increment_analyses_sync(user_id, n=ok_count)
        except Exception:
            log.warning("analyses-credit batch increment failed", exc_info=True)
        _store_result(r, job_id, {
            "status": "ok",
            "data": {"results": list(results), "total": len(results)},
        })

    except Exception as e:
        log.error("job_deep_analyze_batch failed", exc_info=True)
        _store_result(r, job_id, {"status": "error", "error": f"{type(e).__name__}: {e}"})

