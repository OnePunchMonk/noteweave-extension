"""
services/search/paperclip_router.py — LLM router that turns a natural-language
research query into one-or-more structured paperclip calls.

Why an LLM and not regex? The 4-arm eval showed that fusion loses badly on
queries that mix intents: "lance fortnow oracle bqp" needs an author lookup
PLUS a search; "doi:10.1145/3313276.3316315 oracle separation of bqp" needs
a DOI lookup; "crowd counting in NeurIPS 2024" wants a journal+year-filtered
search. A small LLM (gpt-5-nano) handles all of these with one prompt and
~1s of latency, and it generalizes to query shapes a regex won't anticipate.

Output schema:
    {
      "plans": [
        {"op": "search", "query": str, "limit": int, ...optional filters},
        {"op": "lookup", "field": str, "value": str, "limit": int},
        ...
      ],
      "rationale": "<short why>"
    }

The router never invents content — every value is grounded in the user's
query. Up to 3 plans per query; fan-out runs them concurrently.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import re
from typing import Any

from openai import AsyncOpenAI

from services.search import paperclip_client

log = logging.getLogger(__name__)

_ROUTER_MODEL = os.environ.get("NW_PAPERCLIP_ROUTER_MODEL", "gpt-5-nano")
_TIMEOUT_S = 12.0
_MAX_PLANS = 3


_SYSTEM_PROMPT = f"""You translate a researcher's natural-language query into one or more paperclip API calls (with a web-search fallback for venues paperclip can't filter).

paperclip is a paper-search service indexing ~11M biomedical + arXiv papers and ~150M OpenAlex abstracts. It does NOT index ACL / NeurIPS / ICML / ICLR / CVPR / EMNLP / AAAI / KDD or other CS-conference proceedings as venues — those papers exist in the arXiv mirror but are not tagged by venue.

You return a JSON object with "plans" that will run in parallel.

## MOST IMPORTANT RULES

### Rule A — Plan count for topical queries
For pure topical/research queries (no DOI, no arxiv id, no author name,
no biomed journal name, no CS/AI venue mentioned) emit **EXACTLY ONE**
plan: a single `op="search"`. Do NOT split the topic into multiple
paraphrased searches — they just return the same papers.

