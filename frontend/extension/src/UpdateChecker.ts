/**
 * UpdateChecker — show "Update available" on forks that don't get marketplace updates.
 *
 * VS Code's marketplace handles auto-updates natively, so users there are
 * always current. Cursor, Windsurf, VSCodium, code-server etc. installed
 * the extension via a `curl ... && <ide> --install-extension` one-liner
 * from the marketing site, with no update channel after that.
 *
 * Flow on extension activate:
 *   1. Read installed version from package.json (compiled in).
 *   2. If host uriScheme is in marketplace_schemes returned by the backend,
 *      bail — VS Code handles it.
 *   3. Fetch /extension/latest from `noteweave.serverUrl`. Cache the
 *      response in globalState for 24h so we don't poll on every activate.
 *   4. If latest > installed, show a non-blocking info notification:
 *        "Noteweave 0.2.33 is available. [Show update command] [Later]
 *         [Don't remind for 0.2.33]"
 *   5. "Show update command" opens a tiny webview with the right curl
 *      one-liner for this fork + a copy button.
 *
 * Deliberately does NOT auto-run the curl. Running a self-overwrite from
 * inside the live extension is a recipe for half-installed states.
 */

import * as vscode from 'vscode';
import { track } from './analytics';

type LatestResponse = {
    version: string;
    vsix_url: string;
    changelog_url: string;
    marketplace_schemes: string[];
    install_commands: Record<string, string>;
};

type CachedLatest = {
    fetched_at: number;       // epoch ms
    data: LatestResponse;
};

const CACHE_KEY = 'noteweave.latestExtensionMeta';
const SUPPRESS_PREFIX = 'noteweave.updateSuppressedFor.';   // + version → boolean
const CACHE_TTL_MS = 24 * 60 * 60 * 1000;                   // 24h

/** Public entry. Call once from activate(). Async + non-blocking; never throws. */
export async function checkForExtensionUpdate(
    context: vscode.ExtensionContext,
): Promise<void> {
    try {
        const installed = installedVersion(context);
        if (!installed) return;

        // Don't nag VS Code users — marketplace handles them. Quick local
        // check first to avoid an unnecessary network call.
        const uriScheme = (vscode.env && vscode.env.uriScheme) || '';
        if (uriScheme === 'vscode' || uriScheme === 'vscode-insiders') {
            return;
        }

        // If the user is pointing at a non-prod serverUrl (localhost during
        // dev, a staging host, etc.), skip the check entirely. A dev VSIX
        // being told "0.2.33 is live" by their own localhost backend is
        // confusing, not helpful.
        const serverUrl = vscode.workspace
            .getConfiguration('noteweave')
            .get<string>('serverUrl', '');
        if (!/^https:\/\/api\.noteweave\.io(\/|$)/.test(serverUrl)) {
            return;
        }

        const latest = await fetchLatestCached(context, serverUrl);
        if (!latest) return;

        // Backend can also tell us "this scheme uses a marketplace" —
        // belt-and-suspenders.
        if (latest.marketplace_schemes.includes(uriScheme)) return;

        if (!isNewer(latest.version, installed)) return;

        // User clicked "Don't remind for X" before; skip.
        const suppressed = context.globalState.get<boolean>(
            SUPPRESS_PREFIX + latest.version,
        );
        if (suppressed) return;

        await promptUpdate(context, installed, latest, uriScheme);
    } catch (err) {
        // Update checks must never block the extension or surface errors to the
        // user. A failed check is a no-op.
        console.warn('[NW][UpdateChecker] check failed:', err);
    }
}

function installedVersion(context: vscode.ExtensionContext): string | null {
    const pkg = context.extension?.packageJSON;
    if (!pkg || typeof pkg.version !== 'string') return null;
    return pkg.version;
}

async function fetchLatestCached(
    context: vscode.ExtensionContext,
    serverUrl: string,
): Promise<LatestResponse | null> {
    const cached = context.globalState.get<CachedLatest>(CACHE_KEY);
    if (cached && Date.now() - cached.fetched_at < CACHE_TTL_MS) {
        return cached.data;
    }

    try {
        const url = serverUrl.replace(/\/$/, '') + '/extension/latest';
        const ctrl = new AbortController();
        const timer = setTimeout(() => ctrl.abort(), 5000);
        const res = await fetch(url, { signal: ctrl.signal });
        clearTimeout(timer);
        if (!res.ok) return null;
        const data = (await res.json()) as LatestResponse;
        if (!data?.version) return null;
        await context.globalState.update(CACHE_KEY, {
            fetched_at: Date.now(),
            data,
        } as CachedLatest);
        return data;
    } catch {
        // Network failure: fall back to whatever's in cache (even if stale)
        // rather than show nothing forever.
        return cached?.data ?? null;
    }
}

/** Strict 3-part semver compare. Returns true if `latest > installed`. */
function isNewer(latest: string, installed: string): boolean {
    const a = latest.split('.').map(Number);
    const b = installed.split('.').map(Number);
    for (let i = 0; i < 3; i++) {
        const av = a[i] ?? 0;
        const bv = b[i] ?? 0;
        if (Number.isNaN(av) || Number.isNaN(bv)) return false;
        if (av > bv) return true;
        if (av < bv) return false;
    }
    return false;
}

