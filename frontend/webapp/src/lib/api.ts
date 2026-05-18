const API_URL = process.env.NEXT_PUBLIC_API_URL || "http://localhost:7432";

type FetchOptions = {
  method?: string;
  body?: unknown;
  token?: string;
};

async function api<T = unknown>(path: string, opts: FetchOptions = {}): Promise<T> {
  const headers: Record<string, string> = { "Content-Type": "application/json" };
  if (opts.token) {
    headers["Authorization"] = `Bearer ${opts.token}`;
  }

  const res = await fetch(`${API_URL}${path}`, {
    method: opts.method || "GET",
    headers,
    body: opts.body ? JSON.stringify(opts.body) : undefined,
  });

  if (!res.ok) {
    const text = await res.text();
    throw new Error(text || `${res.status} ${res.statusText}`);
  }

  return res.json() as Promise<T>;
}

// ── Auth (JWT → backend verification) ───────────────────────────────────

export async function verifyToken(token: string) {
  return api<{
    valid: boolean; user_id: string; email: string; plan: string;
    name: string; organization: string; email_verified: boolean;
    tokens_used: number; tokens_limit: number;
    // Added by org-verification feature (2026-05-15): the dashboard banner
    // and the verify flow read these to decide whether to nag the user.
    claimed_org?: string | null;
    org_verified?: boolean;
    org_email?: string | null;
  }>("/auth/verify-token", { method: "POST", token });
}

// ── Org verification (100k → 1M token unlock) ───────────────────────────

export type OrgStatus = {
  org_verified: boolean;
  claimed_org: string | null;
  org_email: string | null;
  tokens_limit: number;
  tokens_used: number;
  banner_suppressed: boolean;
};

export async function getOrgStatus(token: string) {
  return api<OrgStatus>("/org/status", { token });
}

export async function requestOrgCode(
  token: string,
  org_email: string,
  claimed_org?: string,
) {
  return api<{
    message: string;
    org_email_masked: string;
    expires_in_minutes: number;
  }>(
    "/org/request-code",
    { method: "POST", body: { org_email, claimed_org }, token },
  );
}

export async function verifyOrgCode(token: string, code: string) {
  return api<{
    message: string;
    org_verified: boolean;
    org_email: string | null;
    tokens_limit: number;
    tokens_used: number;
  }>(
    "/org/verify-code",
    { method: "POST", body: { code }, token },
  );
}

export async function skipOrgVerification(token: string) {
  return api<{ message: string; suppress_banner_days: number }>(
    "/org/skip",
    { method: "POST", token },
  );
}

// ── Health (live/down pill) ─────────────────────────────────────────────

export async function getHealth() {
  // Public, unauthed. Returns {status: "ok" | "degraded", ...}.
  // Throws on network failure → caller treats as "down".
  const res = await fetch(`${API_URL}/health`);
  if (!res.ok) throw new Error(`health ${res.status}`);
  return res.json() as Promise<{ status: string; redis?: string; queue?: string; queued_jobs?: number }>;
}

// ── Users ────────────────────────────────────────────────────────────────

export async function getProfile(token: string) {
  return api<{
    user_id: string; email: string; name: string; avatar_url: string;
    organization: string; plan: string; email_verified: boolean;
    tokens_used: number; tokens_limit: number; created_at: string;
  }>("/users/me", { token });
}

export type UsageBreakdownRow = {
  agent: string;
  model: string;
  input_tokens: number;
  output_tokens: number;
  calls: number;
};

export type ToolUsageRow = {
  agent: string;
  tool_name: string;
  calls: number;
  total_duration_ms: number;
  errors: number;
};

export async function getUsage(token: string) {
  return api<{
    tokens_used: number; tokens_limit: number; remaining: number;
    breakdown: UsageBreakdownRow[];
    tool_usage: ToolUsageRow[];
  }>("/users/me/usage", { token });
}

export async function updateProfile(token: string, fields: { name?: string; organization?: string }) {
  return api<{ name: string; organization: string }>(
    "/users/me", { method: "PUT", body: fields, token },
  );
}

export async function getActivity(token: string) {
  return api<{ activity: { date: string; count: number }[] }>(
    "/users/me/activity", { token },
  );
}

export async function getExtensionStatus(token: string) {
  return api<{ connected: boolean; last_seen: string | null; host_apps: string[] }>(
    "/users/me/extension-status", { token },
  );
}

export async function changePlan(token: string, plan: string) {
  return api<{ plan: string; tokens_limit: number; message: string }>(
    "/users/me/plan", { method: "POST", body: { plan }, token },
  );
}

export async function getPlanOptions(token: string) {
  return api<{ plans: { name: string; tokens_limit: number; price: string }[] }>(
    "/users/me/plan/options", { token },
  );
}

