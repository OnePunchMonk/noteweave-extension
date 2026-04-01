"""pdf_handler.py — Download PDFs from URLs, validate local paths."""

import os
import re
import hashlib
import subprocess

from .config import DOWNLOADS_DIR, ensure_dirs


def _sanitize_filename(url: str) -> str:
    """Turn a URL into a safe filename."""
    h = hashlib.md5(url.encode()).hexdigest()[:10]
    slug = re.sub(r"[^a-zA-Z0-9]", "_", url.split("/")[-1])[:60]
    return f"{slug}_{h}.pdf"


def resolve_pdf(path_or_url: str) -> str:
    """
    If path_or_url is a local file, validate it exists and return the path.
    If it's a URL (http/https), download it to downloads/ and return local path.
    """
    ensure_dirs()

    if path_or_url.startswith("http://") or path_or_url.startswith("https://"):
        filename = _sanitize_filename(path_or_url)
        local_path = os.path.join(DOWNLOADS_DIR, filename)
        if os.path.exists(local_path):
            print(f"[pdf] Using cached download: {local_path}")
            return local_path

        print(f"[pdf] Downloading {path_or_url} ...")
        cmd = [
            "curl", "-s", "-L", "--max-time", "120",
            "-o", local_path,
            path_or_url,
        ]
        result = subprocess.run(cmd, capture_output=True, text=True)
        if result.returncode != 0:
            raise RuntimeError(f"curl download failed: {result.stderr.strip()}")
        if not os.path.exists(local_path) or os.path.getsize(local_path) < 100:
            raise RuntimeError(f"Downloaded file is empty or missing: {local_path}")
        print(f"[pdf] Saved to {local_path}")
        return local_path
    else:
        if not os.path.isfile(path_or_url):
            raise FileNotFoundError(f"PDF not found: {path_or_url}")
        return path_or_url
