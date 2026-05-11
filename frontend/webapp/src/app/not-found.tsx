"use client";

import { useEffect, useMemo, useState } from "react";
import Link from "next/link";
import { usePathname, useRouter } from "next/navigation";
import Image from "next/image";

import noteweaveLogo from "@/noteweave-logo.png";
import { Button } from "@/components/ui/button";

const KNOWN_ROUTES: { path: string; label: string }[] = [
  { path: "/", label: "Home" },
  { path: "/login", label: "Log in" },
  { path: "/signup", label: "Sign up" },
  { path: "/onboarding", label: "Onboarding" },
  { path: "/download", label: "Download extension" },
  { path: "/dashboard", label: "Dashboard" },
  { path: "/dashboard/tokens", label: "Tokens" },
  { path: "/dashboard/usage", label: "Usage" },
  { path: "/dashboard/billing", label: "Billing" },
  { path: "/dashboard/settings", label: "Settings" },
];

function levenshtein(a: string, b: string): number {
  if (a === b) return 0;
  if (!a.length) return b.length;
  if (!b.length) return a.length;
  const prev = new Array(b.length + 1).fill(0).map((_, i) => i);
  for (let i = 1; i <= a.length; i++) {
    let curr = i;
    for (let j = 1; j <= b.length; j++) {
      const cost = a[i - 1] === b[j - 1] ? 0 : 1;
      const next = Math.min(curr + 1, prev[j] + 1, prev[j - 1] + cost);
      prev[j - 1] = curr;
      curr = next;
    }
    prev[b.length] = curr;
  }
  return prev[b.length];
}

function rankSuggestions(pathname: string) {
  const target = pathname.toLowerCase().replace(/\/+$/, "") || "/";
  return KNOWN_ROUTES
    .map((r) => {
      const distance = levenshtein(target, r.path);
      const lastSeg = target.split("/").pop() || "";
      const routeLastSeg = r.path.split("/").pop() || "";
      const segDistance = levenshtein(lastSeg, routeLastSeg);
      return { ...r, distance, segDistance };
    })
    .sort((a, b) => Math.min(a.distance, a.segDistance) - Math.min(b.distance, b.segDistance));
}

const AUTO_REDIRECT_THRESHOLD = 2;

export default function NotFound() {
  const pathname = usePathname() || "";
  const router = useRouter();
  const [redirecting, setRedirecting] = useState(false);

  const ranked = useMemo(() => rankSuggestions(pathname), [pathname]);
  const best = ranked[0];
  const others = ranked.slice(1, 5);

  const shouldAutoRedirect =
    best && Math.min(best.distance, best.segDistance) <= AUTO_REDIRECT_THRESHOLD;

  useEffect(() => {
    if (!shouldAutoRedirect) return;
    setRedirecting(true);
    const t = setTimeout(() => router.replace(best.path), 1500);
    return () => clearTimeout(t);
  }, [shouldAutoRedirect, best, router]);

  return (
    <div className="min-h-screen flex items-center justify-center bg-background px-4 py-16">
      <div className="w-full max-w-md text-center">
        <Image
          src={noteweaveLogo}
          alt="Noteweave"
          width={48}
          height={48}
          className="mx-auto mb-6 rounded"
        />
        <div className="text-5xl font-semibold tracking-tight text-neutral-900">404</div>
        <h1 className="mt-3 text-lg font-medium text-neutral-900">Page not found</h1>
        <p className="mt-2 text-sm text-neutral-500 break-all">
          <code className="rounded bg-muted px-1.5 py-0.5 text-xs">{pathname}</code> doesn&apos;t exist.
        </p>

        {shouldAutoRedirect ? (
          <p className="mt-6 text-sm text-neutral-700">
            Redirecting you to{" "}
            <Link href={best.path} className="font-medium text-primary underline">
              {best.path}
            </Link>
            {redirecting ? "…" : ""}
          </p>
        ) : (
          <div className="mt-6 text-left">
            <div className="text-xs uppercase tracking-wide text-neutral-500 mb-2">
              Did you mean?
            </div>
            <ul className="space-y-1">
              {[best, ...others].filter(Boolean).map((r) => (
                <li key={r.path}>
                  <Link
                    href={r.path}
                    className="block rounded-md px-3 py-2 text-sm hover:bg-muted transition-colors"
                  >
                    <span className="font-medium text-neutral-900">{r.label}</span>{" "}
                    <span className="text-neutral-500">{r.path}</span>
                  </Link>
                </li>
              ))}
            </ul>
          </div>
        )}

        <div className="mt-8 flex items-center justify-center gap-3">
          <Button variant="outline" size="sm" render={<Link href="/" />}>
            Home
          </Button>
          <Button size="sm" render={<Link href="/dashboard" />}>
            Dashboard
          </Button>
        </div>
      </div>
    </div>
  );
}
