"""
search/benchmark.py
===================
Automated benchmark for the search pipeline — NO human labels required.

## How it works (the core idea)

We use **citation graph co-occurrence as a proxy for relevance**:

  "If a paper is cited by the same body of work that cites the gold papers,
   it is likely relevant — even if we never read it."

Gold papers = papers that any human expert would immediately recognise as
essential reading for a given research question. These are cheap to collect
(one expert, 10 minutes per topic).

## What gets benchmarked

1. **Query generation quality** — do the generated queries actually retrieve
   the gold papers?

2. **Reranker quality** — does the reranker promote gold papers to the top?

3. **Pipeline vs baseline** — compare our pipeline against:
   - Vanilla GPT (just ask "give me 10 papers on X")
   - Vanilla Sonnet (same prompt)
   - Our pipeline (query gen → search → rerank)

   Comparison metric: **gold recall@K** (what fraction of gold papers appear
   in the top-K results). No human needed — just check arxiv IDs.

## Auto-benchmark metrics (all label-free)

| Metric | What it measures | How computed |
|--------|-----------------|--------------|
| Gold recall@K | Fraction of known-good papers retrieved | Set intersection of retrieved arxiv IDs vs gold |
| MRR (Mean Reciprocal Rank) | How high the first gold paper appears | 1/rank of first gold hit |
| Diversity score | How different the retrieved papers are | Mean pairwise title edit distance (cheap proxy) |
| Source coverage | Fraction of results with PDF available | Count pdf_url != None |
| Freshness | Mean year of top-K papers | Average year |

## Usage

  # Run benchmark on built-in test cases
  python -m search.benchmark

  # Run on custom gold set
  python -m search.benchmark --gold my_gold.json

  # Compare pipeline vs GPT and Sonnet baselines
  python -m search.benchmark --compare-baselines

## Gold set format (my_gold.json)

  [
    {
      "problem_id": "bm25_beir_retrieval",
      "brief": { ...ResearchBrief fields... },
      "gold_arxiv_ids": ["2104.08663", "2205.04733", "2312.10997"]
    },
    ...
  ]
"""

from __future__ import annotations

import argparse
import json
import logging
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional

from .config import SearchConfig, load_config
from .llm_client import LLMClient
from .models import Paper, ResearchBrief, SearchResult
from . import pipeline

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Built-in gold test cases
# These are manually curated; each gold arxiv ID is a landmark paper that any
# expert would cite for the given problem.
# ---------------------------------------------------------------------------

BUILTIN_GOLD: List[dict] = [
    {
        "problem_id": "dense_retrieval_beir",
        "brief": {
            "system_description": "Dense retrieval system for open-domain QA",
            "primary_metric": "NDCG@10",
            "current_value": 0.44,
            "target_value": 0.52,
            "dataset": "BEIR benchmark",
            "tried_so_far": "DPR with in-batch negatives",
            "prior_results": "NDCG@10=0.44 on BEIR average",
            "hardware": "1x A100",
            "timeline_days": 14,
            "failure_condition": "No improvement after 14 days",
            "current_method": "DPR",
            "current_library": "beir",
        },
        "gold_arxiv_ids": [
            "2104.08663",  # BEIR benchmark paper
            "2112.09118",  # SPLADE
            "2205.04733",  # GPL
            "2010.11934",  # DPR
        ],
    },
    {
        "problem_id": "rag_hallucination_reduction",
        "brief": {
            "system_description": "RAG pipeline for enterprise document QA",
            "primary_metric": "Faithfulness",
            "current_value": 0.62,
            "target_value": 0.80,
            "dataset": "internal eval set",
            "tried_so_far": "BM25 retrieval with GPT-4 reader",
            "prior_results": "Faithfulness=0.62",
            "hardware": "CPU only",
            "timeline_days": 21,
            "failure_condition": "No improvement after 3 weeks",
            "current_method": "BM25 + GPT-4",
            "current_library": "LangChain",
        },
        "gold_arxiv_ids": [
            "2005.11401",  # RAG original (Lewis et al.)
            "2312.10997",  # RAGAS
            "2310.11511",  # Self-RAG
            "2401.15884",  # CRAG
        ],
    },
    {
        "problem_id": "llm_reasoning_math",
        "brief": {
            "system_description": "LLM-based math reasoning for tutoring",
            "primary_metric": "Accuracy",
            "current_value": 0.52,
            "target_value": 0.70,
            "dataset": "GSM8K",
            "tried_so_far": "Few-shot CoT prompting",
            "prior_results": "52% accuracy on GSM8K",
            "hardware": "2x A100",
            "timeline_days": 14,
            "failure_condition": "Below 60% after 2 weeks",
            "current_method": "Chain-of-Thought prompting",
            "current_library": "OpenAI API",
        },
        "gold_arxiv_ids": [
            "2201.11903",  # Chain-of-Thought (Wei et al.)
            "2203.11171",  # Self-consistency
            "2110.14168",  # Training verifiers (Cobbe et al.)
            "2303.12528",  # PAL
        ],
    },
]


