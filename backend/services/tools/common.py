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


def ask_user_batch_tool(agent_name: str) -> Tool:
    """Create an ask_user_batch tool — emits ONE questionnaire card with N
    questions, waits for the user to submit, returns all answers as a JSON
    string the calling agent should parse.

    Used by the scoping agent in place of single ask_user calls. The webview
    renders a form (single-select chips, multi-select chips, text, textarea)
    and submits the whole batch back through the same `user_answer` queue
    `wait_user_answer` already listens to — so no new WS plumbing is needed.

    Answers shape returned to the agent (as a JSON string):
        {
          "research_domain": "AI/ML",
          "year_range": "_skip",                  # user skipped → agent picks
          "keywords": ["transformers", "scaling"], # multi_select
          "extra_notes": "_other:custom text",     # 'Other' input prefixed
          "depth": ""                              # text question, empty
        }

    Sentinels:
      - "_skip"   → user explicitly skipped this question; agent picks default
      - "_other:" → user typed an "Other..." override; what follows is the text
    """
    import json as _json

    _ALLOWED_TYPES = {"single_select", "multi_select", "text", "textarea"}

    def _validate(questions) -> str | None:
        """Return error string on bad input, else None."""
        if not isinstance(questions, list) or not questions:
            return "questions must be a non-empty list."
        seen_ids = set()
        for i, q in enumerate(questions):
            if not isinstance(q, dict):
                return f"question[{i}] must be an object."
            qid = q.get("id")
            if not qid or not isinstance(qid, str):
                return f"question[{i}].id must be a non-empty string."
            if qid in seen_ids:
                return f"duplicate question id {qid!r}."
            seen_ids.add(qid)
            if not q.get("label"):
                return f"question[{i}].label is required."
            qtype = q.get("type")
            if qtype not in _ALLOWED_TYPES:
                return (
                    f"question[{i}].type must be one of {sorted(_ALLOWED_TYPES)}, "
                    f"got {qtype!r}."
                )
            if qtype in ("single_select", "multi_select"):
                opts = q.get("options")
                if not isinstance(opts, list) or len(opts) < 2:
                    return f"question[{i}].options must be a list of 2+ strings."
                for o in opts:
                    if not isinstance(o, str) or not o.strip():
                        return f"question[{i}].options must contain non-empty strings."
        return None

    async def _ask_user_batch(session, questions: list | None = None) -> str:
        if questions is None:
            return "Error: questions parameter is required."
        err = _validate(questions)
        if err:
            return f"Error: {err} Fix the schema and call ask_user_batch again."
        # The ReACT dispatcher (_execute_tool in agents/base.py) already emits
        # the generic `action` event with our args (the question schema), so
        # the webview can render the card from that payload — no extra
        # send_action here. We just block until the user submits.
        raw = await session.wait_user_answer()
        # The webview submits a JSON string with answers keyed by question id.
        # If anything else arrived (legacy message, malformed payload), fall
        # back to returning the raw string so the agent at least sees it.
        try:
            parsed = _json.loads(raw)
            if isinstance(parsed, dict):
                return raw
        except (_json.JSONDecodeError, TypeError):
            pass
        return raw

    return Tool(
        name="ask_user_batch",
        description=(
            "Ask the user MULTIPLE clarifying questions in ONE form (questionnaire). "
            "Use this instead of asking questions one-by-one — much better UX. "
            "Each question has: id (stable key), label, type ('single_select' | "
            "'multi_select' | 'text' | 'textarea'), options (for *_select), and "
            "optional allow_other (adds 'Other...' text input), help (hint text), "
            "placeholder (for text). The user can skip any question — answer for "
            "skipped fields will be '_skip', meaning YOU should pick a sensible "
            "default. 'Other...' answers are prefixed with '_other:' so you can "
            "tell custom inputs apart from preset choices. Returns a JSON object "
            "string keyed by question id; parse and act on it."
        ),
        parameters={
            "type": "object",
            "properties": {
                "questions": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "id": {
                                "type": "string",
                                "description": "Stable key — used as the answer key. lowercase_snake.",
                            },
                            "label": {
                                "type": "string",
                                "description": "Short question text shown to the user.",
                            },
                            "type": {
                                "type": "string",
                                "enum": ["single_select", "multi_select", "text", "textarea"],
                            },
                            "options": {
                                "type": "array",
                                "items": {"type": "string"},
                                "description": "For *_select types — 2+ choices.",
                            },
                            "allow_other": {
                                "type": "boolean",
                                "description": "Add an 'Other...' free-text input. Default false.",
                            },
                            "help": {
                                "type": "string",
                                "description": "Optional one-line hint under the label.",
                            },
                            "placeholder": {
                                "type": "string",
                                "description": "Placeholder for text/textarea types.",
                            },
                        },
                        "required": ["id", "label", "type"],
                    },
                    "description": "List of questions to bundle into one form.",
                },
            },
            "required": ["questions"],
        },
        execute=_ask_user_batch,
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
    """Send a message to the user (no response expected).

    Auto-linkifies paper titles mentioned in the message against the
    session's known papers so the FE renders clickable pills.
    """
    async def _chat(session, message: str = "") -> str:
        text = message or ""
        try:
            from utils.paper_linkify import linkify_paper_mentions
            sources: list[dict] = []
            for key in ("found_papers", "paper_records", "papers"):
                v = session.state.get(key) if hasattr(session, "state") else None
                if isinstance(v, list):
                    sources.extend(v)
            if sources:
                text = linkify_paper_mentions(text, sources)
        except Exception:
            pass
        await session.send_stream(agent_name, text)
        return "Message sent."

    return Tool(
        name="chat",
        description="Send a message to the user.",
        parameters={
            "type": "object",
            "properties": {
                "message": {
                    "type": "string",
                    "description": (
                        "Message to send. When you cite a paper that has an "
                        "arxiv id or DOI in the session's papers list, append "
                        "the identifier in parentheses using the literal "
                        "tokens `arxiv:<id>` or `doi:<id>` — e.g. 'World "
                        "Models (arxiv:1803.10122)'. The frontend auto-renders "
                        "these as clickable pills. Do NOT use author-year "
                        "citation format like '(Ha & Schmidhuber, 2018)' for "
                        "papers we have ids for — it's not clickable. Use "
                        "the author-year format only as a fallback when no "
                        "arxiv/doi id is available."
                    ),
                },
            },
            "required": ["message"],
        },
        execute=_chat,
    )
