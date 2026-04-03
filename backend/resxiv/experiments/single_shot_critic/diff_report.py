"""
experiments/single_shot_critic/diff_report.py
=============================================
Reads one or more *_comparison.json files and prints a plain-text
side-by-side report.

For each paper:
  - Bullet counts per arm
  - Score comparison (prod vs single-shot) — calibration bias check
  - Latency + estimated token delta
  - Unique-to-prod points  (bullets that appear only in prod output)
  - Unique-to-singleshot points
  - Approximate overlap count

Usage:
  python diff_report.py outputs/*_comparison.json
  python diff_report.py                              # auto-finds all in outputs/
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path
from typing import Any

_ROOT = Path(__file__).resolve().parent.parent.parent


# ---------------------------------------------------------------------------
# Bullet extraction
# ---------------------------------------------------------------------------

def extract_bullets(text: str) -> list[str]:
    """
    Pull every bullet-like line from a critique text.
    Matches lines starting with -  •  *  or numbered 1. 2. etc.
    Prefixes bullets from single-shot with their parent ### section
    heading so the content is comparable to prod's tagged weakness blocks.
    Strips the marker and returns the clean content string.
    """
    bullets = []
    current_section = ""
    for line in text.splitlines():
        stripped = line.strip()
        # Track ## / ### headings as context labels
        h = re.match(r'^(#{2,3})\s+(.+)', stripped)
        if h:
            current_section = h.group(2).strip()
            continue
        m = re.match(r'^(?:[-•*]|\d+[.)]) +(.+)', stripped)
        if m:
            content = m.group(1).strip()
            if len(content) > 20:
                # Prefix with section for richer fuzzy matching
                bullets.append(f"[{current_section}] {content}" if current_section else content)
    return bullets


def _keywords(text: str) -> set[str]:
    """Return lowercase content words (4+ chars) from a bullet."""
    return {w.lower() for w in re.findall(r'\b[a-zA-Z]{4,}\b', text)}


def fuzzy_overlap(a: list[str], b: list[str], threshold: float = 0.35) -> tuple[list[str], list[str], int]:
    """
    Partition bullets into:
      unique_a   — bullets in `a` with no fuzzy match in `b`
      unique_b   — bullets in `b` with no fuzzy match in `a`
      overlap_n  — count of matched pairs

    Match criterion: Jaccard similarity of keyword sets >= threshold.
    """
    matched_b = set()
    unique_a = []
    overlap_n = 0

    for ba in a:
        kwa = _keywords(ba)
        best_j = 0.0
        best_idx = -1
        for i, bb in enumerate(b):
            if i in matched_b:
                continue
            kwb = _keywords(bb)
            union = kwa | kwb
            if not union:
                continue
            j = len(kwa & kwb) / len(union)
            if j > best_j:
                best_j = j
                best_idx = i
        if best_j >= threshold:
            matched_b.add(best_idx)
            overlap_n += 1
        else:
            unique_a.append(ba)

    unique_b = [b[i] for i in range(len(b)) if i not in matched_b]
    return unique_a, unique_b, overlap_n


# ---------------------------------------------------------------------------
# Score extraction
# ---------------------------------------------------------------------------

def extract_score(text: str) -> str:
    """Pull the X/10 score from the ACCEPTANCE RECOMMENDATION block."""
    m = re.search(r'\*\*Score[:\*]*\s*([\d./]+)', text, re.IGNORECASE)
    if m:
        return m.group(1).strip()
    m2 = re.search(r'Score[:\s]+([\d.]+)\s*/\s*10', text, re.IGNORECASE)
    if m2:
        return m2.group(1).strip() + "/10"
    return "N/A"


def extract_tier(text: str) -> str:
    m = re.search(r'(?:Tier prediction|Decision)[:\*]*\s*([^\n]+)', text, re.IGNORECASE)
    if m:
        return m.group(1).strip().strip("*- ")
    return "N/A"


# ---------------------------------------------------------------------------
# Report renderer
# ---------------------------------------------------------------------------

def render_report(comparison: dict[str, Any]) -> str:
    lines = []
    sep = "=" * 70

    title = comparison.get("title", "Unknown")
    model = comparison.get("model", "unknown")

    lines.append(sep)
    lines.append(f"  PAPER: {title}")
    lines.append(f"  MODEL: {model}")
    lines.append(sep)

    def get_critique_text(arm: dict) -> str:
        try:
            critiques = arm["critique"]["critiques"]
            provider_key = list(critiques.keys())[0]
            return critiques[provider_key].get("text", "")
        except Exception:
            return ""

    prod_text = get_critique_text(comparison.get("prod", {}))
    ss_text   = get_critique_text(comparison.get("singleshot", {}))

    prod_bullets = extract_bullets(prod_text)
    ss_bullets   = extract_bullets(ss_text)

    unique_prod, unique_ss, overlap_n = fuzzy_overlap(prod_bullets, ss_bullets)

    prod_score = extract_score(prod_text)
    ss_score   = extract_score(ss_text)
    prod_tier  = extract_tier(prod_text)
    ss_tier    = extract_tier(ss_text)

    prod_elapsed = comparison.get("prod", {}).get("_arm_elapsed_sec", 0)
    ss_elapsed   = comparison.get("singleshot", {}).get("_arm_elapsed_sec", 0)

    prod_chars = len(prod_text)
    ss_chars   = len(ss_text)

    # ── Summary table ──
    lines.append("")
    lines.append("  SUMMARY")
    lines.append(f"  {'':30s} {'PROD':>12}  {'SINGLE-SHOT':>12}")
    lines.append(f"  {'─'*30} {'─'*12}  {'─'*12}")
    lines.append(f"  {'Total bullets':<30} {len(prod_bullets):>12}  {len(ss_bullets):>12}")
    lines.append(f"  {'Unique bullets':<30} {len(unique_prod):>12}  {len(unique_ss):>12}")
    lines.append(f"  {'Overlapping bullets':<30} {overlap_n:>12}  {overlap_n:>12}")
    lines.append(f"  {'Score':<30} {prod_score:>12}  {ss_score:>12}")
    lines.append(f"  {'Tier':<30} {prod_tier:>12}  {ss_tier:>12}")
    lines.append(f"  {'Output chars':<30} {prod_chars:>12}  {ss_chars:>12}")
    lines.append(f"  {'Wall-time (s)':<30} {prod_elapsed:>12.1f}  {ss_elapsed:>12.1f}")
    lines.append("")

    # ── Unique-to-prod ──
    lines.append("─" * 70)
    lines.append(f"  UNIQUE TO PROD  ({len(unique_prod)} bullets not covered by single-shot)")
    lines.append("─" * 70)
    if unique_prod:
        for b in unique_prod:
            lines.append(f"  P  {b}")
    else:
        lines.append("  (none)")
    lines.append("")

    # ── Unique-to-singleshot ──
    lines.append("─" * 70)
    lines.append(f"  UNIQUE TO SINGLE-SHOT  ({len(unique_ss)} bullets not covered by prod)")
    lines.append("─" * 70)
    if unique_ss:
        for b in unique_ss:
            lines.append(f"  S  {b}")
    else:
        lines.append("  (none)")
    lines.append("")

    # ── Score calibration note ──
    lines.append("─" * 70)
    lines.append("  CALIBRATION NOTE")
    lines.append("─" * 70)
    try:
        ps = float(re.search(r'[\d.]+', prod_score).group()) if prod_score != "N/A" else None
        ss = float(re.search(r'[\d.]+', ss_score).group()) if ss_score != "N/A" else None
        if ps is not None and ss is not None:
            delta = ss - ps
            if delta > 0.5:
                lines.append(f"  Single-shot scored {delta:+.1f} HIGHER than prod — possible charitable bias (no taxonomy anchor)")
            elif delta < -0.5:
                lines.append(f"  Single-shot scored {delta:+.1f} LOWER than prod — persona may be more adversarial")
            else:
                lines.append(f"  Scores aligned (delta={delta:+.1f}) — calibration comparable")
        else:
            lines.append("  Could not parse numeric scores for comparison.")
    except Exception:
        lines.append("  Score parse error.")
    lines.append("")

    return "\n".join(lines)


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def main(comparison_files: list[Path]) -> None:
    for path in comparison_files:
        try:
            with open(path) as f:
                comparison = json.load(f)
            print(render_report(comparison))
        except Exception as e:
            print(f"ERROR reading {path}: {e}")


if __name__ == "__main__":
    if len(sys.argv) > 1:
        files = [Path(a) for a in sys.argv[1:]]
    else:
        outputs = _ROOT / "outputs"
        files = sorted(outputs.glob("*_comparison.json"))
        if not files:
            print(f"No *_comparison.json files found in {outputs}")
            sys.exit(1)

    main(files)