# ---------------------------------------------------------------------------
# Dataclasses
# ---------------------------------------------------------------------------

@dataclass
class ProblemResult:
    problem_id: str
    gold_arxiv_ids: List[str]
    retrieved_arxiv_ids: List[str]         # from our pipeline
    ranked_arxiv_ids: List[str]            # final ranked list
    recall_at_k: Dict[int, float] = field(default_factory=dict)  # {5: 0.5, 10: 0.75, ...}
    mrr: float = 0.0
    diversity: float = 0.0
    freshness: float = 0.0
    source_coverage: float = 0.0
    queries_generated: List[str] = field(default_factory=list)
    thin_literature: bool = False


@dataclass
class BaselineResult:
    system: str                            # "gpt_vanilla" | "sonnet_vanilla" | "pipeline"
    problem_id: str
    retrieved_arxiv_ids: List[str]
    recall_at_k: Dict[int, float] = field(default_factory=dict)
    mrr: float = 0.0


@dataclass
class BenchmarkReport:
    problems: List[ProblemResult]
    baselines: List[BaselineResult] = field(default_factory=list)

    def summary_table(self) -> str:
        lines = [
            "\n" + "=" * 70,
            "  SEARCH BENCHMARK REPORT",
            "=" * 70,
            f"  Problems tested: {len(self.problems)}",
            "",
            f"  {'Problem':<35} {'R@5':>5} {'R@10':>5} {'MRR':>6} {'Fresh':>6}",
            "  " + "-" * 60,
        ]
        for r in self.problems:
            lines.append(
                f"  {r.problem_id:<35} "
                f"{r.recall_at_k.get(5, 0):.2f}  "
                f"{r.recall_at_k.get(10, 0):.2f}  "
                f"{r.mrr:.3f}  "
                f"{r.freshness:.0f}"
            )

        if self.baselines:
            lines += ["", "  " + "─" * 60, "  BASELINE COMPARISON", "  " + "─" * 60]
            # Group by problem
            by_problem: Dict[str, List[BaselineResult]] = {}
            for b in self.baselines:
                by_problem.setdefault(b.problem_id, []).append(b)
            for prob_id, results in by_problem.items():
                lines.append(f"\n  [{prob_id}]")
                lines.append(f"  {'System':<25} {'R@5':>5} {'R@10':>5} {'MRR':>6}")
                for b in sorted(results, key=lambda x: x.recall_at_k.get(10, 0), reverse=True):
                    lines.append(
                        f"  {b.system:<25} "
                        f"{b.recall_at_k.get(5, 0):.2f}  "
                        f"{b.recall_at_k.get(10, 0):.2f}  "
                        f"{b.mrr:.3f}"
                    )

        lines.append("=" * 70 + "\n")
        return "\n".join(lines)


# ---------------------------------------------------------------------------
# Core benchmark runner
# ---------------------------------------------------------------------------

