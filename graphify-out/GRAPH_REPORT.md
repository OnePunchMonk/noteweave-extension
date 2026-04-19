# Graph Report - .  (2026-04-19)

## Corpus Check
- 162 files · ~230,519 words
- Verdict: corpus is large enough that graph structure adds value.

## Summary
- 1380 nodes · 2710 edges · 46 communities detected
- Extraction: 72% EXTRACTED · 28% INFERRED · 0% AMBIGUOUS · INFERRED: 762 edges (avg confidence: 0.5)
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
- `deep_analysis/main.py ====================== CLI entry point for the deep_analys` --uses--> `NoteWeaveClient`  [INFERRED]
  backend/services/deep_analysis/main.py → frontend/cli/noteweave_cli/client.py
- `Interactive workspace setup on first run, or load saved workspace.` --uses--> `NoteWeaveClient`  [INFERRED]
  frontend/cli/noteweave_cli/main.py → frontend/cli/noteweave_cli/client.py
- `Scan workspace and show what's there — like a checkpoint resume.` --uses--> `NoteWeaveClient`  [INFERRED]
  frontend/cli/noteweave_cli/main.py → frontend/cli/noteweave_cli/client.py
- `List files matching a glob pattern in the workspace.` --uses--> `NoteWeaveClient`  [INFERRED]
  frontend/cli/noteweave_cli/main.py → frontend/cli/noteweave_cli/client.py
- `Read and display a file with syntax highlighting.` --uses--> `NoteWeaveClient`  [INFERRED]
  frontend/cli/noteweave_cli/main.py → frontend/cli/noteweave_cli/client.py

## Communities

### Community 0 - "Community 0"
Cohesion: 0.03
Nodes (163): AnalysisEngine, AnalysisRunner, extract_critique_text(), _pdf_to_json(), search/analysis_runner.py ========================== Runs deep analysis on downl, Extract the human-readable critique text from a deep_analysis result.          F, Orchestrates deep analysis for papers in the download cache.      Usage:, Run deep analysis on a paper. Respects cache.          Args:             record: (+155 more)

### Community 1 - "Community 1"
Cohesion: 0.04
Nodes (36): jobs/pipeline_job.py — RQ job entry point for running agent pipelines.  RQ worke, Sync entry point called by RQ worker., run_pipeline_job(), BaseSession, _default_state(), core/session.py — Redis-backed session state.  Three clean boundaries:   1. Redi, Persist pipeline state back to Redis., Block up to RECONNECT_GRACE_SECONDS, polling every 2s. Returns True if reconnect (+28 more)

### Community 2 - "Community 2"
Cohesion: 0.04
Nodes (94): analyze_paper_from_file(), appendAgentMessage(), _appendAgentMsgEl(), appendAgentSwitch(), _appendAgentSwitchEl(), appendDraftSection(), appendErrorMessage(), appendLoginPromptMessage() (+86 more)

### Community 3 - "Community 3"
Cohesion: 0.03
Nodes (14): api(), changePlan(), deleteAccount(), generateToken(), getActivity(), getPlanOptions(), getProfile(), getUsage() (+6 more)

### Community 4 - "Community 4"
Cohesion: 0.04
Nodes (72): coding_endpoint(), CodingRequest, draft_endpoint(), DraftRequest, hypothesis_endpoint(), HypothesisRequest, routes/agents.py — REST endpoints for individual agents.  These are for simple r, Generate paper draft from idea + results. (+64 more)

### Community 5 - "Community 5"
Cohesion: 0.04
Nodes (73): auth_headers(), AuthError, AuthRequest, create_jwt(), decode_jwt(), generate_email_code(), get_token(), google_auth() (+65 more)

### Community 6 - "Community 6"
Cohesion: 0.04
Nodes (36): build_system_prompt(), prompts/base.py — Prompt builder with caching-friendly structure.  All prompts f, Base ReACT agent using native tool calling.     Set `llm_provider = "anthropic"`, Override in subclass to reject premature finish. Return error string to reject,, Build a full system prompt with caching-friendly ordering.      Args:         st, Execute a tool and return the observation string., ReACTAgent, CodePlan (+28 more)

### Community 7 - "Community 7"
Cohesion: 0.05
Nodes (10): AgentClient, getAnonymousId(), identify(), isProd(), resetIdentity(), send(), track(), BftsRunner (+2 more)

