"""
ui/app.py
=========
ResXiv Streamlit Dashboard — professional research intelligence UI.

Run:
    streamlit run ui/app.py --server.port 8501
"""

from __future__ import annotations

import html as html_mod
import json
import re
import sys
import base64
import textwrap
from pathlib import Path
from typing import Any, Dict, List, Optional

_UI_DIR = Path(__file__).parent
_PROJECT_ROOT = _UI_DIR.parent
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

import streamlit as st
from ui.api_client import APIClient, APIError

# ═══════════════════════════════════════════════════════════════════════════
# Page config
# ═══════════════════════════════════════════════════════════════════════════

st.set_page_config(
    page_title="ResXiv — Research Intelligence",
    page_icon="🔬",
    layout="wide",
    initial_sidebar_state="expanded",
)

# ═══════════════════════════════════════════════════════════════════════════
# Professional CSS  — with independent scroll panes
# ═══════════════════════════════════════════════════════════════════════════

_CSS = """
<style>
/* ── Font ──────────────────────────────────────── */
@import url('https://fonts.googleapis.com/css2?family=Inter:wght@400;500;600;700&display=swap');

/* ── KaTeX for math ────────────────────────────── */
@import url('https://cdn.jsdelivr.net/npm/katex@0.16.9/dist/katex.min.css');

.block-container {
    padding-top: 1rem;
    padding-bottom: 1rem;
    max-width: 1500px;
}

h1 { font-family: 'Inter', sans-serif; font-weight: 700; letter-spacing: -0.02em; }
h2 { font-family: 'Inter', sans-serif; font-weight: 600; letter-spacing: -0.01em; }
h3 { font-family: 'Inter', sans-serif; font-weight: 600; }

/* ── Status Badges ─────────────────────────────── */
.badge {
    display: inline-block;
    padding: 3px 10px;
    border-radius: 999px;
    font-size: 0.7rem;
    font-weight: 600;
    text-transform: uppercase;
    letter-spacing: 0.04em;
    color: white;
    vertical-align: middle;
}
.badge-completed { background: #059669; }
.badge-running   { background: #2563eb; animation: pulse 2s infinite; }
.badge-failed    { background: #dc2626; }
.badge-created   { background: #6b7280; }
.badge-continued { background: #7c3aed; }

@keyframes pulse {
    0%, 100% { opacity: 1; }
    50% { opacity: 0.7; }
}

/* ── Paper Cards ───────────────────────────────── */
.paper-card {
    background: #0f1419;
    border: 1px solid #1e293b;
    border-radius: 12px;
    padding: 1.25rem 1.5rem;
    margin-bottom: 0.85rem;
    transition: border-color 0.2s;
}
.paper-card:hover { border-color: #3b82f6; }

.paper-title {
    font-size: 1.02rem;
    font-weight: 600;
    color: #f1f5f9;
    margin-bottom: 0.35rem;
    line-height: 1.4;
}
.paper-meta {
    font-size: 0.78rem;
    color: #94a3b8;
    margin-bottom: 0.5rem;
    line-height: 1.5;
}
.paper-abstract {
    font-size: 0.84rem;
    color: #cbd5e1;
    line-height: 1.65;
    margin-top: 0.45rem;
    font-family: 'Inter', sans-serif;
}
.paper-badges {
    display: flex;
    gap: 0.45rem;
    flex-wrap: wrap;
    margin-top: 0.5rem;
}
.paper-tag {
    display: inline-block;
    padding: 2px 8px;
    border-radius: 6px;
    font-size: 0.7rem;
    font-weight: 500;
    background: #1e293b;
    color: #94a3b8;
    border: 1px solid #334155;
}
.paper-tag-score {
    background: #1e3a5f;
    color: #60a5fa;
    border-color: #2563eb;
}
.paper-tag-citations {
    background: #1a2e1a;
    color: #4ade80;
    border-color: #16a34a;
}
.paper-link {
    color: #60a5fa;
    text-decoration: none;
    font-size: 0.78rem;
    font-weight: 500;
}
.paper-link:hover { text-decoration: underline; }

.rationale-text {
    margin-top: 0.4rem;
    font-size: 0.8rem;
    color: #94a3b8;
    font-style: italic;
    line-height: 1.5;
}

/* ── Analysis Card ─────────────────────────────── */
.analysis-card {
    background: #0f1419;
    border: 1px solid #1e293b;
    border-radius: 12px;
    padding: 1.5rem;
    margin-bottom: 1rem;
}
.analysis-verdict {
    display: inline-block;
    padding: 4px 12px;
    border-radius: 8px;
    font-size: 0.8rem;
    font-weight: 600;
    margin-right: 0.5rem;
}
.verdict-reject { background: #451a1a; color: #f87171; border: 1px solid #dc2626; }
.verdict-borderline { background: #422006; color: #fbbf24; border: 1px solid #d97706; }
.verdict-accept { background: #052e16; color: #4ade80; border: 1px solid #16a34a; }

/* ── Run Card ──────────────────────────────────── */
.run-card {
    background: #0f1419;
    border: 1px solid #1e293b;
    border-radius: 12px;
    padding: 1rem 1.25rem;
    margin-bottom: 0.75rem;
    transition: all 0.2s;
}
.run-card:hover { border-color: #3b82f6; transform: translateY(-1px); }

/* ── Stage Timeline ────────────────────────────── */
.stage-pill {
    display: flex;
    align-items: center;
    gap: 0.5rem;
    padding: 0.6rem 0.85rem;
    border-radius: 8px;
    margin-bottom: 0.35rem;
    font-size: 0.85rem;
    cursor: pointer;
    transition: all 0.15s;
    border: 1px solid transparent;
}
.stage-pill-done { background: #052e16; border-color: #166534; color: #86efac; }
.stage-pill-current { background: #172554; border-color: #1d4ed8; color: #93c5fd; }
.stage-pill-pending { background: #1e1e1e; color: #6b7280; }

/* ── Recommendation ────────────────────────────── */
.rec-container {
    background: #0f1419;
    border: 1px solid #1e293b;
    border-radius: 12px;
    padding: 2rem;
    max-height: 72vh;
    overflow-y: auto;
    font-family: 'Inter', sans-serif;
    font-size: 0.92rem;
    line-height: 1.7;
    color: #cbd5e1;
}
.rec-container h1 { font-size: 1.4rem; margin-top: 1.5rem; color: #f1f5f9; }
.rec-container h2 { font-size: 1.2rem; margin-top: 1.25rem; border-bottom: 1px solid #1e293b; padding-bottom: 0.5rem; color: #f1f5f9; }
.rec-container h3 { font-size: 1.05rem; margin-top: 1rem; color: #e2e8f0; }
.rec-container table { width: 100%; border-collapse: collapse; margin: 1rem 0; font-size: 0.82rem; }
.rec-container table th { background: #1e293b; padding: 8px 12px; text-align: left; font-weight: 600; border-bottom: 2px solid #334155; color: #f1f5f9; }
.rec-container table td { padding: 8px 12px; border-bottom: 1px solid #1e293b; }
.rec-container table tr:hover td { background: rgba(59, 130, 246, 0.05); }
.rec-container code { background: #1e293b; padding: 2px 6px; border-radius: 4px; font-size: 0.85em; color: #93c5fd; }
.rec-container ul, .rec-container ol { padding-left: 1.5rem; }
.rec-container li { margin-bottom: 0.3rem; }
.rec-container strong { color: #f1f5f9; }

/* ── Download Button ───────────────────────────── */
.download-btn {
    display: inline-flex;
    align-items: center;
    gap: 0.4rem;
    padding: 0.4rem 1rem;
    border-radius: 8px;
    background: #1e293b;
    color: #94a3b8;
    border: 1px solid #334155;
    font-size: 0.8rem;
    font-weight: 500;
    cursor: pointer;
    transition: all 0.15s;
    text-decoration: none;
}
.download-btn:hover { background: #334155; color: #f1f5f9; border-color: #475569; }

/* ── Metric Card ───────────────────────────────── */
.metric-card {
    background: #0f1419;
    border: 1px solid #1e293b;
    border-radius: 10px;
    padding: 1rem 1.25rem;
    text-align: center;
}
.metric-value { font-size: 1.75rem; font-weight: 700; color: #f1f5f9; }
.metric-label { font-size: 0.75rem; color: #64748b; text-transform: uppercase; letter-spacing: 0.05em; margin-top: 0.25rem; }

/* ── Scrollable Right Pane ─────────────────────── */
.right-pane {
    max-height: 82vh;
    overflow-y: auto;
    padding-right: 0.5rem;
}
.right-pane::-webkit-scrollbar { width: 6px; }
.right-pane::-webkit-scrollbar-thumb { background: #334155; border-radius: 3px; }
.right-pane::-webkit-scrollbar-track { background: transparent; }

/* ── PDF Viewer ────────────────────────────────── */
.pdf-viewer {
    width: 100%;
    height: 70vh;
    border: 1px solid #1e293b;
    border-radius: 8px;
}
</style>
"""

