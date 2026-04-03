"""
search/compare_rerankers.py
============================
Head-to-head comparison of 3 reranking strategies:

  1. OpenAI LLM reranker   (gpt-5.4-nano, 10x token budget)
  2. SPECTER2              (allenai/specter2, scientific paper embeddings)
  3. all-MiniLM-L6-v2     (general sentence embeddings)

Runs the same query gen + search + dedup + filter pipeline ONCE,
then forks into 3 reranking branches.

Usage:
    python -m search.compare_rerankers --brief brief.json --top-n 15
    python -m search.compare_rerankers --brief brief.json --output /tmp/comparison.json
"""

from __future__ import annotations

import argparse
import copy
import dataclasses
import json
import logging
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import List

from .config import SearchConfig, load_config
from .models import Paper, ResearchBrief, SearchQuery, SearchResult
from .query_generator import generate_queries
from . import s2_client, arxiv_client, reranker, pipeline
from .embedding_reranker import rerank_by_embedding

logger = logging.getLogger(__name__)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    datefmt="%H:%M:%S",
)


# ---------------------------------------------------------------------------
# Core comparison
# ---------------------------------------------------------------------------

def compare(
    brief: ResearchBrief,
    cfg: SearchConfig | None = None,
    top_n: int = 15,
) -> dict:
    """
    Run one shared retrieval pass, then rerank with all 3 methods.

    Returns:
        {
            "brief": {...},
            "queries": [...],
            "stats": {"fetched": N, "dedup": N, "filtered": N},
            "results": {
                "openai_llm":  [{"rank": 1, "title": ..., "score": ..., ...}, ...],
                "specter2":    [...],
                "all_minilm":  [...],
            }
        }
    """
    if cfg is None:
        cfg = load_config()

    # ----- Step 1: Query generation (shared) -----
    logger.info("=== SHARED: Generating queries ===")
    queries = generate_queries(brief, cfg)
    for q in queries:
        logger.info("  [%s] %s", q.query_type, q.text)

    # ----- Step 2: Search + dedup + filter (shared) -----
    logger.info("=== SHARED: Searching ===")
    all_raw: List[Paper] = []

    if cfg.sources.semantic_scholar:
        for q in queries:
            try:
                results = s2_client.search(
                    query=q.text, api_key=cfg.semantic_scholar_key,
                    filters=cfg.filters, limit=cfg.retrieval.results_per_query,
                )
                all_raw.extend(results)
            except Exception as e:
                logger.warning("S2 failed for %r: %s", q.text, e)

    if cfg.sources.arxiv:
        for q in queries:
            try:
                results = arxiv_client.search(
                    query=q.text, filters=cfg.filters,
                    limit=cfg.retrieval.results_per_query,
                )
                all_raw.extend(results)
            except Exception as e:
                logger.warning("arXiv failed for %r: %s", q.text, e)

    logger.info("Total raw: %d", len(all_raw))

    # Dedup
    unique = pipeline._deduplicate(all_raw)
    logger.info("After dedup: %d", len(unique))

    # Filter
    passed = [p for p in unique if p.passed_filters]
    logger.info("After filters: %d passed", len(passed))

    # ----- Step 3: Fork into 3 rerankers -----
    results = {}

    # (A) OpenAI LLM reranker (batched, 10x tokens)
    logger.info("=== RERANKER 1: OpenAI LLM (gpt-5.4-nano, 40K tokens) ===")
    papers_llm = copy.deepcopy(passed)
    t0 = time.perf_counter()
    ranked_llm = reranker.rerank(papers_llm, brief, cfg, top_n=top_n)
    t_llm = time.perf_counter() - t0
    results["openai_llm"] = {
        "papers": _format_ranked(ranked_llm),
        "time_sec": round(t_llm, 2),
        "model": cfg.reranker.model,
    }
    logger.info("  LLM reranker: %d papers in %.1fs", len(ranked_llm), t_llm)

    # (B) SPECTER2
    logger.info("=== RERANKER 2: SPECTER2 ===")
    papers_specter = copy.deepcopy(passed)
    t0 = time.perf_counter()
    ranked_specter = rerank_by_embedding(
        papers_specter, brief, model_name="allenai/specter2_base", top_n=top_n,
    )
    t_specter = time.perf_counter() - t0
    results["specter2"] = {
        "papers": _format_ranked(ranked_specter),
        "time_sec": round(t_specter, 2),
        "model": "allenai/specter2_base",
    }
    logger.info("  SPECTER2: %d papers in %.1fs", len(ranked_specter), t_specter)

    # (C) all-MiniLM-L6-v2
    logger.info("=== RERANKER 3: all-MiniLM-L6-v2 ===")
    papers_minilm = copy.deepcopy(passed)
    t0 = time.perf_counter()
    ranked_minilm = rerank_by_embedding(
        papers_minilm, brief, model_name="all-MiniLM-L6-v2", top_n=top_n,
    )
    t_minilm = time.perf_counter() - t0
    results["all_minilm"] = {
        "papers": _format_ranked(ranked_minilm),
        "time_sec": round(t_minilm, 2),
        "model": "all-MiniLM-L6-v2",
    }
    logger.info("  all-MiniLM: %d papers in %.1fs", len(ranked_minilm), t_minilm)

    return {
        "brief": brief.to_text_block(),
        "queries": [{"type": q.query_type, "text": q.text} for q in queries],
        "stats": {
            "fetched": len(all_raw),
            "dedup": len(unique),
            "filtered": len(passed),
        },
        "results": results,
    }


