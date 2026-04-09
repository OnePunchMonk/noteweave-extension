"""
services/tools/common.py — Tools shared by most agents: ask_user, finish, chat.
"""
from __future__ import annotations

from services.agents.types import Tool


def ask_user_tool(agent_name: str) -> Tool:
    """Create an ask_user tool bound to the given agent name."""
    async def _ask_user(session, question: str = "") -> str:
        await session.send_action(agent_name, "ask_user", {"question": question})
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
