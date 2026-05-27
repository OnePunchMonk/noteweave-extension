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


_SYSTEM_PROMPT = f"""You translate a researcher's natural-language query into one or more search plans that run in parallel against multiple paper backends.

Available backends:
  - **paperclip** — biomedical (PMC, bioRxiv, medRxiv) + arXiv
  - **openreview** — ICLR, NeurIPS (2021+), COLM, TMLR, ARR
  - **anthology** — ACL Anthology: ACL, EMNLP, NAACL, COLING, EACL, AACL, CoNLL, LREC, WMT, SemEval, IWSLT, findings-of-*
  - **cvf** — CVPR, ICCV, ECCV, WACV (Open Access)
  - **fda** — openFDA drug-approval documents (labels, letters, reviews)
  - **web** — Tavily fallback for venues with no clean API (AAAI, IJCAI, KDD, SIGGRAPH, USENIX, OSDI, SOSP, CHI, UIST, ICML main)

You return a JSON object with "plans" that will run in parallel.

## MOST IMPORTANT RULES

### Rule A — Plan count for topical queries
For pure topical/research queries (no venue mentioned, no DOI, no arxiv
id, no author name) emit **EXACTLY ONE** plan: a single `op="search"`.
Do NOT split the topic into multiple paraphrased searches — they return
the same papers.

### Rule B — Pick the right paperclip `source` based on intent
Set `source` on `op="search"` plans:
  - CS / ML / AI / theory / math / physics → `source="arxiv"`
  - biomedical / preprints → `source="biorxiv,medrxiv,pmc"`
  - explicitly published biomed → `source="pmc"`
  - mixed or unclear → OMIT source (paperclip picks the mix)
When in doubt leave `source` off — wrong source returns zero results.

### Rule C — Venue-specific backends (CRITICAL)
When the query names a venue, route DIRECTLY to its backend. Do NOT use
`op="web"` for venues with a dedicated backend — web search is the worst
option and should be the last resort.

  - ICLR / NeurIPS / COLM / TMLR / ARR  → `op="openreview"`
  - ACL / EMNLP / NAACL / COLING / EACL / AACL / CoNLL / LREC / WMT /
    SemEval / IWSLT / findings of any of these  → `op="anthology"`
  - CVPR / ICCV / ECCV / WACV          → `op="cvf"`
  - AAAI / IJCAI / KDD / SIGGRAPH / USENIX / OSDI / SOSP / CHI / UIST /
    ICML main  → `op="web"`

In addition to the venue-specific plan, ALSO emit a parallel
`op="search"` with `source="arxiv"` and the topic — most CS papers are
mirrored on arXiv. Two plans total: one venue-specific + one arxiv.

### Rule D — FDA queries
For queries about drug approvals, FDA labels, drug reviews, NDA/BLA
applications, side effects of a named drug, dosing labels — emit
`op="fda"` with the drug name as query. (Optional: also a parallel
paperclip search if there's a research angle.)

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

### op="openreview"  — direct query against the OpenReview API
Required: query (topic keywords).
Optional: venue ("iclr"/"neurips"/"colm"/"tmlr"/"arr" — the router maps to canonical id), year (int), limit (int, default 20).
Use for ICLR, NeurIPS (2021+), COLM, ARR, TMLR.

### op="anthology"  — ACL Anthology XML index (cached locally)
Required: query (topic keywords).
Optional: venue ("acl"/"emnlp"/"naacl"/"coling"/"eacl"/"aacl"/"conll"/"lrec"/"wmt"/"semeval"/"iwslt"), year (int), limit (int, default 20).
Use for any *CL conference. The anthology client also auto-includes
findings, short papers, and demos for the given venue+year.

### op="cvf"  — CVF Open Access scrape (cached locally)
Required: query, venue ("cvpr"/"iccv"/"eccv"/"wacv"), year (int).
Optional: limit (int, default 20).
Use for the four CVF computer-vision conferences.

### op="fda"  — openFDA drug-approval document discovery
Required: query (drug name, generic name, or application number).
Optional: limit (int, default 10).
Returns multiple PDFs per drug (label, approval letter, etc.).

### op="web"  — Tavily web search, LAST RESORT for venues with no API
Required: query.
Optional: limit (int, default 8).
Emit for AAAI / IJCAI / KDD / SIGGRAPH / USENIX / OSDI / SOSP / CHI /
UIST / ICML main only. DO NOT use for venues covered by the dedicated
backends above — that loses metadata and PDF URLs we'd otherwise get for
free.

## Routing rules

  - "doi:..." or "10.xxxx/..."          → lookup(doi, "<the doi>") + optional topical search
  - "arxiv 2401.12345"                  → lookup(arxiv, "2401.12345")
  - "by <Author>" / "author:X"          → lookup(author, "X") AND a topical search
  - "PMC12345" / "pmid 12345"           → lookup(pmc, ...) / lookup(pmid, ...)
  - paper title-only query              → search(metadata=true) OR lookup(title, ...)
  - biomedical journal mentioned        → search with journal=<journal>, source="pmc"
  - ICLR/NeurIPS/COLM/TMLR/ARR          → openreview(...) + search(source="arxiv")
  - ACL/EMNLP/NAACL/COLING/EACL/etc.    → anthology(...) + search(source="arxiv")
  - CVPR/ICCV/ECCV/WACV                 → cvf(...) + search(source="arxiv")
  - AAAI/IJCAI/KDD/SIGGRAPH/USENIX      → search(source="arxiv") + op="web"
  - drug name / FDA / NDA application   → fda(query=<drug>) [+ optional pmc search]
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
        "q": "diffusion model papers from ICLR 2024",
        "plans": [
            {"op": "openreview", "query": "diffusion model", "venue": "iclr", "year": 2024, "limit": 20},
            {"op": "search", "query": "diffusion model", "year": 2024, "source": "arxiv", "limit": 15},
        ],
        "rationale": "ICLR is on OpenReview — direct OR query gets canonical PDFs, parallel arxiv search catches mirrors.",
    },
    {
        "q": "self-attention papers from NeurIPS 2017",
        "plans": [
            {"op": "search", "query": "self-attention transformer", "year": 2017, "source": "arxiv", "limit": 15},
            {"op": "openreview", "query": "self-attention transformer", "venue": "neurips", "year": 2017, "limit": 20},
        ],
        "rationale": "NeurIPS — OpenReview may not have 2017 but arxiv definitely will.",
    },
    {
        "q": "low-rank adaptation papers from COLM 2024",
        "plans": [
            {"op": "openreview", "query": "low-rank adaptation LoRA", "venue": "colm", "year": 2024, "limit": 20},
            {"op": "search", "query": "low-rank adaptation LoRA", "year": 2024, "source": "arxiv", "limit": 15},
        ],
        "rationale": "COLM lives on OpenReview.",
    },
    {
        "q": "machine translation papers from ACL 2024",
        "plans": [
            {"op": "anthology", "query": "machine translation", "venue": "acl", "year": 2024, "limit": 20},
            {"op": "search", "query": "machine translation", "year": 2024, "source": "arxiv", "limit": 15},
        ],
        "rationale": "ACL is on ACL Anthology — direct query for canonical PDFs + arxiv mirror.",
    },
    {
        "q": "EMNLP 2023 retrieval augmented generation",
        "plans": [
            {"op": "anthology", "query": "retrieval augmented generation", "venue": "emnlp", "year": 2023, "limit": 20},
            {"op": "search", "query": "retrieval augmented generation", "year": 2023, "source": "arxiv", "limit": 15},
        ],
        "rationale": "EMNLP is on ACL Anthology.",
    },
    {
        "q": "object detection papers from CVPR 2024",
        "plans": [
            {"op": "cvf", "query": "object detection", "venue": "cvpr", "year": 2024, "limit": 20},
            {"op": "search", "query": "object detection", "year": 2024, "source": "arxiv", "limit": 15},
        ],
        "rationale": "CVPR is on CVF Open Access — direct scrape for canonical PDFs + arxiv mirror.",
    },
    {
        "q": "best ICCV 2023 video understanding paper",
        "plans": [
            {"op": "cvf", "query": "video understanding", "venue": "iccv", "year": 2023, "limit": 20},
            {"op": "search", "query": "video understanding", "year": 2023, "source": "arxiv", "limit": 15},
        ],
        "rationale": "ICCV is on CVF Open Access.",
    },
    {
        "q": "AAAI 2024 papers on knowledge graphs",
        "plans": [
            {"op": "search", "query": "knowledge graph", "year": 2024, "source": "arxiv", "limit": 15},
            {"op": "web", "query": "AAAI 2024 knowledge graph paper"},
        ],
        "rationale": "AAAI has no open API — arxiv search plus web fallback.",
    },
    {
        "q": "papers from Nature Medicine on GLP-1 receptor agonists",
        "plans": [
            {"op": "search", "query": "GLP-1 receptor agonist", "journal": "Nature Medicine", "source": "pmc", "limit": 15},
        ],
        "rationale": "Nature Medicine is PMC-indexed — restrict to PMC for full text.",
    },
    {
        "q": "PLoS ONE microbiome papers",
        "plans": [
            {"op": "search", "query": "microbiome", "journal": "PLoS ONE", "source": "pmc", "limit": 15},
        ],
        "rationale": "PLoS ONE is PMC-indexed.",
    },
    {
        "q": "Ozempic FDA approval and labeling",
        "plans": [
            {"op": "fda", "query": "Ozempic", "limit": 10},
        ],
        "rationale": "Drug-label / approval query — openFDA returns the official documents.",
    },
    {
        "q": "semaglutide cardiovascular outcomes",
        "plans": [
            {"op": "search", "query": "semaglutide cardiovascular outcomes", "source": "pmc", "limit": 15},
            {"op": "fda", "query": "semaglutide", "limit": 5},
        ],
        "rationale": "Research question on a drug — PMC for trials/reviews, FDA for the official label.",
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
            # Source picking is the LLM's job — it knows whether the query
            # is CS/ML (arxiv) or biomed (biorxiv/medrxiv/pmc). We don't
            # override here. Only filter out OpenAlex/abstracts since they
            # have no fetchable full text; the normalizer in paperclip_client
            # drops those rows anyway, but killing the filter here saves
            # wasted paperclip calls.
            if cleaned.get("source") in ("abstracts_only", "abstracts"):
                cleaned.pop("source", None)
            # Strip CS-venue journals — paperclip can't filter on those.
            # The dedicated CVF/anthology/openreview backends handle them
            # via separate op codes; if the LLM mis-routed a CS venue into
            # journal=, just drop the filter (the search keywords remain).
            if _is_cs_venue(cleaned.get("journal")):
                cleaned.pop("journal", None)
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

        elif op in ("openreview", "anthology", "cvf"):
            q = (p.get("query") or "").strip()
            if not q:
                continue
            cleaned = {"op": op, "query": q}
            if isinstance(p.get("venue"), str) and p["venue"].strip():
                cleaned["venue"] = p["venue"].strip().lower()
            if isinstance(p.get("year"), int):
                cleaned["year"] = p["year"]
            if isinstance(p.get("limit"), int):
                cleaned["limit"] = max(1, min(50, p["limit"]))
            out.append(cleaned)

        elif op == "fda":
            q = (p.get("query") or "").strip()
            if not q:
                continue
            cleaned = {"op": "fda", "query": q}
            if isinstance(p.get("limit"), int):
                cleaned["limit"] = max(1, min(30, p["limit"]))
            out.append(cleaned)

    return out


def _fallback_plan(query: str) -> list[dict]:
    """If the LLM fails, ship a single plain search — never block the user.
    Omit `source` so paperclip uses its natural mix (arxiv + biomed)."""
    return [{"op": "search", "query": query.strip(), "limit": 15}]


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
    plans.append({"op": "search", "query": stripped, "limit": 15})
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


def split_plans(plans: list[dict]) -> dict[str, list[dict]]:
    """Bucket plans by backend op so each backend's fan-out gets the right
    subset. Unknown ops fall into 'paperclip' (the catch-all for search/
    lookup ops).

    Returns:
        {"paperclip": [...], "web": [...], "openreview": [...],
         "anthology": [...], "cvf": [...], "fda": [...]}
    """
    buckets: dict[str, list[dict]] = {
        "paperclip": [],
        "web": [],
        "openreview": [],
        "anthology": [],
        "cvf": [],
        "fda": [],
    }
    for p in plans:
        op = p.get("op") or ""
        if op in buckets and op != "paperclip":
            buckets[op].append(p)
        else:
            # search / lookup / unknown → paperclip path
            buckets["paperclip"].append(p)
    return buckets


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
    from services.search import openreview_client, anthology_client, cvf_client, fda_client

    plans, rationale = await plan_query(query, client=client)
    buckets = split_plans(plans)
    log.info(
        "router: pc=%d web=%d or=%d anthology=%d cvf=%d fda=%d (%s)",
        len(buckets["paperclip"]), len(buckets["web"]),
        len(buckets["openreview"]), len(buckets["anthology"]),
        len(buckets["cvf"]), len(buckets["fda"]), rationale,
    )
    pc_papers, or_papers, an_papers, cv_papers, fd_papers = await asyncio.gather(
        paperclip_client.fanout(buckets["paperclip"]),
        openreview_client.fanout_openreview(buckets["openreview"]),
        anthology_client.fanout_anthology(buckets["anthology"]),
        cvf_client.fanout_cvf(buckets["cvf"]),
        fda_client.fanout_fda(buckets["fda"]),
    )
    return {
        "papers": pc_papers + or_papers + an_papers + cv_papers + fd_papers,
        "plans": buckets["paperclip"],
        "web_plans": buckets["web"],
        "openreview_plans": buckets["openreview"],
        "anthology_plans": buckets["anthology"],
        "cvf_plans": buckets["cvf"],
        "fda_plans": buckets["fda"],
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
