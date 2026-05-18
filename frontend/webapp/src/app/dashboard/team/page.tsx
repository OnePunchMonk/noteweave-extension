"use client";

import { useCallback, useEffect, useMemo, useState } from "react";
import { Loader2, UserPlus, ShieldCheck, ShieldAlert, Crown, MoreVertical, X, Send, Check } from "lucide-react";

import { useDashboard } from "../layout";
import {
  getMyTeam, createTeam, inviteMember, removeMember, changeMemberRole,
  resendInvite, getMemberUsage,
  type MyTeamResponse, type TeamRole, type TeamMember, type MemberUsageResponse,
} from "@/lib/api";
import { Button } from "@/components/ui/button";
import { UserAvatar } from "@/components/user-avatar";
import {
  DropdownMenu, DropdownMenuContent, DropdownMenuItem,
  DropdownMenuSeparator, DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";

const ROLE_RANK: Record<TeamRole, number> = {
  member: 0,
  admin: 1,
  super_admin: 2,
};

function roleLabel(r: TeamRole | null | undefined): string {
  if (r === "super_admin") return "Super Admin";
  if (r === "admin") return "Admin";
  return "Member";
}

function roleBadge(r: TeamRole) {
  if (r === "super_admin") {
    return (
      <span className="inline-flex items-center gap-1 rounded-full bg-amber-100 px-2 py-0.5 text-xs font-medium text-amber-800">
        <Crown className="h-3 w-3" /> Super Admin
      </span>
    );
  }
  if (r === "admin") {
    return (
      <span className="inline-flex items-center gap-1 rounded-full bg-blue-100 px-2 py-0.5 text-xs font-medium text-blue-800">
        <ShieldCheck className="h-3 w-3" /> Admin
      </span>
    );
  }
  return (
    <span className="inline-flex items-center gap-1 rounded-full bg-neutral-100 px-2 py-0.5 text-xs font-medium text-neutral-700">
      Member
    </span>
  );
}

export default function TeamPage() {
  const { token } = useDashboard();
  const [data, setData] = useState<MyTeamResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [err, setErr] = useState<string | null>(null);
  const [createOpen, setCreateOpen] = useState(false);
  const [inviteOpen, setInviteOpen] = useState(false);
  const [usageOpenFor, setUsageOpenFor] = useState<TeamMember | null>(null);

  const refresh = useCallback(() => {
    setLoading(true);
    getMyTeam(token)
      .then((res) => { setData(res); setErr(null); })
      .catch((e) => setErr(e instanceof Error ? e.message : "Failed to load team"))
      .finally(() => setLoading(false));
  }, [token]);

  useEffect(() => { refresh(); }, [refresh]);

  const canManageMembers = data?.my_role === "admin" || data?.my_role === "super_admin";
  const canChangeRoles = data?.my_role === "super_admin";
  const canInviteAdmins = data?.my_role === "super_admin";

  if (loading) {
    return (
      <div className="flex h-48 items-center justify-center">
        <Loader2 className="h-5 w-5 animate-spin text-muted-foreground" />
      </div>
    );
  }

  if (err) {
    return (
      <div className="mx-auto w-full max-w-[720px] px-8 py-6">
        <div className="rounded-xl bg-red-50 px-4 py-3 text-sm text-red-800 ring-1 ring-red-200">
          {err}
        </div>
      </div>
    );
  }

  // ── No team yet ──
  if (!data?.team) {
    return (
      <div className="mx-auto w-full max-w-[720px] px-8 py-6 space-y-6">
        <div>
          <h1 className="text-xl font-semibold text-neutral-900">Team</h1>
          <p className="mt-1 text-sm text-neutral-500">
            You're not part of a team yet. Create one to invite colleagues and share usage.
          </p>
        </div>
        <div className="rounded-xl bg-card p-6 ring-1 ring-foreground/10 space-y-4">
          <div>
            <h2 className="text-base font-medium text-neutral-900">Start a team</h2>
            <p className="mt-1 text-sm text-neutral-500">
              You'll be the first super admin. Other people on your verified work-email
              domain can join via invite link.
            </p>
          </div>
          <Button onClick={() => setCreateOpen(true)}>Create team</Button>
        </div>
        {createOpen && <CreateTeamDialog
          token={token}
          onClose={() => setCreateOpen(false)}
          onCreated={() => { setCreateOpen(false); refresh(); }}
        />}
      </div>
    );
  }

  // ── Has team ──
  const team = data.team;
  const members = data.members;
  const pending = data.pending_invites || [];

  return (
    <div className="mx-auto w-full max-w-[840px] px-8 py-6 space-y-6">
      <div className="flex items-start justify-between gap-4">
        <div>
          <h1 className="text-xl font-semibold text-neutral-900">{team.name}</h1>
          <p className="mt-1 text-sm text-neutral-500">
            <code className="rounded bg-neutral-100 px-1.5 py-0.5 text-xs">{team.domain}</code>
            {" · "}
            {members.length} member{members.length === 1 ? "" : "s"}
            {" · "}
            {team.plan} plan
          </p>
        </div>
        {canManageMembers && (
          <Button onClick={() => setInviteOpen(true)}>
            <UserPlus className="mr-2 h-4 w-4" /> Invite
          </Button>
        )}
      </div>

      {/* Members list */}
      <div className="overflow-hidden rounded-xl bg-card ring-1 ring-foreground/10">
        <div className="border-b border-foreground/10 bg-neutral-50 px-4 py-2 text-xs font-medium uppercase tracking-wide text-neutral-500">
          Members
        </div>
        <ul className="divide-y divide-foreground/10">
          {members.map((m) => (
            <li key={m.user_id} className="flex items-center gap-3 px-4 py-3">
              <UserAvatar name={m.name || ""} email={m.email} avatarUrl={m.avatar_url} />
              <div className="flex-1 min-w-0">
                <div className="flex items-center gap-2">
                  <span className="truncate text-sm font-medium text-neutral-900">
                    {m.name || m.email.split("@")[0]}
                  </span>
                  {roleBadge(m.role)}
                </div>
                <div className="truncate text-xs text-neutral-500">{m.email}</div>
              </div>
              <div className="hidden text-xs text-neutral-500 sm:block">
                {m.tokens_used.toLocaleString()} tokens
              </div>
              <MemberActions
                m={m}
                token={token}
                myRole={data.my_role}
                canManageMembers={canManageMembers}
                canChangeRoles={canChangeRoles}
                onRefresh={refresh}
                onViewUsage={() => setUsageOpenFor(m)}
              />
            </li>
          ))}
        </ul>
      </div>

      {/* Pending invites */}
      {pending.length > 0 && (
        <div className="overflow-hidden rounded-xl bg-card ring-1 ring-foreground/10">
          <div className="border-b border-foreground/10 bg-neutral-50 px-4 py-2 text-xs font-medium uppercase tracking-wide text-neutral-500">
            Pending invites
          </div>
          <ul className="divide-y divide-foreground/10">
            {pending.map((inv) => (
              <li key={inv.email} className="flex items-center justify-between gap-3 px-4 py-3 text-sm">
                <div>
                  <span className="font-medium text-neutral-900">{inv.email}</span>
                  <span className="ml-2 text-xs text-neutral-500">
                    invited as {inv.role} · expires {new Date(inv.expires_at).toLocaleDateString()}
                  </span>
                </div>
                {canManageMembers && (
                  <ResendInviteButton token={token} email={inv.email} />
                )}
              </li>
            ))}
          </ul>
        </div>
      )}

      {inviteOpen && <InviteDialog
        token={token}
        canInviteAdmins={canInviteAdmins}
        onClose={() => setInviteOpen(false)}
        onInvited={() => { setInviteOpen(false); refresh(); }}
      />}
      {usageOpenFor && <UsageDialog
        token={token}
        member={usageOpenFor}
        onClose={() => setUsageOpenFor(null)}
      />}
    </div>
  );
}

// ── Member row actions (kebab menu) ────────────────────────────────────────

function MemberActions({
  m, token, myRole, canManageMembers, canChangeRoles, onRefresh, onViewUsage,
}: {
  m: TeamMember;
  token: string;
  myRole: TeamRole | null;
  canManageMembers: boolean;
  canChangeRoles: boolean;
  onRefresh: () => void;
  onViewUsage: () => void;
}) {
  const isSelf = false; // could compare to current user id from useDashboard if exposed
  const myRank = myRole ? ROLE_RANK[myRole] : -1;
  const targetRank = ROLE_RANK[m.role];

  // Admin can only kick members; super_admin can kick members + admins (not other super_admins).
  const canRemove = canManageMembers
    && !isSelf
    && (myRole === "super_admin" ? targetRank < ROLE_RANK.super_admin : targetRank < ROLE_RANK.admin);

  const items: Array<{ key: string; label: string; action: () => void; danger?: boolean }> = [];
  items.push({ key: "usage", label: "View usage", action: onViewUsage });

  if (canChangeRoles) {
    if (m.role !== "member") items.push({ key: "demote-member", label: "Demote to member", action: () => doRole(token, m, "member", onRefresh) });
    if (m.role !== "admin") items.push({ key: "set-admin", label: "Make admin", action: () => doRole(token, m, "admin", onRefresh) });
    if (m.role !== "super_admin") items.push({ key: "set-super", label: "Promote to super admin", action: () => doRole(token, m, "super_admin", onRefresh) });
  }
  if (canRemove) {
    items.push({ key: "remove", label: "Remove from team", danger: true, action: () => doRemove(token, m, onRefresh) });
  }

  if (items.length === 0) return null;

  return (
    <DropdownMenu>
      <DropdownMenuTrigger
        aria-label="Member actions"
        className="flex h-8 w-8 items-center justify-center rounded-md hover:bg-neutral-100"
      >
        <MoreVertical className="h-4 w-4" />
      </DropdownMenuTrigger>
      <DropdownMenuContent align="end">
        {items.map((it, i) => (
          <div key={it.key}>
            {it.danger && i > 0 && <DropdownMenuSeparator />}
            <DropdownMenuItem
              onClick={it.action}
              className={it.danger ? "text-red-600 focus:text-red-700" : undefined}
            >
              {it.label}
            </DropdownMenuItem>
          </div>
        ))}
      </DropdownMenuContent>
    </DropdownMenu>
  );
}

async function doRole(token: string, m: TeamMember, newRole: TeamRole, refresh: () => void) {
  if (!confirm(`Change ${m.email}'s role to ${roleLabel(newRole)}?`)) return;
  try {
    await changeMemberRole(token, m.user_id, newRole);
    refresh();
  } catch (e) {
    alert(e instanceof Error ? e.message : "Failed");
  }
}

async function doRemove(token: string, m: TeamMember, refresh: () => void) {
  if (!confirm(`Remove ${m.email} from the team? They'll keep their individual account.`)) return;
  try {
    await removeMember(token, m.user_id);
    refresh();
  } catch (e) {
    alert(e instanceof Error ? e.message : "Failed");
  }
}

// ── Create team dialog ─────────────────────────────────────────────────────

function CreateTeamDialog({
  token, onClose, onCreated,
}: { token: string; onClose: () => void; onCreated: () => void }) {
  const [name, setName] = useState("");
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);

  async function submit(e: React.FormEvent) {
    e.preventDefault();
    if (!name.trim() || busy) return;
    setBusy(true);
    setErr(null);
    try {
      await createTeam(token, name.trim());
      onCreated();
    } catch (e) {
      setErr(e instanceof Error ? e.message : "Create failed");
    } finally {
      setBusy(false);
    }
  }

  return (
    <Modal title="Create team" onClose={onClose}>
      <form onSubmit={submit} className="space-y-4">
        <div>
          <label className="block text-sm font-medium text-neutral-900">Team name</label>
          <input
            value={name}
            onChange={(e) => setName(e.target.value)}
            className="mt-1 w-full rounded-md border border-foreground/15 bg-background px-3 py-2 text-sm"
            placeholder="Acme Research"
            autoFocus
            disabled={busy}
          />
        </div>
        <p className="text-xs text-neutral-500">
          The team's domain is taken from your verified work email. Verify a work
          email under Settings if you haven't already.
        </p>
        {err && <div className="rounded bg-red-50 p-2 text-sm text-red-800">{err}</div>}
        <div className="flex justify-end gap-2">
          <Button type="button" variant="ghost" onClick={onClose} disabled={busy}>Cancel</Button>
          <Button type="submit" disabled={busy || !name.trim()}>
            {busy ? <Loader2 className="h-4 w-4 animate-spin" /> : "Create"}
          </Button>
        </div>
      </form>
    </Modal>
  );
}

