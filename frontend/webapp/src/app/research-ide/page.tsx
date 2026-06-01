"use client";

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import * as DropdownMenu from "@radix-ui/react-dropdown-menu";
import * as Tooltip from "@radix-ui/react-tooltip";
import * as Avatar from "@radix-ui/react-avatar";
import * as Separator from "@radix-ui/react-separator";
import * as ScrollArea from "@radix-ui/react-scroll-area";
import * as Dialog from "@radix-ui/react-dialog";
import {
  PanelLeft, PanelRight, PenSquare, Search, MessageSquare, ChevronDown,
  Plus, Pencil, Mic, ArrowUp, Sparkles, FileText, FlaskConical, BookOpen,
  Copy, MoreHorizontal, X, ChevronRight, FileCode, FileType, Loader2,
  Settings, CreditCard, HelpCircle, LogOut, Check, Bot, User,
  Brain, Terminal, AlertCircle, CheckCircle2, Lock, Square,
  FolderOpen, Upload, Image, Database, FileSymlink, Trash2,
  ShieldAlert, ShieldCheck, Clock, ChevronUp, File, Key, Star,
} from "lucide-react";
import { useRouter } from "next/navigation";
import NextImage from "next/image";
import { useAuth } from "@/lib/auth-context";
import ReactMarkdown from "react-markdown";
import remarkGfm from "remark-gfm";
import {
  listWorkspaces, createWorkspace,
  listChats, createChat, updateChat, deleteChat,
  listArtifacts, getArtifact, upsertArtifact, deleteArtifact, listMessages,
  getByokStatus, saveByok,
  type ChatMessage,
  listAssets, uploadAsset, deleteAsset, assetContentUrl,
  searchChats,
  type Workspace, type Chat, type ArtifactMeta, type ArtifactFull,
  type WorkspaceAsset, type AssetType, type ChatSearchResult,
} from "@/lib/api";
import { useAgentSocket, type AgentMessage, type SocketStatus } from "@/lib/use-agent-socket";
import { cn } from "@/lib/utils";

const uuidv4 = () => crypto.randomUUID();

// ── Constants ──────────────────────────────────────────────────────────────────

const MODELS = [
  { id: "claude-opus-4-8",   label: "Claude Opus 4.8",   desc: "Strongest Claude" },
  { id: "claude-sonnet-4-6", label: "Claude Sonnet 4.6", desc: "Long context (1M)" },
  { id: "claude-haiku-4-5",  label: "Claude Haiku 4.5",  desc: "Fastest Claude" },
  { id: "gpt-5.5",           label: "GPT-5.5",            desc: "Strongest OpenAI" },
  { id: "gpt-5.4",           label: "GPT-5.4",            desc: "Balanced default" },
];

const QUICK_ACTIONS = [
  { id: "lit", label: "Analyse literature", icon: BookOpen,    color: "text-blue-500" },
  { id: "hyp", label: "Create hypothesis",  icon: FileText,    color: "text-emerald-500" },
  { id: "exp", label: "Run experiment",     icon: FlaskConical, color: "text-[#B75D57]" },
];

const ARTIFACT_TYPE_ICON: Record<string, React.ComponentType<{ className?: string }>> = {
  markdown: FileText,
  html:     FileCode,
  json:     FileCode,
  text:     FileType,
  pdf:      FileText,
};

function artifactIcon(type: string) {
  return ARTIFACT_TYPE_ICON[type] ?? FileText;
}

// Derive a human-readable label from a slug/title.
// "sessions_web_..._papers_moonshine_..._paper.pdf" → "Moonshine … · PDF"
// "papers_moonshine_..._analysis.md" → "Moonshine … · Analysis"
function artifactLabel(slug: string, title: string | null): string {
  // Strip session prefix
  const s = slug.replace(/^sessions_web_[a-f0-9]+_/, "");
  // Paper sub-file pattern
  const paperMatch = s.match(/^papers_(.+?)_(paper\.pdf|analysis\.md|metadata\.json)$/);
  if (paperMatch) {
    const paperName = paperMatch[1]
      .replace(/_/g, " ")
      .replace(/\b\w/g, c => c.toUpperCase())
      .slice(0, 40);
    const fileType = paperMatch[2] === "paper.pdf" ? "PDF"
      : paperMatch[2] === "analysis.md" ? "Analysis"
      : "Metadata";
    return `${paperName} · ${fileType}`;
  }
  // Strip UUID suffixes and extension
  const cleaned = (title ?? s)
    .replace(/[_-]?[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}/gi, "")
    .replace(/\.(md|pdf|json)$/, "")
    .replace(/_/g, " ")
    .trim();
  return cleaned || title || slug;
}

// Hide internal agent plumbing files — only context_* and execution_flow are noise
function isUserVisibleArtifact(slug: string) {
  if (slug.includes("_context_") || slug.startsWith("context_")) return false;
  if (slug.includes("execution_flow")) return false;
  // Hide files whose name is just a UUID (internal agent artifacts)
  if (/[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}/.test(slug)) return false;
  return true;
}
function visibleArtifacts(list: ArtifactMeta[]) {
  return list.filter(a => isUserVisibleArtifact(a.slug));
}

function formatBytes(n: number | null | undefined) {
  if (!n) return "";
  if (n < 1024) return `${n} B`;
  if (n < 1024 * 1024) return `${(n / 1024).toFixed(1)} KB`;
  return `${(n / (1024 * 1024)).toFixed(1)} MB`;
}

function relTime(iso: string) {
  const d = (Date.now() - new Date(iso).getTime()) / 1000;
  if (d < 60) return "just now";
  if (d < 3600) return `${Math.floor(d / 60)}m ago`;
  if (d < 86400) return `${Math.floor(d / 3600)}h ago`;
  return `${Math.floor(d / 86400)}d ago`;
}

function initials(name: string) {
  return (name || "?").split(" ").map(w => w[0]).join("").slice(0, 2).toUpperCase();
}

// ── Markdown renderer ──────────────────────────────────────────────────────────

