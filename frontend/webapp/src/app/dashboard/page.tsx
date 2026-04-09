"use client";

import { useEffect, useState, useCallback } from "react";
import { useRouter } from "next/navigation";
import { useUser, useAuth, UserButton } from "@clerk/nextjs";
import { Loader2 } from "lucide-react";

import { Separator } from "@/components/ui/separator";
import { ProfileCard } from "@/components/profile-card";
import { UsageCard } from "@/components/usage-card";
import { PlanCard } from "@/components/plan-card";
import { TokensCard } from "@/components/tokens-card";
import { verifyToken, getUsage, getPlanOptions, listTokens } from "@/lib/api";

type Usage = {
  tokens_used: number; tokens_limit: number; remaining: number;
  breakdown: { agent: string; model: string; input_tokens: number; output_tokens: number; calls: number }[];
};
type PlanOption = { name: string; tokens_limit: number; price: string };
type TokenItem = { id: string; name: string; created_at: string; last_used_at: string | null };
type Profile = {
  user_id: string; email: string; name: string; organization: string;
  plan: string; email_verified: boolean; tokens_used: number; tokens_limit: number;
};

export default function DashboardPage() {
  const router = useRouter();
  const { user, isLoaded: userLoaded } = useUser();
  const { getToken, isSignedIn } = useAuth();

  const [clerkJwt, setClerkJwt] = useState<string | null>(null);
  const [profile, setProfile] = useState<Profile | null>(null);
  const [usage, setUsage] = useState<Usage | null>(null);
  const [plans, setPlans] = useState<PlanOption[]>([]);
  const [tokens, setTokens] = useState<TokenItem[]>([]);
  const [loading, setLoading] = useState(true);

  const loadData = useCallback(async (jwt: string) => {
    try {
      // Verify token with backend — this also syncs user to Supabase
      const p = await verifyToken(jwt);
      setProfile(p as unknown as Profile);

      const [u, pl, tk] = await Promise.all([
        getUsage(jwt),
        getPlanOptions(jwt),
        listTokens(jwt),
      ]);
      setUsage(u);
      setPlans(pl.plans);
      setTokens(tk.tokens);
    } catch {
      // Token invalid — Clerk session may have expired
      router.push("/login");
    } finally {
      setLoading(false);
    }
  }, [router]);

  useEffect(() => {
    if (!userLoaded) return;
    if (!isSignedIn) {
      router.push("/login");
      return;
    }

    // Get Clerk session JWT and use it for backend calls
    getToken().then((jwt) => {
      if (jwt) {
        setClerkJwt(jwt);
        loadData(jwt);
      } else {
        setLoading(false);
      }
    });
  }, [userLoaded, isSignedIn, router, getToken, loadData]);

  function handlePlanChanged(newPlan: string, limit: number) {
    if (profile) setProfile({ ...profile, plan: newPlan, tokens_limit: limit });
    if (usage) setUsage({ ...usage, tokens_limit: limit, remaining: Math.max(0, limit - usage.tokens_used) });
  }

  function handleTokenRefresh() {
    if (clerkJwt) {
      listTokens(clerkJwt).then((res) => setTokens(res.tokens)).catch(() => {});
    }
  }

  if (!userLoaded || loading) {
    return (
      <div className="flex min-h-full items-center justify-center">
        <Loader2 className="h-8 w-8 animate-spin text-muted-foreground" />
      </div>
    );
  }

  if (!user || !clerkJwt || !profile) return null;

  return (
    <div className="mx-auto w-full max-w-[960px] px-4 py-8">
      {/* Header */}
      <div className="flex items-center justify-between mb-8">
        <div>
          <h1 className="text-2xl font-bold tracking-tight">NoteWeave</h1>
          <p className="text-sm text-muted-foreground">Dashboard</p>
        </div>
        <UserButton />
      </div>

      <Separator className="mb-8" />

      {/* Grid */}
      <div className="grid gap-8 md:grid-cols-2">
        <ProfileCard
          name={profile.name || user.fullName || ""}
          email={profile.email}
          organization={profile.organization}
          plan={profile.plan}
          createdAt={user.createdAt?.toISOString() || ""}
        />

        {usage && (
          <UsageCard
            tokensUsed={usage.tokens_used}
            tokensLimit={usage.tokens_limit}
            breakdown={usage.breakdown}
          />
        )}

        <PlanCard
          currentPlan={profile.plan}
          token={clerkJwt}
          plans={plans}
          onPlanChanged={handlePlanChanged}
        />

        <TokensCard
          tokens={tokens}
          sessionToken={clerkJwt}
          onRefresh={handleTokenRefresh}
        />
      </div>
    </div>
  );
}
