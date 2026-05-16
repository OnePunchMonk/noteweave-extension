"use client";

/**
 * <HealthPill /> — 2-state Live/Down indicator for the backend.
 *
 * Polls /health every 30s. /health returns {status: "ok"} when Redis is
 * reachable; anything else (network fail, "degraded") → red.
 *
 * Kept deliberately tiny (no per-subsystem breakdown) per product decision —
 * if we want richer status later, expand here.
 */

import { useEffect, useState } from "react";

import { getHealth } from "@/lib/api";

const POLL_INTERVAL_MS = 30_000;

type State = "loading" | "live" | "down";

export function HealthPill() {
  const [state, setState] = useState<State>("loading");

  useEffect(() => {
    let cancelled = false;

    async function check() {
      try {
        const h = await getHealth();
        if (cancelled) return;
        setState(h.status === "ok" ? "live" : "down");
      } catch {
        if (cancelled) return;
        setState("down");
      }
    }

    check();
    const handle = setInterval(check, POLL_INTERVAL_MS);
    return () => {
      cancelled = true;
      clearInterval(handle);
    };
  }, []);

  const label =
    state === "loading"
      ? "Checking status…"
      : state === "live"
        ? "All Noteweave systems are online"
        : "Noteweave systems are offline";
  const tone =
    state === "live"
      ? "text-emerald-600"
      : state === "down"
        ? "text-red-500"
        : "text-neutral-400";
  const dot =
    state === "live"
      ? "bg-emerald-500"
      : state === "down"
        ? "bg-red-500"
        : "bg-neutral-400";

  return (
    <div
      className={`flex items-center gap-1.5 text-xs ${tone}`}
      title="Backend status — polled every 30s"
    >
      <span className={`h-2 w-2 rounded-full ${dot}`} />
      {label}
    </div>
  );
}
