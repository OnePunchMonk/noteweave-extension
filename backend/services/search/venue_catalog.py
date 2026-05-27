"""Single source of truth for venue → backend routing.

The LLM router consults this catalog to decide whether a user-named venue
should go through:
  - paperclip (preprints + biomed + FDA)        -> source=<key>
  - openreview                                    -> op="openreview"
  - acl_anthology                                 -> op="anthology"
  - cvf_open_access                               -> op="cvf"
  - fda direct                                    -> op="fda"
  - tavily web search                             -> op="web" (last resort)

Keeping the routing rules here (not in the prompt) means we can update
venue coverage without re-prompting the model — the model only needs to
know the *names* of the ops, not the venue list per op.
"""
from __future__ import annotations

import re
from typing import Literal

try:
    from gxl_paperclip.sources import _VALID_KEYS as _SDK_VALID_KEYS
    PAPERCLIP_SOURCES: frozenset[str] = frozenset(_SDK_VALID_KEYS)
except Exception:
    # Defensive — SDK constant moved or renamed; fall back to the known set.
    PAPERCLIP_SOURCES = frozenset({
        "pmc", "biorxiv", "medrxiv", "arxiv", "abstracts", "fda_docs", "fda_openfda",
    })

# The current paperclip server still accepts the legacy `fda` alias and
# returns rows that newer `fda_docs` does not. Until the server catches up,
# we send `fda` over the wire. See feedback in this session for context.
PAPERCLIP_FDA_KEY = "fda"

# ---------------------------------------------------------------------------
# OpenReview-hosted venues
# ---------------------------------------------------------------------------
#
# Map venue tokens (lowercased) to a function that returns the canonical
# OpenReview venue id given a year (or None for year-less venues like TMLR).

Backend = Literal["openreview", "anthology", "cvf", "fda", "tavily", "paperclip"]

OPENREVIEW_VENUES: dict[str, tuple[str, range | None]] = {
    # token: (venue-id template with {year}, year-range available)
    "iclr":    ("ICLR.cc/{year}/Conference",    range(2013, 2027)),
    "neurips": ("NeurIPS.cc/{year}/Conference", range(2021, 2027)),
    "nips":    ("NeurIPS.cc/{year}/Conference", range(2021, 2027)),
    "colm":    ("colmweb.org/COLM/{year}/Conference", range(2024, 2027)),
    "tmlr":    ("TMLR", None),
    "arr":     ("aclweb.org/{year}/ARR", range(2022, 2027)),
}

# ---------------------------------------------------------------------------
# ACL Anthology venue codes (subset — these are the venue prefixes in the
# anthology ID format `{year}.{venue-code}-{track}.{paper-num}`).
# ---------------------------------------------------------------------------
ANTHOLOGY_VENUES: frozenset[str] = frozenset({
    "acl", "emnlp", "naacl", "coling", "eacl", "aacl",
    "conll", "lrec", "lrec-coling", "wmt", "semeval", "iwslt",
    "cl",  # Computational Linguistics journal
    "tacl",
    "findings",  # findings-of-acl/emnlp/naacl
})

# ---------------------------------------------------------------------------
# CVF Open Access venues — main conferences only (workshops live in the
# same domain but under different URL patterns; defer to v2).
# ---------------------------------------------------------------------------
CVF_VENUES: frozenset[str] = frozenset({"cvpr", "iccv", "eccv", "wacv"})

# ---------------------------------------------------------------------------
# Long-tail CS venues that don't have a clean open-access mirror — Tavily
# is the only honest answer for these.
# ---------------------------------------------------------------------------
TAVILY_FALLBACK_VENUES: frozenset[str] = frozenset({
    "aaai", "ijcai", "kdd", "siggraph",
    "usenix", "osdi", "sosp", "nsdi", "atc",
    "ndss", "ccs", "sp", "oakland",
    "stoc", "focs", "soda", "podc", "popl", "pldi", "oopsla",
    "chi", "uist", "cscw",
    "icml",  # ICML is *some* on OpenReview workshops but main proceedings on PMLR/proceedings.mlr.press
})


def _tokenize(label: str) -> set[str]:
    s = re.sub(r"[^a-z0-9 ]", " ", (label or "").lower())
    return {t for t in s.split() if t}


def detect_venue(text: str) -> tuple[str, Backend] | None:
    """Scan free text for a venue mention and return (canonical_token, backend).

    Returns None if no known venue is mentioned. Used by the router to
    second-guess the LLM when it picks the wrong op for a venue.
    """
    tokens = _tokenize(text)
    if not tokens:
        return None
    for tok in tokens:
        if tok in OPENREVIEW_VENUES:
            return (tok, "openreview")
        if tok in ANTHOLOGY_VENUES:
            return (tok, "anthology")
        if tok in CVF_VENUES:
            return (tok, "cvf")
        if tok in TAVILY_FALLBACK_VENUES:
            return (tok, "tavily")
    return None


def openreview_venue_id(token: str, year: int | None) -> str | None:
    """Build the canonical OpenReview venue id for a token + year, or None
    if the (venue, year) combination isn't hosted."""
    spec = OPENREVIEW_VENUES.get(token.lower())
    if not spec:
        return None
    template, year_range = spec
    if year_range is None:
        return template  # year-less venue (e.g. TMLR)
    if year is None or year not in year_range:
        return None
    return template.format(year=year)
