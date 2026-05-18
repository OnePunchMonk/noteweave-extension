"use client";

import { useEffect, useState, Suspense } from "react";
import { useSearchParams, useRouter } from "next/navigation";
import { Loader2, CheckCircle2, AlertCircle } from "lucide-react";

import { useAuth } from "@/lib/auth-context";
import { getInviteInfo, acceptInvite } from "@/lib/api";
import { Button } from "@/components/ui/button";

function AcceptInviteInner() {
  const search = useSearchParams();
  const router = useRouter();
  const { token, user, isLoaded } = useAuth();
  const authLoading = !isLoaded;
  const inviteToken = search.get("token") || "";

  const [info, setInfo] = useState<{
    email: string;
    role: "admin" | "member";
    team_name: string;
    team_domain: string;
    expires_at: string;
  } | null>(null);
  const [loadErr, setLoadErr] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [accepted, setAccepted] = useState(false);
  const [acceptErr, setAcceptErr] = useState<string | null>(null);

  // 1. Fetch invite metadata (unauth — works even if user not signed in yet).
  useEffect(() => {
    if (!inviteToken) {
      setLoadErr("Missing invite token");
      return;
    }
    getInviteInfo(inviteToken)
      .then(setInfo)
      .catch((e) => setLoadErr(e instanceof Error ? e.message : "Invite not found or expired"));
  }, [inviteToken]);

  async function handleAccept() {
    if (!token || !inviteToken || busy) return;
    setBusy(true);
    setAcceptErr(null);
    try {
      await acceptInvite(token, inviteToken);
      setAccepted(true);
      setTimeout(() => router.push("/dashboard/team"), 1500);
    } catch (e) {
      setAcceptErr(e instanceof Error ? e.message : "Failed to accept");
    } finally {
      setBusy(false);
    }
  }

  if (loadErr) {
    return (
      <Centered>
        <Card icon={<AlertCircle className="h-10 w-10 text-red-500" />} title="Invite unavailable">
          <p className="text-sm text-neutral-600">{loadErr}</p>
          <Button className="mt-4" onClick={() => router.push("/dashboard")}>Go to dashboard</Button>
        </Card>
      </Centered>
    );
  }

  if (!info || authLoading) {
    return (
      <Centered>
        <Loader2 className="h-6 w-6 animate-spin text-muted-foreground" />
      </Centered>
    );
  }

  if (accepted) {
    return (
      <Centered>
        <Card icon={<CheckCircle2 className="h-10 w-10 text-green-500" />} title={`Welcome to ${info.team_name}`}>
          <p className="text-sm text-neutral-600">Taking you to your team page…</p>
        </Card>
      </Centered>
    );
  }

  // Not signed in yet → send them to login with a return URL.
  if (!user || !token) {
    const next = encodeURIComponent(`/accept-invite?token=${inviteToken}`);
    return (
      <Centered>
        <Card title={`You're invited to ${info.team_name}`}>
          <p className="text-sm text-neutral-600">
            You were invited as <strong>{info.role}</strong> to{" "}
            <strong>{info.team_name}</strong> ({info.team_domain}).
            Sign in with <strong>{info.email}</strong> to accept.
          </p>
          <div className="mt-4 flex gap-2">
            <Button onClick={() => router.push(`/login?next=${next}`)}>Sign in</Button>
            <Button variant="ghost" onClick={() => router.push(`/signup?next=${next}&email=${encodeURIComponent(info.email)}`)}>
              Create account
            </Button>
          </div>
        </Card>
      </Centered>
    );
  }

  // Signed in — show accept button. Also warn if signed-in email doesn't match.
  const emailMismatch = user.email?.toLowerCase() !== info.email.toLowerCase();
  return (
    <Centered>
      <Card title={`Join ${info.team_name}?`}>
        <p className="text-sm text-neutral-600">
          You've been invited as <strong>{info.role}</strong> to{" "}
          <strong>{info.team_name}</strong> ({info.team_domain}).
        </p>
        {emailMismatch && (
          <div className="mt-3 rounded-md bg-amber-50 p-3 text-sm text-amber-900 ring-1 ring-amber-200">
            This invite was sent to <code>{info.email}</code>, but you're signed in as{" "}
            <code>{user.email}</code>. The backend will reject this — sign out and sign back in
            with the invited address, or ask the inviter to resend.
          </div>
        )}
        {acceptErr && (
          <div className="mt-3 rounded-md bg-red-50 p-3 text-sm text-red-800 ring-1 ring-red-200">
            {acceptErr}
          </div>
        )}
        <div className="mt-4 flex gap-2">
          <Button onClick={handleAccept} disabled={busy || emailMismatch}>
            {busy ? <Loader2 className="h-4 w-4 animate-spin" /> : "Accept invite"}
          </Button>
          <Button variant="ghost" onClick={() => router.push("/dashboard")} disabled={busy}>
            Decline
          </Button>
        </div>
      </Card>
    </Centered>
  );
}

export default function AcceptInvitePage() {
  return (
    <Suspense fallback={<Centered><Loader2 className="h-6 w-6 animate-spin text-muted-foreground" /></Centered>}>
      <AcceptInviteInner />
    </Suspense>
  );
}

function Centered({ children }: { children: React.ReactNode }) {
  return (
    <div className="flex min-h-screen items-center justify-center bg-background px-4">
      {children}
    </div>
  );
}

function Card({
  title, children, icon,
}: { title: string; children: React.ReactNode; icon?: React.ReactNode }) {
  return (
    <div className="w-full max-w-md rounded-xl bg-card p-6 ring-1 ring-foreground/10">
      {icon && <div className="mb-3 flex justify-center">{icon}</div>}
      <h1 className="text-lg font-semibold text-neutral-900">{title}</h1>
      <div className="mt-2">{children}</div>
    </div>
  );
}
