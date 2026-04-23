"""
Provider: medRxiv — reads from local Postgres `papers.medrxiv` table.

Identical shape to biorxiv (same DB schema). medRxiv launched in 2019 so
year filters below that are clamped.
"""
from __future__ import annotations

import logging

from services.search.fusion.normalizer import UniformPaper
from services.search.fusion.providers.base import SearchContext
from services.search.fusion.providers.biorxiv import _fetch as _biorxiv_fetch

logger = logging.getLogger(__name__)

_TABLE = "papers.medrxiv"
_PDF_TEMPLATE = "https://www.medrxiv.org/content/{doi}.full.pdf"
_DATASET_START_YEAR = 2019


async def search(ctx: SearchContext) -> list[UniformPaper]:
    # Clamp lower bound to dataset start
    if ctx.year_from is not None and ctx.year_from < _DATASET_START_YEAR:
        ctx.year_from = _DATASET_START_YEAR

    try:
        return await _biorxiv_fetch(
            ctx, table=_TABLE, source="medrxiv", pdf_template=_PDF_TEMPLATE,
        )
    except Exception as e:
        logger.warning("[medrxiv] search failed: %s", e)
        return []
