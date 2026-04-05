import * as vscode from 'vscode';
import * as path from 'path';
import { AgentClient, BackendMessage } from './AgentClient';

const SECRET_TOKEN = 'noteweave.authToken';

export class SidebarProvider implements vscode.WebviewViewProvider {
    private view?: vscode.WebviewView;
    private client?: AgentClient;
    private _chatHistory: { role: string; content: string }[] = [];
    private _terminal?: vscode.Terminal;

    constructor(private readonly context: vscode.ExtensionContext) {}

    resolveWebviewView(webviewView: vscode.WebviewView): void {
        this.view = webviewView;

        webviewView.webview.options = {
            enableScripts: true,
            localResourceRoots: [
                vscode.Uri.file(path.join(this.context.extensionPath, 'media')),
            ],
        };

        webviewView.webview.html = this._getHtml(webviewView.webview);

        webviewView.webview.onDidReceiveMessage(async (msg) => {
            switch (msg.type) {
                case 'ready': {
                    let token: string | null = await this._getToken() || null;
                    if (!token) {
                        // Auto-prompt login on first use
                        token = await this._loginFlow();
                    }
                    if (token) {
                        await this._initClient();
                    } else {
                        this._postToWebview({ type: 'error', message: 'Login required. Click 🔑 to sign in.' });
                    }
                    break;
                }

                case 'userMessage': {
                    if (!this.client) {
                        this._postToWebview({ type: 'error', message: 'Not connected. Click 🔑 to log in first.' });
                        this._postToWebview({ type: 'chat_done' });
                        break;
                    }
                    // Read @-mentioned files for any path
                    let messageWithFiles = msg.text;
                    const files: string[] = msg.context_files ?? [];
                    if (files.length > 0) {
                        const wp = vscode.workspace.workspaceFolders?.[0]?.uri.fsPath ?? '';
                        const parts: string[] = [];
                        for (const rel of files.slice(0, 6)) {
                            try {
                                const uri = vscode.Uri.file(path.join(wp, rel));
                                const bytes = await vscode.workspace.fs.readFile(uri);
                                const content = Buffer.from(bytes).toString('utf-8').slice(0, 4000);
                                parts.push(`### ${rel}\n\`\`\`\n${content}\n\`\`\``);
                            } catch { /* skip */ }
                        }
                        if (parts.length > 0) {
                            messageWithFiles = `Attached files:\n\n${parts.join('\n\n')}\n\n---\n\n${msg.text}`;
                        }
                    }

                    const agent = msg.target_agent ?? 'auto';

                    if (this.client?.isPipelineActive && agent === 'auto') {
                        // Pipeline running + auto mode → send as user answer to current agent
                        this.client.sendUserAnswer(messageWithFiles);
                    } else if (agent !== 'auto') {
                        // Specific agent selected → direct call (skip orchestrator)
                        // Works whether pipeline is active or not
                        await this.client?.runPipeline(`[DIRECT:${agent}] ${messageWithFiles}`);
                    } else {
                        // auto + no active pipeline → orchestrator decides
                        await this.client?.runPipeline(messageWithFiles);
                    }
                    break;
                }

                case 'list_files_request': {
                    const exclude = '{**/node_modules/**,**/.git/**,**/dist/**,**/__pycache__/**,**/*.pyc}';
                    const uris = await vscode.workspace.findFiles('**/*', exclude, 400);
                    const files = uris.map(u => vscode.workspace.asRelativePath(u)).sort();
                    this._postToWebview({ type: 'files_list', files });
                    break;
                }

                case 'approve':
                    this.client?.sendApproval('approve');
                    break;

                case 'cycle':
                    this.client?.sendApproval('cycle');
                    break;

                case 'stop_pipeline':
                    this.client?.sendStop();
                    break;

                // User answers an ask_user question from an agent
                case 'user_answer':
                    this.client?.sendUserAnswer(msg.text);
                    break;

                case 'login': {
                    const token = await this._loginFlow();
                    if (token) {
                        this._postToWebview({ type: 'login_success' });
                        await this._initClient();
                    }
                    break;
                }
            }
        });

        webviewView.onDidDispose(() => {
            this.client?.disconnect();
            this.client = undefined;
        });
    }

