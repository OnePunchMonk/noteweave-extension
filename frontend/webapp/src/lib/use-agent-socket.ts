"use client";

import { useCallback, useEffect, useRef, useState } from "react";

const API_URL = process.env.NEXT_PUBLIC_API_URL || "http://localhost:7432";

function toWsUrl(base: string, sessionId: string, token: string, lastIndex: number): string {
  const http = base.replace(/^http/, "ws");
  return `${http}/ws/${sessionId}?token=${encodeURIComponent(token)}&last_index=${lastIndex}&instance_id=webapp_${sessionId}&host_app=NoteweaveWebApp`;
}

export type AgentMessage =
  | { type: "session_snapshot"; status: string; current_agent: string; pipeline_active: boolean; session_id: string }
  | { type: "agent_switch"; agent: string; description: string }
  | { type: "thought"; agent: string; text: string }
  | { type: "stream"; agent: string; text: string }
  | { type: "tool_call"; agent: string; tool: string; args: string }
  | { type: "tool_result"; tool: string; result: string }
  | { type: "action"; agent: string; tool: string; args: Record<string, unknown> }
  | { type: "permission_request"; agent: string; tool: string; args: Record<string, unknown>; summary: string }
  | { type: "user_message"; text: string; source: string }
  | { type: "done"; message: string }
  | { type: "error"; message: string }
  | { type: "quota_exceeded"; message: string }
  | { type: "chat_title"; title: string }
  | { type: "paper_progress"; slug: string; title: string; phase: string; percent: number; md_path: string }
  | { type: "suggested_actions"; agent: string; actions: { label: string; path?: string; command?: string; hint?: string }[] }
  | { type: "ping" }
  | { type: "restore_start" }
  | { type: "restore_end" }
  | { type: "reconnected"; replayed: number }
  | { type: "context_usage"; tokens_used: number; tokens_limit: number; percent: number; compacting: boolean };

const BUFFERED_TYPES = new Set([
  "agent_switch", "thought", "action", "stream", "done", "error",
  "user_message", "draft_section", "tool_call", "tool_result", "quota_exceeded",
]);

export type SocketStatus = "disconnected" | "connecting" | "connected" | "error";

export type UseAgentSocketOptions = {
  sessionId: string;
  token: string;
  onMessage: (msg: AgentMessage) => void;
  onTitleChange?: (title: string) => void;
  enabled?: boolean;
};

export function useAgentSocket({
  sessionId,
  token,
  onMessage,
  onTitleChange,
  enabled = true,
}: UseAgentSocketOptions) {
  const [status, setStatus] = useState<SocketStatus>("disconnected");
  const wsRef = useRef<WebSocket | null>(null);
  const lastIndexRef = useRef(0);
  const reconnectTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const mountedRef = useRef(true);
  const pingTimerRef = useRef<ReturnType<typeof setInterval> | null>(null);
  // Buffer messages queued before the socket is open.
  const pendingQueueRef = useRef<object[]>([]);

  const connect = useCallback(() => {
    if (!enabled || !sessionId || !token) return;
    if (wsRef.current && wsRef.current.readyState <= WebSocket.OPEN) return;

    setStatus("connecting");
    const url = toWsUrl(API_URL, sessionId, token, lastIndexRef.current);
    const ws = new WebSocket(url);
    wsRef.current = ws;

    ws.onopen = () => {
      if (!mountedRef.current) { ws.close(); return; }
      setStatus("connected");
      // Flush any messages that were sent while connecting.
      for (const msg of pendingQueueRef.current) {
        ws.send(JSON.stringify(msg));
      }
      pendingQueueRef.current = [];
      // Heartbeat pong
      pingTimerRef.current = setInterval(() => {
        if (ws.readyState === WebSocket.OPEN) ws.send(JSON.stringify({ type: "pong" }));
      }, 25000);
    };

    ws.onmessage = (ev) => {
      if (!mountedRef.current) return;
      let msg: AgentMessage & Record<string, unknown>;
      try { msg = JSON.parse(ev.data); } catch { return; }

      if (msg.type === "ping") {
        if (ws.readyState === WebSocket.OPEN) ws.send(JSON.stringify({ type: "pong" }));
        return;
      }

      if (msg.type === "chat_title" && onTitleChange) {
        onTitleChange(msg.title as string);
      }

      if (BUFFERED_TYPES.has(msg.type)) {
        lastIndexRef.current += 1;
      }

      onMessage(msg as AgentMessage);
    };

    ws.onerror = () => {
      if (!mountedRef.current) return;
      setStatus("error");
    };

    ws.onclose = () => {
      if (!mountedRef.current) return;
      if (pingTimerRef.current) { clearInterval(pingTimerRef.current); pingTimerRef.current = null; }
      setStatus("disconnected");
      reconnectTimerRef.current = setTimeout(() => {
        if (mountedRef.current) connect();
      }, 2000);
    };
  }, [enabled, sessionId, token, onMessage, onTitleChange]);

  useEffect(() => {
    mountedRef.current = true;
    // Reset pending queue and lastIndex when session changes.
    pendingQueueRef.current = [];
    lastIndexRef.current = 0;
    if (enabled) connect();
    return () => {
      mountedRef.current = false;
      if (reconnectTimerRef.current) clearTimeout(reconnectTimerRef.current);
      if (pingTimerRef.current) clearInterval(pingTimerRef.current);
      wsRef.current?.close();
      wsRef.current = null;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [sessionId, token, enabled]);

  const send = useCallback((msg: object) => {
    const ws = wsRef.current;
    if (ws && ws.readyState === WebSocket.OPEN) {
      ws.send(JSON.stringify(msg));
    } else {
      // Queue it — will be flushed on onopen.
      pendingQueueRef.current.push(msg);
    }
  }, []);

  const sendMessage = useCallback((text: string, modelOverrides?: Record<string, string>) => {
    const msg: Record<string, unknown> = { type: "message", text };
    if (modelOverrides && Object.keys(modelOverrides).length > 0) {
      msg.model_overrides = modelOverrides;
    }
    send(msg);
  }, [send]);

  const sendStop = useCallback(() => {
    send({ type: "stop" });
  }, [send]);

  const sendPermissionDecision = useCallback((approved: boolean, tool: string, remember = false) => {
    send({ type: "tool_approval", approved, tool, remember });
  }, [send]);

  const sendUserAnswer = useCallback((text: string) => {
    send({ type: "user_answer", text });
  }, [send]);

  return { status, send, sendMessage, sendStop, sendPermissionDecision, sendUserAnswer };
}
