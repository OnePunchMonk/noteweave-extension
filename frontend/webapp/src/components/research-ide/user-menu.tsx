// User profile dropdown (settings / billing / logout) for the Research IDE.
import * as DropdownMenu from "@radix-ui/react-dropdown-menu";
import * as Avatar from "@radix-ui/react-avatar";
import {
  MoreHorizontal, Settings, HelpCircle, Sparkles,
} from "lucide-react";
import { useRouter } from "next/navigation";
import { initials } from "@/lib/research-ide-utils";
import { RI_UI } from "./ui";

export function UserMenu({
  name, email, avatarUrl, plan, collapsed,
}: {
  name: string; email: string; avatarUrl?: string;
  plan: string; collapsed?: boolean;
}) {
  const router = useRouter();
  return (
    <DropdownMenu.Root>
      <DropdownMenu.Trigger asChild>
        {collapsed ? (
          <button className={`flex items-center justify-center ${RI_UI.radius} p-0.5 hover:bg-neutral-200/80 transition-colors outline-none`}>
            <Avatar.Root className={`${RI_UI.avatarMd} bg-neutral-700 text-neutral-50`}>
              <Avatar.Image src={avatarUrl ?? ""} className="h-full w-full rounded-full object-cover" />
              <Avatar.Fallback className="text-sm font-semibold">{initials(name || email)}</Avatar.Fallback>
            </Avatar.Root>
          </button>
        ) : (
          <button className={`group grid min-h-8 w-full grid-cols-[32px_minmax(0,1fr)_32px] items-center gap-2 ${RI_UI.radius} text-left transition-colors outline-none`}>
            <Avatar.Root className={`${RI_UI.avatarSm} bg-[#818251] text-neutral-50`}>
              <Avatar.Image src={avatarUrl ?? ""} className="h-full w-full rounded-full object-cover" />
              <Avatar.Fallback>{initials(name || email)}</Avatar.Fallback>
            </Avatar.Root>
            <div className="min-w-0 flex-1">
              <div className="truncate text-sm leading-5 font-semibold text-neutral-800">{name || email}</div>
              <div className="truncate text-[13px] leading-4 text-neutral-500">{email}</div>
            </div>
            <span className={`${RI_UI.iconMd} group-hover:bg-neutral-200/70 group-hover:text-neutral-950`}>
              <MoreHorizontal className="h-4 w-4" />
            </span>
          </button>
        )}
      </DropdownMenu.Trigger>
      <DropdownMenu.Portal>
        <DropdownMenu.Content side="top" align="start" sideOffset={6}
          className={`${RI_UI.menu} w-[280px] overflow-hidden`}>
          {/* Profile header */}
          <div className={RI_UI.menuHeader}>
              <Avatar.Root className={`${RI_UI.avatarLg} bg-[#818251] text-neutral-50`}>
                <Avatar.Image src={avatarUrl ?? ""} className="h-full w-full rounded-full object-cover" />
                <Avatar.Fallback>{initials(name || email)}</Avatar.Fallback>
              </Avatar.Root>
              <div className="min-w-0 flex-1">
                <div className={RI_UI.menuRowText}>{name || email}</div>
                <div className={RI_UI.menuRowSubtext}>{email}</div>
              </div>
              <span className={`${RI_UI.badge} bg-[#4D7EB1] text-white`}>
                {plan || "Free"}
              </span>
          </div>
          <DropdownMenu.Separator className={RI_UI.menuSeparator} />
          <DropdownMenu.Item onSelect={() => router.push("/dashboard/settings")}
            className={RI_UI.menuRow}>
            <Settings className="h-4 w-4 text-neutral-600" /> Settings
          </DropdownMenu.Item>
          <DropdownMenu.Item
            className={RI_UI.menuRow}>
            <Sparkles className="h-4 w-4 text-neutral-600" /> Feedback
          </DropdownMenu.Item>
          <DropdownMenu.Item
            className={RI_UI.menuRow}>
            <HelpCircle className="h-4 w-4 text-neutral-600" /> Help
          </DropdownMenu.Item>
        </DropdownMenu.Content>
      </DropdownMenu.Portal>
    </DropdownMenu.Root>
  );
}
