// Workspace dropdown switcher for the Research IDE sidebar.
import * as DropdownMenu from "@radix-ui/react-dropdown-menu";
import { ChevronDown, Plus, Check, Loader2 } from "lucide-react";
import { type Workspace } from "@/lib/api";

export function WorkspaceSwitcher({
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
