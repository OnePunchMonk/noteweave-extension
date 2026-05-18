"use client";

import { useState, useEffect, Suspense } from "react";
import { useRouter, useSearchParams } from "next/navigation";
import Link from "next/link";
import { Loader2, Mail, Lock } from "lucide-react";

import Image from "next/image";
import noteweaveLogo from "@/noteweave-logo.png";
import { useAuth } from "@/lib/auth-context";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Separator } from "@/components/ui/separator";

const API_URL = process.env.NEXT_PUBLIC_API_URL || "http://localhost:7432";

/**
 * Restrict post-login redirects to same-origin paths to prevent open-redirect.
 * A valid `next` is one that starts with "/" and isn't a protocol-relative URL.
 */
function safeNext(raw: string | null): string {
  if (!raw) return "/dashboard";
  if (!raw.startsWith("/") || raw.startsWith("//")) return "/dashboard";
  return raw;
}

function LoginInner() {
  const router = useRouter();
  const searchParams = useSearchParams();
  const next = safeNext(searchParams.get("next"));
  const { login, loginWithGoogle, isSignedIn, isLoaded } = useAuth();

  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");
  const [needsVerification, setNeedsVerification] = useState(false);
  const [googleClientId, setGoogleClientId] = useState<string | null>(null);

  useEffect(() => {
    if (isLoaded && isSignedIn) router.push(next);
  }, [isLoaded, isSignedIn, router, next]);

  // Load Google client ID
  useEffect(() => {
    console.log("[google-config] fetching from", `${API_URL}/auth/google/config`);
    fetch(`${API_URL}/auth/google/config`)
      .then((r) => {
        console.log("[google-config] response", r.status, r.ok);
        return r.ok ? r.json() : null;
      })
      .then((data) => {
        console.log("[google-config] body", data);
        if (data) setGoogleClientId(data.client_id);
      })
      .catch((err) => {
        console.error("[google-config] error", err);
      });
  }, []);

  async function handleSubmit(e: React.FormEvent) {
    e.preventDefault();
    setError("");
    setLoading(true);
    try {
      const result = await login(email, password);
      if (result.needsVerification) {
        setNeedsVerification(true);
        // Preserve `next` so the user lands on the accept-invite page
        // (or wherever) after they finish verification.
        const params = new URLSearchParams({ verify: email });
        if (next !== "/dashboard") params.set("next", next);
        router.push(`/signup?${params.toString()}`);
      } else {
        router.push(next);
      }
    } catch (err) {
      // Network-class failures (backend down, CORS preflight rejected,
      // DNS error) surface as TypeError or `Failed to fetch` — bounce
      // the user to /systems-down so they see a calm fallback instead
      // of a cryptic inline error. Auth errors (401, 403) still render
      // inline below the form.
      const msg = err instanceof Error ? err.message : "Login failed";
      if (err instanceof TypeError || /failed to fetch|network/i.test(msg)) {
        const back = `/login${next !== "/dashboard" ? `?next=${encodeURIComponent(next)}` : ""}`;
        router.push(`/systems-down?back=${encodeURIComponent(back)}`);
        return;
      }
      setError(msg);
    } finally {
      setLoading(false);
    }
  }

  function handleGoogleLogin() {
    if (!googleClientId) return;
    const redirectUri = `${window.location.origin}/auth/google/callback`;
    const params = new URLSearchParams({
      client_id: googleClientId,
      redirect_uri: redirectUri,
      response_type: "code",
      scope: "openid email profile",
      access_type: "offline",
      prompt: "consent",
    });
    // Pass `next` via OAuth `state` so it survives the round-trip to
    // Google and back. Google echoes `state` to our callback URL.
    if (next !== "/dashboard") {
      params.set("state", encodeURIComponent(next));
    }
    window.location.href = `https://accounts.google.com/o/oauth2/v2/auth?${params}`;
  }

  return (
    <div className="flex min-h-full items-center justify-center px-4 py-16">
      <Card className="w-full max-w-[400px] border-neutral-200 shadow-sm">
        <CardHeader className="space-y-3 pb-4">
          <div>
            <Image
              src={noteweaveLogo}
              alt="Noteweave"
              width={72}
              height={16}
              className="h-4 w-auto"
              priority
            />
          </div>
          <div className="space-y-1">
            <CardTitle className="text-xl font-semibold text-neutral-900">
              Sign in
            </CardTitle>
            <p className="text-sm text-neutral-500">
              Enter your email and password
            </p>
          </div>
        </CardHeader>
        <CardContent className="space-y-4">
          {googleClientId && (
            <>
              <Button
                variant="outline"
                className="w-full"
                onClick={handleGoogleLogin}
                type="button"
              >
                <svg className="mr-2 h-4 w-4" viewBox="0 0 24 24">
                  <path
                    d="M22.56 12.25c0-.78-.07-1.53-.2-2.25H12v4.26h5.92a5.06 5.06 0 0 1-2.2 3.32v2.77h3.57c2.08-1.92 3.28-4.74 3.28-8.1z"
                    fill="#4285F4"
                  />
                  <path
                    d="M12 23c2.97 0 5.46-.98 7.28-2.66l-3.57-2.77c-.98.66-2.23 1.06-3.71 1.06-2.86 0-5.29-1.93-6.16-4.53H2.18v2.84C3.99 20.53 7.7 23 12 23z"
                    fill="#34A853"
                  />
                  <path
                    d="M5.84 14.09c-.22-.66-.35-1.36-.35-2.09s.13-1.43.35-2.09V7.07H2.18C1.43 8.55 1 10.22 1 12s.43 3.45 1.18 4.93l2.85-2.22.81-.62z"
                    fill="#FBBC05"
                  />
                  <path
                    d="M12 5.38c1.62 0 3.06.56 4.21 1.64l3.15-3.15C17.45 2.09 14.97 1 12 1 7.7 1 3.99 3.47 2.18 7.07l3.66 2.84c.87-2.6 3.3-4.53 6.16-4.53z"
                    fill="#EA4335"
                  />
                </svg>
                Continue with Google
              </Button>

              <div className="relative">
                <Separator />
                <span className="absolute left-1/2 top-1/2 -translate-x-1/2 -translate-y-1/2 bg-card px-2 text-xs text-muted-foreground">
                  or
                </span>
              </div>
            </>
          )}

          <form onSubmit={handleSubmit} className="space-y-4">
            {error && (
              <p className="text-sm text-destructive bg-destructive/10 rounded-md px-3 py-2">
                {error}
              </p>
            )}

            <div className="space-y-2">
              <Label htmlFor="email">Email</Label>
              <div className="relative">
                <Mail className="absolute left-3 top-1/2 -translate-y-1/2 h-4 w-4 text-muted-foreground" />
                <Input
                  id="email"
                  type="email"
                  placeholder="you@example.com"
                  value={email}
                  onChange={(e) => setEmail(e.target.value)}
                  className="pl-10"
                  required
                />
              </div>
            </div>

            <div className="space-y-2">
              <Label htmlFor="password">Password</Label>
              <div className="relative">
                <Lock className="absolute left-3 top-1/2 -translate-y-1/2 h-4 w-4 text-muted-foreground" />
                <Input
                  id="password"
                  type="password"
                  placeholder="Enter your password"
                  value={password}
                  onChange={(e) => setPassword(e.target.value)}
                  className="pl-10"
                  required
                />
              </div>
            </div>

            <Button type="submit" className="w-full" disabled={loading}>
              {loading && <Loader2 className="mr-2 h-4 w-4 animate-spin" />}
              Sign in
            </Button>
          </form>

          <p className="text-center text-sm text-muted-foreground">
            Don&apos;t have an account?{" "}
            <Link
              href={next !== "/dashboard" ? `/signup?next=${encodeURIComponent(next)}` : "/signup"}
              className="text-primary hover:underline"
            >
              Sign up
            </Link>
          </p>
        </CardContent>
      </Card>
    </div>
  );
}

export default function LoginPage() {
  return (
    <Suspense
      fallback={
        <div className="flex min-h-full items-center justify-center">
          <Loader2 className="h-8 w-8 animate-spin text-muted-foreground" />
        </div>
      }
    >
      <LoginInner />
    </Suspense>
  );
}