// ── Invite dialog ──────────────────────────────────────────────────────────

function InviteDialog({
  token, canInviteAdmins, onClose, onInvited,
}: {
  token: string;
  canInviteAdmins: boolean;
  onClose: () => void;
  onInvited: () => void;
}) {
  const [email, setEmail] = useState("");
  const [role, setRole] = useState<"admin" | "member">("member");
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);

  async function submit(e: React.FormEvent) {
    e.preventDefault();
    if (!email.trim() || busy) return;
    setBusy(true);
    setErr(null);
    try {
      await inviteMember(token, email.trim(), role);
      onInvited();
    } catch (e) {
      setErr(e instanceof Error ? e.message : "Invite failed");
    } finally {
      setBusy(false);
    }
  }

  return (
    <Modal title="Invite a teammate" onClose={onClose}>
      <form onSubmit={submit} className="space-y-4">
        <div>
          <label className="block text-sm font-medium text-neutral-900">Email</label>
          <input
            type="email"
            value={email}
            onChange={(e) => setEmail(e.target.value)}
            className="mt-1 w-full rounded-md border border-foreground/15 bg-background px-3 py-2 text-sm"
            placeholder="alice@acme.com"
            autoFocus
            disabled={busy}
          />
        </div>
        <div>
          <label className="block text-sm font-medium text-neutral-900">Role</label>
          <select
            value={role}
            onChange={(e) => setRole(e.target.value as "admin" | "member")}
            className="mt-1 w-full rounded-md border border-foreground/15 bg-background px-3 py-2 text-sm"
            disabled={busy}
          >
            <option value="member">Member — can use the product</option>
            {canInviteAdmins && (
              <option value="admin">Admin — can invite + remove members</option>
            )}
          </select>
          {!canInviteAdmins && (
            <p className="mt-1 text-xs text-neutral-500">Only super admins can invite admins.</p>
          )}
        </div>
        {err && <div className="rounded bg-red-50 p-2 text-sm text-red-800">{err}</div>}
        <div className="flex justify-end gap-2">
          <Button type="button" variant="ghost" onClick={onClose} disabled={busy}>Cancel</Button>
          <Button type="submit" disabled={busy || !email.trim()}>
            {busy ? <Loader2 className="h-4 w-4 animate-spin" /> : "Send invite"}
          </Button>
        </div>
      </form>
    </Modal>
  );
}