st.markdown(_CSS, unsafe_allow_html=True)

# KaTeX JS for math rendering
st.markdown("""
<link rel="stylesheet" href="https://cdn.jsdelivr.net/npm/katex@0.16.9/dist/katex.min.css">
<script defer src="https://cdn.jsdelivr.net/npm/katex@0.16.9/dist/katex.min.js"></script>
<script defer src="https://cdn.jsdelivr.net/npm/katex@0.16.9/dist/contrib/auto-render.min.js"
    onload="renderMathInElement(document.body, {
        delimiters: [
            {left: '$$', right: '$$', display: true},
            {left: '$', right: '$', display: false}
        ]
    });"></script>
""", unsafe_allow_html=True)


# ═══════════════════════════════════════════════════════════════════════════
# Session state
# ═══════════════════════════════════════════════════════════════════════════

def _init_state():
    defaults = {
        "authenticated": False,
        "token": "",
        "api_url": "http://localhost:8100",
        "selected_run": None,
        "selected_stage": None,
        "selected_file": None,
        "page": "runs",
        "_token_info_cache": None,
        "_pdf_preview_slug": None,
    }
    for key, val in defaults.items():
        if key not in st.session_state:
            st.session_state[key] = val

_init_state()


def get_client() -> APIClient:
    return APIClient(
        base_url=st.session_state["api_url"],
        token=st.session_state["token"],
    )


# ═══════════════════════════════════════════════════════════════════════════
# Helpers
# ═══════════════════════════════════════════════════════════════════════════

def _esc(text: str) -> str:
    """HTML-escape text to prevent raw tags from leaking into the page."""
    return html_mod.escape(str(text)) if text else ""


def status_badge(s: str) -> str:
    css = {
        "completed": "badge-completed", "running": "badge-running",
        "failed": "badge-failed", "created": "badge-created",
        "continued": "badge-continued",
    }.get(s, "badge-created")
    return f'<span class="badge {css}">{_esc(s)}</span>'


