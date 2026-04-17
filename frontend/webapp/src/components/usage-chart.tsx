"use client";

import { useMemo } from "react";
import type { UsageSeriesPoint } from "@/lib/api";

type Props = { series: UsageSeriesPoint[]; days: number };

// Theme palette for agent tiers. Cycles if there are more agents than colors.
const AGENT_COLORS = [
  "#B75D57", // rose primary
  "#818251", // olive
  "#4D7EB1", // blue
  "#E6A3A6", // rose-400
  "#80413D", // rose-700
  "#FEF4B5", // yellow (rare agents, low visual weight)
];

const DAY_MS = 24 * 60 * 60 * 1000;

function startOfDay(d: Date) {
  return new Date(d.getFullYear(), d.getMonth(), d.getDate());
}

function iso(d: Date) {
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
}

export function UsageChart({ series, days }: Props) {
  const { bars, agents, maxTotal, palette } = useMemo(() => {
    const today = startOfDay(new Date());
    const dates: string[] = [];
    for (let i = days - 1; i >= 0; i--) {
      dates.push(iso(new Date(today.getTime() - i * DAY_MS)));
    }

    const agentSet = new Set<string>();
    const byDay = new Map<string, Map<string, number>>();
    for (const d of dates) byDay.set(d, new Map());

    for (const p of series) {
      agentSet.add(p.agent);
      const row = byDay.get(p.date);
      if (row) row.set(p.agent, (row.get(p.agent) ?? 0) + p.tokens);
    }

    const agentList = Array.from(agentSet).sort();
    const palette: Record<string, string> = {};
    agentList.forEach((a, i) => {
      palette[a] = AGENT_COLORS[i % AGENT_COLORS.length];
    });

    let maxTotal = 0;
    const bars = dates.map((d) => {
      const row = byDay.get(d)!;
      const segments = agentList.map((a) => ({
        agent: a,
        tokens: row.get(a) ?? 0,
      }));
      const total = segments.reduce((s, x) => s + x.tokens, 0);
      if (total > maxTotal) maxTotal = total;
      return { date: d, segments, total };
    });

    return { bars, agents: agentList, maxTotal, palette };
  }, [series, days]);

  if (maxTotal === 0) {
    return (
      <div className="rounded-xl bg-card ring-1 ring-foreground/10 p-6 text-sm text-neutral-500">
        No usage in the last {days} days. Make a call from the extension or CLI to
        see the breakdown here.
      </div>
    );
  }

  return (
    <div className="rounded-xl bg-card ring-1 ring-foreground/10 p-5">
      <div className="flex items-center justify-between">
        <div>
          <div className="text-[11px] font-medium tracking-wider text-neutral-500 uppercase">
            Tokens spent — last {days} days
          </div>
          <div className="mt-1 text-2xl font-semibold text-neutral-900">
            {bars.reduce((s, b) => s + b.total, 0).toLocaleString()}
          </div>
        </div>
        <div className="flex flex-wrap items-center gap-3 text-xs text-neutral-600">
          {agents.map((a) => (
            <div key={a} className="flex items-center gap-1.5">
              <span
                className="h-3 w-3 rounded-sm"
                style={{ backgroundColor: palette[a] }}
              />
              {a}
            </div>
          ))}
        </div>
      </div>

      <div className="mt-5 flex items-end gap-[3px] h-40">
        {bars.map((bar) => {
          const heightPct = (bar.total / maxTotal) * 100;
          return (
            <div
              key={bar.date}
              className="group relative flex-1 flex flex-col-reverse min-w-0"
              style={{ height: "100%" }}
              title={`${bar.date} — ${bar.total.toLocaleString()} tokens`}
            >
              <div
                className="flex flex-col-reverse w-full rounded-t-sm overflow-hidden"
                style={{ height: `${heightPct}%`, minHeight: bar.total > 0 ? 2 : 0 }}
              >
                {bar.segments.map((s) =>
                  s.tokens > 0 ? (
                    <div
                      key={s.agent}
                      style={{
                        flexGrow: s.tokens,
                        backgroundColor: palette[s.agent],
                      }}
                    />
                  ) : null,
                )}
              </div>
            </div>
          );
        })}
      </div>
    </div>
  );
}
