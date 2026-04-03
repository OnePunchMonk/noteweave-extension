"""
deep_analysis/__init__.py
==========================
Public API surface for the deep_analysis package.
"""

from .analyzer import analyze_paper, load_config
from .main import analyze_paper_from_file

__all__ = [
    "analyze_paper",
    "analyze_paper_from_file",
    "load_config",
]
