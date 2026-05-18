"use client";

/**
 * <UsageBanner /> — top-of-dashboard summary of:
 *   - current plan + trial countdown (if trialing)
 *   - tokens used this cycle
 *   - deep-analysis credits used
 *   - web searches used
 *
 * Compact 4-column strip on the dashboard overview page. Numbers come
 * from /billing/status (single fetch, no polling — refresh on navigation).
 *
 * Falls back gracefully when the user is on a legacy unlimited plan
 * (admin_override=true) by showing "Unlimited" instead of bars.
 */

import { useEffect, useState } from "react";
import Link from "next/link";
import { AlertCircle, Loader2 } from "lucide-react";

import { Progress } from "@/components/ui/progress";
import { getBillingStatus, type BillingStatus } from "@/lib/api";

type Props = { token: string };

function fmt(n: number): string {
  if (n >= 2_000_000_000) return "∞";
  if (n >= 1_000_000) return `${(n / 1_000_000).toFixed(1)}M`;
  if (n >= 1_000) return `${(n / 1_000).toFixed(0)}k`;
  return n.toString();
}

function pct(used: number, limit: number): number {
  if (!limit || limit >= 2_000_000_000) return 0;
  return Math.min(100, Math.round((used / limit) * 100));
}

export function UsageBanner({ token }: Props) {
  const [s, setS] = useState<BillingStatus | null>(null);

  useEffect(() => {
    getBillingStatus(token).then(setS).catch(() => setS(null));
  }, [token]);

  if (!s) {
    return (
      <div className="flex h-24 items-center justify-center rounded-xl bg-card ring-1 ring-foreground/10">
        <Loader2 className="h-5 w-5 animate-spin text-muted-foreground" />
      </div>
    );
  }

  const isUnlimited = s.admin_override || s.tokens_limit >= 2_000_000_000;

  return (
    <div className="space-y-3">
      {/* Trial countdown banner — only while trialing */}
      {s.sub_status === "trialing" && s.trial_days_left !== null && (
        <div
          className={`flex items-center justify-between gap-3 rounded-lg p-3 text-sm ring-1 ${
            s.trial_days_left <= 3
              ? "bg-amber-50 text-amber-900 ring-amber-200"
              : "bg-blue-50 text-blue-900 ring-blue-200"
          }`}
        >
          <div className="flex items-center gap-2">
            <AlertCircle className="h-4 w-4 flex-none" />
            <span>
              <strong>{s.trial_days_left} day{s.trial_days_left === 1 ? "" : "s"} left</strong>{" "}
              in your free trial.
            </span>
          </div>
          <Link
            href="/dashboard/billing"
            className="text-xs font-medium underline hover:no-underline"
          >
            Upgrade now →
          </Link>
        </div>
      )}

      {/* Usage grid */}
      <div className="rounded-xl bg-card p-4 ring-1 ring-foreground/10">
        <div className="mb-3 flex items-baseline justify-between">
          <div className="text-sm font-medium text-neutral-900 capitalize">
            {s.plan} plan
          </div>
          <Link
            href="/dashboard/billing"
            className="text-xs text-neutral-500 hover:text-neutral-700 hover:underline"
          >
            Manage plan & billing →
          </Link>
        </div>
        <div className="grid grid-cols-1 gap-4 sm:grid-cols-3">
          <Stat
            label="Tokens"
            used={s.tokens_used}
            limit={s.tokens_limit}
            unlimited={isUnlimited}
          />
          <Stat
            label="Deep analyses"
            used={s.analyses_used}
            limit={s.analyses_limit}
            unlimited={isUnlimited}
          />
          <Stat
            label="Web searches"
            used={s.web_searches_used}
            limit={s.web_searches_limit}
            unlimited={isUnlimited}
          />
        </div>
      </div>
    </div>
  );
}

function Stat({
  label, used, limit, unlimited,
}: { label: string; used: number; limit: number; unlimited: boolean }) {
  return (
    <div className="space-y-1.5">
      <div className="flex items-baseline justify-between text-xs">
        <span className="font-medium text-neutral-700">{label}</span>
        <span className="text-neutral-500">
          {fmt(used)}
          {!unlimited && (
            <span className="text-neutral-400"> / {fmt(limit)}</span>
          )}
        </span>
      </div>
      {!unlimited && <Progress value={pct(used, limit)} />}
    </div>
  );
}