STAGE_META = {
    "01_search": ("🔍", "Search & Retrieve", "Querying S2 + arXiv, deduplicating & filtering"),
    "02_rerank": ("📊", "Tiered Reranking", "LLM-scored relevance ranking with rationales"),
    "03_select": ("✅", "Paper Selection", "Final paper set selected by LLM judge"),
    "04_download": ("📥", "PDF Download", "Downloading & extracting full-text PDFs"),
    "05_analysis": ("🧠", "Deep Analysis", "Forensic 2-pass taxonomy critique per paper"),
    "06_recommend": ("🎯", "Recommendation", "Trust ranking, experimental plan, progress.md"),
    "07_continuation": ("🔄", "Continuation", "Agentic next-step planning"),
}

STAGE_ORDER = [
    "01_search", "02_rerank", "03_select",
    "04_download", "05_analysis", "06_recommend",
    "07_continuation",
]


def stage_label(key: str) -> str:
    m = STAGE_META.get(key)
    return f"{m[0]} {m[1]}" if m else key


def arxiv_link(arxiv_id: str | None) -> str:
    if not arxiv_id:
        return ""
    return f"https://arxiv.org/abs/{arxiv_id}"


def s2_link(paper_id: str | None) -> str:
    if not paper_id:
        return ""
    clean = paper_id.replace("s2:", "")
    return f"https://www.semanticscholar.org/paper/{clean}"


def _download_link(content: str, filename: str, label: str = "⬇ Download") -> str:
    b64 = base64.b64encode(content.encode("utf-8")).decode()
    return (
        f'<a class="download-btn" href="data:text/markdown;base64,{b64}" '
        f'download="{_esc(filename)}">{_esc(label)}</a>'
    )


def _verdict_class(verdict: str) -> str:
    v = verdict.lower()
    if "reject" in v:
        return "verdict-reject"
    if "borderline" in v or "weak" in v:
        return "verdict-borderline"
    return "verdict-accept"


# ═══════════════════════════════════════════════════════════════════════════
# LOGIN
# ═══════════════════════════════════════════════════════════════════════════

def render_login():
    st.markdown("")
    _, center, _ = st.columns([1, 2, 1])
    with center:
        st.markdown("# 🔬 ResXiv")
        st.markdown("##### Research Intelligence Platform")
        st.markdown("---")

        api_url = st.text_input(
            "API Endpoint",
            value=st.session_state["api_url"],
        )
        token = st.text_input(
            "API Token",
            type="password",
            placeholder="rxv_...",
        )

        if st.button("Sign In", type="primary", use_container_width=True):
            if not token:
                st.error("Please enter a token")
                return
            st.session_state["api_url"] = api_url
            st.session_state["token"] = token
            client = get_client()
            try:
                info = client.token_info()
                st.session_state["authenticated"] = True
                st.session_state["_token_info_cache"] = info
                st.rerun()
            except APIError as e:
                st.error("Invalid token" if e.status_code == 401 else f"API error: {e.detail}")
            except Exception as e:
                st.error(f"Connection failed: {e}")


# ═══════════════════════════════════════════════════════════════════════════
# SIDEBAR
# ═══════════════════════════════════════════════════════════════════════════

def render_sidebar():
    with st.sidebar:
        st.markdown("### 🔬 ResXiv")
        st.caption("Research Intelligence Platform")

        client = get_client()
        try:
            info = client.token_info()
            st.session_state["_token_info_cache"] = info
        except Exception:
            info = st.session_state.get("_token_info_cache")

        if info:
            remaining = info["remaining_runs"]
            total = info["max_runs"]
            pct = remaining / total if total > 0 else 0
            st.progress(pct, text=f"{remaining}/{total} runs remaining")
        else:
            st.caption("Token info unavailable")

        st.markdown("---")

        if st.button("📋  All Runs", use_container_width=True):
            st.session_state["page"] = "runs"
            st.session_state["selected_run"] = None
            st.session_state["selected_stage"] = None
            st.rerun()

        if st.button("➕  New Run", use_container_width=True):
            st.session_state["page"] = "new_run"
            st.rerun()

        st.markdown("---")

        if st.button("🚪  Sign Out", use_container_width=True):
            for key in list(st.session_state.keys()):
                del st.session_state[key]
            st.rerun()


# ═══════════════════════════════════════════════════════════════════════════
# RUN LIST
# ═══════════════════════════════════════════════════════════════════════════

def render_run_list():
    st.markdown("# 📋 Pipeline Runs")

    client = get_client()
    try:
        data = client.list_runs(limit=50)
    except APIError as e:
        st.error(f"Failed to load runs: {e.detail}")
        return

    runs = data.get("runs", [])
    if not runs:
        st.info("No runs yet. Click **➕ New Run** to start one.")
        return

    for run in runs:
        run_id = run["run_id"]
        short_id = run_id[:8]
        s = run.get("status", "created")
        badge_html = status_badge(s)
        brief = _esc(run.get("brief_summary", "")[:100]) or "No description"
        stages_done = len(run.get("completed_stages", []))
        papers = run.get("paper_count", 0)
        created = run.get("created_at", "")[:16].replace("T", " ")

        st.markdown("\n".join([
            '<div class="run-card">',
            '<div style="display:flex;justify-content:space-between;align-items:center;">',
            '<div>',
            f'<span style="font-weight:600;font-size:1rem;color:#f1f5f9;">{brief}</span>',
            f'<span style="margin-left:0.75rem;">{badge_html}</span>',
            '</div>',
            f'<span style="font-size:0.75rem;color:#64748b;"><code>{short_id}</code> · {created}</span>',
            '</div>',
            '<div style="margin-top:0.4rem;font-size:0.8rem;color:#94a3b8;">',
            f'📄 {papers} papers &nbsp;·&nbsp; 🔄 {stages_done}/7 stages',
            '</div>',
            '</div>',
        ]), unsafe_allow_html=True)

        if st.button("Open →", key=f"view_{run_id}"):
            st.session_state["selected_run"] = run_id
            st.session_state["page"] = "run_detail"
            st.session_state["selected_stage"] = None
            st.session_state["selected_file"] = None
            st.rerun()


