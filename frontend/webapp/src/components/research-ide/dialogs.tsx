// Modal dialogs for the Research IDE — new file, new workspace, BYOK keys.
import { useEffect, useState } from "react";
import * as Dialog from "@radix-ui/react-dialog";
import { Loader2, Key, X, Check } from "lucide-react";
import {
  createWorkspace, getByokStatus, saveByok, type Workspace,
} from "@/lib/api";
import { cn } from "@/lib/utils";
import { RI_UI } from "./ui";

export function NewFileDialog({ open, onClose, onCreate }: {
  open: boolean;
  onClose: () => void;
  onCreate: (name: string, content: string) => void;
}) {
  const [name, setName] = useState("untitled.md");
  const [content, setContent] = useState("");

  return (
    <Dialog.Root open={open} onOpenChange={v => !v && onClose()}>
      <Dialog.Portal>
        <Dialog.Overlay className={RI_UI.overlay} />
        <Dialog.Content className={`fixed left-1/2 top-1/2 z-50 w-[460px] -translate-x-1/2 -translate-y-1/2 p-6 ${RI_UI.dialog}`}>
          <Dialog.Title className="text-[15px] font-semibold text-neutral-800 mb-4">New file</Dialog.Title>
          <label className="text-sm font-medium text-neutral-600 mb-1 block">File name</label>
          <input value={name} onChange={e => setName(e.target.value)} autoFocus
            className={`w-full px-3 py-2 mb-3 font-mono ${RI_UI.field}`} />
          <label className="text-sm font-medium text-neutral-600 mb-1 block">Content</label>
          <textarea value={content} onChange={e => setContent(e.target.value)} rows={6}
            placeholder="# Start writing…"
            className={`w-full px-3 py-2 resize-none font-mono ${RI_UI.field}`} />
          <div className="flex justify-end gap-2 mt-4">
            <button onClick={onClose}
              className={`px-4 py-2 ${RI_UI.ghostButton}`}>Cancel</button>
            <button onClick={() => { if (name.trim()) { onCreate(name.trim(), content); onClose(); } }}
              disabled={!name.trim()}
              className={`px-4 py-2 ${RI_UI.primaryButton}`}>Create</button>
          </div>
        </Dialog.Content>
      </Dialog.Portal>
    </Dialog.Root>
  );
}

export function NewWorkspaceDialog({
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
        <Dialog.Overlay className={`${RI_UI.overlay} animate-in fade-in`} />
        <Dialog.Content className={`fixed left-1/2 top-1/2 z-50 w-[400px] -translate-x-1/2 -translate-y-1/2 p-6 animate-in fade-in zoom-in-95 ${RI_UI.dialog}`}>
          <Dialog.Title className="text-base font-semibold text-neutral-900 mb-4">New workspace</Dialog.Title>
          <input
            autoFocus
            value={name}
            onChange={e => setName(e.target.value)}
            onKeyDown={e => e.key === "Enter" && handleCreate()}
            placeholder="e.g. PhD Chapter 3, Crowd counting…"
            className={`w-full px-3 py-2.5 placeholder:text-neutral-400 focus:ring-1 focus:ring-neutral-200 ${RI_UI.field}`}
          />
          <div className="mt-4 flex justify-end gap-2">
            <button onClick={onClose}
              className={`px-4 py-2 ${RI_UI.ghostButton}`}>
              Cancel
            </button>
            <button onClick={handleCreate} disabled={!name.trim() || saving}
              className={`flex items-center gap-1.5 px-4 py-2 disabled:opacity-50 ${RI_UI.primaryButton}`}>
              {saving && <Loader2 className="h-3.5 w-3.5 animate-spin" />}
              Create
            </button>
          </div>
        </Dialog.Content>
      </Dialog.Portal>
    </Dialog.Root>
  );
}

export function BYOKDialog({ token, onClose }: { token: string; onClose: () => void }) {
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
      <div className="absolute inset-0 bg-neutral-950/20" onClick={onClose} />
      <div className={`relative w-full max-w-[440px] mx-4 p-6 ${RI_UI.dialog}`}>
        <div className="flex items-center justify-between mb-5">
          <div className="flex items-center gap-2">
            <Key className="h-4 w-4 text-neutral-500" />
            <span className="text-[15px] font-semibold text-neutral-800">API Keys</span>
          </div>
          <button onClick={onClose} className="text-neutral-400 hover:text-neutral-700 transition-colors">
            <X className="h-4 w-4" />
          </button>
        </div>

        <div className="space-y-4">
          {/* Platform vs BYOK toggle */}
          <div className={`flex items-center justify-between border border-neutral-200 px-4 py-3 ${RI_UI.radius}`}>
            <div>
              <div className="text-sm font-medium text-neutral-800">Use Noteweave platform keys</div>
              <div className="text-sm text-neutral-400 mt-0.5">Tokens count against your plan quota</div>
            </div>
            <button onClick={() => setUsePlatform(o => !o)}
              className={cn("relative h-5 w-9 transition-colors", RI_UI.radius, usePlatform ? "bg-neutral-900" : "bg-neutral-200")}>
              <span className={cn("absolute top-0.5 h-4 w-4 bg-white shadow transition-transform", RI_UI.radius, usePlatform ? "translate-x-4" : "translate-x-0.5")} />
            </button>
          </div>

          {!usePlatform && (
            <>
              <div>
                <label className="text-sm font-medium text-neutral-600 mb-1 block">OpenAI API Key</label>
                <input type="password" value={openaiKey} onChange={e => setOpenaiKey(e.target.value)}
                  placeholder="sk-..."
                  className={`w-full px-3 py-2 font-mono ${RI_UI.field}`} />
              </div>
              <div>
                <label className="text-sm font-medium text-neutral-600 mb-1 block">Anthropic API Key</label>
                <input type="password" value={anthropicKey} onChange={e => setAnthropicKey(e.target.value)}
                  placeholder="sk-ant-..."
                  className={`w-full px-3 py-2 font-mono ${RI_UI.field}`} />
              </div>
            </>
          )}
        </div>

        <button onClick={handleSave} disabled={saving}
          className={`mt-5 w-full py-2.5 disabled:opacity-50 flex items-center justify-center gap-2 ${RI_UI.primaryButton}`}>
          {saved ? <><Check className="h-4 w-4" /> Saved!</> : saving ? <Loader2 className="h-4 w-4 animate-spin" /> : "Save"}
        </button>
      </div>
    </div>
  );
}
