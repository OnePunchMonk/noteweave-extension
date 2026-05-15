"""
utils/paper_linkify.py — turn plain paper mentions in agent output into
`arxiv:XXXX.XXXXX` / `doi:...` tokens so the frontend's auto-linker
(see frontend/extension/media/main.js around line 5264) renders them as
clickable pills.

The frontend already auto-detects these patterns:
  - `arxiv:2401.12345`     → https://arxiv.org/abs/2401.12345
  - `doi:10.1145/...`      → https://doi.org/10.1145/...
  - `[label](https://...)` → standard markdown link

This module's job is the inverse: given LLM output that references papers
by title only (e.g. "CSRNet uses dilated convolutions"), find the matching
paper in the session's found_papers / paper_records and inject an
`(arxiv:<id>)` token next to the first mention so the FE can linkify it.

Conservative by design:
  - Only matches titles ≥ 4 words (avoids "the paper" / "this work" / "MAE")
  - Skips matches inside already-linked text or markdown code blocks
  - Only injects the FIRST occurrence per paper per text — repeat
    mentions stay clean
"""
from __future__ import annotations

import re
from typing import Iterable


def _normalize_title(t: str) -> str:
    """Lowercase + collapse whitespace + strip punctuation for matching."""
    t = re.sub(r"\s+", " ", (t or "").strip().lower())
    # Drop trailing colons/periods that titles often have
    return t.rstrip(":.").strip()


def _paper_anchor(p: dict) -> str | None:
    """Pick the best 'arxiv:<id>' / 'doi:<id>' token for a paper, or None."""
    aid = (p.get("arxiv_id") or "").strip()
    if aid:
        return f"arxiv:{aid}"
    doi = (p.get("doi") or "").strip()
    if doi:
        return f"doi:{doi}"
    url = (p.get("url") or "").strip()
    if url and url.startswith(("http://", "https://")):
        # Embed as a markdown link with a short label.
        return f"[{p.get('title','paper')[:60]}]({url})"
    return None


def _title_variants(title: str) -> list[str]:
    """Return matchable variants of a paper title.

    LLMs routinely paraphrase titles in chat replies — they drop subtitles,
    abbreviate names, shorten before a colon, etc. We generate a few
    common variants so 'Dream to Control: Learning Behaviors by Latent
    Imagination' can still match when the LLM writes just 'Dream to
    Control'. Ordered most-specific → least-specific so the longer match
    wins when both apply.
    """
    t = title.strip()
    variants: list[str] = []
    if t:
        variants.append(t)
    # Strip subtitle after first colon (common LLM paraphrase).
    if ":" in t:
        head = t.split(":", 1)[0].strip()
        if head and head != t:
            variants.append(head)
    # Strip a trailing em-dash or hyphen subtitle.
    for sep in (" — ", " - "):
        if sep in t:
            head = t.split(sep, 1)[0].strip()
            if head and head not in variants:
                variants.append(head)
    return variants


def linkify_paper_mentions(text: str, papers: Iterable[dict]) -> str:
    """Return `text` with the first plain-title mention of each paper
    replaced by `<title> (arxiv:<id>)` (or doi/url variants).

    Matching strategy:
      - For each paper, generate matchable title variants (full, before-
        colon-head, before-dash-head) so LLM-paraphrased titles still
        catch (`Dream to Control` vs `Dream to Control: Learning ...`).
      - Variants ≥ 4 words match anywhere (case-insensitive).
      - Variants of 2-3 words are matched only when capitalized as in
        the title, AND only when at least one word is ≥ 4 chars — this
        keeps short proper-noun titles like `WorldDreamer`, `Dreamweaver`,
        `Thinker`, `DayDreamer` working without exploding on common
        short phrases.
      - Single-word titles (`Thinker`) are matched only at word
        boundaries with case-sensitive matching.

    Skips:
      - text inside fenced code blocks (```...```)
      - text that already contains this paper's anchor token (idempotent)
    """
    if not text or not papers:
        return text

    # Carve out fenced code regions so we don't rewrite code samples.
    code_spans: list[tuple[int, int]] = []
    for m in re.finditer(r"```.*?```", text, flags=re.DOTALL):
        code_spans.append((m.start(), m.end()))

    def _in_code(pos: int) -> bool:
        return any(s <= pos < e for s, e in code_spans)

    # Build (variant, anchor, paper_id) entries sorted by descending
    # length so longer (more specific) matches win.
    entries: list[tuple[str, str, str]] = []
    for p in papers:
        title = (p.get("title") or "").strip()
        anchor = _paper_anchor(p)
        if not title or not anchor:
            continue
        paper_id = anchor  # used for dedupe — one anchor per paper
        for v in _title_variants(title):
            entries.append((v, anchor, paper_id))
    entries.sort(key=lambda e: -len(e[0]))

    out = text
    linked_papers: set[str] = set()
    # Track character spans (in the CURRENT `out`) where we've already
    # placed an anchor — short titles that overlap a longer claimed
    # region get skipped. E.g. once "Critiques of World Models" is
    # linked, the substring "World Models" within it must NOT link
    # again from the bare "World Models" paper entry.
    injected_spans: list[tuple[int, int]] = []

    def _overlaps_injected(start: int, end: int) -> bool:
        return any(not (end <= s or start >= e) for s, e in injected_spans)

    for variant, anchor, paper_id in entries:
        if paper_id in linked_papers:
            continue
        # Skip if anchor already appears anywhere in `out` (idempotent).
        if anchor.replace("(", "").replace(")", "") in out:
            linked_papers.add(paper_id)
            continue

        word_count = len(variant.split())
        case_sensitive = word_count <= 3
        max_word_len = max((len(w) for w in variant.split()), default=0)
        if word_count == 1 and max_word_len < 6:
            # Single tiny word like "TF" or "X" — too risky.
            continue
        if word_count in (2, 3) and max_word_len < 4:
            # "Of Net" / "AI ML" etc. — bail.
            continue

        words = [re.escape(w) for w in variant.split()]
        pat = re.compile(
            r"\b" + r"\s+".join(words) + r"\b",
            0 if case_sensitive else re.IGNORECASE,
        )
        # Walk all matches and pick the first one that ISN'T inside an
        # already-claimed title region. Without this, the shorter
        # variant of a different paper steals the wrapping title's text.
        chosen_match = None
        for m in pat.finditer(out):
            if _in_code(m.start()):
                continue
            if _overlaps_injected(m.start(), m.end()):
                continue
            chosen_match = m
            break
        if chosen_match is None:
            continue
        match = chosen_match
        # Inject anchor right after the matched title.
        injected = out[: match.end()] + f" ({anchor})" + out[match.end() :]
        delta = len(injected) - len(out)
        if delta:
            code_spans = [(s + delta if s > match.end() else s,
                           e + delta if e > match.end() else e) for s, e in code_spans]
            # Shift existing injected_spans that come after this insertion.
            injected_spans = [(s + delta if s > match.end() else s,
                               e + delta if e > match.end() else e) for s, e in injected_spans]
        # Claim the matched span PLUS the trailing anchor block so
        # future shorter matches won't steal either part.
        injected_spans.append((match.start(), match.end() + len(f" ({anchor})")))
        out = injected
        linked_papers.add(paper_id)
    return out
