"""Central registry of every prompt in the backend.

Each entry maps a stable string ID to the prompt template (a `str`, possibly
with `{}` format placeholders). The registry is a flat lookup table so a
future DSPy/optimizer layer can:

  - enumerate every prompt the system uses,
  - swap in optimized variants by ID,
  - log/measure per-prompt token usage and outcome quality.

The string IDs use `subsystem.module.constant_name` form. Adding a new
prompt anywhere in the codebase = importing it into this file.

Call sites still import their prompts directly from the per-module files
(e.g. `from services.agents.prompts.search.query_generator import SYSTEM_PROMPT`).
The registry is read-mostly metadata — it does not replace direct imports.
"""

from __future__ import annotations

from typing import Dict

# Agents — system prompts assembled by build_system_prompt()
from services.agents.prompts.base import (
    ORCHESTRATOR_STATIC,
    PLANNER_STATIC,
    HYPOTHESIS_STATIC,
    CODING_STATIC,
    DRAFT_STATIC,
    EXPLORATION_STATIC,
    REVIEWER_STATIC,
    SCOPING_STATIC,
)
from services.agents.prompts.universal import UNIVERSAL_VOICE
from services.agents.prompts.smart_coding import SMART_CODING_STATIC
from services.agents.prompts.orchestrator import SUPERVISOR_SYSTEM

# Agents — task-specific (coding pipeline)
from services.agents.prompts import coding as _agents_coding
from services.agents.prompts import debug_loop as _agents_debug
from services.agents.prompts import draft as _agents_draft
from services.agents.prompts import execution as _agents_execution
from services.agents.prompts import reviewer as _agents_reviewer

# Non-agent subsystems
from services.agents.prompts import ideation as _ideation
from services.agents.prompts import recommender as _recommender
from services.agents.prompts import progress as _progress
from services.agents.prompts import experiments_critic as _critic
from services.agents.prompts import utils as _utils

# Search subsystem
from services.agents.prompts.search import query_generator as _qg
from services.agents.prompts.search import paper_selector as _ps
from services.agents.prompts.search import reranker as _rr
from services.agents.prompts.search import gemini_search as _gs


