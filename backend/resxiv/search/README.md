# search/ — ResXiv Literature Search Module

Stage 2 of the ResXiv pipeline. Converts an approved research brief into a
ranked list of relevant papers from Semantic Scholar and arXiv.

---

## Architecture

```
brief (ResearchBrief)
        │
        ▼
┌──────────────────┐
│  query_generator │  → 5 MECE queries (LLM: openai / anthropic / gemini)
└────────┬─────────┘
         │ queries
    ┌────┴────┐
    ▼         ▼
 s2_client  arxiv_client   (parallel, same Paper schema)
    └────┬────┘
         │ raw candidates
         ▼
    deduplicator            (arxiv_id > DOI > normalised title)
         │
         ▼
    hard_filter             (age, open access, abstract, title)
         │
         ▼
    reranker                (LLM: scores 0-10 per paper, one call)
         │
         ▼
    SearchResult            (top N papers + metadata + queries)
```

Each component is a standalone module. Swap any one by passing a different
provider string in `config.yaml` — no code changes needed.

---

## File Map

| File | Role |
|------|------|
| `config.yaml` | All tunable settings. Edit here first. |
| `config.py` | Typed config loader. |
| `models.py` | `ResearchBrief`, `Paper`, `SearchQuery`, `SearchResult` |
| `llm_client.py` | Provider-agnostic LLM wrapper (openai / anthropic / gemini) |
| `query_generator.py` | MECE query generation from brief |
| `s2_client.py` | Semantic Scholar API client |
| `arxiv_client.py` | arXiv API client |
| `reranker.py` | LLM-based paper reranker |
| `pipeline.py` | Orchestrator — glues all of the above |
| `main.py` | CLI entry point |

---

## Quick Start

### Install dependencies

```bash
pip install openai anthropic google-generativeai arxiv requests pyyaml
```

### Run with a JSON brief

```bash
python -m search.main --brief my_brief.json
```

Example `my_brief.json`:
```json
{
  "system_description": "BM25 retrieval stack for product search",
  "primary_metric": "F1",
  "current_value": 0.71,
  "target_value": 0.80,
  "dataset": "BEIR/NQ",
  "tried_so_far": "BM25 + cross-encoder reranker",
  "prior_results": "Reached F1=0.73, then stalled",
  "hardware": "1x A100 80GB",
  "timeline_days": 14,
  "failure_condition": "No improvement after 2 weeks",
  "current_method": "BM25",
  "current_library": "rank_bm25"
}
```

### Run with inline flags

```bash
python -m search.main \
  --system "BM25 retrieval stack" \
  --metric F1 --current 0.71 --target 0.80 \
  --dataset "BEIR/NQ" \
  --tried "BM25 + reranker" --prior-results "F1=0.73" \
  --hardware "1x A100" --timeline 14 \
  --failure "No gain in 2 weeks"
```

### Swap provider at runtime

```bash
# Use Anthropic for both query gen and reranking
python -m search.main --brief brief.json \
  --query-provider anthropic --rerank-provider anthropic
```

### Disable one source

```bash
python -m search.main --brief brief.json --no-arxiv
```

---

## Configuration Reference (`config.yaml`)

| Key | Default | Description |
|-----|---------|-------------|
| `semantic_scholar_key` | (your key) | S2 API key. Get one free at semanticscholar.org |
| `query_generator.provider` | `openai` | `openai` / `anthropic` / `gemini` |
| `query_generator.model` | `gpt-5.4-nano` | Model for query generation |
| `reranker.provider` | `openai` | Provider for reranking |
| `reranker.model` | `gpt-5.4-nano` | Model for reranking |
| `filters.max_age_months` | `36` | Papers older than this are excluded |
| `filters.high_citation_threshold` | `100` | Highly cited papers bypass age filter |
| `filters.require_abstract` | `true` | Drop papers without abstract |
| `filters.require_open_access` | `true` | Drop paywalled papers (arXiv always passes) |
| `retrieval.results_per_query` | `20` | Max papers per query per source |
| `retrieval.top_n_after_rerank` | `10` | Final papers returned |
| `sources.semantic_scholar` | `true` | Enable/disable S2 |
| `sources.arxiv` | `true` | Enable/disable arXiv |

---

## Using as a Python module

```python
from search import run_search, ResearchBrief

brief = ResearchBrief(
    system_description="RAG stack for legal document retrieval",
    primary_metric="Recall@10",
    current_value=0.61,
    target_value=0.75,
    dataset="LegalBench",
    tried_so_far="Dense retrieval with e5-large",
    prior_results="Recall@10 = 0.64",
    hardware="2x A100",
    timeline_days=21,
    failure_condition="No improvement after 3 weeks",
)

result = run_search(brief)

for paper in result.ranked_papers:
    print(f"{paper.rerank_score:.1f}  {paper.title}")
    print(f"     {paper.url}")
```

