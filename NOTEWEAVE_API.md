# Noteweave Research API

Programmatic access to Noteweave's paper search and deep-paper-review engine.
Built for research tools, IDE plugins, and conference partners who want to
embed paper discovery and structured paper reviews into their own product.

- **Base URL (production):** `https://api.noteweave.io`
- **Auth:** Bearer token (`Authorization: Bearer <token>`)
- **Endpoints:** 3 (search, single review, batch review)
- **Response format:** JSON, UTF-8
- **Long-running calls:** the request stays open until the work finishes
  (typical 25–150 s) or the server times out at 180 s.

---

## 1. Getting a token

Two token types are accepted; both go in the same `Authorization: Bearer …`
header.

| Type | Prefix | Where to get it | Lifetime |
|---|---|---|---|
| **API token** | `nw_ext_…` | Account dashboard at `https://noteweave.io/settings` → *API tokens* → *Create* | 90 days, rotatable |
| **Session JWT** | (no prefix) | Browser login flow at `https://noteweave.io` | 7 days |

For server-to-server integrations always use the **API token** — it doesn't
expire mid-session, you can name it per environment (`prod`, `staging`,
`partner-X`), and you can revoke a single token without changing your account
password.

Each token is bound to one user account. The plan and credit limits on that
account apply to every API call made with the token.

---

## 2. Plans and rate limits

Two orthogonal limits apply to every call:

1. **Monthly credit budget** — per plan, resets on the 1st of each month.
2. **Sliding-window rate limit** — per endpoint, per user.

### 2.1 Monthly credits per plan

| Plan | `analyses` (paper reviews) | `web_searches` (paper search) |
|---|---:|---:|
| Free | 4 / mo | 10 / mo |
| Pro (₹1,799 / $18.99) | 40 / mo | 250 / mo |
| Premium (₹3,899 / $39.99) | 100 / mo | 1,000 / mo |
| Enterprise | custom | custom |

**Pay-as-you-go (PAYG):** Pro and Premium accounts can opt in to PAYG at
`https://noteweave.io/settings`. Once monthly credits are spent, further
calls succeed and are billed at:

- Paper review: **$0.25** per review
- Paper search: **$0.005** per search

A hard cap stops PAYG billing once a user hits 5× their monthly credit limit
(safety against runaway scripts). Invoiced monthly.

### 2.2 Rate limits per endpoint

Per-user sliding window. Exceeding either window returns **429 Too Many
Requests** with a `Retry-After` header (seconds).

| Endpoint | Per minute | Per hour |
|---|---:|---:|
| `POST /research/search` | 20 | 200 |
| `POST /research/e3_review` | 5 | 50 |
| `POST /research/e3_review_batch` | 2 | 20 |

---

## 3. Domain pills

`pill` is a research-domain hint. It selects the right reviewer persona for
paper reviews and biases search relevance. Pass the same value to both
endpoints when working in one domain. If you don't know which to pick, omit
the field — the API falls back to a general-purpose default.

| Value | Best for |
|---|---|
| `general` | Generic / cross-domain queries (default for `/search`). |
| `artificial_intelligence` | ML, deep learning, LLMs, RL, generative models. |
| `computer_science` | Systems, distributed computing, databases, theory, HCI. |
| `data_science` | Statistical modeling, applied analytics, MLOps. |
| `molecular_cellular_biology` | Cell biology, molecular biology, genetics. |
| `systems_biology` | Networks, omics, computational biology. |
| `neuroscience_cognition` | Neuroscience, cognitive science, brain imaging. |
| `cancer_oncology` | Tumor biology, oncology trials, cancer genomics. |
| `clinical_medicine` | RCTs, clinical guidelines, diagnostics. |
| `mental_health` | Psychiatry, psychology of disorders, therapy. |
| `public_health` | Epidemiology, health policy, population studies. |
| `pharmacology_drug_development` | Drug discovery, pharmacokinetics, trials. |
| `physics` | Condensed matter, quantum, particle, theoretical. |
| `astronomy_astrophysics` | Cosmology, astrophysics, planetary science. |
| `chemistry` | Organic, inorganic, physical, computational chemistry. |
| `materials_science` | Materials, polymers, nanostructures, semiconductors. |
| `mathematics` | Pure & applied math, topology, analysis, algebra. |
| `statistics` | Statistical theory, methodology, probabilistic models. |
| `economics_finance` | Econometrics, finance, behavioral economics. |
| `social_sciences` | Sociology, political science, anthropology. |
| `psychology_behavior` | Behavioral psychology, social psychology. |

---

## 4. Endpoints

### 4.1 `POST /research/search`

Search academic papers across a broad multi-source index. Accepts a natural-
language query and returns deduplicated, relevance-ranked results.

**Cost:** 1 `web_searches` credit per successful call.

