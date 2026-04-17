"use client";

import { useMemo } from "react";

type ActivityPoint = { date: string; count: number };

type Props = { activity: ActivityPoint[] };

const DAY_MS = 24 * 60 * 60 * 1000;
const WEEKS = 53;
const DAYS = WEEKS * 7;

const LEVEL_CLASSES = [
  "bg-neutral-200",
  "bg-[#F7D4D1]",
  "bg-[#E6A3A6]",
  "bg-[#B75D57]",
  "bg-[#80413D]",
];

function levelFor(count: number, max: number): number {
  if (count === 0 || max === 0) return 0;
  const pct = count / max;
  if (pct > 0.75) return 4;
  if (pct > 0.5) return 3;
  if (pct > 0.25) return 2;
  return 1;
}

function startOfDay(d: Date) {
  return new Date(d.getFullYear(), d.getMonth(), d.getDate());
}

export function ActivityHeatmap({ activity }: Props) {
  const { grid, monthLabels, totalEvents, stats } = useMemo(() => {
    const today = startOfDay(new Date());
    const end = today;
    const start = new Date(end.getTime() - (DAYS - 1) * DAY_MS);

    // Align start to Sunday so columns are clean weeks
    const startDow = start.getDay();
    const alignedStart = new Date(start.getTime() - startDow * DAY_MS);

    const map = new Map<string, number>();
    for (const a of activity) map.set(a.date, a.count);

    const cells: { date: Date; count: number }[] = [];
    for (let i = 0; i < WEEKS * 7; i++) {
      const d = new Date(alignedStart.getTime() + i * DAY_MS);
      const key = `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
      cells.push({ date: d, count: map.get(key) ?? 0 });
    }

    // Build weeks (columns): each column is 7 cells (Sun→Sat)
    const weeks: { date: Date; count: number }[][] = [];
    for (let w = 0; w < WEEKS; w++) {
      weeks.push(cells.slice(w * 7, w * 7 + 7));
    }

    // Month labels — show first letter at the column where that month starts
    const MONTH_LETTERS = ["J", "F", "M", "A", "M", "J", "J", "A", "S", "O", "N", "D"];
    const labels: (string | null)[] = [];
    let lastMonth = -1;
    for (let w = 0; w < WEEKS; w++) {
      const firstDay = weeks[w][0].date;
      if (firstDay.getMonth() !== lastMonth) {
        labels.push(MONTH_LETTERS[firstDay.getMonth()]);
        lastMonth = firstDay.getMonth();
      } else {
        labels.push(null);
      }
    }

    const total = cells.reduce((s, c) => s + c.count, 0);

    // Most active month
    const byMonth = new Map<string, number>();
    for (const c of cells) {
      const key = `${c.date.getFullYear()}-${c.date.getMonth()}`;
      byMonth.set(key, (byMonth.get(key) ?? 0) + c.count);
    }
    let maxMonth = "—";
    let maxMonthVal = 0;
    for (const [k, v] of byMonth) {
      if (v > maxMonthVal) {
        maxMonthVal = v;
        const [, m] = k.split("-").map(Number);
        maxMonth = new Date(2000, m, 1).toLocaleString("en-US", { month: "long" });
      }
    }

    // Most active day
    let maxDay: Date | null = null;
    let maxDayVal = 0;
    for (const c of cells) {
      if (c.count > maxDayVal) {
        maxDayVal = c.count;
        maxDay = c.date;
      }
    }
    const maxDayLabel =
      maxDay && maxDayVal > 0
        ? maxDay.toLocaleString("en-US", { month: "short", day: "numeric", year: "numeric" })
        : "—";

    // Streaks — any day with count>0
    let current = 0;
    let longest = 0;
    let activeStreakEnd: Date | null = null;
    for (const c of cells) {
      if (c.count > 0) {
        current += 1;
        if (current > longest) longest = current;
        activeStreakEnd = c.date;
      } else {
        current = 0;
      }
    }
    // "Largest streak" in the mock reads like current — use the ongoing streak length if it ends today/yesterday, else 0
    const ongoing =
      activeStreakEnd && today.getTime() - activeStreakEnd.getTime() <= DAY_MS
        ? (() => {
            let k = 0;
            for (let i = cells.length - 1; i >= 0; i--) {
              if (cells[i].count > 0) k += 1;
              else break;
            }
            return k;
          })()
        : 0;

    return {
      grid: weeks,
      monthLabels: labels,
      totalEvents: total,
      stats: {
        mostActiveMonth: maxMonth,
        mostActiveDay: maxDayLabel,
        largestStreak: ongoing,
        longestStreak: longest,
      },
    };
  }, [activity]);

  const maxCount = useMemo(
    () => grid.flat().reduce((m, c) => (c.count > m ? c.count : m), 0),
    [grid],
  );

  return (
    <div className="rounded-xl bg-card ring-1 ring-foreground/10 p-5">
      {/* Header */}
      <div className="flex items-start justify-between">
        <div>
          <div className="text-[11px] font-medium tracking-wider text-neutral-500 uppercase">
            Research Activity
          </div>
          <div className="mt-1 text-3xl font-semibold text-neutral-900">
            {totalEvents.toLocaleString()}
          </div>
        </div>
        <div className="flex items-center gap-2 text-xs text-neutral-500">
          <span>Fewer</span>
          {LEVEL_CLASSES.map((cls, i) => (
            <span key={i} className={`h-3 w-3 rounded-sm ${cls}`} />
          ))}
          <span>More</span>
        </div>
      </div>

      <div className="my-4 border-t border-neutral-200" />

      {/* Grid */}
      <div className="overflow-x-auto">
        <div className="inline-flex flex-col gap-1 min-w-full">
          {/* Month row */}
          <div className="flex gap-[3px] pl-6">
            {monthLabels.map((m, i) => (
              <div key={i} className="w-[10px] text-[10px] text-neutral-400 text-center">
                {m ?? ""}
              </div>
            ))}
          </div>
          {/* Rows: 7 days × WEEKS weeks (columns) */}
          <div className="flex gap-[3px]">
            <div className="flex flex-col gap-[3px] justify-between pr-1 text-[10px] text-neutral-400">
              <span className="h-[10px] leading-[10px]">M</span>
              <span className="h-[10px] leading-[10px]">W</span>
              <span className="h-[10px] leading-[10px]">F</span>
            </div>
            <div className="flex gap-[3px]">
              {grid.map((week, wi) => (
                <div key={wi} className="flex flex-col gap-[3px]">
                  {week.map((cell, di) => {
                    const showLabel = wi === 0 && (di === 1 || di === 3 || di === 5);
                    if (showLabel) {
                      // invisible placeholder — labels already on left
                    }
                    const level = levelFor(cell.count, maxCount);
                    return (
                      <div
                        key={di}
                        className={`h-[10px] w-[10px] rounded-sm ${LEVEL_CLASSES[level]}`}
                        title={`${cell.date.toDateString()} — ${cell.count}`}
                      />
                    );
                  })}
                </div>
              ))}
            </div>
          </div>
        </div>
      </div>

      <div className="my-4 border-t border-neutral-200" />

      {/* Stats */}
      <div className="grid grid-cols-4 gap-6">
        <div>
          <div className="text-[11px] font-medium tracking-wider text-neutral-500 uppercase">
            Most active month
          </div>
          <div className="mt-1 text-base font-medium text-neutral-900">
            {stats.mostActiveMonth}
          </div>
        </div>
        <div>
          <div className="text-[11px] font-medium tracking-wider text-neutral-500 uppercase">
            Most active day
          </div>
          <div className="mt-1 text-base font-medium text-neutral-900">
            {stats.mostActiveDay}
          </div>
        </div>
        <div>
          <div className="text-[11px] font-medium tracking-wider text-neutral-500 uppercase">
            Largest streak
          </div>
          <div className="mt-1 text-base font-medium text-neutral-900">
            {stats.largestStreak}d
          </div>
        </div>
        <div>
          <div className="text-[11px] font-medium tracking-wider text-neutral-500 uppercase">
            Longest streak
          </div>
          <div className="mt-1 text-base font-medium text-neutral-900">
            {stats.longestStreak}d
          </div>
        </div>
      </div>
    </div>
  );
}
