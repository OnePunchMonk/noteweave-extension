"use client";

const PLANS: { name: string; description: string; comingSoon: boolean }[] = [
  { name: "Free", description: "Lorem Ipsum is simply dummy text.", comingSoon: false },
  { name: "Gold", description: "Lorem Ipsum is simply dummy text.", comingSoon: true },
  { name: "Platinum", description: "Lorem Ipsum is simply dummy text.", comingSoon: true },
];

type Props = {
  /** When provided, highlights this plan. */
  currentPlan?: string;
};

export function PlanCards({ currentPlan }: Props) {
  return (
    <div className="grid grid-cols-1 gap-4 sm:grid-cols-3">
      {PLANS.map((plan) => {
        const isCurrent =
          currentPlan && plan.name.toLowerCase() === currentPlan.toLowerCase();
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
              {!plan.comingSoon && (
                <div className="text-sm text-neutral-500">$0/mo.</div>
              )}
            </div>
            <p className="mt-2 text-sm text-neutral-500 min-h-[40px]">
              {plan.description}
            </p>
            <button
              type="button"
              disabled
              className="mt-4 w-full rounded-lg px-3 py-2 text-sm font-medium bg-neutral-100 text-neutral-400 cursor-not-allowed"
            >
              {plan.comingSoon ? "Coming soon" : "Current plan"}
            </button>
          </div>
        );
      })}
    </div>
  );
}
