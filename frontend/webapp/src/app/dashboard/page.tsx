"use client";

import { useEffect, useState, useCallback } from "react";
import { useRouter } from "next/navigation";
import Image from "next/image";
import { Loader2, LogOut } from "lucide-react";

import noteweaveLogo from "@/noteweave-logo.png";
import { useAuth } from "@/lib/auth-context";
import { Button } from "@/components/ui/button";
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
  avatar_url?: string; created_at?: string;
};

export default function DashboardPage() {
  const router = useRouter();
  const { user, token, isLoaded, isSignedIn, logout } = useAuth();

  const [profile, setProfile] = useState<Profile | null>(null);
  const [usage, setUsage] = useState<Usage | null>(null);
  const [plans, setPlans] = useState<PlanOption[]>([]);
  const [tokens, setTokens] = useState<TokenItem[]>([]);
  const [loading, setLoading] = useState(true);

  const loadData = useCallback(async (jwt: string) => {
    try {
      const p = await verifyToken(jwt);
      if (!p.organization) {
        router.push("/onboarding");
        return;
      }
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
      logout();
      router.push("/login");
    } finally {
      setLoading(false);
    }
  }, [router, logout]);

  useEffect(() => {
    if (!isLoaded) return;
    if (!isSignedIn || !token) {
      router.push("/login");
      return;
    }
    loadData(token);
  }, [isLoaded, isSignedIn, token, router, loadData]);

  function handlePlanChanged(newPlan: string, limit: number) {
    if (profile) setProfile({ ...profile, plan: newPlan, tokens_limit: limit });
    if (usage) setUsage({ ...usage, tokens_limit: limit, remaining: Math.max(0, limit - usage.tokens_used) });
  }

  function handleTokenRefresh() {
    if (token) {
      listTokens(token).then((res) => setTokens(res.tokens)).catch(() => {});
    }
  }

  if (!isLoaded || loading) {
    return (
      <div className="flex min-h-full items-center justify-center">
        <Loader2 className="h-8 w-8 animate-spin text-muted-foreground" />
      </div>
    );
  }

  if (!user || !token || !profile) return null;

  return (
    <div className="mx-auto w-full max-w-[960px] px-4 py-8">
      {/* Header */}
      <div className="flex items-center justify-between mb-8">
        <div className="flex items-center gap-3">
          <Image
            src={noteweaveLogo}
            alt="Noteweave"
            width={72}
            height={16}
            className="h-4 w-auto"
            priority
          />
          <span className="text-xs font-medium text-neutral-400 bg-neutral-100 px-2 py-0.5 rounded-full">Dashboard</span>
        </div>
        <div className="flex items-center gap-3">
          {user.avatar_url && (
            <img src={user.avatar_url} alt="" className="h-8 w-8 rounded-full" referrerPolicy="no-referrer" />
          )}
          <span className="text-sm text-neutral-500">{user.email}</span>
          <Button variant="ghost" size="sm" className="text-neutral-500 hover:text-neutral-700" onClick={() => { logout(); router.push("/"); }}>
            <LogOut className="h-4 w-4 mr-1" /> Sign out
          </Button>
        </div>
      </div>

      <Separator className="mb-8" />

      {/* Grid */}
      <div className="grid gap-8 md:grid-cols-2">
        <ProfileCard
          name={profile.name || user.name || ""}
          email={profile.email}
          organization={profile.organization}
          plan={profile.plan}
          createdAt={profile.created_at || ""}
          avatarUrl={profile.avatar_url || user.avatar_url}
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
          token={token}
          plans={plans}
          onPlanChanged={handlePlanChanged}
        />

        <TokensCard
          tokens={tokens}
          sessionToken={token}
          onRefresh={handleTokenRefresh}
        />
      </div>
    </div>
  );
}
