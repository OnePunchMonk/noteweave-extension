#!/usr/bin/env python3
"""
main.py — Extractor CLI entry point.

Usage:
    python -m noteweave.extractor <pdf_path_or_url> [--output <output_path>] [--skip-ocr <ocr_text_file>]

Pipeline:
    1. Resolve PDF (download if URL)
    2. Extract text via PyMuPDF
    3. Pass 1: Paragraph condensation (GPT-5-mini, concurrent)
    4. Pass 2+3: Review synthesis + reflection (GPT-5-mini)
    5. Save final JSON + markdown
"""

import asyncio
import os
import sys
import json
import argparse
import time

from .config import load_api_keys, ensure_dirs, OUTPUT_DIR, CONFIG_YAML
from .pdf_handler import resolve_pdf
from .ocr_engine import extract_text
from .paragraph_condenser import condense_paragraphs, condense_paragraphs_async
from .review_synthesizer import synthesize_review, synthesize_review_async


def _save_outputs(analysis: str, pdf_path: str, ocr_text: str, condensed: list, out_dir: str) -> dict:
    """Save analysis to markdown + JSON envelope. Returns result dict."""
    basename = os.path.splitext(os.path.basename(pdf_path))[0]
    ts = time.strftime("%Y%m%d-%H%M%S")
    base_path = os.path.join(out_dir, f"review-{basename}-{ts}")

    md_path = f"{base_path}.analysis.md"
    json_path = f"{base_path}.json"

    with open(md_path, "w") as f:
        f.write(analysis)

    meta = {
        "source": pdf_path,
        "timestamp": time.strftime("%Y-%m-%d %H:%M:%S"),
        "ocr_chars": len(ocr_text),
        "paragraphs_condensed": len(condensed),
        "analysis_words": len(analysis.split()),
    }
    envelope = {"_meta": meta, "analysis": analysis}
    with open(json_path, "w") as f:
        json.dump(envelope, f, indent=2, ensure_ascii=False)

    print(f"[extractor] Done: {md_path}")
    return {"analysis": analysis, "meta": meta, "md_path": md_path, "json_path": json_path}


async def run_extractor_on_pdf_async(pdf_path: str, output_dir: str | None = None) -> dict | None:
    """
    Run the full extractor pipeline on a single PDF (async).
    Returns dict with keys: analysis, meta, md_path, json_path. None on failure.
    """
    if os.path.exists(CONFIG_YAML):
        try:
            load_api_keys()
        except Exception:
            pass
    ensure_dirs()

    out_dir = output_dir or OUTPUT_DIR
    os.makedirs(out_dir, exist_ok=True)

    # Step 1: Extract text
    print(f"[extractor] Extracting text from {pdf_path} ...")
    ocr_text = extract_text(pdf_path)
    if not ocr_text.strip():
        print(f"[extractor] No text extracted from {pdf_path}")
        return None

    print(f"[extractor] Text length: {len(ocr_text)} chars")

    # Step 2: Pass 1 — Paragraph condensation (concurrent)
    print(f"[extractor] Pass 1: Paragraph condensation (concurrent) ...")
    condensed = await condense_paragraphs_async(ocr_text)
    if not condensed:
        print(f"[extractor] No paragraphs condensed from {pdf_path}")
        return None

    # Step 3: Pass 2+3 — Review synthesis + reflection
    print(f"[extractor] Pass 2+3: Review synthesis ...")
    analysis = await synthesize_review_async(condensed, ocr_text)
    if analysis is None:
        print(f"[extractor] Review synthesis failed for {pdf_path}")
        return None

    return _save_outputs(analysis, pdf_path, ocr_text, condensed, out_dir)


