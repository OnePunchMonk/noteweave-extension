# Graph Report - .  (2026-05-12)

## Corpus Check
- 312 files · ~971,147 words
- Verdict: corpus is large enough that graph structure adds value.

## Summary
- 2920 nodes · 5679 edges · 142 communities detected
- Extraction: 80% EXTRACTED · 20% INFERRED · 0% AMBIGUOUS · INFERRED: 1145 edges (avg confidence: 0.5)
- Token cost: 0 input · 0 output

## God Nodes (most connected - your core abstractions)
1. `Paper` - 105 edges
2. `PaperRecord` - 100 edges
3. `SearchConfig` - 99 edges
4. `DownloadManager` - 94 edges
5. `ResearchBrief` - 80 edges
6. `Tool` - 71 edges
7. `AsyncSessionStore` - 65 edges
8. `ReACTAgent` - 53 edges
9. `LLMProvider` - 48 edges
10. `RateLimitExceeded` - 48 edges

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
Nodes (228): AnalysisEngine, AnalysisRunner, extract_critique_text(), _pdf_to_json(), search/analysis_runner.py ========================== Runs deep analysis on downl, Extract the human-readable critique text from a deep_analysis result.          F, Orchestrates deep analysis for papers in the download cache.      Usage:, Run deep analysis on a paper. Respects cache.          Args:             record: (+220 more)

### Community 1 - "Community 1"
Cohesion: 0.02
Nodes (110): build_system_prompt(), services/search/fusion/providers/base.py — Shared context object for providers., Plain-English summary of what the agent wants to do. Shown in the         Ask-mo, Loose plan-consistency nudge. Returns a short observation string to         appe, Ask the user to approve this tool call. Returns (approved, reason)., Execute a tool and return the observation string., Build a full system prompt with caching-friendly ordering.      Args:         st, Publish a context_usage event and run compaction if we're over         threshold (+102 more)

### Community 2 - "Community 2"
Cohesion: 0.02
Nodes (68): a(), an(), At(), bn(), bt(), c(), cr(), Ct() (+60 more)

### Community 3 - "Community 3"
Cohesion: 0.02
Nodes (172): analyze_paper_from_file(), appendAgentMessage(), _appendAgentMsgEl(), appendAgentSwitch(), _appendAgentSwitchEl(), appendDraftSection(), appendErrorMessage(), appendLoginPromptMessage() (+164 more)

### Community 4 - "Community 4"
Cohesion: 0.02
Nodes (82): jobs/compact_job.py — RQ job that runs `compact_history` for a session.  User-tr, Sync RQ entry point. Spins up a fresh event loop, runs the async     compaction,, run_compact_job(), jobs/pipeline_job.py — RQ job entry point for running agent pipelines.  RQ worke, Sync entry point called by RQ worker., run_pipeline_job(), BaseSession, _default_state() (+74 more)

### Community 5 - "Community 5"
Cohesion: 0.02
Nodes (42): api(), changePlan(), deleteAccount(), generateToken(), getActivity(), getExtensionStatus(), getPlanOptions(), getProfile() (+34 more)

### Community 6 - "Community 6"
Cohesion: 0.03
Nodes (106): _build_es_query(), _get_client(), Provider: arXiv — queries local Elasticsearch `arxiv_papers` index.  Originally, Map fusion sort modes to ES sort clauses., Async-friendly wrapper — runs ES search in a thread to keep the     asyncio even, Build an ES bool query from the SearchContext.      Match strategy:       - mult, search(), _search_sync() (+98 more)

### Community 7 - "Community 7"
Cohesion: 0.03
Nodes (97): _0(), a0(), addToNumericResult(), Ae(), ar(), bn(), bo(), c0() (+89 more)

### Community 8 - "Community 8"
Cohesion: 0.04
Nodes (90): coding_endpoint(), CodingRequest, draft_endpoint(), DraftRequest, hypothesis_endpoint(), HypothesisRequest, routes/agents.py — REST endpoints for individual agents.  These are for simple r, Generate paper draft from idea + results. (+82 more)

### Community 9 - "Community 9"
Cohesion: 0.04
Nodes (69): auth_headers(), AuthError, AuthRequest, _check_jwt_not_revoked(), _client_ip(), create_jwt(), decode_jwt(), _enforce_auth_rate_limit() (+61 more)

### Community 10 - "Community 10"
Cohesion: 0.04
Nodes (13): getAnonymousId(), identify(), isProd(), resetIdentity(), send(), track(), buildPlatformHeaders(), ChatHost (+5 more)

### Community 11 - "Community 11"
Cohesion: 0.07
Nodes (37): _build_classify_prompt(), _build_execution_prompt(), _build_fix_prompt(), _build_generation_prompt(), _build_plan_prompt(), _build_prerun_questions_prompt(), _build_replan_prompt(), _ensure_workspace_dirs() (+29 more)

### Community 12 - "Community 12"
Cohesion: 0.06
Nodes (3): AgentClient, BftsRunner, FileSystemBridge

### Community 13 - "Community 13"
Cohesion: 0.07
Nodes (27): from_dict(), core/storage.py =============== UUID-based run storage with granular per-stage d, Manages UUID-based run directories with granular per-stage data.      All reads, Create a new run directory with UUID.          Returns:             The run UUID, Get the directory for a run. Raises if not found., Get the directory for a specific stage., Load the manifest for a run., Update specific fields of a run's manifest. (+19 more)

