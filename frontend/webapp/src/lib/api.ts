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