// ── Usage dialog ───────────────────────────────────────────────────────────

function UsageDialog({
  token, member, onClose,
}: { token: string; member: TeamMember; onClose: () => void }) {
  const [data, setData] = useState<MemberUsageResponse | null>(null);
  const [err, setErr] = useState<string | null>(null);

  useEffect(() => {
    getMemberUsage(token, member.user_id)
      .then(setData)
      .catch((e) => setErr(e instanceof Error ? e.message : "Failed to load"));
  }, [token, member.user_id]);

  const totalThisMember = useMemo(() => {
    return (data?.breakdown || []).reduce((s, r) => s + r.input_tokens + r.output_tokens, 0);
  }, [data]);

  return (
    <Modal title={`Usage — ${member.name || member.email}`} onClose={onClose} wide>
      {err && <div className="rounded bg-red-50 p-2 text-sm text-red-800">{err}</div>}
      {!data && !err && (
        <div className="flex h-32 items-center justify-center">
          <Loader2 className="h-5 w-5 animate-spin text-muted-foreground" />
        </div>
      )}
      {data && (
        <div className="space-y-4">
          <div className="grid grid-cols-3 gap-3 text-sm">
            <Stat label="Total tokens" value={data.user.tokens_used.toLocaleString()} />
            <Stat label="Cap" value={data.user.tokens_limit.toLocaleString()} />
            <Stat label="Plan" value={data.user.plan} />
          </div>
          <div>
            <div className="mb-2 text-xs font-medium uppercase tracking-wide text-neutral-500">
              By agent + model
            </div>
            <div className="overflow-hidden rounded-md ring-1 ring-foreground/10">
              <table className="w-full text-sm">
                <thead className="bg-neutral-50 text-xs uppercase text-neutral-500">
                  <tr>
                    <th className="px-3 py-2 text-left">Agent</th>
                    <th className="px-3 py-2 text-left">Model</th>
                    <th className="px-3 py-2 text-right">In</th>
                    <th className="px-3 py-2 text-right">Out</th>
                    <th className="px-3 py-2 text-right">Calls</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-foreground/10">
                  {data.breakdown.map((r, i) => (
                    <tr key={i}>
                      <td className="px-3 py-2 text-neutral-900">{r.agent}</td>
                      <td className="px-3 py-2 text-neutral-500">{r.model}</td>
                      <td className="px-3 py-2 text-right">{r.input_tokens.toLocaleString()}</td>
                      <td className="px-3 py-2 text-right">{r.output_tokens.toLocaleString()}</td>
                      <td className="px-3 py-2 text-right">{r.calls}</td>
                    </tr>
                  ))}
                  {data.breakdown.length === 0 && (
                    <tr>
                      <td colSpan={5} className="px-3 py-4 text-center text-sm text-neutral-500">
                        No usage yet.
                      </td>
                    </tr>
                  )}
                </tbody>
              </table>
            </div>
          </div>
        </div>
      )}
    </Modal>
  );
}

