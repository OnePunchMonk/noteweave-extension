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
const MONTH_SHORT = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];

function startOfDay(d: Date) {
  return new Date(d.getFullYear(), d.getMonth(), d.getDate());
}

function isoDate(d: Date) {
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
}

function formatShortDate(d: Date) {
  return `${MONTH_SHORT[d.getMonth()]} ${d.getDate()}`;
}

function formatFullDate(d: Date) {
  return d.toLocaleDateString(undefined, { weekday: "short", month: "short", day: "numeric", year: "numeric" });
}

/** Pick ~5 evenly-spaced tick indexes, always including first and last. */
function pickTickIndexes(n: number, target = 5): Set<number> {
  const set = new Set<number>();
  if (n === 0) return set;
  set.add(0);
  set.add(n - 1);
  const step = Math.max(1, Math.round((n - 1) / (target - 1)));
  for (let i = step; i < n - 1; i += step) set.add(i);
  return set;
}

/** Nice Y-axis ceiling — round up to a clean 1/2/5×10^k. */
function niceCeiling(value: number): number {
  if (value <= 0) return 1;
  const exp = Math.floor(Math.log10(value));
  const base = Math.pow(10, exp);
  const frac = value / base;
  const nice = frac <= 1 ? 1 : frac <= 2 ? 2 : frac <= 5 ? 5 : 10;
  return nice * base;
}

function formatTokenCount(n: number): string {
  if (n >= 1_000_000) return `${(n / 1_000_000).toFixed(n % 1_000_000 === 0 ? 0 : 1)}M`;
  if (n >= 1_000) return `${(n / 1_000).toFixed(n % 1_000 === 0 ? 0 : 1)}k`;
  return n.toLocaleString();
}

export function UsageChart({ series, days }: Props) {
  const { bars, agents, yMax, palette } = useMemo(() => {
    const today = startOfDay(new Date());
    const dates: { key: string; date: Date }[] = [];
    for (let i = days - 1; i >= 0; i--) {
      const d = new Date(today.getTime() - i * DAY_MS);
      dates.push({ key: isoDate(d), date: d });
    }

    const agentSet = new Set<string>();
    const byDay = new Map<string, Map<string, number>>();
    for (const d of dates) byDay.set(d.key, new Map());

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
    const bars = dates.map(({ key, date }) => {
      const row = byDay.get(key)!;
      const segments = agentList.map((a) => ({
        agent: a,
        tokens: row.get(a) ?? 0,
      }));
      const total = segments.reduce((s, x) => s + x.tokens, 0);
      if (total > maxTotal) maxTotal = total;
      return { date, segments, total };
    });

    return { bars, agents: agentList, yMax: niceCeiling(maxTotal), palette };
  }, [series, days]);

  const totalSum = bars.reduce((s, b) => s + b.total, 0);

  if (yMax === 0 || totalSum === 0) {
    return (
      <div className="rounded-xl bg-card ring-1 ring-foreground/10 p-6 text-sm text-neutral-500">
        No usage in the last {days} days. Make a call from the extension or CLI to
        see the breakdown here.
      </div>
    );
  }

  const yTicks = [yMax, (yMax * 3) / 4, yMax / 2, yMax / 4, 0];
  const xTicks = pickTickIndexes(bars.length, 6);

  return (
    <div className="rounded-xl bg-card ring-1 ring-foreground/10 p-5">
      {/* Header */}
      <div className="flex items-center justify-between">
        <div>
          <div className="text-[11px] font-medium tracking-wider text-neutral-500 uppercase">
            Tokens spent — last {days} days
          </div>
          <div className="mt-1 text-2xl font-semibold text-neutral-900">
            {totalSum.toLocaleString()}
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

      {/* Chart body */}
      <div className="mt-5 flex">
        {/* Y-axis labels */}
        <div className="flex flex-col justify-between pr-2 text-[10px] text-neutral-400 tabular-nums h-40 text-right">
          {yTicks.map((t) => (
            <span key={t} className="leading-none">
              {formatTokenCount(Math.round(t))}
            </span>
          ))}
        </div>

        {/* Plot area with gridlines + bars */}
        <div className="relative flex-1 h-40">
          {/* Gridlines */}
          <div className="absolute inset-0 flex flex-col justify-between pointer-events-none">
            {yTicks.map((t, i) => (
              <div
                key={i}
                className={`w-full border-t ${
                  i === yTicks.length - 1 ? "border-neutral-300" : "border-neutral-100"
                }`}
              />
            ))}
          </div>

          {/* Bars */}
          <div className="absolute inset-0 flex items-end gap-[3px]">
            {bars.map((bar, i) => {
              const heightPct = (bar.total / yMax) * 100;
              return (
                <div
                  key={i}
                  className="group relative flex-1 flex flex-col-reverse min-w-0 h-full"
                  title={`${formatFullDate(bar.date)} — ${bar.total.toLocaleString()} tokens`}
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
      </div>

      {/* X-axis labels */}
      <div className="mt-2 flex pl-[calc(2rem+4px)]">
        <div className="flex-1 flex gap-[3px]">
          {bars.map((bar, i) => (
            <div
              key={i}
              className="flex-1 min-w-0 text-[10px] text-neutral-400 text-center tabular-nums"
            >
              {xTicks.has(i) ? formatShortDate(bar.date) : ""}
            </div>
          ))}
        </div>
      </div>
    </div>
  );
}