**Request — `application/json`:**

```json
{
  "query": "sparse mixture of experts scaling laws",
  "pill": "artificial_intelligence",
  "limit": 15
}
```

| Field | Type | Required | Default | Notes |
|---|---|---|---|---|
| `query` | string | ✅ | — | 1–500 chars. Free-form natural language. |
| `pill` | string | ❌ | `"general"` | One of the values in §3 Domain pills. Hints relevance; doesn't hard-filter. |
| `limit` | int | ❌ | `15` | 1–50. Soft cap; the final result count is usually higher because multiple sub-queries run in parallel. |

**Response — `200 OK`:**

```json
{
  "papers": [
    {
      "title": "Scaling Laws for Fine-Grained Mixture of Experts",
      "authors": ["Jakub Krajewski", "Jan Ludziejewski", "..."],
      "year": 2024,
      "abstract": "This study investigated scaling laws for fine-grained MoE...",
      "arxiv_id": "2402.07871",
      "doi": null,
      "url": "https://arxiv.org/abs/2402.07871",
      "pdf_url": "https://arxiv.org/pdf/2402.07871.pdf",
      "source": "arxiv",
      "citation_count": 14,
      "venue": null,
      "rank": 1
    }
  ],
  "total": 70,
  "providers": { "preprint_index": 62, "web": 8 },
  "rationale": "Pure topical query with no DOI/author/venue filter."
}
```

| Field | Type | Notes |
|---|---|---|
| `papers[].title` | string | |
| `papers[].authors` | string[] | Up to 10 names. |
| `papers[].year` | int \| null | Publication year if known. |
| `papers[].abstract` | string | Up to ~800 chars. |
| `papers[].arxiv_id` | string \| null | When available. |
| `papers[].doi` | string \| null | When available. |
| `papers[].url` | string \| null | Landing page. |
| `papers[].pdf_url` | string \| null | Direct PDF link when available. |
| `papers[].source` | string | The provider this record came from. |
| `papers[].citation_count` | int | 0 if unknown. |
| `papers[].venue` | string \| null | Journal/conference name; `null` for preprints. |
| `papers[].rank` | int | 1-based; lower = more relevant. |
| `total` | int | Number of papers in the `papers` array. |
| `providers` | object | Breakdown of how many results came from each upstream provider. |
| `rationale` | string \| null | One-line explanation of how the query was interpreted. Useful for debugging. |

**Typical latency:** 15–40 s.

**Example:**

```bash
curl -X POST https://api.noteweave.io/research/search \
  -H "Authorization: Bearer $NOTEWEAVE_TOKEN" \
  -H "Content-Type: application/json" \
  -d '{
    "query": "retrieval augmented generation evaluation benchmarks",
    "pill": "artificial_intelligence",
    "limit": 10
  }'
```

---

### 4.2 `POST /research/e3_review`

Run a structured, persona-conditioned deep review on a single paper. The
review covers methodology, novelty, soundness, results, and limitations.
Reviewer expertise is selected by `pill` (e.g. ML reviewer for AI papers,
clinician for medical papers).

**Cost:** 1 `analyses` credit per successful call.

**Input — `multipart/form-data`.** Supply **exactly one** of `file` or `text`:

| Field | Type | Required | Default | Notes |
|---|---|---|---|---|
| `file` | PDF upload | ❌ * | — | ≤ 50 MB. Must be a real PDF (declared `application/pdf` and starting with the `%PDF` magic header). The backend extracts text from the PDF; figure images are not consumed (review is text-based). |
| `text` | string | ❌ * | — | ≥ 100 chars of pre-extracted text or markdown. Use when you've already extracted the paper yourself. |
| `title` | string | ❌ | `""` | ≤ 500 chars. Display label, doesn't affect the review. |
| `domain` | string | ❌ | `"auto"` | Fine-grained domain hint. Common values: `auto`, `nlp`, `cv`, `rl`, `biology`, `chemistry`. `auto` lets the model infer. |
| `pill` | string | ❌ | `""` | One of the values in §3 Domain pills. **Strongly recommended** — picks the expert reviewer persona for accurate domain-specific feedback. |

\* Exactly one of `file` / `text` is required. Supplying both, or neither, returns 422.

**Response — `200 OK`:**

```json
{
  "title": "Scaling Laws for Fine-Grained MoE",
  "review": "## TECHNICAL SUMMARY\n\nThe paper studies decoder-only Transformer language models...",
  "domain": "auto",
  "pill": "artificial_intelligence"
}
```

| Field | Type | Notes |
|---|---|---|
| `title` | string | Echoed from the request. |
| `review` | string | Markdown. Typically 20–35 KB. Sections include `TECHNICAL SUMMARY`, `STRENGTHS`, `LIMITATIONS`, `METHODOLOGY CRITIQUE`, and `RECOMMENDATIONS`. |
| `domain` | string | Echoed from the request. |
| `pill` | string | Echoed from the request. |

