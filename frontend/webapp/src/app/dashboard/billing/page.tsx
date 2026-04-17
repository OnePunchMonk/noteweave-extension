"use client";

import { useDashboard } from "../layout";
import { Button } from "@/components/ui/button";
import { PlanCards } from "@/components/plan-cards";

const INVOICES = [
  { date: "Apr 1, 2026", description: "Free plan", amount: "$0.00" },
  { date: "Apr 1, 2026", description: "Free plan", amount: "$0.00" },
];

export default function BillingPage() {
  const { profile } = useDashboard();

  return (
    <div className="px-8 py-6 space-y-6">
      <h1 className="text-xl font-semibold text-neutral-900">Billing & Invoices</h1>

      {/* Plans */}
      <PlanCards currentPlan={profile.plan} variant="billing" />

      {/* Payment method */}
      <div className="space-y-2">
        <div className="text-sm text-neutral-500">Payment method</div>
        <div className="flex items-center justify-between rounded-xl bg-card ring-1 ring-foreground/10 p-4">
          <div className="flex items-center gap-3">
            <div className="flex h-8 w-12 items-center justify-center rounded-md bg-[#1A1F71] text-[10px] font-bold italic text-white tracking-wider">
              VISA
            </div>
            <div>
              <div className="text-sm font-medium text-neutral-900 tracking-widest">
                •••• •••• •••• 4242
              </div>
              <div className="text-xs text-neutral-500 mt-0.5">Expires 08 / 27</div>
            </div>
          </div>
          <Button variant="outline" size="sm">
            Update
          </Button>
        </div>
      </div>

      {/* Invoices */}
      <div className="space-y-2">
        <div className="text-sm text-neutral-500">Invoices</div>
        <div className="overflow-hidden rounded-xl bg-card ring-1 ring-foreground/10">
          <div className="grid grid-cols-[1fr_1fr_1fr_auto] gap-4 border-b border-neutral-200 px-4 py-3 text-xs font-medium text-neutral-500">
            <div>Date</div>
            <div>Description</div>
            <div>Amount</div>
            <div className="w-[80px]" />
          </div>
          {INVOICES.map((inv, i) => (
            <div
              key={i}
              className="grid grid-cols-[1fr_1fr_1fr_auto] gap-4 items-center px-4 py-3 text-sm text-neutral-900 border-b border-neutral-200 last:border-b-0"
            >
              <div>{inv.date}</div>
              <div>{inv.description}</div>
              <div>{inv.amount}</div>
              <Button variant="outline" size="sm" className="w-[80px]">
                View pdf
              </Button>
            </div>
          ))}
        </div>
      </div>
    </div>
  );
}
