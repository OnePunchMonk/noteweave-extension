# Community 25

> 10 nodes

## Key Concepts

- **analyzer.py** (8 connections) — `backend/services/deep_analysis/analyzer.py`
- **analyze_paper()** (6 connections) — `backend/services/deep_analysis/analyzer.py`
- **load_config()** (3 connections) — `backend/services/deep_analysis/analyzer.py`
- **_resolve_provider_and_model()** (3 connections) — `backend/services/deep_analysis/analyzer.py`
- **_save_intermediate()** (2 connections) — `backend/services/deep_analysis/analyzer.py`
- **_hash_paper()** (2 connections) — `backend/services/deep_analysis/analyzer.py`
- **deep_analysis/analyzer.py ========================== Core analysis orchestration** (1 connections) — `backend/services/deep_analysis/analyzer.py`
- **Load config. Tries unified core.config first, then deep_analysis/config.yaml.** (1 connections) — `backend/services/deep_analysis/analyzer.py`
- **Determine provider and model from config.     Falls back to ("openai", "gpt-5.4"** (1 connections) — `backend/services/deep_analysis/analyzer.py`
- **Run the E3 enhanced two-pass critique on a paper.      Drop-in replacement for t** (1 connections) — `backend/services/deep_analysis/analyzer.py`

## Relationships

- [[Community 7]] (1 shared connections)
- [[Community 5]] (1 shared connections)

## Source Files

- `backend/services/deep_analysis/analyzer.py`

## Audit Trail

- EXTRACTED: 28 (100%)
- INFERRED: 0 (0%)
- AMBIGUOUS: 0 (0%)

---

*Part of the graphify knowledge wiki. See [[index]] to navigate.*