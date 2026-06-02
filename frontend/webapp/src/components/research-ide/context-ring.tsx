// Circular context-usage indicator shown in the composer.
import * as Tooltip from "@radix-ui/react-tooltip";
import { RI_UI } from "./ui";

export function ContextRing({ pct }: { pct: number }) {
  const r = 8;
  const circ = 2 * Math.PI * r; // ~50.27
  const filled = circ * Math.min(pct / 100, 1);
  const color = pct >= 60 ? "#525252" : pct >= 45 ? "#737373" : "#a3a3a3";
  const label = `${Math.round(pct)}%`;

  return (
    <Tooltip.Root>
      <Tooltip.Trigger asChild>
        <div className="relative flex h-6 w-6 items-center justify-center cursor-default">
          <svg width="22" height="22" viewBox="0 0 22 22" className="-rotate-90">
            <circle cx="11" cy="11" r={r} fill="none" stroke="#e5e5e5" strokeWidth="2.5" />
            <circle cx="11" cy="11" r={r} fill="none" stroke={color} strokeWidth="2.5"
              strokeDasharray={`${filled} ${circ}`}
              strokeLinecap="round"
              style={{ transition: "stroke-dasharray 0.4s ease" }}
            />
          </svg>
          <span className="absolute text-sm font-bold text-neutral-500 rotate-90 leading-none">
            {pct >= 10 ? `${Math.round(pct)}` : ""}
          </span>
        </div>
      </Tooltip.Trigger>
      <Tooltip.Portal>
        <Tooltip.Content side="bottom" sideOffset={6}
          className={RI_UI.tooltip}>
          Context: {label} used
          <Tooltip.Arrow className="fill-neutral-800" />
        </Tooltip.Content>
      </Tooltip.Portal>
    </Tooltip.Root>
  );
}
