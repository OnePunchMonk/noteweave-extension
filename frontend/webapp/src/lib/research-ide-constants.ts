// Static lookup tables and config for the Research IDE.
import type { ComponentType } from "react";
import { BookOpen, FileText, FlaskConical, FileCode, FileType } from "lucide-react";

export const MODELS = [
  { id: "claude-opus-4-8",   label: "Claude Opus 4.8",   desc: "Strongest Claude" },
  { id: "claude-sonnet-4-6", label: "Claude Sonnet 4.6", desc: "Long context (1M)" },
  { id: "claude-haiku-4-5",  label: "Claude Haiku 4.5",  desc: "Fastest Claude" },
  { id: "gpt-5.5",           label: "GPT-5.5",            desc: "Strongest OpenAI" },
  { id: "gpt-5.4",           label: "GPT-5.4",            desc: "Balanced default" },
];

export const QUICK_ACTIONS = [
  { id: "lit", label: "Analyse literature", icon: BookOpen,    color: "text-blue-500" },
  { id: "hyp", label: "Create hypothesis",  icon: FileText,    color: "text-emerald-500" },
  { id: "exp", label: "Run experiment",     icon: FlaskConical, color: "text-[#B75D57]" },
];

export const ARTIFACT_TYPE_ICON: Record<string, ComponentType<{ className?: string }>> = {
  markdown: FileText,
  html:     FileCode,
  json:     FileCode,
  text:     FileType,
  pdf:      FileText,
};

// ── Agent display maps ──────────────────────────────────────────────────────────

export const AGENT_LABEL: Record<string, string> = {
  lead: "Thinking", orchestrator: "Thinking",
  scoping: "Clarifying scope", search_sub: "Searching",
  analyze_sub: "Analysing", writer_sub: "Writing",
  exploration: "Exploring",
};
export const AGENT_DOT_COLOR: Record<string, string> = {
  lead: "bg-[#B75D57]", orchestrator: "bg-[#B75D57]",
  scoping: "bg-amber-500", search_sub: "bg-blue-500",
  analyze_sub: "bg-purple-500", writer_sub: "bg-emerald-500",
  exploration: "bg-teal-500",
};
export const AGENT_COLOR: Record<string, string> = {
  lead: "text-[#B75D57]", orchestrator: "text-[#B75D57]",
  scoping: "text-amber-600", search_sub: "text-blue-600",
  analyze_sub: "text-purple-600", writer_sub: "text-emerald-600",
  exploration: "text-teal-600",
};
// Tool name → human label shown in status pill
export const TOOL_LABEL: Record<string, string> = {
  search_papers_v2: "Searching papers",
  download_and_read: "Downloading paper",
  write_file: "Saving file",
  write_file_binary: "Saving PDF",
  fetch_pdf: "Fetching PDF",
  deep_analysis: "Deep analysis",
  finalize_scope: "Scope finalised",
  chat: "Composing reply",
  ask_user_batch: "Asking questions",
  ask_user: "Asking questions",
};
export const WAIT_PHRASES: Record<string, string[]> = {
  lead:        ["Thinking…", "Planning research…", "Brewing thoughts…", "Locked in…"],
  orchestrator:["Thinking…", "Planning research…", "Locked in…"],
  scoping:     ["Scoping the problem…", "Clarifying goals…", "Understanding the task…"],
  search_sub:  ["Sweeping arXiv…", "Pinging providers…", "Hunting citations…", "Searching the literature…"],
  analyze_sub: ["Reading papers…", "Running deep analysis…", "Reviewing findings…", "Extracting insights…"],
  writer_sub:  ["Drafting the plan…", "Synthesising findings…", "Writing up results…"],
  exploration: ["Exploring…", "Mapping the space…"],
};
