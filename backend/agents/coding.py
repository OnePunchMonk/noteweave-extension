"""
agents/coding.py — Coding ReACT agent.

Implements experiments directly by writing modular Python files and running them
on the client machine. No BFTS — simple iterative loop:

1. Plan: Generate experiment list from research context
2. Ask user how many experiments to run
3. Per experiment: write files (dataset.py, model.py, train.py, etc.),
   run via bash, read output/errors, fix and iterate until it passes.
"""
from __future__ import annotations

import json

from agents.base import ReACTAgent, Tool, AgentResult
from prompts.base import CODING_STATIC


class CodingAgent(ReACTAgent):
    name = "coding"
    max_iterations = 60
    static_prompt = CODING_STATIC
    llm_provider = "anthropic"
    enable_bash = True
    enable_read_file = True
    enable_write_file = True

    def __init__(self, session) -> None:
        super().__init__(session)

        self.register_tool(Tool(
            name="ask_user",
            description="Ask the user a question (environment setup, experiment selection, etc.).",
            parameters={
                "type": "object",
                "properties": {"question": {"type": "string"}},
                "required": ["question"],
            },
            execute=self._ask_user,
        ))

    async def _ask_user(self, session, question: str = "") -> str:
        await session.send_action(self.name, "ask_user", {"question": question})
        return await session.wait_user_answer()

    async def _save_stage_context(self, result: dict) -> None:
        """Save coding context with env info so next run skips setup."""
        from datetime import datetime

        env_info = self.session.state.get("coding_env", {})
        context_data = {**result, **env_info}

        summary = json.dumps(context_data, indent=2, default=str)[:3000]
        content = (
            f"<!-- Updated: {datetime.now().isoformat()} -->\n"
            f"## Coding Agent Context\n\n```json\n{summary}\n```"
        )

        try:
            await self.session.send_action(self.name, "write_file", {
                "path": ".noteweave/context_coding.md",
                "content": content,
            })
            await self.session.wait_observation("write_file", timeout=10)
        except Exception:
            pass

    async def _load_env_from_context(self) -> dict:
        """Load env info from client's context_coding.md file."""
        try:
            await self.session.send_action(self.name, "read_file", {
                "path": ".noteweave/context_coding.md",
                "offset": 0, "limit": 4000,
            })
            content = await self.session.wait_observation("read_file", timeout=10)
            if content:
                import re
                match = re.search(r'```json\s*(\{.*?\})\s*```', content, re.DOTALL)
                if match:
                    data = json.loads(match.group(1))
                    if data.get("env_ready"):
                        return data
        except Exception:
            pass
        return {}

    async def run(self, task: str, context: dict | None = None) -> AgentResult:
        papers = self.session.state.get("papers", [])
        brief = self.session.state.get("brief", {})

        # Load env from context file if not in session state
        coding_env = self.session.state.get("coding_env", {})
        if not coding_env.get("env_ready"):
            coding_env = await self._load_env_from_context()
            if coding_env.get("env_ready"):
                self.session.state["coding_env"] = coding_env

        if papers:
            paper_summary = "\n".join(f"- {p['title']}" for p in papers[:5])
            task = f"{task}\n\nSelected papers:\n{paper_summary}"
        if brief:
            task = f"{task}\n\nResearch brief:\n{json.dumps(brief, indent=2, default=str)}"

        # Inject env info so the agent knows which venv/python to use
        if coding_env.get("env_ready"):
            task += (
                f"\n\n## Environment (from prior setup — DO NOT re-ask, DO NOT re-check)"
                f"\n- venv_path: {coding_env.get('venv_path', '')}"
                f"\n- python_path: {coding_env.get('python_path', '')}"
                f"\n- package_manager: {coding_env.get('package_manager', 'pip')}"
                f"\n- gpu_info: {coding_env.get('gpu_info', 'unknown')}"
                f"\n- cuda_version: {coding_env.get('cuda_version', 'unknown')}"
                f"\n\nEnvironment is READY. Skip environment setup. Go directly to experiment planning."
                f"\nFor running code, ALWAYS use the venv python:"
                f"\n  source {coding_env.get('venv_path', '')}/bin/activate && python <script>"
                f"\nIf a package is missing, install with: `source {coding_env.get('venv_path', '')}/bin/activate && "
                f"{coding_env.get('package_manager', 'pip')} install <package>`"
            )
        else:
            task += "\n\nNo prior environment found. Follow environment setup steps first."

        result = await super().run(task, context)
        return AgentResult(output={
            "experiment_results": self.session.state.get("experiment_results", {}),
        })
