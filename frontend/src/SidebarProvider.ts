import * as vscode from 'vscode';
import * as path from 'path';
import { AgentClient, BackendMessage } from './AgentClient';

const SECRET_ANTHROPIC = 'noteweave.anthropicApiKey';
const SECRET_OPENAI    = 'noteweave.openaiApiKey';
const SECRET_S2        = 'noteweave.s2ApiKey';

export interface UserKeys {
    anthropic_api_key: string;
    openai_api_key: string;
    s2_api_key: string;
    use_platform_keys: boolean;
}

export class SidebarProvider implements vscode.WebviewViewProvider {
    private view?: vscode.WebviewView;
    private client?: AgentClient;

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

        // Messages FROM the webview UI
        webviewView.webview.onDidReceiveMessage(async (msg) => {
            switch (msg.type) {
                case 'ready':
                    await this._sendSavedKeys();
                    this._initClient();
                    break;
                case 'userMessage':
                    this.client?.sendUserMessage(msg.text);
                    break;
                case 'approve':
                    this.client?.sendApproval('approve');
                    break;
                case 'cycle':
                    this.client?.sendApproval('cycle');
                    break;
                case 'save_keys':
                    await this._saveKeys(msg);
                    break;
                case 'dataset_choice':
                    this.client?.send(msg);
                    break;
                case 'agent_mode':
                    this.client?.send(msg);
                    break;
                case 'tool_approval':
                    this.client?.send(msg);
                    break;
            }
        });