**Typical latency:**
- Text input: 60–120 s
- PDF upload (≤ 2 MB): 90–150 s
- PDF upload (large): up to 170 s

**Examples:**

```bash
# PDF upload
curl -X POST https://api.noteweave.io/research/e3_review \
  -H "Authorization: Bearer $NOTEWEAVE_TOKEN" \
  -F "file=@paper.pdf" \
  -F "title=Attention Is All You Need" \
  -F "pill=artificial_intelligence"

# Pre-extracted text
curl -X POST https://api.noteweave.io/research/e3_review \
  -H "Authorization: Bearer $NOTEWEAVE_TOKEN" \
  -F "text=$(cat paper.md)" \
  -F "title=My Paper" \
  -F "domain=nlp" \
  -F "pill=artificial_intelligence"
```

Python example:

```python
import requests

with open("paper.pdf", "rb") as f:
    resp = requests.post(
        "https://api.noteweave.io/research/e3_review",
        headers={"Authorization": f"Bearer {token}"},
        files={"file": ("paper.pdf", f, "application/pdf")},
        data={
            "title": "My paper",
            "pill": "artificial_intelligence",
        },
        timeout=200,  # server caps at 180 s; give the client a little extra
    )
resp.raise_for_status()
print(resp.json()["review"])
```

---

### 4.3 `POST /research/e3_review_batch`

Same reviewer as `/e3_review`, but takes up to 10 papers and runs them
concurrently. Useful when triaging a search result set.

**Cost:** 1 `analyses` credit per **successfully reviewed** paper. Papers
that fail (empty text, parse error, etc.) are returned with an `error` field
and do not consume a credit.

**Request — `application/json`:**

```json
{
  "papers": [
    {
      "title": "RAG-Fusion",
      "text": "## Abstract\nWe propose RAG-Fusion: ...",
      "pill": "artificial_intelligence",
      "domain": "auto"
    },
    {
      "title": "ColBERTv3 quantization",
      "text": "## Abstract\nColBERTv3 reduces index size by 4.2x...",
      "pill": "artificial_intelligence"
    }
  ]
}
```

| Field | Type | Required | Notes |
|---|---|---|---|
| `papers` | array | ✅ | 1–10 items. |
| `papers[].title` | string | ✅ | 1–500 chars. |
| `papers[].text` | string | ✅ | ≥ 100 chars of pre-extracted text. PDF upload is not supported in batch — use parallel single-paper calls if you need PDF input. |
| `papers[].pill` | string | ❌ | One of the values in §3 Domain pills. |
| `papers[].domain` | string | ❌ | Default `"auto"`. |

**Response — `200 OK`:**

```json
{
  "results": [
    { "title": "RAG-Fusion", "review": "## TECHNICAL SUMMARY\n...", "error": null },
    { "title": "ColBERTv3 quantization", "review": "## TECHNICAL SUMMARY\n...", "error": null }
  ],
  "total": 2
}
```

Per-paper `error` is `null` on success, or a short string on failure. The
HTTP status is **200** even if some papers errored — the overall call
succeeded; individual papers report per row. Check each row's `error`.

**Typical latency:** 60–180 s for 2–10 papers. Concurrent fan-out — adding
more papers doesn't proportionally extend the wait.

---

## 5. Error responses

All errors are JSON: `{ "detail": <string or object> }`. The HTTP status
code is the source of truth — the `detail` is for humans / logs.

### 5.1 Status code reference

| HTTP | Meaning | When it happens | Retry? |
|---:|---|---|---|
| **200** | OK | Successful response. | — |
| **401** | Unauthorized | Missing/malformed `Authorization` header, or token is invalid, expired, or revoked. | No — fix the token. |
| **402** | Payment Required | Plan quota exhausted (tokens, analyses, or web_searches) and PAYG not enabled, OR trial ended on Free plan. | After upgrade or PAYG enable. |
| **413** | Payload Too Large | `e3_review` PDF upload exceeds 50 MB. | No — shrink the PDF. |
| **415** | Unsupported Media Type | `e3_review` `file` upload with a non-PDF `Content-Type`. | No — send a real PDF. |
| **422** | Unprocessable Entity | Missing required field, wrong type, both `file` & `text` supplied, `text` too short, PDF missing `%PDF` magic header, or schema validation failed. | No — fix the request. |
| **429** | Too Many Requests | Per-user per-endpoint rate limit hit. Response includes `Retry-After: <seconds>` header. | Yes, after the delay. |
| **502** | Bad Gateway | Upstream processing error inside the backend. The `detail` carries a short description. | Usually yes — most are transient. |
| **504** | Gateway Timeout | The request didn't finish within 180 s. | Yes — if it happens repeatedly, the input is probably too large. |

