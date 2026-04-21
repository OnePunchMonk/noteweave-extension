"use client";

import { useEffect, useState } from "react";
import { Loader2, Download } from "lucide-react";

import { useDashboard } from "./layout";
import { getActivity, getExtensionStatus } from "@/lib/api";
import { PlanCards } from "@/components/plan-cards";
import { ActivityHeatmap } from "@/components/activity-heatmap";
import { Button } from "@/components/ui/button";

type ActivityPoint = { date: string; count: number };
type ExtStatus = { connected: boolean; last_seen: string | null };

const STATUS_POLL_INTERVAL_MS = 30_000;
const VSCODE_EXTENSION_ID = "noteweave.noteweave";
const MARKETPLACE_URL = `https://marketplace.visualstudio.com/items?itemName=${VSCODE_EXTENSION_ID}`;

// Launches VS Code's `vscode:` deep link; if no handler grabs focus within
// ~1.5s (i.e. VS Code isn't installed / not registered), fall back to the
// marketplace URL. Same behaviour as the /download page.
function handleDownload() {
  const start = Date.now();
  const fallback = window.setTimeout(() => {
    if (Date.now() - start < 2000 && document.visibilityState === "visible") {
      window.open(MARKETPLACE_URL, "_blank", "noopener,noreferrer");
    }
  }, 1500);
  const onHide = () => window.clearTimeout(fallback);
  document.addEventListener("visibilitychange", onHide, { once: true });
  window.location.href = `vscode:extension/${VSCODE_EXTENSION_ID}`;
}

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
        .catch(() => { if (!cancelled) setExtStatus({ connected: false, last_seen: null }); });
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
      ? "Plugin active on VS Code"
      : "Plugin offline";
  const pillClass = pillConnected ? "text-primary" : "text-red-500";
  const dotClass = pillConnected ? "bg-primary" : "bg-red-500";

  return (
    <div className="px-8 py-6">
      {/* Header */}
      <div className="flex items-center justify-between mb-6">
        <h1 className="text-xl font-semibold text-neutral-900">Overview</h1>
        <div
          className={`flex items-center gap-2 text-sm ${pillClass}`}
          title={extStatus?.last_seen ? `Last seen ${extStatus.last_seen}` : undefined}
        >
          <span className={`h-2 w-2 rounded-full ${dotClass}`} />
          {pillLabel}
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

      {/* Download card. Promoted when the extension is offline (first-time
          users land here), quieter secondary card otherwise. */}
      <div className="mt-6">
        {pillConnected ? (
          <div className="flex items-center justify-between rounded-xl bg-card ring-1 ring-foreground/10 px-5 py-4">
            <div>
              <div className="text-sm font-medium text-neutral-900">
                Using Noteweave on another machine?
              </div>
              <div className="text-xs text-neutral-500 mt-0.5">
                Install the VS Code extension anywhere you work.
              </div>
            </div>
            <Button
              type="button"
              size="sm"
              variant="outline"
              onClick={handleDownload}
            >
              <Download className="mr-2 h-4 w-4" />
              Download
            </Button>
          </div>
        ) : (
          <div className="rounded-xl bg-card ring-1 ring-primary/25 px-6 py-5">
            <div className="flex items-start justify-between gap-4">
              <div>
                <div className="text-base font-semibold text-neutral-900">
                  Get started: install the VS Code extension
                </div>
                <div className="text-sm text-neutral-500 mt-1 max-w-[520px]">
                  Noteweave lives inside VS Code. Install it to search papers,
                  draft experiment plans, and keep your research in one place.
                </div>
              </div>
              <Button
                type="button"
                size="lg"
                onClick={handleDownload}
              >
                <Download className="mr-2 h-4 w-4" />
                Download Noteweave
              </Button>
            </div>
          </div>
        )}
      </div>
    </div>
  );
}