# ---------------------------------------------------------------------------
# Pretty print
# ---------------------------------------------------------------------------

def print_comparison(data: dict) -> None:
    """Print a side-by-side summary to stdout."""
    print("\n" + "=" * 80)
    print("  RERANKER COMPARISON")
    print("=" * 80)
    print(f"  Fetched: {data['stats']['fetched']} → Dedup: {data['stats']['dedup']} → Filtered: {data['stats']['filtered']}")
    print()

    for method_name, method_data in data["results"].items():
        papers = method_data["papers"]
        t = method_data["time_sec"]
        model = method_data["model"]
        print(f"─── {method_name.upper()} ({model}) ── {t:.1f}s ───")
        for p in papers[:15]:
            score = p["score"]
            cit = p.get("citations", "N/A")
            year = p.get("year", "?")
            print(f"  #{p['rank']:2d} [{score:6.3f}] ({year}, {cit} cit) {p['title'][:72]}")
        print()

    print("=" * 80)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _format_ranked(papers: List[Paper]) -> List[dict]:
    out = []
    for rank, p in enumerate(papers, 1):
        out.append({
            "rank": rank,
            "title": p.title,
            "score": round(p.rerank_score or 0.0, 4),
            "arxiv_id": p.arxiv_id,
            "year": p.year,
            "citations": p.citation_count,
            "source": p.source,
            "url": p.url or p.pdf_url or "",
            "abstract_preview": (p.abstract[:200] + "…") if p.abstract and len(p.abstract) > 200 else p.abstract,
            "rationale": p.rerank_rationale,
        })
    return out


def _brief_from_file(path: str) -> ResearchBrief:
    with open(path) as f:
        d = json.load(f)
    return ResearchBrief(
        system_description=d.get("system_description", ""),
        primary_metric=d.get("primary_metric", ""),
        current_value=float(d.get("current_value", 0)),
        target_value=float(d.get("target_value", 0)),
        dataset=d.get("dataset", ""),
        tried_so_far=d.get("tried_so_far", ""),
        prior_results=d.get("prior_results", ""),
        hardware=d.get("hardware", ""),
        timeline_days=int(d.get("timeline_days", 14)),
        failure_condition=d.get("failure_condition", ""),
        current_method=d.get("current_method", ""),
        current_library=d.get("current_library", ""),
        domain=d.get("domain", ""),
        falsifiable_question=d.get("falsifiable_question", ""),
    )


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Compare 3 reranking methods head-to-head")
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--brief", metavar="FILE")
    group.add_argument("--system", metavar="TEXT")
    parser.add_argument("--metric", default="")
    parser.add_argument("--current", type=float, default=0.0)
    parser.add_argument("--target", type=float, default=0.0)
    parser.add_argument("--dataset", default="")
    parser.add_argument("--tried", default="")
    parser.add_argument("--prior-results", default="")
    parser.add_argument("--hardware", default="unspecified")
    parser.add_argument("--timeline", type=int, default=14)
    parser.add_argument("--failure", default="")
    parser.add_argument("--method", default="")
    parser.add_argument("--library", default="")
    parser.add_argument("--config", metavar="FILE")
    parser.add_argument("--top-n", type=int, default=15)
    parser.add_argument("--output", metavar="FILE")
    args = parser.parse_args()

    cfg = load_config(args.config)

    if args.brief:
        brief = _brief_from_file(args.brief)
    else:
        brief = ResearchBrief(
            system_description=args.system,
            primary_metric=args.metric,
            current_value=args.current,
            target_value=args.target,
            dataset=args.dataset,
            tried_so_far=args.tried,
            prior_results=args.prior_results,
            hardware=args.hardware,
            timeline_days=args.timeline,
            failure_condition=args.failure,
            current_method=args.method,
            current_library=args.library,
        )

    data = compare(brief, cfg, top_n=args.top_n)
    print_comparison(data)

    out_path = args.output or f"/tmp/reranker_comparison_{datetime.now().strftime('%Y%m%d_%H%M%S')}.json"
    with open(out_path, "w") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)
    print(f"\nFull results saved to: {out_path}")
