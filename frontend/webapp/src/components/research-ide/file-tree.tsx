// Files/Assets sidebar — artifact tree, paper groups, asset groups.
import { useEffect, useRef, useState } from "react";
import * as DropdownMenu from "@radix-ui/react-dropdown-menu";
import {
  ChevronDown, ChevronRight, Plus, Trash2, MoreHorizontal, Star,
  FileText, Loader2, ShieldAlert, ShieldCheck, Clock,
} from "lucide-react";
import {
  listArtifacts, getArtifact, deleteArtifact, uploadAsset,
  type Chat, type ArtifactMeta, type WorkspaceAsset,
} from "@/lib/api";
import { cn } from "@/lib/utils";
import type { PaperGroupData } from "@/lib/research-ide-types";
import { artifactIcon, isUserVisibleArtifact } from "@/lib/research-ide-utils";

export function SafetyBadge({ status }: { status: string }) {
  if (status === "safe")    return <ShieldCheck className="h-3 w-3 text-emerald-500 shrink-0" />;
  if (status === "blocked") return <ShieldAlert className="h-3 w-3 text-red-500 shrink-0" />;
  if (status === "pending") return <Clock className="h-3 w-3 text-amber-400 shrink-0 animate-pulse" />;
  return null;
}

export function AssetGroup({
  label, icon: Icon, items, onUpload, onDelete,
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

export function ChatArtifactTree({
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

      const base = (a.title ?? a.slug).replace(/\.[^.]+$/, "");
      let file: File;
      if (a.artifact_type === "pdf") {
        // PDF artifacts store the raw PDF as base64 in text_content. Decode it
        // back to bytes and upload as a real application/pdf so the backend
        // classifies it as a 'paper' asset (not a 'doc' from text/plain).
        const bytes = Uint8Array.from(atob(full.text_content), c => c.charCodeAt(0));
        const blob = new Blob([bytes], { type: "application/pdf" });
        file = new globalThis.File([blob], base + ".pdf", { type: "application/pdf" });
      } else {
        const ext = a.artifact_type === "json" ? "json" : a.artifact_type === "html" ? "html" : "md";
        const blob = new Blob([full.text_content], { type: "text/plain" });
        file = new globalThis.File([blob], base + "." + ext, { type: "text/plain" });
      }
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
