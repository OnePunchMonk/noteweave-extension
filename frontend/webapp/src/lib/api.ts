const API_URL = process.env.NEXT_PUBLIC_API_URL || "http://localhost:7432";

type FetchOptions = {
  method?: string;
  body?: unknown;
  token?: string;
};

// ── In-memory cache ───────────────────────────────────────────────────────────
// Keyed by "<token_prefix>:<path>" so different users never share entries.
// Each entry stores the resolved value + expiry timestamp.

type CacheEntry<T> = { value: T; expiresAt: number };
const _cache = new Map<string, CacheEntry<unknown>>();

// TTLs by route prefix (ms). Shorter = fresher, longer = fewer round-trips.
const TTL: Record<string, number> = {
  "/workspaces":              30_000,   // workspace list — rarely changes
  "/chats/":                  15_000,   // artifact/message lists per chat
  "/users/me/usage":          60_000,   // token usage — fine to lag 1 min
  "/users/me/sessions":       20_000,
  "/users/me":                30_000,   // profile
  "/billing/status":          60_000,
  "/billing/plans":          300_000,   // plan options — very stable
  "/org/status":              30_000,
  "/teams/me":                30_000,
  "/teams/usage":             30_000,
  "/users/me/tokens":         20_000,
  "/users/me/activity":       60_000,
  "/users/me/extension-status": 15_000,
  "/auth/verify-token":       60_000,
  "/api/byok":                30_000,
};

function ttlFor(path: string): number {
  for (const prefix of Object.keys(TTL)) {
    if (path.startsWith(prefix)) return TTL[prefix];
  }
  return 0; // 0 = no cache
}

// Token prefix: first 8 chars of the bearer token — enough to namespace
// per-user without storing the full token in a Map key.
function cacheKey(token: string | undefined, path: string): string {
  return `${(token ?? "").slice(0, 8)}:${path}`;
}

function cacheGet<T>(token: string | undefined, path: string): T | undefined {
  const k = cacheKey(token, path);
  const entry = _cache.get(k) as CacheEntry<T> | undefined;
  if (!entry) return undefined;
  if (Date.now() > entry.expiresAt) { _cache.delete(k); return undefined; }
  return entry.value;
}

function cacheSet<T>(token: string | undefined, path: string, value: T): void {
  const ttl = ttlFor(path);
  if (ttl <= 0) return;
  _cache.set(cacheKey(token, path), { value, expiresAt: Date.now() + ttl });
}

// Invalidate all cache entries whose key contains any of the given path segments.
// E.g. invalidating "/workspaces/abc/chats" also kills "/workspaces/abc/chats/search".
function invalidate(token: string | undefined, ...pathSegments: string[]): void {
  const prefix = (token ?? "").slice(0, 8);
  for (const [k] of _cache) {
    if (!k.startsWith(prefix)) continue;
    if (pathSegments.some(seg => k.includes(seg))) _cache.delete(k);
  }
}

// ── Core fetch wrapper ────────────────────────────────────────────────────────

async function api<T = unknown>(path: string, opts: FetchOptions = {}): Promise<T> {
  const method = opts.method || "GET";
  const isRead = method === "GET";

  // Return cached value for GET requests
  if (isRead) {
    const cached = cacheGet<T>(opts.token, path);
    if (cached !== undefined) return cached;
  }

  const headers: Record<string, string> = { "Content-Type": "application/json" };
  if (opts.token) headers["Authorization"] = `Bearer ${opts.token}`;

  const res = await fetch(`${API_URL}${path}`, {
    method,
    headers,
    body: opts.body ? JSON.stringify(opts.body) : undefined,
  });

  if (!res.ok) {
    const text = await res.text();
    throw new Error(text || `${res.status} ${res.statusText}`);
  }

  const data = await res.json() as T;

  if (isRead) {
    cacheSet(opts.token, path, data);
  } else {
    // Mutating call — bust all related cache entries
    _invalidateForMutation(opts.token, path);
  }

  return data;
}