### Community 14 - "Community 14"
Cohesion: 0.08
Nodes (47): agent_to_bucket(), check_quota(), close_pool(), create_ext_token(), create_user_from_clerk(), delete_user(), get_pool(), get_tool_usage_breakdown() (+39 more)

### Community 15 - "Community 15"
Cohesion: 0.07
Nodes (19): BftsRunner, bfts_runner.py — Manages a noteweave-bfts subprocess on the client side.  Respon, Start the BFTS process. Returns when BFTS completes.          Args:, Read JSON lines from BFTS stdout and handle them.         Runs in the async even, Forward LLM request to backend /bfts/llm and send response back to BFTS., Send a JSON message to the BFTS process via stdin., Read BFTS stderr and print to console., Send stop command to BFTS process. (+11 more)

### Community 16 - "Community 16"
Cohesion: 0.08
Nodes (26): _parse_json_array(), Gemini Flash 3 (preview) as a third retriever.  Uses Google Search grounding to, Parse the model output into a list of paper dicts. Tolerates code     fences, le, Run Gemini grounded search. Returns (results, latency_ms)., search(), _strip_fence(), dcg_at_k(), ndcg_at_k() (+18 more)

### Community 17 - "Community 17"
Cohesion: 0.09
Nodes (20): ABC, BaseTool, An abstract base class for defining custom tools.      Attributes:     ---------, BaseTool, AgentAction, IdeaOutput, Prompts for the hypothesis / ideation agent.  Source: perform_ideation_temp_free, Flat action model for the ideation agent.      The LLM must set `action` to one (+12 more)

### Community 18 - "Community 18"
Cohesion: 0.09
Nodes (1): OfficeState

### Community 19 - "Community 19"
Cohesion: 0.1
Nodes (17): init_terminal(), executor.py — Local code execution and file writing.  Uses tmux for live termina, Initialize tmux terminal session for live command execution., Write content to a file in the workspace., Execute a command — uses tmux if available, else subprocess., Read a file from the workspace., read_file(), run_code() (+9 more)

### Community 20 - "Community 20"
Cohesion: 0.12
Nodes (5): formatStatus(), PixelLabBridge, errorHtml(), makeNonce(), PixelLabPanel

### Community 21 - "Community 21"
Cohesion: 0.11
Nodes (11): core/workspace.py — Workspace scanner + persistent context memory.  Each workspa, Read the context MD for a stage. Returns empty string if not found., Write/overwrite the context MD for a stage., Append a section to a stage's context MD without overwriting., Read ALL stage contexts concatenated — for full pipeline awareness., Append to the session log., Find files matching glob pattern, return relative paths., Manages persistent context for a workspace. (+3 more)

### Community 22 - "Community 22"
Cohesion: 0.13
Nodes (18): _async_openai_client(), claude_stream(), context_limit_for_model(), effective_context_limit_for_model(), llm_response(), llm_stream(), llm_structured(), log_token_usage() (+10 more)

