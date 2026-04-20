"""
services/tools/common.py — Tools shared by most agents: ask_user, finish, chat.
"""
from __future__ import annotations

from services.agents.types import Tool


def ask_user_tool(agent_name: str) -> Tool:
    """Create an ask_user tool bound to the given agent name.

    The ReACT dispatcher (_execute_tool in agents/base.py) already emits the
    `action` event before calling tool.execute, so this body only waits for
    the user's answer — no additional send_action here (would double-publish).
    """
    async def _ask_user(session, question: str = "") -> str:
        return await session.wait_user_answer()

    return Tool(
        name="ask_user",
        description="Ask the user a question.",
        parameters={
            "type": "object",
            "properties": {
                "question": {"type": "string", "description": "Question to ask the user"},
            },
            "required": ["question"],
        },
        execute=_ask_user,
    )


def plan_tool(agent_name: str) -> Tool:
    """Create a plan tool bound to the given agent name.

    Writes the plan (checklist + steps + rationale + tools) into session runtime
    so subsequent turns inject it into the system prompt and the consistency
    check can soft-nudge off-plan tool calls.
    """
    import json as _json

    async def _plan(
        session,
        checklist: list | None = None,
        steps: list | None = None,
        rationale: str = "",
        tools: list | None = None,
    ) -> str:
        plan_obj = {
            "checklist": checklist or [],
            "steps": steps or [],
            "rationale": rationale,
            "tools": tools or [],
        }
        payload = _json.dumps(plan_obj)
        try:
            session.store.set_plan(payload)
        except Exception:
            pass
        # Note: ReACT dispatcher already publishes the `plan` action for us
        # (see _execute_tool in agents/base.py). Emitting again here would
        # render the plan checklist twice in the UI.
        summary_lines = ["Plan recorded."]
        if checklist:
            summary_lines.append("Checklist: " + "; ".join(str(c) for c in checklist[:10]))
        if steps:
            summary_lines.append("Steps: " + " → ".join(str(s) for s in steps[:10]))
        if tools:
            summary_lines.append("Tools: " + ", ".join(str(t) for t in tools[:10]))
        return "\n".join(summary_lines)

    return Tool(
        name="plan",
        description=(
            "Record a plan before executing tool calls. Use this to write a short "
            "checklist, ordered steps, a brief rationale, and the tool names you "
            "expect to use. In plan mode you MUST call this first. In auto mode, "
            "call it when the task is complex enough that a plan helps."
        ),
        parameters={
            "type": "object",
            "properties": {
                "checklist": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Short checklist items to complete.",
                },
                "steps": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Ordered execution steps.",
                },
                "rationale": {
                    "type": "string",
                    "description": "Brief rationale for this plan.",
                },
                "tools": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Tool names you expect to use (e.g. search_papers, ask_user).",
                },
            },
            "required": ["steps"],
        },
        execute=_plan,
    )


def plan_update_tool(agent_name: str) -> Tool:
    """Tick / untick a checklist item on the current plan.

    The agent calls this after finishing an item so the UI can render live
    progress (ala Claude Code's TODO list). Statuses: pending, in_progress, done.
    """
    import json as _json

    _ALLOWED = {"pending", "in_progress", "done"}

    async def _plan_update(session, index: int = 0, status: str = "done") -> str:
        status = status if status in _ALLOWED else "done"
        try:
            plan_json = session.store.get_plan()
        except Exception:
            plan_json = ""
        if not plan_json:
            return "Error: no plan to update. Call `plan(...)` first."

        try:
            plan = _json.loads(plan_json)
        except Exception:
            return "Error: stored plan is malformed — call `plan(...)` to rewrite it."

        checklist = plan.get("checklist") or []
        if not checklist:
            return "Error: plan has no checklist items to update."

        try:
            idx = int(index)
        except (TypeError, ValueError):
            return f"Error: index must be an integer, got {index!r}."
        if idx < 0 or idx >= len(checklist):
            return f"Error: index {idx} out of range (0..{len(checklist) - 1})."

        # Normalize items to {text, status} objects so the checklist can carry
        # status alongside text. Strings are upgraded in-place.
        normalized = []
        for it in checklist:
            if isinstance(it, dict):
                normalized.append({"text": str(it.get("text", "")), "status": str(it.get("status", "pending"))})
            else:
                normalized.append({"text": str(it), "status": "pending"})
        normalized[idx]["status"] = status
        plan["checklist"] = normalized

        try:
            session.store.set_plan(_json.dumps(plan))
        except Exception:
            pass

        # ReACT dispatcher already published the `plan_update` action with
        # {index, status}. The UI falls back to local state when checklist
        # isn't in the payload, so we skip the extra send_action here.
        return f"Checklist item {idx} → {status}: {normalized[idx]['text'][:80]}"

    return Tool(
        name="plan_update",
        description=(
            "Update a single checklist item's status on the current plan. "
            "Statuses: 'pending', 'in_progress', 'done'. Call 'in_progress' "
            "when you START an item and 'done' when it finishes. This drives "
            "the live checklist UI — keep it current."
        ),
        parameters={
            "type": "object",
            "properties": {
                "index": {
                    "type": "integer",
                    "description": "Zero-based index of the checklist item to update.",
                },
                "status": {
                    "type": "string",
                    "enum": ["pending", "in_progress", "done"],
                    "description": "New status for the item.",
                },
            },
            "required": ["index", "status"],
        },
        execute=_plan_update,
    )


def chat_tool(agent_name: str) -> Tool:
    """Send a message to the user (no response expected)."""
    async def _chat(session, message: str = "") -> str:
        await session.send_stream(agent_name, message)
        return "Message sent."

    return Tool(
        name="chat",
        description="Send a message to the user.",
        parameters={
            "type": "object",
            "properties": {
                "message": {"type": "string", "description": "Message to send"},
            },
            "required": ["message"],
        },
        execute=_chat,
    )