# ═══════════════════════════════════════════════════════════════════════════
# NEW RUN
# ═══════════════════════════════════════════════════════════════════════════

def render_new_run():
    st.markdown("# ➕ New Pipeline Run")
    st.markdown("Describe your research problem. The pipeline will find, analyse, "
                "and rank papers, then generate an experimental plan.")
    st.markdown("---")

    with st.form("new_run_form"):
        system_desc = st.text_area(
            "System Description *",
            placeholder="Real-time crowd counting system using CSRNet on ShanghaiTech...",
        )
        col1, col2 = st.columns(2)
        with col1:
            metric = st.text_input("Primary Metric *", placeholder="MAE")
            current = st.number_input("Current Value", value=0.0, step=0.1)
            dataset = st.text_input("Dataset *", placeholder="ShanghaiTech Part A")
            method = st.text_input("Current Method", placeholder="CSRNet")
        with col2:
            target = st.number_input("Target Value", value=0.0, step=0.1)
            timeline = st.number_input("Timeline (days)", value=14, min_value=1)
            hardware = st.text_input("Hardware", placeholder="1x A100 80GB")
            library = st.text_input("Library / Framework", placeholder="PyTorch 2.1")

        domain = st.text_input("Research Domain", placeholder="computer_vision")

        with st.expander("Additional context (optional)"):
            tried = st.text_area("What has been tried so far")
            prior_results = st.text_area("Prior results")
            failure = st.text_input("Failure condition")

        submitted = st.form_submit_button(
            "🚀  Launch Pipeline", type="primary", use_container_width=True,
        )

        if submitted:
            if not system_desc or not metric or not dataset:
                st.error("System Description, Primary Metric, and Dataset are required.")
                return

            client = get_client()
            brief = {
                "system_description": system_desc,
                "primary_metric": metric,
                "current_value": current,
                "target_value": target,
                "dataset": dataset,
                "tried_so_far": tried,
                "prior_results": prior_results,
                "hardware": hardware,
                "timeline_days": timeline,
                "failure_condition": failure,
                "current_method": method,
                "current_library": library,
                "domain": domain,
            }

            try:
                result = client.create_run(brief)
                st.session_state["selected_run"] = result["run_id"]
                st.session_state["page"] = "run_detail"
                st.session_state["selected_stage"] = None
                st.session_state["selected_file"] = None
                st.rerun()
            except APIError as e:
                st.error(f"Failed to create run: {e.detail}")
            except Exception as e:
                st.error(f"Connection error: {e}")


# ═══════════════════════════════════════════════════════════════════════════
# RUN DETAIL — fixed left nav + independently scrollable right pane
# ═══════════════════════════════════════════════════════════════════════════

