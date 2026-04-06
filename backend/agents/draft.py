"""
agents/draft.py — Draft ReACT agent with sectional writeup.

Adapts the ai-scientist-v2 sectional writing pipeline:
1. Gather context (results, code, papers, figures)
2. Ask user for conference target
3. Download/setup conference LaTeX template
4. Plan sections (LLM decides which sections, dependencies, budget)
5. Write each section individually with dependency context
6. Assemble into final .tex, compile to PDF
7. Fix compilation errors in a loop
"""
from __future__ import annotations

import json
import os
import re

from agents.base import ReACTAgent, Tool, AgentResult
from prompts.base import DRAFT_STATIC


class DraftAgent(ReACTAgent):
    name = "draft"
    max_iterations = 50
    static_prompt = DRAFT_STATIC
    llm_provider = "openai"
    enable_bash = True
    enable_read_file = True
    enable_write_file = True

    def __init__(self, session) -> None:
        super().__init__(session)

        self.register_tool(Tool(
            name="ask_user",
            description="Ask the user a question (target conference, style preferences, etc.).",
            parameters={
                "type": "object",
                "properties": {"question": {"type": "string"}},
                "required": ["question"],
            },
            execute=self._ask_user,
        ))

        self.register_tool(Tool(
            name="web_search",
            description="Search the web via Tavily for conference templates, guidelines, etc.",
            parameters={
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "Search query"},
                    "max_results": {"type": "integer", "description": "Max results (default 5)"},
                },
                "required": ["query"],
            },
            execute=self._web_search,
        ))

        self.register_tool(Tool(
            name="write_section",
            description=(
                "Write ONE section of the paper. The section body is written to the section store "
                "(paper/sections.json) and will be assembled into main.tex later. "
                "Do NOT include \\section{} heading — just the body content. "
                "For abstract, do NOT include \\begin{abstract}/\\end{abstract}. "
                "Use ONLY citation keys from references.bib. "
                "Use ONLY figure filenames from the available figures list. "
                "All math must be in $...$ or equation environments."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "section_key": {"type": "string", "description": "Snake_case key (e.g. 'introduction')"},
                    "section_title": {"type": "string", "description": "Display title (e.g. 'Introduction')"},
                    "content": {"type": "string", "description": "LaTeX body content (no \\section{} heading)"},
                },
                "required": ["section_key", "section_title", "content"],
            },
            execute=self._write_section,
        ))

        self.register_tool(Tool(
            name="assemble_and_compile",
            description=(
                "Assemble all written sections into main.tex using the template, "
                "then compile to PDF. Returns compilation output. "
                "Call this after ALL sections are written."
            ),
            parameters={
                "type": "object",
                "properties": {},
            },
            execute=self._assemble_and_compile,
        ))

    @staticmethod
    def _extract_stdout(raw: str) -> str:
        """Extract stdout from bash observation, which may be JSON or plain text."""
        if not raw:
            return ""
        try:
            parsed = json.loads(raw)
            if isinstance(parsed, dict):
                return parsed.get("stdout", "")
        except (json.JSONDecodeError, ValueError):
            pass
        return raw

    async def _ask_user(self, session, question: str = "") -> str:
        await session.send_action(self.name, "ask_user", {"question": question})
        return await session.wait_user_answer()

    async def _web_search(self, session, query: str = "", max_results: int = 5) -> str:
        import asyncio
        import functools

        loop = asyncio.get_event_loop()
        results = await loop.run_in_executor(None, functools.partial(self._tavily_general, query, max_results))

        if not results:
            return "(no results found)"

        formatted = []
        for r in results:
            formatted.append(f"Title: {r.get('title', '')}\nURL: {r.get('url', '')}\nContent: {r.get('content', '')[:300]}")
        return "\n---\n".join(formatted)

    @staticmethod
    def _tavily_general(query: str, max_results: int = 5) -> list[dict]:
        import json as _json, os as _os, subprocess as _sp
        api_key = _os.environ.get("TAVILY_API_KEY", "")
        if not api_key:
            return []
        payload = _json.dumps({"api_key": api_key, "query": query, "max_results": max_results, "search_depth": "basic", "include_answer": False})
        try:
            out = _sp.check_output(["curl", "-s", "-X", "POST", "https://api.tavily.com/search", "-H", "Content-Type: application/json", "-d", payload], timeout=15).decode()
            return _json.loads(out).get("results", [])
        except Exception:
            return []

    async def _write_section(self, session, section_key: str = "", section_title: str = "", content: str = "") -> str:
        """Write a section to the section store (paper/sections.json)."""
        # Read existing store
        store = session.state.get("section_store", {})

        store[section_key] = {
            "latex": content,
            "title": section_title,
            "status": "completed",
            "chars": len(content),
        }
        session.state["section_store"] = store

        # Persist to disk via client
        await session.send_action(self.name, "write_file", {
            "path": "paper/sections.json",
            "content": json.dumps(store, indent=2, ensure_ascii=False),
        })
        await session.wait_observation("write_file")

        # Also notify the UI
        await session.send({
            "type": "draft_section",
            "section_key": section_key,
            "section_title": section_title,
            "content": content,
        })

        return f"Section '{section_key}' written ({len(content)} chars). {len(store)} sections total."

    async def _fix_references(self, session) -> None:
        """Auto-fix references.bib by filling empty authors/journals from paper metadata."""
        # Read current bib
        await session.send_action(self.name, "bash", {
            "command": "cat paper/references.bib 2>/dev/null"
        })
        bib_raw = await session.wait_observation("bash")
        bib_text = self._extract_stdout(bib_raw)
        if not bib_text:
            return

        # Read all paper metadata
        await session.send_action(self.name, "bash", {
            "command": (
                "for f in .noteweave/papers/*/metadata.json; do "
                "python3 -c \""
                "import json,sys; d=json.load(open(sys.argv[1])); "
                "authors=d.get('authors',[]); "
                "print(json.dumps({'title':d.get('title',''),'authors':authors,'venue':d.get('venue',''),'year':d.get('year',''),'arxiv_id':d.get('arxiv_id','')}))\" "
                "\"$f\" 2>/dev/null; done"
            )
        })
        meta_raw = await session.wait_observation("bash")
        meta_text = self._extract_stdout(meta_raw)

        if not meta_text:
            return

        # Parse metadata into lookup by title (lowered)
        meta_by_title = {}
        for line in meta_text.strip().split("\n"):
            try:
                m = json.loads(line)
                key = m.get("title", "").lower().strip()
                if key:
                    meta_by_title[key] = m
            except (json.JSONDecodeError, ValueError):
                continue

        # Fix empty author/journal fields in bib
        import re as _re
        lines = bib_text.split("\n")
        result_lines = []
        current_title = ""
        needs_fix = False

        for line in lines:
            # Detect title
            title_match = _re.match(r'\s*title\s*=\s*\{+(.+?)\}+', line, _re.IGNORECASE)
            if title_match:
                current_title = title_match.group(1).strip().lower()
                # Strip LaTeX braces
                current_title = current_title.replace("{", "").replace("}", "")

            # Fix empty author
            if _re.match(r'\s*author\s*=\s*\{\s*\}', line, _re.IGNORECASE):
                meta = meta_by_title.get(current_title, {})
                authors = meta.get("authors", [])
                if authors:
                    author_str = " and ".join(authors)
                    line = f"  author={{{author_str}}},"

            # Fix empty journal/booktitle
            if _re.match(r'\s*journal\s*=\s*\{\s*\}', line, _re.IGNORECASE):
                meta = meta_by_title.get(current_title, {})
                venue = meta.get("venue", "")
                arxiv = meta.get("arxiv_id", "")
                if venue:
                    line = f"  journal={{{venue}}},"
                elif arxiv:
                    line = f"  journal={{arXiv preprint arXiv:{arxiv}}},"

            # Fix empty year
            if _re.match(r'\s*year\s*=\s*\{\s*\}', line, _re.IGNORECASE):
                meta = meta_by_title.get(current_title, {})
                year = meta.get("year", "")
                if year:
                    line = f"  year={{{year}}},"

            result_lines.append(line)

        fixed_bib = "\n".join(result_lines)
        if fixed_bib != bib_text:
            await session.send_action(self.name, "write_file", {
                "path": "paper/references.bib",
                "content": fixed_bib,
            })
            await session.wait_observation("write_file")

    @staticmethod
    def _sanitize_latex(latex: str) -> str:
        """Fix common LaTeX issues in section bodies."""
        # Escape unescaped underscores inside \texttt{}
        def _fix_texttt(m):
            content = m.group(1)
            # Replace bare _ with \_ but not already-escaped \_
            fixed = re.sub(r'(?<!\\)_', r'\\_', content)
            return f'\\texttt{{{fixed}}}'
        latex = re.sub(r'\\texttt\{([^}]*)\}', _fix_texttt, latex)
        return latex

    async def _assemble_and_compile(self, session, **kwargs) -> str:
        """Assemble sections into main.tex and compile to PDF."""
        store = session.state.get("section_store", {})
        if not store:
            return "Error: No sections written yet. Write sections first using write_section."

        # Auto-fix references.bib before compiling
        await self._fix_references(session)

        # Detect available .sty files
        await session.send_action(self.name, "bash", {
            "command": "ls paper/*.sty paper/*.cls 2>/dev/null || echo 'none'"
        })
        sty_raw = await session.wait_observation("bash")
        sty_out = self._extract_stdout(sty_raw)

        # Pick documentclass based on available style files
        if "neurips" in sty_out.lower():
            # Extract just the filename
            sty_name = ""
            for line in sty_out.split("\n"):
                line = line.strip()
                if "neurips" in line.lower() and line.endswith(".sty"):
                    sty_name = line.split("/")[-1].replace(".sty", "")
                    break
            if sty_name:
                preamble = f"\\documentclass{{article}}\n\\usepackage{{{sty_name}}}"
            else:
                preamble = "\\documentclass{article}"
        elif "icml" in sty_out.lower():
            preamble = "\\documentclass{article}\n\\usepackage{icml}"
        else:
            preamble = "\\documentclass{article}"

        # Build the document from sections
        # Section order
        section_order = [
            "abstract", "introduction", "related_work", "background",
            "method", "experimental_setup", "experiments", "conclusion", "appendix",
        ]

        # Collect sections in order, then any extras
        ordered_keys = []
        for key in section_order:
            if key in store:
                ordered_keys.append(key)
        for key in store:
            if key not in ordered_keys and isinstance(store[key], dict) and "latex" in store[key]:
                ordered_keys.append(key)

        # Build body
        body_parts = []
        for key in ordered_keys:
            entry = store[key]
            if not isinstance(entry, dict) or "latex" not in entry:
                continue
            title = entry.get("title", key.replace("_", " ").title())
            latex = entry["latex"]

            # Sanitize common LaTeX issues
            latex = self._sanitize_latex(latex)

            if key == "abstract":
                latex = re.sub(r'\\begin\{abstract\}\s*', '', latex)
                latex = re.sub(r'\\end\{abstract\}\s*', '', latex)
                body_parts.append(f"\\begin{{abstract}}\n{latex}\n\\end{{abstract}}")
            elif entry.get("is_appendix"):
                body_parts.append(f"\\appendix\n\\section{{{title}}}\n{latex}")
            else:
                latex = re.sub(r'\\label\{sec:\w+\}\s*', '', latex)
                latex = re.sub(r'\\section\{[^}]*\}\s*', '', latex)
                body_parts.append(f"\\section{{{title}}}\n\\label{{sec:{key}}}\n{latex}")

        # Read paper title from session or default
        paper_title = session.state.get("paper_title", "Density Map Regression for Crowd Counting")

        main_tex = f"""{preamble}
\\usepackage[utf8]{{inputenc}}
\\usepackage[T1]{{fontenc}}
\\usepackage{{graphicx}}
\\usepackage{{amsmath,amssymb}}
\\usepackage{{booktabs}}
\\usepackage{{hyperref}}
\\usepackage{{cleveref}}

\\title{{{paper_title}}}
\\author{{Anonymous}}

\\begin{{document}}
\\maketitle

{chr(10).join(body_parts)}

\\bibliographystyle{{plain}}
\\bibliography{{references}}

\\end{{document}}
"""

        # Write assembled main.tex
        await session.send_action(self.name, "write_file", {
            "path": "paper/main.tex",
            "content": main_tex,
        })
        await session.wait_observation("write_file")

        # Compile (3-pass for references)
        await session.send_action(self.name, "bash", {
            "command": (
                "cd paper && "
                "pdflatex -interaction=nonstopmode main.tex 2>&1 | tail -20 && "
                "bibtex main 2>&1 | tail -10 && "
                "pdflatex -interaction=nonstopmode main.tex 2>&1 | tail -5 && "
                "pdflatex -interaction=nonstopmode main.tex 2>&1 | tail -5 && "
                "echo '=== PDF CHECK ===' && ls -la main.pdf 2>/dev/null || echo 'NO PDF GENERATED'"
            ),
        })
        compile_output = await session.wait_observation("bash")
        compile_text = self._extract_stdout(compile_output)

        session.state["draft_path"] = "paper/main.tex"

        # Check for errors in log
        await session.send_action(self.name, "bash", {
            "command": "cat paper/main.log | grep -A3 '^!' | head -40 2>/dev/null; echo '=== WARNINGS ===' ; grep -i 'warning' paper/main.log | head -20 2>/dev/null"
        })
        log_errors = await session.wait_observation("bash")
        log_text = self._extract_stdout(log_errors)

        if "main.pdf" in compile_text:
            session.state["pdf_path"] = "paper/main.pdf"
            return f"PDF compiled successfully!\n\nCompile output:\n{compile_text}\n\nLog check:\n{log_text}"
        else:
            return (
                f"COMPILATION FAILED. You MUST fix the errors and call assemble_and_compile again.\n\n"
                f"Compile output:\n{compile_text}\n\n"
                f"Errors from main.log:\n{log_text}\n\n"
                f"To fix: identify the broken section from the error line numbers, "
                f"rewrite it with write_section, then call assemble_and_compile again."
            )

    async def run(self, task: str, context: dict | None = None) -> AgentResult:
        papers = self.session.state.get("papers", [])
        brief = self.session.state.get("brief", {})

        if papers:
            paper_summary = "\n".join(f"- {p['title']}" for p in papers[:5])
            task = f"{task}\n\nSelected papers:\n{paper_summary}"
        if brief:
            task = f"{task}\n\nResearch brief:\n{json.dumps(brief, indent=2, default=str)[:2000]}"

        # Load prior draft context
        prior_context = await self._load_draft_context()
        if prior_context:
            task += f"\n\n## Prior Draft Context (DO NOT re-ask these questions)\n{prior_context}"

        result = await super().run(task, context)

        return AgentResult(output={
            "draft": self.session.state.get("draft_path", ""),
            "pdf": self.session.state.get("pdf_path", ""),
            "sections_written": list(self.session.state.get("section_store", {}).keys()),
        })

    async def _execute_tool(self, tool_name: str, tool_args: dict) -> str:
        """Block writing main.tex directly — must use write_section + assemble_and_compile."""
        if tool_name == "write_file":
            path = tool_args.get("path", "")
            if "main.tex" in path:
                return (
                    "BLOCKED: Do NOT write main.tex directly. "
                    "Use write_section() for each section, then assemble_and_compile() to build main.tex. "
                    "Start with: write_section('abstract', 'Abstract', '<latex body>')"
                )
        return await super()._execute_tool(tool_name, tool_args)

    def _validate_finish(self) -> str | None:
        """Reject finish if no sections were written or PDF wasn't compiled."""
        store = self.session.state.get("section_store", {})
        required = {"abstract", "introduction", "method", "experiments", "conclusion"}
        written = set(store.keys())
        missing = required - written

        if not store:
            return (
                "REJECTED: You haven't written ANY sections yet. "
                "You MUST use write_section to write each section before finishing. "
                "Start with: write_section('abstract', 'Abstract', '<latex body>')"
            )
        if missing:
            return (
                f"REJECTED: Missing required sections: {', '.join(sorted(missing))}. "
                f"Written so far: {', '.join(sorted(written))}. "
                f"Write the missing sections with write_section, then call assemble_and_compile."
            )
        if not self.session.state.get("pdf_path"):
            return (
                "REJECTED: PDF has not been compiled yet. "
                "Call assemble_and_compile() to build main.tex and compile to PDF."
            )
        return None

    async def _save_stage_context(self, result: dict) -> None:
        """Save meaningful draft context — sections written, PDF path, conference."""
        store = self.session.state.get("section_store", {})
        sections_summary = {k: f"{v.get('chars', 0)} chars" for k, v in store.items() if isinstance(v, dict)}

        context = {
            "conference": self.session.state.get("conference", ""),
            "sections_written": sections_summary,
            "pdf_path": self.session.state.get("pdf_path", ""),
            "draft_path": self.session.state.get("draft_path", ""),
        }

        from datetime import datetime
        content = (
            f"<!-- Updated: {datetime.now().isoformat()} -->\n"
            f"## Draft Context\n\n```json\n{json.dumps(context, indent=2)}\n```"
        )

        try:
            await self.session.send_action(self.name, "write_file", {
                "path": ".noteweave/context_draft.md",
                "content": content,
            })
            await self.session.wait_observation("write_file")
        except Exception:
            pass

    async def _load_draft_context(self) -> str:
        try:
            await self.session.send_action(self.name, "read_file", {"path": ".noteweave/context_draft.md"})
            content = await self.session.wait_observation("read_file", timeout=10)
            if content and content not in ("(empty)", "(file empty or not found)", ""):
                return content
        except Exception:
            pass
        return ""
