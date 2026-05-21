"use client";

import { Suspense, useState, useEffect } from "react";
import { useRouter, useSearchParams } from "next/navigation";
import Link from "next/link";
import { Loader2, Mail, Lock, User } from "lucide-react";

import Image from "next/image";
import noteweaveLogo from "@/noteweave-logo.png";
import { useAuth } from "@/lib/auth-context";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Separator } from "@/components/ui/separator";

const API_URL = process.env.NEXT_PUBLIC_API_URL || "http://localhost:7432";

function safeNext(raw: string | null): string {
  if (!raw) return "";
  if (!raw.startsWith("/") || raw.startsWith("//")) return "";
  return raw;
}

function SignupPageInner() {
  const router = useRouter();
  const searchParams = useSearchParams();
  const next = safeNext(searchParams.get("next"));
  const { signup, verifyEmail, isSignedIn, isLoaded } = useAuth();

  const [step, setStep] = useState<"signup" | "verify">("signup");
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [name, setName] = useState("");
  const [code, setCode] = useState("");
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");
  const [emailSuggestion, setEmailSuggestion] = useState<string | null>(null);
  const [googleClientId, setGoogleClientId] = useState<string | null>(null);

  // Mirror the backend's TLD-typo guard so users get instant feedback before
  // hitting submit. Keep in lock-step with backend/core/email_typos.py.
  const TLD_TYPOS: Record<string, string> = {
    con: "com", cmo: "com", comm: "com", ocm: "com",
    vom: "com", xom: "com", co: "com", cm: "com",
  };
  const TYPO_PROVIDERS = new Set([
    "gmail", "yahoo", "hotmail", "outlook", "icloud",
    "live", "proton", "protonmail",
  ]);
  function localEmailSuggestion(value: string): string | null {
    const at = value.lastIndexOf("@");
    if (at < 0) return null;
    const domain = value.slice(at + 1).toLowerCase();
    const dot = domain.lastIndexOf(".");
    if (dot < 0) return null;
    const stem = domain.slice(0, dot);
    const tld = domain.slice(dot + 1);
    if (!TYPO_PROVIDERS.has(stem)) return null;
    const fixed = TLD_TYPOS[tld];
    if (!fixed || fixed === tld) return null;
    return value.slice(0, at + 1) + stem + "." + fixed;
  }

  // HTML5 email regex is permissive; this matches what type=email accepts.
  const emailLooksValid = /^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(email);
  const liveSuggestion = email ? localEmailSuggestion(email) : null;

  useEffect(() => {
    if (isLoaded && isSignedIn) router.push(next || "/dashboard");
  }, [isLoaded, isSignedIn, router, next]);

  // If redirected from login with verify=email param
  useEffect(() => {
    const verifyEmail = searchParams.get("verify");
    if (verifyEmail) {
      setEmail(verifyEmail);
      setStep("verify");
    }
  }, [searchParams]);

  // Load Google client ID
  useEffect(() => {
    fetch(`${API_URL}/auth/google/config`)
      .then((r) => r.ok ? r.json() : null)
      .then((data) => data && setGoogleClientId(data.client_id))
      .catch(() => {});
  }, []);

  // Network-class failure (TypeError / "Failed to fetch") → bounce to
  // /systems-down with the current path encoded as `back` so the page
  // can return the user once the backend recovers. Inline auth errors
  // (wrong password etc.) still surface in the form.
  function isNetworkError(e: unknown): boolean {
    if (e instanceof TypeError) return true;
    const msg = e instanceof Error ? e.message : "";
    return /failed to fetch|network/i.test(msg);
  }
  function backToHere(): string {
    const params = new URLSearchParams();
    if (next) params.set("next", next);
    const verify = searchParams.get("verify");
    if (verify) params.set("verify", verify);
    const qs = params.toString();
    return `/signup${qs ? `?${qs}` : ""}`;
  }

  async function handleSignup(e: React.FormEvent) {
    e.preventDefault();
    setError("");
    setEmailSuggestion(null);
    setLoading(true);
    try {
      await signup(email, password, name);
      setStep("verify");
    } catch (err) {
      if (isNetworkError(err)) {
        router.push(`/systems-down?back=${encodeURIComponent(backToHere())}`);
        return;
      }
      const suggestion = (err as Error & { suggestion?: string })?.suggestion;
      if (suggestion) setEmailSuggestion(suggestion);
      setError(err instanceof Error ? err.message : "Signup failed");
    } finally {
      setLoading(false);
    }
  }

  async function handleVerify(e: React.FormEvent) {
    e.preventDefault();
    setError("");
    setLoading(true);
    try {
      await verifyEmail(email, code);
      // If the user came in to accept an invite, skip /onboarding — the
      // invite-accept page is what they need to land on. Same-origin
      // guard already applied via safeNext().
      router.push(next || "/onboarding");
    } catch (err) {
      if (isNetworkError(err)) {
        router.push(`/systems-down?back=${encodeURIComponent(backToHere())}`);
        return;
      }
      setError(err instanceof Error ? err.message : "Verification failed");
    } finally {
      setLoading(false);
    }
  }

  async function handleResend() {
    setError("");
    try {
      await fetch(`${API_URL}/auth/resend-code`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ email }),
      });
      setError(""); // Clear any previous error
    } catch {
      setError("Failed to resend code");
    }
  }

  function handleGoogleSignup() {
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
    // Carry `next` through Google round-trip in the OAuth state param.
    if (next) {
      params.set("state", encodeURIComponent(next));
    }
    window.location.href = `https://accounts.google.com/o/oauth2/v2/auth?${params}`;
  }

  if (step === "verify") {
    return (
      <div className="flex min-h-full items-center justify-center px-4 py-16">
        <Card className="w-full max-w-[400px] border-neutral-200 shadow-sm">
          <CardHeader className="space-y-3 pb-4">
            <Image
              src={noteweaveLogo}
              alt="Noteweave"
              width={72}
              height={16}
              className="h-4 w-auto"
            />
            <div className="space-y-1">
              <CardTitle className="text-xl font-semibold text-neutral-900">
                Verify your email
              </CardTitle>
              <p className="text-sm text-neutral-500">
                We sent a 6-digit code to <strong className="text-neutral-700">{email}</strong>
              </p>
            </div>
          </CardHeader>
          <CardContent>
            <form onSubmit={handleVerify} className="space-y-4">
              {error && (
                <p className="text-sm text-destructive bg-destructive/10 rounded-md px-3 py-2">
                  {error}
                </p>
              )}

              <div className="space-y-2">
                <Label htmlFor="code">Verification code</Label>
                <Input
                  id="code"
                  type="text"
                  placeholder="123456"
                  value={code}
                  onChange={(e) => setCode(e.target.value)}
                  className="text-center text-lg tracking-widest"
                  maxLength={6}
                  required
                />
              </div>

              <Button type="submit" className="w-full" disabled={loading}>
                {loading && <Loader2 className="mr-2 h-4 w-4 animate-spin" />}
                Verify & Continue
              </Button>

              <button
                type="button"
                onClick={handleResend}
                className="w-full text-center text-sm text-muted-foreground hover:text-foreground"
              >
                Didn&apos;t get the code? Resend
              </button>
            </form>
          </CardContent>
        </Card>
      </div>
    );
  }

  return (
    <div className="flex min-h-full items-center justify-center px-4 py-16">
      <Card className="w-full max-w-[400px]">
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
              Create an account
            </CardTitle>
            <p className="text-sm text-neutral-500">
              Sign up to start using Noteweave
            </p>
          </div>
        </CardHeader>
        <CardContent className="space-y-4">
          {googleClientId && (
            <>
              <Button
                variant="outline"
                className="w-full"
                onClick={handleGoogleSignup}
                type="button"
              >
                <svg className="mr-2 h-4 w-4" viewBox="0 0 24 24">
                  <path d="M22.56 12.25c0-.78-.07-1.53-.2-2.25H12v4.26h5.92a5.06 5.06 0 0 1-2.2 3.32v2.77h3.57c2.08-1.92 3.28-4.74 3.28-8.1z" fill="#4285F4" />
                  <path d="M12 23c2.97 0 5.46-.98 7.28-2.66l-3.57-2.77c-.98.66-2.23 1.06-3.71 1.06-2.86 0-5.29-1.93-6.16-4.53H2.18v2.84C3.99 20.53 7.7 23 12 23z" fill="#34A853" />
                  <path d="M5.84 14.09c-.22-.66-.35-1.36-.35-2.09s.13-1.43.35-2.09V7.07H2.18C1.43 8.55 1 10.22 1 12s.43 3.45 1.18 4.93l2.85-2.22.81-.62z" fill="#FBBC05" />
                  <path d="M12 5.38c1.62 0 3.06.56 4.21 1.64l3.15-3.15C17.45 2.09 14.97 1 12 1 7.7 1 3.99 3.47 2.18 7.07l3.66 2.84c.87-2.6 3.3-4.53 6.16-4.53z" fill="#EA4335" />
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

          <form onSubmit={handleSignup} className="space-y-4">
            {error && (
              <p className="text-sm text-destructive bg-destructive/10 rounded-md px-3 py-2">
                {error}
              </p>
            )}

            <div className="space-y-2">
              <Label htmlFor="name">Name</Label>
              <div className="relative">
                <User className="absolute left-3 top-1/2 -translate-y-1/2 h-4 w-4 text-muted-foreground" />
                <Input
                  id="name"
                  type="text"
                  placeholder="Your name"
                  value={name}
                  onChange={(e) => setName(e.target.value)}
                  className="pl-10"
                />
              </div>
            </div>

            <div className="space-y-2">
              <Label htmlFor="email">Email</Label>
              <div className="relative">
                <Mail className="absolute left-3 top-1/2 -translate-y-1/2 h-4 w-4 text-muted-foreground" />
                <Input
                  id="email"
                  type="email"
                  placeholder="you@example.com"
                  value={email}
                  onChange={(e) => {
                    setEmail(e.target.value);
                    setEmailSuggestion(null);
                  }}
                  className={`pl-10 ${
                    email && !emailLooksValid
                      ? "border-destructive focus-visible:ring-destructive"
                      : email && emailLooksValid && !liveSuggestion
                      ? "border-green-500/60"
                      : ""
                  }`}
                  required
                  aria-invalid={!!email && !emailLooksValid}
                />
              </div>
              {email && !emailLooksValid && (
                <p className="text-xs text-destructive">
                  Enter a valid email like name@example.com.
                </p>
              )}
              {(liveSuggestion || emailSuggestion) && (
                <p className="text-xs text-amber-600 dark:text-amber-400">
                  Did you mean{" "}
                  <button
                    type="button"
                    className="underline font-medium"
                    onClick={() => {
                      const s = (liveSuggestion || emailSuggestion)!;
                      setEmail(s);
                      setEmailSuggestion(null);
                    }}
                  >
                    {liveSuggestion || emailSuggestion}
                  </button>
                  ?
                </p>
              )}
              {email && emailLooksValid && !liveSuggestion && !emailSuggestion && (
                <p className="text-xs text-green-600 dark:text-green-400">
                  Looks good.
                </p>
              )}
            </div>

            <div className="space-y-2">
              <Label htmlFor="password">Password</Label>
              <div className="relative">
                <Lock className="absolute left-3 top-1/2 -translate-y-1/2 h-4 w-4 text-muted-foreground" />
                <Input
                  id="password"
                  type="password"
                  placeholder="Min 8 characters"
                  value={password}
                  onChange={(e) => setPassword(e.target.value)}
                  className="pl-10"
                  minLength={8}
                  required
                />
              </div>
            </div>

            <Button type="submit" className="w-full" disabled={loading}>
              {loading && <Loader2 className="mr-2 h-4 w-4 animate-spin" />}
              Create account
            </Button>
          </form>

          <p className="text-center text-sm text-muted-foreground">
            Already have an account?{" "}
            <Link href="/login" className="text-primary hover:underline">
              Sign in
            </Link>
          </p>
        </CardContent>
      </Card>
    </div>
  );
}

export default function SignupPage() {
  return (
    <Suspense fallback={<div className="flex min-h-full items-center justify-center"><Loader2 className="h-8 w-8 animate-spin text-muted-foreground" /></div>}>
      <SignupPageInner />
    </Suspense>
  );
}
