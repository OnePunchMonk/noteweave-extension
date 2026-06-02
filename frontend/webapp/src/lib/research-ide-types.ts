// Shared types for the Research IDE UI.
import type { ArtifactMeta } from "@/lib/api";

export type AskQuestion = {
  id: string; label: string;
  type: "single_select" | "multi_select" | "text" | "textarea";
  options?: string[]; optional?: boolean;
};

export type ChatItem =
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

export type AgentGroupData = {
  agent: string;
  items: ChatItem[];
  done: boolean; // true when next agent_switch or done arrived
};

export type PaperGroupData = { paperSlug: string; title: string; items: ArtifactMeta[] };
