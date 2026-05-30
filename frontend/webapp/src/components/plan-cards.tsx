"use client";

/**
 * Plan picker + Razorpay Checkout modal.
 *
 *   Click "Upgrade to Pro" → POST /billing/upgrade {plan: "pro"}
 *     ↓ returns razorpay_subscription_id + razorpay_key_id
 *   Load https://checkout.razorpay.com/v1/checkout.js (idempotent)
 *     ↓
 *   new window.Razorpay({...}).open() → user enters card / UPI
 *     ↓ on success
 *   handler({payment_id, subscription_id, signature}) → POST /billing/verify-payment
 *     ↓ backend HMAC-verifies signature, flips plan, returns active state
 *   Refresh profile.
 *
 * The Razorpay webhook (subscription.activated) also fires in parallel
 * as a backup — both paths converge on the same plan flip.
 */

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { Check, Loader2, Crown, X, ChevronDown } from "lucide-react";

import { useAuth } from "@/lib/auth-context";
import { useCountry } from "@/lib/use-country";
import {
  getPlans,
  startUpgrade,
  verifyPayment,
  createPayPalOrder,
  verifyPayPalPayment,
  type PlanInfo,
  type PlanSlug,
} from "@/lib/api";

declare global {
  interface Window {
    Razorpay?: new (opts: Record<string, unknown>) => {
      open: () => void;
      on: (e: string, fn: (r: unknown) => void) => void;
    };
  }
}

type Props = {
  /** Highlights this plan as the user's current one. */
  currentPlan?: string;
  /** Called after a successful upgrade so the parent can refresh /users/me. */
  onUpgraded?: () => void;
  /**
   * Effective billing country (ISO-2). When "IN" we route paid plans
   * through Razorpay subscriptions; everything else uses Razorpay's
   * PayPal one-off order flow (USD, 30 days at a time). NULL falls
   * back to Razorpay subscription — same default as before this
   * geo-routing was introduced.
   */
  effectiveCountry?: string | null;
};

const DISPLAY_ORDER: PlanSlug[] = ["free", "pro", "premium", "enterprise"];

// Rank determines which plans are "above" the current one. Progressive
// view shows only plans with rank > current rank. The full drawer shows
// everything regardless.
const PLAN_RANK: Record<PlanSlug, number> = {
  free: 0,
  pro: 1,
  premium: 2,
  enterprise: 3,
};

function rankOf(plan: string | undefined): number {
  if (!plan) return -1;
  return PLAN_RANK[plan.toLowerCase() as PlanSlug] ?? -1;
}

