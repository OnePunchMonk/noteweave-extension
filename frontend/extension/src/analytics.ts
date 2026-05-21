/**
 * Umami analytics client for the VS Code extension.
 *
 * The extension can't load a <script> tag, so events are POSTed directly to
 * Umami's `/api/send` endpoint. Gated to prod: only fires when the user's
 * `noteweave.serverUrl` points at the production API. All network errors are
 * swallowed — analytics must never block or break the extension.
 */
import * as vscode from 'vscode';
import * as https from 'https';

const UMAMI_HOST = 'analytics.noteweave.io';
const UMAMI_WEBSITE_ID = 'c7b77948-fee9-4a45-9984-e20cff184bfb';
const UMAMI_HOSTNAME = 'extension.noteweave.io';

let anonymousId: string | undefined;
let identifiedUser: { id: string; email?: string; plan?: string; name?: string } | undefined;

function isProd(): boolean {
    const cfg = vscode.workspace.getConfiguration('noteweave');
    // Dev override — lets us verify the Umami pipeline end-to-end from a
    // local extension build without shipping. Off by default so prod
    // installs never accidentally route through localhost telemetry.
    if (cfg.get<boolean>('forceUmami', false)) { return true; }
    const serverUrl = cfg.get<string>('serverUrl', '');
    return /(^|\.)noteweave\.io($|\/)/.test(serverUrl);
}

function getAnonymousId(context: vscode.ExtensionContext): string {
    if (anonymousId) { return anonymousId; }
    const KEY = 'noteweave.analyticsId';
    let stored = context.globalState.get<string>(KEY);
    if (!stored) {
        // Non-PII random id. Used to correlate events for a single install.
        stored = `anon_${Date.now().toString(36)}_${Math.random().toString(36).slice(2, 10)}`;
        context.globalState.update(KEY, stored);
    }
    anonymousId = stored;
    return stored;
}

function send(
    payload: Record<string, unknown>,
    type: 'event' | 'identify' = 'event',
): Promise<void> {
    // Use Node's `https` module directly instead of `fetch`. Reason:
    // undici (Node's fetch) clobbers/normalises the User-Agent header in
    // ways we can't reliably override, and Umami's bot filter rejects any
    // non-browser UA with `{"beep":"boop"}` — the request still gets a 200
    // (so it ticks the realtime visitor counter) but is dropped from
    // persisted analytics. Result: dashboard shows "1 current visitor"
    // but 0 visits/views over the window. Native https honours our UA.
    return new Promise((resolve) => {
        try {
            const body = JSON.stringify({ type, payload });
            const req = https.request({
                hostname: UMAMI_HOST,
                port: 443,
                path: '/api/send',
                method: 'POST',
                headers: {
                    'Content-Type': 'application/json',
                    'Content-Length': Buffer.byteLength(body),
                    // Must look like a browser or Umami's isbot middleware
                    // drops the event.
                    'User-Agent': `Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36 NoteweaveExtension/${vscode.version}`,
                    'Accept': '*/*',
                    'Accept-Language': vscode.env.language || 'en-US',
                },
            }, (res) => {
                // Drain to free the socket. Body is irrelevant on success.
                res.on('data', () => {});
                res.on('end', () => resolve());
            });
            req.on('error', () => resolve()); // swallow — analytics must not break UX
            req.write(body);
            req.end();
        } catch {
            resolve();
        }
    });
}

export function identify(
    context: vscode.ExtensionContext,
    user: { id: string; email?: string; plan?: string; name?: string },
): void {
    identifiedUser = user;
    if (!isProd()) { return; }
    // Push identity to umami so the session resolves in the dashboard's
    // "Profiles" view with name/email/plan, not just an anon UUID.
    void send({
        website: UMAMI_WEBSITE_ID,
        hostname: UMAMI_HOSTNAME,
        // Top-level `id` becomes session.distinct_id; `data` keys land in
        // session_data so the dashboard's Profiles view shows name/email/plan.
        id: user.id,
        data: {
            client: 'vscode_extension',
            ...(user.email ? { email: user.email } : {}),
            ...(user.name ? { name: user.name } : {}),
            ...(user.plan ? { plan: user.plan } : {}),
        },
    }, 'identify');
}

