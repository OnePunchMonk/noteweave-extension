"""
api — FastAPI server for the ResXiv pipeline.

Provides per-stage data access via UUID-based run endpoints.
Token-based authentication middleware.
"""

from .app import create_app

__all__ = ["create_app"]