PROMPTS: Dict[str, str] = {
    # ── Agents: ReACT system-prompt static blocks ────────────────────────
    "agents.base.orchestrator_static": ORCHESTRATOR_STATIC,
    "agents.base.planner_static": PLANNER_STATIC,
    "agents.base.hypothesis_static": HYPOTHESIS_STATIC,
    "agents.base.coding_static": CODING_STATIC,
    "agents.base.draft_static": DRAFT_STATIC,
    "agents.base.exploration_static": EXPLORATION_STATIC,
    "agents.base.reviewer_static": REVIEWER_STATIC,
    "agents.base.scoping_static": SCOPING_STATIC,
    "agents.universal.voice": UNIVERSAL_VOICE,
    "agents.smart_coding.static": SMART_CODING_STATIC,
    "agents.orchestrator.supervisor_system": SUPERVISOR_SYSTEM,

    # ── Agents: coding pipeline ──────────────────────────────────────────
    "agents.coding.instructions_system": _agents_coding.INSTRUCTIONS_SYSTEM,
    "agents.coding.instructions_template": _agents_coding.INSTRUCTIONS_PROMPT_TEMPLATE,
    "agents.coding.coding_system": _agents_coding.CODING_SYSTEM,
    "agents.coding.plan_template": _agents_coding.PLAN_PROMPT_TEMPLATE,
    "agents.coding.baseline_code_prompt": _agents_coding.BASELINE_CODE_PROMPT,
    "agents.coding.improve_code_prompt": _agents_coding.IMPROVE_CODE_PROMPT,

    # ── Agents: debug loop ───────────────────────────────────────────────
    "agents.debug_loop.analyzer_system": _agents_debug.DEBUG_ANALYZER_SYSTEM,
    "agents.debug_loop.analyzer_user_template": _agents_debug.DEBUG_ANALYZER_USER_TEMPLATE,
    "agents.debug_loop.decision_system": _agents_debug.DEBUG_DECISION_SYSTEM,
    "agents.debug_loop.decision_user_template": _agents_debug.DEBUG_DECISION_USER_TEMPLATE,
    "agents.debug_loop.patcher_system": _agents_debug.DEBUG_PATCHER_SYSTEM,
    "agents.debug_loop.patcher_user_template": _agents_debug.DEBUG_PATCHER_USER_TEMPLATE,

    # ── Agents: draft (sectional paper writing) ──────────────────────────
    "agents.draft.section_plan_system": _agents_draft.SECTION_PLAN_SYSTEM,
    "agents.draft.section_plan_prompt": _agents_draft.SECTION_PLAN_PROMPT,
    "agents.draft.section_write_system": _agents_draft.SECTION_WRITE_SYSTEM,
    "agents.draft.section_write_prompt": _agents_draft.SECTION_WRITE_PROMPT,

    # ── Agents: execution (per-stage scripts) ────────────────────────────
    "agents.execution.planner_system": _agents_execution.PLANNER_SYSTEM,
    "agents.execution.planner_user_template": _agents_execution.PLANNER_USER_TEMPLATE,
    "agents.execution.context_filter_system": _agents_execution.CONTEXT_FILTER_SYSTEM,
    "agents.execution.context_filter_user_template": _agents_execution.CONTEXT_FILTER_USER_TEMPLATE,
    "agents.execution.stage_system": _agents_execution.STAGE_SYSTEM,
    "agents.execution.stage_user_template": _agents_execution.STAGE_USER_TEMPLATE,
    "agents.execution.retrieval_system": _agents_execution.RETRIEVAL_SYSTEM,
    "agents.execution.retrieval_user_template": _agents_execution.RETRIEVAL_USER_TEMPLATE,
    "agents.execution.fixer_system": _agents_execution.FIXER_SYSTEM,
    "agents.execution.fixer_user_template": _agents_execution.FIXER_USER_TEMPLATE,
    "agents.execution.report_system": _agents_execution.REPORT_SYSTEM,
    "agents.execution.report_user_template": _agents_execution.REPORT_USER_TEMPLATE,

    # ── Agents: reviewer ─────────────────────────────────────────────────
    "agents.reviewer.system_base": _agents_reviewer.REVIEWER_SYSTEM_BASE,
    "agents.reviewer.system_neg": _agents_reviewer.REVIEWER_SYSTEM_NEG,
    "agents.reviewer.system_pos": _agents_reviewer.REVIEWER_SYSTEM_POS,
    "agents.reviewer.template_instructions": _agents_reviewer.TEMPLATE_INSTRUCTIONS,
    "agents.reviewer.neurips_form": _agents_reviewer.NEURIPS_FORM,
    "agents.reviewer.reflection_prompt": _agents_reviewer.REVIEWER_REFLECTION_PROMPT,
    "agents.reviewer.review_template": _agents_reviewer.REVIEW_PROMPT_TEMPLATE,

    # ── Ideation ─────────────────────────────────────────────────────────
    "ideation.system_template": _ideation.SYSTEM_PROMPT_TEMPLATE,
    "ideation.idea_generation": _ideation.IDEA_GENERATION_PROMPT,
    "ideation.idea_reflection": _ideation.IDEA_REFLECTION_PROMPT,

    # ── Recommender (engine) ─────────────────────────────────────────────
    "recommender.rank_system": _recommender.RANK_SYSTEM_PROMPT,
    "recommender.rank_user_template": _recommender.RANK_USER_TEMPLATE,
    "recommender.plan_system": _recommender.PLAN_SYSTEM_PROMPT,
    "recommender.plan_user_template": _recommender.PLAN_USER_TEMPLATE,

    # ── Recommender (progress.md tracker) ────────────────────────────────
    "recommender.progress_system": _progress.PROGRESS_SYSTEM_PROMPT,
    "recommender.progress_user_template": _progress.PROGRESS_USER_TEMPLATE,
    "recommender.hyperparam_section_enabled": _progress.HYPERPARAM_SECTION_ENABLED,
    "recommender.hyperparam_section_disabled": _progress.HYPERPARAM_SECTION_DISABLED,

    # ── Single-shot critic (two-pass) ────────────────────────────────────
    "critic.pass1_system": _critic.PASS1_SYSTEM,
    "critic.pass1_user_template": _critic.PASS1_USER_TEMPLATE,
    "critic.pass2_system_template": _critic.PASS2_SYSTEM_TEMPLATE,
    "critic.pass2_user_template": _critic.PASS2_USER_TEMPLATE,

    # ── Search ───────────────────────────────────────────────────────────
    "search.query_generator.system": _qg.SYSTEM_PROMPT,
    "search.query_generator.user_template": _qg.USER_TEMPLATE,
    "search.paper_selector.system": _ps.SYSTEM_PROMPT,
    "search.paper_selector.user_template": _ps.USER_TEMPLATE,
    "search.reranker.system": _rr.SYSTEM_PROMPT,
    "search.reranker.user_template": _rr.USER_TEMPLATE,
    "search.gemini_fusion.template": _gs.PROMPT_TMPL,

    # ── Utility one-shots ────────────────────────────────────────────────
    "utils.chat_title.system": _utils.CHAT_TITLE_SYSTEM_PROMPT,
    "utils.compaction.system": _utils.COMPACTION_SYSTEM_PROMPT,
}


def get(prompt_id: str) -> str:
    """Look up a prompt by ID. Raises KeyError on miss."""
    return PROMPTS[prompt_id]


def all_ids() -> list[str]:
    """Stable, sorted list of every registered prompt ID."""
    return sorted(PROMPTS)
