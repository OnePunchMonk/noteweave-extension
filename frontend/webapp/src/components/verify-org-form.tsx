"use client";

/**
 * <VerifyOrgForm /> — shared two-step form:
 *
 *   step "email" : collect a work-email address → POST /org/request-code
 *   step "code"  : collect the 6-digit code     → POST /org/verify-code
 *
 * Used both inline on /onboarding and inside the dashboard <VerifyOrgModal>.
 * Keeping the logic in one place avoids two diverging UIs of the same flow.
 *
 * On success, calls onSuccess() with the new {tokens_limit, org_email} so the
 * caller can refresh whatever state it owns (profile cache, banner visibility,
 * etc.).
 */

import { useState } from "react";
import { Loader2, CheckCircle2, Mail, ShieldCheck } from "lucide-react";

import { requestOrgCode, verifyOrgCode } from "@/lib/api";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";

type Props = {
  token: string;
  claimedOrg: string;
  onSuccess: (result: { tokens_limit: number; org_email: string | null }) => void;
  onSkip?: () => void;
  compact?: boolean;
};

export function VerifyOrgForm({ token, claimedOrg, onSuccess, onSkip, compact }: Props) {
  const [step, setStep] = useState<"email" | "code">("email");
  const [orgEmail, setOrgEmail] = useState("");
  const [maskedEmail, setMaskedEmail] = useState("");
  const [code, setCode] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);

  async function handleRequest(e: React.FormEvent) {
    e.preventDefault();
    setError(null);
    setLoading(true);
    try {
      const r = await requestOrgCode(token, orgEmail.trim(), claimedOrg || undefined);
      setMaskedEmail(r.org_email_masked);
      setStep("code");
    } catch (err) {
      // Backend returns FastAPI {detail: "..."}; api() throws the raw body text,
      // so try to JSON-parse it first.
      const msg = err instanceof Error ? err.message : "Failed to send code";
      try {
        const parsed = JSON.parse(msg);
        setError(parsed.detail || msg);
      } catch {
        setError(msg);
      }
    } finally {
      setLoading(false);
    }
  }

  async function handleVerify(e: React.FormEvent) {
    e.preventDefault();
    setError(null);
    setLoading(true);
    try {
      const r = await verifyOrgCode(token, code.trim());
      onSuccess({ tokens_limit: r.tokens_limit, org_email: r.org_email });
    } catch (err) {
      const msg = err instanceof Error ? err.message : "Verification failed";
      try {
        const parsed = JSON.parse(msg);
        setError(parsed.detail || msg);
      } catch {
        setError(msg);
      }
    } finally {
      setLoading(false);
    }
  }

  if (step === "email") {
    return (
      <form onSubmit={handleRequest} className="space-y-3">
        <div className="space-y-2">
          <Label htmlFor="org-email" className="text-sm">
            Work or school email
          </Label>
          <div className="relative">
            <Mail className="absolute left-3 top-1/2 -translate-y-1/2 h-4 w-4 text-muted-foreground" />
            <Input
              id="org-email"
              type="email"
              required
              placeholder={
                claimedOrg
                  ? `you@${claimedOrg.toLowerCase().replace(/\s+/g, "")}.com`
                  : "you@yourorg.com"
              }
              value={orgEmail}
              onChange={(e) => setOrgEmail(e.target.value)}
              className="pl-10"
              disabled={loading}
            />
          </div>
          {!compact && (
            <p className="text-xs text-neutral-500">
              We&apos;ll send a 6-digit code. Verifying unlocks the{" "}
              <span className="font-medium text-neutral-700">1M-token tier</span>.
              Personal email providers (Gmail, Yahoo, …) won&apos;t work — must be a real
              work or school email.
            </p>
          )}
        </div>

        {error && (
          <div className="rounded-md bg-red-50 px-3 py-2 text-xs text-red-700 ring-1 ring-red-200">
            {error}
          </div>
        )}

        <div className="flex items-center gap-2">
          <Button type="submit" disabled={loading || !orgEmail.trim()}>
            {loading && <Loader2 className="mr-2 h-4 w-4 animate-spin" />}
            <ShieldCheck className="mr-1.5 h-4 w-4" />
            Send code
          </Button>
          {onSkip && (
            <button
              type="button"
              onClick={onSkip}
              className="text-sm text-neutral-500 hover:text-neutral-800 underline-offset-2 hover:underline"
              disabled={loading}
            >
              Skip for now
            </button>
          )}
        </div>
      </form>
    );
  }

  // step === "code"
  return (
    <form onSubmit={handleVerify} className="space-y-3">
      <div className="space-y-2">
        <Label htmlFor="org-code" className="text-sm">
          Enter the 6-digit code
        </Label>
        <Input
          id="org-code"
          inputMode="numeric"
          pattern="\d{6}"
          maxLength={6}
          required
          value={code}
          onChange={(e) => setCode(e.target.value.replace(/\D/g, ""))}
          className="font-mono tracking-[0.4em] text-center"
          placeholder="000000"
          disabled={loading}
          autoFocus
        />
        <p className="text-xs text-neutral-500">
          Sent to <span className="font-medium text-neutral-700">{maskedEmail}</span>.
          Expires in 15 minutes.
        </p>
      </div>

      {error && (
        <div className="rounded-md bg-red-50 px-3 py-2 text-xs text-red-700 ring-1 ring-red-200">
          {error}
        </div>
      )}

      <div className="flex items-center gap-2">
        <Button type="submit" disabled={loading || code.length !== 6}>
          {loading && <Loader2 className="mr-2 h-4 w-4 animate-spin" />}
          <CheckCircle2 className="mr-1.5 h-4 w-4" />
          Verify & unlock 1M
        </Button>
        <button
          type="button"
          onClick={() => {
            setStep("email");
            setCode("");
            setError(null);
          }}
          className="text-sm text-neutral-500 hover:text-neutral-800 underline-offset-2 hover:underline"
          disabled={loading}
        >
          Use a different email
        </button>
      </div>
    </form>
  );
}
