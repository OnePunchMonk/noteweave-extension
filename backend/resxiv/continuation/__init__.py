"""
continuation — Agentic continuation engine for experiment progression.

Loads progress.md + prior context, LLM decides next step.
"""

from .engine import ContinuationEngine

__all__ = ["ContinuationEngine"]