        webviewView.onDidDispose(() => {
            this.client?.disconnect();
            this.client = undefined;
        });
    }

    // ── Key storage (VSCode SecretStorage — OS keychain / encrypted) ──────────

    private async _saveKeys(msg: { use_platform_keys: boolean; anthropic_api_key?: string; openai_api_key?: string; s2_api_key?: string }): Promise<void> {
        await this.context.globalState.update('noteweave.usePlatformKeys', msg.use_platform_keys);
        if (!msg.use_platform_keys) {
            await this.context.secrets.store(SECRET_ANTHROPIC, msg.anthropic_api_key ?? '');
            await this.context.secrets.store(SECRET_OPENAI,    msg.openai_api_key    ?? '');
            await this.context.secrets.store(SECRET_S2,        msg.s2_api_key        ?? '');
        }
        this._postToWebview({ type: 'keys_saved' });
    }

    private async _loadKeys(): Promise<UserKeys> {
        const usePlatform = this.context.globalState.get<boolean>('noteweave.usePlatformKeys', true);
        if (usePlatform) {
            return { anthropic_api_key: '', openai_api_key: '', s2_api_key: '', use_platform_keys: true };
        }
        return {
            anthropic_api_key: (await this.context.secrets.get(SECRET_ANTHROPIC)) ?? '',
            openai_api_key:    (await this.context.secrets.get(SECRET_OPENAI))    ?? '',
            s2_api_key:        (await this.context.secrets.get(SECRET_S2))        ?? '',
            use_platform_keys: false,
        };
    }

    private async _sendSavedKeys(): Promise<void> {
        const keys = await this._loadKeys();
        this._postToWebview({ type: 'keys_loaded', ...keys });
    }

    // ── Client init ───────────────────────────────────────────────────────────

    private async _initClient(): Promise<void> {
        const workspaceFolders = vscode.workspace.workspaceFolders;
        if (!workspaceFolders?.length) {
            this._postToWebview({ type: 'error', message: 'Open a workspace folder first.' });
            return;
        }
        const workspacePath = workspaceFolders[0].uri.fsPath;
        const keys = await this._loadKeys();

        this.client = new AgentClient(
            (msg) => this._handleBackendMessage(msg),
            workspacePath,
            this.context,
            keys,
        );
        this.client.connect();
    }

    private _handleBackendMessage(msg: BackendMessage): void {
        this._postToWebview(msg);
    }

    private _postToWebview(msg: object): void {
        this.view?.webview.postMessage(msg);
    }

    // ── HTML ──────────────────────────────────────────────────────────────────

    private _getHtml(webview: vscode.Webview): string {
        const mediaBase = vscode.Uri.file(
            path.join(this.context.extensionPath, 'media')
        );
        const scriptUri = webview.asWebviewUri(
            vscode.Uri.joinPath(mediaBase, 'main.js')
        );
        const styleUri = webview.asWebviewUri(
            vscode.Uri.joinPath(mediaBase, 'style.css')
        );
        const nonce = _nonce();

        return /* html */ `<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8">
  <meta http-equiv="Content-Security-Policy"
    content="default-src 'none';
             style-src ${webview.cspSource} 'unsafe-inline';
             script-src 'nonce-${nonce}';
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
        <button id="btn-new-chat" title="New session" aria-label="New session">✎</button>
        <button id="btn-history" title="Previous sessions" aria-label="Previous sessions">⏱</button>
        <button id="btn-keys" title="API Key settings" aria-label="API key settings">⚙</button>
      </div>
    </div>

    <!-- History panel (hidden by default) -->
    <div id="history-panel" class="hidden">
      <div class="history-header">
        Recent sessions
        <button class="history-clear-btn" id="btn-clear-history">clear</button>
      </div>
      <div id="history-list"></div>
    </div>

    <!-- Keys panel (hidden by default) -->
    <div id="keys-panel" class="hidden">
      <div class="keys-mode-row">
        <label class="keys-radio">
          <input type="radio" name="keys-mode" value="platform" checked> Use platform keys
        </label>
        <label class="keys-radio">
          <input type="radio" name="keys-mode" value="own"> Use my own keys (BYOK)
        </label>
      </div>
      <div id="byok-fields" class="hidden">
        <label class="key-label">Anthropic (Claude)
          <input type="password" id="key-anthropic" placeholder="sk-ant-…" autocomplete="off">
        </label>
        <label class="key-label">OpenAI
          <input type="password" id="key-openai" placeholder="sk-…" autocomplete="off">
        </label>
        <label class="key-label">Semantic Scholar (optional)
          <input type="password" id="key-s2" placeholder="leave blank to use platform" autocomplete="off">
        </label>
      </div>
      <div class="keys-footer">
        <span id="keys-status"></span>
        <button id="btn-save-keys">Save</button>
      </div>
    </div>

    <!-- Pipeline progress bar -->
    <div id="pipeline-bar">
      <div class="pipe-step pending" id="pipe-plan">
        <div class="pipe-dot"></div>
        <span class="pipe-label">Plan</span>
      </div>
      <div class="pipe-line" id="pipe-line-1"></div>
      <div class="pipe-step pending" id="pipe-research">
        <div class="pipe-dot"></div>
        <span class="pipe-label">Research</span>
      </div>
      <div class="pipe-line" id="pipe-line-2"></div>
      <div class="pipe-step pending" id="pipe-code">
        <div class="pipe-dot"></div>
        <span class="pipe-label">Code</span>
      </div>
      <div class="pipe-line" id="pipe-line-3"></div>
      <div class="pipe-step pending" id="pipe-write">
        <div class="pipe-dot"></div>
        <span class="pipe-label">Write</span>
      </div>
      <div class="pipe-line" id="pipe-line-4"></div>
      <div class="pipe-step pending" id="pipe-review">
        <div class="pipe-dot"></div>
        <span class="pipe-label">Review</span>
      </div>
    </div>

    <div id="messages"></div>
    <div id="review-panel" class="hidden">
      <button id="btn-approve">✓ Accept &amp; Finish</button>
      <button id="btn-cycle">↺ Revise (new cycle)</button>
    </div>
    <!-- Modes panel (popup above input) -->
    <div id="modes-panel" class="hidden">
      <div class="modes-title">Mode</div>
      <div class="mode-item" data-mode="ask">
        <div class="mode-icon">✋</div>
        <div class="mode-text">
          <div class="mode-name">Ask before tools</div>
          <div class="mode-desc">Approve each tool call before it runs</div>
        </div>
        <span class="mode-check hidden">✓</span>
      </div>
      <div class="mode-item" data-mode="auto">
        <div class="mode-icon">⚡</div>
        <div class="mode-text">
          <div class="mode-name">Auto</div>
          <div class="mode-desc">Run tools automatically without asking</div>
        </div>
        <span class="mode-check hidden">✓</span>
      </div>
      <div class="mode-item" data-mode="plan">
        <div class="mode-icon">🗺</div>
        <div class="mode-text">
          <div class="mode-name">Plan mode</div>
          <div class="mode-desc">Agents plan and describe actions — no execution</div>
        </div>
        <span class="mode-check hidden">✓</span>
      </div>
      <div class="modes-divider"></div>
      <div class="effort-row">
        <span class="effort-label">Effort</span>
        <div class="effort-pills">
          <button class="effort-pill" data-effort="low">Low</button>
          <button class="effort-pill active" data-effort="medium">Medium</button>
          <button class="effort-pill" data-effort="high">High</button>
        </div>
      </div>
    </div>

    <!-- Tool approval panel (shown inline when mode=ask) -->
    <div id="tool-approval-panel" class="hidden">
      <div class="tool-approval-info">
        <span class="tool-approval-icon">⚙</span>
        <div class="tool-approval-body">
          <span class="tool-approval-name"></span>
          <span class="tool-approval-args"></span>
        </div>
      </div>
      <div class="tool-approval-actions">
        <button id="btn-tool-deny" class="tool-deny-btn">Deny</button>
        <button id="btn-tool-approve" class="tool-approve-btn">Allow</button>
      </div>
    </div>

    <div id="input-area">
      <textarea id="input" placeholder="Describe your research goal…" rows="3"></textarea>
      <div class="input-actions">
        <div class="input-left-actions">
          <button id="btn-mode" class="input-icon-btn mode-btn" title="Agent mode">⚡ Auto</button>
        </div>
        <span class="status-indicator">
          <span id="status-dot" class="status-dot"></span>
          <span id="status-text" class="status-text">ready</span>
        </span>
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