def render_run_detail():
    run_id = st.session_state.get("selected_run")
    if not run_id:
        st.warning("No run selected.")
        if st.button("← Back"):
            st.session_state["page"] = "runs"
            st.rerun()
        return

    client = get_client()
    try:
        run_data = client.get_run(run_id)
    except APIError as e:
        st.error(f"Failed to load run: {e.detail}")
        if st.button("← Back"):
            st.session_state["page"] = "runs"
            st.rerun()
        return

    manifest = run_data.get("manifest", {})
    stages = run_data.get("stages", {})
    brief = run_data.get("brief")
    run_status = manifest.get("status", "unknown")
    is_running = run_status in ("created", "running")

    # ── Header ──
    short_id = run_id[:8]
    badge_html = status_badge(run_status)
    brief_summary = ""
    if brief:
        b = brief.get("brief", brief)
        brief_summary = b.get("system_description", "")[:120]

    st.markdown(f"# {_esc(brief_summary) or f'Run {short_id}'}")
    st.markdown(f"<code>{short_id}</code>&nbsp;&nbsp;{badge_html}", unsafe_allow_html=True)

    # Running banner
    if is_running:
        current_stage = manifest.get("current_stage", "")
        completed = manifest.get("completed_stages", [])
        name = STAGE_META.get(current_stage, ("", "Starting...", ""))[1] if current_stage else "Initializing..."
        st.progress(len(completed) / 7.0, text=f"⏳ {name} ({len(completed)}/7 stages)")
        st.caption("Auto-refreshing every 4 seconds. Run continues even if you close this page.")

    # ── Metrics Row ──
    completed_stages = manifest.get("completed_stages", [])
    m1, m2, m3, m4 = st.columns(4)
    with m1:
        st.markdown(
            f'<div class="metric-card"><div class="metric-value">{_esc(run_status.upper())}</div>'
            f'<div class="metric-label">Status</div></div>',
            unsafe_allow_html=True,
        )
    with m2:
        st.markdown(
            f'<div class="metric-card"><div class="metric-value">{manifest.get("paper_count", 0)}</div>'
            f'<div class="metric-label">Papers</div></div>',
            unsafe_allow_html=True,
        )
    with m3:
        st.markdown(
            f'<div class="metric-card"><div class="metric-value">{len(completed_stages)}/7</div>'
            f'<div class="metric-label">Stages</div></div>',
            unsafe_allow_html=True,
        )
    with m4:
        st.markdown(
            f'<div class="metric-card"><div class="metric-value">{manifest.get("continuation_count", 0)}</div>'
            f'<div class="metric-label">Continuations</div></div>',
            unsafe_allow_html=True,
        )

    if manifest.get("error"):
        with st.expander("❌ Error Details", expanded=True):
            st.code(manifest["error"], language="text")

    st.markdown("---")

    # ── 2-Pane Layout — left: sticky nav, right: scrollable content ──
    left, right = st.columns([1, 3.5])

    with left:
        st.markdown("#### Stages")

        sel = st.session_state.get("selected_stage")
        if st.button("📄  Research Brief", key="nav_brief", use_container_width=True,
                      type="primary" if sel == "_brief" else "secondary"):
            st.session_state["selected_stage"] = "_brief"
            st.rerun()

        for sk in STAGE_ORDER:
            icon, label, _ = STAGE_META[sk]
            si = stages.get(sk, {})
            done = si.get("completed", False)
            fcount = len(si.get("files", []))
            is_current = is_running and manifest.get("current_stage") == sk

            if done:
                prefix = "✅"
            elif is_current:
                prefix = "⏳"
            else:
                prefix = "⬜"

            btn_label = f"{prefix} {label}"
            if fcount:
                btn_label += f"  ({fcount})"

            if st.button(btn_label, key=f"nav_{sk}", use_container_width=True,
                          type="primary" if sel == sk else "secondary"):
                st.session_state["selected_stage"] = sk
                st.rerun()

        st.markdown("---")

        if st.button("📝  Pipeline Log", key="nav_log", use_container_width=True):
            st.session_state["selected_stage"] = "_log"
            st.rerun()

        if not is_running:
            st.markdown("---")
            st.markdown("##### 🔄 Continue")
            st.caption("⚠️ Paste the **progress document** from the previous run to enable continuation.")
            cont_context = st.text_area(
                "Progress document (required)",
                placeholder="Paste the progress.md or notes from the previous run here…",
                height=120,
                key="cont_context_input",
            )
            has_context = bool(cont_context and cont_context.strip())
            if st.button(
                "🔄  Continue Run",
                key="nav_continue",
                use_container_width=True,
                disabled=not has_context,
            ):
                try:
                    result = client.continue_run(run_id, brief_override=cont_context.strip())
                    st.success(f"Continuation #{result['continuation_number']} — {result['decision']}")
                    st.rerun()
                except APIError as e:
                    st.error(f"Failed: {e.detail}")
            if not has_context:
                st.info("Provide a progress document above to unlock continuation.", icon="🔒")

    # ── Right pane — wrapped in scrollable container ──
    with right:
        # Open a scrollable wrapper via Streamlit container
        _container = st.container(height=720)
        with _container:
            selected = st.session_state.get("selected_stage")

            if selected == "_brief":
                _render_brief(brief)
            elif selected == "_log":
                _render_pipeline_log(run_id)
            elif selected == "01_search":
                _render_search(client, run_id, stages)
            elif selected == "02_rerank":
                _render_rerank(client, run_id, stages)
            elif selected == "03_select":
                _render_select(client, run_id, stages)
            elif selected == "04_download":
                _render_download(client, run_id, stages)
            elif selected == "05_analysis":
                _render_analysis(client, run_id, stages)
            elif selected == "06_recommend":
                _render_recommend(client, run_id, stages)
            elif selected:
                _render_stage_generic(client, run_id, selected, stages)
            else:
                if is_running:
                    _render_live_overview(manifest, stages)
                else:
                    _render_run_overview(client, run_id, manifest, stages)

    # Auto-refresh
    if is_running:
        import time
        time.sleep(4)
        st.rerun()


# ═══════════════════════════════════════════════════════════════════════════
# STAGE RENDERERS
# ═══════════════════════════════════════════════════════════════════════════

def _render_brief(brief: Optional[Dict[str, Any]]):
    st.markdown("### 📄 Research Brief")
    if not brief:
        st.warning("No brief data available.")
        return

    b = brief.get("brief", brief)

    st.markdown(f"**{_esc(b.get('system_description', ''))}**")
    st.markdown("---")

    c1, c2 = st.columns(2)
    with c1:
        st.markdown(f"🎯 **Metric:** {_esc(b.get('primary_metric', 'N/A'))}")
        st.markdown(f"📊 **Current:** {b.get('current_value', 'N/A')} → **Target:** {b.get('target_value', 'N/A')}")
        st.markdown(f"📁 **Dataset:** {_esc(b.get('dataset', 'N/A'))}")
        st.markdown(f"🧪 **Method:** {_esc(b.get('current_method', 'N/A'))}")
    with c2:
        st.markdown(f"📦 **Library:** {_esc(b.get('current_library', 'N/A'))}")
        st.markdown(f"🖥️ **Hardware:** {_esc(b.get('hardware', 'N/A'))}")
        st.markdown(f"⏱️ **Timeline:** {b.get('timeline_days', 'N/A')} days")
        st.markdown(f"🔬 **Domain:** {_esc(b.get('domain', 'N/A'))}")

    if b.get("tried_so_far"):
        with st.expander("What has been tried"):
            st.markdown(b["tried_so_far"])
    if b.get("prior_results"):
        with st.expander("Prior results"):
            st.markdown(b["prior_results"])
    if b.get("failure_condition"):
        st.markdown(f"⚠️ **Failure condition:** {_esc(b['failure_condition'])}")


def _render_search(client: APIClient, run_id: str, stages: dict):
    si = stages.get("01_search", {})
    files = [f["name"] for f in si.get("files", [])]
    st.markdown("### 🔍 Search & Retrieve")

    # Queries
    if "queries.json" in files:
        try:
            data = client.get_stage_file(run_id, "01_search", "queries.json")
            queries = data.get("content", [])
            if queries:
                st.markdown(f"**{len(queries)} search queries generated**")
                for q in queries:
                    st.markdown(f'- `{_esc(q.get("type", ""))}` — {_esc(q.get("text", ""))}')
                    if q.get("rationale"):
                        st.caption(f"  ↳ {q['rationale']}")
        except Exception:
            pass

    st.markdown("---")

    # Candidates
    if "candidates.json" in files:
        try:
            data = client.get_stage_file(run_id, "01_search", "candidates.json")
            candidates = data.get("content", [])
            if candidates:
                st.markdown(f"**{len(candidates)} candidate papers** found across Semantic Scholar & arXiv")
                _render_paper_list(candidates, show_score=False, max_items=30)
        except Exception:
            pass


