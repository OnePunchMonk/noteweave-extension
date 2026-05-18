"use client";

/**
 * /systems-down — friendly fallback when the backend can't be reached.
 *
 * Reached when:
 *   - /auth/login or /auth/signup XHR fails with TypeError (network down)
 *     or returns 5xx — the login/signup pages redirect here.
 *   - Marketing site's pre-flight /health check on login button fails.
 *
 * The page auto-polls /health every 8 seconds and bounces the user back
 * to whatever URL they came from (?back=...) once the backend is up
 * again. Until then it shows a calm "we're on it" message, a Retry
 * button, and a Contact us CTA pointing at the marketing-site form.
 *
 * No auth required — the page must be reachable when nothing else is.
 */

import { useCallback, useEffect, useState, Suspense } from "react";
import { useRouter, useSearchParams } from "next/navigation";
import Image from "next/image";
import { AlertTriangle, RefreshCw, ExternalLink, Loader2 } from "lucide-react";

import noteweaveLogo from "@/noteweave-logo.png";
import { Button } from "@/components/ui/button";

const API_URL = process.env.NEXT_PUBLIC_API_URL || "http://localhost:7432";
// Auto-retry interval. Short enough that a user staring at the page
// gets back to work fast, long enough not to hammer a backend that
// might be mid-restart.
const POLL_MS = 8000;

function SystemsDownInner() {
  const router = useRouter();
  const searchParams = useSearchParams();
  // `back` is the URL we'll bounce them to once the backend is healthy
  // again. Default = /dashboard so common cases just work. We accept
  // only same-origin paths to prevent an open-redirect from a crafted
  // link (e.g. someone DMing "/systems-down?back=https://evil.com").
  const rawBack = searchParams.get("back") || "/dashboard";
  const back = rawBack.startsWith("/") && !rawBack.startsWith("//") ? rawBack : "/dashboard";

  const [checking, setChecking] = useState(false);
  const [lastError, setLastError] = useState<string | null>(null);
  const [checks, setChecks] = useState(0);

  const checkHealth = useCallback(async () => {
    setChecking(true);
    setLastError(null);
    setChecks((n) => n + 1);
    try {
      // Short timeout so a hung server doesn't keep the spinner up
      // forever. AbortController works in every browser since 2018.
      const ctrl = new AbortController();
      const t = setTimeout(() => ctrl.abort(), 4000);
      const res = await fetch(`${API_URL}/health`, { signal: ctrl.signal });
      clearTimeout(t);
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      const data = await res.json();
      if (data.status === "ok") {
        // Backend is up. Bounce them back to where they came from.
        router.push(back);
        return;
      }
      setLastError(`Status: ${data.status}`);
    } catch (e) {
      setLastError(e instanceof Error ? e.message : "Network error");
    } finally {
      setChecking(false);
    }
  }, [back, router]);

  // First check immediately on mount, then poll until success.
  useEffect(() => {
    void checkHealth();
    const handle = setInterval(() => { void checkHealth(); }, POLL_MS);
    return () => clearInterval(handle);
  }, [checkHealth]);

  return (
    <div className="flex min-h-screen items-center justify-center bg-background px-4 py-16">
      <div className="w-full max-w-[460px] space-y-6">
        <div className="flex justify-center">
          <Image
            src={noteweaveLogo}
            alt="Noteweave"
            width={96}
            height={22}
            className="h-5 w-auto opacity-80"
            priority
          />
        </div>

        <div className="rounded-2xl bg-card p-8 ring-1 ring-foreground/10 shadow-sm">
          <div className="flex items-center justify-center">
            <div className="flex h-14 w-14 items-center justify-center rounded-full bg-amber-50 ring-1 ring-amber-200">
              <AlertTriangle className="h-7 w-7 text-amber-600" />
            </div>
          </div>

          <h1 className="mt-5 text-center text-xl font-semibold text-neutral-900">
            We&apos;re currently down
          </h1>
          <p className="mt-2 text-center text-sm text-neutral-600 leading-relaxed">
            Our systems are temporarily unreachable. We&apos;re on it — try again
            in a moment, or reach out if this persists.
          </p>

          <div className="mt-6 flex flex-col gap-2">
            <Button
              onClick={() => void checkHealth()}
              disabled={checking}
              className="w-full"
            >
              {checking ? (
                <Loader2 className="mr-2 h-4 w-4 animate-spin" />
              ) : (
                <RefreshCw className="mr-2 h-4 w-4" />
              )}
              {checking ? "Checking…" : "Try again"}
            </Button>

            <a
              href="https://noteweave.io/contact-us.html#contact-form"
              target="_blank"
              rel="noopener noreferrer"
              className="inline-flex items-center justify-center gap-1.5 rounded-lg px-3 py-2 text-sm font-medium text-neutral-700 ring-1 ring-foreground/10 hover:bg-neutral-50 transition"
            >
              Contact us
              <ExternalLink className="h-3.5 w-3.5" />
            </a>
          </div>

          {/* Subtle status line: auto-poll indicator + last-error detail.
              Helps a user who's wondering if the page is still trying. */}
          <div className="mt-5 flex items-center justify-center gap-2 text-[11px] text-neutral-400">
            <span className={`inline-block h-1.5 w-1.5 rounded-full ${checking ? "bg-amber-400 animate-pulse" : "bg-neutral-300"}`} />
            <span>
              {checking
                ? "Checking systems…"
                : `Auto-retrying every ${POLL_MS / 1000}s · checks: ${checks}`}
            </span>
          </div>
          {lastError && (
            <div className="mt-2 text-center text-[11px] text-neutral-400">
              Last: {lastError}
            </div>
          )}
        </div>

        <p className="text-center text-[11px] text-neutral-400">
          Status updates at{" "}
          <a
            href="https://noteweave.io/contact-us.html"
            target="_blank"
            rel="noopener noreferrer"
            className="underline hover:text-neutral-600"
          >
            noteweave.io
          </a>
        </p>
      </div>
    </div>
  );
}

export default function SystemsDownPage() {
  return (
    <Suspense
      fallback={
        <div className="flex min-h-screen items-center justify-center">
          <Loader2 className="h-6 w-6 animate-spin text-muted-foreground" />
        </div>
      }
    >
      <SystemsDownInner />
    </Suspense>
  );
}