export function PlanCards({ currentPlan, onUpgraded, effectiveCountry }: Props) {
  // Branch the paid-plan flow on country. India → Razorpay subscription
  // (recurring INR). Anything else, INCLUDING unknown/NULL, → PayPal
  // one-off (USD, 30 days at a time). Defaulting NULL to PayPal protects
  // foreign users whose GeoIP misfired — they at least see USD prices
  // and can pay; the legacy default to ₹ subscription would lock them
  // out if their card couldn't do INR recurring.
  // Client-side ipapi.co detection (mirrors main_webapp). Seeds from the
  // parent's `effectiveCountry` so we skip the network hit when the
  // backend's stored value is good. Cookie / fresh lookup wins if the
  // user moved or signed up through a VPN.
  const detectedCountry = useCountry(effectiveCountry);
  const usePaypalFlow = (detectedCountry ?? "").toUpperCase() !== "IN";
  const { token, user } = useAuth();
  const [plans, setPlans] = useState<Record<PlanSlug, PlanInfo> | null>(null);
  const [busy, setBusy] = useState<PlanSlug | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [drawerOpen, setDrawerOpen] = useState(false);

  // Inline view: only show plans STRICTLY above the current rank. So
  // a Free user sees Pro / Premium / Enterprise; a Pro user sees just
  // Premium / Enterprise. Downgrades (and re-selecting current plan)
  // are only reachable via the "See all plans" drawer — keeps the
  // primary CTA upsell-focused.
  const currentRank = rankOf(currentPlan);
  const progressiveSlugs = useMemo<PlanSlug[]>(
    () => DISPLAY_ORDER.filter((s) => PLAN_RANK[s] > currentRank),
    [currentRank],
  );

  useEffect(() => {
    getPlans()
      .then((d) => setPlans(d.plans))
      .catch((e) => setError(e instanceof Error ? e.message : "Failed to load plans"));
  }, []);

  // Lazy-load Razorpay's checkout JS once on mount. We keep a ref to
  // the load Promise so handleUpgrade can await it instead of polling.
  // If the script is already injected (e.g. user navigated back to this
  // page), reuse the existing global.
  const rzpReadyRef = useRef<Promise<void> | null>(null);
  useEffect(() => {
    if (typeof window === "undefined") return;
    if (window.Razorpay) {
      rzpReadyRef.current = Promise.resolve();
      return;
    }
    if (rzpReadyRef.current) return;
    rzpReadyRef.current = new Promise<void>((resolve, reject) => {
      const existing = document.querySelector<HTMLScriptElement>(
        'script[src="https://checkout.razorpay.com/v1/checkout.js"]',
      );
      const s = existing ?? document.createElement("script");
      if (!existing) {
        s.src = "https://checkout.razorpay.com/v1/checkout.js";
        s.async = true;
        document.body.appendChild(s);
      }
      s.addEventListener("load", () => resolve());
      s.addEventListener("error", () =>
        reject(new Error("Razorpay checkout script blocked or unreachable")),
      );
      // If the script has already finished loading before we attached
      // the listener (e.g. browser cache), window.Razorpay is set.
      setTimeout(() => {
        if (window.Razorpay) resolve();
      }, 50);
    });
  }, []);

  /** Shared check: Razorpay <script> finished loading + window.Razorpay
   *  exists. Throws a user-readable error otherwise. */
  const ensureRazorpayLoaded = useCallback(async () => {
    try {
      await Promise.race([
        rzpReadyRef.current ?? Promise.reject(new Error("script not initialized")),
        new Promise((_, rej) =>
          setTimeout(() => rej(new Error("Razorpay script load timed out (10s)")), 10000),
        ),
      ]);
    } catch (e) {
      throw new Error(
        (e instanceof Error ? e.message : "Razorpay checkout failed to load") +
          " — try disabling ad-blockers or check your network.",
      );
    }
    if (!window.Razorpay) {
      throw new Error("Razorpay checkout failed to load (global missing)");
    }
  }, []);

  const handleUpgrade = useCallback(async (plan: PlanSlug) => {
    if (!token || !user) return;
    if (plan === "enterprise") {
      window.open(
        "https://noteweave.io/contact-us.html#contact-form",
        "_blank",
        "noopener,noreferrer",
      );
      return;
    }
    if (plan === "free") {
      // Downgrade — same legacy stub flip on the Razorpay endpoint.
      setBusy(plan); setError(null);
      try {
        await startUpgrade(token, plan);
        onUpgraded?.();
      } catch (e) {
        setError(e instanceof Error ? e.message : "Failed");
      } finally {
        setBusy(null);
      }
      return;
    }

    setBusy(plan);
    setError(null);
    try {
      if (usePaypalFlow) {
        // Non-IN: create a USD one-off Razorpay Order; PayPal is one
        // of the methods Razorpay's modal shows for foreign-currency
        // orders. Same JS Checkout SDK; just `order_id` instead of
        // `subscription_id`.
        const order = await createPayPalOrder(token, plan);
        await ensureRazorpayLoaded();
        // ensureRazorpayLoaded guarantees window.Razorpay exists or
        // throws; the cast tells TS what control-flow analysis can't
        // see across the async boundary.
        const Razorpay = window.Razorpay!;
        const rzp = new Razorpay({
          key: order.razorpay_key_id,
          order_id: order.order_id,
          amount: order.amount,
          currency: order.currency,
          name: "Noteweave",
          description: `${plan.charAt(0).toUpperCase() + plan.slice(1)} plan — 30 days`,
          prefill: { email: user.email, name: user.name },
          theme: { color: "#dc2626" },
          handler: async (resp: unknown) => {
            const r = resp as {
              razorpay_payment_id: string;
              razorpay_order_id: string;
              razorpay_signature: string;
            };
            try {
              await verifyPayPalPayment(token, r);
              onUpgraded?.();
            } catch (e) {
              setError(e instanceof Error ? e.message : "Payment verification failed");
            } finally {
              setBusy(null);
            }
          },
          modal: { ondismiss: () => setBusy(null) },
        });
        rzp.on("payment.failed", (resp: unknown) => {
          const err = (resp as { error?: { description?: string } })?.error?.description;
          setError(err || "Payment failed");
          setBusy(null);
        });
        rzp.open();
        return;
      }

      // India: classic Razorpay subscription flow.
      const up = await startUpgrade(token, plan);
      if (up.stub) {
        onUpgraded?.();
        setBusy(null);
        return;
      }
      await ensureRazorpayLoaded();
      if (!up.razorpay_subscription_id || !up.razorpay_key_id) {
        throw new Error("Backend missing Razorpay credentials");
      }
      const Razorpay = window.Razorpay!;
      const rzp = new Razorpay({
        key: up.razorpay_key_id,
        subscription_id: up.razorpay_subscription_id,
        name: "Noteweave",
        description: `${plan.charAt(0).toUpperCase() + plan.slice(1)} plan — monthly`,
        prefill: { email: user.email, name: user.name },
        theme: { color: "#dc2626" },
        handler: async (resp: unknown) => {
          const r = resp as {
            razorpay_payment_id: string;
            razorpay_subscription_id: string;
            razorpay_signature: string;
          };
          try {
            await verifyPayment(token, r);
            onUpgraded?.();
          } catch (e) {
            setError(e instanceof Error ? e.message : "Payment verification failed");
          } finally {
            setBusy(null);
          }
        },
        modal: { ondismiss: () => setBusy(null) },
      });
      rzp.on("payment.failed", (resp: unknown) => {
        const err = (resp as { error?: { description?: string } })?.error?.description;
        setError(err || "Payment failed");
        setBusy(null);
      });
      rzp.open();
    } catch (e) {
      setError(e instanceof Error ? e.message : "Upgrade failed");
      setBusy(null);
    }
  }, [token, user, onUpgraded, usePaypalFlow, ensureRazorpayLoaded]);

  if (!plans && error) {
    return (
      <div className="rounded-md bg-red-50 p-3 text-sm text-red-800 ring-1 ring-red-200">
        {error}
      </div>
    );
  }
  if (!plans) {
    return (
      <div className="flex justify-center py-8">
        <Loader2 className="h-6 w-6 animate-spin text-muted-foreground" />
      </div>
    );
  }

  // Renders one plan card. Used for both inline (progressive) view and
  // the "See all plans" drawer — same visuals, same button behaviour.
  const renderPlanCard = (slug: PlanSlug, opts?: { allowDowngrade?: boolean }) => {
    const p = plans[slug];
    if (!p) return null;
    const isCurrent =
      !!currentPlan && slug.toLowerCase() === currentPlan.toLowerCase();
    // "Most popular" highlights Pro, not Premium. Pro is the best-fit
    // tier for individual researchers; Premium is for power users.
    const isPopular = slug === "pro";
    const isDowngrade = PLAN_RANK[slug] < currentRank;
    return (
      <div
        key={slug}
        className={`relative flex flex-col rounded-xl bg-card p-5 ring-1 ${
          isCurrent
            ? "ring-primary/40"
            : isPopular
            ? "ring-amber-300/60"
            : "ring-foreground/10"
        }`}
      >
        {isCurrent && (
          <div className="absolute -top-2 left-4 rounded-md bg-[#FBF0EF] px-2 py-0.5 text-[11px] font-medium text-primary ring-1 ring-primary/20">
            Current plan
          </div>
        )}
        {isPopular && !isCurrent && (
          <div className="absolute -top-2 right-4 flex items-center gap-1 rounded-md bg-amber-50 px-2 py-0.5 text-[11px] font-medium text-amber-700 ring-1 ring-amber-200">
            <Crown className="h-3 w-3" />
            Most popular
          </div>
        )}

        <div className="flex items-baseline justify-between">
          <div className="text-lg font-semibold text-neutral-900">{p.name}</div>
          <div className="text-sm text-neutral-500">
            {p.price_inr_per_month === null ? (
              <a
                href="https://noteweave.io/contact-us.html#contact-form"
                target="_blank"
                rel="noopener noreferrer"
                className="underline-offset-2 hover:underline"
              >
                Contact us
              </a>
            ) : p.price_inr_per_month === 0 ? (
              "Free"
            ) : usePaypalFlow && p.price_usd_per_month ? (
              `$${p.price_usd_per_month}/mo`
            ) : (
              `₹${p.price_inr_per_month}/mo`
            )}
          </div>
        </div>

        {slug !== "enterprise" && (
          <div className="mt-1 text-xs font-medium text-emerald-600">
            {slug === "free" ? "14-day free trial included" : "Includes 14-day free trial"}
          </div>
        )}

        <ul className="mt-4 flex-1 space-y-1.5 text-sm text-neutral-600">
          {p.features.map((f) => (
            <li key={f} className="flex items-start gap-2">
              <Check className="mt-0.5 h-3.5 w-3.5 flex-none text-emerald-600" />
              <span>{f}</span>
            </li>
          ))}
        </ul>

        <button
          type="button"
          onClick={() => handleUpgrade(slug)}
          disabled={isCurrent || busy === slug || (isDowngrade && !opts?.allowDowngrade)}
          className={`mt-5 w-full rounded-lg px-3 py-2 text-sm font-medium transition ${
            isCurrent
              ? "bg-neutral-100 text-neutral-400 cursor-not-allowed"
              : isDowngrade
              ? "bg-white text-neutral-700 ring-1 ring-foreground/10 hover:bg-neutral-50 disabled:opacity-60"
              : "bg-primary text-white hover:bg-primary/90 disabled:opacity-60"
          }`}
        >
          {busy === slug ? (
            <Loader2 className="mx-auto h-4 w-4 animate-spin" />
          ) : isCurrent ? (
            "Current plan"
          ) : slug === "enterprise" ? (
            "Contact sales"
          ) : isDowngrade ? (
            `Downgrade to ${p.name}`
          ) : (
            `Upgrade to ${p.name}`
          )}
        </button>
      </div>
    );
  };

  const allOnTop = progressiveSlugs.length === 0;

  return (
    <div className="space-y-3">
      {allOnTop ? (
        <div className="rounded-xl bg-card p-6 text-sm text-neutral-500 ring-1 ring-foreground/10">
          You're on our highest tier. Tap{" "}
          <button
            type="button"
            className="font-medium text-primary hover:underline"
            onClick={() => setDrawerOpen(true)}
          >
            See all plans
          </button>{" "}
          to compare or downgrade.
        </div>
      ) : (
        <div
          className={`grid grid-cols-1 items-stretch gap-4 ${
            progressiveSlugs.length >= 3 ? "lg:grid-cols-3" : "lg:grid-cols-2"
          }`}
        >
          {progressiveSlugs.map((slug) => renderPlanCard(slug))}
        </div>
      )}

      {/* Footer row: link to the full drawer. Anchor styled — keeps the
          primary CTA on the upsell cards above. */}
      <div className="flex justify-end pt-1">
        <button
          type="button"
          onClick={() => setDrawerOpen(true)}
          className="inline-flex items-center gap-1 text-sm text-neutral-500 hover:text-neutral-800"
        >
          See all plans
          <ChevronDown className="h-3.5 w-3.5" />
        </button>
      </div>

      {error && (
        <div className="rounded-md bg-red-50 p-3 text-sm text-red-800 ring-1 ring-red-200">
          {error}
        </div>
      )}

      {/* Bottom-up drawer with the full plan grid, including downgrades.
          Slides up from the bottom; backdrop dims the page; Esc / backdrop
          click closes it. Once an upgrade kicks off, busy state is shared
          with the inline view, so closing the drawer mid-flow is safe. */}
      {drawerOpen && (
        <div
          className="fixed inset-0 z-50 flex items-end bg-black/40"
          onClick={() => setDrawerOpen(false)}
        >
          <div
            className="w-full max-h-[90vh] overflow-y-auto rounded-t-2xl bg-background p-6 shadow-2xl animate-in slide-in-from-bottom duration-200"
            onClick={(e) => e.stopPropagation()}
          >
            <div className="mb-5 flex items-baseline justify-between">
              <div>
                <h2 className="text-lg font-semibold text-neutral-900">Choose a plan</h2>
                <p className="mt-0.5 text-sm text-neutral-500">
                  Upgrade, downgrade, or{" "}
                  <a
                    href="https://noteweave.io/contact-us.html#contact-form"
                    target="_blank"
                    rel="noopener noreferrer"
                    className="underline underline-offset-2 hover:text-neutral-700"
                  >
                    contact us
                  </a>{" "}
                  for Enterprise.
                </p>
              </div>
              <button
                onClick={() => setDrawerOpen(false)}
                className="rounded p-1 text-neutral-400 hover:bg-neutral-100"
                aria-label="Close"
              >
                <X className="h-5 w-5" />
              </button>
            </div>
            <div className="grid grid-cols-1 items-stretch gap-4 lg:grid-cols-4">
              {DISPLAY_ORDER.map((slug) =>
                renderPlanCard(slug, { allowDowngrade: true }),
              )}
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
