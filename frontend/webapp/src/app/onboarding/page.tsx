"use client";

import { useState } from "react";
import { useRouter } from "next/navigation";
import { Loader2, Building2, CheckCircle2 } from "lucide-react";

import Image from "next/image";
import noteweaveLogo from "@/noteweave-logo.png";
import { useAuth } from "@/lib/auth-context";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { VerifyOrgForm } from "@/components/verify-org-form";

const API_URL = process.env.NEXT_PUBLIC_API_URL || "http://localhost:7432";

/**
 * Onboarding flow (post-signup, before /download).
 *
 *   1. Ask org name → save to /users/me { organization }
 *   2. Inline expand the org-verification form. User can either:
 *        - send a code to a work email → verify → 1M tokens unlocked
 *        - skip → keeps 100k tokens, banner stays on dashboard
 *
 * Either branch advances to /download.
 *
 * Why one page (not two routes): keeps URL stable across the flow so the
 * "back" button doesn't bounce them to an empty org field after they typed it.
 */
export default function OnboardingPage() {
  const router = useRouter();
  const { token, isLoaded } = useAuth();
  const [organization, setOrganization] = useState("");
  const [savedOrg, setSavedOrg] = useState<string | null>(null);
  const [savingOrg, setSavingOrg] = useState(false);
  const [verifiedLimit, setVerifiedLimit] = useState<number | null>(null);

  async function handleSaveOrg(e: React.FormEvent<HTMLFormElement>) {
    e.preventDefault();
    const trimmed = organization.trim();
    if (!trimmed) return;

    setSavingOrg(true);
    try {
      if (token) {
        await fetch(`${API_URL}/users/me`, {
          method: "PUT",
          headers: {
            Authorization: `Bearer ${token}`,
            "Content-Type": "application/json",
          },
          body: JSON.stringify({ organization: trimmed }),
        });
      }
      setSavedOrg(trimmed);
    } finally {
      setSavingOrg(false);
    }
  }

  if (!isLoaded) {
    return (
      <div className="flex min-h-full items-center justify-center">
        <Loader2 className="h-8 w-8 animate-spin text-muted-foreground" />
      </div>
    );
  }

  // Post-verification success view → auto-advance.
  if (verifiedLimit !== null) {
    return (
      <div className="flex min-h-full items-center justify-center px-4 py-16">
        <Card className="w-full max-w-[400px] border-neutral-200 shadow-sm">
          <CardContent className="pt-8 pb-6 text-center space-y-4">
            <div className="mx-auto flex h-12 w-12 items-center justify-center rounded-full bg-emerald-50 ring-1 ring-emerald-200">
              <CheckCircle2 className="h-6 w-6 text-emerald-600" />
            </div>
            <div className="space-y-1">
              <div className="text-lg font-semibold text-neutral-900">
                Org verified
              </div>
              <p className="text-sm text-neutral-500">
                Your token limit is now{" "}
                <span className="font-medium text-neutral-700">
                  {verifiedLimit.toLocaleString()}
                </span>
                .
              </p>
            </div>
            <Button className="w-full" onClick={() => router.push("/download")}>
              Continue to Dashboard
            </Button>
          </CardContent>
        </Card>
      </div>
    );
  }

  return (
    <div className="flex min-h-full items-center justify-center px-4 py-16">
      <Card className="w-full max-w-[440px] border-neutral-200 shadow-sm">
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
              {savedOrg ? "Verify your organization" : "Welcome!"}
            </CardTitle>
            <p className="text-sm text-neutral-500">
              {savedOrg
                ? `Confirm you belong to ${savedOrg} to unlock 1M tokens (default is 100k).`
                : "One more thing — tell us about your organization"}
            </p>
          </div>
        </CardHeader>
        <CardContent>
          {!savedOrg ? (
            <form onSubmit={handleSaveOrg} className="space-y-4">
              <div className="space-y-2">
                <Label htmlFor="organization">Company / School / Lab</Label>
                <div className="relative">
                  <Building2 className="absolute left-3 top-1/2 -translate-y-1/2 h-4 w-4 text-muted-foreground" />
                  <Input
                    id="organization"
                    placeholder="e.g. MIT, Google Research, Stanford NLP"
                    value={organization}
                    onChange={(e) => setOrganization(e.target.value)}
                    className="pl-10"
                  />
                </div>
              </div>

              <Button
                type="submit"
                className="w-full"
                disabled={savingOrg || !organization.trim()}
              >
                {savingOrg && <Loader2 className="mr-2 h-4 w-4 animate-spin" />}
                Continue
              </Button>
            </form>
          ) : token ? (
            <VerifyOrgForm
              token={token}
              claimedOrg={savedOrg}
              onSuccess={(r) => setVerifiedLimit(r.tokens_limit)}
              onSkip={() => router.push("/download")}
            />
          ) : null}
        </CardContent>
      </Card>
    </div>
  );
}