def _render_rerank(client: APIClient, run_id: str, stages: dict):
    si = stages.get("02_rerank", {})
    files = [f["name"] for f in si.get("files", [])]
    st.markdown("### 📊 Tiered Reranking")

    if "ranked_papers.json" in files:
        try:
            data = client.get_stage_file(run_id, "02_rerank", "ranked_papers.json")
            papers = data.get("content", [])
            if papers:
                st.markdown(f"**{len(papers)} papers** scored and ranked by relevance")
                _render_paper_list(papers, show_score=True, score_key="rerank_score")
        except Exception:
            pass


def _render_select(client: APIClient, run_id: str, stages: dict):
    si = stages.get("03_select", {})
    files = [f["name"] for f in si.get("files", [])]
    st.markdown("### ✅ Paper Selection")

    if "selected_papers.json" in files:
        try:
            data = client.get_stage_file(run_id, "03_select", "selected_papers.json")
            papers = data.get("content", [])
            if papers:
                st.markdown(f"**{len(papers)} papers selected** for download & deep analysis")
                _render_paper_list(
                    papers, show_score=True, score_key="rerank_score", show_abstract=True,
                )
        except Exception:
            pass


def _render_download(client: APIClient, run_id: str, stages: dict):
    si = stages.get("04_download", {})
    files = [f["name"] for f in si.get("files", [])]
    st.markdown("### 📥 PDF Download")

    if "download_manifest.json" in files:
        try:
            data = client.get_stage_file(run_id, "04_download", "download_manifest.json")
            items = data.get("content", [])
            if items:
                ok = sum(1 for i in items if i.get("pdf_downloaded"))
                failed = len(items) - ok
                c1, c2 = st.columns(2)
                with c1:
                    st.metric("✅ Downloaded", ok)
                with c2:
                    st.metric("❌ Failed", failed)

                for item in items:
                    title = _esc(item.get("title", "Unknown"))
                    slug = item.get("slug", "")
                    downloaded = item.get("pdf_downloaded", False)
                    aid = item.get("arxiv_id")
                    link = arxiv_link(aid)

                    icon = "✅" if downloaded else "❌"
                    link_html = ""
                    if link:
                        link_html = f' · <a class="paper-link" href="{link}" target="_blank">arXiv</a>'

                    st.markdown("\n".join([
                        '<div class="paper-card">',
                        f'<div class="paper-title">{icon} {title}</div>',
                        f'<div class="paper-meta"><code>{_esc(slug)}</code>{link_html}</div>',
                        '</div>',
                    ]), unsafe_allow_html=True)

                    # PDF Preview button
                    if downloaded:
                        if st.button(f"📄 Preview PDF", key=f"pdf_{slug}"):
                            st.session_state["_pdf_preview_slug"] = slug
                            st.rerun()

                # PDF preview area
                preview_slug = st.session_state.get("_pdf_preview_slug")
                if preview_slug:
                    st.markdown("---")
                    st.markdown(f"#### 📄 PDF Preview: `{preview_slug[:50]}`")
                    api_url = st.session_state["api_url"]
                    token = st.session_state["token"]
                    pdf_url = f"{api_url}/runs/{run_id}/pdf/{preview_slug}?token={token}"
                    import streamlit.components.v1 as components
                    components.iframe(pdf_url, height=700, scrolling=True)
                    if st.button("✕ Close Preview"):
                        st.session_state["_pdf_preview_slug"] = None
                        st.rerun()
        except Exception:
            pass


def _render_analysis(client: APIClient, run_id: str, stages: dict):
    si = stages.get("05_analysis", {})
    files_list = si.get("files", [])
    file_names = [f["name"] for f in files_list]
    st.markdown("### 🧠 Deep Analysis")

    # Load summary
    summary_data = None
    if "analysis_summary.json" in file_names:
        try:
            data = client.get_stage_file(run_id, "05_analysis", "analysis_summary.json")
            summary_data = data.get("content", [])
        except Exception:
            pass

    if summary_data:
        st.markdown(f"**{len(summary_data)} papers** analysed with forensic 2-pass taxonomy critique")
        st.markdown("---")

        for item in summary_data:
            title = _esc(item.get("title", "Unknown"))
            slug = item.get("slug", "")
            summary = item.get("analysis_summary", {})
            signal = _esc(summary.get("signal_quality", ""))
            recommendation = _esc(summary.get("recommendation", ""))
            limitation = _esc(summary.get("top_limitation", ""))

            verdict_cls = _verdict_class(recommendation)

            st.markdown("\n".join([
                '<div class="analysis-card">',
                f'<div class="paper-title">{title}</div>',
                '<div style="margin:0.5rem 0;">',
                f'<span class="analysis-verdict {verdict_cls}">{recommendation}</span>',
                f'<span style="font-size:0.8rem;color:#94a3b8;">Signal: {signal}</span>',
                '</div>',
                f'<div class="paper-abstract">{limitation}</div>',
                '</div>',
            ]), unsafe_allow_html=True)

            # Full analysis in expander
            md_name = f"{slug}.md"
            if md_name in file_names:
                with st.expander(f"📖 Read full analysis — {_esc(item.get('title', '')[:60])}"):
                    try:
                        md_data = client.get_stage_file(run_id, "05_analysis", md_name)
                        content = md_data.get("content", "")
                        if content:
                            # Use st.markdown which natively handles LaTeX $...$
                            st.markdown(content, unsafe_allow_html=True)
                            st.markdown("---")
                            st.markdown(
                                _download_link(content, md_name, f"⬇ Download analysis"),
                                unsafe_allow_html=True,
                            )
                    except Exception:
                        st.info("Could not load full analysis.")
    else:
        md_files = [f for f in file_names if f.endswith(".md")]
        if md_files:
            st.markdown(f"**{len(md_files)} analysis reports**")
            for md_name in sorted(md_files):
                with st.expander(f"📖 {md_name.replace('.md', '').replace('_', ' ').title()}"):
                    try:
                        md_data = client.get_stage_file(run_id, "05_analysis", md_name)
                        content = md_data.get("content", "")
                        if content:
                            st.markdown(content)
                            st.markdown("---")
                            st.markdown(
                                _download_link(content, md_name, "⬇ Download"),
                                unsafe_allow_html=True,
                            )
                    except Exception:
                        pass


