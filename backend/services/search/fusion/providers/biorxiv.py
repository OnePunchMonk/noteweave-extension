"""
Provider: bioRxiv — reads from local Postgres `papers.biorxiv` table.

Query strategy (mirrors resxiv's fusion fetch_from_db):
  - `sort=new` or no tokens → date DESC, no LIKE filter
  - `sort=latest`/`relevance` with tokens → title ILIKE pattern, then
    Python-side relevance scoring for `relevance` sort

Why title-only ILIKE (not GIN fulltext): resxiv profiled this and found
the `%tok1%tok2%` LIKE against the btree-enabled title column faster than
to_tsvector on the 378K-row corpus for typical short queries. The GIN
abstract index is kept available for future /relevance_v2 queries.
"""
from __future__ import annotations

import logging
from datetime import date

from services.search.fusion.db import get_papers_pool
from services.search.fusion.normalizer import (
    UniformPaper, _authors_from_string, empty_uniform,
)
from services.search.fusion.providers.base import SearchContext

logger = logging.getLogger(__name__)

_TABLE = "papers.biorxiv"
_PDF_TEMPLATE = "https://www.biorxiv.org/content/{doi}.full.pdf"


async def _fetch(
    ctx: SearchContext, *, table: str, source: str, pdf_template: str,
) -> list[UniformPaper]:
    tokens = [t for t in (ctx.query or "").split() if t.strip()]
    where: list[str] = []
    params: list = []

    # Year filter — push to SQL
    if ctx.year_from is not None and ctx.year_to is not None:
        params += [ctx.year_from, ctx.year_to]
        where.append(f"(date IS NOT NULL AND EXTRACT(YEAR FROM date)::int BETWEEN ${len(params)-1} AND ${len(params)})")
    elif ctx.year_from is not None:
        params.append(ctx.year_from)
        where.append(f"(date IS NOT NULL AND EXTRACT(YEAR FROM date)::int >= ${len(params)})")
    elif ctx.year_to is not None:
        params.append(ctx.year_to)
        where.append(f"(date IS NOT NULL AND EXTRACT(YEAR FROM date)::int <= ${len(params)})")
    else:
        where.append("(date IS NULL OR date >= CURRENT_DATE - INTERVAL '10 years')")

    # Category hint (pill-scoped). Pills use hyphenated slugs
    # (e.g. "molecular-biology") but the DB stores space-separated names
    # ("molecular biology"). Accept both forms.
    if ctx.hints:
        cats = list({h for h in ctx.hints} | {h.replace("-", " ") for h in ctx.hints})
        params.append(cats)
        where.append(f"(category = ANY(${len(params)}::text[]))")

    # Token filter — title ILIKE for biorxiv (matches resxiv's perf tuning)
    if tokens:
        pattern = "%" + "%".join(tokens) + "%"
        params.append(pattern)
        if source == "medrxiv":
            # medRxiv scans title OR abstract
            where.append(f"(title ILIKE ${len(params)} OR abstract ILIKE ${len(params)})")
        else:
            where.append(f"(title ILIKE ${len(params)})")

    # Overfetch when relevance-ranking or year-filtering so we can trim later
    overfetch = 3 if ctx.sort == "relevance" and tokens else (2 if (ctx.year_from or ctx.year_to) else 1)
    limit = max(1, ctx.per_provider * overfetch)
    offset = (ctx.page - 1) * ctx.per_provider

    params += [limit, offset]
    sql = f"""
        SELECT id, title, abstract, doi, authors,
               date, EXTRACT(YEAR FROM date)::int AS pub_year, category
        FROM {table}
        WHERE {" AND ".join(where) if where else "TRUE"}
        ORDER BY date DESC NULLS LAST, id DESC
        LIMIT ${len(params)-1} OFFSET ${len(params)}
    """

    pool = await get_papers_pool()
    async with pool.acquire() as conn:
        rows = await conn.fetch(sql, *params)

    papers: list[UniformPaper] = []
    for r in rows:
        doi = r["doi"]
        pdf_url = pdf_template.format(doi=doi) if doi else None
        pub_date = r["date"]
        published = pub_date.isoformat() if isinstance(pub_date, date) else (
            str(pub_date) if pub_date else None
        )
        p = empty_uniform(source)
        p.update({
            "title": r["title"] or "",
            "abstract": r["abstract"] or "",
            "authors": _authors_from_string(r["authors"], sep=";"),
            "doi": doi,
            "url": f"https://doi.org/{doi}" if doi else None,
            "pdf_url": pdf_url,
            "published": published,
            "publication_year": r["pub_year"],
            "category": r["category"],
        })
        papers.append(p)

    # Python-side relevance scoring when requested
    if ctx.sort == "relevance" and tokens and papers:
        toks_lower = [t.lower() for t in tokens]

        def _score(paper: UniformPaper) -> float:
            ttl = (paper.get("title") or "").lower()
            abst = (paper.get("abstract") or "").lower()
            s = 0.0
            for t in toks_lower:
                if t in ttl.split():
                    s += 5.0
                elif t in ttl:
                    s += 2.0
                s += abst.count(t) * 0.5
            # Recency boost
            y = paper.get("publication_year")
            if isinstance(y, int) and y > 0:
                s += max(0.0, 1.0 - (max(0, date.today().year - y) / 20.0))
            return s

        papers.sort(key=_score, reverse=True)

    return papers[: ctx.per_provider]


async def search(ctx: SearchContext) -> list[UniformPaper]:
    try:
        return await _fetch(
            ctx, table=_TABLE, source="biorxiv", pdf_template=_PDF_TEMPLATE,
        )
    except Exception as e:
        logger.warning("[biorxiv] search failed: %s", e)
        return []
