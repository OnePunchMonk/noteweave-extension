"use client";

const PLANS: { name: string; price: string; description: string; button: string }[] = [
  { name: "Free", price: "$0/mo.", description: "Lorem Ipsum is simply dummy text.", button: "Upgrade to Gold" },
  { name: "Gold", price: "$40/mo.", description: "Lorem Ipsum is simply dummy text.", button: "Upgrade to Gold" },
  { name: "Platinum", price: "$120/mo.", description: "Lorem Ipsum is simply dummy text.", button: "Upgrade to Platinum" },
];

type Props = {
  /** When provided, highlights this plan and swaps Free's button to "Upgrade to Pro". */
  currentPlan?: string;
  /** Render variant: "overview" uses primary-filled button, "billing" uses dark button. */
  variant?: "overview" | "billing";
};

export function PlanCards({ currentPlan, variant = "overview" }: Props) {
  return (
    <div className="grid grid-cols-1 gap-4 sm:grid-cols-3">
      {PLANS.map((plan) => {
        const isCurrent =
          currentPlan && plan.name.toLowerCase() === currentPlan.toLowerCase();
        const buttonLabel =
          isCurrent && plan.name === "Free" ? "Upgrade to Pro" : plan.button;
        return (
          <div
            key={plan.name}
            className={`relative rounded-xl bg-card ring-1 ${
              isCurrent ? "ring-primary/40" : "ring-foreground/10"
            } p-4`}
          >
            {isCurrent && (
              <div className="absolute -top-2 left-4 rounded-md bg-[#FBF0EF] px-2 py-0.5 text-[11px] font-medium text-primary ring-1 ring-primary/20">
                Current plan
              </div>
            )}
            <div className="flex items-baseline justify-between">
              <div className="text-lg font-semibold text-neutral-900">{plan.name}</div>
              <div className="text-sm text-neutral-500">{plan.price}</div>
            </div>
            <p className="mt-2 text-sm text-neutral-500 min-h-[40px]">
              {plan.description}
            </p>
            <button
              type="button"
              className={`mt-4 w-full rounded-lg px-3 py-2 text-sm font-medium transition-colors ${
                variant === "billing"
                  ? "bg-neutral-900 text-white hover:bg-neutral-800"
                  : "bg-neutral-900 text-white hover:bg-neutral-800"
              }`}
            >
              {buttonLabel}
            </button>
          </div>
        );
      })}
    </div>
  );
}