def _render_recommend(client: APIClient, run_id: str, stages: dict):
    si = stages.get("06_recommend", {})
    files_list = si.get("files", [])
    file_names = [f["name"] for f in files_list]
    st.markdown("### 🎯 Research Recommendation")

    if "recommendation.md" in file_names:
        try:
            data = client.get_stage_file(run_id, "06_recommend", "recommendation.md")
            content = data.get("content", "")
            if content:
                st.markdown(
                    _download_link(content, "recommendation.md", "⬇ Download Recommendation (.md)"),
                    unsafe_allow_html=True,
                )
                st.markdown("")

                # Render recommendation in a native Streamlit container
                # Use st.container with custom CSS for scrollable area
                with st.container(height=600):
                    st.markdown(content, unsafe_allow_html=True)
        except Exception as e:
            st.error(f"Could not load recommendation: {e}")

    st.markdown("")


def _render_stage_generic(client: APIClient, run_id: str, stage: str, stages: dict):
    si = stages.get(stage, {})
    files_list = si.get("files", [])
    file_names = [f["name"] for f in files_list]
    label = stage_label(stage)
    st.markdown(f"### {label}")

    if not file_names:
        st.info("No files in this stage yet.")
        return

    for fname in sorted(file_names):
        with st.expander(f"📄 {fname}"):
            try:
                data = client.get_stage_file(run_id, stage, fname)
                content = data.get("content", "")
                content_type = data.get("content_type", "text")

                if content_type == "markdown":
                    st.markdown(content)
                    st.markdown("---")
                    st.markdown(
                        _download_link(content, fname, "⬇ Download"),
                        unsafe_allow_html=True,
                    )
                elif content_type == "json":
                    st.json(content)
                else:
                    st.code(content, language="text")
            except Exception:
                st.info("Could not load file.")


# ═══════════════════════════════════════════════════════════════════════════
# OVERVIEW PANELS
# ═══════════════════════════════════════════════════════════════════════════

def _render_live_overview(manifest: dict, stages: dict):
    st.markdown("### 🔄 Pipeline Progress")

    current = manifest.get("current_stage", "")
    completed = manifest.get("completed_stages", [])

    for sk in STAGE_ORDER:
        icon, label, desc = STAGE_META[sk]
        si = stages.get(sk, {})
        fcount = len(si.get("files", []))

        if sk in completed:
            st.markdown(
                f'<div class="stage-pill stage-pill-done">✅ <strong>{label}</strong>'
                f'<span style="margin-left:auto;font-size:0.75rem;">{fcount} files</span></div>',
                unsafe_allow_html=True,
            )
        elif sk == current:
            st.markdown(
                f'<div class="stage-pill stage-pill-current">⏳ <strong>{label}</strong>'
                f'<span style="margin-left:auto;font-size:0.75rem;">in progress...</span></div>',
                unsafe_allow_html=True,
            )
        else:
            st.markdown(
                f'<div class="stage-pill stage-pill-pending">⬜ {label}'
                f'<span style="margin-left:auto;font-size:0.75rem;">{desc}</span></div>',
                unsafe_allow_html=True,
            )

    st.markdown("---")
    st.caption("The pipeline runs in the background. You can navigate away and return anytime.")


def _render_run_overview(client: APIClient, run_id: str, manifest: dict, stages: dict):
    st.markdown("### 📊 Run Overview")
    st.caption("Select a stage on the left to view detailed data.")
    st.markdown("---")

    completed = manifest.get("completed_stages", [])
    for sk in STAGE_ORDER:
        icon, label, desc = STAGE_META[sk]
        si = stages.get(sk, {})
        fcount = len(si.get("files", []))
        done = sk in completed

        if done:
            st.markdown(f"✅ **{label}** — {fcount} file(s)")
        else:
            st.markdown(f"⬜ {label}")

    # Quick analysis summary
    if "05_analysis" in completed:
        st.markdown("---")
        st.markdown("#### Analysis Verdicts")
        try:
            data = client.get_stage_file(run_id, "05_analysis", "analysis_summary.json")
            items = data.get("content", [])
            for item in items:
                title = _esc(item.get("title", ""))
                summary = item.get("analysis_summary", {})
                rec = _esc(summary.get("recommendation", ""))
                verdict_cls = _verdict_class(rec)
                st.markdown(
                    f'<span class="analysis-verdict {verdict_cls}">{rec}</span> {title}',
                    unsafe_allow_html=True,
                )
        except Exception:
            pass


def _render_pipeline_log(run_id: str):
    st.markdown("### 📝 Pipeline Log")
    client = get_client()
    try:
        content = client.get_pipeline_log(run_id)
        if content:
            lines = content.strip().splitlines()
            if len(lines) > 150:
                st.caption(f"Showing last 150 of {len(lines)} lines")
                content = "\n".join(lines[-150:])
            st.code(content, language="text")
        else:
            st.info("Pipeline log is empty — the pipeline may not have started yet.")
    except Exception:
        st.info("Pipeline log not available yet.")


