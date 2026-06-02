// Message composer — textarea, attach-file picker, model picker, send.
import { useEffect, useRef, useState } from "react";
import {
  Plus, Mic, ArrowUp, FileText, X, Database,
} from "lucide-react";
import { type ArtifactMeta, type WorkspaceAsset } from "@/lib/api";
import { cn } from "@/lib/utils";
import { MODELS } from "@/lib/research-ide-constants";
import { artifactIcon } from "@/lib/research-ide-utils";
import { IconBtn } from "./icon-button";
import { ModelPicker } from "./model-picker";
import { ContextRing } from "./context-ring";
import { RI_UI } from "./ui";

export function Composer({
  value, onChange, onSend, model, onModelChange, disabled,
  contextUsage, attachedFiles, onAttachFile, onDetachFile,
  artifactOptions, assetOptions,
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
}) {
  const ref = useRef<HTMLTextAreaElement>(null);
  const [pickerOpen, setPickerOpen] = useState(false);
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
    <div className="w-full min-h-[96px] rounded-[16px] border border-neutral-200 bg-white shadow-[0_1px_4px_rgba(0,0,0,0.06)] transition-colors hover:border-neutral-300 focus-within:border-neutral-300">
      {/* Attached file chips */}
      {attached.length > 0 && (
        <div className="flex flex-wrap gap-1.5 px-4 pt-3 pb-0">
          {attached.map(f => (
            <div key={f.slug}
              className="flex items-center gap-1 rounded-[8px] border border-neutral-200 bg-neutral-100 px-2 py-0.5 text-sm text-neutral-700">
              <FileText className="h-3 w-3 text-neutral-400 shrink-0" />
              <span className="max-w-[120px] truncate">{f.title ?? f.slug}</span>
              <button type="button" onClick={() => onDetachFile?.(f.slug)}
                className="ml-0.5 flex h-3.5 w-3.5 items-center justify-center rounded-[8px] text-neutral-400 hover:text-neutral-700 transition-colors">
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
        className="w-full resize-none bg-transparent px-4 pt-4 pb-3 text-sm leading-5 text-neutral-800 placeholder:text-neutral-400 outline-none"
        onInput={e => {
          const el = e.currentTarget;
          el.style.height = "auto";
          el.style.height = `${Math.min(el.scrollHeight, 200)}px`;
        }}
      />
      <div className="flex items-center justify-between px-3 pb-3 pt-1">
        <div className="flex items-center gap-1.5">
          {/* Attach file button with popup */}
          <div className="relative" ref={pickerRef}>
            <IconBtn tip="Attach file" onClick={() => setPickerOpen(o => !o)}>
              <Plus className="h-4 w-4" />
            </IconBtn>
            {pickerOpen && (
              <div className={`${RI_UI.menu} absolute bottom-full left-0 mb-2 w-[240px] animate-in fade-in slide-in-from-bottom-2 duration-150`}>
                {/* Artifacts section */}
                {unattachedArtifacts.length > 0 && (
                  <>
                    <div className="px-2 py-1 text-[13px] font-medium text-neutral-500">Files</div>
                    {unattachedArtifacts.map(a => {
                      const Icon = artifactIcon(a.artifact_type);
                      return (
                        <button key={a.slug} type="button"
                          onClick={() => { onAttachFile?.(a); setPickerOpen(false); }}
                          className={RI_UI.menuRow}>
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
                    {unattachedArtifacts.length > 0 && <div className={RI_UI.menuSeparator} />}
                    <div className="px-2 py-1 text-[13px] font-medium text-neutral-500">Assets</div>
                    {assets.map(a => (
                      <div key={a.id}
                        className="flex min-h-9 w-full items-center gap-2 rounded-[8px] px-2.5 py-1.5 text-sm font-medium text-neutral-500 cursor-not-allowed opacity-60">
                        <Database className="h-3.5 w-3.5 text-neutral-400 shrink-0" />
                        <span className="flex-1 truncate">{a.name}</span>
                      </div>
                    ))}
                  </>
                )}
                {unattachedArtifacts.length === 0 && assets.length === 0 && (
                  <div className="px-3 py-3 text-sm text-neutral-400 text-center">No files available</div>
                )}
              </div>
            )}
          </div>
          <ModelPicker model={model} onSelect={onModelChange} />
        </div>
        <div className="flex items-center gap-1.5">
          {contextUsage && <ContextRing pct={contextUsage.pct} />}
          <IconBtn tip="Voice input"><Mic className="h-4 w-4" /></IconBtn>
          <button onClick={onSend} disabled={!value.trim() || disabled}
            className={cn(
              "flex h-8 w-8 items-center justify-center rounded-[8px] transition-colors",
              value.trim() && !disabled
                ? "bg-neutral-900 text-neutral-50 hover:bg-neutral-700"
                : "bg-neutral-200 text-neutral-400",
            )}>
            <ArrowUp className="h-4 w-4" />
          </button>
        </div>
      </div>
    </div>
  );
}