// ── Extension Tokens ─────────────────────────────────────────────────────

export async function generateToken(token: string, name: string) {
  return api<{
    token: string;
    name: string;
    expires_at: string;
    message: string;
    rotated_count: number;
  }>(
    "/users/me/tokens", { method: "POST", body: { name }, token },
  );
}

export type ExtTokenListItem = {
  id: string;
  name: string;
  created_at: string;
  last_used_at: string | null;
  expires_at: string | null;
};

export async function listTokens(token: string) {
  return api<{ tokens: ExtTokenListItem[] }>(
    "/users/me/tokens", { token },
  );
}

export type UsageEvent = {
  id: string;
  session_id: string;
  agent: string;
  model: string;
  input_tokens: number;
  output_tokens: number;
  total_tokens: number;
  created_at: string;
};

export async function getUsageEvents(token: string, limit = 50, offset = 0) {
  return api<{ events: UsageEvent[]; total: number; limit: number; offset: number }>(
    `/users/me/usage/events?limit=${limit}&offset=${offset}`, { token },
  );
}

export type UsageSeriesPoint = {
  date: string;
  agent: string;
  tokens: number;
  calls: number;
};

export async function getUsageTimeseries(token: string, days = 30) {
  return api<{ series: UsageSeriesPoint[]; days: number }>(
    `/users/me/usage/timeseries?days=${days}`, { token },
  );
}

export async function revokeToken(token: string, tokenId: string) {
  return api<{ message: string }>(
    `/users/me/tokens/${tokenId}`, { method: "DELETE", token },
  );
}

export async function deleteAccount(token: string) {
  return api<{ message: string }>("/users/me", { method: "DELETE", token });
}

// ── Teams ───────────────────────────────────────────────────────────────

export type TeamRole = "super_admin" | "admin" | "member";

export type TeamMember = {
  user_id: string;
  email: string;
  name: string;
  avatar_url: string;
  role: TeamRole;
  joined_at: string | null;
  tokens_used: number;
};

export type PendingInvite = {
  email: string;
  role: "admin" | "member";
  expires_at: string;
};

export type TeamInfo = {
  id: string;
  name: string;
  domain: string;
  plan: string;
  tokens_limit: number;
  created_at: string | null;
};

export type MyTeamResponse = {
  team: TeamInfo | null;
  members: TeamMember[];
  my_role: TeamRole | null;
  pending_invites?: PendingInvite[];
};

export async function getMyTeam(token: string) {
  return api<MyTeamResponse>("/teams/me", { token });
}

export type CheckDomainResponse = {
  team_exists: boolean;
  domain: string;
  team_name?: string;
};

export async function checkTeamDomain(email: string) {
  // Unauth — used during signup before the user has a token.
  return api<CheckDomainResponse>(
    `/teams/check-domain?email=${encodeURIComponent(email)}`,
  );
}

export async function createTeam(token: string, name: string) {
  return api<{ team: TeamInfo; my_role: TeamRole }>(
    "/teams/create", { method: "POST", body: { name }, token },
  );
}

export async function inviteMember(
  token: string, email: string, role: "admin" | "member",
) {
  return api<{ ok: boolean; email: string; role: string; expires_at: string }>(
    "/teams/invite", { method: "POST", body: { email, role }, token },
  );
}

export async function resendInvite(token: string, email: string) {
  return api<{ ok: boolean; email: string; expires_at: string }>(
    "/teams/invite/resend", { method: "POST", body: { email }, token },
  );
}

export async function getInviteInfo(inviteToken: string) {
  // Unauth — used to render the accept-invite landing page.
  return api<{
    email: string; role: "admin" | "member"; team_name: string;
    team_domain: string; expires_at: string;
  }>(`/teams/invite-info?token=${encodeURIComponent(inviteToken)}`);
}

export async function acceptInvite(token: string, inviteToken: string) {
  return api<{ team: TeamInfo; my_role: TeamRole }>(
    "/teams/accept-invite", { method: "POST", body: { token: inviteToken }, token },
  );
}

export async function removeMember(token: string, userId: string) {
  return api<{ ok: boolean; removed_user_id: string }>(
    `/teams/members/${userId}`, { method: "DELETE", token },
  );
}

export async function changeMemberRole(
  token: string, userId: string, role: TeamRole,
) {
  return api<{ ok: boolean; user_id: string; new_role: TeamRole }>(
    `/teams/members/${userId}/role`, { method: "POST", body: { role }, token },
  );
}

export type MemberUsageResponse = {
  user: {
    id: string; email: string; name: string; avatar_url: string;
    tokens_used: number; tokens_limit: number; plan: string;
  };
  breakdown: { agent: string; model: string; input_tokens: number; output_tokens: number; calls: number }[];
  last_30d: { day: string; tokens: number }[];
};