function MarkdownContent({ content }: { content: string }) {
  return (
    <div className="px-5 py-4 prose prose-neutral prose-sm max-w-none
      prose-headings:font-semibold prose-headings:text-neutral-800
      prose-h1:text-xl prose-h2:text-lg prose-h3:text-base
      prose-p:text-neutral-700 prose-p:leading-relaxed
      prose-a:text-[#B75D57] prose-a:no-underline hover:prose-a:underline
      prose-code:bg-neutral-100 prose-code:px-1 prose-code:py-0.5 prose-code:rounded prose-code:text-[12px] prose-code:font-mono prose-code:text-neutral-800
      prose-pre:bg-neutral-900 prose-pre:text-neutral-100 prose-pre:text-[12px]
      prose-blockquote:border-l-[#B75D57] prose-blockquote:text-neutral-500
      prose-li:text-neutral-700
      prose-strong:text-neutral-800
      prose-table:text-sm prose-th:text-neutral-700 prose-td:text-neutral-600
      prose-hr:border-neutral-200">
      <ReactMarkdown remarkPlugins={[remarkGfm]}>{content}</ReactMarkdown>
    </div>
  );
}

// ── Artifact content renderer — picks the right component by type ──────────────

function PdfArtifact({ base64, title, slug }: { base64: string; title: string | null; slug: string }) {
  const blobUrl = useMemo(() => {
    try {
      const binary = atob(base64);
      const bytes = new Uint8Array(binary.length);
      for (let i = 0; i < binary.length; i++) bytes[i] = binary.charCodeAt(i);
      const url = URL.createObjectURL(new Blob([bytes], { type: "application/pdf" }));
      return url;
    } catch { return null; }
  }, [base64]);

  useEffect(() => {
    return () => { if (blobUrl) URL.revokeObjectURL(blobUrl); };
  }, [blobUrl]);

  if (!blobUrl) return <div className="px-5 py-4 text-[13px] text-neutral-400">Could not render PDF.</div>;
  return (
    <iframe
      src={`${blobUrl}#toolbar=1`}
      className="h-full w-full border-0"
      title={title ?? slug}
    />
  );
}

function ArtifactContent({ artifact, slug }: { artifact: ArtifactFull; slug: string }) {
  const { artifact_type, text_content, title } = artifact;

  if (artifact_type === "pdf" && text_content)
    return <PdfArtifact base64={text_content} title={title} slug={slug} />;

  if (artifact_type === "html" && text_content)
    return <iframe srcDoc={text_content} sandbox="allow-scripts" className="h-full w-full border-0" title={title ?? slug} />;

  if (artifact_type === "json" && text_content) {
    try {
      const pretty = JSON.stringify(JSON.parse(text_content), null, 2);
      return <pre className="px-5 py-4 font-mono text-[12px] leading-relaxed text-neutral-700 whitespace-pre-wrap overflow-auto">{pretty}</pre>;
    } catch { /* fall through */ }
  }

  if (text_content) return <MarkdownContent content={text_content} />;
  return <div className="px-5 py-4 text-[13px] text-neutral-400">No content available.</div>;
}

// ── Chat message types ────────────────────────────────────────────────────────

type AskQuestion = {
  id: string; label: string;
  type: "single_select" | "multi_select" | "text" | "textarea";
  options?: string[]; optional?: boolean;
};

type ChatItem =
  | { kind: "user";         text: string; id: string }
  | { kind: "agent_switch"; agent: string; id: string }
  | { kind: "thought";      agent: string; text: string; id: string }
  | { kind: "stream";       agent: string; chunks: string[]; id: string; done: boolean }
  | { kind: "tool_call";    agent: string; tool: string; args: string; result?: string; id: string }
  | { kind: "ask_user";     agent: string; questions: AskQuestion[]; id: string; answered?: boolean }
  | { kind: "permission";   agent: string; tool: string; summary: string; id: string; resolved?: boolean }
  | { kind: "paper_tray";   papers: Map<string, { title: string; percent: number; phase: string }>; id: string }
  | { kind: "done";         message: string; id: string }
  | { kind: "error";        message: string; id: string };

// ── Agent helpers ──────────────────────────────────────────────────────────────

const AGENT_LABEL: Record<string, string> = {
  lead: "Thinking", orchestrator: "Thinking",
  scoping: "Clarifying scope", search_sub: "Searching",
  analyze_sub: "Analysing", writer_sub: "Writing",
  exploration: "Exploring",
};
const AGENT_DOT_COLOR: Record<string, string> = {
  lead: "bg-[#B75D57]", orchestrator: "bg-[#B75D57]",
  scoping: "bg-amber-500", search_sub: "bg-blue-500",
  analyze_sub: "bg-purple-500", writer_sub: "bg-emerald-500",
  exploration: "bg-teal-500",
};
const AGENT_COLOR: Record<string, string> = {
  lead: "text-[#B75D57]", orchestrator: "text-[#B75D57]",
  scoping: "text-amber-600", search_sub: "text-blue-600",
  analyze_sub: "text-purple-600", writer_sub: "text-emerald-600",
  exploration: "text-teal-600",
};
// Tool name → human label shown in status pill
const TOOL_LABEL: Record<string, string> = {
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
const WAIT_PHRASES: Record<string, string[]> = {
  lead:        ["Thinking…", "Planning research…", "Brewing thoughts…", "Locked in…"],
  orchestrator:["Thinking…", "Planning research…", "Locked in…"],
  scoping:     ["Scoping the problem…", "Clarifying goals…", "Understanding the task…"],
  search_sub:  ["Sweeping arXiv…", "Pinging providers…", "Hunting citations…", "Searching the literature…"],
  analyze_sub: ["Reading papers…", "Running deep analysis…", "Reviewing findings…", "Extracting insights…"],
  writer_sub:  ["Drafting the plan…", "Synthesising findings…", "Writing up results…"],
  exploration: ["Exploring…", "Mapping the space…"],
};

function useWordRotator(active: boolean, agent: string) {
  const phrases = [...(WAIT_PHRASES[agent] ?? []), "Working…", "Thinking…"];
  const [idx, setIdx] = useState(0);
  const [fade, setFade] = useState(false);
  useEffect(() => {
    if (!active) { setIdx(0); return; }
    const t = setInterval(() => {
      setFade(true);
      setTimeout(() => { setIdx(i => (i + 1) % phrases.length); setFade(false); }, 300);
    }, 3200);
    return () => clearInterval(t);
  }, [active, agent, phrases.length]);
  return { phrase: phrases[idx], fade };
}

// ── Chat bubble components ────────────────────────────────────────────────────

function AgentThinking({ agent }: { agent: string }) {
  const { phrase, fade } = useWordRotator(true, agent);
  const dot = AGENT_DOT_COLOR[agent] ?? "bg-neutral-400";
  return (
    <div className="flex items-center gap-2 px-4 py-2">
      <div className={cn("h-2 w-2 shrink-0 rounded-full animate-pulse", dot)} />
      <span
        className="text-[13px] text-neutral-500 transition-opacity duration-300"
        style={{ opacity: fade ? 0 : 1 }}>
        {phrase}
      </span>
      <span className="flex gap-0.5 ml-0.5">
        {[0,1,2].map(i => (
          <span key={i} className="h-1 w-1 rounded-full bg-neutral-300 animate-bounce"
            style={{ animationDelay: `${i * 150}ms`, animationDuration: "1s" }} />
        ))}
      </span>
    </div>
  );
}

function ToolCallBubble({ tool, args, result }: {
  tool: string; args: string; result?: string; agent: string;
}) {
  const [open, setOpen] = useState(false);
  // Skip noisy internal tools entirely
  if (["chat", "route_to_agent", "finalize_scope"].includes(tool)) return null;

  let parsed: Record<string, unknown> = {};
  try { parsed = JSON.parse(args); } catch { /* ignore */ }

  // Human-readable subject: paper title, file name, query, etc.
  const subject = (
    parsed.title as string ||
    parsed.query as string ||
    (parsed.path as string)?.split("/").pop() ||
    parsed.arxiv_id as string ||
    ""
  ).slice(0, 60);

  const label = TOOL_LABEL[tool] ?? tool.replace(/_/g, " ");
  const isDone = result !== undefined;

  return (
    <div className="my-0.5">
      <button type="button" onClick={() => setOpen(o => !o)}
        className="flex items-center gap-2 px-3 py-1 rounded-lg hover:bg-neutral-100 transition-colors text-left w-full group">
        {isDone
          ? <CheckCircle2 className="h-3 w-3 shrink-0 text-emerald-400" />
          : <Loader2 className="h-3 w-3 shrink-0 text-neutral-400 animate-spin" />}
        <span className="text-[12px] text-neutral-500">{label}</span>
        {subject && <span className="text-[12px] text-neutral-400 truncate max-w-[200px]">— {subject}</span>}
        {(result || args) && (
          <ChevronRight className={cn("h-3 w-3 text-neutral-300 transition-transform ml-auto opacity-0 group-hover:opacity-100 shrink-0", open && "rotate-90")} />
        )}
      </button>
      {open && (
        <div className="mx-3 mb-1 rounded-lg border border-neutral-200 bg-neutral-50 text-[11px] font-mono divide-y divide-neutral-200 overflow-hidden">
          <pre className="px-3 py-2 whitespace-pre-wrap text-neutral-600 max-h-24 overflow-auto">
            {JSON.stringify(parsed, null, 2)}
          </pre>
          {result && (
            <pre className="px-3 py-2 whitespace-pre-wrap text-neutral-600 max-h-32 overflow-auto">
              {result.slice(0, 1500)}{result.length > 1500 ? "\n…" : ""}
            </pre>
          )}
        </div>
      )}
    </div>
  );
}

function AskUserBubble({ item, onSubmit }: {
  item: Extract<ChatItem, { kind: "ask_user" }>;
  onSubmit: (id: string, answers: Record<string, string | string[]>) => void;
}) {
  const [answers, setAnswers] = useState<Record<string, string | string[]>>({});
  const [submitted, setSubmitted] = useState(item.answered ?? false);

  if (submitted) return (
    <div className="mx-6 my-1 flex items-center gap-2 rounded-xl border border-neutral-200 bg-neutral-50 px-4 py-2.5 text-[13px] text-neutral-500">
      <CheckCircle2 className="h-3.5 w-3.5 text-emerald-500 shrink-0" />
      Answers submitted
    </div>
  );

  const allAnswered = item.questions.every(q => {
    // textarea is always optional — empty means "no extra notes"
    if (q.optional || q.type === "textarea") return true;
    const v = answers[q.id];
    return v !== undefined && v !== "" && !(Array.isArray(v) && v.length === 0);
  });

  return (
    <div className="mx-6 my-2 rounded-2xl border border-blue-100 bg-blue-50 p-4">
      <div className="flex items-center gap-2 mb-3">
        <Brain className="h-4 w-4 text-blue-500 shrink-0" />
        <span className="text-[13px] font-semibold text-blue-700">
          {AGENT_LABEL[item.agent] ?? item.agent} has a few questions
        </span>
      </div>
      <div className="flex flex-col gap-4">
        {item.questions.map(q => (
          <div key={q.id}>
            <div className="text-[13px] font-medium text-neutral-700 mb-2">
              {q.label}{q.optional && <span className="ml-1 text-neutral-400 text-[11px]">(optional)</span>}
            </div>
            {q.type === "text" ? (
              <input type="text" value={(answers[q.id] as string) ?? ""}
                onChange={e => setAnswers(p => ({ ...p, [q.id]: e.target.value }))}
                placeholder="Type your answer…"
                className="w-full rounded-xl border border-neutral-200 bg-white px-3 py-2 text-[13px] text-neutral-800 outline-none focus:border-[#B75D57]" />
            ) : q.type === "textarea" ? (
              <textarea value={(answers[q.id] as string) ?? ""}
                onChange={e => setAnswers(p => ({ ...p, [q.id]: e.target.value }))}
                placeholder="Optional — leave blank to skip"
                rows={3}
                className="w-full rounded-xl border border-neutral-200 bg-white px-3 py-2 text-[13px] text-neutral-800 outline-none focus:border-[#B75D57] resize-none" />
            ) : (
              <div className="flex flex-wrap gap-2">
                {(q.options ?? []).map(opt => {
                  const sel = q.type === "multi_select"
                    ? ((answers[q.id] as string[]) ?? []).includes(opt)
                    : answers[q.id] === opt;
                  return (
                    <button key={opt} type="button"
                      onClick={() => {
                        if (q.type === "multi_select") {
                          const cur = (answers[q.id] as string[]) ?? [];
                          setAnswers(p => ({ ...p, [q.id]: sel ? cur.filter(x => x !== opt) : [...cur, opt] }));
                        } else {
                          setAnswers(p => ({ ...p, [q.id]: opt }));
                        }
                      }}
                      className={cn("rounded-lg border px-3 py-1.5 text-[13px] font-medium transition-colors",
                        sel ? "border-[#B75D57] bg-[#B75D57] text-white"
                            : "border-neutral-200 bg-white text-neutral-700 hover:border-[#E6A3A6]")}>
                      {opt}
                    </button>
                  );
                })}
              </div>
            )}
          </div>
        ))}
      </div>
      <button type="button" disabled={!allAnswered}
        onClick={() => { setSubmitted(true); onSubmit(item.id, answers); }}
        className="mt-4 rounded-xl bg-[#B75D57] px-4 py-2 text-[13px] font-semibold text-white hover:bg-[#9f4f4a] disabled:opacity-40 transition-colors">
        Submit →
      </button>
    </div>
  );
}

function ChatBubble({ item, onPermission, onAskUser }: {
  item: ChatItem;
  onPermission: (approved: boolean, tool: string, remember: boolean) => void;
  onAskUser: (id: string, answers: Record<string, string | string[]>) => void;
}) {
  if (item.kind === "user") return (
    <div className="flex justify-end px-6 py-1.5">
      <div className="flex items-end gap-2 max-w-[75%]">
        <div className="rounded-2xl rounded-br-sm bg-[#B75D57] px-4 py-2.5 text-[14px] text-white leading-relaxed">
          {item.text}
        </div>
        <div className="mb-0.5 h-6 w-6 shrink-0 rounded-full bg-neutral-200 flex items-center justify-center">
          <User className="h-3.5 w-3.5 text-neutral-500" />
        </div>
      </div>
    </div>
  );

  if (item.kind === "agent_switch") return (
    <div className="flex items-center gap-3 px-6 pt-4 pb-1.5">
      <div className={cn("h-2 w-2 shrink-0 rounded-full", AGENT_DOT_COLOR[item.agent] ?? "bg-neutral-400")} />
      <div className="flex flex-col min-w-0">
        <span className={cn("text-[13px] font-semibold leading-tight", AGENT_COLOR[item.agent] ?? "text-neutral-700")}>
          {AGENT_LABEL[item.agent] ?? item.agent}
        </span>
      </div>
    </div>
  );

  if (item.kind === "thought") return (
    <p className="px-4 py-0.5 text-[12px] text-neutral-400 italic leading-relaxed">{item.text}</p>
  );

  if (item.kind === "stream") {
    const text = item.chunks.join("");
    if (!text && !item.done) return null;
    return (
      <div className="px-2 py-1">
        <div className="rounded-xl border border-neutral-200/80 bg-white shadow-sm overflow-hidden">
          <MarkdownContent content={text} />
          {!item.done && (
            <span className="inline-block w-1.5 h-3.5 bg-[#B75D57] animate-pulse ml-5 mb-3 align-middle rounded-sm" />
          )}
        </div>
      </div>
    );
  }

  if (item.kind === "tool_call") return (
    <ToolCallBubble tool={item.tool} args={item.args} result={item.result} agent={item.agent} />
  );

  if (item.kind === "ask_user") return (
    <AskUserBubble item={item} onSubmit={onAskUser} />
  );

  if (item.kind === "permission") {
    if (item.resolved) return (
      <div className="mx-6 my-1 flex items-center gap-2 rounded-xl border border-neutral-200 bg-neutral-50 px-4 py-2 text-[12px] text-neutral-500">
        <CheckCircle2 className="h-3.5 w-3.5 text-emerald-500" />
        Allowed: <span className="font-mono">{item.tool}</span>
      </div>
    );
    return (
      <div className="mx-6 my-2 rounded-2xl border border-amber-200 bg-amber-50 p-4">
        <div className="flex items-start gap-2 mb-3">
          <Lock className="h-4 w-4 text-amber-500 mt-0.5 shrink-0" />
          <div>
            <div className="text-[13px] font-semibold text-neutral-800">Permission required</div>
            <div className="text-[12px] text-neutral-500 mt-0.5">{item.summary}</div>
          </div>
        </div>
        <div className="flex gap-2">
          {[["Allow", false, false], ["Allow always", true, false], ["Deny", false, true]].map(([l, rem, deny]) => (
            <button key={l as string} type="button"
              onClick={() => onPermission(!deny as boolean, item.tool, rem as boolean)}
              className={cn("rounded-xl px-3 py-1.5 text-[12px] font-medium transition-colors",
                !deny ? "bg-[#B75D57] text-white hover:bg-[#9f4f4a]"
                      : "bg-neutral-100 text-neutral-700 hover:bg-neutral-200")}>
              {l as string}
            </button>
          ))}
        </div>
      </div>
    );
  }

  if (item.kind === "done") return (
    <div className="flex items-center gap-2 px-6 py-2">
      <CheckCircle2 className="h-4 w-4 text-emerald-500 shrink-0" />
      <span className="text-[12px] text-neutral-500">{item.message || "Done"}</span>
    </div>
  );

  if (item.kind === "error") return (
    <div className="mx-6 my-1.5 flex items-start gap-2 rounded-xl border border-red-200 bg-red-50 px-4 py-2.5 text-[13px] text-red-700">
      <AlertCircle className="h-4 w-4 mt-0.5 shrink-0" />
      {item.message}
    </div>
  );

  return null;
}

// ── Agent group — groups all items under one agent into a collapsible section ──

type AgentGroupData = {
  agent: string;
  items: ChatItem[];
  done: boolean; // true when next agent_switch or done arrived
};

function groupByAgent(items: ChatItem[]): Array<ChatItem | AgentGroupData> {
  const result: Array<ChatItem | AgentGroupData> = [];
  let current: AgentGroupData | null = null;

  for (const item of items) {
    if (item.kind === "user" || item.kind === "done" || item.kind === "error") {
      if (current) { current.done = true; result.push(current); current = null; }
      result.push(item);
    } else if (item.kind === "agent_switch") {
      if (current) { current.done = true; result.push(current); }
      current = { agent: item.agent, items: [], done: false };
    } else {
      if (current) {
        current.items.push(item);
      } else {
        // items before first agent_switch — push flat
        result.push(item);
      }
    }
  }
  if (current) result.push(current);
  return result;
}

function AgentGroupBlock({
  group, onPermission, onAskUser, isLast, pipelineActive,
}: {
  group: AgentGroupData;
  onPermission: (approved: boolean, tool: string, remember: boolean) => void;
  onAskUser: (id: string, answers: Record<string, string | string[]>) => void;
  isLast: boolean;
  pipelineActive: boolean;
}) {
  const isActive = isLast && pipelineActive && !group.done;
  const { phrase, fade } = useWordRotator(isActive, group.agent);
  const dot = AGENT_DOT_COLOR[group.agent] ?? "bg-neutral-400";

  return (
    <div className="mt-3 mb-1">
      {/* Agent status row — rotating word when active, static label when done */}
      <div className="flex items-center gap-2 px-3 py-1">
        <div className={cn("h-2 w-2 shrink-0 rounded-full", dot, isActive && "animate-pulse")} />
        {isActive ? (
          <span className="text-[12px] text-neutral-500 transition-opacity duration-300" style={{ opacity: fade ? 0 : 1 }}>
            {phrase}
          </span>
        ) : (
          <span className={cn("text-[12px] font-medium", AGENT_COLOR[group.agent] ?? "text-neutral-500")}>
            {AGENT_LABEL[group.agent] ?? group.agent}
          </span>
        )}
        {isActive && (
          <span className="flex gap-0.5">
            {[0,1,2].map(i => (
              <span key={i} className="h-1 w-1 rounded-full bg-neutral-300 animate-bounce"
                style={{ animationDelay: `${i * 150}ms`, animationDuration: "1s" }} />
            ))}
          </span>
        )}
        {group.done && group.items.some(i => i.kind === "stream") && (
          <CheckCircle2 className="h-3 w-3 text-emerald-400 ml-auto shrink-0" />
        )}
      </div>

      {/* Tool calls as slim status pills */}
      {group.items.filter(i => i.kind === "tool_call").length > 0 && (
        <div className="ml-5 space-y-0.5">
          {group.items.filter(i => i.kind === "tool_call").map(item => (
            <ChatBubble key={item.id} item={item} onPermission={onPermission} onAskUser={onAskUser} />
          ))}
        </div>
      )}

      {/* Thoughts */}
      {group.items.filter(i => i.kind === "thought").map(item => (
        <ChatBubble key={item.id} item={item} onPermission={onPermission} onAskUser={onAskUser} />
      ))}

      {/* Stream / ask_user / permission */}
      {group.items.filter(i => i.kind === "stream" || i.kind === "ask_user" || i.kind === "permission").map(item => (
        <ChatBubble key={item.id} item={item} onPermission={onPermission} onAskUser={onAskUser} />
      ))}
    </div>
  );
}

// ── Asset safety icon ──────────────────────────────────────────────────────────

function SafetyBadge({ status }: { status: string }) {
  if (status === "safe")    return <ShieldCheck className="h-3 w-3 text-emerald-500 shrink-0" />;
  if (status === "blocked") return <ShieldAlert className="h-3 w-3 text-red-500 shrink-0" />;
  if (status === "pending") return <Clock className="h-3 w-3 text-amber-400 shrink-0 animate-pulse" />;
  return null;
}

// ── Asset group (collapsible section in Assets tab) ────────────────────────────

function AssetGroup({
  label, icon: Icon, items, workspaceId, token, onUpload, onDelete,
}: {
  label: string;
  icon: React.ComponentType<{ className?: string }>;
  items: WorkspaceAsset[];
  workspaceId: string;
  token: string;
  onUpload: () => void;
  onDelete: (id: number) => void;
}) {
  const [open, setOpen] = useState(true);
  return (
    <div>
      <div className="flex items-center gap-1 px-1 py-1">
        <button onClick={() => setOpen(o => !o)}
          className="flex flex-1 items-center gap-1.5 text-[12px] font-medium text-neutral-500 hover:text-neutral-700 transition-colors">
          {open ? <ChevronDown className="h-3 w-3" /> : <ChevronRight className="h-3 w-3" />}
          {label}
        </button>
        <button onClick={onUpload}
          className="flex h-5 w-5 items-center justify-center rounded text-neutral-400 hover:text-neutral-700 hover:bg-neutral-200/60 transition-colors">
          <Plus className="h-3.5 w-3.5" />
        </button>
      </div>
      {open && (
        <div className="space-y-0.5 ml-1">
          {items.length === 0 ? (
            <div className="px-2 py-1 text-[11px] text-neutral-400">None yet</div>
          ) : items.map(a => (
            <div key={a.id}
              className="group flex items-center gap-2 rounded-lg px-2 py-1.5 hover:bg-neutral-200/50 transition-colors cursor-default">
              <Icon className="h-3.5 w-3.5 shrink-0 text-neutral-400" />
              <span className="flex-1 truncate text-[13px] text-neutral-700">{a.name}</span>
              <SafetyBadge status={a.safety_status} />
              <button onClick={() => onDelete(a.id)}
                className="hidden group-hover:flex h-5 w-5 items-center justify-center rounded text-neutral-400 hover:text-red-500 transition-colors">
                <Trash2 className="h-3 w-3" />
              </button>
            </div>
          ))}
        </div>
      )}
    </div>
  );
}

// ── Artifact row with three-dot menu + right-click ────────────────────────────

function ArtifactRow({ icon, label, onClick, onDelete, onAddToAssets }: {
  icon: React.ReactNode;
  label: string;
  onClick: () => void;
  onDelete: () => void;
  onAddToAssets?: () => void;
}) {
  const [open, setOpen] = useState(false);
  // Track when menu just closed so the dismiss-click doesn't also open the file
  const justClosedRef = useRef(false);

  function handleOpenChange(next: boolean) {
    if (!next) { justClosedRef.current = true; setTimeout(() => { justClosedRef.current = false; }, 200); }
    setOpen(next);
  }

  function handleFileClick() {
    if (justClosedRef.current) return;
    onClick();
  }

  return (
    <DropdownMenu.Root open={open} onOpenChange={handleOpenChange} modal={false}>
      <div
        className="group flex w-full items-center gap-1 rounded-lg px-2 py-1 text-[12px] text-neutral-600 hover:bg-neutral-200/50 transition-colors"
        onContextMenu={e => { e.preventDefault(); setOpen(true); }}>
        <button onClick={handleFileClick} className="flex flex-1 items-center gap-2 min-w-0">
          {icon}
          <span className="flex-1 truncate text-left">{label}</span>
        </button>
        <DropdownMenu.Trigger asChild>
          <button
            onClick={e => { e.stopPropagation(); setOpen(true); }}
            className={cn(
              "flex h-5 w-5 shrink-0 items-center justify-center rounded text-neutral-400 hover:text-neutral-700 hover:bg-neutral-200 transition-all outline-none",
              open ? "opacity-100" : "opacity-0 group-hover:opacity-100",
            )}>
            <MoreHorizontal className="h-3 w-3" />
          </button>
        </DropdownMenu.Trigger>
      </div>
      <DropdownMenu.Portal>
        <DropdownMenu.Content align="end" sideOffset={4}
          onCloseAutoFocus={e => e.preventDefault()}
          className="z-50 min-w-[140px] rounded-xl border border-neutral-200 bg-white py-1 shadow-lg">
          {onAddToAssets && (
            <DropdownMenu.Item
              onSelect={onAddToAssets}
              className="flex cursor-pointer items-center gap-2 px-3 py-2 text-[13px] text-neutral-700 hover:bg-neutral-50 outline-none">
              <Star className="h-3.5 w-3.5 shrink-0 text-amber-500" /> Add to Assets
            </DropdownMenu.Item>
          )}
          <DropdownMenu.Item
            onSelect={onDelete}
            className="flex cursor-pointer items-center gap-2 px-3 py-2 text-[13px] text-red-600 hover:bg-red-50 outline-none">
            <Trash2 className="h-3.5 w-3.5 shrink-0" /> Delete
          </DropdownMenu.Item>
        </DropdownMenu.Content>
      </DropdownMenu.Portal>
    </DropdownMenu.Root>
  );
}

// ── Paper group row — shows paper.pdf + analysis.md under a paper title header ─

type PaperGroupData = { paperSlug: string; title: string; items: ArtifactMeta[] };

function PaperGroupRow({ group, token, chatId, onOpenArtifact, onDeleteArtifact, onAddToAssets }: {
  group: PaperGroupData;
  token: string;
  chatId: string;
  onOpenArtifact: (slug: string) => void;
  onDeleteArtifact: (slug: string) => void;
  onAddToAssets: (a: ArtifactMeta) => void;
}) {
  const [open, setOpen] = useState(true);
  // Sort: pdf first, then analysis, then metadata
  const order = (s: string) => s.endsWith(".pdf") ? 0 : s.includes("analysis") ? 1 : 2;
  const sorted = [...group.items].sort((a, b) => order(a.slug) - order(b.slug));

  const fileLabel = (slug: string) => {
    if (slug.endsWith("paper.pdf")) return "Paper PDF";
    if (slug.includes("analysis")) return "Analysis";
    if (slug.includes("metadata")) return "Metadata";
    return slug.split("_").pop() ?? slug;
  };

  return (
    <div className="mb-0.5">
      <button onClick={() => setOpen(o => !o)}
        className="flex w-full items-center gap-1.5 rounded-lg px-1 py-1 text-[12px] font-medium text-neutral-700 hover:bg-neutral-200/40 transition-colors">
        {open ? <ChevronDown className="h-3 w-3 text-neutral-400 shrink-0" /> : <ChevronRight className="h-3 w-3 text-neutral-400 shrink-0" />}
        <FileText className="h-3.5 w-3.5 text-[#B75D57] shrink-0" />
        <span className="flex-1 truncate text-left">{group.title}</span>
      </button>
      {open && (
        <div className="ml-5 space-y-0.5">
          {sorted.map(a => {
            const doDelete = () => deleteArtifact(token, chatId, a.slug)
              .then(() => onDeleteArtifact(a.slug))
              .catch(() => {});
            const Icon = artifactIcon(a.artifact_type);
            return (
              <ArtifactRow
                key={a.slug}
                icon={<Icon className="h-3.5 w-3.5 text-neutral-400 shrink-0" />}
                label={fileLabel(a.slug)}
                onClick={() => onOpenArtifact(a.slug)}
                onDelete={doDelete}
                onAddToAssets={() => onAddToAssets(a)}
              />
            );
          })}
        </div>
      )}
    </div>
  );
}

// ── Chat artifact tree (Files tab) ────────────────────────────────────────────

function ChatArtifactTree({
  chat, token, active, onOpenArtifact, workspaceId, onAssetAdded,
}: {
  chat: Chat; token: string; active: boolean;
  onOpenArtifact: (slug: string) => void;
  workspaceId: string;
  onAssetAdded: (asset: WorkspaceAsset) => void;
}) {
  const [open, setOpen] = useState(active);
  const [artifacts, setArtifacts] = useState<ArtifactMeta[]>([]);
  const [loading, setLoading] = useState(false);
  const [loaded, setLoaded] = useState(false);

  useEffect(() => { if (active) setOpen(true); }, [active]);

  // Fetch as soon as the row is open and not yet loaded — independent async,
  // never blocks other chat rows or any other API call.
  useEffect(() => {
    if (!open || loaded || loading) return;
    setLoading(true);
    listArtifacts(token, chat.id)
      .then(({ artifacts: list }) => setArtifacts(list))
      .catch(() => {})
      .finally(() => { setLoaded(true); setLoading(false); });
  }, [open]); // eslint-disable-line

  async function addToAssets(a: ArtifactMeta) {
    try {
      const full = await getArtifact(token, chat.id, a.slug);
      if (!full.text_content) return;
      const ext = a.artifact_type === "json" ? "json" : a.artifact_type === "html" ? "html" : "md";
      const fname = (a.title ?? a.slug).replace(/\.[^.]+$/, "") + "." + ext;
      const blob = new Blob([full.text_content], { type: "text/plain" });
      const file = new globalThis.File([blob], fname, { type: "text/plain" });
      const asset = await uploadAsset(token, workspaceId, file);
      onAssetAdded(asset);
    } catch { /* ignore */ }
  }

  function handleToggle() {
    setOpen(o => !o);
  }

  return (
    <div className="mb-0.5">
      <button onClick={handleToggle}
        className="flex w-full items-center gap-1.5 rounded-lg px-2 py-1.5 text-[13px] font-medium text-neutral-700 hover:bg-neutral-200/50 transition-colors">
        {open ? <ChevronDown className="h-3.5 w-3.5 text-neutral-400" /> : <ChevronRight className="h-3.5 w-3.5 text-neutral-400" />}
        <span className="flex-1 truncate text-left">{chat.title ?? "New chat"}</span>
      </button>
      <div className={cn("ml-4 space-y-0.5 overflow-hidden transition-all duration-150", open ? "opacity-100" : "h-0 opacity-0 pointer-events-none")}>
        {loading ? (
          <div className="py-1 text-[11px] text-neutral-400 px-2 flex items-center gap-1">
            <Loader2 className="h-3 w-3 animate-spin" /> Loading…
          </div>
        ) : (() => {
          const visible = artifacts.filter(a => isUserVisibleArtifact(a.slug));
          if (visible.length === 0) return <div className="py-1 text-[11px] text-neutral-400 px-2">No files</div>;

          // Group paper.pdf + analysis.md + metadata.json under their paper title
          // Slug format: papers_<paper-slug>_paper.pdf / papers_<paper-slug>_analysis.md
          type PaperGroup = { paperSlug: string; title: string; items: ArtifactMeta[] };
          const paperGroups = new Map<string, PaperGroup>();
          const standalone: ArtifactMeta[] = [];

          for (const a of visible) {
            // Match both clean slugs (papers_<slug>_file) and session-prefixed ones
            const normalised = a.slug.replace(/^sessions_web_[a-f0-9]+_/, "");
            const m = normalised.match(/^papers_(.+?)_(paper\.pdf|analysis\.md|metadata\.json)$/);
            if (m) {
              const ps = m[1];
              if (!paperGroups.has(ps)) {
                // Convert slug to readable title: replace _ with space, title-case
                const t = ps.replace(/_/g, " ").replace(/\b\w/g, c => c.toUpperCase()).slice(0, 60);
                paperGroups.set(ps, { paperSlug: ps, title: t, items: [] });
              }
              paperGroups.get(ps)!.items.push(a);
            } else {
              standalone.push(a);
            }
          }

          return (
            <>
              {/* Paper groups */}
              {[...paperGroups.values()].map(g => (
                <PaperGroupRow key={g.paperSlug} group={g}
                  token={token} chatId={chat.id}
                  onOpenArtifact={onOpenArtifact}
                  onDeleteArtifact={slug => setArtifacts(prev => prev.filter(x => x.slug !== slug))}
                  onAddToAssets={a => addToAssets(a)}
                />
              ))}
              {/* Standalone files (papers_found.md, deep-analysis.md, etc.) */}
              {standalone.map(a => {
                const Icon = artifactIcon(a.artifact_type);
                const doDelete = () => deleteArtifact(token, chat.id, a.slug)
                  .then(() => setArtifacts(prev => prev.filter(x => x.slug !== a.slug)))
                  .catch(() => {});
                // Clean label: strip UUIDs, underscores → spaces, title-case
                const rawLabel = a.title ?? a.slug;
                const cleanLabel = rawLabel
                  .replace(/[_-]?[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}/gi, "")
                  .replace(/\.md$|\.pdf$|\.json$/, "")
                  .replace(/_/g, " ")
                  .trim()
                  .replace(/\b\w/g, c => c.toUpperCase()) || rawLabel;
                return (
                  <ArtifactRow
                    key={a.slug}
                    icon={<Icon className="h-3.5 w-3.5 text-neutral-400 shrink-0" />}
                    label={cleanLabel}
                    onClick={() => onOpenArtifact(a.slug)}
                    onDelete={doDelete}
                    onAddToAssets={() => addToAssets(a)}
                  />
                );
              })}
            </>
          );
        })()}
      </div>
    </div>
  );
}

// ── Icon button with tooltip ───────────────────────────────────────────────────

function IconBtn({
  children, tip, onClick, active, className,
}: {
  children: React.ReactNode; tip: string; onClick?: () => void;
  active?: boolean; className?: string;
}) {
  return (
    <Tooltip.Root>
      <Tooltip.Trigger asChild>
        <button onClick={onClick} className={cn(
          "flex h-8 w-8 items-center justify-center rounded-lg transition-colors outline-none",
          active ? "bg-neutral-200/80 text-neutral-800"
                 : "text-neutral-500 hover:bg-neutral-200/60 hover:text-neutral-700",
          className,
        )}>
          {children}
        </button>
      </Tooltip.Trigger>
      <Tooltip.Portal>
        <Tooltip.Content sideOffset={6}
          className="z-50 rounded-md bg-neutral-800 px-2 py-1 text-[11px] text-white shadow-md">
          {tip}
          <Tooltip.Arrow className="fill-neutral-800" />
        </Tooltip.Content>
      </Tooltip.Portal>
    </Tooltip.Root>
  );
}

// ── New workspace dialog ───────────────────────────────────────────────────────

function NewFileDialog({ open, onClose, onCreate }: {
  open: boolean;
  onClose: () => void;
  onCreate: (name: string, content: string) => void;
}) {
  const [name, setName] = useState("untitled.md");
  const [content, setContent] = useState("");

  return (
    <Dialog.Root open={open} onOpenChange={v => !v && onClose()}>
      <Dialog.Portal>
        <Dialog.Overlay className="fixed inset-0 z-50 bg-black/20" />
        <Dialog.Content className="fixed left-1/2 top-1/2 z-50 w-[460px] -translate-x-1/2 -translate-y-1/2 rounded-2xl border border-neutral-200 bg-white p-6 shadow-2xl">
          <Dialog.Title className="text-[15px] font-semibold text-neutral-800 mb-4">New file</Dialog.Title>
          <label className="text-[12px] font-medium text-neutral-600 mb-1 block">File name</label>
          <input value={name} onChange={e => setName(e.target.value)} autoFocus
            className="w-full rounded-xl border border-neutral-200 px-3 py-2 text-[13px] text-neutral-800 outline-none focus:border-[#B75D57] mb-3 font-mono" />
          <label className="text-[12px] font-medium text-neutral-600 mb-1 block">Content</label>
          <textarea value={content} onChange={e => setContent(e.target.value)} rows={6}
            placeholder="# Start writing…"
            className="w-full rounded-xl border border-neutral-200 px-3 py-2 text-[13px] text-neutral-800 outline-none focus:border-[#B75D57] resize-none font-mono" />
          <div className="flex justify-end gap-2 mt-4">
            <button onClick={onClose}
              className="rounded-xl px-4 py-2 text-[13px] text-neutral-600 hover:bg-neutral-100 transition-colors">Cancel</button>
            <button onClick={() => { if (name.trim()) { onCreate(name.trim(), content); onClose(); } }}
              disabled={!name.trim()}
              className="rounded-xl bg-[#B75D57] px-4 py-2 text-[13px] font-semibold text-white hover:bg-[#9f4f4a] disabled:opacity-40 transition-colors">Create</button>
          </div>
        </Dialog.Content>
      </Dialog.Portal>
    </Dialog.Root>
  );
}

function NewWorkspaceDialog({
  token,
  open,
  onClose,
  onCreate,
}: {
  token: string;
  open: boolean;
  onClose: () => void;
  onCreate: (ws: Workspace) => void;
}) {
  const [name, setName] = useState("");
  const [saving, setSaving] = useState(false);

  async function handleCreate() {
    if (!name.trim()) return;
    setSaving(true);
    try {
      const ws = await createWorkspace(token, name.trim());
      onCreate(ws);
      setName("");
      onClose();
    } catch { /* ignore */ } finally { setSaving(false); }
  }

  return (
    <Dialog.Root open={open} onOpenChange={v => !v && onClose()}>
      <Dialog.Portal>
        <Dialog.Overlay className="fixed inset-0 z-50 bg-black/20 animate-in fade-in" />
        <Dialog.Content className="fixed left-1/2 top-1/2 z-50 w-[400px] -translate-x-1/2 -translate-y-1/2 rounded-2xl border border-neutral-200 bg-white p-6 shadow-2xl animate-in fade-in zoom-in-95">
          <Dialog.Title className="text-base font-semibold text-neutral-900 mb-4">New workspace</Dialog.Title>
          <input
            autoFocus
            value={name}
            onChange={e => setName(e.target.value)}
            onKeyDown={e => e.key === "Enter" && handleCreate()}
            placeholder="e.g. PhD Chapter 3, Crowd counting…"
            className="w-full rounded-xl border border-neutral-200 px-3 py-2.5 text-sm text-neutral-800 placeholder:text-neutral-400 outline-none focus:border-[#B75D57] focus:ring-1 focus:ring-[#B75D57]/20"
          />
          <div className="mt-4 flex justify-end gap-2">
            <button onClick={onClose}
              className="rounded-xl px-4 py-2 text-sm text-neutral-600 hover:bg-neutral-100 transition-colors">
              Cancel
            </button>
            <button onClick={handleCreate} disabled={!name.trim() || saving}
              className="flex items-center gap-1.5 rounded-xl bg-[#B75D57] px-4 py-2 text-sm font-medium text-white hover:bg-[#9f4f4a] disabled:opacity-50 transition-colors">
              {saving && <Loader2 className="h-3.5 w-3.5 animate-spin" />}
              Create
            </button>
          </div>
        </Dialog.Content>
      </Dialog.Portal>
    </Dialog.Root>
  );
}

// ── Workspace switcher ─────────────────────────────────────────────────────────

function WorkspaceSwitcher({
  workspace,
  workspaces,
  loading,
  onSelect,
  onNew,
}: {
  workspace: Workspace | null;
  workspaces: Workspace[];
  loading: boolean;
  onSelect: (w: Workspace) => void;
  onNew: () => void;
}) {
  return (
    <DropdownMenu.Root>
      <DropdownMenu.Trigger asChild>
        <button className="flex w-full items-center gap-1.5 rounded-lg px-2.5 py-2 text-left hover:bg-neutral-200/60 transition-colors outline-none">
          {loading ? (
            <Loader2 className="h-4 w-4 animate-spin text-neutral-400" />
          ) : (
            <span className="flex-1 truncate text-[15px] font-semibold text-neutral-800">
              {workspace?.name ?? "Select workspace"}
            </span>
          )}
          <ChevronDown className="h-4 w-4 shrink-0 text-neutral-400" />
        </button>
      </DropdownMenu.Trigger>
      <DropdownMenu.Portal>
        <DropdownMenu.Content align="start" sideOffset={4}
          className="z-50 w-[224px] rounded-xl border border-neutral-200 bg-white p-1 shadow-lg">
          <div className="px-2 py-1.5 text-[11px] font-medium uppercase tracking-wide text-neutral-400">
            Workspaces
          </div>
          {workspaces.map(w => (
            <DropdownMenu.Item key={w.id} onSelect={() => onSelect(w)}
              className="flex cursor-pointer items-center gap-2 rounded-md px-2 py-1.5 text-[13px] text-neutral-700 outline-none data-[highlighted]:bg-[#FBF0EF] data-[highlighted]:text-[#B75D57]">
              <div className="flex h-5 w-5 shrink-0 items-center justify-center rounded-md bg-[#B75D57]/10 text-[#B75D57] text-[10px] font-bold">
                {w.name[0].toUpperCase()}
              </div>
              <span className="flex-1 truncate">{w.name}</span>
              {w.id === workspace?.id && <Check className="h-3.5 w-3.5 text-[#B75D57]" />}
            </DropdownMenu.Item>
          ))}
          <DropdownMenu.Separator className="my-1 h-px bg-neutral-100" />
          <DropdownMenu.Item onSelect={onNew}
            className="flex cursor-pointer items-center gap-2 rounded-md px-2 py-1.5 text-[13px] text-neutral-600 outline-none data-[highlighted]:bg-neutral-100">
            <Plus className="h-3.5 w-3.5" />
            New workspace
          </DropdownMenu.Item>
        </DropdownMenu.Content>
      </DropdownMenu.Portal>
    </DropdownMenu.Root>
  );
}

// ── User menu ──────────────────────────────────────────────────────────────────

function UserMenu({
  name, email, avatarUrl, plan, onLogout, collapsed,
}: {
  name: string; email: string; avatarUrl?: string;
  plan: string; onLogout: () => void; collapsed?: boolean;
}) {
  const router = useRouter();
  return (
    <DropdownMenu.Root>
      <DropdownMenu.Trigger asChild>
        {collapsed ? (
          <button className="flex items-center justify-center rounded-lg p-0.5 hover:bg-neutral-200/60 transition-colors outline-none">
            <Avatar.Root className="flex h-8 w-8 shrink-0 items-center justify-center rounded-full bg-[#6B7159] text-white">
              <Avatar.Image src={avatarUrl ?? ""} className="h-full w-full rounded-full object-cover" />
              <Avatar.Fallback className="text-xs font-semibold">{initials(name || email)}</Avatar.Fallback>
            </Avatar.Root>
          </button>
        ) : (
          <button className="flex w-full items-center gap-2.5 rounded-lg px-1.5 py-1.5 text-left hover:bg-neutral-200/60 transition-colors outline-none">
            <Avatar.Root className="flex h-8 w-8 shrink-0 items-center justify-center rounded-full bg-[#6B7159] text-white">
              <Avatar.Image src={avatarUrl ?? ""} className="h-full w-full rounded-full object-cover" />
              <Avatar.Fallback className="text-xs font-semibold">{initials(name || email)}</Avatar.Fallback>
            </Avatar.Root>
            <div className="min-w-0 flex-1">
              <div className="truncate text-[13px] font-medium text-neutral-800">{name || email}</div>
              <div className="truncate text-[11px] text-neutral-400">{email}</div>
            </div>
            <MoreHorizontal className="h-4 w-4 shrink-0 text-neutral-400" />
          </button>
        )}
      </DropdownMenu.Trigger>
      <DropdownMenu.Portal>
        <DropdownMenu.Content side="top" align="start" sideOffset={6}
          className="z-50 w-[220px] rounded-xl border border-neutral-200 bg-white p-1 shadow-lg">
          {/* Profile header */}
          <div className="px-2 py-2 mb-1">
            <div className="flex items-center gap-2">
              <Avatar.Root className="flex h-8 w-8 shrink-0 items-center justify-center rounded-full bg-[#6B7159] text-white">
                <Avatar.Image src={avatarUrl ?? ""} className="h-full w-full rounded-full object-cover" />
                <Avatar.Fallback className="text-xs font-semibold">{initials(name || email)}</Avatar.Fallback>
              </Avatar.Root>
              <div className="min-w-0 flex-1">
                <div className="truncate text-[13px] font-medium text-neutral-900">{name || email}</div>
                <div className="truncate text-[11px] text-neutral-400">{email}</div>
              </div>
              <span className="shrink-0 rounded px-1.5 py-0.5 text-[10px] font-semibold capitalize bg-neutral-100 text-neutral-600">
                {plan}
              </span>
            </div>
          </div>
          <DropdownMenu.Separator className="my-1 h-px bg-neutral-100" />
          <DropdownMenu.Item onSelect={() => router.push("/dashboard/settings")}
            className="flex cursor-pointer items-center gap-2 rounded-md px-2 py-1.5 text-[13px] text-neutral-700 outline-none data-[highlighted]:bg-neutral-100">
            <Settings className="h-3.5 w-3.5 text-neutral-400" /> Settings
          </DropdownMenu.Item>
          <DropdownMenu.Item onSelect={() => router.push("/dashboard/billing")}
            className="flex cursor-pointer items-center gap-2 rounded-md px-2 py-1.5 text-[13px] text-neutral-700 outline-none data-[highlighted]:bg-neutral-100">
            <CreditCard className="h-3.5 w-3.5 text-neutral-400" /> Billing
          </DropdownMenu.Item>
          <DropdownMenu.Item
            className="flex cursor-pointer items-center gap-2 rounded-md px-2 py-1.5 text-[13px] text-neutral-700 outline-none data-[highlighted]:bg-neutral-100">
            <HelpCircle className="h-3.5 w-3.5 text-neutral-400" /> Help & support
          </DropdownMenu.Item>
          <DropdownMenu.Separator className="my-1 h-px bg-neutral-100" />
          <DropdownMenu.Item onSelect={onLogout}
            className="flex cursor-pointer items-center gap-2 rounded-md px-2 py-1.5 text-[13px] text-red-600 outline-none data-[highlighted]:bg-red-50">
            <LogOut className="h-3.5 w-3.5" /> Log out
          </DropdownMenu.Item>
        </DropdownMenu.Content>
      </DropdownMenu.Portal>
    </DropdownMenu.Root>
  );
}

// ── Model picker ───────────────────────────────────────────────────────────────

function ModelPicker({
  model, onSelect,
}: {
  model: typeof MODELS[number];
  onSelect: (m: typeof MODELS[number]) => void;
}) {
  return (
    <DropdownMenu.Root>
      <DropdownMenu.Trigger asChild>
        <button className="flex items-center gap-1.5 rounded-lg px-2 py-1.5 text-[13px] text-neutral-600 hover:bg-neutral-100 transition-colors outline-none">
          <Sparkles className="h-3.5 w-3.5 text-[#B75D57]" />
          {model.label}
          <ChevronDown className="h-3 w-3 text-neutral-400" />
        </button>
      </DropdownMenu.Trigger>
      <DropdownMenu.Portal>
        <DropdownMenu.Content align="start" sideOffset={6}
          className="z-50 w-[240px] rounded-xl border border-neutral-200 bg-white p-1 shadow-lg">
          {MODELS.map(m => (
            <DropdownMenu.Item key={m.id} onSelect={() => onSelect(m)}
              className={cn(
                "flex cursor-pointer flex-col gap-0.5 rounded-md px-2.5 py-2 outline-none data-[highlighted]:bg-[#FBF0EF]",
                m.id === model.id && "bg-[#FBF0EF]",
              )}>
              <span className={cn("text-[13px] font-medium", m.id === model.id ? "text-[#B75D57]" : "text-neutral-800")}>
                {m.label}
              </span>
              <span className="text-[11px] text-neutral-400">{m.desc}</span>
            </DropdownMenu.Item>
          ))}
        </DropdownMenu.Content>
      </DropdownMenu.Portal>
    </DropdownMenu.Root>
  );
}

// ── Artifact panel (list) ──────────────────────────────────────────────────────

function ArtifactsPanel({
  chatId, token, onOpen, onClose,
}: {
  chatId: string | null;
  token: string;
  onOpen: (slug: string) => void;
  onClose: () => void;
}) {
  const [artifacts, setArtifacts] = useState<ArtifactMeta[]>([]);
  const [loading, setLoading] = useState(false);

  useEffect(() => {
    if (!chatId || !token) { setArtifacts([]); return; }
    setLoading(true);
    listArtifacts(token, chatId)
      .then(d => setArtifacts(d.artifacts))
      .catch(() => setArtifacts([]))
      .finally(() => setLoading(false));
  }, [chatId, token]);

  return (
    <aside className="flex w-[320px] shrink-0 flex-col border-l border-neutral-200/80 bg-white">
      <div className="flex h-12 shrink-0 items-center justify-between border-b border-neutral-200/80 px-4">
        <span className="text-sm font-medium text-neutral-800">Artifacts</span>
        <IconBtn tip="Close" onClick={onClose}><X className="h-4 w-4" /></IconBtn>
      </div>
      <ScrollArea.Root className="flex-1 overflow-hidden">
        <ScrollArea.Viewport className="h-full w-full p-3">
          {loading ? (
            <div className="flex justify-center py-8">
              <Loader2 className="h-5 w-5 animate-spin text-neutral-300" />
            </div>
          ) : artifacts.length === 0 ? (
            <div className="py-8 text-center text-[13px] text-neutral-400">
              {chatId ? "No artifacts yet." : "Select a chat to see artifacts."}
            </div>
          ) : (
            <div className="space-y-2">
              {artifacts.map(a => {
                const Icon = artifactIcon(a.artifact_type);
                const size = a.content_length ?? a.file_size;
                return (
                  <button key={a.slug} onClick={() => onOpen(a.slug)}
                    className="group flex w-full items-center gap-3 rounded-xl border border-neutral-200/80 bg-white p-3 text-left transition-colors hover:border-[#E6A3A6] hover:bg-[#FBF6EF]">
                    <div className="flex h-9 w-9 shrink-0 items-center justify-center rounded-lg bg-neutral-100 text-neutral-500 group-hover:bg-[#FBF0EF] group-hover:text-[#B75D57]">
                      <Icon className="h-4 w-4" />
                    </div>
                    <div className="min-w-0 flex-1">
                      <div className="truncate text-[13px] font-medium text-neutral-800">
                        {a.title ?? a.slug}
                      </div>
                      <div className="truncate text-[11px] text-neutral-400">
                        {a.artifact_type}{size ? ` · ${formatBytes(size)}` : ""} · {relTime(a.updated_at)}
                      </div>
                    </div>
                    <ChevronRight className="h-4 w-4 shrink-0 text-neutral-300 group-hover:text-[#B75D57]" />
                  </button>
                );
              })}
            </div>
          )}
        </ScrollArea.Viewport>
        <ScrollArea.Scrollbar orientation="vertical" className="flex w-1.5 touch-none select-none p-0.5">
          <ScrollArea.Thumb className="flex-1 rounded-full bg-neutral-300" />
        </ScrollArea.Scrollbar>
      </ScrollArea.Root>
    </aside>
  );
}

// ── Artifact viewer ────────────────────────────────────────────────────────────

function ArtifactViewer({
  chatId, slug, token, onClose,
}: {
  chatId: string; slug: string; token: string; onClose: () => void;
}) {
  const [artifact, setArtifact] = useState<ArtifactFull | null>(null);
  const [loading, setLoading] = useState(true);

  useEffect(() => {
    setLoading(true);
    getArtifact(token, chatId, slug)
      .then(setArtifact)
      .catch(() => setArtifact(null))
      .finally(() => setLoading(false));
  }, [token, chatId, slug]);

  const Icon = artifact ? artifactIcon(artifact.artifact_type) : FileText;

  return (
    <div className="fixed inset-0 z-40 flex justify-end">
      <div className="absolute inset-0 bg-black/10 animate-in fade-in" onClick={onClose} />
      <div className="relative flex h-full w-[560px] max-w-[90vw] flex-col border-l border-neutral-200 bg-white shadow-2xl animate-in slide-in-from-right duration-200">
        <div className="flex h-12 shrink-0 items-center justify-between border-b border-neutral-200/80 px-4">
          <div className="flex items-center gap-2 min-w-0">
            <Icon className="h-4 w-4 shrink-0 text-[#B75D57]" />
            <span className="truncate text-sm font-medium text-neutral-800">
              {artifact?.title ?? slug}
            </span>
          </div>
          <div className="flex items-center gap-1">
            {artifact?.text_content && (
              <IconBtn tip="Copy" onClick={() => navigator.clipboard.writeText(artifact.text_content!)}>
                <Copy className="h-4 w-4" />
              </IconBtn>
            )}
            <IconBtn tip="Close" onClick={onClose}><X className="h-4 w-4" /></IconBtn>
          </div>
        </div>
        {artifact && (
          <div className="flex items-center gap-2 border-b border-neutral-100 px-4 py-1.5 text-[11px] text-neutral-400">
            {artifact.artifact_type}
            {(artifact.content_length ?? artifact.file_size) ? ` · ${formatBytes(artifact.content_length ?? artifact.file_size)}` : ""}
            {` · edited ${relTime(artifact.updated_at)}`}
          </div>
        )}
        <ScrollArea.Root className="flex-1 overflow-hidden">
          <ScrollArea.Viewport className="h-full w-full">
            {loading ? (
              <div className="flex justify-center py-16">
                <Loader2 className="h-6 w-6 animate-spin text-neutral-300" />
              </div>
            ) : artifact ? (
              <ArtifactContent artifact={artifact} slug={slug} />
            ) : (
              <div className="px-5 py-4 text-[13px] text-neutral-400">No content available.</div>
            )}
          </ScrollArea.Viewport>
          <ScrollArea.Scrollbar orientation="vertical" className="flex w-1.5 touch-none select-none p-0.5">
            <ScrollArea.Thumb className="flex-1 rounded-full bg-neutral-300" />
          </ScrollArea.Scrollbar>
        </ScrollArea.Root>
      </div>
    </div>
  );
}

// ── Inline centre artifact viewer (no overlay) ────────────────────────────────

function CentreArtifactViewer({
  chatId, slug, token, artifacts, onSelect, onCloseTab,
}: {
  chatId: string; slug: string; token: string;
  artifacts: ArtifactMeta[];
  onSelect: (slug: string) => void;
  onCloseTab: (slug: string) => void;
}) {
  const [artifact, setArtifact] = useState<ArtifactFull | null>(null);
  const [loading, setLoading] = useState(true);

  useEffect(() => {
    setLoading(true);
    getArtifact(token, chatId, slug)
      .then(setArtifact)
      .catch(() => setArtifact(null))
      .finally(() => setLoading(false));
  }, [token, chatId, slug]);

  const Icon = artifact ? artifactIcon(artifact.artifact_type) : FileText;

  return (
    <div className="flex flex-1 flex-col min-w-0 overflow-hidden border-r border-neutral-200/80 bg-white">
      {/* File tabs bar */}
      {artifacts.length > 0 && (
        <div className="flex shrink-0 items-center gap-0.5 border-b border-neutral-200/80 px-3 py-1.5 overflow-x-auto">
          {artifacts.map(a => {
            const AIcon = artifactIcon(a.artifact_type);
            const active = a.slug === slug;
            return (
              <div key={a.slug}
                className={cn(
                  "group flex shrink-0 items-center gap-1 rounded-lg pl-2.5 pr-1 py-1 text-[12px] transition-colors",
                  active
                    ? "bg-[#FBF0EF] text-[#B75D57] font-medium"
                    : "text-neutral-500 hover:bg-neutral-100 hover:text-neutral-800",
                )}>
                <button onClick={() => onSelect(a.slug)} className="flex items-center gap-1.5">
                  <AIcon className="h-3.5 w-3.5 shrink-0" />
                  <span className="truncate max-w-[140px]">{artifactLabel(a.slug, a.title)}</span>
                </button>
                <button
                  onClick={e => {
                    e.stopPropagation();
                    onCloseTab(a.slug);
                  }}
                  className={cn(
                    "ml-0.5 flex h-4 w-4 shrink-0 items-center justify-center rounded transition-colors",
                    active
                      ? "text-[#B75D57] hover:bg-[#f0c4c2]"
                      : "text-neutral-300 hover:text-neutral-600 hover:bg-neutral-200 opacity-0 group-hover:opacity-100",
                  )}>
                  <X className="h-2.5 w-2.5" />
                </button>
              </div>
            );
          })}
        </div>
      )}
      {/* Viewer header */}
      <div className="flex h-10 shrink-0 items-center justify-between border-b border-neutral-100 px-4">
        <div className="flex items-center gap-2 min-w-0">
          <Icon className="h-4 w-4 shrink-0 text-[#B75D57]" />
          <span className="truncate text-sm font-medium text-neutral-800">{artifactLabel(slug, artifact?.title ?? null)}</span>
        </div>
        {artifact?.text_content && (
          <IconBtn tip="Copy" onClick={() => navigator.clipboard.writeText(artifact.text_content!)}>
            <Copy className="h-4 w-4" />
          </IconBtn>
        )}
      </div>
      {/* Content — PDFs render full-height directly, others use scrollable area */}
      {loading ? (
        <div className="flex flex-1 items-center justify-center">
          <Loader2 className="h-6 w-6 animate-spin text-neutral-300" />
        </div>
      ) : artifact?.artifact_type === "pdf" ? (
        <div className="flex-1 min-h-0">
          <ArtifactContent artifact={artifact} slug={slug} />
        </div>
      ) : (
        <ScrollArea.Root className="flex-1 overflow-hidden">
          <ScrollArea.Viewport className="h-full w-full">
            {artifact ? (
              <ArtifactContent artifact={artifact} slug={slug} />
            ) : (
              <div className="px-5 py-4 text-[13px] text-neutral-400">No content available.</div>
            )}
          </ScrollArea.Viewport>
          <ScrollArea.Scrollbar orientation="vertical" className="flex w-1.5 touch-none select-none p-0.5">
            <ScrollArea.Thumb className="flex-1 rounded-full bg-neutral-300" />
          </ScrollArea.Scrollbar>
        </ScrollArea.Root>
      )}
    </div>
  );
}

// ── Chat search overlay ────────────────────────────────────────────────────────

function ChatSearchOverlay({
  token,
  workspaceId,
  recentChats,
  onOpen,
  onClose,
}: {
  token: string;
  workspaceId: string;
  recentChats: Chat[];
  onOpen: (chatId: string) => void;
  onClose: () => void;
}) {
  const [query, setQuery] = useState("");
  const [searchResults, setSearchResults] = useState<ChatSearchResult[]>([]);
  const [loading, setLoading] = useState(false);
  const [active, setActive] = useState(0);
  const inputRef = useRef<HTMLInputElement>(null);
  const debounceRef = useRef<ReturnType<typeof setTimeout> | null>(null);

  // Items shown: search results when querying, recent chats when empty
  const isSearching = query.trim().length > 0;
  const displayCount = isSearching ? searchResults.length : recentChats.length;

  useEffect(() => { inputRef.current?.focus(); }, []);

  useEffect(() => {
    setActive(0);
    if (debounceRef.current) clearTimeout(debounceRef.current);
    if (!query.trim()) { setSearchResults([]); setLoading(false); return; }
    setLoading(true);
    debounceRef.current = setTimeout(() => {
      searchChats(token, workspaceId, query)
        .then(d => { setSearchResults(d.results); setActive(0); })
        .catch(() => setSearchResults([]))
        .finally(() => setLoading(false));
    }, 250);
    return () => { if (debounceRef.current) clearTimeout(debounceRef.current); };
  }, [query, token, workspaceId]);

  function selectAt(i: number) {
    if (isSearching) {
      const r = searchResults[i];
      if (r) onOpen(r.id);
    } else {
      const c = recentChats[i];
      if (c) onOpen(c.id);
    }
  }

  function handleKey(e: React.KeyboardEvent) {
    if (e.key === "ArrowDown") { e.preventDefault(); setActive(i => Math.min(i + 1, displayCount - 1)); }
    if (e.key === "ArrowUp")   { e.preventDefault(); setActive(i => Math.max(i - 1, 0)); }
    if (e.key === "Enter")     { e.preventDefault(); selectAt(active); }
    if (e.key === "Escape")    onClose();
  }

  // Group recent chats by time bucket (like ChatGPT)
  const now = Date.now();
  function bucket(iso: string) {
    const age = (now - new Date(iso).getTime()) / 1000;
    if (age < 86400)     return "Today";
    if (age < 7 * 86400) return "Previous 7 days";
    if (age < 30 * 86400) return "Previous 30 days";
    return "Older";
  }
  const grouped: { label: string; chats: Chat[] }[] = [];
  for (const c of recentChats) {
    const b = bucket(c.updated_at);
    const last = grouped[grouped.length - 1];
    if (last && last.label === b) last.chats.push(c);
    else grouped.push({ label: b, chats: [c] });
  }

  return (
    <div className="fixed inset-0 z-50 flex items-start justify-center pt-[12vh]">
      <div className="absolute inset-0 bg-black/30" onClick={onClose} />
      <div className="relative w-full max-w-[560px] mx-4 rounded-2xl border border-neutral-200/80 bg-[#1C1C1E] shadow-2xl overflow-hidden">
        {/* Search input */}
        <div className="flex items-center gap-3 px-4 py-3.5">
          <Search className="h-4 w-4 shrink-0 text-neutral-500" />
          <input
            ref={inputRef}
            value={query}
            onChange={e => setQuery(e.target.value)}
            onKeyDown={handleKey}
            placeholder="Search chats…"
            className="flex-1 bg-transparent text-[15px] text-white placeholder:text-neutral-500 outline-none"
          />
          {loading
            ? <Loader2 className="h-3.5 w-3.5 animate-spin text-neutral-500 shrink-0" />
            : <button onClick={onClose}
                className="flex h-6 w-6 shrink-0 items-center justify-center rounded text-neutral-500 hover:text-neutral-300 transition-colors">
                <X className="h-4 w-4" />
              </button>
          }
        </div>

        <div className="h-px bg-neutral-700/60" />

        {/* Body */}
        <div className="max-h-[420px] overflow-y-auto py-2">
          {isSearching ? (
            /* Search results */
            searchResults.length === 0 && !loading ? (
              <div className="px-4 py-8 text-center text-[13px] text-neutral-500">No chats found for &ldquo;{query}&rdquo;</div>
            ) : (
              searchResults.map((r, i) => (
                <button key={r.id} onClick={() => onOpen(r.id)} onMouseEnter={() => setActive(i)}
                  className={cn(
                    "flex w-full items-start gap-3 px-4 py-2.5 text-left transition-colors",
                    i === active ? "bg-neutral-700/60" : "hover:bg-neutral-700/40",
                  )}>
                  <MessageSquare className="h-4 w-4 mt-0.5 shrink-0 text-neutral-500" />
                  <div className="min-w-0 flex-1">
                    <div className="truncate text-[13px] text-white">{r.title ?? "Untitled chat"}</div>
                    {r.snippet && (
                      <div className="mt-0.5 text-[12px] text-neutral-400 line-clamp-1"
                        dangerouslySetInnerHTML={{ __html: r.snippet }} />
                    )}
                  </div>
                  <span className="shrink-0 text-[11px] text-neutral-500">{relTime(r.updated_at)}</span>
                </button>
              ))
            )
          ) : (
            /* Recent chats grouped */
            <>
              {/* New chat shortcut */}
              <button
                onClick={() => { onClose(); }}
                className="flex w-full items-center gap-3 px-4 py-2.5 text-left hover:bg-neutral-700/40 transition-colors rounded-lg mx-0">
                <div className="flex h-7 w-7 shrink-0 items-center justify-center rounded-lg bg-neutral-700">
                  <PenSquare className="h-3.5 w-3.5 text-neutral-300" />
                </div>
                <span className="text-[13px] text-white font-medium">New chat</span>
              </button>

              <div className="h-px bg-neutral-700/40 mx-4 my-1.5" />

              {grouped.length === 0 ? (
                <div className="px-4 py-4 text-[13px] text-neutral-500">No chats yet.</div>
              ) : (
                grouped.map(g => {
                  let flatOffset = 0;
                  for (const gg of grouped) {
                    if (gg.label === g.label) break;
                    flatOffset += gg.chats.length;
                  }
                  return (
                    <div key={g.label}>
                      <div className="px-4 py-1.5 text-[11px] font-medium text-neutral-500 uppercase tracking-wide">
                        {g.label}
                      </div>
                      {g.chats.map((c, ci) => {
                        const fi = flatOffset + ci;
                        return (
                          <button key={c.id} onClick={() => onOpen(c.id)} onMouseEnter={() => setActive(fi)}
                            className={cn(
                              "flex w-full items-center gap-3 px-4 py-2 text-left transition-colors",
                              fi === active && !isSearching ? "bg-neutral-700/60" : "hover:bg-neutral-700/40",
                            )}>
                            <MessageSquare className="h-4 w-4 shrink-0 text-neutral-500" />
                            <span className="flex-1 truncate text-[13px] text-neutral-100">
                              {c.title ?? "Untitled chat"}
                            </span>
                          </button>
                        );
                      })}
                    </div>
                  );
                })
              )}
            </>
          )}
        </div>
      </div>
    </div>
  );
}

// ── BYOK dialog ───────────────────────────────────────────────────────────────

function BYOKDialog({ token, onClose }: { token: string; onClose: () => void }) {
  const [openaiKey, setOpenaiKey] = useState("");
  const [anthropicKey, setAnthropicKey] = useState("");
  const [usePlatform, setUsePlatform] = useState(true);
  const [saving, setSaving] = useState(false);
  const [saved, setSaved] = useState(false);

  useEffect(() => {
    getByokStatus(token).then(s => {
      setUsePlatform(s.use_platform_keys);
    }).catch(() => {});
  }, [token]);

  async function handleSave() {
    setSaving(true);
    try {
      await saveByok(token, {
        use_platform_keys: usePlatform,
        openai_api_key: openaiKey || undefined,
        anthropic_api_key: anthropicKey || undefined,
      });
      setSaved(true);
      setTimeout(() => { setSaved(false); onClose(); }, 1000);
    } catch { /* ignore */ } finally { setSaving(false); }
  }

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center">
      <div className="absolute inset-0 bg-black/20" onClick={onClose} />
      <div className="relative w-full max-w-[440px] mx-4 rounded-2xl border border-neutral-200 bg-white shadow-2xl p-6">
        <div className="flex items-center justify-between mb-5">
          <div className="flex items-center gap-2">
            <Key className="h-4 w-4 text-[#B75D57]" />
            <span className="text-[15px] font-semibold text-neutral-800">API Keys</span>
          </div>
          <button onClick={onClose} className="text-neutral-400 hover:text-neutral-700 transition-colors">
            <X className="h-4 w-4" />
          </button>
        </div>

        <div className="space-y-4">
          {/* Platform vs BYOK toggle */}
          <div className="flex items-center justify-between rounded-xl border border-neutral-200 px-4 py-3">
            <div>
              <div className="text-[13px] font-medium text-neutral-800">Use Noteweave platform keys</div>
              <div className="text-[11px] text-neutral-400 mt-0.5">Tokens count against your plan quota</div>
            </div>
            <button onClick={() => setUsePlatform(o => !o)}
              className={cn("relative h-5 w-9 rounded-full transition-colors", usePlatform ? "bg-[#B75D57]" : "bg-neutral-200")}>
              <span className={cn("absolute top-0.5 h-4 w-4 rounded-full bg-white shadow transition-transform", usePlatform ? "translate-x-4" : "translate-x-0.5")} />
            </button>
          </div>

          {!usePlatform && (
            <>
              <div>
                <label className="text-[12px] font-medium text-neutral-600 mb-1 block">OpenAI API Key</label>
                <input type="password" value={openaiKey} onChange={e => setOpenaiKey(e.target.value)}
                  placeholder="sk-..."
                  className="w-full rounded-xl border border-neutral-200 px-3 py-2 text-[13px] text-neutral-800 outline-none focus:border-[#B75D57] font-mono" />
              </div>
              <div>
                <label className="text-[12px] font-medium text-neutral-600 mb-1 block">Anthropic API Key</label>
                <input type="password" value={anthropicKey} onChange={e => setAnthropicKey(e.target.value)}
                  placeholder="sk-ant-..."
                  className="w-full rounded-xl border border-neutral-200 px-3 py-2 text-[13px] text-neutral-800 outline-none focus:border-[#B75D57] font-mono" />
              </div>
            </>
          )}
        </div>

        <button onClick={handleSave} disabled={saving}
          className="mt-5 w-full rounded-xl bg-[#B75D57] py-2.5 text-[13px] font-semibold text-white hover:bg-[#9f4f4a] disabled:opacity-50 transition-colors flex items-center justify-center gap-2">
          {saved ? <><Check className="h-4 w-4" /> Saved!</> : saving ? <Loader2 className="h-4 w-4 animate-spin" /> : "Save"}
        </button>
      </div>
    </div>
  );
}

// ── Context usage ring ────────────────────────────────────────────────────────

function ContextRing({ pct }: { pct: number }) {
  const r = 8;
  const circ = 2 * Math.PI * r; // ~50.27
  const filled = circ * Math.min(pct / 100, 1);
  const color =
    pct >= 60 ? "#ef4444"   // red
    : pct >= 45 ? "#f59e0b" // amber
    : "#a3a3a3";             // neutral
  const label = `${Math.round(pct)}%`;

  return (
    <Tooltip.Root>
      <Tooltip.Trigger asChild>
        <div className="relative flex h-6 w-6 items-center justify-center cursor-default">
          <svg width="22" height="22" viewBox="0 0 22 22" className="-rotate-90">
            <circle cx="11" cy="11" r={r} fill="none" stroke="#e5e5e5" strokeWidth="2.5" />
            <circle cx="11" cy="11" r={r} fill="none" stroke={color} strokeWidth="2.5"
              strokeDasharray={`${filled} ${circ}`}
              strokeLinecap="round"
              style={{ transition: "stroke-dasharray 0.4s ease" }}
            />
          </svg>
          <span className="absolute text-[6px] font-bold text-neutral-500 rotate-90 leading-none">
            {pct >= 10 ? `${Math.round(pct)}` : ""}
          </span>
        </div>
      </Tooltip.Trigger>
      <Tooltip.Portal>
        <Tooltip.Content sideOffset={6}
          className="z-50 rounded-md bg-neutral-800 px-2 py-1 text-[11px] text-white shadow-md">
          Context: {label} used
          <Tooltip.Arrow className="fill-neutral-800" />
        </Tooltip.Content>
      </Tooltip.Portal>
    </Tooltip.Root>
  );
}

// ── Composer ───────────────────────────────────────────────────────────────────

function Composer({
  value, onChange, onSend, model, onModelChange, disabled,
  contextUsage, attachedFiles, onAttachFile, onDetachFile,
  artifactOptions, assetOptions, token,
}: {
  value: string; onChange: (v: string) => void;
  onSend: () => void; model: typeof MODELS[number];
  onModelChange: (m: typeof MODELS[number]) => void;
  disabled: boolean;
  contextUsage?: { pct: number; used: number; limit: number } | null;
  attachedFiles?: ArtifactMeta[];
  onAttachFile?: (a: ArtifactMeta) => void;
  onDetachFile?: (slug: string) => void;
  artifactOptions?: ArtifactMeta[];
  assetOptions?: WorkspaceAsset[];
  token?: string;
}) {
  const ref = useRef<HTMLTextAreaElement>(null);
  const [pickerOpen, setPickerOpen] = useState(false);
  const [byokOpen, setByokOpen] = useState(false);
  const pickerRef = useRef<HTMLDivElement>(null);

  function handleKeyDown(e: React.KeyboardEvent) {
    if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); onSend(); }
  }

  // Close picker on outside click
  useEffect(() => {
    function onDoc(e: MouseEvent) {
      if (pickerRef.current && !pickerRef.current.contains(e.target as Node)) {
        setPickerOpen(false);
      }
    }
    if (pickerOpen) document.addEventListener("mousedown", onDoc);
    return () => document.removeEventListener("mousedown", onDoc);
  }, [pickerOpen]);

  const attached = attachedFiles ?? [];
  const artifacts = artifactOptions ?? [];
  const assets = assetOptions ?? [];
  const unattachedArtifacts = artifacts.filter(a => !attached.find(f => f.slug === a.slug));

  return (
    <div className="w-full rounded-2xl border border-neutral-200 bg-white shadow-sm focus-within:border-neutral-300 transition-colors">
      {/* Attached file chips */}
      {attached.length > 0 && (
        <div className="flex flex-wrap gap-1.5 px-4 pt-3 pb-0">
          {attached.map(f => (
            <div key={f.slug}
              className="flex items-center gap-1 rounded-full border border-neutral-200 bg-neutral-100 px-2 py-0.5 text-[12px] text-neutral-700">
              <FileText className="h-3 w-3 text-neutral-400 shrink-0" />
              <span className="max-w-[120px] truncate">{f.title ?? f.slug}</span>
              <button type="button" onClick={() => onDetachFile?.(f.slug)}
                className="ml-0.5 flex h-3.5 w-3.5 items-center justify-center rounded-full text-neutral-400 hover:text-red-500 transition-colors">
                <X className="h-2.5 w-2.5" />
              </button>
            </div>
          ))}
        </div>
      )}
      <textarea
        ref={ref} value={value} onChange={e => onChange(e.target.value)}
        onKeyDown={handleKeyDown} disabled={disabled} rows={1}
        placeholder="Start typing…"
        className="w-full resize-none bg-transparent px-4 pt-4 pb-2 text-[15px] text-neutral-800 placeholder:text-neutral-400 outline-none"
        onInput={e => {
          const el = e.currentTarget;
          el.style.height = "auto";
          el.style.height = `${Math.min(el.scrollHeight, 200)}px`;
        }}
      />
      <div className="flex items-center justify-between px-2.5 pb-2.5 pt-1">
        <div className="flex items-center gap-1">
          {/* Attach file button with popup */}
          <div className="relative" ref={pickerRef}>
            <IconBtn tip="Attach file" onClick={() => setPickerOpen(o => !o)}>
              <Plus className="h-4 w-4" />
            </IconBtn>
            {pickerOpen && (
              <div className="absolute bottom-full left-0 mb-2 z-50 w-[240px] rounded-xl border border-neutral-200 bg-white shadow-lg py-1.5 animate-in fade-in slide-in-from-bottom-2 duration-150">
                {/* Artifacts section */}
                {unattachedArtifacts.length > 0 && (
                  <>
                    <div className="px-3 py-1 text-[10px] font-semibold uppercase tracking-wider text-neutral-400">Files</div>
                    {unattachedArtifacts.map(a => {
                      const Icon = artifactIcon(a.artifact_type);
                      return (
                        <button key={a.slug} type="button"
                          onClick={() => { onAttachFile?.(a); setPickerOpen(false); }}
                          className="flex w-full items-center gap-2 px-3 py-1.5 text-left text-[13px] text-neutral-700 hover:bg-neutral-100 transition-colors">
                          <Icon className="h-3.5 w-3.5 text-neutral-400 shrink-0" />
                          <span className="flex-1 truncate">{a.title ?? a.slug}</span>
                        </button>
                      );
                    })}
                  </>
                )}
                {/* Assets section */}
                {assets.length > 0 && (
                  <>
                    {unattachedArtifacts.length > 0 && <div className="my-1 h-px bg-neutral-100" />}
                    <div className="px-3 py-1 text-[10px] font-semibold uppercase tracking-wider text-neutral-400">Assets</div>
                    {assets.map(a => (
                      <div key={a.id}
                        className="flex w-full items-center gap-2 px-3 py-1.5 text-left text-[13px] text-neutral-500 cursor-not-allowed opacity-60">
                        <Database className="h-3.5 w-3.5 text-neutral-400 shrink-0" />
                        <span className="flex-1 truncate">{a.name}</span>
                      </div>
                    ))}
                  </>
                )}
                {unattachedArtifacts.length === 0 && assets.length === 0 && (
                  <div className="px-3 py-3 text-[12px] text-neutral-400 text-center">No files available</div>
                )}
              </div>
            )}
          </div>
          <IconBtn tip="Edit prompt"><Pencil className="h-4 w-4" /></IconBtn>
          <ModelPicker model={model} onSelect={onModelChange} />
        </div>
        <div className="flex items-center gap-1.5">
          {contextUsage && <ContextRing pct={contextUsage.pct} />}
          {token && (
            <IconBtn tip="API Keys (BYOK)" onClick={() => setByokOpen(true)}>
              <Key className="h-4 w-4" />
            </IconBtn>
          )}
          <IconBtn tip="Voice input"><Mic className="h-4 w-4" /></IconBtn>
          <button onClick={onSend} disabled={!value.trim() || disabled}
            className={cn(
              "flex h-8 w-8 items-center justify-center rounded-lg transition-colors",
              value.trim() && !disabled
                ? "bg-[#B75D57] text-white hover:bg-[#9f4f4a]"
                : "bg-neutral-200 text-neutral-400",
            )}>
            <ArrowUp className="h-4 w-4" />
          </button>
        </div>
      </div>
      {byokOpen && token && <BYOKDialog token={token} onClose={() => setByokOpen(false)} />}
    </div>
  );
}

