"""
routes/agents.py — REST endpoints for individual agents.

These are for simple request/response usage (CLI hitting one agent at a time).
The full pipeline still uses the WebSocket endpoint.
"""
from __future__ import annotations

from fastapi import APIRouter, Depends

from routes._deps import require_auth
from schemas.agents import HypothesisRequest, CodingRequest, DraftRequest, ReviewRequest

router = APIRouter(prefix="/agents", tags=["agents"])


@router.post("/hypothesis")
async def hypothesis_endpoint(req: HypothesisRequest, user: dict = Depends(require_auth)):
    """Run hypothesis agent synchronously — returns idea JSON."""
    import asyncio
    import functools
    import os

    from services.search.models import ResearchBrief
    from services.search.config import (
        SearchConfig, QueryGeneratorConfig, RerankerConfig,
        FilterConfig, RetrievalConfig, SourcesConfig,
    )
    import services.search.pipeline as _pipeline
    from services.ideation.temp_free import generate_temp_free_idea
    from utils.llm_utils import _resolve_key

    # Run resxiv search
    openai_key = _resolve_key("openai_api_key", "OPENAI_API_KEY")
    s2_key = _resolve_key("s2_api_key", "S2_API_KEY") or ""

    brief = ResearchBrief(
        system_description=req.topic[:300],
        primary_metric="performance",
        current_value=0.0, target_value=0.0,
        dataset="", tried_so_far=req.topic,
        prior_results="", hardware="",
        timeline_days=14, failure_condition="",
    )

    cfg = SearchConfig()
    cfg.openai_key = openai_key
    cfg.semantic_scholar_key = s2_key
    cfg.query_generator = QueryGeneratorConfig(provider="openai", model="gpt-5.4", temperature=0.0, max_tokens=2048)
    cfg.reranker = RerankerConfig(provider="openai", model="gpt-5.4", temperature=0.0, max_tokens=4096)
    cfg.filters = FilterConfig(require_open_access=False, require_abstract=True, max_age_months=48, high_citation_threshold=50)
    cfg.retrieval = RetrievalConfig(results_per_query=12, top_n_after_rerank=8)
    cfg.sources = SourcesConfig(semantic_scholar=True, arxiv=True)

    loop = asyncio.get_event_loop()
    result = await loop.run_in_executor(None, functools.partial(_pipeline.run, brief=brief, cfg=cfg))

    # Format papers context
    papers_context = ""
    if result.ranked_papers:
        lines = []
        for i, p in enumerate(result.ranked_papers, 1):
            lines.append(f"{i}. {p.title} ({p.year}) — {p.abstract[:200] if p.abstract else ''}")
        papers_context = "\n".join(lines)

    # Generate idea
    enriched = req.topic + "\n\n" + papers_context if papers_context else req.topic
    fn = functools.partial(
        generate_temp_free_idea,
        "/tmp/noteweave_ideas.json", None, "openai/gpt-5.4",
        enriched, 1, 3, False, False, req.use_extractor, s2_key,
    )
    ideas = await loop.run_in_executor(None, fn)
    idea = ideas[0] if ideas else {}

    return {
        "idea": idea,
        "papers_count": len(result.ranked_papers),
        "papers_context": papers_context[:2000],
    }


@router.post("/coding")
async def coding_endpoint(req: CodingRequest, user: dict = Depends(require_auth)):
    """Generate experiment code from instructions."""
    from services.llm.client import LLM
    from utils.llm_utils import GENERAL_MODEL
    from services.agents.prompts.coding import CODING_SYSTEM

    prompt = f"## Instructions\n{req.instructions_md}"
    if req.context_files:
        ctx = "\n\n".join(f"### {f['path']}\n```\n{f['content']}\n```" for f in req.context_files[:4])
        prompt = f"## Context Files\n{ctx}\n\n{prompt}"

    text = await LLM(GENERAL_MODEL).complete(
        system=CODING_SYSTEM, user=prompt, label="route.coding",
    )
    return {"code": text}


@router.post("/draft")
async def draft_endpoint(req: DraftRequest, user: dict = Depends(require_auth)):
    """Generate paper draft from idea + results."""
    from services.llm.client import LLM
    from utils.llm_utils import GENERAL_MODEL
    from services.agents.prompts.draft import DRAFT_SYSTEM

    import json
    prompt = f"## Research Idea\n```json\n{json.dumps(req.idea, indent=2)}\n```"
    if req.experiment_results:
        prompt += f"\n\n## Experiment Results\n```json\n{json.dumps(req.experiment_results, indent=2)}\n```"

    text = await LLM(GENERAL_MODEL).complete(
        system=DRAFT_SYSTEM, user=prompt, label="route.draft",
    )
    return {"draft": text}


@router.post("/review")
async def review_endpoint(req: ReviewRequest, user: dict = Depends(require_auth)):
    """Review a draft paper."""
    from services.llm.client import LLM
    from utils.llm_utils import GENERAL_MODEL
    from services.agents.prompts.reviewer import REVIEWER_SYSTEM

    prompt = f"## Draft\n{req.draft}"
    text = await LLM(GENERAL_MODEL).complete(
        system=REVIEWER_SYSTEM, user=prompt, label="route.review",
    )
    return {"review": text}
