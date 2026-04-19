# Graph Report - .  (2026-04-19)

## Corpus Check
- 106 files · ~64,232 words
- Verdict: corpus is large enough that graph structure adds value.

## Summary
- 997 nodes · 2086 edges · 32 communities detected
- Extraction: 65% EXTRACTED · 35% INFERRED · 0% AMBIGUOUS · INFERRED: 740 edges (avg confidence: 0.5)
- Token cost: 0 input · 0 output

## God Nodes (most connected - your core abstractions)
1. `SearchConfig` - 95 edges
2. `ResearchBrief` - 74 edges
3. `Paper` - 70 edges
4. `PaperRecord` - 61 edges
5. `DownloadManager` - 59 edges
6. `LLMClient` - 39 edges
7. `LLMProvider` - 38 edges
8. `AsyncSessionStore` - 38 edges
9. `Tool` - 34 edges
10. `ReACTAgent` - 31 edges

## Surprising Connections (you probably didn't know these)
- `routes/transcribe.py — Voice transcription endpoint.  Accepts audio file uploads` --uses--> `WhisperService`  [INFERRED]
  routes/transcribe.py → voice/whisper_service.py
- `Transcribe an audio file to text.      Accepts any audio format supported by ffm` --uses--> `WhisperService`  [INFERRED]
  routes/transcribe.py → voice/whisper_service.py
- `routes/agents.py — REST endpoints for individual agents.  These are for simple r` --uses--> `ResearchBrief`  [INFERRED]
  routes/agents.py → services/search/models.py
- `Run hypothesis agent synchronously — returns idea JSON.` --uses--> `ResearchBrief`  [INFERRED]
  routes/agents.py → services/search/models.py
- `Generate experiment code from instructions.` --uses--> `ResearchBrief`  [INFERRED]
  routes/agents.py → services/search/models.py

## Communities

### Community 0 - "Community 0"
Cohesion: 0.04
Nodes (110): AnalysisEngine, AnalysisRunner, extract_critique_text(), _pdf_to_json(), search/analysis_runner.py ========================== Runs deep analysis on downl, Extract the human-readable critique text from a deep_analysis result.          F, Orchestrates deep analysis for papers in the download cache.      Usage:, Run deep analysis on a paper. Respects cache.          Args:             record: (+102 more)

### Community 1 - "Community 1"
Cohesion: 0.04
Nodes (35): jobs/pipeline_job.py — RQ job entry point for running agent pipelines.  RQ worke, Sync entry point called by RQ worker., run_pipeline_job(), _default_state(), core/session.py — Redis-backed session state.  Three clean boundaries:   1. Redi, Persist pipeline state back to Redis., Block up to RECONNECT_GRACE_SECONDS, polling every 2s. Returns True if reconnect, Dumb relay: Redis ↔ WebSocket.      NOT a BaseSession — agents never touch this. (+27 more)

### Community 2 - "Community 2"
Cohesion: 0.03
Nodes (92): AuthError, AuthRequest, create_jwt(), decode_jwt(), generate_email_code(), google_auth(), google_config(), google_exchange_code() (+84 more)

### Community 3 - "Community 3"
Cohesion: 0.04
Nodes (86): coding_endpoint(), CodingRequest, draft_endpoint(), DraftRequest, hypothesis_endpoint(), HypothesisRequest, routes/agents.py — REST endpoints for individual agents.  These are for simple r, Generate paper draft from idea + results. (+78 more)

### Community 4 - "Community 4"
Cohesion: 0.04
Nodes (54): _get_embeddings(), _get_model(), search/embedding_reranker.py ============================ Embedding-based paper, Load SentenceTransformer once, reuse across calls., Compute embeddings locally using SentenceTransformer., Rerank papers by cosine similarity between query embedding and paper embedding., rerank_by_embedding(), search/llm_client.py ==================== Thin, provider-agnostic LLM wrapper fo (+46 more)

