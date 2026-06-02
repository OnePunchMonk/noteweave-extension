// Workspace dropdown switcher for the Research IDE sidebar.
import * as DropdownMenu from "@radix-ui/react-dropdown-menu";
import { ChevronDown, Plus, Check, Loader2, Settings, LogOut } from "lucide-react";
import { type Workspace } from "@/lib/api";
import { RI_UI } from "./ui";
import { IconBtn } from "./icon-button";

export function WorkspaceSwitcher({
  workspace,
  workspaces,
  loading,
  onSelect,
  onNew,
  onLogout,
}: {
  workspace: Workspace | null;
  workspaces: Workspace[];
  loading: boolean;
  onSelect: (w: Workspace) => void;
  onNew: () => void;
  onLogout?: () => void;
}) {
  const activeInitial = (workspace?.name?.[0] ?? "W").toUpperCase();

  return (
    <DropdownMenu.Root>
      <DropdownMenu.Trigger asChild>
        <button className={`flex w-full items-center gap-1.5 ${RI_UI.radius} py-1 text-left transition-colors outline-none hover:text-neutral-950`}>
          {loading ? (
            <Loader2 className="h-4 w-4 animate-spin text-neutral-400" />
          ) : (
            <span className="flex-1 truncate text-base font-semibold text-neutral-900">
              {workspace?.name ?? "Select workspace"}
            </span>
          )}
          <ChevronDown className="h-4 w-4 shrink-0 text-neutral-400" />
        </button>
      </DropdownMenu.Trigger>
      <DropdownMenu.Portal>
        <DropdownMenu.Content align="start" sideOffset={4}
          className={`${RI_UI.menu} w-[260px] overflow-hidden`}>
          <div className={RI_UI.menuHeader}>
            <div className={`${RI_UI.avatarLg} bg-gradient-to-br from-[#FFF28A] to-[#F7D4D1] text-neutral-900`}>
              {activeInitial}
            </div>
            <div className="min-w-0 flex-1">
              <div className={RI_UI.menuRowText}>
                {workspace?.name ?? "Select workspace"}
              </div>
              <div className={RI_UI.menuRowSubtext}>Free plan</div>
            </div>
            <IconBtn tip="Workspace settings" className="h-7 w-7">
              <Settings className="h-4 w-4" />
            </IconBtn>
          </div>
          <DropdownMenu.Separator className={RI_UI.menuSeparator} />
          <DropdownMenu.Item onSelect={onNew}
            className={RI_UI.menuRow}>
            <Plus className="h-4 w-4" />
            New workspace
          </DropdownMenu.Item>
          <DropdownMenu.Separator className={RI_UI.menuSeparator} />
          <div className="space-y-0.5 py-2">
            {workspaces.map(w => (
              <DropdownMenu.Item key={w.id} onSelect={() => onSelect(w)}
                className={RI_UI.menuRow}>
                <div className={`${RI_UI.avatarMd} bg-gradient-to-br from-[#FFF28A] to-[#F7D4D1] text-neutral-900`}>
                  {w.name[0].toUpperCase()}
                </div>
                <span className="min-w-0 flex-1 truncate">{w.name}</span>
                {w.id === workspace?.id && <Check className="h-4 w-4 text-neutral-700" />}
              </DropdownMenu.Item>
            ))}
          </div>
          {onLogout && (
            <>
              <DropdownMenu.Separator className={RI_UI.menuSeparator} />
              <DropdownMenu.Item onSelect={onLogout}
                className={RI_UI.menuRow}>
                <LogOut className="h-4 w-4" />
                Logout
              </DropdownMenu.Item>
            </>
          )}
        </DropdownMenu.Content>
      </DropdownMenu.Portal>
    </DropdownMenu.Root>
  );
}
