/**
 * Umami analytics client for the VS Code extension.
 *
 * The extension can't load a <script> tag, so events are POSTed directly to
 * Umami's `/api/send` endpoint. Gated to prod: only fires when the user's
 * `noteweave.serverUrl` points at the production API. All network errors are
 * swallowed — analytics must never block or break the extension.
 */
import * as vscode from 'vscode';

const UMAMI_HOST = 'https://analytics.noteweave.io';
const UMAMI_WEBSITE_ID = 'c7b77948-fee9-4a45-9984-e20cff184bfb';
const UMAMI_HOSTNAME = 'extension.noteweave.io';

let anonymousId: string | undefined;
let identifiedUser: { id: string; email?: string; plan?: string; name?: string } | undefined;

function isProd(): boolean {
    const serverUrl = vscode.workspace
        .getConfiguration('noteweave')
        .get<string>('serverUrl', '');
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

async function send(
    payload: Record<string, unknown>,
    type: 'event' | 'identify' = 'event',
): Promise<void> {
    try {
        // Umami's bot filter rejects non-browser User-Agent strings (returns
        // {"beep":"boop"} and drops the event). Send a browser-shaped UA so
        // events land; the real provenance is carried in payload.data.client
        // and payload.hostname (= extension.noteweave.io).
        await fetch(`${UMAMI_HOST}/api/send`, {
            method: 'POST',
            headers: {
                'Content-Type': 'application/json',
                'User-Agent': `Mozilla/5.0 (compatible; NoteweaveExtension/${vscode.version})`,
            },
            body: JSON.stringify({ type, payload }),
        });
    } catch {
        // Swallow — analytics failures must not affect UX.
    }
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
