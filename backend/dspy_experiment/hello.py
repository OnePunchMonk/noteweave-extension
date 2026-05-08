"""Smallest possible end-to-end DSPy run.

Picks one prompt from the registry, wraps it as a Signature, runs it
through DSPy with the configured LM, prints the output. No optimization.

Run:
    cd backend && source .venv/bin/activate
    python dspy_experiment/hello.py
"""

from __future__ import annotations

import dspy
from registry_bridge import get_signature, load_env, load_lm


def main() -> None:
    load_env()
    load_lm("openai/gpt-5-nano")  # cheap; flip to a stronger model for real runs

    # Use the chat-title prompt — it's small, has no placeholders, and the
    # output format is unambiguous so we can eyeball whether DSPy is wiring
    # things correctly.
    Sig = get_signature("utils.chat_title.system")

    predictor = dspy.Predict(Sig)

    sample_transcript = (
        "User: I'm trying to figure out why my LoRA fine-tune is overfitting "
        "after 200 steps even though the dataset has 50k examples.\n"
        "Assistant: Let's check three things: learning rate, rank, and "
        "validation split overlap with training data."
    )

    result = predictor(context=sample_transcript)
    print("=" * 60)
    print("DSPy hello-world: chat-title prompt")
    print("=" * 60)
    print(f"Input transcript ({len(sample_transcript)} chars):\n  {sample_transcript[:120]}...")
    print(f"\nGenerated title: {result.response!r}")
    print("\nIf this looks like a 3-6 word Title Case string, DSPy is wired up.")


if __name__ == "__main__":
    main()
