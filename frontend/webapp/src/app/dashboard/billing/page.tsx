"use client";

import { useDashboard } from "../layout";
import { PlanCards } from "@/components/plan-cards";

export default function BillingPage() {
  const { profile } = useDashboard();

  return (
    <div className="px-8 py-6 space-y-6">
      <h1 className="text-xl font-semibold text-neutral-900">Billing & Invoices</h1>

      <PlanCards currentPlan={profile.plan} />

      <div className="rounded-xl bg-card ring-1 ring-foreground/10 p-6 text-sm text-neutral-500">
        Payment methods and invoices will appear here once paid plans launch.
      </div>
    </div>
  );
}
