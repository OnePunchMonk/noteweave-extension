# Community 28

> 10 nodes

## Key Concepts

- **dedupe.py** (6 connections) — `backend/services/search/fusion/dedupe.py`
- **_dedup_key()** (5 connections) — `backend/services/search/fusion/dedupe.py`
- **dedupe_papers()** (4 connections) — `backend/services/search/fusion/dedupe.py`
- **_score()** (3 connections) — `backend/services/search/fusion/dedupe.py`
- **_norm_title()** (2 connections) — `backend/services/search/fusion/dedupe.py`
- **_first_author()** (2 connections) — `backend/services/search/fusion/dedupe.py`
- **services/search/fusion/dedupe.py — DOI / arXiv-id / title-author dedupe.  Papers** (1 connections) — `backend/services/search/fusion/dedupe.py`
- **Return a stable dedup key, strongest identifier wins.      Priority: DOI > arXiv** (1 connections) — `backend/services/search/fusion/dedupe.py`
- **Higher score = more info; used to prefer the 'better' copy on collision.** (1 connections) — `backend/services/search/fusion/dedupe.py`
- **Return deduped list; on collision, keep the copy with the most fields.      Pres** (1 connections) — `backend/services/search/fusion/dedupe.py`

## Relationships

- No strong cross-community connections detected

## Source Files

- `backend/services/search/fusion/dedupe.py`

## Audit Trail

- EXTRACTED: 26 (100%)
- INFERRED: 0 (0%)
- AMBIGUOUS: 0 (0%)

---

*Part of the graphify knowledge wiki. See [[index]] to navigate.*