    // ── Auth ─────────────────────────────────────────────────────────────────

    private async _getToken(): Promise<string> {
        return (await this.context.secrets.get(SECRET_TOKEN)) ?? '';
    }

    private async _loginFlow(): Promise<string | null> {
        const config = vscode.workspace.getConfiguration('noteweave');
        const serverUrl: string = config.get('serverUrl', 'http://localhost:7432')
            .replace('ws://', 'http://').replace('wss://', 'https://');

        const email = await vscode.window.showInputBox({ prompt: 'NoteWeave email', placeHolder: 'you@example.com' });
        if (!email) { return null; }

        const password = await vscode.window.showInputBox({ prompt: 'Password', password: true });
        if (!password) { return null; }

        try {
            // Try login first, then signup
            let resp = await fetch(`${serverUrl}/auth/login`, {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ email, password }),
            });

            if (resp.status === 404) {
                // User doesn't exist — signup
                resp = await fetch(`${serverUrl}/auth/signup`, {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ email, password }),
                });
            }

            if (resp.ok) {
                const data = await resp.json() as { token: string; plan: string };
                const token = data.token;
                await this.context.secrets.store(SECRET_TOKEN, token);
                vscode.window.showInformationMessage(`Logged in as ${email} (${data.plan} plan)`);
                return token;
            } else {
                const err = await resp.text();
                vscode.window.showErrorMessage(`Login failed: ${err}`);
                return null;
            }
        } catch (e) {
            vscode.window.showErrorMessage(`Cannot reach server: ${e}`);
            return null;
        }
    }

    // ── Client init ──────────────────────────────────────────────────────────

    private async _initClient(): Promise<void> {
        const workspaceFolders = vscode.workspace.workspaceFolders;
        if (!workspaceFolders?.length) {
            this._postToWebview({ type: 'error', message: 'Open a workspace folder first.' });
            return;
        }

        let token = await this._getToken();
        if (!token) {
            this._postToWebview({ type: 'needs_login' });
            return;
        }

        const config = vscode.workspace.getConfiguration('noteweave');
        const serverUrl: string = config.get('serverUrl', 'ws://localhost:7432');
        // Convert to HTTP for REST calls
        const httpUrl = serverUrl.replace('ws://', 'http://').replace('wss://', 'https://');
        const workspacePath = workspaceFolders[0].uri.fsPath;

        this.client?.disconnect();
        this._chatHistory = [];
        this.client = new AgentClient(
            (msg) => this._postToWebview(msg),
            workspacePath,
            httpUrl,
            token,
            (command, cwd) => this._runInTerminal(command, cwd, workspacePath),
        );

        // Health check via HTTP (same as CLI)
        const status = await this.client.health();
        if (status === 'unreachable') {
            this._postToWebview({ type: 'error', message: 'Server not reachable. Start the backend.' });
            return;
        }
        this._postToWebview({ type: 'ws_status', state: 'connected' });
    }

    // ── Terminal execution ─────────────────────────────────────────────────

    private async _runInTerminal(
        command: string,
        cwd: string,
        workspacePath: string,
    ): Promise<{ stdout: string; stderr: string; exit_code: number }> {
        // Create or reuse terminal with NoteWeave branding
        if (!this._terminal || this._terminal.exitStatus !== undefined) {
            this._terminal = vscode.window.createTerminal({
                name: '🔬 NoteWeave Agent',
                cwd: workspacePath,
                shellPath: '/bin/bash',
                iconPath: new vscode.ThemeIcon('beaker'),
                message: '── NoteWeave Agent Terminal ── Commands run here are controlled by the AI agent.',
            });
            this._terminal.sendText('export PS1="\\[\\e[36m\\]🔬 NoteWeave\\[\\e[0m\\] $ "');
            this._terminal.sendText(`cd "${workspacePath}"`);
        }
        this._terminal.show(false); // Show terminal panel but don't steal focus

        // Run in terminal — capture output via temp file while showing clean output
        // The user sees: a header line + the command output live
        // Plumbing (cd, redirect, exit capture) is hidden
        const tmpFile = `/tmp/nw_cmd_${Date.now()}.out`;
        const effectiveCwd = cwd || workspacePath;

        // Show a clean header, then run the command with output captured to both terminal and file
        const wrappedCmd = [
            `printf "\\n\\e[2m─── \\e[0m\\e[33m▶ ${command.replace(/"/g, '\\"').replace(/\n/g, ' ').slice(0, 120)}\\e[0m\\n"`,
            `( cd "${effectiveCwd}" && { ${command} ; } 2>&1 | tee "${tmpFile}" ; echo "__NW_EXIT_\${PIPESTATUS[0]}__" >> "${tmpFile}" )`,
        ].join(' && ');

        this._terminal.sendText(wrappedCmd);

        // Poll temp file for completion
        const fs = await import('fs');
        const startTime = Date.now();
        const timeout = 300_000; // 5 minutes

        return new Promise((resolve) => {
            const poll = setInterval(() => {
                try {
                    if (fs.existsSync(tmpFile)) {
                        const content = fs.readFileSync(tmpFile, 'utf-8');
                        if (content.includes('__NW_EXIT_')) {
                            clearInterval(poll);
                            const parts = content.split('__NW_EXIT_');
                            const stdout = parts[0].trim();
                            const exitCode = parseInt(parts[1]?.replace('__', '').trim() || '0', 10);
                            try { fs.unlinkSync(tmpFile); } catch {}
                            resolve({ stdout, stderr: '', exit_code: exitCode });
                        }
                    }
                    if (Date.now() - startTime > timeout) {
                        clearInterval(poll);
                        try { fs.unlinkSync(tmpFile); } catch {}
                        resolve({ stdout: '', stderr: 'Timeout after 5 minutes', exit_code: -1 });
                    }
                } catch {}
            }, 500);
        });
    }

    private _postToWebview(msg: object): void {
        this.view?.webview.postMessage(msg);
    }

    // ── HTML ─────────────────────────────────────────────────────────────────

    private _getHtml(webview: vscode.Webview): string {
        const mediaBase = vscode.Uri.file(path.join(this.context.extensionPath, 'media'));
        const scriptUri = webview.asWebviewUri(vscode.Uri.joinPath(mediaBase, 'main.js'));
        const styleUri = webview.asWebviewUri(vscode.Uri.joinPath(mediaBase, 'style.css'));
        const nonce = _nonce();

        return /* html */ `<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8">
  <meta http-equiv="Content-Security-Policy"
    content="default-src 'none';
             style-src ${webview.cspSource} 'unsafe-inline';
             script-src 'nonce-${nonce}';
             connect-src ws: wss: http: https:;
             img-src ${webview.cspSource} data:;">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  <link href="${styleUri}" rel="stylesheet">
  <title>NoteWeave</title>
</head>
<body>
  <div id="app">
    <div id="header">
      <span id="agent-badge">●  system</span>
      <span id="title">NoteWeave</span>
      <div class="header-right">
        <button id="btn-history" title="Session history">🕘</button>
        <button id="btn-keys" title="API Keys">🔑</button>
        <button id="btn-new-chat" title="New session">✎</button>
        <button id="btn-login" title="Login">🔓</button>
      </div>
    </div>

    <!-- Keys panel -->
    <div id="keys-panel" class="hidden panel-overlay">
      <div class="panel-title">API Keys</div>
      <label><input type="radio" name="keys-mode" value="platform" checked> Use platform keys</label>
      <label><input type="radio" name="keys-mode" value="own"> Bring your own keys</label>
      <div id="byok-fields" class="hidden">
        <input id="key-anthropic" type="password" placeholder="Anthropic API key" />
        <input id="key-openai" type="password" placeholder="OpenAI API key" />
        <input id="key-s2" type="password" placeholder="Semantic Scholar API key" />
      </div>
      <button id="btn-save-keys">Save</button>
      <span id="keys-status"></span>
    </div>

    <!-- History panel -->
    <div id="history-panel" class="hidden panel-overlay">
      <div class="panel-title">Session History</div>
      <div id="history-list"></div>
      <button id="btn-clear-history">Clear history</button>
    </div>

    <!-- Modes panel -->
    <div id="modes-panel" class="hidden panel-overlay">
      <div class="panel-title">Agent Mode</div>
      <div class="mode-item selected" data-mode="ask"><span class="mode-check">✓</span> ✋ Ask — confirm before acting</div>
      <div class="mode-item" data-mode="auto"><span class="mode-check hidden">✓</span> ⚡ Auto — fully autonomous</div>
      <div class="mode-item" data-mode="plan"><span class="mode-check hidden">✓</span> 🗺 Plan — plan then execute</div>
      <hr>
      <div class="panel-title">Effort</div>
      <span class="effort-pill" data-effort="low">Low</span>
      <span class="effort-pill active" data-effort="medium">Medium</span>
      <span class="effort-pill" data-effort="high">High</span>
    </div>

    <!-- Tool approval panel -->
    <div id="tool-approval-panel" class="hidden panel-overlay">
      <div class="tool-approval-row">
        <span class="tool-approval-icon"></span>
        <span class="tool-approval-name"></span>
      </div>
      <div class="tool-approval-args"></div>
      <div class="tool-approval-actions">
        <button id="btn-tool-approve">✓ Allow</button>
        <button id="btn-tool-deny">✕ Deny</button>
      </div>
    </div>

    <div id="messages"></div>

    <div id="review-panel" class="hidden">
      <button id="btn-approve">✓ Accept &amp; Finish</button>
      <button id="btn-cycle">↺ Revise</button>
    </div>

    <!-- @ file picker popup -->
    <div id="file-picker" class="hidden panel-overlay">
      <input id="file-search-input" type="text" placeholder="Search files…" />
      <div id="file-picker-list"></div>
    </div>

    <!-- Agent selector -->
    <div id="input-area">
      <div id="file-chips" class="hidden"></div>
      <textarea id="input" placeholder="Describe your research goal… (type @ to attach files)" rows="3"></textarea>
      <div class="input-actions">
        <div class="input-left-actions">
          <button id="btn-mode" class="input-icon-btn mode-btn auto" title="Agent mode">⚡ Auto</button>
          <div class="agent-select-wrap">
            <button id="btn-agent-select" class="input-icon-btn agent-select-btn" title="Route to agent">→ auto</button>
            <div id="agent-dropdown" class="hidden">
              <div class="agent-opt selected" data-agent="auto">🧠 auto</div>
              <div class="agent-opt" data-agent="planner">📋 planner</div>
              <div class="agent-opt" data-agent="hypothesis">🔬 hypothesis</div>
              <div class="agent-opt" data-agent="coding">⚙ coding</div>
              <div class="agent-opt" data-agent="draft">✍ draft</div>
              <div class="agent-opt" data-agent="reviewer">📝 reviewer</div>
            </div>
          </div>
        </div>
        <span class="status-indicator">
          <span id="status-dot" class="status-dot"></span>
          <span id="status-text" class="status-text">ready</span>
        </span>
        <button id="btn-stop" class="hidden" title="Stop pipeline">■</button>
        <button id="btn-send">Send</button>
      </div>
    </div>
  </div>
  <script nonce="${nonce}" src="${scriptUri}"></script>
</body>
</html>`;
    }
}

function _nonce(): string {
    let text = '';
    const possible = 'ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789';
    for (let i = 0; i < 32; i++) {
        text += possible.charAt(Math.floor(Math.random() * possible.length));
    }
    return text;
}
