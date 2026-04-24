# Graph Report - .  (2026-04-24)

## Corpus Check
- 190 files · ~268,786 words
- Verdict: corpus is large enough that graph structure adds value.

## Summary
- 1892 nodes · 3810 edges · 53 communities detected
- Extraction: 77% EXTRACTED · 23% INFERRED · 0% AMBIGUOUS · INFERRED: 859 edges (avg confidence: 0.5)
- Token cost: 0 input · 0 output

## God Nodes (most connected - your core abstractions)
1. `SearchConfig` - 97 edges
2. `ResearchBrief` - 76 edges
3. `Paper` - 72 edges
4. `PaperRecord` - 67 edges
5. `DownloadManager` - 61 edges
6. `AsyncSessionStore` - 60 edges
7. `Tool` - 47 edges
8. `LLMProvider` - 43 edges
9. `LLMClient` - 39 edges
10. `ReACTAgent` - 38 edges

## Surprising Connections (you probably didn't know these)
- `deep_analysis/main.py ====================== CLI entry point for the deep_analys` --uses--> `NoteweaveClient`  [INFERRED]
  backend/services/deep_analysis/main.py → frontend/cli/noteweave_cli/client.py
- `Interactive workspace setup on first run, or load saved workspace.` --uses--> `NoteweaveClient`  [INFERRED]
  frontend/cli/noteweave_cli/main.py → frontend/cli/noteweave_cli/client.py
- `Scan workspace and show what's there — like a checkpoint resume.` --uses--> `NoteweaveClient`  [INFERRED]
  frontend/cli/noteweave_cli/main.py → frontend/cli/noteweave_cli/client.py
- `List files matching a glob pattern in the workspace.` --uses--> `NoteweaveClient`  [INFERRED]
  frontend/cli/noteweave_cli/main.py → frontend/cli/noteweave_cli/client.py
- `Read and display a file with syntax highlighting.` --uses--> `NoteweaveClient`  [INFERRED]
  frontend/cli/noteweave_cli/main.py → frontend/cli/noteweave_cli/client.py

## Communities

### Community 0 - "Community 0"
Cohesion: 0.02
Nodes (233): coding_endpoint(), CodingRequest, draft_endpoint(), DraftRequest, hypothesis_endpoint(), HypothesisRequest, routes/agents.py — REST endpoints for individual agents.  These are for simple r, Generate paper draft from idea + results. (+225 more)

### Community 1 - "Community 1"
Cohesion: 0.02
Nodes (73): jobs/pipeline_job.py — RQ job entry point for running agent pipelines.  RQ worke, Sync entry point called by RQ worker., run_pipeline_job(), _default_state(), core/session.py — Redis-backed session state.  Three clean boundaries:   1. Redi, Used by RQ worker processes. All Redis ops are sync (blocking is fine)., Persist pipeline state back to Redis., Block up to RECONNECT_GRACE_SECONDS, polling every 2s. Returns True if reconnect (+65 more)

### Community 2 - "Community 2"
Cohesion: 0.03
Nodes (137): analyze_paper_from_file(), appendAgentMessage(), _appendAgentMsgEl(), appendAgentSwitch(), _appendAgentSwitchEl(), appendDraftSection(), appendErrorMessage(), appendLoginPromptMessage() (+129 more)

