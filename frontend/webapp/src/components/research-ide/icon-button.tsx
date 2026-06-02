// Tooltip-wrapped icon button used throughout the Research IDE.
import * as Tooltip from "@radix-ui/react-tooltip";
import { cn } from "@/lib/utils";
import { RI_UI } from "./ui";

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
          RI_UI.iconMd,
          "outline-none",
          active ? "bg-neutral-200/80 text-neutral-800"
                 : "",
          className,
        )}>
          {children}
        </button>
      </Tooltip.Trigger>
      <Tooltip.Portal>
        <Tooltip.Content side="bottom" sideOffset={6}
          className={RI_UI.tooltip}>
          {tip}
          <Tooltip.Arrow className="fill-neutral-800" />
        </Tooltip.Content>
      </Tooltip.Portal>
    </Tooltip.Root>
  );
}