async def run_extractor_on_pdfs_async(
    pdf_paths: list[str], output_dir: str | None = None
) -> list[dict]:
    """
    Run the extractor on multiple PDFs concurrently.
    Each paper runs its full pipeline independently.
    Returns list of result dicts (skips failures).
    """
    tasks = [run_extractor_on_pdf_async(p, output_dir) for p in pdf_paths]
    raw_results = await asyncio.gather(*tasks, return_exceptions=True)

    results = []
    for pdf_path, result in zip(pdf_paths, raw_results):
        if isinstance(result, Exception):
            print(f"[extractor] Exception on {pdf_path}: {result}")
        elif result is not None:
            results.append(result)
    return results


def run_extractor_on_pdf(pdf_path: str, output_dir: str | None = None) -> dict | None:
    """Sync wrapper for single PDF extraction."""
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        loop = None

    if loop and loop.is_running():
        import concurrent.futures
        with concurrent.futures.ThreadPoolExecutor() as pool:
            return pool.submit(
                asyncio.run, run_extractor_on_pdf_async(pdf_path, output_dir)
            ).result()
    else:
        return asyncio.run(run_extractor_on_pdf_async(pdf_path, output_dir))


def _generate_output_filename(pdf_path: str) -> str:
    """Generate a timestamped output filename."""
    basename = os.path.splitext(os.path.basename(pdf_path))[0]
    ts = time.strftime("%Y%m%d-%H%M%S")
    return os.path.join(OUTPUT_DIR, f"review-{basename}-{ts}.json")