### Rule B — Venue-mentioned queries MUST include op="web"
If the query mentions ANY CS/AI conference by name — NeurIPS, ICML,
ICLR, ACL, EMNLP, NAACL, CVPR, ECCV, ICCV, AAAI, IJCAI, KDD, SIGGRAPH,
USENIX, OSDI, SOSP, COLM, COLING, EACL — you **MUST** emit 2 plans:
  1. `op="search"` with the topic keywords (no journal filter — paperclip
     doesn't index these venues by name)
  2. `op="web"` with a query like "NeurIPS 2024 <topic> paper" so Tavily
     can find papers actually published at that venue.
Skipping the web plan when a CS/AI venue is named is the most common
failure mode of this router. Do not skip it.

### Rule C — Other multi-plan cases
You may emit 2+ plans when each plan returns a structurally different
result class:
  - bare DOI/arxiv-id/PMID/PMC  →  lookup + (optional) topical search
  - "by <Author>"               →  author lookup + topical search
The maximum number of plans is {_MAX_PLANS}.

## Available ops

### op="search"  — hybrid BM25+vector search over the paperclip corpus
Required: query (string, clean keywords — not full sentences).
Optional filters (omit if not implied by the user):
  - source: one of {paperclip_client.SOURCES} or a comma-separated subset
  - author: author name (substring; emit in addition to a search if user names a person)
  - journal: ONLY for biomedical journals indexed by PMC (e.g. "Nature Medicine",
    "The Lancet", "Cell", "Nature", "Science", "PLoS ONE", "Frontiers in *").
    NEVER use this for CS/AI venues (ACL, NeurIPS, ICML, ICLR, CVPR, EMNLP,
    NAACL, AAAI, IJCAI, KDD, SIGGRAPH, COLM, USENIX, OSDI, SOSP, etc.) —
    paperclip will silently return empty. Emit `op="web"` instead.
  - year: single year (use for "2024" anywhere in the query)
  - since: relative window "7d" / "30d" / "6m" / "1y" / "2y" (for "recent", "this year", "last two years")
  - sort: "relevance" (default) or "date" (for "latest", "newest", "recent")
  - category: bioRxiv category, e.g. "Neuroscience"
  - type: PMC article type, e.g. "review-article"
  - ranking: "hybrid" (default) | "bm25" (exact-phrase / identifier) | "vector" (conceptual)
  - metadata: true → title+author+journal only (no full text). Use for paper-title queries.
  - exact: true for exact-phrase queries
  - mode: "any"|"all"|"phrase"|"50%"|"75%" (default any)
  - limit: int, 5-50

### op="lookup"  — exact metadata lookup, substring + case-insensitive
Required: field ∈ {paperclip_client.LOOKUP_FIELDS}, value (string).
Optional: limit (int, default 25).

### op="web"  — Tavily web search, used when paperclip can't filter by venue
Required: query (string — phrase the query so Tavily can find the paper).
Emit this ONLY when the user names a CS/AI conference paperclip can't index by
venue (ACL / NeurIPS / ICML / ICLR / CVPR / EMNLP / NAACL / AAAI / IJCAI / KDD /
SIGGRAPH / COLM / USENIX / OSDI / SOSP). The web result complements paperclip
and we merge them.

DO NOT emit op="web" for biomedical journals (Nature / Nature Medicine /
The Lancet / Cell / Science / PLoS ONE / Frontiers in * / etc.) — paperclip's
`journal=` filter handles those directly and a web plan just adds noise.

DO NOT emit op="web" for pure topical queries with no venue. Paperclip's
search is the right tool for general-topic queries.

## Routing rules

  - "doi:..." or "10.xxxx/..."          → lookup(doi, "<the doi>") + optional topical search
  - "arxiv 2401.12345"                  → lookup(arxiv, "2401.12345")
  - "by <Author>" / "author:X"          → lookup(author, "X") AND a topical search
  - "PMC12345" / "pmid 12345"           → lookup(pmc, ...) / lookup(pmid, ...)
  - paper title-only query              → search(metadata=true) OR lookup(title, ...)
  - biomedical journal mentioned        → search with journal=<journal>
  - CS/AI venue mentioned (NeurIPS/etc.)→ search WITHOUT journal + op="web"
  - free text / topic                   → search(...) — EXACTLY ONE search plan


## Other heuristics

- If years mentioned: single year → year=YYYY; range "2024 2025" → since="2y".
- Strip identifier prefixes (`doi:`, `arxiv:`, `author:`) from the search query.
- For 100% canonical paper titles (e.g. "CSRNet"), prefer search(metadata=true)
  over lookup(title, ...) — paperclip's title lookup is noisier than search's
  metadata mode.

## Output format (strict)

Return ONLY a JSON object — no prose, no markdown fences:
{{
  "plans": [ {{ "op": "...", ... }}, ... ],
  "rationale": "<one short sentence>"
}}

Plans run in parallel; results are merged downstream."""


_FEW_SHOTS = [
    {
        "q": "doi:10.1145/3313276.3316315 oracle separation of bqp and ph authors",
        "plans": [
            {"op": "lookup", "field": "doi", "value": "10.1145/3313276.3316315", "limit": 10},
            {"op": "search", "query": "oracle separation BQP polynomial hierarchy", "limit": 15},
        ],
        "rationale": "DOI present — lookup first; broaden topic via search.",
    },
    {
        "q": "lance fortnow oracle bqp np co-np",
        "plans": [
            {"op": "lookup", "field": "author", "value": "lance fortnow", "limit": 15},
            {"op": "search", "query": "oracle BQP NP co-NP separation", "limit": 15},
        ],
        "rationale": "Named author + topic — author lookup + topical search in parallel.",
    },
    {
        "q": "crowd counting 2024 2025 dense crowd estimation vision transformer",
        "plans": [
            {"op": "search", "query": "crowd counting vision transformer dense estimation",
             "limit": 15, "since": "2y", "sort": "relevance"},
        ],
        "rationale": "Topic-only query with year window; one search with since=2y.",
    },
    {
        "q": "AlphaFold-Multimer protein complex prediction",
        "plans": [
            {"op": "search", "query": "AlphaFold-Multimer protein complex prediction", "limit": 15},
        ],
        "rationale": "Topic search.",
    },
    {
        "q": "csrnet crowd counting",
        "plans": [
            {"op": "search", "query": "CSRNet dilated convolutional crowd counting", "limit": 15, "metadata": True},
            {"op": "search", "query": "CSRNet crowd counting", "limit": 15},
        ],
        "rationale": "Canonical paper name — metadata search for the title, plus a broader topical search.",
    },
    {
        "q": "self-attention papers from NeurIPS 2017",
        "plans": [
            {"op": "search", "query": "self-attention transformer", "limit": 15, "year": 2017},
            {"op": "web", "query": "NeurIPS 2017 self-attention transformer paper"},
        ],
        "rationale": "NeurIPS isn't a journal in paperclip's index — web-search as fallback alongside arXiv search.",
    },
    {
        "q": "papers from Nature Medicine on GLP-1 receptor agonists",
        "plans": [
            {"op": "search", "query": "GLP-1 receptor agonist", "journal": "Nature Medicine", "limit": 15},
        ],
        "rationale": "Nature Medicine is PMC-indexed — paperclip handles it; no web plan needed.",
    },
    {
        "q": "PLoS ONE microbiome papers",
        "plans": [
            {"op": "search", "query": "microbiome", "journal": "PLoS ONE", "limit": 15},
        ],
        "rationale": "PLoS ONE is PMC-indexed; paperclip can filter directly.",
    },
]


def _build_user_prompt(query: str) -> str:
    examples = []
    for ex in _FEW_SHOTS:
        examples.append(f'query: "{ex["q"]}"\n{json.dumps({"plans": ex["plans"], "rationale": ex["rationale"]}, ensure_ascii=False)}')
    examples_block = "\n\n".join(examples)
    return (
        f"# Examples\n\n{examples_block}\n\n"
        f"# Now route this query\n\nquery: {json.dumps(query, ensure_ascii=False)}\n"
        f"Return the JSON object."
    )


# CS/AI venues paperclip can't filter by. If the LLM mistakenly puts one of
# these in `journal=`, we strip the filter (search-everywhere) and emit a
# parallel web-search plan so we don't silently return zero results.
_CS_VENUES = {
    "neurips", "nips", "icml", "iclr", "acl", "emnlp", "naacl", "aaai",
    "ijcai", "kdd", "cvpr", "eccv", "iccv", "siggraph", "colm",
    "usenix", "osdi", "sosp", "ndss", "ccs", "sp", "oakland",
    "stoc", "focs", "soda", "podc", "popl", "pldi", "oopsla",
    "uist", "chi", "cscw",
}


def _is_cs_venue(label: str | None) -> bool:
    if not label or not isinstance(label, str):
        return False
    s = re.sub(r"[^a-z0-9 ]", " ", label.lower())
    tokens = set(s.split())
    return bool(tokens & _CS_VENUES)


def _validate_plans(plans: Any) -> list[dict]:
    """Drop anything that doesn't conform. Never raise. Also rewrite
    journal=<CS-venue> into a web-search fallback so the agent doesn't get
    silent empty results."""
    if not isinstance(plans, list):
        return []
    out: list[dict] = []
    needs_web_fallback: str | None = None  # query string to fan out to web

    for p in plans[:_MAX_PLANS]:
        if not isinstance(p, dict):
            continue
        op = p.get("op")

        if op == "search":
            q = (p.get("query") or "").strip()
            if not q:
                continue
            cleaned = {"op": "search", "query": q}
            for key in ("source", "author", "journal", "type", "category", "mode",
                        "since", "sort", "year", "ranking"):
                if p.get(key) not in (None, ""):
                    cleaned[key] = p[key]
            if isinstance(p.get("limit"), int):
                cleaned["limit"] = max(1, min(50, p["limit"]))
            for flag in ("exact", "metadata", "regex", "recent"):
                if p.get(flag):
                    cleaned[flag] = True
            # Only arXiv papers have reliably downloadable PDFs. Other
            # paperclip sources (bioRxiv/medRxiv/PMC) sit behind Cloudflare
            # bot challenges and OpenAlex (`abstracts_only`) has no full text
            # at all — surfacing them produces 403s in download_and_read and
            # a poor UX. Force arxiv-only at the API layer.
            cleaned["source"] = "arxiv"
            # Strip CS-venue journals — paperclip can't filter on those.
            if _is_cs_venue(cleaned.get("journal")):
                bad = cleaned.pop("journal", None)
                # Queue a web-search fallback for the same intent.
                needs_web_fallback = f"{q} {bad or ''}".strip()
            # Strip CS-venue mentions in category too (model occasionally
            # confuses these).
            if _is_cs_venue(cleaned.get("category")):
                cleaned.pop("category", None)
            out.append(cleaned)

        elif op == "lookup":
            field = (p.get("field") or "").strip().lower()
            value = (p.get("value") or "").strip()
            if not field or not value:
                continue
            cleaned = {"op": "lookup", "field": field, "value": value}
            if isinstance(p.get("limit"), int):
                cleaned["limit"] = max(1, min(50, p["limit"]))
            out.append(cleaned)

        elif op == "web":
            q = (p.get("query") or "").strip()
            if not q:
                continue
            cleaned = {"op": "web", "query": q}
            if isinstance(p.get("limit"), int):
                cleaned["limit"] = max(1, min(20, p["limit"]))
            out.append(cleaned)

    # If we had to strip a CS-venue journal but the model didn't already
    # ship a web fallback, synthesize one so the user still gets venue hits.
    if needs_web_fallback and not any(pl.get("op") == "web" for pl in out):
        if len(out) < _MAX_PLANS:
            out.append({"op": "web", "query": needs_web_fallback})

    return out


def _fallback_plan(query: str) -> list[dict]:
    """If the LLM fails, ship a single plain search — never block the user."""
    return [{"op": "search", "query": query.strip(), "limit": 15, "source": "arxiv"}]


# Pre-LLM fast-path: bare-identifier queries are cheap to detect with regex
# and route deterministically. Saves an LLM call AND catches cases the model
# tends to mishandle (e.g. "1802.10062" alone — model treats as free text).

_BARE_DOI = re.compile(r"^\s*(?:doi:\s*)?(10\.\d{4,9}/[^\s]+)\s*$", re.IGNORECASE)
_BARE_ARXIV = re.compile(r"^\s*(?:arxiv:\s*)?(\d{4}\.\d{4,5}(?:v\d+)?)\s*$", re.IGNORECASE)
_BARE_PMC = re.compile(r"^\s*(?:pmc:\s*)?(PMC\d+)\s*$", re.IGNORECASE)
_BARE_PMID = re.compile(r"^\s*(?:pmid:\s*)?(\d{6,9})\s*$", re.IGNORECASE)


def _fast_path_plans(query: str) -> list[dict] | None:
    """Return a hand-routed plan list for bare-identifier queries. None when
    the query needs the LLM to decompose it."""
    q = (query or "").strip()
    if not q:
        return None
    m = _BARE_DOI.match(q)
    if m:
        return [{"op": "lookup", "field": "doi", "value": m.group(1), "limit": 10}]
    m = _BARE_ARXIV.match(q)
    if m:
        return [{"op": "lookup", "field": "arxiv", "value": m.group(1), "limit": 10}]
    m = _BARE_PMC.match(q)
    if m:
        return [{"op": "lookup", "field": "pmc", "value": m.group(1), "limit": 10}]
    m = _BARE_PMID.match(q)
    if m:
        return [{"op": "lookup", "field": "pmid", "value": m.group(1), "limit": 10}]
    return None


def _ensure_topical_search(plans: list[dict], query: str) -> list[dict]:
    """Guarantee the plan list contains at least one paperclip search op.
    A lookup-only plan is brittle — if the identifier is bad / not indexed,
    the query returns zero. Always backstop with a topical search using the
    query stripped of identifier prefixes."""
    has_search = any(p.get("op") == "search" for p in plans)
    if has_search:
        return plans
    # Strip identifier prefixes for the topical search query.
    stripped = re.sub(r"\b(?:doi|arxiv|pmc|pmid):\s*\S+", " ", query, flags=re.IGNORECASE)
    stripped = re.sub(r"\s+", " ", stripped).strip()
    if not stripped or len(stripped) < 4:
        # Identifier-only query (e.g. "PMC7194329") — the lookup is the
        # right tool; no topical backstop needed.
        return plans
    if len(plans) >= _MAX_PLANS:
        return plans
    plans.append({"op": "search", "query": stripped, "limit": 15, "source": "arxiv"})
    return plans


async def plan_query(
    query: str,
    *,
    client: AsyncOpenAI | None = None,
) -> tuple[list[dict], str]:
    """Run the LLM router. Returns (plans, rationale).

    The `client` kwarg is kept for backward compat with existing callers but
    is now ignored — the helper dispatches to OpenAI or Anthropic based on
    NW_PAPERCLIP_ROUTER_MODEL via utils.llm_utils.llm_oneshot.
    """
    if not query or not query.strip():
        return [], "empty query"

    # Fast-path: bare identifier queries don't need an LLM call.
    fast = _fast_path_plans(query)
    if fast is not None:
        return fast, "bare-identifier fast path"

    from services.llm.client import LLM
    from utils.llm_utils import BYOKInvalidKeyError, BYOKMissingKeyError
    from core.byok_context import pick_infra_model

    # Pick a model that matches the user's BYOK state — if they only have
    # an Anthropic key, fall back to Claude Haiku for the router so the
    # call doesn't fail with BYOKMissingKeyError.
    model = pick_infra_model(_ROUTER_MODEL)
    try:
        raw = await LLM(model, timeout=_TIMEOUT_S).complete(
            system=_SYSTEM_PROMPT,
            user=_build_user_prompt(query),
            json_mode=True,
            reasoning_effort="minimal",
            label="paperclip.router",
        )
    except (BYOKInvalidKeyError, BYOKMissingKeyError):
        raise
    except Exception as e:
        log.warning("paperclip router LLM call failed: %s: %s", type(e).__name__, e)
        return _fallback_plan(query), f"llm_error:{type(e).__name__}"

    if not raw:
        raw = "{}"
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        log.warning("paperclip router returned invalid JSON: %s", raw[:200])
        return _fallback_plan(query), "invalid_json"

    plans = _validate_plans(data.get("plans"))
    if not plans:
        return _fallback_plan(query), "empty_plans"
    # Backstop: a lookup-only plan returns zero when the identifier isn't
    # indexed. Add a topical search using the query stripped of identifier
    # prefixes so the user always sees relevant papers.
    plans = _ensure_topical_search(plans, query)
    rationale = (data.get("rationale") or "")[:200]
    return plans, rationale


def split_plans(plans: list[dict]) -> tuple[list[dict], list[dict]]:
    """Separate paperclip-native plans from web-search fallbacks.

    Callers that don't have a web-search backend can use only the first
    list (and lose CS-venue coverage); callers that do (the v2 tool) run
    both in parallel and merge.
    """
    paperclip_plans, web_plans = [], []
    for p in plans:
        (web_plans if p.get("op") == "web" else paperclip_plans).append(p)
    return paperclip_plans, web_plans


async def search_via_paperclip(
    query: str,
    *,
    client: AsyncOpenAI | None = None,
) -> dict:
    """End-to-end: NL query → router → parallel paperclip calls → RRF-merged papers.

    Web-search plans are returned in `web_plans` but NOT executed here — the
    caller (typically the v2 tool) wires web ops to Tavily.

    Returns:
        {
          "papers": [Paper, ...],
          "plans": [...],          # paperclip plans actually executed
          "web_plans": [...],      # web-search plans (not executed)
          "rationale": "...",
        }
    """
    plans, rationale = await plan_query(query, client=client)
    paperclip_plans, web_plans = split_plans(plans)
    log.info(
        "paperclip route: %d paperclip plan(s), %d web fallback(s) (%s)",
        len(paperclip_plans), len(web_plans), rationale,
    )
    papers = await paperclip_client.fanout(paperclip_plans)
    return {
        "papers": papers,
        "plans": paperclip_plans,
        "web_plans": web_plans,
        "rationale": rationale,
    }


# ---------------------------------------------------------------------------
# Smoke test
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    test_queries = [
        "doi:10.1145/3313276.3316315 oracle separation of bqp and ph authors",
        "lance fortnow oracle bqp np co-np",
        "crowd counting 2024 2025 dense crowd estimation vision transformer",
        "csrnet crowd counting",
        "recent advances in multi-modal crowd counting",
        "AlphaFold protein structure prediction",
    ]

    async def _main() -> None:
        for q in test_queries:
            print(f"\n=== {q!r} ===")
            result = await search_via_paperclip(q)
            print(f"  plans: {json.dumps(result['plans'], ensure_ascii=False)}")
            print(f"  rationale: {result['rationale']}")
            print(f"  → {len(result['papers'])} papers; top 5:")
            for p in result["papers"][:5]:
                ident = p.get("doi") or p.get("arxiv_id") or p.get("document_id") or "-"
                print(f"     ({p.get('year')}) {ident} | {(p.get('title') or '')[:80]}")

    asyncio.run(_main())
