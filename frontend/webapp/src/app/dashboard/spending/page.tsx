"use client";

import { Button } from "@/components/ui/button";

const CATEGORIES = [
  { name: "Research API", amount: 8.4, color: "#E6A3A6" },
  { name: "Citation engine", amount: 5, color: "#FEF4B5" },
  { name: "Hypothesis engine", amount: 5, color: "#4D7EB1" },
];

export default function SpendingPage() {
  const totalSpent = 18.4;
  const budget = 20;
  const pct = Math.min(100, (totalSpent / budget) * 100);
  const totalCats = CATEGORIES.reduce((s, c) => s + c.amount, 0);

  return (
    <div className="px-8 py-6 space-y-6">
      <h1 className="text-xl font-semibold text-neutral-900">Spending</h1>

      {/* Total spent */}
      <div className="rounded-xl bg-card ring-1 ring-foreground/10 p-5">
        <div className="flex items-start justify-between">
          <div className="text-[11px] font-medium tracking-wider text-neutral-500 uppercase">
            Total Spent
          </div>
          <div className="text-right">
            <div>
              <span className="text-2xl font-semibold text-neutral-900">
                ${totalSpent.toFixed(2)}
              </span>
              <span className="ml-1 text-lg text-neutral-400">/ ${budget}</span>
            </div>
            <div className="mt-0.5 text-xs text-neutral-500">
              You&apos;ll receive an alert when 80% of budget is reached.
            </div>
          </div>
        </div>

        <div className="mt-5 relative h-2 rounded-full bg-neutral-200 overflow-hidden">
          <div
            className="absolute inset-y-0 left-0 rounded-full bg-[#F7D4D1]"
            style={{ width: `${pct}%` }}
          />
          <div
            className="absolute top-1/2 -translate-y-1/2 h-3 w-1 rounded-full bg-primary"
            style={{ left: `calc(${pct}% - 2px)` }}
          />
        </div>

        <div className="mt-4 flex items-center justify-between">
          <div className="text-xs text-neutral-500">
            Resets in <span className="font-medium text-neutral-700">22 days</span> · May 1, 2026 · monthly cycle
          </div>
          <Button variant="outline" size="sm">
            Edit limit
          </Button>
        </div>
      </div>

      {/* By category */}
      <div className="rounded-xl bg-card ring-1 ring-foreground/10 p-5">
        <div className="flex items-start justify-between">
          <div className="text-[11px] font-medium tracking-wider text-neutral-500 uppercase">
            Spending by Category
          </div>
          <div className="text-right">
            <div className="text-2xl font-semibold text-neutral-900">
              ${totalCats.toFixed(2)}
            </div>
            <div className="mt-0.5 text-xs text-neutral-500">Total Spent</div>
          </div>
        </div>

        <div className="mt-5 flex h-3 w-full overflow-hidden rounded-full">
          {CATEGORIES.map((c) => (
            <div
              key={c.name}
              style={{
                width: `${(c.amount / totalCats) * 100}%`,
                backgroundColor: c.color,
              }}
            />
          ))}
        </div>

        <div className="mt-3 flex justify-between text-sm font-medium text-neutral-700">
          {CATEGORIES.map((c) => (
            <span key={c.name}>${c.amount % 1 === 0 ? c.amount : c.amount.toFixed(2)}</span>
          ))}
        </div>

        <div className="mt-4 flex flex-wrap items-center gap-4 text-sm text-neutral-600">
          {CATEGORIES.map((c) => (
            <div key={c.name} className="flex items-center gap-2">
              <span
                className="h-3 w-3 rounded-sm"
                style={{ backgroundColor: c.color }}
              />
              {c.name}
            </div>
          ))}
        </div>
      </div>
    </div>
  );
}
