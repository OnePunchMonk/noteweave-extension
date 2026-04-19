"use client";

import { useEffect, useState } from "react";
import { Loader2 } from "lucide-react";

import { useDashboard } from "./layout";
import { getActivity } from "@/lib/api";
import { PlanCards } from "@/components/plan-cards";
import { ActivityHeatmap } from "@/components/activity-heatmap";

type ActivityPoint = { date: string; count: number };

export default function OverviewPage() {
  const { profile, token } = useDashboard();
  const [activity, setActivity] = useState<ActivityPoint[] | null>(null);

  useEffect(() => {
    let cancelled = false;
    getActivity(token)
      .then((a) => {
        if (cancelled) return;
        setActivity(a.activity);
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
      <div>
        {activity === null ? (
          <div className="flex h-64 items-center justify-center rounded-xl bg-card ring-1 ring-foreground/10">
            <Loader2 className="h-5 w-5 animate-spin text-muted-foreground" />
          </div>
        ) : (
          <ActivityHeatmap activity={activity} />
        )}
      </div>
    </div>
  );
}
