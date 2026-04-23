import * as vscode from 'vscode';
import * as path from 'path';
import { AgentClient } from './AgentClient';
import { track, identify, clearIdentity } from './analytics';

const SECRET_TOKEN = 'noteweave.authToken';
const API_KEYS_SECRET = 'noteweave.apiKeys';

export class SidebarProvider implements vscode.WebviewViewProvider {
    private view?: vscode.WebviewView;
    private client?: AgentClient;
    private _chatHistory: { role: string; content: string }[] = [];
    private _terminal?: vscode.Terminal;
    private _sessionId?: string;  // persist session ID across webview reloads
  private _instanceId?: string;
  private _webviewReady = false;
  private _pendingWebviewMessages: object[] = [];

    constructor(private readonly context: vscode.ExtensionContext) {}

    private _postAuthState(authenticated: boolean): void {
      this._postToWebview({ type: 'auth_state', authenticated });
    }

    private async _getSavedApiKeys(): Promise<{
      use_platform_keys: boolean;
      anthropic_api_key: boolean;
      openai_api_key: boolean;
      s2_api_key: boolean;
    }> {
      const raw = await this.context.secrets.get(API_KEYS_SECRET);
      if (!raw) {
        return {
          use_platform_keys: true,
          anthropic_api_key: false,
          openai_api_key: false,
          s2_api_key: false,
        };
      }

      try {
        const parsed = JSON.parse(raw) as {
          use_platform_keys?: boolean;
          anthropic_api_key?: string;
          openai_api_key?: string;
          s2_api_key?: string;
        };
        return {
          use_platform_keys: parsed.use_platform_keys !== false,
          anthropic_api_key: Boolean(parsed.anthropic_api_key),
          openai_api_key: Boolean(parsed.openai_api_key),
          s2_api_key: Boolean(parsed.s2_api_key),
        };
      } catch {
        return {
          use_platform_keys: true,
          anthropic_api_key: false,
          openai_api_key: false,
          s2_api_key: false,
        };
      }
    }

    private async _saveApiKeys(payload: {
      use_platform_keys: boolean;
      anthropic_api_key?: string;
      openai_api_key?: string;
      s2_api_key?: string;
    }): Promise<void> {
      await this.context.secrets.store(API_KEYS_SECRET, JSON.stringify({
        use_platform_keys: payload.use_platform_keys,
        anthropic_api_key: payload.use_platform_keys ? '' : (payload.anthropic_api_key ?? ''),
        openai_api_key: payload.use_platform_keys ? '' : (payload.openai_api_key ?? ''),
        s2_api_key: payload.use_platform_keys ? '' : (payload.s2_api_key ?? ''),
      }));
    }

    private async _logout(): Promise<void> {
      await this.context.secrets.delete(SECRET_TOKEN);
      this.client?.disconnect();
      this.client = undefined;
    }

    private _sessionStorageKey(): string | undefined {
        const workspacePath = vscode.workspace.workspaceFolders?.[0]?.uri.fsPath;
        return workspacePath ? `noteweave.sessionId:${workspacePath}` : undefined;
    }

    private _instanceStorageKey(): string | undefined {
      const workspacePath = vscode.workspace.workspaceFolders?.[0]?.uri.fsPath;
      return workspacePath ? `noteweave.instanceId:${workspacePath}` : undefined;
    }

    private async _loadPersistedSessionId(): Promise<void> {
        if (this._sessionId) {
            return;
        }
        const key = this._sessionStorageKey();
        if (!key) {
            return;
        }
        this._sessionId = this.context.workspaceState.get<string>(key);
    }

      private async _loadPersistedInstanceId(): Promise<void> {
        if (this._instanceId) {
          return;
        }
        const key = this._instanceStorageKey();
        if (!key) {
          return;
        }
        this._instanceId = this.context.workspaceState.get<string>(key);
        if (!this._instanceId) {
          this._instanceId = `inst_${Date.now()}`;
          await this.context.workspaceState.update(key, this._instanceId);
          return;
        }
      }

    private async _persistSessionId(sessionId?: string): Promise<void> {
        const key = this._sessionStorageKey();
        if (!key) {
            return;
        }
        await this.context.workspaceState.update(key, sessionId);
    }

    private async _resetSession(): Promise<void> {
        // Don't destroy the client — just switch session ID and reconnect.
        // Token is reused, no re-auth needed.
        const newSessionId = `ext_${Date.now()}`;
        this._sessionId = newSessionId;
        this._chatHistory = [];
        await this._persistSessionId(newSessionId);

        if (this.client) {
            await this.client.switchSession(newSessionId);
        }
    }

