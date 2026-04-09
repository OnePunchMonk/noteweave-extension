"use client";

import { useState } from "react";
import { useRouter } from "next/navigation";
import { useUser, useAuth } from "@clerk/nextjs";
import { Loader2, Building2 } from "lucide-react";

import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";

export default function OnboardingPage() {
  const router = useRouter();
  const { user, isLoaded } = useUser();
  const { getToken } = useAuth();
  const [organization, setOrganization] = useState("");
  const [loading, setLoading] = useState(false);

  async function handleSubmit(e: React.FormEvent<HTMLFormElement>) {
    e.preventDefault();
    setLoading(true);

    try {
      // Save org to Clerk user metadata
      await user?.update({
        publicMetadata: { organization },
      });

      // Also sync to backend/Supabase
      const jwt = await getToken();
      if (jwt) {
        const API = process.env.NEXT_PUBLIC_API_URL || "http://localhost:7432";
        // Verify token triggers user sync, then update org separately
        // Verify token syncs user to Supabase, then update profile
        await fetch(`${API}/auth/verify-token`, {
          method: "POST",
          headers: { "Authorization": `Bearer ${jwt}` },
        });
        await fetch(`${API}/users/me`, {
          method: "PUT",
          headers: {
            "Authorization": `Bearer ${jwt}`,
            "Content-Type": "application/json",
          },
          body: JSON.stringify({ organization }),
        });
      }

      router.push("/dashboard");
    } catch {
      router.push("/dashboard");
    } finally {
      setLoading(false);
    }
  }

  function handleSkip() {
    router.push("/dashboard");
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
      <Card className="w-full max-w-[400px]">
        <CardHeader className="space-y-1 pb-4">
          <CardTitle className="text-2xl font-bold tracking-tight">
            Welcome to NoteWeave
          </CardTitle>
          <p className="text-sm text-muted-foreground">
            One more thing — tell us about your organization
          </p>
        </CardHeader>
        <CardContent>
          <form onSubmit={handleSubmit} className="space-y-4">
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

            <Button type="submit" className="w-full" disabled={loading}>
              {loading && <Loader2 className="mr-2 h-4 w-4 animate-spin" />}
              Continue to Dashboard
            </Button>

            <button
              type="button"
              onClick={handleSkip}
              className="w-full text-center text-sm text-muted-foreground hover:text-foreground"
            >
              Skip for now
            </button>
          </form>
        </CardContent>
      </Card>
    </div>
  );
}
