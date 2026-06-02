// Tooltip-wrapped icon button used throughout the Research IDE.
import * as Tooltip from "@radix-ui/react-tooltip";
import { cn } from "@/lib/utils";

export function IconBtn({
  children, tip, onClick, active, className,
}: {
  children: React.ReactNode; tip: string; onClick?: () => void;
  active?: boolean; className?: string;
}) {
  return (
    <Tooltip.Root>
      <Tooltip.Trigger asChild>
        <button onClick={onClick} className={cn(
          "flex h-8 w-8 items-center justify-center rounded-lg transition-colors outline-none",
          active ? "bg-neutral-200/80 text-neutral-800"
                 : "text-neutral-500 hover:bg-neutral-200/60 hover:text-neutral-700",
          className,
        )}>
          {children}
        </button>
      </Tooltip.Trigger>
      <Tooltip.Portal>
        <Tooltip.Content sideOffset={6}
          className="z-50 rounded-md bg-neutral-800 px-2 py-1 text-[11px] text-white shadow-md">
          {tip}
          <Tooltip.Arrow className="fill-neutral-800" />
        </Tooltip.Content>
      </Tooltip.Portal>
    </Tooltip.Root>
  );
}