    resolveWebviewView(webviewView: vscode.WebviewView): void {
        this.view = webviewView;
      this._webviewReady = false;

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
                    await this._loadPersistedSessionId();
                  await this._loadPersistedInstanceId();
                    const hadPersistedSession = Boolean(this._sessionId);
                  this._webviewReady = true;
                  this._flushPendingWebviewMessages();
                    let token: string | null = await this._getToken() || null;
                    if (token) {
                    this._postAuthState(true);
                        await this._initClient();
                        // Don't auto-restore — ask the user first. Replaying a
                        // previous session's buffered messages re-executes
                        // client-side tools (write_file, run_code, …) which can
                        // crash the extension host.
                        if (hadPersistedSession && this.client) {
                            this._postToWebview({
                                type: 'session_choice_needed',
                                sessionId: this._sessionId,
                            });
                        }
                    } else {
                    this._postAuthState(false);
                    this._postToWebview({ type: 'needs_login', message: 'Login to start using Noteweave.' });
                    }
                    break;
                }

                case 'resume_session': {
                    if (this.client) {
                        await this.client.restoreSession();
                    }
                    break;
                }

                case 'userMessage': {
                    if (!this.client) {
                    this._postAuthState(false);
                        this._postToWebview({ type: 'needs_login', message: 'Login to start using Noteweave.' });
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
                    const interject = !!msg.interject;

                    track(this.context, 'pipeline_started', { agent, interject });

                    // Always send via runPipeline — server checks Redis for pipeline state
                    // and routes correctly (new job vs user answer to running agent)
                    if (agent !== 'auto') {
                        // Specific agent selected → direct call (skip orchestrator)
                        await this.client?.runPipeline(`[DIRECT:${agent}] ${messageWithFiles}`, { interject });
                    } else {
                        // auto mode → server decides: new job or route to running pipeline
                        await this.client?.runPipeline(messageWithFiles, { interject });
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

                case 'new_session':
                    await this._resetSession();
                    break;

                // User answers an ask_user question from an agent
                case 'user_answer':
                    this.client?.sendUserAnswer(msg.text);
                    break;

                // Pop open a dedicated terminal running openclaude interactively.
                // The sidebar inline runner still works via [DIRECT:openclaude];
                // this just gives the user the live ink TUI view side-by-side.
                case 'openclaude_terminal':
                    await this._openOpenClaudeTerminal(typeof msg.text === 'string' ? msg.text : '');
                    break;

                case 'login': {
                    const token = await this._loginFlow();
                    if (token) {
                        // Destroy old client — new login may be a different user/token.
                        // _initClient will create a fresh client with the new token.
                        this.client?.disconnect();
                        this.client = undefined;
                        this._sessionId = `ext_${Date.now()}`;
                        await this._persistSessionId(this._sessionId);
                        this._postAuthState(true);
                        this._postToWebview({ type: 'login_success' });
                        await this._initClient();
                    }
                    break;
                }

                case 'logout': {
                  track(this.context, 'logout');
                  clearIdentity();
                  await this._logout();
                  this._postAuthState(false);
                  this._postToWebview({ type: 'logout_success' });
                    this._postToWebview({ type: 'needs_login', message: 'Login to start using Noteweave.' });
                  break;
                }

                case 'load_keys': {
                  const saved = await this._getSavedApiKeys();
                  this._postToWebview({ type: 'keys_loaded', ...saved });
                  break;
                }

                case 'save_keys': {
                  if (!msg.use_platform_keys && (!msg.anthropic_api_key || !msg.openai_api_key || !msg.s2_api_key)) {
                    this._postToWebview({ type: 'keys_error', message: 'Fill API keys' });
                    break;
                  }
                  await this._saveApiKeys({
                    use_platform_keys: Boolean(msg.use_platform_keys),
                    anthropic_api_key: msg.anthropic_api_key,
                    openai_api_key: msg.openai_api_key,
                    s2_api_key: msg.s2_api_key,
                  });
                  this._postToWebview({ type: 'keys_saved' });
                  break;
                }

                case 'voice_start':
                    this._startVoiceRecording();
                    break;

                case 'voice_stop':
                    this._stopVoiceRecording();
                    break;

                case 'open_file': {
                  const rawPath = typeof msg.path === 'string' ? msg.path : '';
                  if (!rawPath) {
                    break;
                  }

                  const workspacePath = vscode.workspace.workspaceFolders?.[0]?.uri.fsPath;
                  const resolvedPath = path.isAbsolute(rawPath)
                    ? rawPath
                    : workspacePath
                      ? path.join(workspacePath, rawPath)
                      : rawPath;

                  try {
                    await vscode.workspace.fs.stat(vscode.Uri.file(resolvedPath));
                  } catch {
                    vscode.window.showWarningMessage(`Could not find file: ${rawPath}`);
                    break;
                  }

                  const document = await vscode.workspace.openTextDocument(resolvedPath);
                  const editor = await vscode.window.showTextDocument(document, { preview: false, preserveFocus: false });
                  const maxLine = Math.max(0, document.lineCount - 1);
                  const startLine = Math.min(maxLine, Math.max(0, Number(msg.lineStart ?? 1) - 1));
                  const endLine = Math.min(maxLine, Math.max(startLine, Number(msg.lineEnd ?? msg.lineStart ?? 1) - 1));
                  const range = new vscode.Range(startLine, 0, endLine, document.lineAt(endLine).text.length);
                  editor.selection = new vscode.Selection(startLine, 0, startLine, 0);
                  editor.revealRange(range, vscode.TextEditorRevealType.InCenterIfOutsideViewport);
                  break;
                }
            }
        });
    }

    // ── Voice recording via system arecord/ffmpeg ────────────────────────────

    private _voiceProc: import('child_process').ChildProcess | null = null;
    private _voiceTmpPath: string = '';

    private _startVoiceRecording(): void {
        const os = require('os');
        const path = require('path');
        const cp = require('child_process');
        const fs = require('fs');

        this._voiceTmpPath = path.join(os.tmpdir(), `nw_voice_${Date.now()}.wav`);
        console.log('[Voice] Starting recording to:', this._voiceTmpPath);

        // Try arecord (Linux ALSA), fall back to ffmpeg
        try {
            // arecord: 16kHz mono WAV (optimal for Whisper)
            this._voiceProc = cp.spawn('arecord', [
                '-f', 'S16_LE', '-r', '16000', '-c', '1', '-t', 'wav', this._voiceTmpPath,
            ]);
            this._voiceProc!.stderr?.on('data', (d: Buffer) => console.log('[Voice] arecord stderr:', d.toString()));
            this._voiceProc!.on('error', (err: Error) => {
                console.log('[Voice] arecord failed, trying ffmpeg:', err.message);
                this._voiceProc = cp.spawn('ffmpeg', [
                    '-y', '-f', 'pulse', '-i', 'default',
                    '-ar', '16000', '-ac', '1', this._voiceTmpPath,
                ]);
                this._voiceProc!.stderr?.on('data', (d: Buffer) => console.log('[Voice] ffmpeg stderr:', d.toString()));
            });
            console.log('[Voice] arecord spawned, PID:', this._voiceProc!.pid);
        } catch {
            this._postToWebview({ type: 'voice_error', message: 'No audio recorder found' });
        }
    }

    private async _stopVoiceRecording(): Promise<void> {
        const fs = require('fs');
        console.log('[Voice] Stopping recording, proc:', !!this._voiceProc, 'file:', this._voiceTmpPath);

        if (this._voiceProc) {
            // SIGTERM is gentler than SIGINT — lets arecord flush properly
            this._voiceProc.kill('SIGTERM');
            // Wait for process to exit
            await new Promise<void>(resolve => {
                this._voiceProc!.on('exit', () => resolve());
                setTimeout(resolve, 1500); // fallback timeout
            });
            this._voiceProc = null;
        }

        // Extra wait for file flush to disk
        await new Promise(r => setTimeout(r, 500));

        if (!this._voiceTmpPath || !fs.existsSync(this._voiceTmpPath)) {
            this._postToWebview({ type: 'voice_error', message: 'Recording failed' });
            return;
        }

        const stat = fs.statSync(this._voiceTmpPath);
        console.log('[Voice] File size:', stat.size, 'bytes');
        if (stat.size < 5000) {
            // Too short
            fs.unlinkSync(this._voiceTmpPath);
            this._postToWebview({ type: 'voice_error', message: 'Recording too short' });
            return;
        }

        // Send to backend /transcribe
        try {
            const config = vscode.workspace.getConfiguration('noteweave');
            const serverUrl = (config.get<string>('serverUrl', 'https://api.noteweave.io') || 'https://api.noteweave.io')
                .replace('ws://', 'http://').replace('wss://', 'https://');
            const token = await this._getToken();

            console.log('[Voice] Sending to:', `${serverUrl}/transcribe`);

            const fileBuffer: Buffer = fs.readFileSync(this._voiceTmpPath);
            const blob = new Blob([fileBuffer], { type: 'audio/wav' });
            const formData = new FormData();
            formData.set('file', blob, 'recording.wav');

            const resp = await fetch(`${serverUrl}/transcribe`, {
                method: 'POST',
                headers: { 'Authorization': `Bearer ${token}` },
                body: formData,
            });
            console.log('[Voice] Response status:', resp.status);

            if (resp.ok) {
                const data = await resp.json() as { text?: string; language?: string; error?: string };
                console.log('[Voice] Response data:', JSON.stringify(data));
                if (data.text) {
                    this._postToWebview({ type: 'voice_result', text: data.text });
                } else {
                    this._postToWebview({ type: 'voice_error', message: data.error || 'No speech detected' });
                }
            } else {
                const body = await resp.text();
                console.log('[Voice] Error response:', body);
                this._postToWebview({ type: 'voice_error', message: `Transcription failed: ${resp.status}` });
            }
        } catch (err: any) {
            this._postToWebview({ type: 'voice_error', message: err.message || 'Transcription failed' });
        } finally {
            try { fs.unlinkSync(this._voiceTmpPath); } catch {}
            this._voiceTmpPath = '';
        }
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
        const serverUrl: string = config.get('serverUrl', 'https://api.noteweave.io')
            .replace('ws://', 'http://').replace('wss://', 'https://');
        const dashboardUrl: string = config.get('dashboardUrl', 'https://apps.noteweave.io');

        // Show options: open dashboard or paste token
        const choice = await vscode.window.showQuickPick(
            [
                { label: '$(globe) Sign in on Noteweave', description: 'Opens dashboard in browser to sign in / sign up' },
                { label: '$(key) Paste Extension Token', description: 'Already have a token? Paste it here' },
            ],
            { placeHolder: 'Connect to Noteweave' },
        );
        if (!choice) { return null; }

        if (choice.label.includes('Sign in on Noteweave')) {
            // Open dashboard in browser, then prompt for token
            vscode.env.openExternal(vscode.Uri.parse(`${dashboardUrl}/login`));
            vscode.window.showInformationMessage(
                'Sign in on the Noteweave dashboard, then generate an extension token and paste it here.',
            );
            // Wait a moment then prompt for the token
            return this._promptForToken(serverUrl);
        }

        return this._promptForToken(serverUrl);
    }

    private async _promptForToken(serverUrl: string): Promise<string | null> {
        const token = await vscode.window.showInputBox({
            prompt: 'Paste your extension token from the Noteweave dashboard',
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
            identify({ id: info.user_id, email: info.email, plan: info.plan });
            track(this.context, 'login_success', { plan: info.plan });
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
          this._postAuthState(false);
            this._postToWebview({ type: 'needs_login' });
            return;
        }

        const config = vscode.workspace.getConfiguration('noteweave');
        const serverUrl: string = config.get('serverUrl', 'https://api.noteweave.io');

        // Verify token is still valid
        const httpCheck = serverUrl.replace('ws://', 'http://').replace('wss://', 'https://');
        const info = await this._verifyToken(httpCheck, token);
        if (!info?.valid) {
            await this.context.secrets.delete(SECRET_TOKEN);
            clearIdentity();
          this._postAuthState(false);
            this._postToWebview({ type: 'needs_login' });
            vscode.window.showWarningMessage('Session expired. Please log in again.');
            return;
        }
        identify({ id: info.user_id, email: info.email, plan: info.plan });
        this._postAuthState(true);
        // Convert to HTTP for REST calls
        const httpUrl = serverUrl.replace('ws://', 'http://').replace('wss://', 'https://');
        const workspacePath = workspaceFolders[0].uri.fsPath;

        // Reuse existing client — ensure WebSocket is connected
        if (this.client) {
            if (this.client.isConnected) {
                this._postToWebview({ type: 'ws_status', state: 'connected' });
            } else {
                this._postToWebview({ type: 'ws_status', state: 'reconnecting' });
            }
            return;
        }

        // First time setup — create client with new or restored session ID
        this._sessionId = this._sessionId || `ext_${Date.now()}`;
        await this._persistSessionId(this._sessionId);
        this.client = new AgentClient(
          async (msg) => {
            if ((msg as any).type === 'session_snapshot' && (msg as any).session_id) {
              this._sessionId = (msg as any).session_id;
              await this._persistSessionId(this._sessionId);
              if (this._sessionId) {
                this.client?.updateSessionId(this._sessionId);
              }
            }
            // Token expired — clear stored token and show login
            if ((msg as any).type === 'auth_expired') {
              await this.context.secrets.delete(SECRET_TOKEN);
              this._postToWebview({ type: 'needs_login' });
              vscode.window.showWarningMessage('Session expired. Please generate a new token and log in again.');
              return;
            }
            // Pipeline telemetry
            if ((msg as any).type === 'done') {
              track(this.context, 'pipeline_completed');
            } else if ((msg as any).type === 'error') {
              track(this.context, 'pipeline_errored', { message: String((msg as any).message || '').slice(0, 200) });
            }
            this._postToWebview(msg);
          },
            workspacePath,
            httpUrl,
            token,
            (command, cwd) => this._runInTerminal(command, cwd, workspacePath),
            this._sessionId,  // pass session ID for reconnect
          this._instanceId,
        );

        // Health check via HTTP (same as CLI)
        const status = await this.client.health();
        if (status === 'unreachable') {
            this._postToWebview({ type: 'error', message: 'Server not reachable. Start the backend.' });
            return;
        }

        // Connect WS eagerly — keep it alive for the entire chat thread.
        // The ReconnectingWSClient handles all drops/reconnects automatically.
        await this.client.connectWs();
        this._postToWebview({ type: 'ws_status', state: 'connected' });
    }

    // ── Terminal execution ─────────────────────────────────────────────────

    private _openClaudeTerminal?: vscode.Terminal;

    /** Return the user's saved OpenAI key, or empty string if platform keys are in use. */
    private async _getSavedOpenAIKey(): Promise<string> {
        const raw = await this.context.secrets.get(API_KEYS_SECRET);
        if (!raw) {
            return '';
        }
        try {
            const parsed = JSON.parse(raw) as { openai_api_key?: string; use_platform_keys?: boolean };
            if (parsed.use_platform_keys) {
                return '';
            }
            return parsed.openai_api_key ?? '';
        } catch {
            return '';
        }
    }

    /**
     * Open (or reuse) a dedicated terminal running openclaude interactively,
     * wired to the same OpenAI key NoteWeave already uses. If the user typed
     * a prompt in the sidebar, seed it into the terminal so the REPL opens
     * on that task.
     */
    private async _openOpenClaudeTerminal(seedPrompt: string): Promise<void> {
        const workspacePath = vscode.workspace.workspaceFolders?.[0]?.uri.fsPath ?? process.cwd();
        const openAiKey = await this._getSavedOpenAIKey();
        if (!openAiKey) {
            vscode.window.showWarningMessage(
                'NoteWeave: no OpenAI API key saved. openclaude will rely on whatever key is exported in your shell.',
            );
        }

        // Build env for the terminal — inherits parent env, overrides only
        // the pieces openclaude looks for.
        const env: Record<string, string> = {
            CLAUDE_CODE_USE_OPENAI: '1',
            OPENAI_MODEL: process.env.OPENAI_MODEL ?? 'gpt-5.4',
        };
        if (openAiKey) {
            env.OPENAI_API_KEY = openAiKey;
        }

        // Reuse an existing terminal if it's still alive so repeated clicks
        // don't pile up terminals in the panel.
        if (!this._openClaudeTerminal || this._openClaudeTerminal.exitStatus !== undefined) {
            this._openClaudeTerminal = vscode.window.createTerminal({
                name: 'OpenClaude',
                cwd: workspacePath,
                iconPath: new vscode.ThemeIcon('sparkle'),
                env,
                message: '── OpenClaude (interactive) ── Uses your saved OpenAI key.',
            });
        }
        this._openClaudeTerminal.show(true);

        // Launch openclaude. Prefer a global install; fall back to npx so the
        // user gets something running without pre-install.
        const fs = await import('fs');
        const hasGlobal = (() => {
            try {
                const pathEnv = process.env.PATH ?? '';
                return pathEnv.split(':').some((dir) => {
                    try { return fs.existsSync(`${dir}/openclaude`); } catch { return false; }
                });
            } catch { return false; }
        })();
        const launch = hasGlobal ? 'openclaude' : 'npx -y @gitlawb/openclaude@latest';

        const seed = (seedPrompt || '').trim();
        if (seed) {
            // Pass the prompt as a quoted argv to openclaude — interactive mode
            // accepts an optional starting prompt as positional arg.
            const escaped = seed.replace(/'/g, `'\\''`);
            this._openClaudeTerminal.sendText(`${launch} '${escaped}'`);
        } else {
            this._openClaudeTerminal.sendText(launch);
        }

        track(this.context, 'openclaude_terminal_opened', { withPrompt: seed.length > 0 });
    }

    private async _runInTerminal(
        command: string,
        cwd: string,
        workspacePath: string,
    ): Promise<{ stdout: string; stderr: string; exit_code: number }> {
        // Create or reuse terminal with Noteweave branding
        if (!this._terminal || this._terminal.exitStatus !== undefined) {
            this._terminal = vscode.window.createTerminal({
                name: 'Noteweave Agent',
                cwd: workspacePath,
                shellPath: '/bin/bash',
                iconPath: new vscode.ThemeIcon('beaker'),
                message: '── Noteweave Agent Terminal ── Commands run here are controlled by the AI agent.',
            });
            this._terminal.sendText('export PS1="\\[\\e[36m\\]Noteweave\\[\\e[0m\\] $ "');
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
      if (this.view && this._webviewReady) {
            this.view.webview.postMessage(msg);
        return;
        }

      this._pendingWebviewMessages.push(msg);
      if (this._pendingWebviewMessages.length > 1000) {
        this._pendingWebviewMessages.shift();
      }
    }

    private _flushPendingWebviewMessages(): void {
      if (!this.view || !this._webviewReady || this._pendingWebviewMessages.length === 0) {
        return;
      }

      for (const msg of this._pendingWebviewMessages) {
        this.view.webview.postMessage(msg);
      }
      this._pendingWebviewMessages = [];
    }

    // ── HTML ─────────────────────────────────────────────────────────────────

    private _getHtml(webview: vscode.Webview): string {
        const mediaBase = vscode.Uri.file(path.join(this.context.extensionPath, 'media'));
        const scriptUri = webview.asWebviewUri(vscode.Uri.joinPath(mediaBase, 'main.js'));
        const styleUri = webview.asWebviewUri(vscode.Uri.joinPath(mediaBase, 'style.css'));
        const logoUri = webview.asWebviewUri(vscode.Uri.joinPath(mediaBase, 'noteweave-symbol.jpg'));
        const wordmarkUri = webview.asWebviewUri(vscode.Uri.joinPath(mediaBase, 'noteweave-logo.png'));
        const katexCssUri = webview.asWebviewUri(vscode.Uri.joinPath(mediaBase, 'katex', 'katex.min.css'));
        const katexJsUri = webview.asWebviewUri(vscode.Uri.joinPath(mediaBase, 'katex', 'katex.min.js'));
        const nonce = _nonce();

        return /* html */ `<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8">
  <meta http-equiv="Content-Security-Policy"
    content="default-src 'none';
             style-src ${webview.cspSource} 'unsafe-inline' https://api.fontshare.com https://cdn.fontshare.com;
             font-src ${webview.cspSource} https://cdn.fontshare.com data:;
             script-src 'nonce-${nonce}';
             connect-src ws: wss: http: https:;
             media-src mediastream:;
             img-src ${webview.cspSource} data:;">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  <link rel="preconnect" href="https://api.fontshare.com">
  <link href="${styleUri}" rel="stylesheet">
  <link href="${katexCssUri}" rel="stylesheet">
  <script nonce="${nonce}" src="${katexJsUri}"></script>
  <title>Noteweave</title>
</head>
<body>
  <div id="app">
    <div id="header">
      <img id="header-logo" src="${logoUri}" alt="Noteweave" />
      <span id="status-badge" class="hidden" title="All services are operational"><span class="status-badge-dot"></span>Operational</span>
      <div class="header-right">
        <button id="btn-new-chat" class="header-icon-btn" title="New session"><svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M5 12h14"/><path d="M12 5v14"/></svg></button>
        <div class="more-menu-wrap">
          <button id="btn-more" class="header-icon-btn" title="More options"><svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="1"/><circle cx="19" cy="12" r="1"/><circle cx="5" cy="12" r="1"/></svg></button>
          <div id="more-menu" class="hidden">
            <div class="more-menu-item" id="btn-status"><svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M3 3v18h18"/><path d="m19 9-5 5-4-4-3 3"/></svg><span>Pipeline Status</span></div>
            <div class="more-menu-item" id="btn-history"><svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="10"/><polyline points="12 6 12 12 16 14"/></svg><span>Session History</span></div>
            <div class="more-menu-item" id="btn-keys"><svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="m15.5 7.5 2.3 2.3a1 1 0 0 0 1.4 0l2.1-2.1a1 1 0 0 0 0-1.4L19 4"/><path d="m21 2-9.6 9.6"/><circle cx="7.5" cy="15.5" r="5.5"/></svg><span>API Keys</span></div>
            <div class="more-menu-item" id="btn-login"><svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M15 3h4a2 2 0 0 1 2 2v14a2 2 0 0 1-2 2h-4"/><polyline points="10 17 15 12 10 7"/><line x1="15" y1="12" x2="3" y2="12"/></svg><span>Login</span></div>
          </div>
        </div>
      </div>
    </div>

    <!-- Keys panel -->
    <div id="keys-panel" class="hidden panel-overlay">
      <div class="panel-header">
        <span class="panel-title">API Keys</span>
        <div class="panel-header-actions">
          <button class="panel-close-btn" data-panel="keys-panel" title="Close"><svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M18 6 6 18"/><path d="m6 6 12 12"/></svg></button>
        </div>
      </div>
      <div class="panel-body">
        <div class="keys-mode-row">
          <label class="keys-radio"><input type="radio" name="keys-mode" value="platform" checked> Use platform keys</label>
          <label class="keys-radio"><input type="radio" name="keys-mode" value="own"> Bring your own keys</label>
        </div>
        <div id="byok-fields" class="hidden">
          <label class="key-label">Anthropic<input id="key-anthropic" type="password" placeholder="sk-ant-…" /></label>
          <label class="key-label">OpenAI<input id="key-openai" type="password" placeholder="sk-…" /></label>
          <label class="key-label">Semantic Scholar<input id="key-s2" type="password" placeholder="API key" /></label>
        </div>
        <div class="keys-footer">
          <span id="keys-status"></span>
          <button id="btn-save-keys">Save</button>
        </div>
      </div>
    </div>

    <!-- History panel -->
    <div id="history-panel" class="hidden panel-overlay">
      <div class="panel-header">
        <span class="panel-title">Session History</span>
        <div class="panel-header-actions">
          <button id="btn-clear-history" class="history-clear-btn hidden">Clear</button>
          <button class="panel-close-btn" data-panel="history-panel" title="Close"><svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M18 6 6 18"/><path d="m6 6 12 12"/></svg></button>
        </div>
      </div>
      <div class="panel-body">
        <div id="history-list"></div>
      </div>
    </div>

    <!-- Tool approval panel -->
    <div id="tool-approval-panel" class="hidden">
      <div class="tool-approval-info">
        <span class="tool-approval-icon"></span>
        <div class="tool-approval-body">
          <span class="tool-approval-name"></span>
          <span class="tool-approval-args"></span>
        </div>
      </div>
      <div class="tool-approval-actions">
        <button id="btn-tool-approve" class="tool-approve-btn"><svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><polyline points="20 6 9 17 4 12"/></svg> Allow</button>
        <button id="btn-tool-deny" class="tool-deny-btn"><svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M18 6 6 18"/><path d="m6 6 12 12"/></svg> Deny</button>
      </div>
    </div>

    <div id="token-limit-popup" class="hidden">
      <div class="token-limit-card" role="dialog" aria-modal="true" aria-labelledby="token-limit-title">
        <div class="panel-header">
          <span class="panel-title" id="token-limit-title">Daily Limit Reached</span>
          <div class="panel-header-actions">
            <button id="btn-close-token-limit" class="panel-close-btn" title="Close"><svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M18 6 6 18"/><path d="m6 6 12 12"/></svg></button>
          </div>
        </div>
        <div class="panel-body token-limit-body">
          <div class="token-limit-message">You’ve used all of your Noteweave tokens for now.</div>
          <div class="token-limit-subtext">You can come back after 24 hours, or continue right away with your own API keys.</div>
          <div class="token-limit-return" id="token-limit-return-time"></div>
          <div class="token-limit-actions">
            <button id="btn-token-limit-wait" class="token-limit-secondary-btn" type="button">Come back in 24 hours</button>
            <button id="btn-token-limit-byok" class="token-limit-primary-btn" type="button">Use your own API keys</button>
          </div>
        </div>
      </div>
    </div>

    <div id="messages">
      <div id="welcome-screen">
        <img class="welcome-logo" src="${wordmarkUri}" alt="Noteweave" />
        <div class="welcome-title">Research with Noteweave</div>
        <div class="welcome-sub">Plan research, search papers, analyze literature, and generate experiment plans.</div>
      </div>
    </div>

    <div id="review-panel" class="hidden">
      <button id="btn-approve"><svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><polyline points="20 6 9 17 4 12"/></svg> Accept &amp; Finish</button>
      <button id="btn-cycle"><svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M21 2v6h-6"/><path d="M3 12a9 9 0 0 1 15-6.7L21 8"/><path d="M3 22v-6h6"/><path d="M21 12a9 9 0 0 1-15 6.7L3 16"/></svg> Revise</button>
    </div>

    <!-- @ file picker popup -->
    <div id="file-picker" class="hidden">
      <div class="file-picker-header">
        <input id="file-search-input" type="text" placeholder="Search files…" />
      </div>
      <div id="file-picker-list"></div>
    </div>

    <!-- Modes dropdown panel -->
    <!-- Input area -->
    <div id="input-area">
      <div id="file-chips" class="hidden"></div>
      <div class="input-text-row">
        <textarea id="input" placeholder="What do you want to research?" rows="2"></textarea>
        <button id="btn-mic" class="input-tool-btn" title="Voice input"><svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M12 2a3 3 0 0 0-3 3v7a3 3 0 0 0 6 0V5a3 3 0 0 0-3-3Z"/><path d="M19 10v2a7 7 0 0 1-14 0v-2"/><line x1="12" x2="12" y1="19" y2="22"/></svg></button>
      </div>
      <div id="voice-status" class="voice-status hidden" aria-live="polite"></div>
      <div class="input-actions">
        <div class="input-left-actions">
          <button id="btn-attach" class="input-tool-btn" title="Attach files"><svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M5 12h14"/><path d="M12 5v14"/></svg></button>
          <button id="btn-slash" class="input-tool-btn" title="Commands (/)"><span class="slash-btn-icon"><svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="10"/><polygon points="16.24 7.76 14.12 14.12 7.76 16.24 9.88 9.88 16.24 7.76"/></svg></span><span class="slash-label">Explore</span></button>
          <div id="slash-menu" class="hidden">
            <div class="slash-menu-title">COMMANDS</div>
            <div class="slash-item selected" data-cmd="/explore" data-desc="Search papers, read PDFs, plan research, deep analysis">
              <span class="slash-icon"><svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="10"/><polygon points="16.24 7.76 14.12 14.12 7.76 16.24 9.88 9.88 16.24 7.76"/></svg></span>
              <span class="slash-text"><span class="slash-cmd">Explore</span><span class="slash-desc">Search, plan, read &amp; analyze papers</span></span>
              <span class="slash-check"><svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5" stroke-linecap="round" stroke-linejoin="round"><polyline points="20 6 9 17 4 12"/></svg></span>
            </div>
            <div class="slash-item" data-cmd="/execution" data-desc="Code, experiments, and implementation (early)">
              <span class="slash-icon"><svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><polyline points="16 18 22 12 16 6"/><polyline points="8 6 2 12 8 18"/></svg></span>
              <span class="slash-text"><span class="slash-cmd">Execution</span><span class="slash-desc">Code &amp; experiments (stub)</span></span>
              <span class="slash-check"></span>
            </div>
            <div class="slash-item" data-cmd="/coding" data-desc="Smart coding: context-aware planning, code generation, approval, then run">
              <span class="slash-icon"><svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><polyline points="16 18 22 12 16 6"/><polyline points="8 6 2 12 8 18"/><line x1="12" y1="2" x2="12" y2="22"/></svg></span>
              <span class="slash-text"><span class="slash-cmd">Coding</span><span class="slash-desc">Plan, generate, approve &amp; run experiments</span></span>
              <span class="slash-check"></span>
            </div>
            <div class="slash-item" data-cmd="/openclaude" data-desc="Run execution through the openclaude CLI (streams in sidebar)">
              <span class="slash-icon"><svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M12 3v18"/><path d="M3 12h18"/><circle cx="12" cy="12" r="9"/></svg></span>
              <span class="slash-text"><span class="slash-cmd">OpenClaude</span><span class="slash-desc">Execution via openclaude CLI</span></span>
              <span class="slash-check"></span>
            </div>
            <div class="slash-item" data-cmd="/openclaude-term" data-desc="Pop a terminal running openclaude interactively">
              <span class="slash-icon"><svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><polyline points="4 17 10 11 4 5"/><line x1="12" y1="19" x2="20" y2="19"/></svg></span>
              <span class="slash-text"><span class="slash-cmd">OpenClaude → Terminal</span><span class="slash-desc">Interactive ink UI in a new terminal</span></span>
              <span class="slash-check"></span>
            </div>
            <div class="slash-item hidden" data-cmd="/status" data-desc="Show current pipeline state">
              <span class="slash-icon"><svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M3 3v18h18"/><path d="m19 9-5 5-4-4-3 3"/></svg></span>
              <span class="slash-text"><span class="slash-cmd">Status</span><span class="slash-desc">Show pipeline state</span></span>
              <span class="slash-check"></span>
            </div>
            <div class="slash-item hidden" data-cmd="/clear" data-desc="Clear chat and start fresh">
              <span class="slash-icon"><svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M3 6h18"/><path d="M19 6v14c0 1-1 2-2 2H7c-1 0-2-1-2-2V6"/><path d="M8 6V4c0-1 1-2 2-2h4c1 0 2 1 2 2v2"/></svg></span>
              <span class="slash-text"><span class="slash-cmd">Clear</span><span class="slash-desc">Clear chat, start fresh</span></span>
              <span class="slash-check"></span>
            </div>
          </div>
          <span id="file-context" class="file-context hidden" title="Current file context"><svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M15 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V7Z"/><path d="M14 2v4a2 2 0 0 0 2 2h4"/><path d="M10 13H8"/><path d="M16 17H8"/><path d="M16 13h-2"/></svg><span id="file-context-text"></span></span>
        </div>
        <div class="input-right-actions">
          <!-- Mode selector hidden — only exploration agent for now -->
          <div class="mode-select-wrap" style="display:none">
            <button id="btn-mode" class="input-tool-btn mode-btn" title="Agent mode"><span class="mode-btn-label">Auto</span></button>
            <div id="modes-panel" class="hidden"></div>
          </div>
          <button id="btn-send" title="Send (Enter)"><svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="m5 12 7-7 7 7"/><path d="M12 19V5"/></svg></button>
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
