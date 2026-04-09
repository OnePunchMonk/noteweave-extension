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


@dataclass
class AgentResult:
    """What an agent returns to the orchestrator."""
    output: dict = field(default_factory=dict)
    error: str = ""
