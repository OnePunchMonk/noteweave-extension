"use client";

import { useState } from "react";
import { useRouter } from "next/navigation";
import { Loader2, Building2 } from "lucide-react";

import Image from "next/image";
import noteweaveLogo from "@/noteweave-logo.png";
import { useAuth } from "@/lib/auth-context";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";

const API_URL = process.env.NEXT_PUBLIC_API_URL || "http://localhost:7432";

/**
 * Onboarding flow (post-signup, before /download).
 *
 *   1. Ask org name → save to /users/me { organization }
 *   2. Route to /download.
 *
 * Org verification + team-domain probe were removed on 2026-05-19 — the
 * verify-by-work-email path was being abused to auto-bump tier limits, so
 * we route all new users straight to /download with the default 100k cap
 * and grant elevated limits manually via DB.
 */
export default function OnboardingPage() {
  const router = useRouter();
  const { token, isLoaded } = useAuth();
  const [organization, setOrganization] = useState("");
  const [savingOrg, setSavingOrg] = useState(false);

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
      // Org-verification flow disabled (2026-05-19). Previously this set
      // `savedOrg` to expand the inline VerifyOrgForm, which let any
      // .edu/.ac.in/work-email address auto-bump the tier limit to 1M
      // tokens — abusable, and we ate the cost. Now we just save the
      // claimed org name (still useful for org-display in dashboard) and
      // route straight to /download. New users keep the 100k default
      // until manually upgraded.
      router.push("/download");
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
              Welcome!
            </CardTitle>
            <p className="text-sm text-neutral-500">
              One more thing — tell us about your organization
            </p>
          </div>
        </CardHeader>
        <CardContent>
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
        </CardContent>
      </Card>
    </div>
  );
}