### Community 8 - "Community 8"
Cohesion: 0.07
Nodes (27): from_dict(), core/storage.py =============== UUID-based run storage with granular per-stage d, Manages UUID-based run directories with granular per-stage data.      All reads, Create a new run directory with UUID.          Returns:             The run UUID, Get the directory for a run. Raises if not found., Get the directory for a specific stage., Load the manifest for a run., Update specific fields of a run's manifest. (+19 more)

### Community 9 - "Community 9"
Cohesion: 0.06
Nodes (28): analyze_paper(), _hash_paper(), load_config(), deep_analysis/analyzer.py ========================== Core analysis orchestration, Run the E3 enhanced two-pass critique on a paper.      Drop-in replacement for t, Load config. Tries unified core.config first, then deep_analysis/config.yaml., Determine provider and model from config.     Falls back to ("openai", "gpt-5.4", _resolve_provider_and_model() (+20 more)

### Community 10 - "Community 10"
Cohesion: 0.09
Nodes (41): check_quota(), close_pool(), create_ext_token(), create_user_from_clerk(), delete_user(), get_pool(), get_tool_usage_breakdown(), get_usage_breakdown() (+33 more)

### Community 11 - "Community 11"
Cohesion: 0.07
Nodes (19): BftsRunner, bfts_runner.py — Manages a noteweave-bfts subprocess on the client side.  Respon, Start the BFTS process. Returns when BFTS completes.          Args:, Read JSON lines from BFTS stdout and handle them.         Runs in the async even, Forward LLM request to backend /bfts/llm and send response back to BFTS., Send a JSON message to the BFTS process via stdin., Read BFTS stderr and print to console., Send stop command to BFTS process. (+11 more)

### Community 12 - "Community 12"
Cohesion: 0.06
Nodes (30): change_plan(), check_my_quota(), delete_my_account(), generate_ext_token(), get_my_activity(), get_my_profile(), get_my_usage(), get_my_usage_events() (+22 more)

### Community 13 - "Community 13"
Cohesion: 0.11
Nodes (16): ABC, BaseTool, An abstract base class for defining custom tools.      Attributes:     ---------, BaseTool, S2 search works best with focused queries.         Truncate very long queries to, Download open-access PDFs for papers that have them.         Returns list of loc, Standalone convenience function wrapping SemanticScholarSearchTool., Search S2, download open-access PDFs, return (papers, downloaded_paths). (+8 more)

### Community 14 - "Community 14"
Cohesion: 0.1
Nodes (17): init_terminal(), executor.py — Local code execution and file writing.  Uses tmux for live termina, Initialize tmux terminal session for live command execution., Write content to a file in the workspace., Execute a command — uses tmux if available, else subprocess., Read a file from the workspace., read_file(), run_code() (+9 more)

### Community 15 - "Community 15"
Cohesion: 0.14
Nodes (1): SidebarProvider

### Community 16 - "Community 16"
Cohesion: 0.13
Nodes (16): AppConfig, LLMModelConfig, Top-level configuration for the entire pipeline.      All modules receive this (, Get API key for a provider., Configuration for a single LLM provider/model pair., clear_usage_context(), core/llm_provider.py ==================== Unified, provider-agnostic LLM client., Single system+user turn with automatic retry.          Returns:             Raw (+8 more)

### Community 17 - "Community 17"
Cohesion: 0.11
Nodes (11): core/workspace.py — Workspace scanner + persistent context memory.  Each workspa, Read the context MD for a stage. Returns empty string if not found., Write/overwrite the context MD for a stage., Append a section to a stage's context MD without overwriting., Read ALL stage contexts concatenated — for full pipeline awareness., Append to the session log., Find files matching glob pattern, return relative paths., Manages persistent context for a workspace. (+3 more)

### Community 18 - "Community 18"
Cohesion: 0.18
Nodes (14): search/llm_client.py ==================== Thin, provider-agnostic LLM wrapper fo, _build_paper_block(), _parse_selection(), _pick_key(), select_papers(), generate_queries(), _parse_response(), _pick_key() (+6 more)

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
Cohesion: 0.2
Nodes (12): _async_openai_client(), claude_stream(), llm_response(), llm_stream(), llm_structured(), log_token_usage(), log_tool_call(), utils/llm_utils.py — Async LLM helpers for the NoteWeave backend.  Keys are read (+4 more)

### Community 23 - "Community 23"
Cohesion: 0.22
Nodes (12): _cleanup(), _find_recorder(), voice.py — Voice recording and transcription for the CLI.  Mirrors the VS Code e, Detect available audio recorder: arecord or ffmpeg., Start recording audio to a WAV file., Gracefully stop the recording process., Send WAV file to backend /transcribe and return text., Interactive voice recording flow:     1. Check for recorder availability     2. (+4 more)

### Community 24 - "Community 24"
Cohesion: 0.2
Nodes (11): bind_context(), clear_context(), configure_logging(), get_logger(), _log_dir(), core/logger.py — Structured logging for the NoteWeave backend.  Writes JSONL to, Return a structlog logger. Call configure_logging() first (main.py does)., Attach key/value pairs to every subsequent log line in this context.      Call a (+3 more)

### Community 25 - "Community 25"
Cohesion: 0.24
Nodes (6): file_tools(), grep_file_tool(), list_files_tool(), services/tools/filesystem.py — File system tools: list, read, grep, write, bash., Read-only file tools (list, read, grep)., read_file_tool()

### Community 26 - "Community 26"
Cohesion: 0.2
Nodes (6): routes/transcribe.py — Voice transcription endpoint.  Accepts audio file uploads, Transcribe an audio file to text.      Accepts any audio format supported by ffm, transcribe_audio(), voice/whisper_service.py — Singleton wrapper around faster-whisper.  Uses Oriser, Transcribe an audio file. Returns {"text": str, "language": str}., WhisperService

### Community 27 - "Community 27"
Cohesion: 0.22
Nodes (9): find_plots(), gather_workspace_context(), context.py — Local file reading and context gathering.  The CLI gathers context, Read a local file, truncated to max_chars., Read multiple files and return as [{path, content}]., Scan workspace for key files and return a summary., Find plot images in workspace., read_file() (+1 more)

### Community 28 - "Community 28"
Cohesion: 0.27
Nodes (9): _format_review(), _llm_fallback_review(), agents/tools_e3.py — Shared E3 critic tool for hypothesis and reviewer agents., Format E3 review result into readable text., Run E3 enhanced two-pass critic on text content.      Args:         text: Paper/, Fallback: LLM-based review when E3 is unavailable., Convert text to {section_name: text} dict for E3., run_e3_critic() (+1 more)

### Community 29 - "Community 29"
Cohesion: 0.39
Nodes (8): _extract_title(), _flatten_paper_json(), _load_api_key(), main(), _parse_synthesis(), experiments/single_shot_critic/enhanced_two_pass.py ============================, run_enhanced_two_pass(), _save_json()

### Community 30 - "Community 30"
Cohesion: 0.33
Nodes (5): _assemble_and_compile(), _extract_stdout(), _fix_references(), services/tools/draft_tools.py — Draft writing tools: write_section, assemble_and, _sanitize_latex()

### Community 31 - "Community 31"
Cohesion: 0.38
Nodes (6): call_anthropic_chat(), call_anthropic_chat_with_retry(), _get_client(), noteweave/backends/anthropic_backend.py ────────────────────────────────────────, Sync Anthropic chat call. Returns full content string.      Note: Anthropic's te, Anthropic chat with exponential backoff retry on rate limit / API errors.

### Community 32 - "Community 32"
Cohesion: 0.6
Nodes (5): _apply_filters(), _cutoff_year(), search(), _to_paper(), _venue_from_comment()

### Community 33 - "Community 33"
Cohesion: 0.33
Nodes (5): get_redis(), get_redis_sync(), core/redis_client.py — Async + sync Redis connection pools.  - Async pool: used, Async Redis client for the web process., Sync Redis client for RQ workers.

### Community 34 - "Community 34"
Cohesion: 0.5
Nodes (3): print_welcome(), theme.py — NoteWeave CLI brand colors, Rich theme, and welcome banner.  Rosemary, Print a Claude Code-style welcome banner: left=greeting+mascot, right=tips.

### Community 35 - "Community 35"
Cohesion: 0.5
Nodes (3): configure_redis(), core/redis_setup.py — Apply Redis config at server startup.  Same config for loc, Apply production-grade Redis config. Idempotent — safe to call on every startup.

### Community 36 - "Community 36"
Cohesion: 0.67
Nodes (1): worker.py — RQ worker entry point.  Usage:     python worker.py

### Community 37 - "Community 37"
Cohesion: 0.67
Nodes (1): routes/health.py — Simple health-check endpoint.

### Community 38 - "Community 38"
Cohesion: 1.0
Nodes (0): 

### Community 39 - "Community 39"
Cohesion: 1.0
Nodes (1): Prompts for the hypothesis / ideation agent.  Source: perform_ideation_temp_free

### Community 40 - "Community 40"
Cohesion: 1.0
Nodes (0): 

### Community 41 - "Community 41"
Cohesion: 1.0
Nodes (0): 

### Community 42 - "Community 42"
Cohesion: 1.0
Nodes (1): Abstract method that should be implemented by subclasses to define the functiona

### Community 43 - "Community 43"
Cohesion: 1.0
Nodes (1): Parse LLM ranking JSON response.

### Community 44 - "Community 44"
Cohesion: 1.0
Nodes (1): Generate a filesystem-safe slug from a paper title.

### Community 45 - "Community 45"
Cohesion: 1.0
Nodes (1): Create a PaperRecord from a search Paper.

## Knowledge Gaps
- **221 isolated node(s):** `bfts_runner.py — Manages a noteweave-bfts subprocess on the client side.  Respon`, `Manages the noteweave-bfts subprocess lifecycle.      The runner acts as a bridg`, `Check if noteweave-bfts is installed, install if missing.`, `Start the BFTS process. Returns when BFTS completes.          Args:`, `Read JSON lines from BFTS stdout and handle them.         Runs in the async even` (+216 more)
  These have ≤1 connection - possible missing edges or undocumented components.
- **Thin community `Community 38`** (2 nodes): `route.ts`, `GET()`
  Too small to be a meaningful cluster - may be noise or needs more connections extracted.
- **Thin community `Community 39`** (2 nodes): `prompts.py`, `Prompts for the hypothesis / ideation agent.  Source: perform_ideation_temp_free`
  Too small to be a meaningful cluster - may be noise or needs more connections extracted.
- **Thin community `Community 40`** (1 nodes): `next-env.d.ts`
  Too small to be a meaningful cluster - may be noise or needs more connections extracted.
- **Thin community `Community 41`** (1 nodes): `next.config.ts`
  Too small to be a meaningful cluster - may be noise or needs more connections extracted.
- **Thin community `Community 42`** (1 nodes): `Abstract method that should be implemented by subclasses to define the functiona`
  Too small to be a meaningful cluster - may be noise or needs more connections extracted.
- **Thin community `Community 43`** (1 nodes): `Parse LLM ranking JSON response.`
  Too small to be a meaningful cluster - may be noise or needs more connections extracted.
- **Thin community `Community 44`** (1 nodes): `Generate a filesystem-safe slug from a paper title.`
  Too small to be a meaningful cluster - may be noise or needs more connections extracted.
- **Thin community `Community 45`** (1 nodes): `Create a PaperRecord from a search Paper.`
  Too small to be a meaningful cluster - may be noise or needs more connections extracted.

## Suggested Questions
_Questions this graph is uniquely positioned to answer:_

- **Why does `BaseSession` connect `Community 1` to `Community 0`, `Community 13`, `Community 6`?**
  _High betweenness centrality (0.127) - this node is a cross-community bridge._
- **Why does `search/pipeline.py ================== Orchestrates the full search pipeline:` connect `Community 0` to `Community 1`, `Community 6`?**
  _High betweenness centrality (0.124) - this node is a cross-community bridge._
- **Why does `deep_analysis/__init__.py ========================== Public API surface for the` connect `Community 0` to `Community 16`, `Community 9`, `Community 8`?**
  _High betweenness centrality (0.105) - this node is a cross-community bridge._
- **Are the 92 inferred relationships involving `SearchConfig` (e.g. with `services/tools/exploration_tools.py — Granular tools for the Exploration agent.` and `Search Semantic Scholar and/or arXiv with a single query.`) actually correct?**
  _`SearchConfig` has 92 INFERRED edges - model-reasoned connections that need verification._
- **Are the 71 inferred relationships involving `ResearchBrief` (e.g. with `services/tools/brief.py — ResearchBrief finalization tool (planner agent).` and `Finalize the ResearchBrief when all info is gathered.`) actually correct?**
  _`ResearchBrief` has 71 INFERRED edges - model-reasoned connections that need verification._
- **Are the 67 inferred relationships involving `Paper` (e.g. with `services/tools/exploration_tools.py — Granular tools for the Exploration agent.` and `Search Semantic Scholar and/or arXiv with a single query.`) actually correct?**
  _`Paper` has 67 INFERRED edges - model-reasoned connections that need verification._
- **Are the 58 inferred relationships involving `PaperRecord` (e.g. with `services/tools/exploration_tools.py — Granular tools for the Exploration agent.` and `Search Semantic Scholar and/or arXiv with a single query.`) actually correct?**
  _`PaperRecord` has 58 INFERRED edges - model-reasoned connections that need verification._