"use client";

import { Suspense, useEffect, useState } from "react";
import { useRouter, useSearchParams } from "next/navigation";
import { Loader2 } from "lucide-react";
import { useAuth } from "@/lib/auth-context";

/** Same guard as login: only allow same-origin relative paths. */
function safeNext(raw: string | null): string {
  if (!raw) return "";
  let decoded = raw;
  try { decoded = decodeURIComponent(raw); } catch { /* leave as-is */ }
  if (!decoded.startsWith("/") || decoded.startsWith("//")) return "";
  return decoded;
}

function GoogleCallbackInner() {
  const router = useRouter();
  const searchParams = useSearchParams();
  const { loginWithGoogle } = useAuth();
  const [error, setError] = useState("");

  useEffect(() => {
    const code = searchParams.get("code");
    if (!code) {
      setError("No authorization code received from Google");
      return;
    }
    // `state` was set on /login as the next URL the user wants to land
    // on (e.g. /accept-invite?token=...). Falls back to /dashboard or
    // /onboarding for fresh users.
    const stateNext = safeNext(searchParams.get("state"));

    const redirectUri = `${window.location.origin}/auth/google/callback`;
    loginWithGoogle(code, redirectUri)
      .then((result) => {
        const dest = stateNext
          ? stateNext
          : result?.needs_onboarding
            ? "/onboarding"
            : "/dashboard";
        router.push(dest);
      })
      .catch((err) => setError(err instanceof Error ? err.message : "Google login failed"));
  }, [searchParams, loginWithGoogle, router]);

  if (error) {
    return (
      <div className="flex min-h-full items-center justify-center px-4">
        <div className="text-center space-y-4">
          <p className="text-destructive">{error}</p>
          <a href="/login" className="text-primary hover:underline">
            Back to login
          </a>
        </div>
      </div>
    );
  }

  return (
    <div className="flex min-h-full items-center justify-center">
      <div className="text-center space-y-4">
        <Loader2 className="h-8 w-8 animate-spin text-muted-foreground mx-auto" />
        <p className="text-sm text-muted-foreground">Signing in with Google...</p>
      </div>
    </div>
  );
}

export default function GoogleCallbackPage() {
  return (
    <Suspense
      fallback={
        <div className="flex min-h-full items-center justify-center">
          <Loader2 className="h-8 w-8 animate-spin text-muted-foreground" />
        </div>
      }
    >
      <GoogleCallbackInner />
    </Suspense>
  );
}
