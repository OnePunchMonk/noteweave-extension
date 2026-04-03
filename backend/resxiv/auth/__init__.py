"""
auth — Token-based authentication for the ResXiv pipeline.

Standalone token management (NOT part of the API).
The token_manager generates tokens and tracks usage in a CSV file.
"""

from .token_manager import generate_token, validate_token, consume_run, get_token_info

__all__ = ["generate_token", "validate_token", "consume_run", "get_token_info"]
