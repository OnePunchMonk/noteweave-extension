from __future__ import annotations

import argparse
import json
import logging
import os
import re
import sys
from pathlib import Path
from typing import Any

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s  %(levelname)-7s  %(message)s",
    datefmt="%H:%M:%S",
)
logger = logging.getLogger(__name__)

_HERE = Path(__file__).resolve().parent
_ROOT = _HERE.parent.parent
for p in [str(_ROOT), str(_HERE)]:
    if p not in sys.path:
        sys.path.insert(0, p)

from analyzer_singleshot import analyze_single_shot, _load_patterns_markdown, DEFAULT_PATTERNS_MARKDOWN
from compare_experiments import pdf_to_paper_json, resolve_paper_dir
from vanilla_flaw_finder import analyze_vanilla


MODEL_SPECS = [
    {"provider": "openai", "model": "gpt-5.4"},
    {"provider": "anthropic", "model": "claude-opus-4-6"},
    {"provider": "gemini", "model": "gemini-3.1-pro-preview"},
]


def load_api_key(provider: str) -> str:
    import yaml

    env_map = {
        "openai": "OPENAI_API_KEY",
        "anthropic": "ANTHROPIC_API_KEY",
        "gemini": "GEMINI_API_KEY",
    }
    env_name = env_map.get(provider, "")
    if env_name and os.environ.get(env_name):
        return os.environ[env_name]
    cfg = yaml.safe_load((_ROOT / "deep_analysis" / "config.yaml").read_text())
    return cfg.get("api_keys", {}).get(provider, "")


def run_two_pass(
    paper_json: dict[str, Any],
    title: str,
    provider: str,
    model: str,
    patterns_markdown_path: str | Path,
) -> dict[str, Any]:
    from benchmark1.taxonomy_critic import critique_paper_from_text

    os.environ["BENCHMARK1_MODEL_OVERRIDE"] = model
    taxonomy_block = _load_patterns_markdown(patterns_markdown_path)
    critique = critique_paper_from_text(
        paper_text="\n\n".join(
            f"=== {section.upper()} ===\n{text.strip()}"
            for section, text in paper_json.items()
            if section != "_meta" and isinstance(text, str) and text.strip()
        ),
        providers=[provider],
        taxonomy_block=taxonomy_block,
        title=title,
    )
    provider_payload = critique["critiques"][provider]
    return {
        "meta": {
            "provider": provider,
            "model": model,
            "method": "two_pass",
            "checklist_source": str(Path(patterns_markdown_path).resolve()),
        },
        "critique": critique,
        "synthesis": {},
        "elapsed_sec": provider_payload.get("elapsed_sec", 0),
        "char_count": provider_payload.get("char_count", 0),
    }


def get_text(result: dict[str, Any]) -> str:
    critiques = result.get("critique", {}).get("critiques", {})
    if not critiques:
        return ""
    provider = next(iter(critiques))
    return critiques[provider].get("text", "")


def normalize_pointer(text: str) -> str:
    return re.sub(r"\s+", " ", text.strip().lower())


def extract_pointers(text: str) -> list[str]:
    lines = text.splitlines()
    in_pointers = False
    pointers: list[str] = []
    for line in lines:
        stripped = line.strip()
        if re.match(r"^##\s+POINTERS\s*$", stripped, re.IGNORECASE):
            in_pointers = True
            continue
        if in_pointers and stripped.startswith("## "):
            break
        if in_pointers:
            match = re.match(r"^[-*]\s+(.+)$", stripped)
            if match:
                pointer = match.group(1).strip()
                if pointer:
                    pointers.append(pointer)
    return pointers


def parse_score(text: str) -> str:
    match = re.search(r"\*\*Score[:\*]*\s*([\d./]+)", text, re.IGNORECASE)
    return match.group(1).strip() if match else "N/A"


def parse_tier(text: str) -> str:
    match = re.search(r"(?:Tier prediction|Decision)[:\*]*\s*([^\n]+)", text, re.IGNORECASE)
    return match.group(1).strip().strip("*- ") if match else "N/A"