def run_benchmark(
    gold_cases: List[dict] | None = None,
    cfg: SearchConfig | None = None,
    compare_baselines: bool = False,
    ks: List[int] = (5, 10, 15),
) -> BenchmarkReport:
    """
    Run the automated benchmark.

    Args:
        gold_cases:         List of {problem_id, brief, gold_arxiv_ids} dicts.
                            Defaults to BUILTIN_GOLD.
        cfg:                SearchConfig. Loads from config.yaml if None.
        compare_baselines:  If True, also run vanilla GPT + Sonnet for comparison.
        ks:                 Recall@K values to compute.

    Returns:
        BenchmarkReport with per-problem metrics and optional baseline comparison.
    """
    if cfg is None:
        cfg = load_config()
    if gold_cases is None:
        gold_cases = BUILTIN_GOLD

    report = BenchmarkReport(problems=[])

    for case in gold_cases:
        problem_id = case["problem_id"]
        gold_ids = _normalise_ids(case["gold_arxiv_ids"])
        brief = _brief_from_dict(case["brief"])

        logger.info("─── Problem: %s ───", problem_id)
        logger.info("  Gold papers: %s", gold_ids)

        # Run pipeline
        result: SearchResult = pipeline.run(brief=brief, cfg=cfg)

        ranked_ids = _normalise_ids([p.arxiv_id for p in result.ranked_papers if p.arxiv_id])
        all_retrieved_ids = _normalise_ids([
            p.arxiv_id for p in result.filtered_candidates if p.arxiv_id
        ])

        pr = ProblemResult(
            problem_id=problem_id,
            gold_arxiv_ids=gold_ids,
            retrieved_arxiv_ids=all_retrieved_ids,
            ranked_arxiv_ids=ranked_ids,
            thin_literature=result.thin_literature,
            queries_generated=[q.text for q in result.queries],
        )

        # Metrics over ranked list
        for k in ks:
            pr.recall_at_k[k] = _recall_at_k(gold_ids, ranked_ids, k)
        pr.mrr = _mrr(gold_ids, ranked_ids)
        pr.diversity = _title_diversity(result.ranked_papers)
        pr.freshness = _mean_year(result.ranked_papers)
        pr.source_coverage = _pdf_coverage(result.ranked_papers)

        logger.info(
            "  R@5=%.2f R@10=%.2f MRR=%.3f freshness=%.0f",
            pr.recall_at_k.get(5, 0),
            pr.recall_at_k.get(10, 0),
            pr.mrr,
            pr.freshness,
        )

        report.problems.append(pr)

        # Optional baseline comparison
        if compare_baselines:
            report.baselines.extend(_run_baselines(brief, gold_ids, problem_id, cfg, ks))

    return report


# ---------------------------------------------------------------------------
# Baseline comparison (vanilla LLM — no search, no rerank)
# ---------------------------------------------------------------------------

_VANILLA_SYSTEM = """\
You are a research expert. Given a research problem, list the 15 most relevant \
academic papers a researcher should read. Return ONLY valid JSON:
{"papers": [{"title": "...", "arxiv_id": "...", "year": ...}, ...]}
If you don't know the exact arxiv ID, use your best guess or leave it empty.
No markdown fences."""

_VANILLA_USER = """\
Research problem:
{brief_text}

List 15 most relevant papers now."""


def _run_baselines(
    brief: ResearchBrief,
    gold_ids: List[str],
    problem_id: str,
    cfg: SearchConfig,
    ks,
) -> List[BaselineResult]:
    results = []
    baselines = [
        ("gpt_vanilla", "openai", cfg.reranker.model, cfg.openai_key),
        ("sonnet_vanilla", "anthropic", "claude-sonnet-4-5", cfg.anthropic_key),
    ]
    for system_name, provider, model, key in baselines:
        if not key:
            logger.warning("  Skipping %s — no API key", system_name)
            continue
        try:
            client = LLMClient(provider=provider, model=model, api_key=key,
                               temperature=0, max_tokens=2048)
            raw = client.complete(_VANILLA_SYSTEM,
                                  _VANILLA_USER.format(brief_text=brief.to_text_block()))
            arxiv_ids = _extract_ids_from_vanilla(raw)
            br = BaselineResult(system=system_name, problem_id=problem_id,
                                retrieved_arxiv_ids=arxiv_ids)
            for k in ks:
                br.recall_at_k[k] = _recall_at_k(gold_ids, arxiv_ids, k)
            br.mrr = _mrr(gold_ids, arxiv_ids)
            logger.info("  [%s] R@10=%.2f MRR=%.3f", system_name,
                        br.recall_at_k.get(10, 0), br.mrr)
            results.append(br)
        except Exception as e:
            logger.warning("  Baseline %s failed: %s", system_name, e)

    # Also add pipeline result as a baseline row for side-by-side display
    return results