// ── Modal shell ────────────────────────────────────────────────────────────

function Modal({
  title, onClose, children, wide,
}: { title: string; onClose: () => void; children: React.ReactNode; wide?: boolean }) {
  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/40 p-4" onClick={onClose}>
      <div
        className={`w-full ${wide ? "max-w-2xl" : "max-w-md"} rounded-xl bg-card p-6 ring-1 ring-foreground/10`}
        onClick={(e) => e.stopPropagation()}
      >
        <div className="mb-4 flex items-center justify-between">
          <h2 className="text-base font-semibold text-neutral-900">{title}</h2>
          <button onClick={onClose} className="rounded p-1 hover:bg-neutral-100">
            <X className="h-4 w-4" />
          </button>
        </div>
        {children}
      </div>
    </div>
  );
}

function Stat({ label, value }: { label: string; value: string }) {
  return (
    <div className="rounded-md bg-neutral-50 px-3 py-2 ring-1 ring-foreground/5">
      <div className="text-xs uppercase tracking-wide text-neutral-500">{label}</div>
      <div className="mt-0.5 text-sm font-semibold text-neutral-900">{value}</div>
    </div>
  );
}

function ResendInviteButton({ token, email }: { token: string; email: string }) {
  const [state, setState] = useState<"idle" | "sending" | "sent" | "error">("idle");
  const [errMsg, setErrMsg] = useState<string | null>(null);

  const onClick = async () => {
    if (state === "sending" || state === "sent") return;
    setState("sending");
    setErrMsg(null);
    try {
      await resendInvite(token, email);
      setState("sent");
      // Revert to idle after 3s so the admin can resend again if needed.
      setTimeout(() => setState("idle"), 3000);
    } catch (e) {
      setState("error");
      setErrMsg(e instanceof Error ? e.message : "Failed to resend");
      setTimeout(() => setState("idle"), 4000);
    }
  };

  return (
    <button
      type="button"
      onClick={onClick}
      disabled={state === "sending" || state === "sent"}
      title={errMsg || (state === "sent" ? "Sent!" : "Resend invite email")}
      className={`inline-flex items-center gap-1 rounded-md px-2 py-1 text-xs ring-1 transition ${
        state === "sent"
          ? "bg-emerald-50 text-emerald-700 ring-emerald-200"
          : state === "error"
          ? "bg-red-50 text-red-700 ring-red-200"
          : "bg-white text-neutral-600 ring-foreground/10 hover:bg-neutral-50"
      }`}
    >
      {state === "sending" ? (
        <Loader2 className="h-3 w-3 animate-spin" />
      ) : state === "sent" ? (
        <Check className="h-3 w-3" />
      ) : (
        <Send className="h-3 w-3" />
      )}
      {state === "sent" ? "Sent" : state === "error" ? "Failed" : "Resend"}
    </button>
  );
}
