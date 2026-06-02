// Chat transcript rendering — bubbles, agent grouping, thinking indicators.
import { useState } from "react";
import {
  ChevronRight, Loader2, CheckCircle2, Brain, User, AlertCircle, Lock,
} from "lucide-react";
import { cn } from "@/lib/utils";
import type { ChatItem, AgentGroupData } from "@/lib/research-ide-types";
import { AGENT_LABEL, AGENT_DOT_COLOR, AGENT_COLOR, TOOL_LABEL } from "@/lib/research-ide-constants";
import { useWordRotator } from "@/lib/use-word-rotator";
import { MarkdownContent } from "./artifact-render";

export function AgentThinking({ agent }: { agent: string }) {
  const { phrase, fade } = useWordRotator(true, agent);
  const dot = AGENT_DOT_COLOR[agent] ?? "bg-neutral-400";
  return (
    <div className="flex items-center gap-2 px-4 py-2">
      <div className={cn("h-2 w-2 shrink-0 rounded-[8px] animate-pulse", dot)} />
      <span
        className="text-sm text-neutral-500 transition-opacity duration-300"
        style={{ opacity: fade ? 0 : 1 }}>
        {phrase}
      </span>
      <span className="flex gap-0.5 ml-0.5">
        {[0,1,2].map(i => (
          <span key={i} className="h-1 w-1 rounded-[8px] bg-neutral-300 animate-bounce"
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
        className="flex items-center gap-2 px-3 py-1 rounded-[8px] hover:bg-neutral-200/70 transition-colors text-left w-full group">
        {isDone
          ? <CheckCircle2 className="h-3 w-3 shrink-0 text-neutral-500" />
          : <Loader2 className="h-3 w-3 shrink-0 text-neutral-400 animate-spin" />}
        <span className="text-sm text-neutral-500">{label}</span>
        {subject && <span className="text-sm text-neutral-400 truncate max-w-[200px]">— {subject}</span>}
        {(result || args) && (
          <ChevronRight className={cn("h-3 w-3 text-neutral-300 transition-transform ml-auto opacity-0 group-hover:opacity-100 shrink-0", open && "rotate-90")} />
        )}
      </button>
      {open && (
        <div className="mx-3 mb-1 rounded-[8px] border border-neutral-200 bg-neutral-50 text-sm font-mono divide-y divide-neutral-200 overflow-hidden">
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
    <div className="mx-6 my-1 flex items-center gap-2 rounded-[8px] border border-neutral-200 bg-neutral-50 px-4 py-2.5 text-sm text-neutral-500">
      <CheckCircle2 className="h-3.5 w-3.5 text-neutral-500 shrink-0" />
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
    <div className="mx-6 my-2 rounded-[8px] border border-neutral-200 bg-neutral-50 p-4">
      <div className="flex items-center gap-2 mb-3">
        <Brain className="h-4 w-4 text-neutral-500 shrink-0" />
        <span className="text-sm font-semibold text-neutral-800">
          {AGENT_LABEL[item.agent] ?? item.agent} has a few questions
        </span>
      </div>
      <div className="flex flex-col gap-4">
        {item.questions.map(q => (
          <div key={q.id}>
            <div className="text-sm font-medium text-neutral-700 mb-2">
              {q.label}{q.optional && <span className="ml-1 text-neutral-400 text-sm">(optional)</span>}
            </div>
            {q.type === "text" ? (
              <input type="text" value={(answers[q.id] as string) ?? ""}
                onChange={e => setAnswers(p => ({ ...p, [q.id]: e.target.value }))}
                placeholder="Type your answer…"
                className="w-full rounded-[8px] border border-neutral-200 bg-white px-3 py-2 text-sm text-neutral-800 outline-none focus:border-neutral-400" />
            ) : q.type === "textarea" ? (
              <textarea value={(answers[q.id] as string) ?? ""}
                onChange={e => setAnswers(p => ({ ...p, [q.id]: e.target.value }))}
                placeholder="Optional — leave blank to skip"
                rows={3}
                className="w-full rounded-[8px] border border-neutral-200 bg-white px-3 py-2 text-sm text-neutral-800 outline-none focus:border-neutral-400 resize-none" />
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
                      className={cn("rounded-[8px] border px-3 py-1.5 text-sm font-medium transition-colors",
                        sel ? "border-neutral-900 bg-neutral-900 text-neutral-50"
                            : "border-neutral-200 bg-white text-neutral-700 hover:border-neutral-300")}>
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
        className="mt-4 rounded-[8px] bg-neutral-900 px-4 py-2 text-sm font-semibold text-neutral-50 hover:bg-neutral-700 disabled:opacity-40 transition-colors">
        Submit →
      </button>
    </div>
  );
}

export function ChatBubble({ item, onPermission, onAskUser }: {
  item: ChatItem;
  onPermission: (approved: boolean, tool: string, remember: boolean) => void;
  onAskUser: (id: string, answers: Record<string, string | string[]>) => void;
}) {
  if (item.kind === "user") return (
    <div className="flex justify-end px-6 py-1.5">
      <div className="flex items-end gap-2 max-w-[75%]">
        <div className="rounded-[8px] bg-neutral-900 px-4 py-2.5 text-sm text-neutral-50 leading-relaxed">
          {item.text}
        </div>
        <div className="mb-0.5 h-6 w-6 shrink-0 rounded-[8px] bg-neutral-200 flex items-center justify-center">
          <User className="h-3.5 w-3.5 text-neutral-500" />
        </div>
      </div>
    </div>
  );

  if (item.kind === "agent_switch") return (
    <div className="flex items-center gap-3 px-6 pt-4 pb-1.5">
      <div className={cn("h-2 w-2 shrink-0 rounded-[8px]", AGENT_DOT_COLOR[item.agent] ?? "bg-neutral-400")} />
      <div className="flex flex-col min-w-0">
        <span className={cn("text-sm font-semibold leading-tight", AGENT_COLOR[item.agent] ?? "text-neutral-700")}>
          {AGENT_LABEL[item.agent] ?? item.agent}
        </span>
      </div>
    </div>
  );

  if (item.kind === "thought") return (
    <p className="px-4 py-0.5 text-sm text-neutral-400 italic leading-relaxed">{item.text}</p>
  );

  if (item.kind === "stream") {
    const text = item.chunks.join("");
    if (!text && !item.done) return null;
    return (
      <div className="px-2 py-1">
        <div className="rounded-[8px] border border-neutral-200/80 bg-white overflow-hidden">
          <MarkdownContent content={text} />
          {!item.done && (
            <span className="inline-block w-1.5 h-3.5 bg-neutral-700 animate-pulse ml-5 mb-3 align-middle rounded-[8px]" />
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
      <div className="mx-6 my-1 flex items-center gap-2 rounded-[8px] border border-neutral-200 bg-neutral-50 px-4 py-2 text-sm text-neutral-500">
        <CheckCircle2 className="h-3.5 w-3.5 text-neutral-500" />
        Allowed: <span className="font-mono">{item.tool}</span>
      </div>
    );
    return (
      <div className="mx-6 my-2 rounded-[8px] border border-neutral-200 bg-neutral-50 p-4">
        <div className="flex items-start gap-2 mb-3">
          <Lock className="h-4 w-4 text-neutral-500 mt-0.5 shrink-0" />
          <div>
            <div className="text-sm font-semibold text-neutral-800">Permission required</div>
            <div className="text-sm text-neutral-500 mt-0.5">{item.summary}</div>
          </div>
        </div>
        <div className="flex gap-2">
          {[["Allow", false, false], ["Allow always", true, false], ["Deny", false, true]].map(([l, rem, deny]) => (
            <button key={l as string} type="button"
              onClick={() => onPermission(!deny as boolean, item.tool, rem as boolean)}
              className={cn("rounded-[8px] px-3 py-1.5 text-sm font-medium transition-colors",
                !deny ? "bg-neutral-900 text-neutral-50 hover:bg-neutral-700"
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
      <CheckCircle2 className="h-4 w-4 text-neutral-500 shrink-0" />
      <span className="text-sm text-neutral-500">{item.message || "Done"}</span>
    </div>
  );

  if (item.kind === "error") return (
    <div className="mx-6 my-1.5 flex items-start gap-2 rounded-[8px] border border-neutral-200 bg-neutral-50 px-4 py-2.5 text-sm text-neutral-700">
      <AlertCircle className="h-4 w-4 mt-0.5 shrink-0" />
      {item.message}
    </div>
  );

  return null;
}

export function groupByAgent(items: ChatItem[]): Array<ChatItem | AgentGroupData> {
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

export function AgentGroupBlock({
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
        <div className={cn("h-2 w-2 shrink-0 rounded-[8px]", dot, isActive && "animate-pulse")} />
        {isActive ? (
          <span className="text-sm text-neutral-500 transition-opacity duration-300" style={{ opacity: fade ? 0 : 1 }}>
            {phrase}
          </span>
        ) : (
          <span className={cn("text-sm font-medium", AGENT_COLOR[group.agent] ?? "text-neutral-500")}>
            {AGENT_LABEL[group.agent] ?? group.agent}
          </span>
        )}
        {isActive && (
          <span className="flex gap-0.5">
            {[0,1,2].map(i => (
              <span key={i} className="h-1 w-1 rounded-[8px] bg-neutral-300 animate-bounce"
                style={{ animationDelay: `${i * 150}ms`, animationDuration: "1s" }} />
            ))}
          </span>
        )}
        {group.done && group.items.some(i => i.kind === "stream") && (
          <CheckCircle2 className="h-3 w-3 text-neutral-500 ml-auto shrink-0" />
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