def build_exact_comparison(all_results: dict[str, dict[str, Any]]) -> dict[str, Any]:
    comparison_rows = []
    pointer_map: dict[str, dict[str, Any]] = {}

    for run_key, result in all_results.items():
        text = get_text(result)
        pointers = extract_pointers(text)
        normalized = [normalize_pointer(pointer) for pointer in pointers]
        comparison_rows.append(
            {
                "run_key": run_key,
                "provider": result["meta"]["provider"],
                "model": result["meta"]["model"],
                "method": result["meta"]["method"],
                "score": parse_score(text),
                "tier": parse_tier(text),
                "pointer_count": len(pointers),
                "char_count": len(text),
                "elapsed_sec": result.get("elapsed_sec", 0),
            }
        )
        for original, normalized_pointer in zip(pointers, normalized):
            pointer_entry = pointer_map.setdefault(normalized_pointer, {"text": original, "present_in": []})
            pointer_entry["present_in"].append(run_key)

    shared_exact = sorted(
        [entry for entry in pointer_map.values() if len(entry["present_in"]) > 1],
        key=lambda entry: (-len(entry["present_in"]), entry["text"]),
    )
    unique_by_run = {
        run_key: [entry["text"] for entry in pointer_map.values() if entry["present_in"] == [run_key]]
        for run_key in all_results.keys()
    }

    return {
        "runs": comparison_rows,
        "shared_exact_pointers": shared_exact,
        "unique_exact_pointers": unique_by_run,
        "all_exact_pointers": sorted(pointer_map.values(), key=lambda entry: entry["text"]),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Run 3 methods x 3 models on one paper and compare exact pointers.")
    parser.add_argument("paper", help="Paper directory or slug")
    parser.add_argument(
        "--output-dir",
        default=str(_ROOT / "outputs" / "one_paper_multimethod"),
        help="Directory to save outputs",
    )
    parser.add_argument(
        "--patterns-markdown",
        default=str(DEFAULT_PATTERNS_MARKDOWN),
        help="Patterns markdown for single-shot and two-pass methods",
    )
    args = parser.parse_args()

    output_dir = Path(args.output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)

    paper_dir = resolve_paper_dir(args.paper)
    pdf_path = paper_dir / "paper.pdf"
    title = paper_dir.name.replace("_", " ").title()
    paper_json = pdf_to_paper_json(pdf_path, title)

    all_results: dict[str, dict[str, Any]] = {}

    for spec in MODEL_SPECS:
        provider = spec["provider"]
        model = spec["model"]
        api_key = load_api_key(provider)

        logger.info("Running single-shot for %s/%s", provider, model)
        singleshot = analyze_single_shot(
            paper_json=paper_json,
            api_key=api_key,
            output_dir=output_dir,
            model=model,
            provider=provider,
            patterns_markdown_path=args.patterns_markdown,
        )
        singleshot["meta"]["method"] = "single_shot"
        singleshot["elapsed_sec"] = singleshot["critique"]["critiques"][provider]["elapsed_sec"]
        singleshot["char_count"] = singleshot["critique"]["critiques"][provider]["char_count"]
        all_results[f"single_shot::{provider}/{model}"] = singleshot

        logger.info("Running two-pass for %s/%s", provider, model)
        two_pass = run_two_pass(
            paper_json=paper_json,
            title=title,
            provider=provider,
            model=model,
            patterns_markdown_path=args.patterns_markdown,
        )
        all_results[f"two_pass::{provider}/{model}"] = two_pass

        logger.info("Running vanilla for %s/%s", provider, model)
        vanilla = analyze_vanilla(
            paper_json=paper_json,
            api_key=api_key,
            output_dir=output_dir,
            model=model,
            provider=provider,
        )
        vanilla["meta"]["method"] = "vanilla"
        vanilla["elapsed_sec"] = vanilla["critique"]["critiques"][provider]["elapsed_sec"]
        vanilla["char_count"] = vanilla["critique"]["critiques"][provider]["char_count"]
        all_results[f"vanilla::{provider}/{model}"] = vanilla

    exact_comparison = build_exact_comparison(all_results)

    combined = {
        "paper": {
            "title": title,
            "paper_dir": str(paper_dir),
            "patterns_markdown": str(Path(args.patterns_markdown).resolve()),
        },
        "results": all_results,
        "exact_comparison": exact_comparison,
    }

    out_path = output_dir / f"{paper_dir.name.replace('/', '_')}_multimethod_comparison.json"
    with open(out_path, "w", encoding="utf-8") as fh:
        json.dump(combined, fh, indent=2, ensure_ascii=False)

    print(json.dumps(exact_comparison, indent=2, ensure_ascii=False))
    logger.info("Saved: %s", out_path)


if __name__ == "__main__":
    main()