// Derive which cache keys to evict based on the mutated path.
function _invalidateForMutation(token: string | undefined, path: string): void {
  // /workspaces/* mutations → bust workspace list + the specific workspace
  if (path.startsWith("/workspaces")) {
    const wsMatch = path.match(/\/workspaces\/([^/]+)/);
    const wsId = wsMatch?.[1];
    // Always bust workspace list
    invalidate(token, "/workspaces");
    if (wsId && !["chats", "assets"].some(s => path.includes(s))) return;
    // Chat mutations → bust chat list + search + messages + artifacts for that workspace
    if (path.includes("/chats")) {
      const chatMatch = path.match(/\/chats\/([^/]+)/);
      const chatId = chatMatch?.[1];
      invalidate(token, "/workspaces", "/chats/");
      if (chatId) invalidate(token, chatId);
    }
    // Asset mutations
    if (path.includes("/assets")) invalidate(token, "/assets", "/workspaces");
    return;
  }
  // /chats/{id}/artifacts/* → bust artifact list + specific artifact + messages
  if (path.startsWith("/chats/")) {
    const chatMatch = path.match(/\/chats\/([^/]+)/);
    const chatId = chatMatch?.[1];
    if (chatId) invalidate(token, chatId, "/chats/");
    return;
  }
  // /users/me/* → bust profile, usage, tokens, activity
  if (path.startsWith("/users/me")) {
    invalidate(token, "/users/me");
    return;
  }
  // /billing/* → bust billing status (plan changes, payment, cancel)
  if (path.startsWith("/billing")) {
    invalidate(token, "/billing/status", "/billing/plans", "/users/me");
    return;
  }
  // /org/* → bust org status + profile (token limit changes)
  if (path.startsWith("/org")) {
    invalidate(token, "/org/status", "/auth/verify-token", "/users/me");
    return;
  }
  // /teams/* → bust team data
  if (path.startsWith("/teams")) {
    invalidate(token, "/teams/");
    return;
  }
  // /api/byok → bust byok status
  if (path.startsWith("/api/byok")) {
    invalidate(token, "/api/byok");
    return;
  }
  // /auth/verify-token POST → bust cached token verification
  if (path.startsWith("/auth")) {
    invalidate(token, "/auth/verify-token");
  }
}

// ── Auth (JWT → backend verification) ───────────────────────────────────