def main():
    parser = argparse.ArgumentParser(
        description="Extractor: Ruthless paper review pipeline. "
        "PyMuPDF → Condense → GPT-5-mini Review → JSON.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""\
Examples:
    # From a local PDF
    python -m noteweave.extractor /path/to/paper.pdf

    # From a URL (downloads automatically)
    python -m noteweave.extractor https://arxiv.org/pdf/2301.00001.pdf

    # Multiple PDFs concurrently
    python -m noteweave.extractor paper1.pdf paper2.pdf paper3.pdf

    # Skip OCR (use pre-extracted text)
    python -m noteweave.extractor dummy.pdf --skip-ocr ocr_output.txt

    # Custom output path
    python -m noteweave.extractor paper.pdf --output my_review.json
""",
    )
    parser.add_argument("pdf", nargs="+", help="Path(s) to PDF or URL(s) to download")
    parser.add_argument("--output", "-o", help="Output JSON path (default: auto-generated)")
    parser.add_argument(
        "--skip-ocr",
        help="Path to a pre-extracted OCR text file. Skips PDF→text step. (single PDF only)",
    )
    parser.add_argument(
        "--save-ocr",
        action="store_true",
        help="Save intermediate OCR text to output/ alongside the review JSON.",
    )
    parser.add_argument(
        "--save-condensed",
        action="store_true",
        help="Save intermediate paragraph condensation JSON to output/.",
    )
    parser.add_argument(
        "--skip-condense",
        help="Path to a pre-computed condensed JSON file. Skips Pass 1. (single PDF only)",
    )

    args = parser.parse_args()

    # ── Setup ─────────────────────────────────────────────────────────────
    print("=" * 70)
    print("  EXTRACTOR — Ruthless Paper Review Pipeline")
    print("  Zero-trust. No mercy. First principles only.")
    print(f"  Model: GPT-5-mini | Papers: {len(args.pdf)}")
    print("=" * 70)

    load_api_keys()
    ensure_dirs()

    # ── Multi-PDF concurrent mode ─────────────────────────────────────────
    if len(args.pdf) > 1:
        if args.skip_ocr or args.skip_condense:
            print("[main] --skip-ocr and --skip-condense only work with single PDF mode.")
            sys.exit(1)

        # Resolve all PDFs first
        pdf_paths = []
        for p in args.pdf:
            try:
                pdf_paths.append(resolve_pdf(p))
            except Exception as e:
                print(f"[main] Failed to resolve {p}: {e}")

        print(f"\n[main] Running {len(pdf_paths)} papers concurrently ...")
        results = asyncio.run(run_extractor_on_pdfs_async(pdf_paths))

        print(f"\n{'=' * 70}")
        print(f"  DONE. {len(results)}/{len(pdf_paths)} papers analyzed.")
        for r in results:
            print(f"  - {r['md_path']} ({r['meta']['analysis_words']} words)")
        print(f"{'=' * 70}")
        return

    # ── Single-PDF mode (with skip options) ───────────────────────────────
    if args.skip_ocr:
        print(f"\n[main] Loading pre-extracted text from {args.skip_ocr}")
        with open(args.skip_ocr, "r") as f:
            ocr_text = f.read()
        pdf_path = args.pdf[0]
    else:
        print("\n[main] Step 1: Resolving PDF ...")
        pdf_path = resolve_pdf(args.pdf[0])

        print("\n[main] Step 2: Extracting text (PyMuPDF) ...")
        ocr_text = extract_text(pdf_path)

    # Optional: save OCR text
    if args.save_ocr:
        ocr_out_path = _generate_output_filename(pdf_path).replace(".json", ".ocr.txt")
        with open(ocr_out_path, "w") as f:
            f.write(ocr_text)
        print(f"[main] OCR text saved to {ocr_out_path}")

    print(f"\n[main] OCR text length: {len(ocr_text)} chars")

    # ── Step 4: Pass 1 — Paragraph condensation ──────────────────────────
    if args.skip_condense:
        print(f"\n[main] Loading pre-computed condensation from {args.skip_condense}")
        with open(args.skip_condense, "r") as f:
            condensed = json.load(f)
        print(f"[main] Loaded {len(condensed)} condensed paragraphs.")
    else:
        print("\n[main] Step 4: Pass 1 — Paragraph-level condensation (concurrent) ...")
        condensed = condense_paragraphs(ocr_text)

    if not condensed:
        print("[main] ERROR: No paragraphs were condensed. Aborting.")
        sys.exit(1)

    # Optional: save condensed intermediate
    if args.save_condensed:
        cond_out_path = _generate_output_filename(pdf_path).replace(".json", ".condensed.json")
        with open(cond_out_path, "w") as f:
            json.dump(condensed, f, indent=2)
        print(f"[main] Condensed paragraphs saved to {cond_out_path}")

    # ── Step 5: Pass 2+3 — Written analysis + self-reflection ────────────
    print("\n[main] Step 5: Pass 2 → initial analysis, Pass 3 → self-reflect & rewrite")
    analysis = synthesize_review(condensed, ocr_text)

    if analysis is None:
        print("[main] ERROR: Review synthesis failed. Aborting.")
        sys.exit(1)

    # ── Step 6: Save output ───────────────────────────────────────────────
    base_output_path = args.output or _generate_output_filename(pdf_path)
    os.makedirs(os.path.dirname(base_output_path) or ".", exist_ok=True)

    md_path = base_output_path.replace(".json", ".analysis.md")
    with open(md_path, "w") as f:
        f.write(analysis)
    print(f"[main] Written analysis saved to {md_path}")

    final_output = {
        "_meta": {
            "source": args.pdf[0],
            "timestamp": time.strftime("%Y-%m-%d %H:%M:%S"),
            "ocr_chars": len(ocr_text),
            "paragraphs_condensed": len(condensed),
            "analysis_words": len(analysis.split()),
            "pipeline": "PyMuPDF-extract → GPT5mini-condenser → GPT5mini-analysis → GPT5mini-reflect",
        },
        "analysis": analysis,
    }

    with open(base_output_path, "w") as f:
        json.dump(final_output, f, indent=2, ensure_ascii=False)

    print(f"\n{'=' * 70}")
    print(f"  DONE.")
    print(f"  Analysis : {md_path}")
    print(f"  Envelope : {base_output_path}")
    print(f"{'=' * 70}")

    # Print preview
    print("\n── Analysis Preview ──")
    preview = analysis[:1200]
    if len(analysis) > 1200:
        preview += "\n\n  [...continued in file...]\n"
    print(preview)
    print()


if __name__ == "__main__":
    main()