// ── Main page ──────────────────────────────────────────────────────────────────

export default function ResearchIDEPage() {
  const router = useRouter();
  const { user, token, isLoaded, isSignedIn, logout } = useAuth();

  // Redirect if not auth'd
  useEffect(() => {
    if (isLoaded && !isSignedIn) router.push("/login?next=/research-ide");
  }, [isLoaded, isSignedIn, router]);

  // ── State ──────────────────────────────────────────────────────────────────

  const [workspaces, setWorkspaces]             = useState<Workspace[]>([]);
  const [workspacesLoading, setWorkspacesLoading] = useState(true);
  const [activeWorkspace, setActiveWorkspace]   = useState<Workspace | null>(null);
  const [newWsDialogOpen, setNewWsDialogOpen]   = useState(false);
  const [newFileOpen, setNewFileOpen]           = useState(false);

  // ── Sidebar tab ───────────────────────────────────────────────────────────
  type SidebarTab = "chats" | "files" | "assets";
  const [sidebarTab, setSidebarTab]             = useState<SidebarTab>("chats");

  // ── Assets ────────────────────────────────────────────────────────────────
  const [assets, setAssets]                     = useState<WorkspaceAsset[]>([]);
  const [assetsLoading, setAssetsLoading]       = useState(false);
  const fileInputRef                            = useRef<HTMLInputElement>(null);

  const [chats, setChats]                       = useState<Chat[]>([]);
  const [chatsLoading, setChatsLoading]         = useState(false);
  const [activeChat, setActiveChat]             = useState<Chat | null>(null);

  const [model, setModel]                       = useState(MODELS[0]);
  const [input, setInput]                       = useState("");
  const [sidebarOpen, setSidebarOpen]           = useState(true);
  const [artifactsOpen, setArtifactsOpen]       = useState(false);
  const [searchOpen, setSearchOpen]             = useState(false);
  const [openArtifactSlug, setOpenArtifactSlug] = useState<string | null>(null);

  // ── File panel state — flips true the first time backend produces a file ──
  const [filesCreated, setFilesCreated]         = useState(false);
  // activeArtifactSlug — what's open in the centre file viewer
  const [centreArtifact, setCentreArtifact]     = useState<{ chatId: string; slug: string } | null>(null);
  const [centreArtifactList, setCentreArtifactList] = useState<ArtifactMeta[]>([]);
  // All artifacts for active chat — used by + picker regardless of centre panel state
  const [allChatArtifacts, setAllChatArtifacts]   = useState<ArtifactMeta[]>([]);

  // ── Chat / WS state ────────────────────────────────────────────────────────
  // session_id for the active chat (set when chat is created / loaded)
  const [sessionId, setSessionId]               = useState<string | null>(null);
  const [chatItems, setChatItems]               = useState<ChatItem[]>([]);
  const [pipelineActive, setPipelineActive]     = useState(false);
  const [currentAgent, setCurrentAgent]         = useState("");
  const bottomRef                               = useRef<HTMLDivElement>(null);
  const pendingMsgRef                           = useRef<string | null>(null);
  const [chatPanelWidth, setChatPanelWidth]     = useState(400);
  const dragRef                                 = useRef<{ startX: number; startW: number } | null>(null);

  function onResizeStart(e: React.MouseEvent) {
    e.preventDefault();
    dragRef.current = { startX: e.clientX, startW: chatPanelWidth };
    function onMove(ev: MouseEvent) {
      if (!dragRef.current) return;
      const delta = dragRef.current.startX - ev.clientX; // drag left = wider
      setChatPanelWidth(Math.max(280, Math.min(700, dragRef.current.startW + delta)));
    }
    function onUp() {
      dragRef.current = null;
      window.removeEventListener("mousemove", onMove);
      window.removeEventListener("mouseup", onUp);
    }
    window.addEventListener("mousemove", onMove);
    window.addEventListener("mouseup", onUp);
  }
  const sendMessageRef                          = useRef<((text: string, overrides?: Record<string, string>) => void) | null>(null);

  // ── Context usage ring ────────────────────────────────────────────────────
  const [contextUsage, setContextUsage]         = useState<{ pct: number; used: number; limit: number } | null>(null);

  // ── Attached files (file picker chips in composer) ────────────────────────
  const [attachedFiles, setAttachedFiles]       = useState<ArtifactMeta[]>([]);

  // ── Load workspaces ────────────────────────────────────────────────────────

  const loadWorkspaces = useCallback(async () => {
    if (!token) return;
    setWorkspacesLoading(true);
    try {
      const { workspaces: list } = await listWorkspaces(token);
      setWorkspaces(list);
      if (!activeWorkspace && list.length > 0) {
        setActiveWorkspace(list[0]);
      }
    } catch { /* ignore */ } finally { setWorkspacesLoading(false); }
  }, [token, activeWorkspace]);

  useEffect(() => { if (token) loadWorkspaces(); }, [token]); // eslint-disable-line

  // ── Load assets when workspace changes ────────────────────────────────────

  const loadAssets = useCallback(async (wsId: string) => {
    if (!token) return;
    setAssetsLoading(true);
    try {
      const { assets: list } = await listAssets(token, wsId);
      setAssets(list);
    } catch { /* ignore */ } finally { setAssetsLoading(false); }
  }, [token]);

  // Load all artifacts for active chat whenever it changes (for + picker)
  useEffect(() => {
    if (!activeChat || !token) { setAllChatArtifacts([]); return; }
    listArtifacts(token, activeChat.id)
      .then(d => setAllChatArtifacts(visibleArtifacts(d.artifacts)))
      .catch(() => {});
  }, [activeChat?.id]); // eslint-disable-line

  useEffect(() => {
    if (activeWorkspace) loadAssets(activeWorkspace.id);
    else setAssets([]);
  }, [activeWorkspace?.id]); // eslint-disable-line

  async function handleUploadAsset(e: React.ChangeEvent<HTMLInputElement>) {
    const file = e.target.files?.[0];
    if (!file || !activeWorkspace || !token) return;
    e.target.value = "";
    try {
      const asset = await uploadAsset(token, activeWorkspace.id, file);
      setAssets(prev => [asset, ...prev]);
    } catch (err) {
      alert(`Upload failed: ${err instanceof Error ? err.message : String(err)}`);
    }
  }

  async function handleDeleteAsset(assetId: number) {
    if (!activeWorkspace || !token) return;
    try {
      await deleteAsset(token, activeWorkspace.id, assetId);
      setAssets(prev => prev.filter(a => a.id !== assetId));
    } catch { /* ignore */ }
  }

  // ── Load chats when workspace changes ─────────────────────────────────────

  const loadChats = useCallback(async (wsId: string) => {
    if (!token) return;
    setChatsLoading(true);
    try {
      const { chats: list } = await listChats(token, wsId);
      setChats(list);
      if (list.length > 0 && (!activeChat || !list.find(c => c.id === activeChat.id))) {
        openChatById(list[0]);
      } else if (list.length === 0) {
        setActiveChat(null);
        setSessionId(null);
      }
    } catch { /* ignore */ } finally { setChatsLoading(false); }
  }, [token]); // eslint-disable-line

  useEffect(() => {
    if (activeWorkspace) loadChats(activeWorkspace.id);
  }, [activeWorkspace?.id]); // eslint-disable-line

  // ── WS message handler ─────────────────────────────────────────────────────

  const handleWsMessage = useCallback((msg: AgentMessage) => {
    // context_usage — update ring state, don't push to chat
    if (msg.type === "context_usage") {
      setContextUsage({ pct: msg.percent, used: msg.tokens_used, limit: msg.tokens_limit });
      return;
    }

    // suggested_actions with a path → a file was written, flip into split layout
    if (msg.type === "suggested_actions") {
      if (msg.actions.some(a => a.path)) {
        setFilesCreated(true);
        // Fetch artifact list and auto-open the first one in the centre
        setActiveChat(chat => {
          if (chat && token) {
            listArtifacts(token, chat.id).then(d => {
              const visible = visibleArtifacts(d.artifacts);
              setCentreArtifactList(visible);
              if (visible.length > 0) {
                setCentreArtifact({ chatId: chat.id, slug: visible[0].slug });
              }
            }).catch(() => {});
          }
          return chat;
        });
      }
      return;
    }

    setChatItems(prev => {
      switch (msg.type) {
        case "session_snapshot": {
          setPipelineActive(msg.pipeline_active);
          if (msg.current_agent) setCurrentAgent(msg.current_agent);
          // Flush pending first message
          const pending = pendingMsgRef.current;
          if (pending) {
            pendingMsgRef.current = null;
            setTimeout(() => sendMessageRef.current?.(pending), 0);
          }
          return prev;
        }
        case "agent_switch": {
          setCurrentAgent(msg.agent);
          return [...prev, { kind: "agent_switch", agent: msg.agent, id: uuidv4() }];
        }
        case "thought":
          return [...prev, { kind: "thought", agent: msg.agent, text: msg.text, id: uuidv4() }];
        case "stream": {
          const last = prev[prev.length - 1];
          if (last?.kind === "stream" && !last.done)
            return [...prev.slice(0, -1), { ...last, chunks: [...last.chunks, msg.text] }];
          return [...prev, { kind: "stream", agent: msg.agent, chunks: [msg.text], id: uuidv4(), done: false }];
        }
        case "tool_call":
          return [...prev, { kind: "tool_call", agent: msg.agent, tool: msg.tool, args: msg.args, id: uuidv4() }];
        case "tool_result": {
          const idx = [...prev].reverse().findIndex(i => i.kind === "tool_call" && i.tool === msg.tool && !("result" in i && i.result));
          if (idx >= 0) {
            const ri = prev.length - 1 - idx;
            const u = [...prev];
            u[ri] = { ...(u[ri] as Extract<ChatItem, { kind: "tool_call" }>), result: msg.result };
            return u;
          }
          return prev;
        }
        case "action": {
          if (msg.tool === "ask_user_batch") {
            const questions = (msg.args as { questions?: AskQuestion[] }).questions ?? [];
            return [...prev, { kind: "ask_user", agent: msg.agent, questions, id: uuidv4() }];
          }
          return prev;
        }
        case "permission_request":
          return [...prev, { kind: "permission", agent: msg.agent, tool: msg.tool, summary: msg.summary, id: uuidv4() }];
        case "user_message":
          return [...prev, { kind: "user", text: msg.text, id: uuidv4() }];
        case "done": {
          setPipelineActive(false); setCurrentAgent("");
          // Refresh artifact list in case more files were written this run
          setActiveChat(chat => {
            if (chat && token) {
              listArtifacts(token, chat.id).then(d => {
                setCentreArtifactList(visibleArtifacts(d.artifacts));
              }).catch(() => {});
            }
            return chat;
          });
          return [...prev.map(i => i.kind === "stream" && !i.done ? { ...i, done: true } : i),
                  { kind: "done", message: msg.message, id: uuidv4() }];
        }
        case "error":
          setPipelineActive(false); setCurrentAgent("");
          return [...prev, { kind: "error", message: msg.message, id: uuidv4() }];
        case "quota_exceeded":
          setPipelineActive(false); setCurrentAgent("");
          return [...prev, { kind: "error", message: msg.message, id: uuidv4() }];
        case "restore_start":
          // Clear any stale items before replay fills in the history
          return [];
        case "restore_end":
          return prev.map(i => i.kind === "stream" && !i.done ? { ...i, done: true } : i);
        default: return prev;
      }
    });
  }, []);

  const handleTitleChange = useCallback((title: string) => {
    setActiveChat(prev => prev ? { ...prev, title } : prev);
    setChats(prev => prev.map(c => c.session_id === sessionId ? { ...c, title } : c));
    // Persist to DB
    if (activeChat && token) {
      updateChat(token, activeChat.workspace_id, activeChat.id, { title }).catch(() => {});
    }
  }, [activeChat, sessionId, token]);

  // ── Browser fetch_pdf handler ──────────────────────────────────────────────
  // Backend sends action:{tool:"fetch_pdf", args:{urls, slug}} when agent needs
  // a PDF that requires a residential IP (bioRxiv, medRxiv). Browser fetches it
  // and returns base64 bytes back as an observation.
  const handleFetchPdf = useCallback(async (urls: string[], slug: string) => {
    const MAX = 20 * 1024 * 1024;
    const attempts: { url: string; status: number | string; error?: string }[] = [];
    for (const url of urls) {
      try {
        const res = await fetch(url, {
          headers: { "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/124.0 Safari/537.36" },
        });
        attempts.push({ url, status: res.status });
        if (!res.ok) continue;
        const buf = await res.arrayBuffer();
        if (buf.byteLength > MAX) continue;
        const b64 = btoa(String.fromCharCode(...new Uint8Array(buf)));
        return { ok: true, url_used: url, bytes_base64: b64, size: buf.byteLength };
      } catch (e) {
        attempts.push({ url, status: "ERR", error: String(e) });
      }
    }
    return { ok: false, attempts };
  }, []);

  // ── Socket ─────────────────────────────────────────────────────────────────
  // sendRef lets handleWsMessage call send() without circular deps.
  const sendRef = useRef<((msg: object) => void) | null>(null);
  // Refs for latest chat/token so write_file handler has non-stale values
  const activeChatRef = useRef<typeof activeChat>(null);
  const tokenRef = useRef<string | null>(null);
  activeChatRef.current = activeChat;
  tokenRef.current = token ?? null;

  // Intercept client-side tools before they reach the message handler.
  const handleWsMessageFinal = useCallback((msg: AgentMessage) => {
    if (msg.type === "action") {
      // write_file: save content as artifact in DB, then ACK
      if (msg.tool === "write_file") {
        // ACK immediately so agent isn't blocked
        sendRef.current?.({ type: "observation", tool: "write_file", result: JSON.stringify({ success: true }) });
        // Persist to DB in the background (skip hidden context files)
        const chat = activeChatRef.current;
        const tok = tokenRef.current;
        if (chat && tok) {
          const { path, content } = msg.args as { path: string; content: string };
          // Strip .noteweave/ prefix, session-scoping path, then sanitise
          const rawSlug = path
            .replace(/^.*\.noteweave\//, "")           // strip up to .noteweave/
            .replace(/^sessions\/[^/]+\//, "")          // strip sessions/<id>/
            .replace(/[^a-zA-Z0-9._/-]/g, "_")          // sanitise
            .replace(/\//g, "_")                        // flatten remaining slashes
            .replace(/^_+|_+$/g, "");
          const slug = rawSlug;
          if (!isUserVisibleArtifact(slug)) {
            handleWsMessage(msg);
            return;
          }
          const ext = path.split(".").pop()?.toLowerCase() ?? "md";
          const artifactType = ext === "html" ? "html" : ext === "json" ? "json" : "markdown";
          const title = path.split("/").pop() ?? slug;
          upsertArtifact(tok, chat.id, slug, {
            title,
            artifact_type: artifactType,
            text_content: content,
            session_id: chat.session_id ?? undefined,
          }).then(meta => {
            // Update centre artifact list + all-chat list
            const updater = (prev: ArtifactMeta[]) => {
              const exists = prev.find(a => a.slug === meta.slug);
              if (exists) return prev.map(a => a.slug === meta.slug ? { ...a, ...meta } : a);
              return [...prev, meta];
            };
            setCentreArtifactList(updater);
            setAllChatArtifacts(updater);
            // Auto-open the first artifact written this session
            if (!centreArtifact && chat) {
              setFilesCreated(true);
              setCentreArtifact({ chatId: chat.id, slug: meta.slug });
            }
          }).catch(() => {});
        }
        // Pass through so tool_call bubble renders
        handleWsMessage(msg);
        return;
      }
      // write_file_binary (PDF): save base64 as pdf artifact then ACK
      if (msg.tool === "write_file_binary") {
        sendRef.current?.({ type: "observation", tool: "write_file_binary", result: JSON.stringify({ success: true }) });
        const chat = activeChatRef.current;
        const tok = tokenRef.current ?? token;
        if (chat && tok) {
          const { path, content } = msg.args as { path: string; content: string };
          const slug = path.replace(/^.*\.noteweave\//, "").replace(/[^a-zA-Z0-9._-]/g, "_").replace(/^_+|_+$/g, "");
          const title = path.split("/").pop() ?? slug;
          upsertArtifact(tok, chat.id, slug, {
            title,
            artifact_type: "pdf",
            text_content: content,
            session_id: chat.session_id ?? undefined,
          }).then(meta => {
            setCentreArtifactList(prev => {
              const exists = prev.find(a => a.slug === meta.slug);
              if (exists) return prev.map(a => a.slug === meta.slug ? { ...a, ...meta } : a);
              return [...prev, meta];
            });
            if (!centreArtifact && chat) {
              setFilesCreated(true);
              setCentreArtifact({ chatId: chat.id, slug: meta.slug });
            }
          }).catch(() => {});
        }
        return;
      }
      // fetch_pdf: browser fetches with user's IP, returns base64 bytes
      if (msg.tool === "fetch_pdf") {
        const { urls, slug } = msg.args as { urls: string[]; slug: string };
        handleFetchPdf(urls, slug).then(result => {
          sendRef.current?.({ type: "observation", tool: "fetch_pdf", result: JSON.stringify(result) });
        });
        return;
      }
    }
    handleWsMessage(msg);
  }, [handleWsMessage, handleFetchPdf, centreArtifact]);

  const { status: wsStatus2, send: send2, sendMessage: sendMsg2, sendStop: sendStop2,
          sendPermissionDecision: sendPerm2, sendUserAnswer: sendAnswer2 } = useAgentSocket({
    sessionId: sessionId ?? "",
    token: token ?? "",
    onMessage: handleWsMessageFinal,
    onTitleChange: handleTitleChange,
    enabled: !!sessionId && !!token,
  });

  sendRef.current = send2;
  sendMessageRef.current = sendMsg2;

  // Scroll to bottom only when user is already near bottom (within 120px)
  const chatScrollRef = useRef<HTMLDivElement>(null);
  useEffect(() => {
    const el = chatScrollRef.current;
    if (!el) return;
    const distFromBottom = el.scrollHeight - el.scrollTop - el.clientHeight;
    if (distFromBottom < 120) {
      bottomRef.current?.scrollIntoView({ behavior: "smooth" });
    }
  }, [chatItems]);

  // ⌘K / Ctrl+K → open search overlay
  useEffect(() => {
    function onKey(e: KeyboardEvent) {
      if ((e.metaKey || e.ctrlKey) && e.key === "k") { e.preventDefault(); setSearchOpen(o => !o); }
    }
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, []);

  // ── Open a chat (load its session_id) ────────────────────────────────────

  function openChatByIdStr(chatId: string) {
    const chat = chats.find(c => c.id === chatId);
    if (chat) openChatById(chat);
  }

  function openChatById(chat: Chat) {
    setActiveChat(chat);
    setChatItems([]);
    setPipelineActive(false);
    setCurrentAgent("");
    setFilesCreated(false);
    setCentreArtifact(null);
    setCentreArtifactList([]); setAllChatArtifacts([]);
    setContextUsage(null);
    setAttachedFiles([]);
    pendingMsgRef.current = null;
    // Use existing session_id or generate a new one
    const sid = chat.session_id ?? `web_${uuidv4().replace(/-/g, "")}`;
    setSessionId(sid);
    // If we just generated a new session_id, persist it
    if (!chat.session_id && token) {
      updateChat(token, chat.workspace_id, chat.id, { session_id: sid }).catch(() => {});
    }
    // Restore messages + artifacts in parallel — independent, non-blocking
    const tok = tokenRef.current ?? token;
    if (tok) {
      // Load persisted messages and reconstruct chatItems
      listMessages(tok, chat.id).then(({ messages }) => {
        if (messages.length > 0) {
          const items: ChatItem[] = messages.map(m => {
            if (m.role === "user") {
              return { kind: "user", text: m.content, id: uuidv4() };
            }
            const meta = m.metadata ?? {};
            const kind = meta.kind as string | undefined;
            if (kind === "agent_switch") {
              return { kind: "agent_switch", agent: (meta.agent as string) || m.agent || "", id: uuidv4() };
            }
            if (kind === "call") {
              return { kind: "tool_call", agent: m.agent || "", tool: (meta.tool as string) || "", args: String(meta.args ?? ""), id: uuidv4() };
            }
            // Default: stream/assistant text
            return { kind: "stream", agent: m.agent || "", chunks: [m.content], done: true, id: uuidv4() };
          });
          setChatItems(items);
        }
      }).catch(() => {});

      // Restore centre panel if this chat has artifacts
      listArtifacts(tok, chat.id).then(d => {
        const visible = visibleArtifacts(d.artifacts);
        if (visible.length > 0) {
          setCentreArtifactList(visible);
          setCentreArtifact({ chatId: chat.id, slug: visible[0].slug });
          setFilesCreated(true);
        }
      }).catch(() => {});
    }
  }

  // ── Create a new chat ─────────────────────────────────────────────────────

  function handleNewChat() {
    // Don't create a DB row yet — just reset to the landing/welcome state.
    // The chat row is created lazily when the user sends their first message.
    setActiveChat(null);
    setSessionId(null);
    setChatItems([]);
    setPipelineActive(false);
    setCurrentAgent("");
    setFilesCreated(false);
    setCentreArtifact(null);
    setCentreArtifactList([]); setAllChatArtifacts([]);
    setContextUsage(null);
    setAttachedFiles([]);
    setInput("");
    pendingMsgRef.current = null;
  }

  // ── Send message ───────────────────────────────────────────────────────────

  async function handleSend() {
    const rawText = input.trim();
    if (!rawText || !token || pipelineActive) return;
    setInput("");
    // Prepend file reference markers for any attached files
    const fileRefs = attachedFiles.map(f => `[file: ${f.slug}]`).join(" ");
    const text = fileRefs ? `${fileRefs}\n${rawText}` : rawText;
    setAttachedFiles([]);

    // Build model overrides — only needed when user picks non-default model
    const overrides: Record<string, string> = {};
    if (model.id !== "gpt-5.4") {
      for (const a of ["lead", "orchestrator", "scoping", "exploration", "search_sub", "analyze_sub", "writer_sub"])
        overrides[a] = model.id;
    }

    // If no chat, create one first
    if (!activeChat && activeWorkspace) {
      const chat = await createChat(token, activeWorkspace.id, { title: text.slice(0, 60) });
      setChats(prev => [chat, ...prev]);
      openChatById(chat);
      // openChatById sets a new sessionId — socket will connect, session_snapshot fires,
      // then pendingMsgRef is flushed. Store message now.
      pendingMsgRef.current = text;
      setPipelineActive(true);
      setChatItems(prev => [...prev, { kind: "user", text, id: uuidv4() }]);
      return;
    }

    setPipelineActive(true);
    setChatItems(prev => [...prev, { kind: "user", text, id: uuidv4() }]);
    sendMsg2(text, Object.keys(overrides).length ? overrides : undefined);
  }

  // ── Permission + ask_user handlers ────────────────────────────────────────

  function handlePermission(approved: boolean, tool: string, remember: boolean) {
    sendPerm2(approved, tool, remember);
    setChatItems(prev => prev.map(i =>
      i.kind === "permission" && i.tool === tool && !i.resolved ? { ...i, resolved: true } : i
    ));
  }

  function handleAskUser(id: string, answers: Record<string, string | string[]>) {
    sendAnswer2(JSON.stringify(answers));
    setChatItems(prev => prev.map(i => i.kind === "ask_user" && i.id === id ? { ...i, answered: true } : i));
  }

  // ── Workspace actions ──────────────────────────────────────────────────────

  async function handleDeleteChat(chat: Chat) {
    if (!token) return;
    try {
      await deleteChat(token, chat.workspace_id, chat.id);
      setChats(prev => prev.filter(c => c.id !== chat.id));
      if (activeChat?.id === chat.id) {
        setActiveChat(null);
        setSessionId(null);
        setChatItems([]);
        setPipelineActive(false);
        setCurrentAgent("");
        setFilesCreated(false);
        setCentreArtifact(null);
        setCentreArtifactList([]); setAllChatArtifacts([]);
      }
    } catch { /* ignore */ }
  }

  async function handleCreateFile(name: string, content: string) {
    if (!token || !activeChat) return;
    const ext = name.split(".").pop()?.toLowerCase() ?? "md";
    const artifactType = ext === "html" ? "html" : ext === "json" ? "json" : "markdown";
    const slug = name.replace(/[^a-zA-Z0-9._-]/g, "_");
    try {
      const meta = await upsertArtifact(token, activeChat.id, slug, {
        title: name,
        artifact_type: artifactType,
        text_content: content,
        session_id: activeChat.session_id ?? undefined,
      });
      setAllChatArtifacts(prev => [...prev, meta]);
      setCentreArtifactList(prev => [...prev, meta]);
      setFilesCreated(true);
      setCentreArtifact({ chatId: activeChat.id, slug: meta.slug });
    } catch { /* ignore */ }
  }

  function handleSelectWorkspace(ws: Workspace) {
    setActiveWorkspace(ws);
    setActiveChat(null);
    setSessionId(null);
    setChatItems([]);
    setPipelineActive(false);
    setCurrentAgent("");
    setChats([]);
    setAssets([]);
    setArtifactsOpen(false);
    setOpenArtifactSlug(null);
  }

  function handleLogout() { logout(); router.push("/"); }

  // ── Guards ────────────────────────────────────────────────────────────────

  if (!isLoaded) return (
    <div className="flex h-screen items-center justify-center bg-[#F7F6F3]">
      <Loader2 className="h-8 w-8 animate-spin text-neutral-300" />
    </div>
  );
  if (!isSignedIn || !user || !token) return null;

  const firstName = (user.name || user.email).split(" ")[0];

  // Layout modes:
  // - welcome: no active chat, composer centred, no file panel
  // - chat-only: active chat, no artifacts yet, chat centred
  // - chat+files: artifacts exist, chat floats right, files in centre
  const hasArtifacts = chatItems.some(i => i.kind === "done") && activeChat;
  // Grouped assets for the Assets tab
  const assetsByType = assets.reduce<Record<string, WorkspaceAsset[]>>((acc, a) => {
    const k = a.asset_type;
    if (!acc[k]) acc[k] = [];
    acc[k].push(a);
    return acc;
  }, {});

  const ASSET_GROUPS: { key: AssetType; label: string; icon: React.ComponentType<{ className?: string }> }[] = [
    { key: "paper",   label: "All papers",   icon: FileText },
    { key: "dataset", label: "All datasets", icon: Database },
    { key: "image",   label: "All images",   icon: Image },
    { key: "doc",     label: "All docs",     icon: File },
  ];

  // Files tab — artifacts grouped by chat
  const chatArtifactMap = new Map<string, { chat: Chat; slugs: ArtifactMeta[] }>();
  // populated lazily when tab is opened — for now just show active chat artifacts

  const TAB_ICONS = [
    { id: "chats" as SidebarTab, tip: "Chats",  icon: MessageSquare },
    { id: "files" as SidebarTab, tip: "Files",  icon: FileSymlink },
    { id: "assets" as SidebarTab, tip: "Assets", icon: FolderOpen },
  ];

  return (
    <Tooltip.Provider delayDuration={300}>
      {/* hidden file input for uploads */}
      <input ref={fileInputRef} type="file" className="hidden"
        accept=".pdf,.doc,.docx,.txt,.md,.csv,.json,.png,.jpg,.jpeg,.gif,.webp"
        onChange={handleUploadAsset}
      />
      <div className="flex h-screen overflow-hidden bg-[#F7F6F3] text-neutral-900 font-sans">

        {/* ── Sidebar ── */}
        {/* Collapsed rail — icon-only when sidebar is closed */}
        {!sidebarOpen && (
          <aside className="flex w-[52px] shrink-0 flex-col items-center border-r border-neutral-200/80 bg-[#F2F0EC] py-3">
            <div className="flex h-8 w-8 items-center justify-center rounded-lg overflow-hidden shadow-sm">
              <NextImage src="/noteweave-symbol.jpg" alt="Noteweave" width={32} height={32} className="object-cover" />
            </div>
            <div className="mt-3 flex flex-col items-center gap-1">
              <IconBtn tip="Open sidebar" onClick={() => setSidebarOpen(true)}>
                <PanelLeft className="h-4 w-4" />
              </IconBtn>
              {TAB_ICONS.map(t => (
                <IconBtn key={t.id} tip={t.tip}
                  active={sidebarTab === t.id}
                  onClick={() => { setSidebarTab(t.id); setSidebarOpen(true); }}>
                  <t.icon className="h-4 w-4" />
                </IconBtn>
              ))}
              <IconBtn tip="New chat" onClick={handleNewChat}>
                <PenSquare className="h-4 w-4" />
              </IconBtn>
            </div>
            <div className="mt-auto">
              <UserMenu name={user.name} email={user.email}
                avatarUrl={user.avatar_url} plan={user.plan}
                onLogout={handleLogout} collapsed />
            </div>
          </aside>
        )}

        {sidebarOpen && (
          <aside className="flex w-[248px] shrink-0 flex-col border-r border-neutral-200/80 bg-[#F2F0EC]">
            {/* Top: logo + collapse */}
            <div className="flex items-center justify-between px-3 pt-3 pb-2">
              <div className="flex h-8 w-8 items-center justify-center rounded-lg overflow-hidden shadow-sm">
                <NextImage src="/noteweave-symbol.jpg" alt="Noteweave" width={32} height={32} className="object-cover" />
              </div>
              <IconBtn tip="Collapse sidebar" onClick={() => setSidebarOpen(false)}>
                <PanelLeft className="h-4 w-4" />
              </IconBtn>
            </div>

            {/* Workspace switcher */}
            <div className="px-2 pb-1">
              <WorkspaceSwitcher
                workspace={activeWorkspace}
                workspaces={workspaces}
                loading={workspacesLoading}
                onSelect={handleSelectWorkspace}
                onNew={() => setNewWsDialogOpen(true)}
              />
            </div>

            {/* 3-tab bar */}
            <div className="px-2 pb-2">
              <div className="flex items-center gap-0.5 rounded-xl bg-neutral-200/60 p-1">
                {TAB_ICONS.map(t => (
                  <button key={t.id} onClick={() => setSidebarTab(t.id)}
                    className={cn(
                      "flex flex-1 items-center justify-center gap-1.5 rounded-lg py-1.5 text-[12px] font-medium transition-colors",
                      sidebarTab === t.id
                        ? "bg-white text-neutral-900 shadow-sm"
                        : "text-neutral-500 hover:text-neutral-700",
                    )}>
                    <t.icon className="h-3.5 w-3.5 shrink-0" />
                    <span>{t.tip}</span>
                  </button>
                ))}
              </div>
            </div>

            <Separator.Root className="mx-3 mb-2 h-px bg-neutral-200/80" />

            {/* ── Chats tab ── */}
            {sidebarTab === "chats" && (
              <>
                <div className="px-2 pb-1.5 space-y-0.5">
                  <button onClick={handleNewChat}
                    className="flex w-full items-center gap-2 rounded-lg px-2.5 py-[7px] text-[13px] text-neutral-600 hover:bg-neutral-200/50 transition-colors">
                    <PenSquare className="h-3.5 w-3.5 shrink-0" /> New chat
                  </button>
                  <button onClick={() => setSearchOpen(true)}
                    className="flex w-full items-center gap-2 rounded-lg px-2.5 py-[7px] text-[13px] text-neutral-600 hover:bg-neutral-200/50 transition-colors">
                    <Search className="h-3.5 w-3.5 shrink-0" /> Search
                    <kbd className="ml-auto text-[10px] text-neutral-400 font-mono">⌘K</kbd>
                  </button>
                </div>
                <div className="px-3 pb-1 text-[11px] font-medium text-neutral-400 uppercase tracking-wide">
                  All chats
                </div>
                <ScrollArea.Root className="flex-1 overflow-hidden">
                  <ScrollArea.Viewport className="h-full w-full px-2">
                    <div className="space-y-0.5 pb-2">
                      {chatsLoading ? (
                        <div className="flex justify-center py-4"><Loader2 className="h-4 w-4 animate-spin text-neutral-300" /></div>
                      ) : chats.length === 0 ? (
                        <div className="px-2.5 py-4 text-[12px] text-neutral-400">
                          {activeWorkspace ? "No chats yet." : "Select a workspace."}
                        </div>
                      ) : chats.map(c => (
                        <div key={c.id} className={cn(
                          "group flex w-full items-center rounded-lg text-[13px] transition-colors",
                          c.id === activeChat?.id
                            ? "bg-neutral-200/70 font-medium text-neutral-900"
                            : "text-neutral-600 hover:bg-neutral-200/50",
                        )}>
                          <button onClick={() => openChatById(c)}
                            className="flex-1 truncate px-2.5 py-[7px] text-left min-w-0">
                            {c.title ?? "New chat"}
                          </button>
                          <DropdownMenu.Root>
                            <DropdownMenu.Trigger asChild>
                              <button className="mr-1 flex h-5 w-5 shrink-0 items-center justify-center rounded opacity-0 group-hover:opacity-100 hover:bg-neutral-300/60 transition-all outline-none">
                                <MoreHorizontal className="h-3 w-3" />
                              </button>
                            </DropdownMenu.Trigger>
                            <DropdownMenu.Portal>
                              <DropdownMenu.Content align="end" sideOffset={4}
                                className="z-50 min-w-[140px] rounded-xl border border-neutral-200 bg-white py-1 shadow-lg">
                                <DropdownMenu.Item
                                  onSelect={() => handleDeleteChat(c)}
                                  className="flex cursor-pointer items-center gap-2 px-3 py-2 text-[13px] text-red-600 hover:bg-red-50 outline-none">
                                  <Trash2 className="h-3.5 w-3.5 shrink-0" />
                                  Delete
                                </DropdownMenu.Item>
                              </DropdownMenu.Content>
                            </DropdownMenu.Portal>
                          </DropdownMenu.Root>
                        </div>
                      ))}
                    </div>
                  </ScrollArea.Viewport>
                  <ScrollArea.Scrollbar orientation="vertical" className="flex w-1.5 touch-none select-none p-0.5">
                    <ScrollArea.Thumb className="flex-1 rounded-full bg-neutral-300" />
                  </ScrollArea.Scrollbar>
                </ScrollArea.Root>
              </>
            )}

            {/* ── Files tab (artifacts tree) ── */}
            {sidebarTab === "files" && (
              <ScrollArea.Root className="flex-1 overflow-hidden">
                <ScrollArea.Viewport className="h-full w-full px-2">
                  <div className="pb-2">
                    <div className="flex items-center justify-between px-1 py-1.5">
                      <span className="text-[12px] font-semibold text-neutral-600">All files</span>
                      <div className="flex items-center gap-0.5">
                        <Tooltip.Root>
                          <Tooltip.Trigger asChild>
                            <button onClick={() => fileInputRef.current?.click()}
                              className="flex h-6 w-6 items-center justify-center rounded text-neutral-400 hover:text-neutral-700 hover:bg-neutral-200/60 transition-colors">
                              <Upload className="h-3.5 w-3.5" />
                            </button>
                          </Tooltip.Trigger>
                          <Tooltip.Portal>
                            <Tooltip.Content sideOffset={4} className="z-50 rounded-md bg-neutral-800 px-2 py-1 text-[11px] text-white shadow-md">
                              Upload file <Tooltip.Arrow className="fill-neutral-800" />
                            </Tooltip.Content>
                          </Tooltip.Portal>
                        </Tooltip.Root>
                        <Tooltip.Root>
                          <Tooltip.Trigger asChild>
                            <button onClick={() => setNewFileOpen(true)}
                              className="flex h-6 w-6 items-center justify-center rounded text-neutral-400 hover:text-neutral-700 hover:bg-neutral-200/60 transition-colors">
                              <Plus className="h-3.5 w-3.5" />
                            </button>
                          </Tooltip.Trigger>
                          <Tooltip.Portal>
                            <Tooltip.Content sideOffset={4} className="z-50 rounded-md bg-neutral-800 px-2 py-1 text-[11px] text-white shadow-md">
                              New file <Tooltip.Arrow className="fill-neutral-800" />
                            </Tooltip.Content>
                          </Tooltip.Portal>
                        </Tooltip.Root>
                      </div>
                    </div>
                    {chats.filter(c => c.title).map(c => (
                      <ChatArtifactTree key={c.id} chat={c} token={token}
                        active={c.id === activeChat?.id}
                        workspaceId={activeWorkspace?.id ?? ""}
                        onAssetAdded={asset => setAssets(prev => [asset, ...prev])}
                        onOpenArtifact={(slug) => {
                          if (c.id !== activeChat?.id) openChatById(c);
                          setFilesCreated(true);
                          listArtifacts(token, c.id).then(d => {
                            setCentreArtifactList(visibleArtifacts(d.artifacts));
                            setCentreArtifact({ chatId: c.id, slug });
                          }).catch(() => {
                            setCentreArtifact({ chatId: c.id, slug });
                          });
                        }}
                      />
                    ))}
                    {chats.length === 0 && (
                      <div className="px-2 py-4 text-[12px] text-neutral-400">No files yet.</div>
                    )}
                  </div>
                </ScrollArea.Viewport>
                <ScrollArea.Scrollbar orientation="vertical" className="flex w-1.5 touch-none select-none p-0.5">
                  <ScrollArea.Thumb className="flex-1 rounded-full bg-neutral-300" />
                </ScrollArea.Scrollbar>
              </ScrollArea.Root>
            )}

            {/* ── Assets tab ── */}
            {sidebarTab === "assets" && (
              <ScrollArea.Root className="flex-1 overflow-hidden">
                <ScrollArea.Viewport className="h-full w-full px-2">
                  <div className="pb-4 space-y-3">
                    {ASSET_GROUPS.map(g => {
                      const items = assetsByType[g.key] ?? [];
                      return (
                        <AssetGroup
                          key={g.key}
                          label={g.label}
                          icon={g.icon}
                          items={items}
                          workspaceId={activeWorkspace?.id ?? ""}
                          token={token}
                          onUpload={() => fileInputRef.current?.click()}
                          onDelete={handleDeleteAsset}
                        />
                      );
                    })}
                    {assetsLoading && (
                      <div className="flex justify-center py-4"><Loader2 className="h-4 w-4 animate-spin text-neutral-300" /></div>
                    )}
                  </div>
                </ScrollArea.Viewport>
                <ScrollArea.Scrollbar orientation="vertical" className="flex w-1.5 touch-none select-none p-0.5">
                  <ScrollArea.Thumb className="flex-1 rounded-full bg-neutral-300" />
                </ScrollArea.Scrollbar>
              </ScrollArea.Root>
            )}

            {/* User footer */}
            <div className="border-t border-neutral-200/80 p-2">
              <UserMenu
                name={user.name} email={user.email}
                avatarUrl={user.avatar_url} plan={user.plan}
                onLogout={handleLogout}
              />
            </div>
          </aside>
        )}

        {/* ── Main column ── */}
        <div className="flex flex-1 flex-col min-w-0">
          {/* Header */}
          <header className="flex h-12 shrink-0 items-center justify-between border-b border-neutral-200/80 px-4">
            <div className="flex items-center gap-2.5 min-w-0">
              <button onClick={() => router.push("/dashboard")}
                className="flex h-7 w-7 shrink-0 items-center justify-center rounded-lg overflow-hidden hover:opacity-80 transition-opacity"
                title="Back to dashboard">
                <NextImage src="/noteweave-symbol.jpg" alt="Noteweave" width={28} height={28} className="object-cover" />
              </button>
              <span className="truncate text-sm font-medium text-neutral-800">
                {activeChat?.title ?? (activeWorkspace?.name ?? "Research IDE")}
              </span>
            </div>
            <div className="flex items-center gap-1">
              <IconBtn tip="New chat" onClick={handleNewChat}>
                <PenSquare className="h-4 w-4" />
              </IconBtn>
              <DropdownMenu.Root>
                <DropdownMenu.Trigger asChild>
                  <button className="flex h-7 w-7 items-center justify-center rounded-lg text-neutral-500 hover:bg-neutral-100 hover:text-neutral-800 transition-colors outline-none">
                    <MoreHorizontal className="h-4 w-4" />
                  </button>
                </DropdownMenu.Trigger>
                <DropdownMenu.Portal>
                  <DropdownMenu.Content align="end" sideOffset={4}
                    className="z-50 min-w-[160px] rounded-xl border border-neutral-200 bg-white py-1 shadow-lg">
                    {activeChat && (
                      <DropdownMenu.Item
                        onSelect={() => handleDeleteChat(activeChat)}
                        className="flex cursor-pointer items-center gap-2 px-3 py-2 text-[13px] text-red-600 hover:bg-red-50 outline-none">
                        <Trash2 className="h-3.5 w-3.5 shrink-0" />
                        Delete chat
                      </DropdownMenu.Item>
                    )}
                  </DropdownMenu.Content>
                </DropdownMenu.Portal>
              </DropdownMenu.Root>
            </div>
          </header>

          {/* Body */}
          <div className="flex flex-1 min-h-0">

            {/* Centre file viewer — shown once first artifact arrives */}
            {filesCreated && centreArtifact && (
              <CentreArtifactViewer
                chatId={centreArtifact.chatId}
                slug={centreArtifact.slug}
                token={token}
                artifacts={centreArtifactList}
                onSelect={slug => setCentreArtifact({ chatId: centreArtifact.chatId, slug })}
                onCloseTab={closedSlug => {
                  // Delete from DB then remove from list
                  deleteArtifact(token, centreArtifact.chatId, closedSlug).catch(() => {});
                  const remaining = centreArtifactList.filter(a => a.slug !== closedSlug);
                  setCentreArtifactList(remaining);
                  if (closedSlug === centreArtifact.slug) {
                    if (remaining.length > 0) {
                      setCentreArtifact({ chatId: centreArtifact.chatId, slug: remaining[0].slug });
                    } else {
                      setCentreArtifact(null);
                      setFilesCreated(false);
                    }
                  }
                }}
              />
            )}

            {/* Chat column — centred when no files, resizable right panel when files exist */}
            {filesCreated && (
              <div
                onMouseDown={onResizeStart}
                className="w-1 shrink-0 cursor-col-resize hover:bg-[#B75D57]/30 transition-colors border-l border-neutral-200/80"
                style={{ userSelect: "none" }}
              />
            )}
            <main
              className={cn("flex flex-col min-w-0", filesCreated ? "shrink-0 bg-[#F7F6F3]" : "flex-1 items-center justify-center px-6 min-h-0")}
              style={filesCreated ? { width: chatPanelWidth } : undefined}>
              {!activeChat && !filesCreated ? (
                /* Welcome state — only when no active chat AND no files open */
                <div className="w-full max-w-3xl flex flex-col items-center">
                  <h1 className="mb-8 text-center text-[34px] leading-tight font-semibold tracking-tight text-neutral-800">
                    {firstName}, what&rsquo;s your research goal?
                  </h1>
                  <Composer
                    value={input} onChange={setInput} onSend={handleSend}
                    model={model} onModelChange={setModel} disabled={false}
                    contextUsage={contextUsage}
                    attachedFiles={attachedFiles}
                    onAttachFile={a => setAttachedFiles(prev => prev.find(f => f.slug === a.slug) ? prev : [...prev, a])}
                    onDetachFile={slug => setAttachedFiles(prev => prev.filter(f => f.slug !== slug))}
                    artifactOptions={allChatArtifacts}
                    assetOptions={assets}
                    token={token ?? undefined}
                  />
                  <div className="mt-5 flex flex-wrap items-center justify-center gap-2">
                    {QUICK_ACTIONS.map(a => (
                      <button key={a.id}
                        onClick={() => { setInput(a.label + " — "); }}
                        className="flex items-center gap-1.5 rounded-lg bg-white border border-neutral-200/80 px-3 py-1.5 text-[13px] text-neutral-600 shadow-sm hover:border-neutral-300 hover:text-neutral-800 transition-colors">
                        <a.icon className={cn("h-3.5 w-3.5", a.color)} />
                        {a.label}
                      </button>
                    ))}
                  </div>
                </div>
              ) : (
                /* Active chat — messages + bottom composer */
                <div className="flex w-full h-full flex-col">
                  {/* Messages */}
                  <div ref={chatScrollRef} className="flex-1 overflow-y-auto py-4 px-4">
                    {chatItems.length === 0 ? (
                      <div className="flex flex-col items-center gap-3 text-center py-20">
                        <div className="h-10 w-10 rounded-xl bg-[#FBF0EF] flex items-center justify-center">
                          <FlaskConical className="h-5 w-5 text-[#B75D57]" />
                        </div>
                        <p className="text-[14px] text-neutral-500">
                          {filesCreated ? "Chat history loading…" : "What would you like to research?"}
                        </p>
                      </div>
                    ) : (
                      <div className="flex flex-col gap-0.5 pb-2 px-2">
                        {groupByAgent(chatItems).map((entry, idx, arr) => {
                          // AgentGroupData shape has an `agent` field
                          if ("agent" in entry && "items" in entry) {
                            const group = entry as AgentGroupData;
                            return (
                              <AgentGroupBlock
                                key={`group-${idx}`}
                                group={group}
                                onPermission={handlePermission}
                                onAskUser={handleAskUser}
                                isLast={idx === arr.length - 1}
                                pipelineActive={pipelineActive}
                              />
                            );
                          }
                          const item = entry as ChatItem;
                          return (
                            <ChatBubble key={item.id} item={item}
                              onPermission={handlePermission}
                              onAskUser={handleAskUser}
                            />
                          );
                        })}
                        {/* Thinking indicator: show when pipeline active and last group has no live stream */}
                        {pipelineActive && (() => {
                          const last = chatItems[chatItems.length - 1];
                          const streaming = last?.kind === "stream" && !last.done;
                          const waitingAnswer = last?.kind === "ask_user" && !last.answered;
                          return (!streaming && !waitingAnswer)
                            ? <AgentThinking agent={currentAgent || "lead"} />
                            : null;
                        })()}
                        <div ref={bottomRef} />
                      </div>
                    )}
                  </div>
                  {/* Bottom composer */}
                  <div className={cn(
                    "shrink-0 pb-6 w-full",
                    filesCreated ? "px-4" : "px-0 max-w-3xl mx-auto",
                  )}>
                    {pipelineActive ? (
                      <div className="w-full rounded-2xl border border-neutral-200 bg-white shadow-sm px-4 py-3 flex items-center justify-between">
                        <span className="flex items-center gap-2 text-[13px] text-neutral-500">
                          <Loader2 className="h-3.5 w-3.5 animate-spin" />
                          {AGENT_LABEL[currentAgent] ?? "Agent"} is working…
                        </span>
                        <button onClick={() => { sendStop2(); setPipelineActive(false); setCurrentAgent(""); }}
                          className="flex items-center gap-1.5 rounded-xl bg-neutral-900 px-3 py-1.5 text-[12px] font-medium text-white hover:bg-neutral-700 transition-colors">
                          <Square className="h-3 w-3 fill-current" /> Stop
                        </button>
                      </div>
                    ) : (
                      <Composer value={input} onChange={setInput} onSend={handleSend}
                        model={model} onModelChange={setModel} disabled={false}
                        contextUsage={contextUsage}
                        attachedFiles={attachedFiles}
                        onAttachFile={a => setAttachedFiles(prev => prev.find(f => f.slug === a.slug) ? prev : [...prev, a])}
                        onDetachFile={slug => setAttachedFiles(prev => prev.filter(f => f.slug !== slug))}
                        artifactOptions={allChatArtifacts}
                        assetOptions={assets}
                      />
                    )}
                  </div>
                </div>
              )}
            </main>

          </div>
        </div>

        {/* Chat search overlay */}
        {searchOpen && activeWorkspace && (
          <ChatSearchOverlay
            token={token}
            workspaceId={activeWorkspace.id}
            recentChats={chats}
            onOpen={chatId => { openChatByIdStr(chatId); setSearchOpen(false); }}
            onClose={() => setSearchOpen(false)}
          />
        )}


        {/* New workspace dialog */}
        <NewWorkspaceDialog
          token={token}
          open={newWsDialogOpen}
          onClose={() => setNewWsDialogOpen(false)}
          onCreate={ws => {
            setWorkspaces(prev => [ws, ...prev]);
            handleSelectWorkspace(ws);
          }}
        />

        <NewFileDialog
          open={newFileOpen}
          onClose={() => setNewFileOpen(false)}
          onCreate={handleCreateFile}
        />
      </div>
    </Tooltip.Provider>
  );
}