export function clearIdentity(): void {
    identifiedUser = undefined;
}

// Secret keys mirrored from ChatHost.ts — kept in sync deliberately so this
// helper can run before any ChatHost instance exists (activate() hot path).
const _AUTH_TOKEN_SECRET = 'noteweave.authToken';
const _AUTH_TOKEN_FALLBACK = 'noteweave.authTokenFallback';

/**
 * Best-effort: read the cached extension token, verify it server-side, and
 * call identify() if it's still valid. Wired into activate() so returning
 * signed-in users land in Umami with their name from the very first event
 * of every VS Code session — without this, identify() only fired when the
 * sidebar webview booted (i.e. when the user actually opened the panel),
 * leaving most events anonymous.
 *
 * Never throws. Never blocks. Network/token failures fall through silently
 * — analytics must not affect UX.
 */
export async function identifyFromCachedToken(context: vscode.ExtensionContext): Promise<void> {
    if (!isProd()) { return; }
    if (identifiedUser) { return; }   // already identified this process
    try {
        let token: string | undefined;
        try {
            token = await context.secrets.get(_AUTH_TOKEN_SECRET);
        } catch { /* keyring unavailable — fall through to globalState fallback */ }
        if (!token) {
            token = context.globalState.get<string>(_AUTH_TOKEN_FALLBACK) || undefined;
        }
        if (!token) { return; }

        const cfg = vscode.workspace.getConfiguration('noteweave');
        const serverUrl = cfg
            .get<string>('serverUrl', 'https://api.noteweave.io')
            .replace('ws://', 'http://')
            .replace('wss://', 'https://');

        // 4s budget: don't make activate() hang on a slow network. The
        // event_activated track() that fires right after will still go out
        // anonymously if this times out, which is fine — the next ChatHost
        // boot will identify properly.
        const ctrl = new AbortController();
        const timer = setTimeout(() => ctrl.abort(), 4000);
        let resp: Response;
        try {
            resp = await fetch(`${serverUrl}/auth/verify-token`, {
                method: 'POST',
                headers: { 'Authorization': `Bearer ${token}` },
                signal: ctrl.signal,
            });
        } finally {
            clearTimeout(timer);
        }
        if (!resp.ok) { return; }
        const info = await resp.json().catch(() => null) as
            | { valid?: boolean; user_id?: string; email?: string; name?: string; plan?: string }
            | null;
        if (!info || !info.valid || !info.user_id) { return; }
        identify(context, {
            id: info.user_id,
            email: info.email,
            name: info.name,
            plan: info.plan,
        });
    } catch {
        // Best-effort. Any failure → returning user just stays anonymous for
        // this session, same as today's behavior.
    }
}

export function track(
    context: vscode.ExtensionContext,
    event: string,
    data?: Record<string, unknown>,
): void {
    if (!isProd()) { return; }

    const id = identifiedUser?.id ?? getAnonymousId(context);
    const payload: Record<string, unknown> = {
        website: UMAMI_WEBSITE_ID,
        hostname: UMAMI_HOSTNAME,
        screen: '0x0',
        language: vscode.env.language || 'en-US',
        url: `/${event}`,
        name: event,
        // Top-level `id` becomes session.distinct_id in umami so the event
        // is attributable to a real person (post-login) or a stable anon
        // install id.
        id,
        data: {
            ...(data || {}),
            client: 'vscode_extension',
            user_id: id,
            ...(identifiedUser?.email ? { email: identifiedUser.email } : {}),
            ...(identifiedUser?.name ? { name: identifiedUser.name } : {}),
            ...(identifiedUser?.plan ? { plan: identifiedUser.plan } : {}),
            vscode_version: vscode.version,
        },
    };

    // Fire and forget.
    void send(payload);
}
