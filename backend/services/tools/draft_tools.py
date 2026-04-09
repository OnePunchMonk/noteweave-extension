"""
services/tools/draft_tools.py — Draft writing tools: write_section, assemble_and_compile.

These are tightly coupled to the draft agent's state (section_store, LaTeX assembly).
"""
from __future__ import annotations

import json
import re

from services.agents.types import Tool


def write_section_tool() -> Tool:
    return Tool(
        name="write_section",
        description=(
            "Write ONE section of the paper. The section body is written to the section store "
            "(paper/sections.json) and will be assembled into main.tex later. "
            "Do NOT include \\section{} heading — just the body content. "
            "For abstract, do NOT include \\begin{abstract}/\\end{abstract}. "
            "Use ONLY citation keys from references.bib. "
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
        execute=_write_section,
    )


def assemble_and_compile_tool() -> Tool:
    return Tool(
        name="assemble_and_compile",
        description=(
            "Assemble all written sections into main.tex using the template, "
            "then compile to PDF. Returns compilation output. "
            "Call this after ALL sections are written."
        ),
        parameters={"type": "object", "properties": {}},
        execute=_assemble_and_compile,
    )


async def _write_section(session, section_key: str = "", section_title: str = "", content: str = "") -> str:
    store = session.state.get("section_store", {})
    store[section_key] = {
        "latex": content,
        "title": section_title,
        "status": "completed",
        "chars": len(content),
    }
    session.state["section_store"] = store

    await session.send_action("draft", "write_file", {
        "path": "paper/sections.json",
        "content": json.dumps(store, indent=2, ensure_ascii=False),
    })
    await session.wait_observation("write_file")

    await session.send({
        "type": "draft_section",
        "section_key": section_key,
        "section_title": section_title,
        "content": content,
    })

    return f"Section '{section_key}' written ({len(content)} chars). {len(store)} sections total."


async def _assemble_and_compile(session, **kwargs) -> str:
    store = session.state.get("section_store", {})
    if not store:
        return "Error: No sections written yet. Write sections first using write_section."

    # Auto-fix references
    await _fix_references(session)

    # Detect style files
    await session.send_action("draft", "bash", {"command": "ls paper/*.sty paper/*.cls 2>/dev/null || echo 'none'"})
    sty_raw = await session.wait_observation("bash")
    sty_out = _extract_stdout(sty_raw)

    if "neurips" in sty_out.lower():
        sty_name = ""
        for line in sty_out.split("\n"):
            line = line.strip()
            if "neurips" in line.lower() and line.endswith(".sty"):
                sty_name = line.split("/")[-1].replace(".sty", "")
                break
        preamble = f"\\documentclass{{article}}\n\\usepackage{{{sty_name}}}" if sty_name else "\\documentclass{article}"
    elif "icml" in sty_out.lower():
        preamble = "\\documentclass{article}\n\\usepackage{icml}"
    else:
        preamble = "\\documentclass{article}"

    section_order = [
        "abstract", "introduction", "related_work", "background",
        "method", "experimental_setup", "experiments", "conclusion", "appendix",
    ]

    ordered_keys = [k for k in section_order if k in store]
    for k in store:
        if k not in ordered_keys and isinstance(store[k], dict) and "latex" in store[k]:
            ordered_keys.append(k)

    body_parts = []
    for key in ordered_keys:
        entry = store[key]
        if not isinstance(entry, dict) or "latex" not in entry:
            continue
        title = entry.get("title", key.replace("_", " ").title())
        latex = _sanitize_latex(entry["latex"])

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

    paper_title = session.state.get("paper_title", "Research Paper")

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

    await session.send_action("draft", "write_file", {"path": "paper/main.tex", "content": main_tex})
    await session.wait_observation("write_file")

    await session.send_action("draft", "bash", {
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
    compile_text = _extract_stdout(compile_output)

    session.state["draft_path"] = "paper/main.tex"

    await session.send_action("draft", "bash", {
        "command": "cat paper/main.log | grep -A3 '^!' | head -40 2>/dev/null; echo '=== WARNINGS ===' ; grep -i 'warning' paper/main.log | head -20 2>/dev/null"
    })
    log_errors = await session.wait_observation("bash")
    log_text = _extract_stdout(log_errors)

    if "main.pdf" in compile_text:
        session.state["pdf_path"] = "paper/main.pdf"
        return f"PDF compiled successfully!\n\nCompile output:\n{compile_text}\n\nLog check:\n{log_text}"
    else:
        return (
            f"COMPILATION FAILED. You MUST fix the errors and call assemble_and_compile again.\n\n"
            f"Compile output:\n{compile_text}\n\nErrors from main.log:\n{log_text}\n\n"
            f"To fix: identify the broken section, rewrite it with write_section, then call assemble_and_compile again."
        )


async def _fix_references(session) -> None:
    await session.send_action("draft", "bash", {"command": "cat paper/references.bib 2>/dev/null"})
    bib_raw = await session.wait_observation("bash")
    bib_text = _extract_stdout(bib_raw)
    if not bib_text:
        return

    await session.send_action("draft", "bash", {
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
    meta_text = _extract_stdout(meta_raw)
    if not meta_text:
        return

    meta_by_title = {}
    for line in meta_text.strip().split("\n"):
        try:
            m = json.loads(line)
            key = m.get("title", "").lower().strip()
            if key:
                meta_by_title[key] = m
        except (json.JSONDecodeError, ValueError):
            continue

    lines = bib_text.split("\n")
    result_lines = []
    current_title = ""

    for line in lines:
        title_match = re.match(r'\s*title\s*=\s*\{+(.+?)\}+', line, re.IGNORECASE)
        if title_match:
            current_title = title_match.group(1).strip().lower().replace("{", "").replace("}", "")

        if re.match(r'\s*author\s*=\s*\{\s*\}', line, re.IGNORECASE):
            meta = meta_by_title.get(current_title, {})
            authors = meta.get("authors", [])
            if authors:
                line = f"  author={{{' and '.join(authors)}}},"

        if re.match(r'\s*journal\s*=\s*\{\s*\}', line, re.IGNORECASE):
            meta = meta_by_title.get(current_title, {})
            venue = meta.get("venue", "")
            arxiv = meta.get("arxiv_id", "")
            if venue:
                line = f"  journal={{{venue}}},"
            elif arxiv:
                line = f"  journal={{arXiv preprint arXiv:{arxiv}}},"

        if re.match(r'\s*year\s*=\s*\{\s*\}', line, re.IGNORECASE):
            meta = meta_by_title.get(current_title, {})
            year = meta.get("year", "")
            if year:
                line = f"  year={{{year}}},"

        result_lines.append(line)

    fixed_bib = "\n".join(result_lines)
    if fixed_bib != bib_text:
        await session.send_action("draft", "write_file", {"path": "paper/references.bib", "content": fixed_bib})
        await session.wait_observation("write_file")


def _extract_stdout(raw: str) -> str:
    if not raw:
        return ""
    try:
        parsed = json.loads(raw)
        if isinstance(parsed, dict):
            return parsed.get("stdout", "")
    except (json.JSONDecodeError, ValueError):
        pass
    return raw


def _sanitize_latex(latex: str) -> str:
    def _fix_texttt(m):
        content = m.group(1)
        fixed = re.sub(r'(?<!\\)_', r'\\_', content)
        return f'\\texttt{{{fixed}}}'
    return re.sub(r'\\texttt\{([^}]*)\}', _fix_texttt, latex)
