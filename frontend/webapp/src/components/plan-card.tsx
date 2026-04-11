"use client";

import { useState } from "react";
import { CreditCard, Loader2, Check } from "lucide-react";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Button } from "@/components/ui/button";
import { changePlan } from "@/lib/api";

type PlanOption = { name: string; tokens_limit: number; price: string };

type Props = {
  currentPlan: string;
  token: string;
  plans: PlanOption[];
  onPlanChanged: (plan: string, limit: number) => void;
};

function formatLimit(n: number) {
  if (n >= 1_000_000) return `${n / 1_000_000}M`;
  if (n >= 1_000) return `${n / 1_000}K`;
  return n.toString();
}

export function PlanCard({ currentPlan, token, plans, onPlanChanged }: Props) {
  const [selected, setSelected] = useState(currentPlan);
  const [loading, setLoading] = useState(false);

  async function handleChange() {
    if (selected === currentPlan) return;
    setLoading(true);
    try {
      const res = await changePlan(token, selected);
      onPlanChanged(res.plan, res.tokens_limit);
    } catch {
      // ignore
    } finally {
      setLoading(false);
    }
  }

  return (
    <Card>
      <CardHeader className="pb-4">
        <div className="flex items-center gap-2">
          <CreditCard className="h-4 w-4 text-muted-foreground" />
          <CardTitle className="text-lg font-semibold">Plan</CardTitle>
        </div>
      </CardHeader>
      <CardContent className="space-y-4">
        <div className="space-y-2">
          {plans.map((p) => (
            <button
              key={p.name}
              onClick={() => setSelected(p.name)}
              className={`w-full flex items-center justify-between rounded-lg border px-4 py-3 text-left transition-colors ${
                selected === p.name
                  ? "border-primary/30 bg-primary/5"
                  : "border-neutral-200 hover:bg-neutral-50"
              }`}
            >
              <div>
                <span className="text-sm font-medium capitalize">{p.name}</span>
                <span className="ml-2 text-xs text-muted-foreground">
                  {formatLimit(p.tokens_limit)} tokens
                </span>
              </div>
              <div className="flex items-center gap-2">
                <span className="text-sm text-muted-foreground">{p.price}</span>
                {currentPlan === p.name && (
                  <Check className="h-4 w-4 text-primary" />
                )}
              </div>
            </button>
          ))}
        </div>

        {selected !== currentPlan && (
          <Button onClick={handleChange} className="w-full" disabled={loading}>
            {loading && <Loader2 className="mr-2 h-4 w-4 animate-spin" />}
            Switch to {selected}
          </Button>
        )}
      </CardContent>
    </Card>
  );
}
