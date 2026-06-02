// Side/centre panels — artifact list, artifact viewers, chat search overlay.
import { useEffect, useRef, useState } from "react";
import * as ScrollArea from "@radix-ui/react-scroll-area";
import {
  X, ChevronRight, Loader2, Copy, FileText, Search, MessageSquare, PenSquare,
} from "lucide-react";
import {
  listArtifacts, getArtifact, searchChats,
  type Chat, type ArtifactMeta, type ArtifactFull, type ChatSearchResult,
} from "@/lib/api";
import { cn } from "@/lib/utils";
import { artifactIcon, artifactLabel, formatBytes, relTime } from "@/lib/research-ide-utils";
import { ArtifactContent } from "./artifact-render";
import { IconBtn } from "./icon-button";

export function ArtifactsPanel({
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

export function ArtifactViewer({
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

export function CentreArtifactViewer({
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

export function ChatSearchOverlay({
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
