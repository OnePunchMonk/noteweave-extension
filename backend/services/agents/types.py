"""
services/agents/types.py — Shared type definitions for the agent system.

Extracted here to avoid circular imports between agents and tools.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Callable, Awaitable


@dataclass
class Tool:
    """A tool available to a ReACT agent."""
    name: str
    description: str
    parameters: dict  # OpenAI JSON Schema format
    execute: Callable[..., Awaitable[str]]
    runs_on_client: bool = False
    timeout: float = 0  # 0 = no timeout
    # Max chars of THIS tool's observation that stay in the LLM message
    # history. The full result is still streamed to the user and persisted
    # to session.state / disk; this only bounds what the *agent loop* sees
    # on subsequent iterations. Tuned per-tool because small (search_datasets)
    # and large (download_and_read) tools have very different reasonable
    # caps — paper bodies belong on disk, not in context. 0 = use agent default.
    obs_chars: int = 0


@dataclass
class AgentResult:
    """What an agent returns to the orchestrator.

    `handoff_brief` is a short (~5-10 line) purpose-written summary of what
    this agent accomplished, written specifically for the *next* agent to
    consume. It's the multi-agent handoff pattern Anthropic's research-agent
    blog (June 2025) and Cognition's "Don't Build Multi-Agents" both
    recommend: structured result + short briefing + disk artifact pointer.
    Populated by the agent's `run()`; consumed by the orchestrator when
    routing to a downstream specialist.
    """
    output: dict = field(default_factory=dict)
    error: str = ""
    handoff_brief: str = ""
