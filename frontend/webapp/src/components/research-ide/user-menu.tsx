// User profile dropdown (settings / billing / logout) for the Research IDE.
import * as DropdownMenu from "@radix-ui/react-dropdown-menu";
import * as Avatar from "@radix-ui/react-avatar";
import {
  MoreHorizontal, Settings, CreditCard, HelpCircle, LogOut,
} from "lucide-react";
import { useRouter } from "next/navigation";
import { initials } from "@/lib/research-ide-utils";

export function UserMenu({
  name, email, avatarUrl, plan, onLogout, collapsed,
}: {
  name: string; email: string; avatarUrl?: string;
  plan: string; onLogout: () => void; collapsed?: boolean;
}) {
  const router = useRouter();
  return (
    <DropdownMenu.Root>
      <DropdownMenu.Trigger asChild>
        {collapsed ? (
          <button className="flex items-center justify-center rounded-lg p-0.5 hover:bg-neutral-200/60 transition-colors outline-none">
            <Avatar.Root className="flex h-8 w-8 shrink-0 items-center justify-center rounded-full bg-[#6B7159] text-white">
              <Avatar.Image src={avatarUrl ?? ""} className="h-full w-full rounded-full object-cover" />
              <Avatar.Fallback className="text-xs font-semibold">{initials(name || email)}</Avatar.Fallback>
            </Avatar.Root>
          </button>
        ) : (
          <button className="flex w-full items-center gap-2.5 rounded-lg px-1.5 py-1.5 text-left hover:bg-neutral-200/60 transition-colors outline-none">
            <Avatar.Root className="flex h-8 w-8 shrink-0 items-center justify-center rounded-full bg-[#6B7159] text-white">
              <Avatar.Image src={avatarUrl ?? ""} className="h-full w-full rounded-full object-cover" />
              <Avatar.Fallback className="text-xs font-semibold">{initials(name || email)}</Avatar.Fallback>
            </Avatar.Root>
            <div className="min-w-0 flex-1">
              <div className="truncate text-[13px] font-medium text-neutral-800">{name || email}</div>
              <div className="truncate text-[11px] text-neutral-400">{email}</div>
            </div>
            <MoreHorizontal className="h-4 w-4 shrink-0 text-neutral-400" />
          </button>
        )}
      </DropdownMenu.Trigger>
      <DropdownMenu.Portal>
        <DropdownMenu.Content side="top" align="start" sideOffset={6}
          className="z-50 w-[220px] rounded-xl border border-neutral-200 bg-white p-1 shadow-lg">
          {/* Profile header */}
          <div className="px-2 py-2 mb-1">
            <div className="flex items-center gap-2">
              <Avatar.Root className="flex h-8 w-8 shrink-0 items-center justify-center rounded-full bg-[#6B7159] text-white">
                <Avatar.Image src={avatarUrl ?? ""} className="h-full w-full rounded-full object-cover" />
                <Avatar.Fallback className="text-xs font-semibold">{initials(name || email)}</Avatar.Fallback>
              </Avatar.Root>
              <div className="min-w-0 flex-1">
                <div className="truncate text-[13px] font-medium text-neutral-900">{name || email}</div>
                <div className="truncate text-[11px] text-neutral-400">{email}</div>
              </div>
              <span className="shrink-0 rounded px-1.5 py-0.5 text-[10px] font-semibold capitalize bg-neutral-100 text-neutral-600">
                {plan}
              </span>
            </div>
          </div>
          <DropdownMenu.Separator className="my-1 h-px bg-neutral-100" />
          <DropdownMenu.Item onSelect={() => router.push("/dashboard/settings")}
            className="flex cursor-pointer items-center gap-2 rounded-md px-2 py-1.5 text-[13px] text-neutral-700 outline-none data-[highlighted]:bg-neutral-100">
            <Settings className="h-3.5 w-3.5 text-neutral-400" /> Settings
          </DropdownMenu.Item>
          <DropdownMenu.Item onSelect={() => router.push("/dashboard/billing")}
            className="flex cursor-pointer items-center gap-2 rounded-md px-2 py-1.5 text-[13px] text-neutral-700 outline-none data-[highlighted]:bg-neutral-100">
            <CreditCard className="h-3.5 w-3.5 text-neutral-400" /> Billing
          </DropdownMenu.Item>
          <DropdownMenu.Item
            className="flex cursor-pointer items-center gap-2 rounded-md px-2 py-1.5 text-[13px] text-neutral-700 outline-none data-[highlighted]:bg-neutral-100">
            <HelpCircle className="h-3.5 w-3.5 text-neutral-400" /> Help & support
          </DropdownMenu.Item>
          <DropdownMenu.Separator className="my-1 h-px bg-neutral-100" />
          <DropdownMenu.Item onSelect={onLogout}
            className="flex cursor-pointer items-center gap-2 rounded-md px-2 py-1.5 text-[13px] text-red-600 outline-none data-[highlighted]:bg-red-50">
            <LogOut className="h-3.5 w-3.5" /> Log out
          </DropdownMenu.Item>
        </DropdownMenu.Content>
      </DropdownMenu.Portal>
    </DropdownMenu.Root>
  );
}