### Community 5 - "Community 5"
Cohesion: 0.04
Nodes (43): e3_critic_tool(), services/tools/analysis.py — E3 deep analysis tools.  Used by hypothesis agent (, Run E3 enhanced two-pass critic on a paper or text., Run E3 critic specifically on our paper draft., review_with_e3_tool(), finalize_brief_tool(), services/tools/brief.py — ResearchBrief finalization tool (planner agent)., Finalize the ResearchBrief when all info is gathered. (+35 more)

### Community 6 - "Community 6"
Cohesion: 0.06
Nodes (27): build_system_prompt(), prompts/base.py — Prompt builder with caching-friendly structure.  All prompts f, Base ReACT agent using native tool calling.     Set `llm_provider = "anthropic"`, Override in subclass to reject premature finish. Return error string to reject,, Build a full system prompt with caching-friendly ordering.      Args:         st, Execute a tool and return the observation string., ReACTAgent, CodePlan (+19 more)

### Community 7 - "Community 7"
Cohesion: 0.07
Nodes (27): from_dict(), core/storage.py =============== UUID-based run storage with granular per-stage d, Manages UUID-based run directories with granular per-stage data.      All reads, Create a new run directory with UUID.          Returns:             The run UUID, Get the directory for a run. Raises if not found., Get the directory for a specific stage., Load the manifest for a run., Update specific fields of a run's manifest. (+19 more)

### Community 8 - "Community 8"
Cohesion: 0.09
Nodes (41): check_quota(), close_pool(), create_ext_token(), create_user_from_clerk(), delete_user(), get_pool(), get_tool_usage_breakdown(), get_usage_breakdown() (+33 more)

### Community 9 - "Community 9"
Cohesion: 0.09
Nodes (19): ABC, BaseTool, An abstract base class for defining custom tools.      Attributes:     ---------, BaseTool, AgentAction, IdeaOutput, Flat action model for the ideation agent.      The LLM must set `action` to one, S2 search works best with focused queries.         Truncate very long queries to (+11 more)

### Community 10 - "Community 10"
Cohesion: 0.11
Nodes (19): analyze_paper(), _hash_paper(), load_config(), deep_analysis/analyzer.py ========================== Core analysis orchestration, Run the E3 enhanced two-pass critique on a paper.      Drop-in replacement for t, Load config. Tries unified core.config first, then deep_analysis/config.yaml., Determine provider and model from config.     Falls back to ("openai", "gpt-5.4", _resolve_provider_and_model() (+11 more)

### Community 11 - "Community 11"
Cohesion: 0.11
Nodes (11): core/workspace.py — Workspace scanner + persistent context memory.  Each workspa, Read the context MD for a stage. Returns empty string if not found., Write/overwrite the context MD for a stage., Append a section to a stage's context MD without overwriting., Read ALL stage contexts concatenated — for full pipeline awareness., Append to the session log., Find files matching glob pattern, return relative paths., Manages persistent context for a workspace. (+3 more)

### Community 12 - "Community 12"
Cohesion: 0.2
Nodes (14): create_client(), _current_backend(), get_batch_responses_from_llm(), get_response_from_llm(), get_structured_response_from_llm(), _gpu_env_for_model(), _ollama_chat(), _openai_chat() (+6 more)

### Community 13 - "Community 13"
Cohesion: 0.17
Nodes (15): call_openai_chat(), call_openai_chat_async(), call_openai_vision(), _encode_image(), _get_async_client(), get_openai_structured(), _get_sync_client(), noteweave/backends/openai_backend.py ──────────────────────────────────── OpenAI (+7 more)

### Community 14 - "Community 14"
Cohesion: 0.17
Nodes (15): _build_idea_query(), _download_huggingface(), _download_kaggle(), extract_dataset_from_instructions(), _parse_dataset_results(), pick_dataset(), utils/dataset_utils.py — Async WebSocket-aware dataset picker.  All dataset sear, Scan instructions.md for explicit dataset mentions.     Returns {source, id} if (+7 more)

### Community 15 - "Community 15"
Cohesion: 0.16
Nodes (11): _build_header(), _build_plan_block(), _build_rank_block(), _parse_rankings(), RankedPaper, recommender/engine.py ====================== Refactored recommendation engine —, # NOTE: The full _PLAN_SYSTEM_PROMPT and _PLAN_USER_TEMPLATE from, A paper with its trustworthiness ranking from Phase 1. (+3 more)

### Community 16 - "Community 16"
Cohesion: 0.2
Nodes (12): _async_openai_client(), claude_stream(), llm_response(), llm_stream(), llm_structured(), log_token_usage(), log_tool_call(), utils/llm_utils.py — Async LLM helpers for the NoteWeave backend.  Keys are read (+4 more)

### Community 17 - "Community 17"
Cohesion: 0.21
Nodes (8): _build_header(), ProgressGenerator, recommender/progress.py ======================== Generates and manages progress., Generates progress.md documents from experimental plans.      Uses the LLM to cr, Args:             llm_provider: A core.LLMProvider instance. If None, progress.m, Generate a progress.md document.          Args:             brief_text: The rese, Generate progress.md using LLM., Generate a template progress.md without LLM — structured for continuation engine

### Community 18 - "Community 18"
Cohesion: 0.2
Nodes (11): bind_context(), clear_context(), configure_logging(), get_logger(), _log_dir(), core/logger.py — Structured logging for the NoteWeave backend.  Writes JSONL to, Return a structlog logger. Call configure_logging() first (main.py does)., Attach key/value pairs to every subsequent log line in this context.      Call a (+3 more)

### Community 19 - "Community 19"
Cohesion: 0.2
Nodes (6): routes/transcribe.py — Voice transcription endpoint.  Accepts audio file uploads, Transcribe an audio file to text.      Accepts any audio format supported by ffm, transcribe_audio(), voice/whisper_service.py — Singleton wrapper around faster-whisper.  Uses Oriser, Transcribe an audio file. Returns {"text": str, "language": str}., WhisperService

### Community 20 - "Community 20"
Cohesion: 0.27
Nodes (9): _format_review(), _llm_fallback_review(), agents/tools_e3.py — Shared E3 critic tool for hypothesis and reviewer agents., Format E3 review result into readable text., Run E3 enhanced two-pass critic on text content.      Args:         text: Paper/, Fallback: LLM-based review when E3 is unavailable., Convert text to {section_name: text} dict for E3., run_e3_critic() (+1 more)

### Community 21 - "Community 21"
Cohesion: 0.39
Nodes (8): _extract_title(), _flatten_paper_json(), _load_api_key(), main(), _parse_synthesis(), experiments/single_shot_critic/enhanced_two_pass.py ============================, run_enhanced_two_pass(), _save_json()

### Community 22 - "Community 22"
Cohesion: 0.38
Nodes (6): call_anthropic_chat(), call_anthropic_chat_with_retry(), _get_client(), noteweave/backends/anthropic_backend.py ────────────────────────────────────────, Sync Anthropic chat call. Returns full content string.      Note: Anthropic's te, Anthropic chat with exponential backoff retry on rate limit / API errors.

### Community 23 - "Community 23"
Cohesion: 0.33
Nodes (5): get_redis(), get_redis_sync(), core/redis_client.py — Async + sync Redis connection pools.  - Async pool: used, Async Redis client for the web process., Sync Redis client for RQ workers.

### Community 24 - "Community 24"
Cohesion: 0.5
Nodes (3): configure_redis(), core/redis_setup.py — Apply Redis config at server startup.  Same config for loc, Apply production-grade Redis config. Idempotent — safe to call on every startup.

### Community 25 - "Community 25"
Cohesion: 0.67
Nodes (1): worker.py — RQ worker entry point.  Usage:     python worker.py

### Community 26 - "Community 26"
Cohesion: 0.67
Nodes (1): routes/health.py — Simple health-check endpoint.

### Community 27 - "Community 27"
Cohesion: 1.0
Nodes (1): Prompts for the hypothesis / ideation agent.  Source: perform_ideation_temp_free

### Community 28 - "Community 28"
Cohesion: 1.0
Nodes (1): Abstract method that should be implemented by subclasses to define the functiona

### Community 29 - "Community 29"
Cohesion: 1.0
Nodes (1): Parse LLM ranking JSON response.

### Community 30 - "Community 30"
Cohesion: 1.0
Nodes (1): Generate a filesystem-safe slug from a paper title.

### Community 31 - "Community 31"
Cohesion: 1.0
Nodes (1): Create a PaperRecord from a search Paper.

## Knowledge Gaps
- **191 isolated node(s):** `deep_analysis/main.py ====================== CLI entry point for the deep_analys`, `Spawn RQ worker subprocesses. Returns list of Popen objects.`, `Terminate all worker subprocesses.`, `worker.py — RQ worker entry point.  Usage:     python worker.py`, `Routing decision from the supervisor LLM.` (+186 more)
  These have ≤1 connection - possible missing edges or undocumented components.
- **Thin community `Community 27`** (2 nodes): `prompts.py`, `Prompts for the hypothesis / ideation agent.  Source: perform_ideation_temp_free`
  Too small to be a meaningful cluster - may be noise or needs more connections extracted.
- **Thin community `Community 28`** (1 nodes): `Abstract method that should be implemented by subclasses to define the functiona`
  Too small to be a meaningful cluster - may be noise or needs more connections extracted.
- **Thin community `Community 29`** (1 nodes): `Parse LLM ranking JSON response.`
  Too small to be a meaningful cluster - may be noise or needs more connections extracted.
- **Thin community `Community 30`** (1 nodes): `Generate a filesystem-safe slug from a paper title.`
  Too small to be a meaningful cluster - may be noise or needs more connections extracted.
- **Thin community `Community 31`** (1 nodes): `Create a PaperRecord from a search Paper.`
  Too small to be a meaningful cluster - may be noise or needs more connections extracted.

## Suggested Questions
_Questions this graph is uniquely positioned to answer:_

- **Why does `BaseSession` connect `Community 4` to `Community 1`, `Community 9`?**
  _High betweenness centrality (0.161) - this node is a cross-community bridge._
- **Why does `search/pipeline.py ================== Orchestrates the full search pipeline:` connect `Community 4` to `Community 0`, `Community 6`?**
  _High betweenness centrality (0.151) - this node is a cross-community bridge._
- **Why does `SearchConfig` connect `Community 0` to `Community 3`, `Community 4`, `Community 5`?**
  _High betweenness centrality (0.125) - this node is a cross-community bridge._
- **Are the 92 inferred relationships involving `SearchConfig` (e.g. with `services/tools/exploration_tools.py — Granular tools for the Exploration agent.` and `Search Semantic Scholar and/or arXiv with a single query.`) actually correct?**
  _`SearchConfig` has 92 INFERRED edges - model-reasoned connections that need verification._
- **Are the 71 inferred relationships involving `ResearchBrief` (e.g. with `services/tools/brief.py — ResearchBrief finalization tool (planner agent).` and `Finalize the ResearchBrief when all info is gathered.`) actually correct?**
  _`ResearchBrief` has 71 INFERRED edges - model-reasoned connections that need verification._
- **Are the 67 inferred relationships involving `Paper` (e.g. with `services/tools/exploration_tools.py — Granular tools for the Exploration agent.` and `Search Semantic Scholar and/or arXiv with a single query.`) actually correct?**
  _`Paper` has 67 INFERRED edges - model-reasoned connections that need verification._
- **Are the 58 inferred relationships involving `PaperRecord` (e.g. with `services/tools/exploration_tools.py — Granular tools for the Exploration agent.` and `Search Semantic Scholar and/or arXiv with a single query.`) actually correct?**
  _`PaperRecord` has 58 INFERRED edges - model-reasoned connections that need verification._