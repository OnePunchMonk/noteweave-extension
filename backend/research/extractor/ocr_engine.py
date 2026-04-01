"""
ocr_engine.py — PDF text extraction via PyMuPDF (fitz).

Direct text extraction from the PDF — no VLLM server needed.
Falls back cleanly for text-based PDFs (which most arxiv papers are).
"""

import pymupdf  # PyMuPDF


def extract_text(pdf_path: str) -> str:
    """
    Extract all text from a PDF using PyMuPDF.
    Returns full text with page delimiters.
    """
    print(f"[extract] Opening {pdf_path} ...")
    doc = pymupdf.open(pdf_path)
    all_parts = []

    for page_num in range(len(doc)):
        page = doc[page_num]
        text = page.get_text("text")
        all_parts.append(f"--- PAGE {page_num + 1} ---\n{text.strip()}")
        print(f"[extract] Page {page_num + 1}/{len(doc)} — {len(text)} chars")

    doc.close()
    full_text = "\n\n".join(all_parts)
    print(f"[extract] Done. Total: {len(full_text)} chars from {len(all_parts)} pages.")
    return full_text