### Community 23 - "Community 23"
Cohesion: 0.12
Nodes (14): Smallest possible end-to-end DSPy run.  Picks one prompt from the registry, wrap, get_signature(), list_prompts(), load_env(), load_lm(), _placeholders(), Bridge between the backend prompt registry and DSPy.  Loads `services.agents.pro, Quick summary: count by subsystem, longest prompt, total tokens-ish. (+6 more)

### Community 24 - "Community 24"
Cohesion: 0.18
Nodes (16): _coerce_row(), crawl_all(), crawl_server(), _fetch_page(), _get_state(), _parse_date(), services/search/fusion/crawler.py — bioRxiv + medRxiv incremental crawler.  Runs, UPSERT rows by DOI. Returns number of rows written. (+8 more)

### Community 25 - "Community 25"
Cohesion: 0.2
Nodes (14): create_client(), _current_backend(), get_batch_responses_from_llm(), get_response_from_llm(), get_structured_response_from_llm(), _gpu_env_for_model(), _ollama_chat(), _openai_chat() (+6 more)

### Community 26 - "Community 26"
Cohesion: 0.17
Nodes (15): call_openai_chat(), call_openai_chat_async(), call_openai_vision(), _encode_image(), _get_async_client(), get_openai_structured(), _get_sync_client(), noteweave/backends/openai_backend.py ──────────────────────────────────── OpenAI (+7 more)

### Community 27 - "Community 27"
Cohesion: 0.17
Nodes (15): _build_idea_query(), _download_huggingface(), _download_kaggle(), extract_dataset_from_instructions(), _parse_dataset_results(), pick_dataset(), utils/dataset_utils.py — Async WebSocket-aware dataset picker.  All dataset sear, Scan instructions.md for explicit dataset mentions.     Returns {source, id} if (+7 more)

### Community 28 - "Community 28"
Cohesion: 0.17
Nodes (10): _build_header(), _build_plan_block(), _build_rank_block(), _parse_rankings(), RankedPaper, recommender/engine.py ====================== Recommendation engine.  Two-phase a, Run the full recommendation pipeline.          Args:             brief_text: The, Rank papers by trustworthiness using LLM. (+2 more)

### Community 29 - "Community 29"
Cohesion: 0.19
Nodes (6): deserializeLayout(), layoutToSeats(), migrateFurnitureTypes(), migrateLayout(), migrateLayoutColors(), orientationToFacing()

### Community 30 - "Community 30"
Cohesion: 0.25
Nodes (13): build_resolver(), _candidate_keys(), canonical_for_paper(), _dcg_at_k(), main(), ndcg_at_k(), _norm_title(), precision_at_k() (+5 more)

### Community 31 - "Community 31"
Cohesion: 0.22
Nodes (12): _cleanup(), _find_recorder(), voice.py — Voice recording and transcription for the CLI.  Mirrors the VS Code e, Detect available audio recorder: arecord or ffmpeg., Start recording audio to a WAV file., Gracefully stop the recording process., Send WAV file to backend /transcribe and return text., Interactive voice recording flow:     1. Check for recorder availability     2. (+4 more)

### Community 32 - "Community 32"
Cohesion: 0.15
Nodes (9): _fallback_fetch(), services/tools/web.py — General web search + URL read tools (Tavily)., Search the web via Tavily., Tavily /extract endpoint — cleaner than raw HTML for article-style pages., Last-ditch raw fetch — strips HTML tags crudely. Good enough for plain text page, Read a URL's content. Returns a chunk (offset/limit) of the extracted text., read_url_tool(), _tavily_extract() (+1 more)

### Community 33 - "Community 33"
Cohesion: 0.42
Nodes (10): decodeCharactersFromPng(), decodeFloorsFromPng(), decodeFurnitureFromPng(), decodePng(), decodeWallsFromPng(), fetchJsonOptional(), getIndexedAssetPath(), getPixel() (+2 more)

### Community 34 - "Community 34"
Cohesion: 0.32
Nodes (11): renderBubbles(), renderDeleteButton(), renderFrame(), renderGhostBorder(), renderGhostPreview(), renderGridOverlay(), renderRotateButton(), renderScene() (+3 more)

### Community 35 - "Community 35"
Cohesion: 0.17
Nodes (1): EditorState

### Community 36 - "Community 36"
Cohesion: 0.17
Nodes (11): ask_user_batch_tool(), ask_user_tool(), chat_tool(), plan_tool(), plan_update_tool(), services/tools/common.py — Tools shared by most agents: ask_user, finish, chat., Create an ask_user tool bound to the given agent name.      The ReACT dispatcher, Create a plan tool bound to the given agent name.      Writes the plan (checklis (+3 more)

### Community 37 - "Community 37"
Cohesion: 0.24
Nodes (11): _dedup_key(), dedupe_papers(), _first_author(), _merge_into(), _norm_title(), services/search/fusion/dedupe.py — DOI / arXiv-id / title-author dedupe.  Papers, Return a copy of `base` enriched with non-empty fields from `other`., Return deduped list. On collision, MERGE fields rather than discard:     the res (+3 more)

### Community 38 - "Community 38"
Cohesion: 0.2
Nodes (11): bind_context(), clear_context(), configure_logging(), get_logger(), _log_dir(), core/logger.py — Structured logging for the Noteweave backend.  Writes JSONL to, Return a structlog logger. Call configure_logging() first (main.py does)., Attach key/value pairs to every subsequent log line in this context.      Call a (+3 more)

### Community 39 - "Community 39"
Cohesion: 0.27
Nodes (6): bump(), easeOutCubic(), setActive(), startTimer(), stopTimer(), update()

### Community 40 - "Community 40"
Cohesion: 0.18
Nodes (0): 

### Community 41 - "Community 41"
Cohesion: 0.27
Nodes (10): es_client(), find_unenriched(), main(), S2 enrichment cron: backfill venue + citation_count for papers in the local ES `, Look up a batch of arxiv IDs on S2. Returns {arxiv_id: s2_record}., Bulk-update would be more efficient but we want to log per-paper., Return up to `batch_size` ES docs that need (re-)enrichment.      Selection: doc, s2_lookup() (+2 more)

### Community 42 - "Community 42"
Cohesion: 0.24
Nodes (6): file_tools(), grep_file_tool(), list_files_tool(), services/tools/filesystem.py — File system tools: list, read, grep, write, bash., Read-only file tools (list, read, grep)., read_file_tool()

### Community 43 - "Community 43"
Cohesion: 0.24
Nodes (10): _format_review(), _llm_fallback_review(), agents/tools_e3.py — Shared E3 critic tool for hypothesis and reviewer agents., # NOTE: we intentionally don't send the first 500 chars again here —, Fallback: LLM-based review when E3 is unavailable., Convert text to {section_name: text} dict for E3., Format E3 review result into readable text., Run E3 enhanced two-pass critic on text content.      Args:         text: Paper/ (+2 more)

### Community 44 - "Community 44"
Cohesion: 0.22
Nodes (9): find_plots(), gather_workspace_context(), context.py — Local file reading and context gathering.  The CLI gathers context, Read a local file, truncated to max_chars., Read multiple files and return as [{path, content}]., Scan workspace for key files and return a summary., Find plot images in workspace., read_file() (+1 more)

### Community 45 - "Community 45"
Cohesion: 0.42
Nodes (8): adjustSprite(), appendAlpha(), clamp255(), colorizeSprite(), extractAlpha(), getColorizedSprite(), hslToHex(), rgbToHsl()