async function promptUpdate(
    context: vscode.ExtensionContext,
    installed: string,
    latest: LatestResponse,
    uriScheme: string,
): Promise<void> {
    track(context, 'update_prompt_shown', {
        installed,
        latest: latest.version,
        host: uriScheme,
    });

    const choice = await vscode.window.showInformationMessage(
        `Noteweave ${latest.version} is available (you have ${installed}).`,
        'Show update command',
        'Changelog',
        `Don't remind for ${latest.version}`,
    );

    if (choice === 'Show update command') {
        track(context, 'update_prompt_accepted', {
            installed,
            latest: latest.version,
            host: uriScheme,
        });
        showUpdateCommandPanel(context, latest, uriScheme);
    } else if (choice === 'Changelog') {
        track(context, 'update_prompt_changelog', { latest: latest.version });
        void vscode.env.openExternal(vscode.Uri.parse(latest.changelog_url));
        // Re-show the prompt next activate; user didn't explicitly accept.
    } else if (choice?.startsWith("Don't remind")) {
        track(context, 'update_prompt_suppressed', { latest: latest.version });
        await context.globalState.update(SUPPRESS_PREFIX + latest.version, true);
    } else {
        // Dismissed without choosing — re-prompt next activate.
        track(context, 'update_prompt_dismissed', { latest: latest.version });
    }
}

function showUpdateCommandPanel(
    context: vscode.ExtensionContext,
    latest: LatestResponse,
    uriScheme: string,
): void {
    const cmd =
        latest.install_commands[uriScheme] ??
        latest.install_commands['default'] ??
        '';

    const panel = vscode.window.createWebviewPanel(
        'noteweaveUpdate',
        `Update Noteweave to ${latest.version}`,
        vscode.ViewColumn.Active,
        { enableScripts: true, retainContextWhenHidden: false },
    );
    panel.webview.html = renderUpdatePanel(latest.version, cmd, uriScheme);

    panel.webview.onDidReceiveMessage((msg) => {
        if (msg?.type === 'copy') {
            void vscode.env.clipboard.writeText(cmd);
            void vscode.window.showInformationMessage(
                'Update command copied. Paste it into a terminal outside this editor, then reload the window when done.',
            );
            track(context, 'update_command_copied', {
                latest: latest.version,
                host: uriScheme,
            });
        } else if (msg?.type === 'openTerminal') {
            // Optional convenience: open an integrated terminal AND drop the
            // command in. User still presses Enter — they're in control.
            const term = vscode.window.createTerminal('Noteweave update');
            term.show(true);
            term.sendText(cmd, false);
            track(context, 'update_command_sent_to_terminal', {
                latest: latest.version,
                host: uriScheme,
            });
        }
    });
}

/** Inline HTML — no external dependencies. */
function renderUpdatePanel(version: string, cmd: string, uriScheme: string): string {
    const safeCmd = cmd
        .replace(/&/g, '&amp;')
        .replace(/</g, '&lt;')
        .replace(/>/g, '&gt;');
    return `<!doctype html>
<html>
<head>
  <meta charset="utf-8" />
  <meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline';" />
  <style>
    body {
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;
      color: var(--vscode-foreground);
      background: var(--vscode-editor-background);
      padding: 28px 32px; max-width: 720px;
    }
    h1 { font-size: 18px; margin: 0 0 6px 0; font-weight: 600; }
    p { font-size: 13px; line-height: 1.5; color: var(--vscode-descriptionForeground); margin: 0 0 16px 0; }
    .host-tag {
      display: inline-block; font-size: 11px; padding: 2px 8px;
      border: 1px solid var(--vscode-panel-border); border-radius: 10px;
      color: var(--vscode-descriptionForeground); margin-left: 6px;
    }
    .cmd-wrap {
      background: var(--vscode-textCodeBlock-background, rgba(127,127,127,0.1));
      border: 1px solid var(--vscode-panel-border, rgba(127,127,127,0.3));
      border-radius: 6px; padding: 14px 16px; margin: 16px 0;
      font-family: var(--vscode-editor-font-family), Menlo, monospace;
      font-size: 12.5px; word-break: break-all; white-space: pre-wrap;
    }
    .actions { display: flex; gap: 8px; flex-wrap: wrap; }
    button {
      background: var(--vscode-button-background);
      color: var(--vscode-button-foreground);
      border: none; padding: 8px 14px; border-radius: 4px;
      font-size: 13px; cursor: pointer;
    }
    button.secondary {
      background: transparent; color: var(--vscode-foreground);
      border: 1px solid var(--vscode-panel-border);
    }
    button:hover { opacity: 0.9; }
    .note {
      margin-top: 24px; font-size: 12px;
      color: var(--vscode-descriptionForeground);
      border-top: 1px solid var(--vscode-panel-border); padding-top: 14px;
    }
  </style>
</head>
<body>
  <h1>Update Noteweave to ${version} <span class="host-tag">${uriScheme}</span></h1>
  <p>Run this command in your terminal to install the latest VSIX, then reload the window.</p>
  <div class="cmd-wrap" id="cmd">${safeCmd}</div>
  <div class="actions">
    <button id="copy">Copy command</button>
    <button id="terminal" class="secondary">Open terminal &amp; paste</button>
  </div>
  <div class="note">
    After the command finishes, run "Developer: Reload Window" from the Command Palette
    (⇧⌘P / Ctrl+Shift+P) so the new version takes effect.
  </div>
  <script>
    const vscode = acquireVsCodeApi();
    document.getElementById('copy').addEventListener('click', () => {
      vscode.postMessage({ type: 'copy' });
    });
    document.getElementById('terminal').addEventListener('click', () => {
      vscode.postMessage({ type: 'openTerminal' });
    });
  </script>
</body>
</html>`;
}
