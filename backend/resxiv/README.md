# ResXiv — Research Intelligence Pipeline

End-to-end research assistant: search → rerank → select → download → E3 deep analysis → recommendations → agentic continuation.

**Stack:** FastAPI backend · Streamlit UI · E3 enhanced two-pass critic · Multi-provider LLM support (OpenAI · Anthropic · Gemini)

---

## Quick Start

### 1. Clone & install

```bash
git clone https://github.com/ReChat-2025/resxiv.git
cd resxiv
pip install -r requirements.txt
```

### 2. Configure

```bash
cp config.yaml.example config.yaml
# Fill in your API keys in config.yaml
# OR export them as environment variables:
export OPENAI_API_KEY=sk-...
export ANTHROPIC_API_KEY=sk-ant-...
export GEMINI_API_KEY=AIza...
```

### 3. Generate an auth token

```bash
python -c "
from auth.token_manager import generate_token
token = generate_token(max_runs=100, description='my token')
print('Token:', token)
"
```

### 4. Start the API

```bash
uvicorn api.app:app --reload --port 8100
# API docs at http://localhost:8100/docs
```

### 5. Start the UI

```bash
streamlit run ui/app.py --server.port 8501
# UI at http://localhost:8501
```

---

## Architecture

```
resxiv/
├── api/                    # FastAPI application
│   ├── app.py              # App factory + CORS + lifespan
│   ├── routes.py           # All endpoints (/runs, /health, /auth)
│   ├── deps.py             # Dependency injection (config, storage, auth)
│   └── run_pipeline.py     # Detached subprocess pipeline runner
│
├── ui/                     # Streamlit dashboard
│   ├── app.py              # Main UI (1300+ lines, all pages)
│   └── api_client.py       # Thin HTTP client for the API
│
├── core/                   # Shared infrastructure
│   ├── config.py           # AppConfig dataclass + YAML loader
│   ├── llm_provider.py     # Provider-agnostic LLM client (OpenAI/Anthropic/Gemini)
│   └── storage.py          # UUID run storage (manifest + per-stage JSON/MD)
│
├── auth/
│   └── token_manager.py    # CSV-based token generation & validation
│
├── deep_analysis/          # Standalone deep analysis module
│   ├── analyzer.py         # Public API: analyze_paper() → E3 two-pass
│   ├── main.py             # CLI entry point
│   └── config.yaml         # Module-level config override
│
├── experiments/
│   └── single_shot_critic/
│       └── enhanced_two_pass.py  # E3 critic implementation
│
├── search/                 # Search + retrieval pipeline
│   ├── orchestrator.py
│   ├── query_generator.py
│   ├── tiered_reranker.py
│   ├── paper_selector.py
│   ├── arxiv_client.py
│   ├── s2_client.py
│   └── ...
│
├── continuation/
│   └── engine.py           # Agentic continuation (LLM decides next step)
│
├── recommender/
│   └── engine.py           # Recommendation engine
│
├── config.yaml.example     # Config template — copy to config.yaml
└── requirements.txt
```

---

## API Endpoints

All endpoints require `X-API-Token` header (or `?token=` query param).

| Method | Path | Description |
|--------|------|-------------|
| `GET` | `/health` | Readiness probe |
| `GET` | `/auth/token/info` | Token quota info |
| `GET` | `/runs` | List all runs |
| `POST` | `/runs` | Create + launch a new pipeline run |
| `GET` | `/runs/{id}` | Run detail (manifest + stage status) |
| `GET` | `/runs/{id}/stages` | Stage completion status |
| `GET` | `/runs/{id}/stages/{stage}` | File listing for a stage |
| `GET` | `/runs/{id}/stages/{stage}/{file}` | Stage file content (JSON/MD) |
| `GET` | `/runs/{id}/brief` | Research brief for a run |
| `GET` | `/runs/{id}/log` | Pipeline subprocess log |
| `GET` | `/runs/{id}/pdf/{slug}` | Serve downloaded PDF |
| `POST` | `/runs/{id}/continue` | Agentic continuation step |

Interactive docs: `http://localhost:8100/docs`

---

## Deep Analysis (E3 Critic)

The E3 enhanced two-pass critic can be used standalone:

```bash
# Analyze a paper JSON (output of docling)
python -m deep_analysis.main --input path/to/paper.json

# Or from Python
from deep_analysis.analyzer import analyze_paper
result = analyze_paper(paper_json)
# result["synthesis"]["recommendation"]  → ACCEPT / REJECT / BORDERLINE
# result["critique"]["pass2_review"]["text"]  → full structured review
```

**E3 output sections:** TECHNICAL SUMMARY · CORE CLAIM · MAIN RISKS · DOMAIN-SPECIFIC CONCERNS · STRENGTHS · WEAKNESSES · FORENSIC DEEP-DIVE · MISSING EVALUATIONS · SHARPEST FLAW · ACCEPTANCE RECOMMENDATION · DATASET & DEPLOYMENT AUDIT · PRODUCTIONIZABILITY SCORECARD · POINTERS

---

## Configuration

All configuration lives in `config.yaml` (copy from `config.yaml.example`).

API keys resolve in this order: **environment variable → config.yaml → empty string**

| Provider | Env var |
|----------|---------|
| OpenAI | `OPENAI_API_KEY` |
| Anthropic | `ANTHROPIC_API_KEY` |
| Gemini | `GEMINI_API_KEY` |
| Semantic Scholar | `SEMANTIC_SCHOLAR_API_KEY` |

Supported LLM providers: `openai` · `anthropic` · `gemini`

---

## Token Management

Tokens are managed via `auth/token_manager.py`. They are stored in `tokens.csv` (gitignored).

```python
from auth.token_manager import generate_token, validate_token, consume_run, get_token_info

# Create a token
token = generate_token(max_runs=50, description="production")

# Validate
is_valid = validate_token(token)

# Check quota
info = get_token_info(token)
# {"max_runs": 50, "used_runs": 3, "remaining_runs": 47, ...}
```

---

## Pipeline Stages

| Stage | Directory | Description |
|-------|-----------|-------------|
| 01 | `01_search` | Query generation + paper retrieval |
| 02 | `02_rerank` | Two-stage semantic + LLM reranking |
| 03 | `03_select` | LLM-based final paper selection |
| 04 | `04_download` | PDF download + docling parsing |
| 05 | `05_analysis` | E3 deep analysis (per-paper) |
| 06 | `06_recommend` | Recommendation synthesis + progress.md |
| 07 | `07_continuation` | Agentic continuation decisions |

Each stage writes to `runs/<uuid>/stages/<stage>/` and is independently accessible via the API.
