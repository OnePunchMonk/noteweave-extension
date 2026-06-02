"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import * as DropdownMenu from "@radix-ui/react-dropdown-menu";
import * as Tooltip from "@radix-ui/react-tooltip";
import * as Separator from "@radix-ui/react-separator";
import * as ScrollArea from "@radix-ui/react-scroll-area";
import {
  PanelLeft, PenSquare, Search, Plus, FlaskConical, MoreHorizontal,
  Loader2, Square, Trash2, Upload, MessageSquare,
  FileText, Database, FileSymlink, FolderOpen, Image, File,
} from "lucide-react";
import { useRouter } from "next/navigation";
import NextImage from "next/image";
import { useAuth } from "@/lib/auth-context";
import {
  listWorkspaces, createChat, listChats, updateChat, deleteChat,
  listArtifacts, deleteArtifact, upsertArtifact, listMessages,
  listAssets, uploadAsset, deleteAsset,
  type Workspace, type Chat, type ArtifactMeta, type WorkspaceAsset, type AssetType,
} from "@/lib/api";
import { useAgentSocket, type AgentMessage } from "@/lib/use-agent-socket";
import { cn } from "@/lib/utils";
import { MODELS, QUICK_ACTIONS, AGENT_LABEL } from "@/lib/research-ide-constants";
import { uuidv4, isUserVisibleArtifact, visibleArtifacts } from "@/lib/research-ide-utils";
import type { ChatItem, AskQuestion, AgentGroupData } from "@/lib/research-ide-types";
import {
  AgentThinking, ChatBubble, groupByAgent, AgentGroupBlock,
  AssetGroup, ChatArtifactTree,
  NewFileDialog, NewWorkspaceDialog,
  CentreArtifactViewer, ChatSearchOverlay,
  IconBtn, WorkspaceSwitcher, UserMenu, Composer,
} from "@/components/research-ide";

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
