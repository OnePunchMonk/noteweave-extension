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

// ── Auth (Clerk JWT → backend verification) ──────────────────────────────

export async function verifyToken(token: string) {
  return api<{
    valid: boolean; user_id: string; email: string; plan: string;
    name: string; organization: string; email_verified: boolean;
    tokens_used: number; tokens_limit: number;
  }>("/auth/verify-token", { method: "POST", token });
}

// ── Users ────────────────────────────────────────────────────────────────

export async function getProfile(token: string) {
  return api<{
    user_id: string; email: string; name: string; avatar_url: string;
    organization: string; plan: string; email_verified: boolean;
    tokens_used: number; tokens_limit: number; created_at: string;
  }>("/users/me", { token });
}

export async function getUsage(token: string) {
  return api<{
    tokens_used: number; tokens_limit: number; remaining: number;
    breakdown: { agent: string; model: string; input_tokens: number; output_tokens: number; calls: number }[];
  }>("/users/me/usage", { token });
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
  return api<{ token: string; name: string; message: string }>(
    "/users/me/tokens", { method: "POST", body: { name }, token },
  );
}

export async function listTokens(token: string) {
  return api<{ tokens: { id: string; name: string; created_at: string; last_used_at: string | null }[] }>(
    "/users/me/tokens", { token },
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