# ═══════════════════════════════════════════════════════════════════════════
# PAPER CARD RENDERER — all text HTML-escaped to prevent tag leaking
# ═══════════════════════════════════════════════════════════════════════════

def _render_paper_list(
    papers: List[Dict[str, Any]],
    show_score: bool = False,
    score_key: str = "rerank_score",
    show_abstract: bool = False,
    max_items: int = 50,
):
    for i, p in enumerate(papers[:max_items]):
        title = _esc(p.get("title", "Unknown"))
        year = p.get("year", "")
        citations = p.get("citation_count", 0)
        abstract = p.get("abstract", "") or ""
        aid = p.get("arxiv_id")
        pid = p.get("paper_id")
        score = p.get(score_key) if show_score else None
        rationale = p.get("rerank_rationale", "") or ""

        # Links
        links = []
        if aid:
            links.append(
                f'<a class="paper-link" href="{arxiv_link(aid)}" target="_blank">📄 arXiv:{_esc(aid)}</a>'
            )
        if pid:
            links.append(
                f'<a class="paper-link" href="{s2_link(pid)}" target="_blank">🔬 Semantic Scholar</a>'
            )
        link_html = " &nbsp;·&nbsp; ".join(links)

        # Tags
        tags = []
        if score is not None:
            tags.append(f'<span class="paper-tag paper-tag-score">Score: {score}</span>')
        if year:
            tags.append(f'<span class="paper-tag">{year}</span>')
        if citations:
            tags.append(
                f'<span class="paper-tag paper-tag-citations">🔗 {citations} citations</span>'
            )
        tags_html = "".join(tags)

        # Abstract — always HTML-escaped
        abstract_html = ""
        if show_abstract and abstract:
            abstract_html = f'<div class="paper-abstract">{_esc(abstract)}</div>'
        elif abstract and len(abstract) > 10:
            preview = abstract[:250] + ("…" if len(abstract) > 250 else "")
            abstract_html = f'<div class="paper-abstract" style="color:#64748b;">{_esc(preview)}</div>'

        # Rationale — HTML-escaped to prevent tag leak
        rationale_html = ""
        if rationale:
            rationale_html = f'<div class="rationale-text">💡 {_esc(rationale)}</div>'

        # Build HTML via join — NO indented interpolation (4-space indent = Markdown code block)
        card_parts = [
            '<div class="paper-card">',
            f'<div class="paper-title">{i + 1}. {title}</div>',
            f'<div class="paper-meta">{link_html}</div>',
            f'<div class="paper-badges">{tags_html}</div>',
        ]
        if abstract_html:
            card_parts.append(abstract_html)
        if rationale_html:
            card_parts.append(rationale_html)
        card_parts.append('</div>')
        st.markdown("\n".join(card_parts), unsafe_allow_html=True)


# ═══════════════════════════════════════════════════════════════════════════
# MARKDOWN → HTML (for recommendation container)
# ═══════════════════════════════════════════════════════════════════════════

def _md_to_html(md_text: str) -> str:
    """Convert markdown to HTML, preserving LaTeX math delimiters for KaTeX."""
    try:
        import markdown
        # Protect LaTeX expressions from markdown processing
        protected = md_text
        latex_blocks = []

        # Protect display math $$...$$
        def _protect_display(m):
            idx = len(latex_blocks)
            latex_blocks.append(m.group(0))
            return f"LATEXBLOCK{idx}ENDLATEX"
        protected = re.sub(r'\$\$(.+?)\$\$', _protect_display, protected, flags=re.DOTALL)

        # Protect inline math $...$  (but not $$)
        def _protect_inline(m):
            idx = len(latex_blocks)
            latex_blocks.append(m.group(0))
            return f"LATEXBLOCK{idx}ENDLATEX"
        protected = re.sub(r'(?<!\$)\$(?!\$)(.+?)(?<!\$)\$(?!\$)', _protect_inline, protected)

        html = markdown.markdown(
            protected,
            extensions=["tables", "fenced_code", "toc", "nl2br"],
        )

        # Restore LaTeX
        for i, block in enumerate(latex_blocks):
            html = html.replace(f"LATEXBLOCK{i}ENDLATEX", block)

        return html
    except ImportError:
        # Fallback: basic conversion
        h = md_text
        h = re.sub(r"^---\n.*?\n---\n", "", h, flags=re.DOTALL)
        h = re.sub(r"^### (.+)$", r"<h3>\1</h3>", h, flags=re.MULTILINE)
        h = re.sub(r"^## (.+)$", r"<h2>\1</h2>", h, flags=re.MULTILINE)
        h = re.sub(r"^# (.+)$", r"<h1>\1</h1>", h, flags=re.MULTILINE)
        h = re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", h)
        h = re.sub(r"\*(.+?)\*", r"<em>\1</em>", h)
        h = re.sub(r"`(.+?)`", r"<code>\1</code>", h)
        h = h.replace("\n\n", "<br><br>")
        return h


# ═══════════════════════════════════════════════════════════════════════════
# MAIN
# ═══════════════════════════════════════════════════════════════════════════

def main():
    if not st.session_state["authenticated"]:
        render_login()
        return

    render_sidebar()

    page = st.session_state.get("page", "runs")
    if page == "runs":
        render_run_list()
    elif page == "new_run":
        render_new_run()
    elif page == "run_detail":
        render_run_detail()
    else:
        render_run_list()


if __name__ == "__main__":
    main()
else:
    main()