export async function verifyToken(token: string) {
  return api<{
    valid: boolean; user_id: string; email: string; plan: string;
    name: string; organization: string; email_verified: boolean;
    tokens_used: number; tokens_limit: number;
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
  country: string | null;
  billing_country: string | null;
  effective_country: string | null;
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
  amount: number;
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
  amount: number;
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

// ── Research IDE sessions ────────────────────────────────────────────────────

export type ResearchSession = {
  session_id: string;
  title: string;
  status: string;
  current_agent: string;
  pipeline_active: boolean;
  created_at: number;
};

export async function getResearchSessions(token: string, limit = 50) {
  return api<{ sessions: ResearchSession[] }>(`/users/me/sessions?limit=${limit}`, { token });
}

// ── BYOK ─────────────────────────────────────────────────────────────────────

export type ByokStatus = {
  use_platform_keys: boolean;
  openai: boolean;
  anthropic: boolean;
  s2: boolean;
};

export async function getByokStatus(token: string) {
  return api<ByokStatus>("/api/byok", { token });
}

export async function saveByok(
  token: string,
  payload: {
    use_platform_keys: boolean;
    openai_api_key?: string;
    anthropic_api_key?: string;
    s2_api_key?: string;
  }
) {
  return api<ByokStatus>("/api/byok", { method: "POST", body: payload, token });
}

// ── Workspaces ────────────────────────────────────────────────────────────────

export type Workspace = {
  id: string;
  name: string;
  description?: string | null;
  created_at: string;
  updated_at: string;
};

export async function listWorkspaces(token: string) {
  return api<{ workspaces: Workspace[] }>("/workspaces", { token });
}

export async function createWorkspace(token: string, name: string, description?: string) {
  return api<Workspace>("/workspaces", { method: "POST", body: { name, description }, token });
}

export async function renameWorkspace(token: string, id: string, name: string) {
  return api<Workspace>(`/workspaces/${id}`, { method: "PATCH", body: { name }, token });
}

export async function deleteWorkspace(token: string, id: string) {
  return api<{ ok: boolean }>(`/workspaces/${id}`, { method: "DELETE", token });
}

// ── Chats ─────────────────────────────────────────────────────────────────────

export type Chat = {
  id: string;
  workspace_id: string;
  session_id: string | null;
  title: string | null;
  created_at: string;
  updated_at: string;
};

export async function listChats(token: string, workspaceId: string) {
  return api<{ chats: Chat[] }>(`/workspaces/${workspaceId}/chats`, { token });
}

export async function createChat(token: string, workspaceId: string, opts?: { title?: string; session_id?: string }) {
  return api<Chat>(`/workspaces/${workspaceId}/chats`, { method: "POST", body: opts ?? {}, token });
}

export async function updateChat(token: string, workspaceId: string, chatId: string, patch: { title?: string; session_id?: string }) {
  return api<Chat>(`/workspaces/${workspaceId}/chats/${chatId}`, { method: "PATCH", body: patch, token });
}

export async function deleteChat(token: string, workspaceId: string, chatId: string) {
  return api<{ ok: boolean }>(`/workspaces/${workspaceId}/chats/${chatId}`, { method: "DELETE", token });
}

export async function getChatBySession(token: string, sessionId: string) {
  return api<Chat>(`/sessions/${sessionId}/chat`, { token });
}

export type ChatSearchResult = {
  id: string;
  session_id: string | null;
  title: string | null;
  updated_at: string;
  snippet: string | null;
};

export async function searchChats(token: string, workspaceId: string, q: string) {
  // Search results are never cached — always fresh
  return api<{ results: ChatSearchResult[] }>(
    `/workspaces/${workspaceId}/chats/search?q=${encodeURIComponent(q)}`,
    { token },
  );
}

// ── Artifacts ─────────────────────────────────────────────────────────────────

export type ArtifactMeta = {
  id: number;
  slug: string;
  title: string | null;
  artifact_type: "markdown" | "html" | "json" | "pdf" | "text" | string;
  content_length: number | null;
  file_size: number | null;
  created_at: string;
  updated_at: string;
};

export type ArtifactFull = ArtifactMeta & {
  text_content: string | null;
  file_path: string | null;
};

export type ChatMessage = {
  role: "user" | "assistant";
  agent: string | null;
  content: string;
  metadata: Record<string, unknown>;
  created_at: string;
};

export async function listMessages(token: string, chatId: string) {
  return api<{ messages: ChatMessage[] }>(`/chats/${chatId}/messages`, { token });
}

export async function listArtifacts(token: string, chatId: string) {
  return api<{ artifacts: ArtifactMeta[] }>(`/chats/${chatId}/artifacts`, { token });
}

export async function getArtifact(token: string, chatId: string, slug: string) {
  return api<ArtifactFull>(`/chats/${chatId}/artifacts/${slug}`, { token });
}

export async function deleteArtifact(token: string, chatId: string, slug: string) {
  return api<{ ok: boolean }>(`/chats/${chatId}/artifacts/${slug}`, { method: "DELETE", token });
}

export async function upsertArtifact(
  token: string,
  chatId: string,
  slug: string,
  body: { title?: string; artifact_type?: string; text_content?: string; session_id?: string },
) {
  return api<ArtifactMeta>(`/chats/${chatId}/artifacts/${slug}`, {
    method: "PUT",
    body: { slug, ...body },
    token,
  });
}

// ── Assets ────────────────────────────────────────────────────────────────────

export type AssetType = "paper" | "dataset" | "image" | "doc" | "other";
export type SafetyStatus = "pending" | "safe" | "blocked" | "skipped";

export type WorkspaceAsset = {
  id: number;
  name: string;
  asset_type: AssetType;
  mime_type: string;
  file_size: number;
  safety_status: SafetyStatus;
  safety_reason?: string | null;
  text_length?: number | null;
  created_at: string;
  updated_at: string;
};

export async function listAssets(token: string, workspaceId: string) {
  return api<{ assets: WorkspaceAsset[] }>(`/workspaces/${workspaceId}/assets`, { token });
}

export async function uploadAsset(token: string, workspaceId: string, file: File) {
  const form = new FormData();
  form.append("file", file);
  const res = await fetch(`${API_URL}/workspaces/${workspaceId}/assets/upload`, {
    method: "POST",
    headers: { Authorization: `Bearer ${token}` },
    body: form,
  });
  if (!res.ok) {
    const text = await res.text();
    throw new Error(text || `${res.status}`);
  }
  const data = await res.json() as WorkspaceAsset;
  // Bust asset list cache for this workspace
  invalidate(token, workspaceId, "/assets");
  return data;
}

export async function deleteAsset(token: string, workspaceId: string, assetId: number) {
  return api<{ ok: boolean }>(`/workspaces/${workspaceId}/assets/${assetId}`, { method: "DELETE", token });
}

export function assetContentUrl(workspaceId: string, assetId: number) {
  return `${API_URL}/workspaces/${workspaceId}/assets/${assetId}/content`;
}
