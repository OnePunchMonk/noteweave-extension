"""
services/graph_runner.py — Runs the LangGraph pipeline for a session.

Instantiated once per WebSocket connection, called by the WS route.
"""
from __future__ import annotations

import asyncio

from core.session import ConnectionState
from graph import research_graph, initial_state
from utils.llm_utils import set_session_keys


class GraphRunner:
    """Manages one research pipeline run tied to a WebSocket session."""

    def __init__(self, conn: ConnectionState) -> None:
        self.conn = conn
        self._task: asyncio.Task | None = None

    def start(self, first_message: str) -> None:
        """Kick off the pipeline as a background asyncio task."""
        # Register BYOK keys in the ContextVar *before* create_task so they
        # are copied into the new task's context automatically.
        set_session_keys(self.conn.user_keys)

        state = initial_state(
            session_id=self.conn.session_id,
            workspace_path=self.conn.workspace_path,
            first_message=first_message,
        )
        config = {"configurable": {"thread_id": self.conn.session_id}}
        self._task = asyncio.create_task(self._run(state, config))

    def is_running(self) -> bool:
        return self._task is not None and not self._task.done()

    def cancel(self) -> None:
        if self._task and not self._task.done():
            self._task.cancel()

    async def _run(self, state: dict, config: dict) -> None:
        try:
            await research_graph.ainvoke(state, config=config)
            await self.conn.send({"type": "done", "message": "Research session complete."})
        except asyncio.CancelledError:
            pass
        except Exception as exc:
            import traceback
            detail = f"{type(exc).__name__}: {exc}"
            tb = traceback.format_exc()
            # Send full traceback to stderr for server logs; send readable summary to UI
            print(f"[GraphRunner] pipeline error:\n{tb}", flush=True)
            await self.conn.send({"type": "error", "message": detail})
