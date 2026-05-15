"use client";

/**
 * <VerifyOrgBanner /> — top-of-dashboard nag for unverified users.
 *
 * Renders only when:
 *   - org_verified === false
 *   - banner_suppressed === false (user hasn't clicked Skip recently)
 *
 * The full status is fetched on mount via /org/status — we don't trust
 * stale data from the verify-token response since the user can verify in
 * one tab and have another tab still showing the banner. After verify,
 * onVerified() is called so the parent can refresh profile state.
 */

import { useCallback, useEffect, useState } from "react";
import { ShieldCheck, X } from "lucide-react";

import { getOrgStatus, skipOrgVerification, type OrgStatus } from "@/lib/api";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { VerifyOrgForm } from "@/components/verify-org-form";

type Props = {
  token: string;
  /** Called after successful /org/verify-code so the parent can refresh
   *  profile and update token-limit displays. */
  onVerified?: () => void;
};

export function VerifyOrgBanner({ token, onVerified }: Props) {
  const [status, setStatus] = useState<OrgStatus | null>(null);
  const [open, setOpen] = useState(false);
  const [dismissing, setDismissing] = useState(false);
  const [localDismiss, setLocalDismiss] = useState(false);

  const refresh = useCallback(async () => {
    try {
      const s = await getOrgStatus(token);
      setStatus(s);
    } catch {
      // If /org/status fails (e.g. backend down), don't render anything —
      // not a verification problem worth surfacing to the user.
      setStatus(null);
    }
  }, [token]);

  useEffect(() => {
    refresh();
  }, [refresh]);

  async function handleSkip() {
    setDismissing(true);
    try {
      await skipOrgVerification(token);
    } catch {
      // Best-effort. We still hide locally so the user isn't stuck staring
      // at the banner if the dismissal call hiccups.
    } finally {
      setLocalDismiss(true);
      setDismissing(false);
    }
  }

  // Decide whether to render. Hidden if: still loading, already verified,
  // server-side dismissed, or just-now locally dismissed.
  if (!status) return null;
  if (status.org_verified) return null;
  if (status.banner_suppressed) return null;
  if (localDismiss) return null;

  const orgLabel = status.claimed_org?.trim() || "your organization";

  return (
    <>
      <div className="border-b border-amber-200 bg-amber-50/70">
        <div className="mx-auto flex max-w-[1400px] items-center gap-3 px-6 py-2.5">
          <ShieldCheck className="h-4 w-4 shrink-0 text-amber-700" />
          <div className="flex-1 min-w-0 text-sm">
            <span className="font-medium text-amber-900">
              Verify {orgLabel}
            </span>
            <span className="text-amber-800/80">
              {" "}— unlock the 1M-token tier (you&apos;re currently on 100k).
            </span>
          </div>
          <Button
            size="sm"
            variant="default"
            className="h-7 px-3 text-xs"
            onClick={() => setOpen(true)}
          >
            Verify
          </Button>
          <button
            type="button"
            onClick={handleSkip}
            disabled={dismissing}
            className="flex h-7 w-7 items-center justify-center rounded-md text-amber-800/70 hover:bg-amber-100 hover:text-amber-900 transition-colors disabled:opacity-50"
            aria-label="Dismiss for 7 days"
            title="Dismiss for 7 days"
          >
            <X className="h-4 w-4" />
          </button>
        </div>
      </div>

      <Dialog open={open} onOpenChange={setOpen}>
        <DialogContent>
          <DialogHeader>
            <DialogTitle>Verify {orgLabel}</DialogTitle>
            <DialogDescription>
              We&apos;ll send a 6-digit code to your work email. Verifying unlocks
              the <strong className="text-foreground">1M-token tier</strong>.
            </DialogDescription>
          </DialogHeader>
          <VerifyOrgForm
            token={token}
            claimedOrg={status.claimed_org || ""}
            onSuccess={async () => {
              setOpen(false);
              await refresh();
              onVerified?.();
            }}
          />
        </DialogContent>
      </Dialog>
    </>
  );
}
