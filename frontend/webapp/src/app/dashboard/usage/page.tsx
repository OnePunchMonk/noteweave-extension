"use client";

import { useEffect, useState } from "react";
import { ChevronLeft, ChevronRight, Loader2 } from "lucide-react";

import { useDashboard } from "../layout";
import {
  getUsage,
  getUsageEvents,
  getUsageTimeseries,
  type UsageEvent,
  type UsageSeriesPoint,
} from "@/lib/api";
import { UsageChart } from "@/components/usage-chart";
import { Button } from "@/components/ui/button";

const PAGE_SIZE = 20;
const DEFAULT_DAYS = 30;

type UsageStats = { tokens_used: number; tokens_limit: number };

function relativeTime(iso: string): string {
  const diff = Date.now() - new Date(iso).getTime();
  const sec = Math.round(diff / 1000);
  if (sec < 60) return `${sec}s ago`;
  const min = Math.round(sec / 60);
  if (min < 60) return `${min}m ago`;
  const hr = Math.round(min / 60);
  if (hr < 24) return `${hr}h ago`;
  const day = Math.round(hr / 24);
  if (day < 30) return `${day}d ago`;
  return new Date(iso).toLocaleDateString();
}

export default function UsagePage() {
  const { token } = useDashboard();
  const [usage, setUsage] = useState<UsageStats | null>(null);
  const [series, setSeries] = useState<UsageSeriesPoint[] | null>(null);
  const [events, setEvents] = useState<UsageEvent[] | null>(null);
  const [total, setTotal] = useState(0);
  const [page, setPage] = useState(0);

  useEffect(() => {
    let cancelled = false;
    Promise.all([
      getUsage(token),
      getUsageTimeseries(token, DEFAULT_DAYS),
    ])
      .then(([u, ts]) => {
        if (cancelled) return;
        setUsage({ tokens_used: u.tokens_used, tokens_limit: u.tokens_limit });
        setSeries(ts.series);
      })
      .catch(() => {
        if (cancelled) return;
        setUsage({ tokens_used: 0, tokens_limit: 0 });
        setSeries([]);
      });
    return () => {
      cancelled = true;
    };
  }, [token]);

  useEffect(() => {
    let cancelled = false;
    getUsageEvents(token, PAGE_SIZE, page * PAGE_SIZE)
      .then((res) => {
        if (cancelled) return;
        setEvents(res.events);
        setTotal(res.total);
      })
      .catch(() => {
        if (cancelled) return;
        setEvents([]);
      });
    return () => {
      cancelled = true;
    };
  }, [page, token]);

  const apiCalls = usage?.tokens_used ?? 0;
  const totalPages = Math.max(1, Math.ceil(total / PAGE_SIZE));

  const cards = [
    { label: "API Calls", value: apiCalls.toLocaleString() },
    { label: "Documents", value: "2,841" },
    { label: "Storage", value: "2,841" },
    { label: "Experiments ran", value: "6,200" },
  ];

  return (
    <div className="px-8 py-6 space-y-6">
      <div>
        <h1 className="text-xl font-semibold text-neutral-900">Usage</h1>
        <p className="mt-1 text-sm text-neutral-500">
          Here&rsquo;s where your tokens are going.
        </p>
      </div>

      {/* Summary cards */}
      {usage === null ? (
        <div className="flex h-32 items-center justify-center">
          <Loader2 className="h-5 w-5 animate-spin text-muted-foreground" />
        </div>
      ) : (
        <div className="grid grid-cols-2 gap-4 lg:grid-cols-4">
          {cards.map((c) => (
            <div
              key={c.label}
              className="rounded-xl bg-card ring-1 ring-foreground/10 p-4"
            >
              <div className="text-[11px] font-medium tracking-wider text-neutral-500 uppercase">
                {c.label}
              </div>
              <div className="mt-2 text-2xl font-semibold text-neutral-900">
                {c.value}
              </div>
              <div className="mt-3 text-xs text-neutral-500">
                of {((usage?.tokens_limit ?? 0) / 1000).toFixed(0)}K
              </div>
            </div>
          ))}
        </div>
      )}

      {/* Chart */}
      {series === null ? (
        <div className="flex h-40 items-center justify-center rounded-xl bg-card ring-1 ring-foreground/10">
          <Loader2 className="h-5 w-5 animate-spin text-muted-foreground" />
        </div>
      ) : (
        <UsageChart series={series} days={DEFAULT_DAYS} />
      )}

      {/* Events table */}
      <div className="rounded-xl bg-card ring-1 ring-foreground/10 overflow-hidden">
        <div className="flex items-center justify-between border-b border-neutral-200 px-4 py-3">
          <div>
            <div className="text-sm font-medium text-neutral-900">Recent calls</div>
            <div className="text-xs text-neutral-500">
              {total.toLocaleString()} total
            </div>
          </div>
          <div className="flex items-center gap-2">
            <Button
              variant="outline"
              size="sm"
              disabled={page === 0}
              onClick={() => setPage((p) => Math.max(0, p - 1))}
            >
              <ChevronLeft className="h-4 w-4" />
            </Button>
            <span className="text-xs text-neutral-500">
              {page + 1} / {totalPages}
            </span>
            <Button
              variant="outline"
              size="sm"
              disabled={page + 1 >= totalPages}
              onClick={() => setPage((p) => p + 1)}
            >
              <ChevronRight className="h-4 w-4" />
            </Button>
          </div>
        </div>

        {events === null ? (
          <div className="flex h-40 items-center justify-center">
            <Loader2 className="h-5 w-5 animate-spin text-muted-foreground" />
          </div>
        ) : events.length === 0 ? (
          <div className="px-4 py-8 text-center text-sm text-neutral-500">
            No API calls yet.
          </div>
        ) : (
          <div className="overflow-x-auto">
            <table className="w-full text-sm">
              <thead>
                <tr className="border-b border-neutral-200 text-xs font-medium text-neutral-500">
                  <th className="px-4 py-2 text-left">When</th>
                  <th className="px-4 py-2 text-left">Agent</th>
                  <th className="px-4 py-2 text-left">Model</th>
                  <th className="px-4 py-2 text-right">Input</th>
                  <th className="px-4 py-2 text-right">Output</th>
                  <th className="px-4 py-2 text-right">Total</th>
                </tr>
              </thead>
              <tbody>
                {events.map((e) => (
                  <tr
                    key={e.id}
                    className="border-b border-neutral-100 last:border-b-0 hover:bg-neutral-50/50"
                  >
                    <td
                      className="px-4 py-2.5 text-neutral-700"
                      title={new Date(e.created_at).toLocaleString()}
                    >
                      {relativeTime(e.created_at)}
                    </td>
                    <td className="px-4 py-2.5">
                      <span className="inline-flex items-center rounded-md bg-[#FBF0EF] px-2 py-0.5 text-xs font-medium text-primary">
                        {e.agent}
                      </span>
                    </td>
                    <td className="px-4 py-2.5 text-neutral-600 text-xs font-mono">
                      {e.model}
                    </td>
                    <td className="px-4 py-2.5 text-right tabular-nums text-neutral-700">
                      {e.input_tokens.toLocaleString()}
                    </td>
                    <td className="px-4 py-2.5 text-right tabular-nums text-neutral-700">
                      {e.output_tokens.toLocaleString()}
                    </td>
                    <td className="px-4 py-2.5 text-right tabular-nums font-medium text-neutral-900">
                      {e.total_tokens.toLocaleString()}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </div>
    </div>
  );
}
