"""
Provider: ISRCTN registry (UK-based trials).

Docs: https://www.isrctn.com/page/api

The ISRCTN API advertises a JSON format but in practice returns XML
regardless of the Accept header (observed Apr 2026). We parse the XML
directly instead.

We also use `aiohttp` here rather than httpx because other
trial/registry endpoints TLS-fingerprint-filter httpx; keeping one
client is simpler.
"""
from __future__ import annotations

import logging
import xml.etree.ElementTree as ET
from typing import Optional

import aiohttp

from services.search.fusion.normalizer import UniformPaper, empty_uniform
from services.search.fusion.providers.base import SearchContext

logger = logging.getLogger(__name__)

_ENDPOINT = "https://www.isrctn.com/api/query/format/default"
_TIMEOUT_S = 25.0
_NS = {"i": "http://www.67bricks.com/isrctn"}


def _text(el: Optional[ET.Element], path: str) -> str:
    if el is None:
        return ""
    node = el.find(path, _NS)
    if node is None:
        return ""
    return (node.text or "").strip()


def _parse_trial(full_trial: ET.Element) -> Optional[UniformPaper]:
    trial = full_trial.find("i:trial", _NS)
    if trial is None:
        return None

    isrctn = _text(trial, "i:isrctn")
    trial_id = trial.attrib.get("publicIdentifierCanonical") or (f"ISRCTN{isrctn}" if isrctn else "")

    desc = trial.find("i:trialDescription", _NS)
    title = _text(desc, "i:scientificTitle") or _text(desc, "i:title")
    abstract_parts = []
    for tag in ("i:studyHypothesis", "i:plainEnglishSummary", "i:background"):
        v = _text(desc, tag)
        if v:
            abstract_parts.append(v)
    abstract = "\n\n".join(abstract_parts)[:4000]

    # Sponsors (we collapse into "authors" for the uniform shape)
    authors: list[dict] = []
    for sp in trial.findall("i:sponsors/i:sponsor", _NS):
        name = _text(sp, "i:organisation") or _text(sp, "i:name")
        if name:
            authors.append({"name": name})

    # Dates — prefer dateApplied, then dateOfRegistration
    date_str = ""
    for tag in ("i:dateApplied", "i:dateOfRegistration", "i:overallStartDate"):
        v = _text(trial, tag)
        if v:
            date_str = v
            break

    pub_year: Optional[int] = None
    if date_str and len(date_str) >= 4:
        try:
            pub_year = int(date_str[:4])
        except ValueError:
            pub_year = None

    url = f"https://www.isrctn.com/{trial_id}" if trial_id else None

    p = empty_uniform("isrctn")
    p.update({
        "title": title,
        "abstract": abstract,
        "authors": authors,
        "publication_year": pub_year,
        "published": date_str or None,
        "url": url,
    })
    return p


async def search(ctx: SearchContext) -> list[UniformPaper]:
    q = ctx.query.strip() or (" ".join(ctx.keywords) if ctx.keywords else "")
    if not q:
        return []
    params = {
        "q": q,
        "limit": str(min(ctx.per_provider, 100)),
    }
    try:
        timeout = aiohttp.ClientTimeout(total=_TIMEOUT_S)
        async with aiohttp.ClientSession(
            timeout=timeout,
            headers={"User-Agent": "Noteweave/0.3 (+mailto:contact@noteweave.io)"},
        ) as session:
            async with session.get(_ENDPOINT, params=params) as r:
                r.raise_for_status()
                body = await r.text()
    except Exception as e:
        logger.warning("[isrctn] fetch failed: %s", e)
        return []

    try:
        root = ET.fromstring(body)
    except ET.ParseError as e:
        logger.warning("[isrctn] XML parse failed: %s", e)
        return []

    papers: list[UniformPaper] = []
    for ft in root.findall("i:fullTrial", _NS):
        p = _parse_trial(ft)
        if p and p.get("title"):
            papers.append(p)

    if ctx.year_from is not None or ctx.year_to is not None:
        from services.search.fusion.utils import filter_by_year
        papers = filter_by_year(papers, ctx.year_from, ctx.year_to)
    return papers[: ctx.per_provider]
