"use client";

/**
 * Billing & subscription dashboard.
 *
 * Sections (top → bottom):
 *   1. Current plan + trial countdown banner (if trialing).
 *   2. Usage panel — tokens / deep-analyses / web searches with progress bars.
 *   3. Plan cards (Free / Pro / Premium / Enterprise) — click to upgrade via Razorpay.
 *   4. Toggles — opt out of training, enable PAYG overage.
 *   5. Cancel subscription (only when active or trialing → active).
 */

import { useCallback, useEffect, useState } from "react";
import { Loader2, AlertCircle, ShieldOff, Wallet, X, ExternalLink, Receipt, Globe } from "lucide-react";

import { useDashboard } from "../layout";
import { PlanCards } from "@/components/plan-cards";
import { Progress } from "@/components/ui/progress";
import { Switch } from "@/components/ui/switch";
import { Button } from "@/components/ui/button";
import {
  Table, TableBody, TableCell, TableHead, TableHeader, TableRow,
} from "@/components/ui/table";
import {
  getBillingStatus,
  toggleTrainingOptOut,
  togglePayg,
  cancelSubscription,
  getProfile,
  getInvoices,
  setBillingCountry,
  type BillingStatus,
  type Invoice,
} from "@/lib/api";

function fmt(n: number): string {
  if (n >= 2_000_000_000) return "Unlimited";
  if (n >= 1_000_000) return `${(n / 1_000_000).toFixed(1)}M`;
  if (n >= 1_000) return `${(n / 1_000).toFixed(0)}k`;
  return n.toString();
}

function pct(used: number, limit: number): number {
  if (!limit || limit >= 2_000_000_000) return 0;
  return Math.min(100, Math.round((used / limit) * 100));
}

