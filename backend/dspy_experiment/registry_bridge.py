"""Bridge between the backend prompt registry and DSPy.

Loads `services.agents.prompts.registry.PROMPTS` (70 entries, see ROADMAP.md)
and exposes helpers to turn a registered prompt into either:

  - a raw f-string we can call as today (sanity baseline), or
  - a `dspy.Signature` whose `instructions` field is the prompt text,
    with input fields inferred from `{}` placeholders.

This module does NOT install DSPy or import anything from the prod backend
that has heavy side effects — it just reads the static `PROMPTS` dict.

Usage:
    from registry_bridge import load_env, load_lm, list_prompts, get_signature

    load_env()                        # read backend/.env for API keys
    lm = load_lm("openai/gpt-4o-mini")
    print(list_prompts(prefix="agents.coding."))
    Sig = get_signature("agents.coding.coding_system")
"""

from __future__ import annotations

import os
import re
import sys
from pathlib import Path
from typing import Iterable, List, Type

# Make `services.*` importable when this file is run directly.
_BACKEND_ROOT = Path(__file__).resolve().parent.parent
if str(_BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(_BACKEND_ROOT))

from services.agents.prompts.registry import PROMPTS, all_ids  # noqa: E402


def load_env() -> None:
    """Load backend/.env so OPENAI_API_KEY etc. are available to dspy.LM."""
    env_path = _BACKEND_ROOT / ".env"
    if not env_path.exists():
        return
    for line in env_path.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        k, v = k.strip(), v.strip().strip('"').strip("'")
        os.environ.setdefault(k, v)


def load_lm(model: str = "openai/gpt-4o-mini", **kwargs):
    """Configure dspy with a default LM. Returns the LM for chaining."""
    import dspy
    lm = dspy.LM(model, **kwargs)
    dspy.configure(lm=lm)
    return lm


def list_prompts(prefix: str = "") -> List[str]:
    """All registered prompt IDs, optionally filtered by prefix."""
    return [pid for pid in all_ids() if pid.startswith(prefix)]


_PLACEHOLDER_RE = re.compile(r"\{([a-zA-Z_][a-zA-Z0-9_]*)\}")


def _placeholders(text: str) -> List[str]:
    """Extract distinct {field} placeholder names, in first-seen order."""
    seen: list[str] = []
    for m in _PLACEHOLDER_RE.finditer(text):
        name = m.group(1)
        if name not in seen:
            seen.append(name)
    return seen


def get_signature(prompt_id: str, output_field: str = "response") -> Type:
    """Build a `dspy.Signature` from a registered prompt.

    Input fields are inferred from `{placeholder}` names in the template.
    Output is a single string field (default name "response"). For prompts
    with no placeholders, a single dummy "context" input is used so the
    signature has at least one input field (DSPy requires this).
    """
    import dspy

    template = PROMPTS[prompt_id]
    placeholders = _placeholders(template)
    if not placeholders:
        placeholders = ["context"]

    fields = {p: dspy.InputField() for p in placeholders}
    fields[output_field] = dspy.OutputField()
    cls_name = "Sig_" + re.sub(r"[^A-Za-z0-9]", "_", prompt_id)
    Sig = type(cls_name, (dspy.Signature,), {**fields, "__doc__": template})
    return Sig


def stats() -> dict:
    """Quick summary: count by subsystem, longest prompt, total tokens-ish."""
    by_prefix: dict[str, int] = {}
    longest = ("", 0)
    total_chars = 0
    for pid, text in PROMPTS.items():
        prefix = pid.split(".", 1)[0]
        by_prefix[prefix] = by_prefix.get(prefix, 0) + 1
        if len(text) > longest[1]:
            longest = (pid, len(text))
        total_chars += len(text)
    return {
        "total_prompts": len(PROMPTS),
        "by_subsystem": by_prefix,
        "longest_prompt": longest[0],
        "longest_chars": longest[1],
        "total_chars": total_chars,
        "approx_total_tokens": total_chars // 4,
    }


if __name__ == "__main__":
    load_env()
    s = stats()
    print(f"Loaded {s['total_prompts']} prompts from registry")
    print(f"By subsystem: {s['by_subsystem']}")
    print(f"Longest: {s['longest_prompt']} ({s['longest_chars']:,} chars)")
    print(f"Total: {s['total_chars']:,} chars (~{s['approx_total_tokens']:,} tokens)")