---

## Benchmarking Guide

### What to benchmark

The search pipeline has two separable sub-problems. Benchmark them independently.

---

### Benchmark A — Query Generation Quality

**Goal:** Verify that the 5 MECE queries are well-formed and recall the right literature.

#### Ground truth construction

1. Pick 10 well-defined research problems with known "gold" papers (papers that a
   human expert would immediately cite as essential reading).
2. Annotate gold papers per problem: `{problem_id → [gold_arxiv_ids]}`.
3. Run query generator on each problem with all three providers.

#### Metrics

| Metric | Formula | Target |
|--------|---------|--------|
| **Gold recall @K** | fraction of gold papers that appear in top-K S2/arXiv results when using the generated queries | ≥ 0.70 |
| **Query diversity** | mean pairwise cosine dissimilarity (embed queries with text-embedding-3-small) | ≥ 0.50 |
| **MECE score** | human rating: are queries mutually exclusive AND collectively exhaustive? (0–2) | ≥ 1.5 |
| **Query length distribution** | word count per query: target 5–15 words | p90 ≤ 15 |

#### Swap axis

Re-run with `provider ∈ {openai, anthropic, gemini}` and compare gold recall.

---

### Benchmark B — Reranker Quality

**Goal:** Verify that the reranker promotes relevant papers above noise.

#### Ground truth

Use the same 10 problems. For each, manually label each retrieved paper as:
- `relevant` (1)
- `partially_relevant` (0.5)
- `irrelevant` (0)

#### Metrics

| Metric | Formula | Target |
|--------|---------|--------|
| **NDCG@10** | Normalized Discounted Cumulative Gain at 10 | ≥ 0.70 |
| **Precision@5** | fraction of top-5 papers that are relevant | ≥ 0.60 |
| **Gold recall@10** | fraction of gold papers in top-10 | ≥ 0.75 |
| **Score calibration** | Pearson r between LLM score and human relevance label | ≥ 0.60 |

#### Ablation

Run reranker OFF (return random order from filters) vs ON. NDCG gain shows
whether the reranker adds value beyond retrieval alone.

---

### Benchmark C — End-to-End Coverage

**Goal:** Do the top-10 results contain actionable, implementable methods?

#### Human evaluation rubric (per top-10 set)

Score 0/1 per criterion:
1. At least 1 paper proposes a direct method improvement
2. At least 1 paper includes ablation studies
3. At least 1 paper reports results on the exact dataset in the brief
4. At least 1 paper is from the past 18 months
5. No obvious duplicates in top-10

Sum = coverage score (max 5). Target ≥ 4.

---

### Benchmark D — Cost and Latency

| Metric | Measurement |
|--------|-------------|
| Tokens used (query gen) | log `prompt_tokens + completion_tokens` |
| Tokens used (reranker) | same |
| Wall-clock time (total) | `time.perf_counter()` around `pipeline.run()` |
| Cost per run | tokens × per-token price |

Target: < $0.05 per run using gpt-5.4-nano.

---

### Running a benchmark

```python
# benchmark/run_search_benchmark.py  (to be created)
from search import run_search, ResearchBrief

GOLD = {
    "rag_retrieval": ["2312.10997", "2309.01431"],
    "sparse_dense_hybrid": ["2205.04733"],
    # ...
}

for problem_id, gold_ids in GOLD.items():
    result = run_search(load_brief(problem_id))
    retrieved_arxiv_ids = {p.arxiv_id for p in result.ranked_papers if p.arxiv_id}
    recall = len(set(gold_ids) & retrieved_arxiv_ids) / len(gold_ids)
    print(f"{problem_id}: recall@10 = {recall:.2f}")
```

---

## Thin Literature Handling

If fewer than 3 papers pass hard filters, the pipeline emits a
`thin_literature=True` flag and reason string. Recommended actions:

1. Relax `filters.max_age_months` (e.g. 48 or 60)
2. Set `filters.require_open_access: false`
3. Broaden the research brief (less specific metric/dataset)
4. Add a manual fallback query in `config.yaml`

---

## Next Steps (not yet implemented)

- [ ] Papers With Code metadata source
- [ ] Abstract embedding for semantic dedup (instead of ID-only)
- [ ] Caching layer (avoid re-fetching papers already in results store)
- [ ] Integration with `deep_analysis/` for automatic download + critique of top papers
