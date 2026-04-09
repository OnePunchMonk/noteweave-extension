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

        // Track active editor for file context chip
        const updateFileContext = () => {
            const editor = vscode.window.activeTextEditor;
            if (editor) {
                const fileName = path.basename(editor.document.fileName);
                const sel = editor.selection;
                const lineCount = sel.isEmpty ? 0 : (sel.end.line - sel.start.line + 1);
                this._postToWebview({
                    type: 'file_context',
                    fileName,
                    filePath: editor.document.fileName,
                    linesSelected: lineCount,
                });
            } else {
                this._postToWebview({ type: 'file_context', fileName: '', filePath: '', linesSelected: 0 });
            }
        };
        vscode.window.onDidChangeActiveTextEditor(updateFileContext);
        vscode.window.onDidChangeTextEditorSelection(updateFileContext);
        updateFileContext();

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
                    // Kill stuck terminal so next run gets a fresh one
                    if (this._terminal) {
                        this._terminal.dispose();
                        this._terminal = undefined;
                    }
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

    private async _verifyToken(serverUrl: string, token: string): Promise<any | null> {
        try {
            const resp = await fetch(`${serverUrl}/auth/verify-token`, {
                method: 'POST',
                headers: { 'Authorization': `Bearer ${token}` },
            });
            if (resp.ok) {
                return await resp.json();
            }
            return null;
        } catch {
            return null;
        }
    }

    private async _loginFlow(): Promise<string | null> {
        const config = vscode.workspace.getConfiguration('noteweave');
        const serverUrl: string = config.get('serverUrl', 'http://localhost:7432')
            .replace('ws://', 'http://').replace('wss://', 'https://');
        const dashboardUrl: string = config.get('dashboardUrl', 'http://localhost:3000');

        // Show options: open dashboard or paste token
        const choice = await vscode.window.showQuickPick(
            [
                { label: '$(globe) Sign in on NoteWeave', description: 'Opens dashboard in browser to sign in / sign up' },
                { label: '$(key) Paste Extension Token', description: 'Already have a token? Paste it here' },
            ],
            { placeHolder: 'Connect to NoteWeave' },
        );
        if (!choice) { return null; }

        if (choice.label.includes('Sign in on NoteWeave')) {
            // Open dashboard in browser, then prompt for token
            vscode.env.openExternal(vscode.Uri.parse(`${dashboardUrl}/login`));
            vscode.window.showInformationMessage(
                'Sign in on the NoteWeave dashboard, then generate an extension token and paste it here.',
            );
            // Wait a moment then prompt for the token
            return this._promptForToken(serverUrl);
        }

        return this._promptForToken(serverUrl);
    }

    private async _promptForToken(serverUrl: string): Promise<string | null> {
        const token = await vscode.window.showInputBox({
            prompt: 'Paste your extension token from the NoteWeave dashboard',
            placeHolder: 'nw_ext_...',
            password: true,
            ignoreFocusOut: true,
        });
        if (!token) { return null; }

        if (!token.startsWith('nw_ext_')) {
            vscode.window.showErrorMessage('Invalid token — must start with nw_ext_');
            return null;
        }

        const info = await this._verifyToken(serverUrl, token);
        if (info?.valid) {
            await this.context.secrets.store(SECRET_TOKEN, token);
            vscode.window.showInformationMessage(`Connected as ${info.email} (${info.plan} plan)`);
            return token;
        } else {
            vscode.window.showErrorMessage('Token is invalid or expired. Generate a new one from the dashboard.');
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

        // Verify token is still valid
        const httpCheck = serverUrl.replace('ws://', 'http://').replace('wss://', 'https://');
        const info = await this._verifyToken(httpCheck, token);
        if (!info?.valid) {
            await this.context.secrets.delete(SECRET_TOKEN);
            this._postToWebview({ type: 'needs_login' });
            vscode.window.showWarningMessage('Session expired. Please log in again.');
            return;
        }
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
        const tmpFile = `/tmp/nw_cmd_${Date.now()}.out`;
        const scriptFile = `/tmp/nw_script_${Date.now()}.sh`;
        const effectiveCwd = cwd || workspacePath;
        const headerText = command.replace(/"/g, '\\"').replace(/\n/g, ' ').slice(0, 120);

        // For multi-line commands (heredocs etc.), write to a script file to avoid shell parsing issues
        const isMultiLine = command.includes('\n');
        const fs = await import('fs');

        if (isMultiLine) {
            fs.writeFileSync(scriptFile, `#!/bin/bash\ncd "${effectiveCwd}"\n${command}\n`, { mode: 0o755 });
            const wrappedCmd = `printf "\\n\\e[2m─── \\e[0m\\e[33m▶ ${headerText}\\e[0m\\n" && ( bash "${scriptFile}" 2>&1 | tee "${tmpFile}" ; echo "__NW_EXIT_\${PIPESTATUS[0]}__" >> "${tmpFile}" ; rm -f "${scriptFile}" )`;
            this._terminal.sendText(wrappedCmd);
        } else {
            const wrappedCmd = `printf "\\n\\e[2m─── \\e[0m\\e[33m▶ ${headerText}\\e[0m\\n" && ( cd "${effectiveCwd}" && { ${command} ; } 2>&1 | tee "${tmpFile}" ; echo "__NW_EXIT_\${PIPESTATUS[0]}__" >> "${tmpFile}" )`;
            this._terminal.sendText(wrappedCmd);
        }

        // Poll temp file for completion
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
                        // Kill stuck terminal on timeout so next command gets a fresh one
                        if (this._terminal) {
                            this._terminal.dispose();
                            this._terminal = undefined;
                        }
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
      <span id="title">NOTEWEAVE</span>
      <div class="header-right">
        <button id="btn-history" class="header-icon-btn" title="Session history"><svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><circle cx="12" cy="12" r="10"/><polyline points="12 6 12 12 16 14"/></svg></button>
        <button id="btn-keys" class="header-icon-btn" title="API Keys"><svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M21 2l-2 2m-7.61 7.61a5.5 5.5 0 1 1-7.778 7.778 5.5 5.5 0 0 1 7.777-7.777zm0 0L15.5 7.5m0 0l3 3L22 7l-3-3m-3.5 3.5L19 4"/></svg></button>
        <button id="btn-new-chat" class="header-icon-btn" title="New session"><svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M12 5v14M5 12h14"/></svg></button>
        <button id="btn-login" class="header-icon-btn" title="Login"><svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M15 3h4a2 2 0 0 1 2 2v14a2 2 0 0 1-2 2h-4M10 17l5-5-5-5M15 12H3"/></svg></button>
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

    <div id="messages">
      <div id="welcome-screen">
        <div class="welcome-mascot">
          <svg width="80" height="80" viewBox="0 0 80 80" fill="none" xmlns="http://www.w3.org/2000/svg">
            <!-- NoteWeave mascot: a friendly quill/notebook creature -->
            <rect x="20" y="15" width="40" height="50" rx="6" fill="var(--vscode-editor-background)" stroke="var(--vscode-foreground)" stroke-width="2" opacity="0.8"/>
            <line x1="28" y1="28" x2="52" y2="28" stroke="var(--vscode-foreground)" stroke-width="1.5" opacity="0.3"/>
            <line x1="28" y1="35" x2="48" y2="35" stroke="var(--vscode-foreground)" stroke-width="1.5" opacity="0.3"/>
            <line x1="28" y1="42" x2="50" y2="42" stroke="var(--vscode-foreground)" stroke-width="1.5" opacity="0.3"/>
            <line x1="28" y1="49" x2="44" y2="49" stroke="var(--vscode-foreground)" stroke-width="1.5" opacity="0.3"/>
            <!-- Eyes -->
            <circle cx="33" cy="22" r="2.5" fill="var(--vscode-foreground)" opacity="0.9"/>
            <circle cx="47" cy="22" r="2.5" fill="var(--vscode-foreground)" opacity="0.9"/>
            <!-- Smile -->
            <path d="M36 56 Q40 60 44 56" stroke="var(--vscode-foreground)" stroke-width="1.5" fill="none" opacity="0.7"/>
            <!-- Quill -->
            <path d="M54 12 Q62 5 58 18 L54 25" stroke="#e8a838" stroke-width="2" fill="none" stroke-linecap="round"/>
            <circle cx="55" cy="26" r="1.5" fill="#e8a838"/>
          </svg>
        </div>
        <div class="welcome-title">NoteWeave</div>
        <div class="welcome-subtitle">Your AI research companion</div>
        <div class="welcome-hints">
          <div class="welcome-hint">Select an agent above, or let <b>auto</b> decide</div>
          <div class="welcome-hint">Type your research idea to get started</div>
        </div>
      </div>
    </div>

    <div id="review-panel" class="hidden">
      <button id="btn-approve">✓ Accept &amp; Finish</button>
      <button id="btn-cycle">↺ Revise</button>
    </div>

    <!-- @ file picker popup -->
    <div id="file-picker" class="hidden panel-overlay">
      <input id="file-search-input" type="text" placeholder="Search files…" />
      <div id="file-picker-list"></div>
    </div>

    <!-- Input area -->
    <div id="input-area">
      <div id="file-chips" class="hidden"></div>
      <textarea id="input" placeholder="What do you want to research?" rows="2"></textarea>
      <div class="input-actions">
        <div class="input-left-actions">
          <button id="btn-attach" class="input-tool-btn" title="Attach files (+)"><svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M12 5v14M5 12h14"/></svg></button>
          <button id="btn-slash" class="input-tool-btn" title="Commands (/)">/</button>
          <div id="slash-menu" class="hidden">
            <div class="slash-item" data-cmd="/research" data-desc="Start a full research pipeline from a topic">
              <span class="slash-cmd">/research</span><span class="slash-desc">Full pipeline: plan → search → code → draft</span>
            </div>
            <div class="slash-item" data-cmd="/plan" data-desc="Create an experiment plan from a research idea">
              <span class="slash-cmd">/plan</span><span class="slash-desc">Create experiment plan from idea</span>
            </div>
            <div class="slash-item" data-cmd="/code" data-desc="Write and run experiments">
              <span class="slash-cmd">/code</span><span class="slash-desc">Write &amp; run experiments</span>
            </div>
            <div class="slash-item" data-cmd="/draft" data-desc="Write a paper from experiment results">
              <span class="slash-cmd">/draft</span><span class="slash-desc">Write paper from results</span>
            </div>
            <div class="slash-item" data-cmd="/review" data-desc="Review the current draft">
              <span class="slash-cmd">/review</span><span class="slash-desc">Review current draft</span>
            </div>
            <div class="slash-item" data-cmd="/status" data-desc="Show current pipeline state">
              <span class="slash-cmd">/status</span><span class="slash-desc">Show pipeline state</span>
            </div>
            <div class="slash-item" data-cmd="/clear" data-desc="Clear chat and start fresh">
              <span class="slash-cmd">/clear</span><span class="slash-desc">Clear chat, start fresh</span>
            </div>
          </div>
          <span id="file-context" class="file-context hidden" title="Current file context"><svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"/><polyline points="14 2 14 8 20 8"/></svg><span id="file-context-text"></span></span>
        </div>
        <div class="input-right-actions">
          <div class="agent-select-wrap">
            <button id="btn-agent-select" class="input-tool-btn agent-select-btn" title="Route to agent"><svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><circle cx="12" cy="12" r="3"/><path d="M12 1v6M12 17v6M4.22 4.22l4.24 4.24M15.54 15.54l4.24 4.24M1 12h6M17 12h6M4.22 19.78l4.24-4.24M15.54 8.46l4.24-4.24"/></svg><span class="agent-label">auto</span></button>
            <div id="agent-dropdown" class="hidden">
              <div class="agent-opt selected" data-agent="auto">auto</div>
              <div class="agent-opt" data-agent="planner">planner</div>
              <div class="agent-opt" data-agent="hypothesis">hypothesis</div>
              <div class="agent-opt" data-agent="coding">coding</div>
              <div class="agent-opt" data-agent="draft">draft</div>
              <div class="agent-opt" data-agent="reviewer">reviewer</div>
            </div>
          </div>
          <button id="btn-mode" class="input-tool-btn mode-btn auto" title="Agent mode">auto</button>
          <span class="status-indicator">
            <span id="status-dot" class="status-dot"></span>
            <span id="status-text" class="status-text"></span>
          </span>
          <button id="btn-send" title="Send (Enter)"><svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5"><path d="M12 19V5M5 12l7-7 7 7"/></svg></button>
        </div>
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
