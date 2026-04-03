"""
agents/coding.py — Coding ReACT agent.

Uses AI Scientist's BFTS (Best-First Tree Search) for experiment code generation.

4-stage pipeline:
  Stage 1: Initial implementation (get working code)
  Stage 2: Baseline tuning (hyperparameters)
  Stage 3: Creative research (novel improvements)
  Stage 4: Ablation studies

Code execution happens on the CLIENT side — server generates, client runs.
For BFTS, the whole thing runs as a subprocess delegated to the client.
"""
from __future__ import annotations

import json
import os
import tempfile

from agents.base import ReACTAgent, Tool, AgentResult
from prompts.base import CODING_STATIC


class CodingAgent(ReACTAgent):
    name = "coding"
    max_iterations = 20  # Extra iterations for env setup + ask_user rounds
    static_prompt = CODING_STATIC
    enable_bash = True       # Can install packages, create venvs, run commands
    enable_read_file = True
    enable_write_file = True

    def __init__(self, session) -> None:
        super().__init__(session)

        self.register_tool(Tool(
            name="ask_user",
            description="Ask the user a question about environment setup (venv path, package manager, etc.).",
            parameters={"question": {"type": "string"}},
            execute=self._ask_user,
        ))

        self.register_tool(Tool(
            name="prepare_bfts",
            description=(
                "Prepare BFTS experiment files: creates idea.json and bfts_config.yaml "
                "from the research plan and papers. Must be called before run_bfts."
            ),
            parameters={
                "idea_title": {"type": "string"},
                "idea_abstract": {"type": "string"},
                "idea_experiments": {"type": "string", "description": "Experiment plan from resxiv recommendation"},
                "idea_hypothesis": {"type": "string"},
            },
            execute=self._prepare_bfts,
        ))

        self.register_tool(Tool(
            name="run_bfts",
            description=(
                "Run the full BFTS tree search on the user's machine. "
                "This executes all 4 stages and may take 10-30 minutes. "
                "The command runs launch_scientist_bfts.py with the prepared config."
            ),
            parameters={
                "experiment_dir": {"type": "string", "description": "Path to experiment directory"},
            },
            execute=self._noop,
            runs_on_client=True,
        ))

        # write_file, read_file, bash are inherited from base class

    async def _ask_user(self, session, question: str = "") -> str:
        await session.send_action(self.name, "ask_user", {"question": question})
        return await session.wait_user_answer()

    async def _prepare_bfts(self, session, idea_title: str = "", idea_abstract: str = "",
                             idea_experiments: str = "", idea_hypothesis: str = "") -> str:
        """Create idea.json and config on the server, then send to client."""
        idea = {
            "Title": idea_title or session.state.get("idea", {}).get("Title", "Untitled"),
            "Abstract": idea_abstract or session.state.get("idea", {}).get("Abstract", ""),
            "Experiments": idea_experiments or session.state.get("instructions_md", ""),
            "Short Hypothesis": idea_hypothesis or "",
            "Risk Factors and Limitations": "",
        }

        # Store for later
        session.state["bfts_idea"] = idea

        # Send idea.json to client
        await session.send_action(self.name, "write_file", {
            "path": "experiment/idea.json",
            "content": json.dumps(idea, indent=2),
        })
        await session.wait_observation("write_file")

        # Send bfts_config.yaml to client
        config_content = _default_bfts_config()
        await session.send_action(self.name, "write_file", {
            "path": "experiment/bfts_config.yaml",
            "content": config_content,
        })
        await session.wait_observation("write_file")

        return "BFTS files prepared in experiment/ directory. Ready to run."

    async def _noop(self, session, **kwargs) -> str:
        return ""

    async def run(self, task: str, context: dict | None = None) -> AgentResult:
        # Inject plan info into task
        papers = self.session.state.get("papers", [])
        brief = self.session.state.get("brief", {})
        if papers:
            paper_summary = "\n".join(f"- {p['title']}" for p in papers[:5])
            task = f"{task}\n\nSelected papers:\n{paper_summary}"
        if brief:
            task = f"{task}\n\nResearch brief:\n{json.dumps(brief, indent=2, default=str)}"

        result = await super().run(task, context)
        return AgentResult(output={
            "experiment_results": self.session.state.get("experiment_results", {}),
            "bfts_idea": self.session.state.get("bfts_idea", {}),
        })


def _default_bfts_config() -> str:
    """Minimal BFTS config for NoteWeave experiments."""
    return """agent:
  type: parallel
  num_workers: 1
  stages:
    stage1_max_iters: 3
    stage2_max_iters: 2
    stage3_max_iters: 2
    stage4_max_iters: 2
  steps: 3
  k_fold_validation: 1
  multi_seed_eval:
    num_seeds: 1
  search:
    max_debug_depth: 2
    debug_prob: 0.5
    num_drafts: 1
  code:
    model: openai/gpt-5.4-nano
    temp: 1.0
    max_tokens: 12000
  feedback:
    model: openai/gpt-5.4-nano
  vlm_feedback:
    model: openai/gpt-5.4-nano

exec:
  timeout: 1200
  agent_file_name: runfile.py
"""
