"use client";

import { useEffect, useState } from "react";
import { useRouter } from "next/navigation";
import { Loader2 } from "lucide-react";

import { useDashboard } from "../layout";
import { useAuth } from "@/lib/auth-context";
import {
  updateProfile,
  deleteAccount,
  getBillingStatus,
  toggleTrainingOptOut,
  type BillingStatus,
} from "@/lib/api";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Switch } from "@/components/ui/switch";
import { UserAvatar } from "@/components/user-avatar";

function Section({
  title,
  children,
}: {
  title: string;
  children: React.ReactNode;
}) {
  return (
    <section className="space-y-3">
      <div className="text-sm text-neutral-500">{title}</div>
      {children}
    </section>
  );
}

function Row({
  title,
  subtitle,
  right,
}: {
  title: string;
  subtitle?: string;
  right: React.ReactNode;
}) {
  return (
    <div className="flex items-center justify-between py-3">
      <div>
        <div className="text-sm font-medium text-neutral-900">{title}</div>
        {subtitle && <div className="text-xs text-neutral-500 mt-0.5">{subtitle}</div>}
      </div>
      {right}
    </div>
  );
}

export default function SettingsPage() {
  const router = useRouter();
  const { profile, setProfile, token } = useDashboard();
  const { logout } = useAuth();

  // Split existing name into first/last for editing
  const [firstName, setFirstName] = useState(() => {
    const parts = (profile.name || "").split(" ");
    return parts[0] || "";
  });
  const [lastName, setLastName] = useState(() => {
    const parts = (profile.name || "").split(" ");
    return parts.slice(1).join(" ") || "";
  });
  const [savingProfile, setSavingProfile] = useState(false);
  const [deleting, setDeleting] = useState(false);

  // Training opt-out lives on the billing/status endpoint. We fetch
  // status (not full plans) so the toggle can render plan-gated:
  // Free hides it entirely; Pro/Premium see the row.
  const [status, setStatus] = useState<BillingStatus | null>(null);
  const [trainingBusy, setTrainingBusy] = useState(false);
  useEffect(() => {
    if (!token) return;
    getBillingStatus(token).then(setStatus).catch(() => { /* ignore */ });
  }, [token]);

  async function flipTraining(v: boolean) {
    if (!token || !status) return;
    setTrainingBusy(true);
    try {
      await toggleTrainingOptOut(token, v);
      setStatus({ ...status, opt_out_training: v });
    } finally {
      setTrainingBusy(false);
    }
  }

  async function saveProfile() {
    setSavingProfile(true);
    try {
      const fullName = `${firstName.trim()} ${lastName.trim()}`.trim();
      await updateProfile(token, { name: fullName });
      setProfile({ ...profile, name: fullName });
    } catch {
      // ignore for now
    } finally {
      setSavingProfile(false);
    }
  }

  async function handleDeleteAccount() {
    if (!confirm("Delete your account permanently? This cannot be undone.")) return;
    setDeleting(true);
    try {
      await deleteAccount(token);
      logout();
      window.location.href = "https://noteweave.io";
    } catch {
      setDeleting(false);
    }
  }

  return (
    <div className="mx-auto w-full max-w-[720px] px-8 py-6 space-y-8">
      <h1 className="text-xl font-semibold text-neutral-900">Settings</h1>

      {/* Profile */}
      <Section title="Profile">
        <div className="rounded-xl bg-card ring-1 ring-foreground/10 divide-y divide-neutral-200">
          <div className="flex items-center justify-between p-4">
            <div className="flex items-center gap-3">
              <UserAvatar
                name={profile.name}
                email={profile.email}
                avatarUrl={profile.avatar_url}
                size={40}
              />
              <div>
                <div className="text-sm font-medium text-neutral-900">
                  {profile.name || "—"}
                </div>
                <div className="text-xs text-neutral-500">{profile.email}</div>
              </div>
            </div>
            <Button variant="outline" size="sm" disabled>
              Change avatar
            </Button>
          </div>
          <div className="grid grid-cols-[140px_1fr] items-center gap-4 px-4 py-3">
            <label className="text-sm text-neutral-600">First Name</label>
            <Input
              value={firstName}
              onChange={(e) => setFirstName(e.target.value)}
              placeholder="First name"
            />
          </div>
          <div className="grid grid-cols-[140px_1fr] items-center gap-4 px-4 py-3">
            <label className="text-sm text-neutral-600">Last Name</label>
            <Input
              value={lastName}
              onChange={(e) => setLastName(e.target.value)}
              placeholder="Last name"
            />
          </div>
          <div className="flex justify-end p-3">
            <Button
              variant="outline"
              size="sm"
              onClick={saveProfile}
              disabled={savingProfile}
            >
              {savingProfile && <Loader2 className="mr-1.5 h-3.5 w-3.5 animate-spin" />}
              Save
            </Button>
          </div>
        </div>
      </Section>

      {/* Privacy — Pro/Premium only. Free users don't see this section
          (their data is always used for training; no opt-out on the
          free tier). */}
      {status && (status.plan === "pro" || status.plan === "premium") && (
        <Section title="Privacy">
          <div className="rounded-xl bg-card ring-1 ring-foreground/10 divide-y divide-neutral-200 px-4">
            <Row
              title="Don't use my data for training"
              right={
                <Switch
                  checked={!!status.opt_out_training}
                  onCheckedChange={flipTraining}
                  disabled={trainingBusy}
                />
              }
            />
          </div>
        </Section>
      )}

      {/* More */}
      <Section title="More">
        <div className="rounded-xl bg-card ring-1 ring-foreground/10 divide-y divide-neutral-200 px-4">
          <Row
            title="Log out"
            right={
              <Button
                variant="outline"
                size="sm"
                onClick={() => {
                  logout();
                  router.push("/");
                }}
              >
                Log out
              </Button>
            }
          />
          <Row
            title="Delete account"
            right={
              <button
                type="button"
                onClick={handleDeleteAccount}
                disabled={deleting}
                className="text-sm font-medium text-destructive hover:underline disabled:opacity-50"
              >
                {deleting ? "Deleting…" : "Delete"}
              </button>
            }
          />
        </div>
      </Section>
    </div>
  );
}
