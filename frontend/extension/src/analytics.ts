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
let identifiedUser: { id: string; email?: string; plan?: string } | undefined;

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

async function send(payload: Record<string, unknown>): Promise<void> {
    try {
        await fetch(`${UMAMI_HOST}/api/send`, {
            method: 'POST',
            headers: {
                'Content-Type': 'application/json',
                'User-Agent': `NoteweaveExtension/${vscode.version}`,
            },
            body: JSON.stringify({ type: 'event', payload }),
        });
    } catch {
        // Swallow — analytics failures must not affect UX.
    }
}

export function identify(user: { id: string; email?: string; plan?: string }): void {
    identifiedUser = user;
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
        data: {
            ...(data || {}),
            user_id: id,
            ...(identifiedUser?.email ? { email: identifiedUser.email } : {}),
            ...(identifiedUser?.plan ? { plan: identifiedUser.plan } : {}),
            vscode_version: vscode.version,
        },
    };

    // Fire and forget.
    void send(payload);
}
