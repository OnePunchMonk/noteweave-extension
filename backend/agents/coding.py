"""
agents/coding.py — Coding ReACT agent.

Uses BFTS (Best-First Tree Search) for automated experiment code generation.
BFTS runs entirely on the CLIENT side as a pip package (noteweave-bfts).
LLM calls from BFTS route back to the server via POST /bfts/llm.

4-stage pipeline:
  Stage 1: Initial implementation (get working code)
  Stage 2: Baseline tuning (hyperparameters)
  Stage 3: Creative research (novel improvements)
  Stage 4: Ablation studies

The coding agent can:
- Prepare experiment config and idea files
- Start BFTS on the client
- Monitor progress via status updates
- Query the BFTS journal/logs at any point
- Stop BFTS early if needed
"""
from __future__ import annotations

import json

from agents.base import ReACTAgent, Tool, AgentResult
from prompts.base import CODING_STATIC


class CodingAgent(ReACTAgent):
    name = "coding"
    max_iterations = 25
    static_prompt = CODING_STATIC
    enable_bash = True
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
                "Start the BFTS tree search on the user's machine. "
                "Installs noteweave-bfts package if needed, then runs all 4 stages. "
                "May take 10-30 minutes. Progress updates are sent automatically. "
                "LLM calls from BFTS route through the server."
            ),
            parameters={
                "experiment_dir": {"type": "string", "description": "Path to experiment directory"},
                "config": {"type": "string", "description": "Config filename (default: bfts_config.yaml)"},
                "python_path": {"type": "string", "description": "Python interpreter path (default: python3)"},
            },
            execute=self._noop,
            runs_on_client=True,
        ))

        self.register_tool(Tool(
            name="bfts_query",
            description=(
                "Query the running BFTS process for current state. "
                "Use target='journal' to see the full tree (nodes, metrics, stages). "
                "Use target='logs' with stage='stage_1' to see stage-specific logs. "
                "Use target='config' to see the current config."
            ),
            parameters={
                "target": {"type": "string", "enum": ["journal", "logs", "config"]},
                "stage": {"type": "string", "description": "Stage name for logs query (e.g. 'stage_1')"},
            },
            execute=self._noop,
            runs_on_client=True,
        ))

        self.register_tool(Tool(
            name="bfts_stop",
            description=(
                "Stop the running BFTS process gracefully. "
                "Use when metrics have plateaued, an error pattern is detected, "
                "or you want to adjust strategy before resuming."
            ),
            parameters={},
            execute=self._noop,
            runs_on_client=True,
        ))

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

        # Include dataset bootstrap code if available from planner
        brief = session.state.get("brief", {})
        dataset_code = brief.get("dataset_bootstrap_code", "")
        if dataset_code:
            idea["DatasetCode"] = dataset_code

        session.state["bfts_idea"] = idea
        session.state["bfts_experiment_dir"] = "experiment"

        # Send idea.json to client
        await session.send_action(self.name, "write_file", {
            "path": "experiment/idea.json",
            "content": json.dumps(idea, indent=2),
        })
        await session.wait_observation("write_file")

        # Use desc_file pointing to idea.json (has Title/Abstract/Experiments/etc.)
        config = _default_bfts_config()
        config = config.replace("desc_file: null", "desc_file: idea.json")
        await session.send_action(self.name, "write_file", {
            "path": "experiment/bfts_config.yaml",
            "content": config,
        })
        await session.wait_observation("write_file")

        # Create data directory and download dataset if bootstrap code exists
        await session.send_action(self.name, "bash", {
            "command": "mkdir -p experiment/data",
        })
        await session.wait_observation("bash")

        if dataset_code:
            await session.send_stream(
                self.name,
                f"\nDownloading dataset: {brief.get('dataset', '')} "
                f"[{brief.get('dataset_source', '')}:{brief.get('dataset_id', '')}]...\n"
            )
            coding_env = session.state.get("coding_env", {})
            venv_activate = f"source {coding_env.get('venv_path', 'venv')}/bin/activate && " if coding_env.get("venv_path") else ""
            await session.send_action(self.name, "bash", {
                "command": f"cd experiment && {venv_activate}python3 -c {json.dumps(dataset_code)}",
            })
            result = await session.wait_observation("bash")
            await session.send_stream(self.name, f"Dataset download result: {str(result)[:300]}\n")

        return (
            "BFTS files prepared. Now call run_bfts with EXACTLY these args:\n"
            '  experiment_dir: "experiment"\n'
            '  config: "bfts_config.yaml"\n'
            "Do NOT change the experiment_dir path."
        )

    async def _noop(self, session, **kwargs) -> str:
        return ""

    async def _save_stage_context(self, result: dict) -> None:
        """Save coding context with env info so next run skips setup."""
        from datetime import datetime

        # Merge env info from session state into result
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
                f"\n\nEnvironment is READY. Skip Steps 1-4. Go directly to Step 5 (prepare_bfts + run_bfts)."
                f"\nFor run_bfts, ALWAYS use:"
                f'\n  experiment_dir: "experiment"'
                f"\n  config: \"bfts_config.yaml\""
                f"\n  python_path: \"{coding_env.get('python_path', '')}\""
                f"\nDo NOT change or fabricate these paths."
                f"\nIf a package is missing, install with: `source {coding_env.get('venv_path', '')}/bin/activate && "
                f"{coding_env.get('package_manager', 'pip')} install <package>`"
            )
        else:
            task += "\n\nNo prior environment found. Follow Steps 1-4 to set up the environment."

        result = await super().run(task, context)
        return AgentResult(output={
            "experiment_results": self.session.state.get("experiment_results", {}),
            "bfts_idea": self.session.state.get("bfts_idea", {}),
        })


def _default_bfts_config() -> str:
    """BFTS config matching the Config/AgentConfig/StageConfig schema exactly."""
    return """# Paths (relative to experiment dir)
data_dir: data
desc_file: null
goal: null
eval: null
log_dir: logs
workspace_dir: workspace

copy_data: true
preprocess_data: false
exp_name: noteweave_experiment
generate_report: false

# Top-level report StageConfig (required by Config schema)
report:
  model: noteweave
  temp: 0.5
  thinking:
    type: none
  betas: ""

agent:
  type: parallel
  num_workers: 1
  stages:
    stage1_max_iters: 3
    stage2_max_iters: 2
    stage3_max_iters: 2
    stage4_max_iters: 2
  steps: 3
  k_fold_validation: 1
  expose_prediction: false
  data_preview: true
  multi_seed_eval:
    num_seeds: 1
  search:
    max_debug_depth: 2
    debug_prob: 0.5
    num_drafts: 1
  code:
    model: noteweave
    temp: 1.0
    max_tokens: 12000
    thinking:
      type: none
    betas: ""
  feedback:
    model: noteweave
    temp: 0.7
    thinking:
      type: none
    betas: ""
  vlm_feedback:
    model: noteweave
    temp: 0.7
    thinking:
      type: none
    betas: ""

exec:
  timeout: 1200
  agent_file_name: runfile.py
  format_tb_ipython: false

experiment:
  num_syn_datasets: 0

debug:
  stage4: false
"""