export default function BillingPage() {
  const { profile, setProfile, token } = useDashboard();
  const [status, setStatus] = useState<BillingStatus | null>(null);
  const [invoices, setInvoices] = useState<Invoice[]>([]);
  const [loading, setLoading] = useState(true);
  const [err, setErr] = useState<string | null>(null);
  const [cancelOpen, setCancelOpen] = useState(false);
  const [cancelBusy, setCancelBusy] = useState(false);

  const refresh = useCallback(async () => {
    if (!token) return;
    setLoading(true);
    try {
      const [s, p, inv] = await Promise.all([
        getBillingStatus(token),
        getProfile(token),
        getInvoices(token).catch(() => ({ items: [] })),
      ]);
      setStatus(s);
      setInvoices(inv.items || []);
      setProfile({ ...profile, ...p } as typeof profile);
    } catch (e) {
      setErr(e instanceof Error ? e.message : "Failed to load billing");
    } finally {
      setLoading(false);
    }
  }, [token, profile, setProfile]);

  useEffect(() => { void refresh(); }, []); // eslint-disable-line react-hooks/exhaustive-deps

  if (loading && !status) {
    return (
      <div className="flex min-h-[60vh] items-center justify-center">
        <Loader2 className="h-6 w-6 animate-spin text-muted-foreground" />
      </div>
    );
  }
  if (err || !status) {
    return (
      <div className="px-8 py-6">
        <div className="rounded-md bg-red-50 p-4 text-sm text-red-800 ring-1 ring-red-200">
          {err || "Failed to load"}
        </div>
      </div>
    );
  }

  const onCancel = async () => {
    if (!token) return;
    setCancelBusy(true);
    try {
      await cancelSubscription(token);
      await refresh();
      setCancelOpen(false);
    } catch (e) {
      setErr(e instanceof Error ? e.message : "Cancel failed");
    } finally {
      setCancelBusy(false);
    }
  };

  return (
    <div className="px-8 py-6 space-y-6">
      <div>
        <h1 className="text-xl font-semibold text-neutral-900">Billing & subscription</h1>
        <p className="mt-1 text-sm text-neutral-500">
          Manage your plan, usage, and data preferences.
        </p>
      </div>

      {/* Trial countdown — only while trialing */}
      {status.sub_status === "trialing" && status.trial_days_left !== null && (
        <div className={`flex items-center gap-3 rounded-lg p-4 text-sm ring-1 ${
          status.trial_days_left <= 3
            ? "bg-amber-50 text-amber-900 ring-amber-200"
            : "bg-blue-50 text-blue-900 ring-blue-200"
        }`}>
          <AlertCircle className="h-4 w-4 flex-none" />
          <div className="flex-1">
            <strong>{status.trial_days_left} day{status.trial_days_left === 1 ? "" : "s"} left</strong>{" "}
            in your free trial. Upgrade now to keep your work going.
          </div>
        </div>
      )}

      {status.sub_status === "pending" && (
        <div className="flex items-center gap-3 rounded-lg bg-blue-50 p-4 text-sm text-blue-900 ring-1 ring-blue-200">
          <Loader2 className="h-4 w-4 flex-none animate-spin" />
          <div>Payment in progress. Plan will activate once Razorpay confirms.</div>
        </div>
      )}

      {/* PayPal one-off (non-IN) countdown — shown when the user has an
          active plan_expires_at. Reminds them to pay again before it
          lapses and they get downgraded to Free. */}
      {status.plan_expires_at && status.plan_days_left !== null && (
        <div className={`flex items-center justify-between gap-3 rounded-lg p-4 text-sm ring-1 ${
          status.plan_days_left <= 5
            ? "bg-amber-50 text-amber-900 ring-amber-200"
            : "bg-emerald-50 text-emerald-900 ring-emerald-200"
        }`}>
          <div>
            <strong>{status.plan_days_left} day{status.plan_days_left === 1 ? "" : "s"} of {status.plan}</strong>{" "}
            remaining (expires {new Date(status.plan_expires_at).toLocaleDateString()}).
            {status.plan_days_left <= 5 && " Pay again to keep your plan."}
          </div>
        </div>
      )}

      {/* Usage panel */}
      <div className="rounded-xl bg-card p-5 ring-1 ring-foreground/10">
        <div className="mb-4 flex items-baseline justify-between">
          <div>
            <div className="text-sm font-medium text-neutral-900">Usage this cycle</div>
            <div className="text-xs text-neutral-500 capitalize">
              On {status.plan} plan
              {status.admin_override && " · Internal account (no limits)"}
            </div>
          </div>
        </div>

        <div className="grid grid-cols-1 gap-5 sm:grid-cols-3">
          <UsageBar
            label="Tokens"
            used={status.tokens_used}
            limit={status.tokens_limit}
          />
          <UsageBar
            label="Deep analyses"
            used={status.analyses_used}
            limit={status.analyses_limit}
          />
          <UsageBar
            label="Web searches"
            used={status.web_searches_used}
            limit={status.web_searches_limit}
          />
        </div>
      </div>

      {/* Plan picker — only the part that opens Razorpay */}
      <div>
        <h2 className="mb-3 text-sm font-medium text-neutral-900">Change plan</h2>
        <PlanCards
          currentPlan={status.plan}
          onUpgraded={refresh}
          effectiveCountry={status.effective_country}
        />
      </div>

      {/* Toggles */}
      <div className="rounded-xl bg-card p-5 ring-1 ring-foreground/10 space-y-4">
        <ToggleRow
          icon={<ShieldOff className="h-4 w-4 text-neutral-500" />}
          title="Don't use my data for training"
          description="Razorpay still routes calls (we keep cost + latency metrics) but prompts and completions are NOT persisted in the observability dashboard."
          enabled={!!status.opt_out_training}
          onChange={async (v) => {
            if (!token) return;
            await toggleTrainingOptOut(token, v);
            await refresh();
          }}
        />

        <ToggleRow
          icon={<Wallet className="h-4 w-4 text-neutral-500" />}
          title="Pay-as-you-go overage"
          description={
            (status.effective_country || "").toUpperCase() === "IN"
              // Indian users — billed in ₹ via Razorpay recurring.
              ? "Continue using the product after you hit your monthly limits. Each extra analysis bills at ₹24 (Pro) or ₹14 (Premium); extra searches at our standard rate. Billed via Razorpay monthly."
              // Non-Indian (or unknown) — billed in $ via PayPal one-off
              // top-ups when their plan_expires_at lapses. We don't auto-
              // recur PayPal; user re-purchases for another 30 days.
              : "Continue using the product after you hit your monthly limits. Each extra analysis bills at $0.25 (Pro) or $0.14 (Premium); extra searches at our standard rate. Billed via PayPal at the end of each 30-day period."
          }
          enabled={!!status.payg_enabled}
          onChange={async (v) => {
            if (!token) return;
            await togglePayg(token, v);
            await refresh();
          }}
        />

        {/* Billing region — manual override on the GeoIP-detected
            country. IN gets Razorpay subscriptions; non-IN gets the
            PayPal one-off flow. Defaults to the auto-detected value;
            this lets a user explicitly switch when GeoIP misfires
            (VPN, travel). */}
        <BillingRegionRow status={status} token={token} onChanged={refresh} />
      </div>

      {/* Payments & Invoices */}
      <InvoicesTable invoices={invoices} />

      {/* Cancel */}
      {(status.sub_status === "active" || status.sub_status === "pending") &&
       !status.admin_override && status.plan !== "free" && (
        <div className="rounded-xl bg-card p-5 ring-1 ring-foreground/10">
          <div className="flex items-center justify-between">
            <div>
              <div className="text-sm font-medium text-neutral-900">Cancel subscription</div>
              <div className="text-xs text-neutral-500">
                You keep your benefits until the end of the current billing cycle.
              </div>
            </div>
            <Button variant="ghost" onClick={() => setCancelOpen(true)}>
              Cancel plan
            </Button>
          </div>
        </div>
      )}

      {status.sub_status === "canceling" && (
        <div className="rounded-lg bg-amber-50 p-4 text-sm text-amber-900 ring-1 ring-amber-200">
          Your subscription is set to cancel at the end of the current billing cycle.
        </div>
      )}

      {/* Cancel confirmation */}
      {cancelOpen && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/40 p-4"
             onClick={() => !cancelBusy && setCancelOpen(false)}>
          <div className="w-full max-w-sm rounded-xl bg-white p-5 shadow-xl"
               onClick={(e) => e.stopPropagation()}>
            <div className="mb-3 flex items-center justify-between">
              <div className="text-base font-semibold text-neutral-900">Cancel subscription?</div>
              <button onClick={() => setCancelOpen(false)} className="text-neutral-400 hover:text-neutral-600">
                <X className="h-4 w-4" />
              </button>
            </div>
            <p className="text-sm text-neutral-600">
              You'll keep your {status.plan} benefits until the end of the current billing cycle,
              then drop to Free (200k tokens / 4 analyses / 10 searches per month).
            </p>
            <div className="mt-5 flex justify-end gap-2">
              <Button variant="ghost" onClick={() => setCancelOpen(false)} disabled={cancelBusy}>
                Keep plan
              </Button>
              <Button onClick={onCancel} disabled={cancelBusy}>
                {cancelBusy ? <Loader2 className="h-4 w-4 animate-spin" /> : "Confirm cancel"}
              </Button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}

function InvoicesTable({ invoices }: { invoices: Invoice[] }) {
  if (invoices.length === 0) {
    return (
      <div className="rounded-xl bg-card p-5 ring-1 ring-foreground/10">
        <div className="flex items-center gap-2 text-sm font-medium text-neutral-900">
          <Receipt className="h-4 w-4 text-neutral-500" />
          Payments & invoices
        </div>
        <div className="mt-3 text-sm text-neutral-500">
          No invoices yet. They'll appear here after your first subscription charge.
        </div>
      </div>
    );
  }
  return (
    <div className="rounded-xl bg-card p-5 ring-1 ring-foreground/10">
      <div className="mb-3 flex items-center gap-2 text-sm font-medium text-neutral-900">
        <Receipt className="h-4 w-4 text-neutral-500" />
        Payments & invoices
      </div>
      <div className="overflow-x-auto">
        <Table>
          <TableHeader>
            <TableRow>
              <TableHead>Date</TableHead>
              <TableHead>Description</TableHead>
              <TableHead>Amount</TableHead>
              <TableHead>Status</TableHead>
              <TableHead className="text-right">Invoice</TableHead>
            </TableRow>
          </TableHeader>
          <TableBody>
            {invoices.map((i) => (
              <TableRow key={i.id}>
                <TableCell className="text-xs text-neutral-600">
                  {formatTs(i.paid_at ?? i.issued_at)}
                </TableCell>
                <TableCell className="text-sm text-neutral-700">
                  {i.subscription_id ? "Subscription charge" : "Payment"}
                  {i.invoice_number && (
                    <span className="ml-1 text-neutral-400">#{i.invoice_number}</span>
                  )}
                </TableCell>
                <TableCell className="text-sm text-neutral-700">
                  {fmtAmount(i.amount, i.currency)}
                </TableCell>
                <TableCell><StatusBadge status={i.status} /></TableCell>
                <TableCell className="text-right">
                  {i.short_url ? (
                    <a
                      href={i.short_url}
                      target="_blank"
                      rel="noreferrer"
                      className="inline-flex items-center gap-1 text-xs text-primary hover:underline"
                    >
                      View
                      <ExternalLink className="h-3 w-3" />
                    </a>
                  ) : (
                    <span className="text-xs text-neutral-400">—</span>
                  )}
                </TableCell>
              </TableRow>
            ))}
          </TableBody>
        </Table>
      </div>
      <div className="mt-3 text-[11px] text-neutral-400">
        Invoices are hosted by Razorpay. Click "View" to see the receipt or download a PDF copy.
      </div>
    </div>
  );
}

function StatusBadge({ status }: { status: string }) {
  const cls: Record<string, string> = {
    paid: "bg-emerald-50 text-emerald-700 ring-emerald-200",
    issued: "bg-blue-50 text-blue-700 ring-blue-200",
    partially_paid: "bg-amber-50 text-amber-700 ring-amber-200",
    expired: "bg-neutral-100 text-neutral-500 ring-neutral-200",
    cancelled: "bg-red-50 text-red-700 ring-red-200",
  };
  return (
    <span
      className={`inline-flex rounded-md px-2 py-0.5 text-[11px] font-medium ring-1 ${cls[status] ?? cls.issued}`}
    >
      {status.replace("_", " ")}
    </span>
  );
}

function formatTs(unix: number | null): string {
  if (!unix) return "—";
  return new Date(unix * 1000).toLocaleDateString(undefined, {
    year: "numeric", month: "short", day: "numeric",
  });
}

function fmtAmount(paise: number, currency: string): string {
  const v = (paise / 100).toFixed(2);
  if (currency === "INR") return `₹${v}`;
  return `${v} ${currency}`;
}

function UsageBar({ label, used, limit }: { label: string; used: number; limit: number }) {
  const isUnlimited = limit >= 2_000_000_000;
  return (
    <div className="space-y-1.5">
      <div className="flex items-baseline justify-between text-xs">
        <span className="font-medium text-neutral-700">{label}</span>
        <span className="text-neutral-500">
          {fmt(used)} {isUnlimited ? "" : `/ ${fmt(limit)}`}
        </span>
      </div>
      <Progress value={pct(used, limit)} />
    </div>
  );
}

function ToggleRow({
  icon, title, description, enabled, onChange,
}: {
  icon: React.ReactNode;
  title: string;
  description: string;
  enabled: boolean;
  onChange: (v: boolean) => void | Promise<void>;
}) {
  const [busy, setBusy] = useState(false);
  return (
    <div className="flex items-start justify-between gap-4">
      <div className="flex items-start gap-3">
        <div className="mt-0.5">{icon}</div>
        <div className="flex-1">
          <div className="text-sm font-medium text-neutral-900">{title}</div>
          <div className="mt-1 text-xs text-neutral-500">{description}</div>
        </div>
      </div>
      <Switch
        checked={enabled}
        disabled={busy}
        onCheckedChange={async (v) => {
          setBusy(true);
          try { await onChange(v); } finally { setBusy(false); }
        }}
      />
    </div>
  );
}

/** Two-button switch: ₹ India (Razorpay subs) vs $ Outside India (PayPal
 *  one-off). Defaults to whatever GeoIP picked at signup. The user can
 *  toggle this when the auto-detection misfires (VPN, travel). */
function BillingRegionRow({
  status, token, onChanged,
}: {
  status: BillingStatus;
  token: string;
  onChanged: () => void | Promise<void>;
}) {
  const [busy, setBusy] = useState<"IN" | "US" | null>(null);
  // Effective country drives the visual highlight: "selected" is whatever
  // currently routes the user's checkout, regardless of whether that came
  // from auto-detection or manual override.
  const current = (status.effective_country || "").toUpperCase();
  const isIN = current === "IN";

  async function pick(c: "IN" | "US") {
    setBusy(c);
    try {
      await setBillingCountry(token, c);
      await onChanged();
    } finally {
      setBusy(null);
    }
  }

  return (
    <div className="flex items-start justify-between gap-4">
      <div className="flex items-start gap-3">
        <div className="mt-0.5"><Globe className="h-4 w-4 text-neutral-500" /></div>
        <div className="flex-1">
          <div className="text-sm font-medium text-neutral-900">Billing region</div>
          <div className="mt-1 text-xs text-neutral-500">
            We auto-detected your country as{" "}
            <strong>{(status.country || "unknown").toUpperCase()}</strong>.{" "}
            India uses Razorpay (recurring ₹); other regions use PayPal (one-off $, 30 days at a time).
            {status.billing_country &&
              status.billing_country !== status.country && (
                <span className="text-neutral-400"> · Manually set to {status.billing_country.toUpperCase()}.</span>
              )}
          </div>
        </div>
      </div>
      <div className="flex items-center gap-1 rounded-md bg-neutral-100 p-0.5">
        <button
          type="button"
          onClick={() => pick("IN")}
          disabled={busy !== null}
          className={`rounded px-3 py-1 text-xs font-medium transition ${
            isIN ? "bg-white text-neutral-900 shadow-sm" : "text-neutral-600 hover:text-neutral-900"
          }`}
        >
          {busy === "IN" ? <Loader2 className="h-3 w-3 animate-spin" /> : "₹ India"}
        </button>
        <button
          type="button"
          onClick={() => pick("US")}
          disabled={busy !== null}
          className={`rounded px-3 py-1 text-xs font-medium transition ${
            !isIN ? "bg-white text-neutral-900 shadow-sm" : "text-neutral-600 hover:text-neutral-900"
          }`}
        >
          {busy === "US" ? <Loader2 className="h-3 w-3 animate-spin" /> : "$ Other"}
        </button>
      </div>
    </div>
  );
}