### Community 46 - "Community 46"
Cohesion: 0.29
Nodes (4): buildWallMask(), getColorizedWallSprite(), getWallInstances(), getWallSprite()

### Community 47 - "Community 47"
Cohesion: 0.24
Nodes (3): canPlaceFurniture(), moveFurniture(), placeFurniture()

### Community 48 - "Community 48"
Cohesion: 0.42
Nodes (9): bfts_llm_proxy(), BftsLlmRequest, BftsLlmResponse, _call_anthropic(), _call_openai(), routes/bfts.py — LLM proxy endpoint for BFTS running on client side.  POST /bfts, LLM proxy for BFTS. All BFTS work is code-related, so Claude is the     default., Call OpenAI for general BFTS tasks, with retry. (+1 more)

### Community 49 - "Community 49"
Cohesion: 0.47
Nodes (9): job_deep_analyze_batch(), job_deep_analyze_paper(), job_fetch_paper_pdf(), job_search_datasets(), job_search_papers(), job_write_instructions(), _result_key(), _run() (+1 more)

### Community 50 - "Community 50"
Cohesion: 0.24
Nodes (9): e3_critic_tool(), _live_chunk_forwarder(), services/tools/analysis.py — E3 deep analysis tools.  Used by hypothesis agent (, Run E3 enhanced two-pass critic on a paper or text., Run E3 critic specifically on our paper draft., Build an on_chunk callable that forwards each E3 token to chat as     `reviewer`, _review_with_e3(), review_with_e3_tool() (+1 more)

### Community 51 - "Community 51"
Cohesion: 0.29
Nodes (9): list_pills(), _load_raw(), pill_keys(), providers_for(), services/search/fusion/pills.py — Load and resolve pill config.  A pill is a nam, Return all pill definitions (list of dicts)., Return the pill dict for `key`, or None if unknown.      Falls back to 'general', Return the provider-hints dict of the given pill, sans `_subdomains`. (+1 more)

### Community 52 - "Community 52"
Cohesion: 0.29
Nodes (9): analyze_paper(), _hash_paper(), load_config(), deep_analysis/analyzer.py ========================== Core analysis orchestration, Run the E3 enhanced two-pass critique on a paper.      Drop-in replacement for t, Load config. Tries unified core.config first, then deep_analysis/config.yaml., Determine provider and model from config.     Falls back to ("openai", "gpt-5.4", _resolve_provider_and_model() (+1 more)

### Community 53 - "Community 53"
Cohesion: 0.42
Nodes (8): createCharacter(), directionBetween(), getCharacterSprite(), isReadingTool(), randomInt(), randomRange(), tileCenter(), updateCharacter()

### Community 54 - "Community 54"
Cohesion: 0.33
Nodes (8): _agg(), _classify_venue(), main(), _quality(), Deep quality report — venue tier, recency, authority signals.  Builds quality_re, Aggregate per-query qualities into mean/median across queries., Return (tier, label). Label is the canonical tier1 name or '' otherwise., _src_mix()

### Community 55 - "Community 55"
Cohesion: 0.39
Nodes (8): _extract_title(), _flatten_paper_json(), _load_api_key(), main(), _parse_synthesis(), experiments/single_shot_critic/enhanced_two_pass.py ============================, run_enhanced_two_pass(), _save_json()

### Community 56 - "Community 56"
Cohesion: 0.33
Nodes (5): _assemble_and_compile(), _extract_stdout(), _fix_references(), services/tools/draft_tools.py — Draft writing tools: write_section, assemble_and, _sanitize_latex()

### Community 57 - "Community 57"
Cohesion: 0.31
Nodes (8): _normalize_audio(), _normalize_lang(), _poll_until_done(), routes/transcribe.py — Voice transcription endpoint using Sarvam's batch STT.  F, Poll get_status until terminal. Returns the final status dict or None     on tim, Transcribe an audio file to text via Sarvam's batch STT.      Accepts any audio, Run the input through ffmpeg → 16kHz mono WAV. Returns the new path.      Falls, transcribe_audio()

### Community 58 - "Community 58"
Cohesion: 0.28
Nodes (8): check_rate_limit(), check_rate_limit_by_ip(), _check_window(), RateWindow, core/rate_limit.py — Redis-backed per-user sliding-window rate limiter.  Used by, Increment counter and raise if limit exceeded. Sets TTL on first call., Like check_rate_limit but keyed by client IP — for unauthenticated     endpoints, Check both minute and hour windows for the given user + endpoint.     Raises Rat

### Community 59 - "Community 59"
Cohesion: 0.36
Nodes (4): assertUrlOk(), assetUrl(), indexedPath(), verifyAssetUrls()

### Community 60 - "Community 60"
Cohesion: 0.32
Nodes (3): emptySprite(), getCharacterSprites(), hueShiftSprites()

### Community 61 - "Community 61"
Cohesion: 0.36
Nodes (6): fetch_fusion_full(), main(), quality_signals(), Deep quality analysis of fusion vs native_search top-10 results.  Re-runs each q, Return 'tier1', 'preprint', 'other', or 'unknown'., _venue_tier()

### Community 62 - "Community 62"
Cohesion: 0.36
Nodes (6): _format_results(), judge_pair(), main(), Run fusion search and native_search on each query, then judge pairwise.  Output:, Randomize A/B → call gpt-5-mini → return verdict in canonical form., run_fusion()

### Community 63 - "Community 63"
Cohesion: 0.36
Nodes (7): _clean_title(), _fallback_title(), generate_title_for_session(), utils/chat_title.py — Generate a short, human-readable chat title from the first, Strip quotes, labels, and trailing punctuation from an LLM title., If the LLM call fails or returns junk, slice the first user message., Generate + persist a title on the session's runtime hash.      Returns the title

### Community 64 - "Community 64"
Cohesion: 0.25
Nodes (7): finalize_scope_tool(), _normalize_providers(), services/tools/scoping_tools.py — Tools specific to the Scoping agent.    finali, Read a document from the user's workspace via the client-side bridge.      Thin, Normalize a list of provider names: lowercase, alias-resolve, dedupe.      Retur, Record the research brief that downstream exploration will consume., read_doc_tool()

### Community 65 - "Community 65"
Cohesion: 0.38
Nodes (3): playDoneSound(), playNote(), playPermissionSound()

### Community 66 - "Community 66"
Cohesion: 0.48
Nodes (6): _format_results_table(), _ids(), _load_results(), main(), _pct(), Aggregate eval results into a markdown report.  Reads results.jsonl produced by

### Community 67 - "Community 67"
Cohesion: 0.38
Nodes (6): call_anthropic_chat(), call_anthropic_chat_with_retry(), _get_client(), noteweave/backends/anthropic_backend.py ────────────────────────────────────────, Sync Anthropic chat call. Returns full content string.      Note: Anthropic's te, Anthropic chat with exponential backoff retry on rate limit / API errors.

### Community 68 - "Community 68"
Cohesion: 0.29
Nodes (3): services/tools/routing.py — Orchestrator-specific tools: route_to_agent, run_con, Placeholder — the orchestrator overrides this with its own registry-aware versio, _route_to_agent_placeholder()

### Community 69 - "Community 69"
Cohesion: 0.4
Nodes (2): getColorizedFloorSprite(), getFloorSprite()

### Community 70 - "Community 70"
Cohesion: 0.53
Nodes (4): decodeAllCharacters(), decodeAllFloors(), decodeAllWalls(), listSortedPngs()

### Community 71 - "Community 71"
Cohesion: 0.4
Nodes (5): compact_history(), _format_turns_for_summarizer(), utils/compaction.py — Chat-history compaction.  When cumulative input tokens for, Render turns as a flat transcript for the summarizer prompt., Summarize all but the last `keep_recent` turns.      Stores the summary on `sess

### Community 72 - "Community 72"
Cohesion: 0.33
Nodes (5): all_ids(), get(), Central registry of every prompt in the backend.  Each entry maps a stable strin, Look up a prompt by ID. Raises KeyError on miss., Stable, sorted list of every registered prompt ID.

### Community 73 - "Community 73"
Cohesion: 0.33
Nodes (5): persona_for_pill(), persona_name_for_pill(), services/search/fusion/personas.py — Pill → E3 reviewer persona.  Each persona i, Return the E3 persona text for a pill. Falls back to generalist., Return the persona key (for logging).

### Community 74 - "Community 74"
Cohesion: 0.33
Nodes (5): get_redis(), get_redis_sync(), core/redis_client.py — Async + sync Redis connection pools.  - Async pool: used, Async Redis client for the web process., Sync Redis client for RQ workers.

### Community 75 - "Community 75"
Cohesion: 0.5
Nodes (2): inlineText(), serializeDoc()

### Community 76 - "Community 76"
Cohesion: 0.4
Nodes (0): 

### Community 77 - "Community 77"
Cohesion: 0.5
Nodes (2): decodeFloorPng(), pngToSpriteData()

### Community 78 - "Community 78"
Cohesion: 0.5
Nodes (4): main(), _preload_embedding_model(), worker.py — RQ worker entry point.  Usage:     python worker.py, Eagerly load the sentence-transformers model used by native arxiv     search. Lo

### Community 79 - "Community 79"
Cohesion: 0.6
Nodes (4): chat_endpoint(), ChatRequest, routes/chat.py — General LLM chat endpoint.  POST /chat — sends prompt to LLM, r, Streaming chat response via SSE.

### Community 80 - "Community 80"
Cohesion: 0.5
Nodes (3): print_welcome(), theme.py — Noteweave CLI brand colors, Rich theme, and welcome banner.  Rosemary, Print a Claude Code-style welcome banner: left=greeting+mascot, right=tips.

### Community 81 - "Community 81"
Cohesion: 0.5
Nodes (0): 

### Community 82 - "Community 82"
Cohesion: 0.5
Nodes (0): 

### Community 83 - "Community 83"
Cohesion: 0.83
Nodes (3): findPath(), getWalkableTiles(), isWalkable()

### Community 84 - "Community 84"
Cohesion: 0.67
Nodes (2): flickerVisible(), renderMatrixEffect()

### Community 85 - "Community 85"
Cohesion: 0.67
Nodes (3): _is_useful(), main(), Mine real search_papers queries from worker logs.  Reads backend/logs/worker-*.l

### Community 86 - "Community 86"
Cohesion: 0.5
Nodes (3): prompts/reviewer.py Content sourced from noteweave/prompts/review.py — the same, Structured review output from the reviewer agent., ReviewDecision

### Community 87 - "Community 87"
Cohesion: 0.5
Nodes (3): jobs/papers_crawl_job.py — RQ job to crawl bioRxiv + medRxiv.  Enqueue from anyw, RQ job entrypoint. Returns the per-server summary list., run_papers_crawl()

### Community 88 - "Community 88"
Cohesion: 0.5
Nodes (3): get_papers_pool(), services/search/fusion/db.py — asyncpg pool for the papers.* schema.  Reuses the, Return the shared app pool.      Papers queries share the same pool as the main

### Community 89 - "Community 89"
Cohesion: 0.5
Nodes (3): expand_venue(), Venue alias map.  Semantic Scholar's `venue` field uses the canonical (often lon, Return every venue phrase to try for `user_input`, deduped.      The user's inpu

### Community 90 - "Community 90"
Cohesion: 0.5
Nodes (3): configure_redis(), core/redis_setup.py — Apply Redis config at server startup.  Same config for loc, Apply production-grade Redis config. Idempotent — safe to call on every startup.

### Community 91 - "Community 91"
Cohesion: 1.0
Nodes (2): meshUniforms(), mountMesh()

### Community 92 - "Community 92"
Cohesion: 1.0
Nodes (2): meshUniforms(), mountMesh()

### Community 93 - "Community 93"
Cohesion: 0.67
Nodes (0): 

### Community 94 - "Community 94"
Cohesion: 0.67
Nodes (0): 

### Community 95 - "Community 95"
Cohesion: 0.67
Nodes (0): 

### Community 96 - "Community 96"
Cohesion: 0.67
Nodes (0): 

### Community 97 - "Community 97"
Cohesion: 0.67
Nodes (0): 

### Community 98 - "Community 98"
Cohesion: 0.67
Nodes (0): 

### Community 99 - "Community 99"
Cohesion: 0.67
Nodes (1): Generate ndcg_report.md from ndcg_results.jsonl.  Per-retriever:   - Mean nDCG@1

### Community 100 - "Community 100"
Cohesion: 0.67
Nodes (1): routes/health.py — Simple health-check endpoint.

### Community 101 - "Community 101"
Cohesion: 1.0
Nodes (0): 

### Community 102 - "Community 102"
Cohesion: 1.0
Nodes (0): 

### Community 103 - "Community 103"
Cohesion: 1.0
Nodes (0): 

### Community 104 - "Community 104"
Cohesion: 1.0
Nodes (0): 

### Community 105 - "Community 105"
Cohesion: 1.0
Nodes (0): 

### Community 106 - "Community 106"
Cohesion: 1.0
Nodes (0): 

### Community 107 - "Community 107"
Cohesion: 1.0
Nodes (0): 

### Community 108 - "Community 108"
Cohesion: 1.0
Nodes (0): 

### Community 109 - "Community 109"
Cohesion: 1.0
Nodes (0): 

### Community 110 - "Community 110"
Cohesion: 1.0
Nodes (0): 

### Community 111 - "Community 111"
Cohesion: 1.0
Nodes (0): 

### Community 112 - "Community 112"
Cohesion: 1.0
Nodes (0): 

### Community 113 - "Community 113"
Cohesion: 1.0
Nodes (0): 

### Community 114 - "Community 114"
Cohesion: 1.0
Nodes (0): 

### Community 115 - "Community 115"
Cohesion: 1.0
Nodes (0): 

### Community 116 - "Community 116"
Cohesion: 1.0
Nodes (0): 

### Community 117 - "Community 117"
Cohesion: 1.0
Nodes (0): 

### Community 118 - "Community 118"
Cohesion: 1.0
Nodes (0): 

### Community 119 - "Community 119"
Cohesion: 1.0
Nodes (0): 

### Community 120 - "Community 120"
Cohesion: 1.0
Nodes (0): 

### Community 121 - "Community 121"
Cohesion: 1.0
Nodes (1): Re-export from the centralized prompt registry.  All prompt text now lives in `s

### Community 122 - "Community 122"
Cohesion: 1.0
Nodes (1): prompts/universal.py — Voice/behavior rules prepended to EVERY agent prompt.  Li

### Community 123 - "Community 123"
Cohesion: 1.0
Nodes (1): Prompts for `services.experiments.single_shot_critic.enhanced_two_pass`.  Two-pa

### Community 124 - "Community 124"
Cohesion: 1.0
Nodes (0): 

### Community 125 - "Community 125"
Cohesion: 1.0
Nodes (0): 

### Community 126 - "Community 126"
Cohesion: 1.0
Nodes (0): 

### Community 127 - "Community 127"
Cohesion: 1.0
Nodes (0): 

### Community 128 - "Community 128"
Cohesion: 1.0
Nodes (0): 

### Community 129 - "Community 129"
Cohesion: 1.0
Nodes (0): 

### Community 130 - "Community 130"
Cohesion: 1.0
Nodes (0): 

### Community 131 - "Community 131"
Cohesion: 1.0
Nodes (0): 

### Community 132 - "Community 132"
Cohesion: 1.0
Nodes (0): 

### Community 133 - "Community 133"
Cohesion: 1.0
Nodes (0): 

### Community 134 - "Community 134"
Cohesion: 1.0
Nodes (0): 

### Community 135 - "Community 135"
Cohesion: 1.0
Nodes (0): 

### Community 136 - "Community 136"
Cohesion: 1.0
Nodes (0): 

### Community 137 - "Community 137"
Cohesion: 1.0
Nodes (1): Abstract method that should be implemented by subclasses to define the functiona

### Community 138 - "Community 138"
Cohesion: 1.0
Nodes (1): Parse LLM ranking JSON response.

### Community 139 - "Community 139"
Cohesion: 1.0
Nodes (1): Generate a filesystem-safe slug from a paper title.

### Community 140 - "Community 140"
Cohesion: 1.0
Nodes (1): Create a PaperRecord from a search Paper.

### Community 141 - "Community 141"
Cohesion: 1.0
Nodes (1): Static because it has no session context — looked up by user.

## Knowledge Gaps
- **320 isolated node(s):** `bfts_runner.py — Manages a noteweave-bfts subprocess on the client side.  Respon`, `Manages the noteweave-bfts subprocess lifecycle.      The runner acts as a bridg`, `Check if noteweave-bfts is installed, install if missing.`, `Start the BFTS process. Returns when BFTS completes.          Args:`, `Read JSON lines from BFTS stdout and handle them.         Runs in the async even` (+315 more)
  These have ≤1 connection - possible missing edges or undocumented components.
- **Thin community `Community 101`** (2 nodes): `about.js`, `setOpen()`
  Too small to be a meaningful cluster - may be noise or needs more connections extracted.
- **Thin community `Community 102`** (2 nodes): `blog.js`, `setOpen()`
  Too small to be a meaningful cluster - may be noise or needs more connections extracted.
- **Thin community `Community 103`** (2 nodes): `cursor-trail.js`, `drop()`
  Too small to be a meaningful cluster - may be noise or needs more connections extracted.
- **Thin community `Community 104`** (2 nodes): `contact.js`, `setOpen()`
  Too small to be a meaningful cluster - may be noise or needs more connections extracted.
- **Thin community `Community 105`** (2 nodes): `route.ts`, `GET()`
  Too small to be a meaningful cluster - may be noise or needs more connections extracted.
- **Thin community `Community 106`** (2 nodes): `vite.config.ts`, `browserMockAssetsPlugin()`
  Too small to be a meaningful cluster - may be noise or needs more connections extracted.
- **Thin community `Community 107`** (2 nodes): `App.tsx`, `getOfficeState()`
  Too small to be a meaningful cluster - may be noise or needs more connections extracted.
- **Thin community `Community 108`** (2 nodes): `changelogData.ts`, `toMajorMinor()`
  Too small to be a meaningful cluster - may be noise or needs more connections extracted.
- **Thin community `Community 109`** (2 nodes): `OfficeCanvas.tsx`, `OfficeCanvas()`
  Too small to be a meaningful cluster - may be noise or needs more connections extracted.
- **Thin community `Community 110`** (2 nodes): `gameLoop.ts`, `startGameLoop()`
  Too small to be a meaningful cluster - may be noise or needs more connections extracted.
- **Thin community `Community 111`** (2 nodes): `Tooltip.tsx`, `Tooltip()`
  Too small to be a meaningful cluster - may be noise or needs more connections extracted.
- **Thin community `Community 112`** (2 nodes): `BottomToolbar.tsx`, `BottomToolbar()`
  Too small to be a meaningful cluster - may be noise or needs more connections extracted.
- **Thin community `Community 113`** (2 nodes): `SettingsModal.tsx`, `SettingsModal()`
  Too small to be a meaningful cluster - may be noise or needs more connections extracted.
- **Thin community `Community 114`** (2 nodes): `Modal.tsx`, `Modal()`
  Too small to be a meaningful cluster - may be noise or needs more connections extracted.
- **Thin community `Community 115`** (2 nodes): `Checkbox.tsx`, `Checkbox()`
  Too small to be a meaningful cluster - may be noise or needs more connections extracted.
- **Thin community `Community 116`** (2 nodes): `MenuItem.tsx`, `MenuItem()`
  Too small to be a meaningful cluster - may be noise or needs more connections extracted.
- **Thin community `Community 117`** (2 nodes): `useEditorKeyboard.ts`, `useEditorKeyboard()`
  Too small to be a meaningful cluster - may be noise or needs more connections extracted.
- **Thin community `Community 118`** (2 nodes): `useEditorActions.ts`, `useEditorActions()`
  Too small to be a meaningful cluster - may be noise or needs more connections extracted.
- **Thin community `Community 119`** (2 nodes): `manifestUtils.ts`, `flattenManifest()`
  Too small to be a meaningful cluster - may be noise or needs more connections extracted.
- **Thin community `Community 120`** (2 nodes): `colorUtils.ts`, `rgbaToHex()`
  Too small to be a meaningful cluster - may be noise or needs more connections extracted.
- **Thin community `Community 121`** (2 nodes): `prompts.py`, `Re-export from the centralized prompt registry.  All prompt text now lives in `s`
  Too small to be a meaningful cluster - may be noise or needs more connections extracted.
- **Thin community `Community 122`** (2 nodes): `universal.py`, `prompts/universal.py — Voice/behavior rules prepended to EVERY agent prompt.  Li`
  Too small to be a meaningful cluster - may be noise or needs more connections extracted.
- **Thin community `Community 123`** (2 nodes): `experiments_critic.py`, `Prompts for `services.experiments.single_shot_critic.enhanced_two_pass`.  Two-pa`
  Too small to be a meaningful cluster - may be noise or needs more connections extracted.
- **Thin community `Community 124`** (1 nodes): `contact-shader.js`
  Too small to be a meaningful cluster - may be noise or needs more connections extracted.
- **Thin community `Community 125`** (1 nodes): `next-env.d.ts`
  Too small to be a meaningful cluster - may be noise or needs more connections extracted.
- **Thin community `Community 126`** (1 nodes): `next.config.ts`
  Too small to be a meaningful cluster - may be noise or needs more connections extracted.
- **Thin community `Community 127`** (1 nodes): `vendor-entry.js`
  Too small to be a meaningful cluster - may be noise or needs more connections extracted.
- **Thin community `Community 128`** (1 nodes): `index.ts`
  Too small to be a meaningful cluster - may be noise or needs more connections extracted.
- **Thin community `Community 129`** (1 nodes): `EditorToolbar.tsx`
  Too small to be a meaningful cluster - may be noise or needs more connections extracted.
- **Thin community `Community 130`** (1 nodes): `EditActionBar.tsx`
  Too small to be a meaningful cluster - may be noise or needs more connections extracted.
- **Thin community `Community 131`** (1 nodes): `MigrationNotice.tsx`
  Too small to be a meaningful cluster - may be noise or needs more connections extracted.
- **Thin community `Community 132`** (1 nodes): `ChangelogModal.tsx`
  Too small to be a meaningful cluster - may be noise or needs more connections extracted.
- **Thin community `Community 133`** (1 nodes): `VersionIndicator.tsx`
  Too small to be a meaningful cluster - may be noise or needs more connections extracted.
- **Thin community `Community 134`** (1 nodes): `ZoomControls.tsx`
  Too small to be a meaningful cluster - may be noise or needs more connections extracted.
- **Thin community `Community 135`** (1 nodes): `ItemSelect.tsx`
  Too small to be a meaningful cluster - may be noise or needs more connections extracted.
- **Thin community `Community 136`** (1 nodes): `bake-assets.ts`
  Too small to be a meaningful cluster - may be noise or needs more connections extracted.
- **Thin community `Community 137`** (1 nodes): `Abstract method that should be implemented by subclasses to define the functiona`
  Too small to be a meaningful cluster - may be noise or needs more connections extracted.
- **Thin community `Community 138`** (1 nodes): `Parse LLM ranking JSON response.`
  Too small to be a meaningful cluster - may be noise or needs more connections extracted.
- **Thin community `Community 139`** (1 nodes): `Generate a filesystem-safe slug from a paper title.`
  Too small to be a meaningful cluster - may be noise or needs more connections extracted.
- **Thin community `Community 140`** (1 nodes): `Create a PaperRecord from a search Paper.`
  Too small to be a meaningful cluster - may be noise or needs more connections extracted.
- **Thin community `Community 141`** (1 nodes): `Static because it has no session context — looked up by user.`
  Too small to be a meaningful cluster - may be noise or needs more connections extracted.

## Suggested Questions
_Questions this graph is uniquely positioned to answer:_

- **Why does `deep_analysis/__init__.py ========================== Public API surface for the` connect `Community 0` to `Community 8`, `Community 5`, `Community 13`, `Community 6`?**
  _High betweenness centrality (0.088) - this node is a cross-community bridge._
- **Why does `search/pipeline.py ================== Orchestrates the full search pipeline:` connect `Community 0` to `Community 1`, `Community 4`?**
  _High betweenness centrality (0.084) - this node is a cross-community bridge._
- **Why does `BaseSession` connect `Community 4` to `Community 0`, `Community 17`, `Community 1`?**
  _High betweenness centrality (0.063) - this node is a cross-community bridge._
- **Are the 102 inferred relationships involving `Paper` (e.g. with `jobs/research_jobs.py — RQ job functions for the external research API.  Each fu` and `Run E3 on multiple papers concurrently. Returns list of {title, review}.`) actually correct?**
  _`Paper` has 102 INFERRED edges - model-reasoned connections that need verification._
- **Are the 97 inferred relationships involving `PaperRecord` (e.g. with `jobs/research_jobs.py — RQ job functions for the external research API.  Each fu` and `Run E3 on multiple papers concurrently. Returns list of {title, review}.`) actually correct?**
  _`PaperRecord` has 97 INFERRED edges - model-reasoned connections that need verification._
- **Are the 96 inferred relationships involving `SearchConfig` (e.g. with `services/tools/exploration_tools.py — Granular tools for the Exploration agent.` and `Stable key for accumulating papers in session.state['found_papers'].`) actually correct?**
  _`SearchConfig` has 96 INFERRED edges - model-reasoned connections that need verification._
- **Are the 80 inferred relationships involving `DownloadManager` (e.g. with `jobs/research_jobs.py — RQ job functions for the external research API.  Each fu` and `Run E3 on multiple papers concurrently. Returns list of {title, review}.`) actually correct?**
  _`DownloadManager` has 80 INFERRED edges - model-reasoned connections that need verification._