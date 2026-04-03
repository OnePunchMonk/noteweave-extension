"""
recommender — Experimental plan generation from deep-analysis results.

Provides:
    - RecommenderEngine: two-phase recommendation (rank + plan)
    - ProgressGenerator: experiment progress.md generation
"""

from .engine import RecommenderEngine
from .progress import ProgressGenerator

__all__ = ["RecommenderEngine", "ProgressGenerator"]
