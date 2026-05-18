"use client";

import { useEffect, useState } from "react";
import { Loader2 } from "lucide-react";

import { useDashboard } from "./layout";
import { getActivity, getExtensionStatus } from "@/lib/api";
import { ActivityHeatmap } from "@/components/activity-heatmap";
import { InstallCard } from "@/components/install-card";
import { HealthPill } from "@/components/health-pill";
import { UsageBanner } from "@/components/usage-banner";

type ActivityPoint = { date: string; count: number };
type ExtStatus = { connected: boolean; last_seen: string | null; host_apps: string[] };

// vscode.env.appName values we want to shorten for the pill.
function prettyHostApp(raw: string): string {
  if (raw === "Visual Studio Code") return "VS Code";
  return raw;
}

function formatHostList(hosts: string[]): string {
  if (hosts.length === 0) return "your IDE";
  const names = hosts.map(prettyHostApp);
  if (names.length === 1) return names[0];
  if (names.length === 2) return `${names[0]} and ${names[1]}`;
  return `${names.slice(0, -1).join(", ")}, and ${names[names.length - 1]}`;
}

const STATUS_POLL_INTERVAL_MS = 30_000;

export default function OverviewPage() {
  const { profile, token } = useDashboard();
  const [activity, setActivity] = useState<ActivityPoint[] | null>(null);
  const [extStatus, setExtStatus] = useState<ExtStatus | null>(null);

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

  // Poll extension presence every 30s. Backend reads a Redis key written on
  // WS connect + heartbeat; it flips to offline ~60s after the last signal.
  useEffect(() => {
    let cancelled = false;
    const fetchStatus = () =>
      getExtensionStatus(token)
        .then((s) => { if (!cancelled) setExtStatus(s); })
        .catch(() => { if (!cancelled) setExtStatus({ connected: false, last_seen: null, host_apps: [] }); });
    fetchStatus();
    const handle = setInterval(fetchStatus, STATUS_POLL_INTERVAL_MS);
    return () => {
      cancelled = true;
      clearInterval(handle);
    };
  }, [token]);

  const pillConnected = extStatus?.connected === true;
  const pillLabel = extStatus === null
    ? "Checking…"
    : pillConnected
      ? `Plugin active on ${formatHostList(extStatus.host_apps)}`
      : "Plugin offline";
  const pillClass = pillConnected ? "text-primary" : "text-red-500";
  const dotClass = pillConnected ? "bg-primary" : "bg-red-500";

  return (
    <div className="px-8 py-6">
      {/* Header */}
      <div className="flex items-center justify-between mb-6">
        <h1 className="text-xl font-semibold text-neutral-900">Overview</h1>
        <div className="flex items-center gap-4">
          <HealthPill />
          <div
            className={`flex items-center gap-2 text-sm ${pillClass}`}
            title={extStatus?.last_seen ? `Last seen ${extStatus.last_seen}` : undefined}
          >
            <span className={`h-2 w-2 rounded-full ${dotClass}`} />
            {pillLabel}
          </div>
        </div>
      </div>

      {/* Usage + trial countdown — replaces the old plan-cards strip.
          Full plan picker lives on /dashboard/billing. */}
      <div className="mb-6">
        <UsageBanner token={token} />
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

      {/* Install card: VS Code marketplace + Cursor/Windsurf curl one-liner. */}
      <div className="mt-6">
        <InstallCard />
      </div>
    </div>
  );
}