### Community 3 - "Community 3"
Cohesion: 0.02
Nodes (85): e3_critic_tool(), services/tools/analysis.py — E3 deep analysis tools.  Used by hypothesis agent (, Run E3 enhanced two-pass critic on a paper or text., Run E3 critic specifically on our paper draft., review_with_e3_tool(), build_system_prompt(), services/search/fusion/providers/base.py — Shared context object for providers., Plain-English summary of what the agent wants to do. Shown in the         Ask-mo (+77 more)

### Community 4 - "Community 4"
Cohesion: 0.03
Nodes (55): a(), an(), At(), bn(), bt(), c(), cr(), Ct() (+47 more)

### Community 5 - "Community 5"
Cohesion: 0.02
Nodes (34): api(), changePlan(), deleteAccount(), generateToken(), getActivity(), getExtensionStatus(), getPlanOptions(), getProfile() (+26 more)

### Community 6 - "Community 6"
Cohesion: 0.04
Nodes (76): _build_query(), _fetch_xml(), _parse_feed(), Provider: arXiv — uses the arXiv Export API directly (not the `arxiv` Python lib, Build the arXiv `search_query` param.      Strategy:       - If hints (category, Return (sortBy, sortOrder) matching the requested fusion sort., search(), _sort_for() (+68 more)

### Community 7 - "Community 7"
Cohesion: 0.04
Nodes (75): auth_headers(), AuthError, AuthRequest, create_jwt(), decode_jwt(), generate_email_code(), get_token(), google_auth() (+67 more)

### Community 8 - "Community 8"
Cohesion: 0.08
Nodes (13): d, handler(), hr(), jr(), Kr(), m(), p(), pn() (+5 more)

### Community 9 - "Community 9"
Cohesion: 0.07
Nodes (3): AgentClient, BftsRunner, FileSystemBridge

### Community 10 - "Community 10"
Cohesion: 0.07
Nodes (27): from_dict(), core/storage.py =============== UUID-based run storage with granular per-stage d, Manages UUID-based run directories with granular per-stage data.      All reads, Create a new run directory with UUID.          Returns:             The run UUID, Get the directory for a run. Raises if not found., Get the directory for a specific stage., Load the manifest for a run., Update specific fields of a run's manifest. (+19 more)

### Community 11 - "Community 11"
Cohesion: 0.08
Nodes (43): check_quota(), close_pool(), create_ext_token(), create_user_from_clerk(), delete_user(), get_pool(), get_tool_usage_breakdown(), get_usage_breakdown() (+35 more)

### Community 12 - "Community 12"
Cohesion: 0.07
Nodes (19): BftsRunner, bfts_runner.py — Manages a noteweave-bfts subprocess on the client side.  Respon, Start the BFTS process. Returns when BFTS completes.          Args:, Read JSON lines from BFTS stdout and handle them.         Runs in the async even, Forward LLM request to backend /bfts/llm and send response back to BFTS., Send a JSON message to the BFTS process via stdin., Read BFTS stderr and print to console., Send stop command to BFTS process. (+11 more)

### Community 13 - "Community 13"
Cohesion: 0.08
Nodes (10): getAnonymousId(), identify(), isProd(), resetIdentity(), send(), track(), activate(), promptReloadAfterInstall() (+2 more)

### Community 14 - "Community 14"
Cohesion: 0.09
Nodes (19): ABC, BaseTool, An abstract base class for defining custom tools.      Attributes:     ---------, BaseTool, AgentAction, IdeaOutput, Flat action model for the ideation agent.      The LLM must set `action` to one, S2 search works best with focused queries.         Truncate very long queries to (+11 more)

### Community 15 - "Community 15"
Cohesion: 0.12
Nodes (17): AppConfig, LLMModelConfig, Top-level configuration for the entire pipeline.      All modules receive this (, Get API key for a provider., Configuration for a single LLM provider/model pair., clear_usage_context(), core/llm_provider.py ==================== Unified, provider-agnostic LLM client., Single system+user turn with automatic retry.          Returns:             Raw (+9 more)

### Community 16 - "Community 16"
Cohesion: 0.1
Nodes (17): init_terminal(), executor.py — Local code execution and file writing.  Uses tmux for live termina, Initialize tmux terminal session for live command execution., Write content to a file in the workspace., Execute a command — uses tmux if available, else subprocess., Read a file from the workspace., read_file(), run_code() (+9 more)

### Community 17 - "Community 17"
Cohesion: 0.11
Nodes (11): core/workspace.py — Workspace scanner + persistent context memory.  Each workspa, Read the context MD for a stage. Returns empty string if not found., Write/overwrite the context MD for a stage., Append a section to a stage's context MD without overwriting., Read ALL stage contexts concatenated — for full pipeline awareness., Append to the session log., Find files matching glob pattern, return relative paths., Manages persistent context for a workspace. (+3 more)

### Community 18 - "Community 18"
Cohesion: 0.18
Nodes (16): _coerce_row(), crawl_all(), crawl_server(), _fetch_page(), _get_state(), _parse_date(), services/search/fusion/crawler.py — bioRxiv + medRxiv incremental crawler.  Runs, UPSERT rows by DOI. Returns number of rows written. (+8 more)

### Community 19 - "Community 19"
Cohesion: 0.2
Nodes (14): create_client(), _current_backend(), get_batch_responses_from_llm(), get_response_from_llm(), get_structured_response_from_llm(), _gpu_env_for_model(), _ollama_chat(), _openai_chat() (+6 more)

### Community 20 - "Community 20"
Cohesion: 0.17
Nodes (15): call_openai_chat(), call_openai_chat_async(), call_openai_vision(), _encode_image(), _get_async_client(), get_openai_structured(), _get_sync_client(), noteweave/backends/openai_backend.py ──────────────────────────────────── OpenAI (+7 more)

### Community 21 - "Community 21"
Cohesion: 0.17
Nodes (15): _build_idea_query(), _download_huggingface(), _download_kaggle(), extract_dataset_from_instructions(), _parse_dataset_results(), pick_dataset(), utils/dataset_utils.py — Async WebSocket-aware dataset picker.  All dataset sear, Scan instructions.md for explicit dataset mentions.     Returns {source, id} if (+7 more)

### Community 22 - "Community 22"
Cohesion: 0.16
Nodes (11): _build_header(), _build_plan_block(), _build_rank_block(), _parse_rankings(), RankedPaper, recommender/engine.py ====================== Refactored recommendation engine —, # NOTE: The full _PLAN_SYSTEM_PROMPT and _PLAN_USER_TEMPLATE from, A paper with its trustworthiness ranking from Phase 1. (+3 more)

### Community 23 - "Community 23"
Cohesion: 0.2
Nodes (12): _async_openai_client(), claude_stream(), llm_response(), llm_stream(), llm_structured(), log_token_usage(), log_tool_call(), utils/llm_utils.py — Async LLM helpers for the Noteweave backend.  Keys are read (+4 more)

### Community 24 - "Community 24"
Cohesion: 0.22
Nodes (12): _cleanup(), _find_recorder(), voice.py — Voice recording and transcription for the CLI.  Mirrors the VS Code e, Detect available audio recorder: arecord or ffmpeg., Start recording audio to a WAV file., Gracefully stop the recording process., Send WAV file to backend /transcribe and return text., Interactive voice recording flow:     1. Check for recorder availability     2. (+4 more)

### Community 25 - "Community 25"
Cohesion: 0.2
Nodes (11): bind_context(), clear_context(), configure_logging(), get_logger(), _log_dir(), core/logger.py — Structured logging for the Noteweave backend.  Writes JSONL to, Return a structlog logger. Call configure_logging() first (main.py does)., Attach key/value pairs to every subsequent log line in this context.      Call a (+3 more)

### Community 26 - "Community 26"
Cohesion: 0.24
Nodes (10): _format_review(), _llm_fallback_review(), agents/tools_e3.py — Shared E3 critic tool for hypothesis and reviewer agents., Convert text to {section_name: text} dict for E3., Format E3 review result into readable text., Run E3 enhanced two-pass critic on text content.      Args:         text: Paper/, # NOTE: we intentionally don't send the first 500 chars again here —, Fallback: LLM-based review when E3 is unavailable. (+2 more)

### Community 27 - "Community 27"
Cohesion: 0.22
Nodes (9): find_plots(), gather_workspace_context(), context.py — Local file reading and context gathering.  The CLI gathers context, Read a local file, truncated to max_chars., Read multiple files and return as [{path, content}]., Scan workspace for key files and return a summary., Find plot images in workspace., read_file() (+1 more)

### Community 28 - "Community 28"
Cohesion: 0.29
Nodes (9): _dedup_key(), dedupe_papers(), _first_author(), _norm_title(), services/search/fusion/dedupe.py — DOI / arXiv-id / title-author dedupe.  Papers, Return a stable dedup key, strongest identifier wins.      Priority: DOI > arXiv, Higher score = more info; used to prefer the 'better' copy on collision., Return deduped list; on collision, keep the copy with the most fields.      Pres (+1 more)

### Community 29 - "Community 29"
Cohesion: 0.29
Nodes (9): list_pills(), _load_raw(), pill_keys(), providers_for(), services/search/fusion/pills.py — Load and resolve pill config.  A pill is a nam, Return all pill definitions (list of dicts)., Return the pill dict for `key`, or None if unknown.      Falls back to 'general', Return the provider-hints dict of the given pill, sans `_subdomains`. (+1 more)

### Community 30 - "Community 30"
Cohesion: 0.29
Nodes (9): analyze_paper(), _hash_paper(), load_config(), deep_analysis/analyzer.py ========================== Core analysis orchestration, Run the E3 enhanced two-pass critique on a paper.      Drop-in replacement for t, Load config. Tries unified core.config first, then deep_analysis/config.yaml., Determine provider and model from config.     Falls back to ("openai", "gpt-5.4", _resolve_provider_and_model() (+1 more)

### Community 31 - "Community 31"
Cohesion: 0.39
Nodes (8): _extract_title(), _flatten_paper_json(), _load_api_key(), main(), _parse_synthesis(), experiments/single_shot_critic/enhanced_two_pass.py ============================, run_enhanced_two_pass(), _save_json()

### Community 32 - "Community 32"
Cohesion: 0.33
Nodes (5): _assemble_and_compile(), _extract_stdout(), _fix_references(), services/tools/draft_tools.py — Draft writing tools: write_section, assemble_and, _sanitize_latex()

### Community 33 - "Community 33"
Cohesion: 0.31
Nodes (8): _normalize_audio(), _normalize_lang(), _poll_until_done(), routes/transcribe.py — Voice transcription endpoint using Sarvam's batch STT.  F, Poll get_status until terminal. Returns the final status dict or None     on tim, Transcribe an audio file to text via Sarvam's batch STT.      Accepts any audio, Run the input through ffmpeg → 16kHz mono WAV. Returns the new path.      Falls, transcribe_audio()

### Community 34 - "Community 34"
Cohesion: 0.36
Nodes (7): _clean_title(), _fallback_title(), generate_title_for_session(), utils/chat_title.py — Generate a short, human-readable chat title from the first, Strip quotes, labels, and trailing punctuation from an LLM title., If the LLM call fails or returns junk, slice the first user message., Generate + persist a title on the session's runtime hash.      Returns the title

### Community 35 - "Community 35"
Cohesion: 0.38
Nodes (6): call_anthropic_chat(), call_anthropic_chat_with_retry(), _get_client(), noteweave/backends/anthropic_backend.py ────────────────────────────────────────, Sync Anthropic chat call. Returns full content string.      Note: Anthropic's te, Anthropic chat with exponential backoff retry on rate limit / API errors.

### Community 36 - "Community 36"
Cohesion: 0.33
Nodes (5): persona_for_pill(), persona_name_for_pill(), services/search/fusion/personas.py — Pill → E3 reviewer persona.  Each persona i, Return the E3 persona text for a pill. Falls back to generalist., Return the persona key (for logging).

### Community 37 - "Community 37"
Cohesion: 0.33
Nodes (5): get_redis(), get_redis_sync(), core/redis_client.py — Async + sync Redis connection pools.  - Async pool: used, Async Redis client for the web process., Sync Redis client for RQ workers.

### Community 38 - "Community 38"
Cohesion: 0.5
Nodes (3): print_welcome(), theme.py — Noteweave CLI brand colors, Rich theme, and welcome banner.  Rosemary, Print a Claude Code-style welcome banner: left=greeting+mascot, right=tips.

### Community 39 - "Community 39"
Cohesion: 0.5
Nodes (3): jobs/papers_crawl_job.py — RQ job to crawl bioRxiv + medRxiv.  Enqueue from anyw, RQ job entrypoint. Returns the per-server summary list., run_papers_crawl()

### Community 40 - "Community 40"
Cohesion: 0.5
Nodes (3): get_papers_pool(), services/search/fusion/db.py — asyncpg pool for the papers.* schema.  Reuses the, Return the shared app pool.      Papers queries share the same pool as the main

### Community 41 - "Community 41"
Cohesion: 0.5
Nodes (3): configure_redis(), core/redis_setup.py — Apply Redis config at server startup.  Same config for loc, Apply production-grade Redis config. Idempotent — safe to call on every startup.

### Community 42 - "Community 42"
Cohesion: 0.67
Nodes (1): worker.py — RQ worker entry point.  Usage:     python worker.py

### Community 43 - "Community 43"
Cohesion: 0.67
Nodes (1): routes/health.py — Simple health-check endpoint.

### Community 44 - "Community 44"
Cohesion: 1.0
Nodes (0): 

### Community 45 - "Community 45"
Cohesion: 1.0
Nodes (1): Prompts for the hypothesis / ideation agent.  Source: perform_ideation_temp_free

### Community 46 - "Community 46"
Cohesion: 1.0
Nodes (0): 

### Community 47 - "Community 47"
Cohesion: 1.0
Nodes (0): 

### Community 48 - "Community 48"
Cohesion: 1.0
Nodes (1): Abstract method that should be implemented by subclasses to define the functiona

### Community 49 - "Community 49"
Cohesion: 1.0
Nodes (1): Parse LLM ranking JSON response.

### Community 50 - "Community 50"
Cohesion: 1.0
Nodes (1): Generate a filesystem-safe slug from a paper title.

### Community 51 - "Community 51"
Cohesion: 1.0
Nodes (1): Create a PaperRecord from a search Paper.

### Community 52 - "Community 52"
Cohesion: 1.0
Nodes (1): Static because it has no session context — looked up by user.

## Knowledge Gaps
- **248 isolated node(s):** `bfts_runner.py — Manages a noteweave-bfts subprocess on the client side.  Respon`, `Manages the noteweave-bfts subprocess lifecycle.      The runner acts as a bridg`, `Check if noteweave-bfts is installed, install if missing.`, `Start the BFTS process. Returns when BFTS completes.          Args:`, `Read JSON lines from BFTS stdout and handle them.         Runs in the async even` (+243 more)
  These have ≤1 connection - possible missing edges or undocumented components.
- **Thin community `Community 44`** (2 nodes): `route.ts`, `GET()`
  Too small to be a meaningful cluster - may be noise or needs more connections extracted.
- **Thin community `Community 45`** (2 nodes): `prompts.py`, `Prompts for the hypothesis / ideation agent.  Source: perform_ideation_temp_free`
  Too small to be a meaningful cluster - may be noise or needs more connections extracted.
- **Thin community `Community 46`** (1 nodes): `next-env.d.ts`
  Too small to be a meaningful cluster - may be noise or needs more connections extracted.
- **Thin community `Community 47`** (1 nodes): `next.config.ts`
  Too small to be a meaningful cluster - may be noise or needs more connections extracted.
- **Thin community `Community 48`** (1 nodes): `Abstract method that should be implemented by subclasses to define the functiona`
  Too small to be a meaningful cluster - may be noise or needs more connections extracted.
- **Thin community `Community 49`** (1 nodes): `Parse LLM ranking JSON response.`
  Too small to be a meaningful cluster - may be noise or needs more connections extracted.
- **Thin community `Community 50`** (1 nodes): `Generate a filesystem-safe slug from a paper title.`
  Too small to be a meaningful cluster - may be noise or needs more connections extracted.
- **Thin community `Community 51`** (1 nodes): `Create a PaperRecord from a search Paper.`
  Too small to be a meaningful cluster - may be noise or needs more connections extracted.
- **Thin community `Community 52`** (1 nodes): `Static because it has no session context — looked up by user.`
  Too small to be a meaningful cluster - may be noise or needs more connections extracted.

## Suggested Questions
_Questions this graph is uniquely positioned to answer:_

- **Why does `deep_analysis/__init__.py ========================== Public API surface for the` connect `Community 0` to `Community 10`, `Community 5`, `Community 6`, `Community 15`?**
  _High betweenness centrality (0.131) - this node is a cross-community bridge._
- **Why does `BaseSession` connect `Community 3` to `Community 1`, `Community 14`?**
  _High betweenness centrality (0.114) - this node is a cross-community bridge._
- **Why does `search/pipeline.py ================== Orchestrates the full search pipeline:` connect `Community 3` to `Community 0`?**
  _High betweenness centrality (0.109) - this node is a cross-community bridge._
- **Are the 94 inferred relationships involving `SearchConfig` (e.g. with `services/tools/exploration_tools.py — Granular tools for the Exploration agent.` and `Stable key for accumulating papers in session.state['found_papers'].`) actually correct?**
  _`SearchConfig` has 94 INFERRED edges - model-reasoned connections that need verification._
- **Are the 73 inferred relationships involving `ResearchBrief` (e.g. with `services/tools/brief.py — ResearchBrief finalization tool (planner agent).` and `Finalize the ResearchBrief when all info is gathered.`) actually correct?**
  _`ResearchBrief` has 73 INFERRED edges - model-reasoned connections that need verification._
- **Are the 69 inferred relationships involving `Paper` (e.g. with `services/tools/exploration_tools.py — Granular tools for the Exploration agent.` and `Stable key for accumulating papers in session.state['found_papers'].`) actually correct?**
  _`Paper` has 69 INFERRED edges - model-reasoned connections that need verification._
- **Are the 64 inferred relationships involving `PaperRecord` (e.g. with `services/tools/exploration_tools.py — Granular tools for the Exploration agent.` and `Stable key for accumulating papers in session.state['found_papers'].`) actually correct?**
  _`PaperRecord` has 64 INFERRED edges - model-reasoned connections that need verification._