### 5.2 The 402 (quota) response is structured

When the plan quota is hit, `detail` is a JSON object (not a plain string):

```json
{
  "detail": {
    "reason": "analyses",
    "plan": "free",
    "message": "Deep-analysis credits exhausted on plan=free. Upgrade or enable pay-as-you-go at noteweave.io/settings."
  }
}
```

`reason` is one of:

| Value | Meaning |
|---|---|
| `tokens` | LLM token budget for the month is gone. |
| `analyses` | Paper-review credits for the month are gone. |
| `web_searches` | Paper-search credits for the month are gone. |
| `trial_expired` | Free 14-day trial ended; user must upgrade or enable PAYG. |
| `unknown_user` | Token decoded successfully but the user row doesn't exist (rare; treat as auth failure). |

Build your client to check `error.detail.reason` and surface a useful
upgrade prompt — you can drop the raw `message` and replace with your own UX.

### 5.3 The 429 (rate limit) response

```
HTTP/1.1 429 Too Many Requests
Retry-After: 42
Content-Type: application/json

{ "detail": "Rate limit exceeded for e3_review: 5 requests/minute. Retry after 42s." }
```

The `Retry-After` header is authoritative — honor it. Window labels in the
message are `minute` or `hour`.

### 5.4 The 422 validation messages

Validation messages are stable; you can match on them programmatically.

| `detail` string | Endpoint | Cause |
|---|---|---|
| `Provide either \`file\` (PDF upload) or \`text\` (pre-extracted markdown).` | `/e3_review` | Both omitted. |
| `Provide only one of \`file\` or \`text\`, not both.` | `/e3_review` | Both supplied. |
| `Uploaded PDF is empty.` | `/e3_review` | `file` is 0 bytes. |
| `File does not look like a PDF (missing %PDF header).` | `/e3_review` | First 4 bytes ≠ `%PDF`. |
| `\`text\` must be at least 100 characters.` | `/e3_review` | Pre-extracted text too short. |
| `query must be 1-500 chars` | `/search` | Invalid `query`. |
| `papers must contain 1-10 items` | `/e3_review_batch` | Wrong array size. |

Schema-validation 422s come with the standard shape:

```json
{
  "detail": [
    {
      "type": "string_too_short",
      "loc": ["body", "query"],
      "msg": "String should have at least 1 character",
      "input": ""
    }
  ]
}
```

### 5.5 Authentication failures (401)

| `detail` string | Cause |
|---|---|
| `Missing Bearer token` | No `Authorization` header, or it doesn't start with `Bearer `. |
| `Invalid or revoked extension token` | API token not found, revoked, or expired. |
| `Token expired` | JWT past its expiry. |
| `Invalid token signature` | JWT signature mismatch. |

---

## 6. Conventions and gotchas

- **Timeouts:** Configure your HTTP client for **at least 200 s** total
  timeout. The server caps polling at 180 s; anything shorter on your side
  will abort calls that would have succeeded.
- **Concurrency:** Each token is independently rate-limited. Two separate
  partner integrations on the same plan should use two separate tokens.
- **No webhooks today.** All calls are synchronous request/response. Plan
  for long-lived HTTP connections — most reverse proxies need explicit
  `proxy_read_timeout: 200s` configuration.
- **Sort order:** `/research/search` returns papers sorted by `rank`
  ascending (best first). Use `rank`, not array index, if you cache and
  merge across calls.
- **Plain-text safety:** `review` content is markdown intended for direct
  rendering. It will contain `#` headings, `**bold**`, code fences, and the
  occasional table. It does not contain HTML.
- **PDF size sweet spot:** 0.5–5 MB. PDFs above 25 MB will work but may
  push total latency near the 180 s ceiling.
- **No PHI without a BAA:** Your `query`, `text`, and `title` fields are
  logged server-side for debugging for 7 days, then purged. Do not send
  protected health information or regulated data without a signed BAA.

---

## 7. Quick reference card

```
GET  /health                                                                                    no auth
POST /research/search             body=JSON {query, pill?, limit?}                              auth ✓  cost: 1 web_search
POST /research/e3_review          body=multipart (file XOR text) + title?, domain?, pill?       auth ✓  cost: 1 analysis
POST /research/e3_review_batch    body=JSON {papers: [{title, text, pill?, domain?}, ...]}      auth ✓  cost: 1 analysis / successful paper
```

Errors: **401** auth · **402** quota (structured) · **413/415/422** input · **429** rate · **502** upstream · **504** timeout.

---

## 8. Support

- Email: `contact@noteweave.io`
- Partnership / conference integrations: `yashwardhan@noteweave.io`

Last reviewed: 2026-05-25.