export async function getMemberUsage(token: string, memberId?: string) {
  const q = memberId ? `?member_id=${encodeURIComponent(memberId)}` : "";
  return api<MemberUsageResponse>(`/teams/usage${q}`, { token });
}

// ── Billing (Razorpay) ──────────────────────────────────────────────────

export type PlanSlug = "free" | "pro" | "premium" | "enterprise";

export type PlanInfo = {
  name: string;
  price_inr_per_month: number | null;
  price_usd_per_month?: number;
  tokens_limit: number;
  analyses_limit: number;
  web_searches_limit: number;
  seat_cap: number;
  features: string[];
};

export async function getPlans() {
  return api<{ plans: Record<PlanSlug, PlanInfo> }>("/billing/plans");
}

export type BillingStatus = {
  plan: PlanSlug;
  sub_status: string;
  trial_started_at: string | null;
  trial_ends_at: string | null;
  trial_days_left: number | null;
  admin_override: boolean;
  payg_enabled: boolean;
  opt_out_training: boolean;
  razorpay_customer_id: string | null;
  razorpay_sub_id: string | null;
  tokens_used: number;
  tokens_limit: number;
  analyses_used: number;
  analyses_limit: number;
  web_searches_used: number;
  web_searches_limit: number;
  // Country routing — set by GeoIP at signup, optionally overridden.
  country: string | null;
  billing_country: string | null;
  effective_country: string | null;
  // PayPal one-off period — only set when user paid via PayPal.
  plan_expires_at: string | null;
  plan_days_left: number | null;
};

export async function getBillingStatus(token: string) {
  return api<BillingStatus>("/billing/status", { token });
}

export type UpgradeResponse = {
  plan: PlanSlug;
  sub_status: string;
  razorpay_subscription_id?: string;
  razorpay_customer_id?: string;
  razorpay_key_id?: string;
  checkout_url?: string | null;
  stub?: boolean;
};

export async function startUpgrade(token: string, plan: PlanSlug) {
  return api<UpgradeResponse>("/billing/upgrade", {
    method: "POST", body: { plan }, token,
  });
}

// ── PayPal one-off (non-IN users) ──────────────────────────────────────

export type PayPalOrderResponse = {
  order_id: string;
  amount: number;       // in cents (USD)
  currency: "USD";
  razorpay_key_id: string;
  plan: "pro" | "premium";
};

export async function createPayPalOrder(token: string, plan: "pro" | "premium") {
  return api<PayPalOrderResponse>("/billing/paypal/create-order", {
    method: "POST", body: { plan }, token,
  });
}

export async function verifyPayPalPayment(
  token: string,
  payload: {
    razorpay_payment_id: string;
    razorpay_order_id: string;
    razorpay_signature: string;
  },
) {
  return api<{ plan: "pro" | "premium"; stacked_days: number }>(
    "/billing/paypal/verify-payment",
    { method: "POST", body: payload, token },
  );
}

export async function setBillingCountry(token: string, country: string) {
  // Empty string clears the override (falls back to GeoIP-detected
  // country). Two-letter ISO codes only.
  return api<{ billing_country: string | null }>("/billing/set-country", {
    method: "POST", body: { country: country.toUpperCase() }, token,
  });
}

export async function verifyPayment(
  token: string,
  payload: {
    razorpay_payment_id: string;
    razorpay_subscription_id: string;
    razorpay_signature: string;
  },
) {
  return api<{ plan: PlanSlug; sub_status: string }>("/billing/verify-payment", {
    method: "POST", body: payload, token,
  });
}

export async function cancelSubscription(token: string) {
  return api<{ sub_status: string; cancel_at_cycle_end?: boolean; immediate?: boolean }>(
    "/billing/cancel", { method: "POST", token },
  );
}

export async function togglePayg(token: string, enabled: boolean) {
  return api<{ payg_enabled: boolean }>("/billing/payg/toggle", {
    method: "POST", body: { enabled }, token,
  });
}

export async function toggleTrainingOptOut(token: string, enabled: boolean) {
  return api<{ opt_out_training: boolean }>("/billing/training/toggle", {
    method: "POST", body: { enabled }, token,
  });
}

export type Invoice = {
  kind: "invoice";
  id: string;
  invoice_number: string | null;
  status: "paid" | "issued" | "partially_paid" | "expired" | "cancelled" | string;
  amount: number;        // paise
  amount_paid: number;
  amount_due: number;
  currency: string;
  issued_at: number | null;
  paid_at: number | null;
  short_url: string | null;
  subscription_id: string | null;
  description: string | null;
};

export async function getInvoices(token: string) {
  return api<{ items: Invoice[]; warning?: string }>("/billing/invoices", { token });
}
