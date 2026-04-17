"use client";

import { useEffect, useState } from "react";
import { Loader2, ArrowUp } from "lucide-react";

import { useDashboard } from "./layout";
import { getActivity, getUsage } from "@/lib/api";
import { PlanCards } from "@/components/plan-cards";
import { ActivityHeatmap } from "@/components/activity-heatmap";

type ActivityPoint = { date: string; count: number };

const INSIGHTS = [
  { label: "Queries resolved", valueKey: "queries" },
  { label: "Papers analysed", valueKey: "papers" },
  { label: "Hypothesis created", valueKey: "hypothesis" },
  { label: "Experiments ran", valueKey: "experiments" },
] as const;

export default function OverviewPage() {
  const { profile, token } = useDashboard();
  const [activity, setActivity] = useState<ActivityPoint[] | null>(null);
  const [insights, setInsights] = useState({
    queries: 20841,
    papers: 2841,
    hypothesis: 2841,
    experiments: 6200,
  });

  useEffect(() => {
    let cancelled = false;
    Promise.all([getActivity(token), getUsage(token)])
      .then(([a, u]) => {
        if (cancelled) return;
        setActivity(a.activity);
        setInsights((prev) => ({ ...prev, queries: u.tokens_used || prev.queries }));
      })
      .catch(() => setActivity([]));
    return () => {
      cancelled = true;
    };
  }, [token]);

  return (
    <div className="px-8 py-6">
      {/* Header */}
      <div className="flex items-center justify-between mb-6">
        <h1 className="text-xl font-semibold text-neutral-900">Overview</h1>
        <div className="flex items-center gap-2 text-sm text-primary">
          <span className="h-2 w-2 rounded-full bg-primary" />
          Plugin active on VS Code
        </div>
      </div>

      {/* Plan cards */}
      <div className="mb-6">
        <PlanCards currentPlan={profile.plan} />
      </div>

      {/* Heatmap */}
      <div className="mb-6">
        {activity === null ? (
          <div className="flex h-64 items-center justify-center rounded-xl bg-card ring-1 ring-foreground/10">
            <Loader2 className="h-5 w-5 animate-spin text-muted-foreground" />
          </div>
        ) : (
          <ActivityHeatmap activity={activity} />
        )}
      </div>

      {/* Insights */}
      <div>
        <div className="mb-2 text-sm text-neutral-500">Insights</div>
        <div className="grid grid-cols-2 gap-4 lg:grid-cols-4">
          {INSIGHTS.map((card) => (
            <div
              key={card.label}
              className="rounded-xl bg-card ring-1 ring-foreground/10 p-4"
            >
              <div className="text-[11px] font-medium tracking-wider text-neutral-500 uppercase">
                {card.label}
              </div>
              <div className="mt-2 text-2xl font-semibold text-neutral-900">
                {insights[card.valueKey].toLocaleString()}
              </div>
              <div className="mt-3 flex items-center gap-1 text-xs text-[#818251]">
                <ArrowUp className="h-3 w-3" />
                18% vs last month
              </div>
            </div>
          ))}
        </div>
      </div>
    </div>
  );
}