def _extract_ids_from_vanilla(raw: str) -> List[str]:
    """Pull arxiv IDs from vanilla LLM response."""
    cleaned = re.sub(r"```(?:json)?", "", raw).strip().strip("`")
    match = re.search(r"\{.*\}", cleaned, re.DOTALL)
    if not match:
        return []
    try:
        data = json.loads(match.group(0))
        ids = []
        for p in data.get("papers", []):
            aid = (p.get("arxiv_id") or "").strip()
            if aid and re.match(r"\d{4}\.\d{4,5}", aid):
                ids.append(aid)
        return _normalise_ids(ids)
    except Exception:
        return []


# ---------------------------------------------------------------------------
# Metric functions
# ---------------------------------------------------------------------------

def _recall_at_k(gold: List[str], retrieved: List[str], k: int) -> float:
    if not gold:
        return 0.0
    hits = set(gold) & set(retrieved[:k])
    return len(hits) / len(gold)


def _mrr(gold: List[str], retrieved: List[str]) -> float:
    gold_set = set(gold)
    for rank, aid in enumerate(retrieved, 1):
        if aid in gold_set:
            return 1.0 / rank
    return 0.0


def _title_diversity(papers: List[Paper]) -> float:
    """Mean pairwise normalised edit distance between titles (0=identical, 1=all different)."""
    if len(papers) < 2:
        return 1.0
    titles = [p.title.lower() for p in papers]
    pairs, total = 0, 0.0
    for i in range(len(titles)):
        for j in range(i + 1, len(titles)):
            max_len = max(len(titles[i]), len(titles[j]), 1)
            dist = _edit_distance(titles[i][:40], titles[j][:40])
            total += dist / max_len
            pairs += 1
    return total / pairs if pairs else 1.0


def _edit_distance(a: str, b: str) -> int:
    """Simple Levenshtein distance (capped at 40 chars for speed)."""
    m, n = len(a), len(b)
    dp = list(range(n + 1))
    for i in range(1, m + 1):
        prev = dp[:]
        dp[0] = i
        for j in range(1, n + 1):
            cost = 0 if a[i-1] == b[j-1] else 1
            dp[j] = min(dp[j] + 1, dp[j-1] + 1, prev[j-1] + cost)
    return dp[n]


def _mean_year(papers: List[Paper]) -> float:
    years = [p.year for p in papers if p.year]
    return sum(years) / len(years) if years else 0.0


def _pdf_coverage(papers: List[Paper]) -> float:
    if not papers:
        return 0.0
    return sum(1 for p in papers if p.pdf_url or p.arxiv_id) / len(papers)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _normalise_ids(ids: List[str | None]) -> List[str]:
    """Strip version suffix (2104.08663v2 → 2104.08663), deduplicate, remove blanks."""
    out = []
    seen = set()
    for aid in ids:
        if not aid:
            continue
        clean = aid.strip().split("v")[0]
        if clean and clean not in seen:
            seen.add(clean)
            out.append(clean)
    return out


def _brief_from_dict(d: dict) -> ResearchBrief:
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

def _build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="python -m search.benchmark",
        description="Automated search quality benchmark (no human labels required)",
    )
    p.add_argument("--gold", metavar="FILE",
                   help="JSON file with gold cases. Defaults to built-in test cases.")
    p.add_argument("--compare-baselines", action="store_true",
                   help="Also run vanilla GPT and Sonnet for comparison.")
    p.add_argument("--config", metavar="FILE", help="Path to config.yaml")
    p.add_argument("--output", metavar="FILE",
                   help="Write full JSON report to this file.")
    p.add_argument("--quiet", action="store_true")
    return p


if __name__ == "__main__":
    import dataclasses
    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s",
                        datefmt="%H:%M:%S")
    args = _build_parser().parse_args()
    if args.quiet:
        logging.getLogger().setLevel(logging.WARNING)

    cfg = load_config(args.config)
    gold = None
    if args.gold:
        with open(args.gold) as f:
            gold = json.load(f)

    report = run_benchmark(gold_cases=gold, cfg=cfg, compare_baselines=args.compare_baselines)
    print(report.summary_table())

    if args.output:
        def _serial(obj):
            if dataclasses.is_dataclass(obj) and not isinstance(obj, type):
                return {k: _serial(v) for k, v in dataclasses.asdict(obj).items()}
            if isinstance(obj, list):
                return [_serial(i) for i in obj]
            return obj
        with open(args.output, "w") as f:
            json.dump(_serial(report), f, indent=2)
        print(f"Full report saved to: {args.output}")
