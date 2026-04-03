"""
auth/token_manager.py
======================
Standalone token generation and management.

NOT part of the API — this is a CLI/function tool for administrators.
Tokens are stored in a CSV file with columns:
    token, max_runs, used_runs, created_at, description

Usage:
    from auth import generate_token, validate_token, consume_run

    # Admin generates a token
    token = generate_token(max_runs=10, description="Yash's dev token")

    # API validates token on each request
    is_valid = validate_token(token)

    # API consumes a run on each pipeline execution
    success = consume_run(token)

    # Get token info
    info = get_token_info(token)
"""

from __future__ import annotations

import csv
import logging
import secrets
import string
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)

# Default CSV location
_DEFAULT_CSV = Path(__file__).parent.parent / "tokens.csv"
_CSV_HEADERS = ["token", "max_runs", "used_runs", "created_at", "description"]


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

def generate_token(
    max_runs: int = 10,
    description: str = "",
    csv_path: str | Path | None = None,
    token_length: int = 32,
) -> str:
    """
    Generate a new authentication token and save to CSV.

    Args:
        max_runs: Maximum number of pipeline runs this token allows.
        description: Human-readable description of the token.
        csv_path: Path to the tokens CSV. Defaults to Baseline testing/tokens.csv.
        token_length: Length of the generated token string.

    Returns:
        The generated token string.
    """
    path = Path(csv_path) if csv_path else _DEFAULT_CSV
    token = _generate_secure_token(token_length)
    now = datetime.now(timezone.utc).isoformat()

    # Ensure CSV exists with headers
    _ensure_csv(path)

    # Append new token
    with open(path, "a", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=_CSV_HEADERS)
        writer.writerow({
            "token": token,
            "max_runs": max_runs,
            "used_runs": 0,
            "created_at": now,
            "description": description,
        })

    logger.info(
        "Generated token: %s...%s (max_runs=%d, desc=%s)",
        token[:6], token[-4:], max_runs, description[:30],
    )
    return token


def validate_token(
    token: str,
    csv_path: str | Path | None = None,
) -> bool:
    """
    Check if a token is valid and has remaining runs.

    Args:
        token: The token to validate.
        csv_path: Path to the tokens CSV.

    Returns:
        True if the token exists and has remaining runs.
    """
    info = get_token_info(token, csv_path)
    if info is None:
        return False
    return info["used_runs"] < info["max_runs"]


def consume_run(
    token: str,
    csv_path: str | Path | None = None,
) -> bool:
    """
    Consume one run from a token's quota.

    Args:
        token: The token to consume a run from.
        csv_path: Path to the tokens CSV.

    Returns:
        True if the run was successfully consumed.
    """
    path = Path(csv_path) if csv_path else _DEFAULT_CSV
    if not path.exists():
        return False

    rows = _read_csv(path)
    updated = False

    for row in rows:
        if row["token"] == token:
            used = int(row["used_runs"])
            max_r = int(row["max_runs"])
            if used < max_r:
                row["used_runs"] = str(used + 1)
                updated = True
                logger.info(
                    "Consumed run for token %s...%s (%d/%d)",
                    token[:6], token[-4:], used + 1, max_r,
                )
            else:
                logger.warning(
                    "Token %s...%s has no remaining runs (%d/%d)",
                    token[:6], token[-4:], used, max_r,
                )
            break

    if updated:
        _write_csv(path, rows)
        return True
    return False


def get_token_info(
    token: str,
    csv_path: str | Path | None = None,
) -> Optional[Dict[str, Any]]:
    """
    Get information about a token.

    Args:
        token: The token to look up.
        csv_path: Path to the tokens CSV.

    Returns:
        Dict with token info, or None if not found.
    """
    path = Path(csv_path) if csv_path else _DEFAULT_CSV
    if not path.exists():
        return None

    for row in _read_csv(path):
        if row["token"] == token:
            return {
                "token": row["token"],
                "max_runs": int(row["max_runs"]),
                "used_runs": int(row["used_runs"]),
                "remaining_runs": int(row["max_runs"]) - int(row["used_runs"]),
                "created_at": row["created_at"],
                "description": row.get("description", ""),
            }
    return None


def list_tokens(
    csv_path: str | Path | None = None,
) -> List[Dict[str, Any]]:
    """
    List all tokens with their info.

    Returns:
        List of token info dicts (token is masked for security).
    """
    path = Path(csv_path) if csv_path else _DEFAULT_CSV
    if not path.exists():
        return []

    result = []
    for row in _read_csv(path):
        t = row["token"]
        result.append({
            "token_preview": f"{t[:6]}...{t[-4:]}" if len(t) > 10 else t,
            "max_runs": int(row["max_runs"]),
            "used_runs": int(row["used_runs"]),
            "remaining_runs": int(row["max_runs"]) - int(row["used_runs"]),
            "created_at": row["created_at"],
            "description": row.get("description", ""),
        })
    return result


# ---------------------------------------------------------------------------
# Private helpers
# ---------------------------------------------------------------------------

def _generate_secure_token(length: int = 32) -> str:
    """Generate a cryptographically secure token."""
    alphabet = string.ascii_letters + string.digits
    return "rxv_" + "".join(secrets.choice(alphabet) for _ in range(length))


def _ensure_csv(path: Path) -> None:
    """Ensure the CSV file exists with headers."""
    if path.exists():
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=_CSV_HEADERS)
        writer.writeheader()


def _read_csv(path: Path) -> List[Dict[str, str]]:
    """Read all rows from the CSV."""
    with open(path, "r", encoding="utf-8") as f:
        reader = csv.DictReader(f)
        return list(reader)


def _write_csv(path: Path, rows: List[Dict[str, str]]) -> None:
    """Write all rows to the CSV (overwrite)."""
    with open(path, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=_CSV_HEADERS)
        writer.writeheader()
        writer.writerows(rows)
