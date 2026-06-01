import * as vscode from 'vscode';
import * as path from 'path';
import WebSocket from 'ws';
import { FileSystemBridge } from './FileSystemBridge';
import { BftsRunner } from './BftsRunner';
import { isClaudeCodeInstalled } from './ClaudeCodeBridge';
import { fetchPdf } from './PdfFetcher';

/**
 * Noteweave AgentClient — ReconnectingWSClient.
 *
 * This is the ONLY component that knows about connectivity. It reconnects with
 * exponential backoff. On every successful reconnect, the server sends a
 * session_snapshot with any pending action. Client re-executes it, sends
 * observation back. Worker unblocks. Nobody else in the stack ever knew the
 * connection dropped.
 *
 * Three rules:
 *   1. WS drops are transport blips, never state changes.
 *   2. Outbound messages are queued, never dropped.
 *   3. UI only hears about disconnects after 4+ failed attempts (~10s).
 */

export type BackendMessage =
    | { type: 'agent_switch';  agent: string; description: string }
    | { type: 'thought';       agent: string; text: string }
    | { type: 'action';        agent: string; tool: string; args: Record<string, any> }
    | { type: 'permission_request'; agent: string; tool: string; args: Record<string, any>; summary: string }
    | { type: 'chat_title'; title: string }
    | { type: 'stream';        agent: string; text: string }
    | { type: 'user_message';  text: string; source?: string }
    | { type: 'tool_call';     agent: string; tool: string; args: string }
    | { type: 'tool_result';   tool: string; result: string }
    | { type: 'draft_section'; section_key: string; section_title: string; content: string }
    | { type: 'restore_start'; count?: number }
    | { type: 'restore_end' }
    | { type: 'session_snapshot'; status: string; current_agent: string; pipeline_active: boolean; pending_input?: { kind: string; question?: string; tool?: string; agent?: string; args?: Record<string, any> } | null; history_count: number; session_id: string; job_id?: string; last_error?: string }
    | { type: 'done';          message: string }
    | { type: 'error';         message: string }
    | { type: 'ping' }
    | { type: 'idle_timeout' }
    | { type: 'quota_exceeded'; message: string }
    | { type: 'reconnected';   replayed: number };

// ── Reconnect timing ──
// Active pipeline: fast (500ms → 8s). Idle: slow (2s → 60s). Never give up.
const RECONNECT_ACTIVE_MS = [500, 1000, 2000, 4000, 8000, 8000, 8000];
const RECONNECT_IDLE_MS   = [2000, 5000, 10000, 30000, 60000, 60000];

// Only notify UI of disconnect after this many failed attempts.
// 4 active attempts ≈ 7.5s, 4 idle attempts ≈ 17s — sub-10s drops invisible.
const DISCONNECT_NOTIFY_THRESHOLD = 4;

// Message types that are persisted in Redis msg_buffer (for _lastMsgIndex tracking).
const BUFFERED_TYPES = new Set([
    'agent_switch', 'thought', 'action', 'stream', 'done', 'error',
    'user_message', 'draft_section', 'tool_call', 'tool_result', 'quota_exceeded',
    'paper_progress', 'context_usage',
]);

export class AgentClient {
    private ws: WebSocket | null = null;
    private sessionId: string;
    private instanceId: string;
    private fsBridge: FileSystemBridge;

    // ── Connection state ──
    private _destroyed = false;
    private _reconnectAttempt = 0;
    private _reconnectTimer: ReturnType<typeof setTimeout> | null = null;
    private _connecting = false;
    private _connectingPromise: Promise<boolean> | null = null;

    // ── Session state ──
    private _pipelineActive = false;
    private _lastMsgIndex = 0;
    private _pendingOutbound: object[] = [];  // queued while WS down
    private _isRestoring = false;  // true between restore_start/restore_end — don't re-execute tools

    private _bftsRunner: BftsRunner | null = null;

    constructor(
        private readonly onMessage: (msg: BackendMessage) => void,
        private readonly workspacePath: string,
        private readonly serverUrl: string,
        private readonly authToken: string,
        private readonly onTerminalCommand?: (command: string, cwd: string) => Promise<{ stdout: string; stderr: string; exit_code: number }>,
        existingSessionId?: string,
        existingInstanceId?: string,
    ) {
        this.sessionId = existingSessionId || 'current';
        this.instanceId = existingInstanceId || `inst_${Date.now()}`;
        this.fsBridge = new FileSystemBridge(workspacePath);
        console.log(`[NW] AgentClient created: session=${this.sessionId} instance=${this.instanceId} workspace=${workspacePath}`);
    }

    // ── Accessors ──

    getSessionId(): string { return this.sessionId; }
    getInstanceId(): string { return this.instanceId; }
    get isPipelineActive(): boolean { return this._pipelineActive; }
    get isConnected(): boolean { return this.ws?.readyState === WebSocket.OPEN; }

    updateSessionId(id: string): void { if (id) this.sessionId = id; }

    // ── HTTP endpoints ──

    async health(): Promise<string> {
        try {
            const resp = await fetch(`${this.serverUrl}/health`);
            return await resp.text();
        } catch { return 'unreachable'; }
    }

    async chat(message: string, history: { role: string; content: string }[] = []): Promise<string> {
        this.onMessage({ type: 'stream', agent: 'assistant', text: '' });
        const resp = await fetch(`${this.serverUrl}/chat`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json', 'Authorization': `Bearer ${this.authToken}` },
            body: JSON.stringify({ message, history }),
        });
        if (!resp.ok) { this.onMessage({ type: 'error', message: `Chat error: ${resp.status}` }); return ''; }
        const reader = resp.body?.getReader();
        if (!reader) return '';
        const decoder = new TextDecoder();
        let full = '';
        while (true) {
            const { done, value } = await reader.read();
            if (done) break;
            for (const line of decoder.decode(value, { stream: true }).split('\n')) {
                if (line.startsWith('data: ')) {
                    const chunk = line.slice(6);
                    if (chunk === '[DONE]') break;
                    full += chunk;
                    this.onMessage({ type: 'stream', agent: 'assistant', text: chunk });
                }
            }
        }
        return full;
    }

    // ═══════════════════════════════════════════════════════════════════════════
    // ── WebSocket — ReconnectingWSClient ──
    // ═══════════════════════════════════════════════════════════════════════════

    /**
     * Connect (or reconnect) the WebSocket. Deduplicates concurrent calls.
     * Returns true if connection succeeded.
     */
    async connectWs(): Promise<boolean> {
        // Deduplicate: if already connecting, return the in-flight promise
        if (this._connectingPromise) {
            console.log('[NW][ws] connectWs: reusing in-flight promise');
            return this._connectingPromise;
        }
        if (this.ws?.readyState === WebSocket.OPEN) return true;

        if (this._reconnectTimer) { clearTimeout(this._reconnectTimer); this._reconnectTimer = null; }

        this._connecting = true;
        this._connectingPromise = this._doConnect();
        try { return await this._connectingPromise; }
        finally { this._connecting = false; this._connectingPromise = null; }
    }

    private _doConnect(): Promise<boolean> {
        const wsUrl = this.serverUrl.replace('http://', 'ws://').replace('https://', 'wss://');
        // Identifying the host IDE is fiddly because Cursor / Windsurf / VSCodium
        // are VS Code forks that sometimes leave vscode.env.appName as
        // "Visual Studio Code" — so naive appName lookups collapse all forks
        // onto the same label and the dashboard pill only ever shows "VS Code".
        //
        // vscode.env.uriScheme is the fork's deep-link scheme — it's set by the
        // build (electron-builder / product.json) and is stable across versions:
        //   VS Code     → 'vscode'
        //   Cursor      → 'cursor'
        //   Windsurf    → 'windsurf'
        //   VSCodium    → 'vscodium'
        //   code-server → 'code-server'
        // We map it to a friendly label; if the scheme is unknown we fall back
        // to appName so a brand-new fork still shows up as itself.
        const uriScheme = (vscode.env && vscode.env.uriScheme) || '';
        const appName = (vscode.env && vscode.env.appName) || '';
        const SCHEME_TO_LABEL: Record<string, string> = {
            'vscode': 'Visual Studio Code',
            'vscode-insiders': 'VS Code Insiders',
            'cursor': 'Cursor',
            'windsurf': 'Windsurf',
            'vscodium': 'VSCodium',
            'code-server': 'code-server',
            'trae': 'Trae',
        };
        const hostApp = SCHEME_TO_LABEL[uriScheme.toLowerCase()] || appName || uriScheme || 'Unknown';
        const url = `${wsUrl}/ws/${this.sessionId}?token=${this.authToken}&last_index=${this._lastMsgIndex}&instance_id=${encodeURIComponent(this.instanceId)}&host_app=${encodeURIComponent(hostApp)}`;
        console.log(`[NW][ws] Connecting: session=${this.sessionId} last_index=${this._lastMsgIndex} attempt=${this._reconnectAttempt}`);

        return new Promise((resolve) => {
            // Close stale socket without triggering onclose reconnect
            if (this.ws && this.ws.readyState !== WebSocket.CLOSED) {
                console.log(`[NW][ws] Closing stale socket (readyState=${this.ws.readyState})`);
                this.ws.onclose = null;
                this.ws.close();
            }

            this.ws = new WebSocket(url);

            this.ws.onopen = () => {
                console.log(`[NW][ws] Connected! (was attempt #${this._reconnectAttempt}, pending=${this._pendingOutbound.length})`);
                this._reconnectAttempt = 0;
                this.onMessage({ type: 'ws_status', state: 'connected' } as any);

                // Flush queued outbound messages (observations, answers, etc.)
                if (this._pendingOutbound.length > 0) {
                    console.log(`[NW][ws] Flushing ${this._pendingOutbound.length} queued messages`);
                }
                while (this._pendingOutbound.length > 0) {
                    this.ws!.send(JSON.stringify(this._pendingOutbound.shift()!));
                }
                resolve(true);
            };

            this.ws.onmessage = async (event) => {
                const msg = JSON.parse(event.data as string);
                await this._handleMessage(msg);
            };

            this.ws.onerror = (ev) => {
                console.error(`[NW][ws] WebSocket error (readyState=${this.ws?.readyState})`);
            };

            this.ws.onclose = (ev) => {
                console.warn(`[NW][ws] Closed: code=${ev.code} reason=${ev.reason || '(none)'} clean=${ev.wasClean} destroyed=${this._destroyed} pipeline=${this._pipelineActive}`);
                if (this._destroyed) return;

                // Idle timeout from server — don't reconnect
                if (ev.code === 4002) {
                    console.log('[NW][ws] Idle timeout — not reconnecting');
                    this.onMessage({ type: 'ws_status', state: 'disconnected' } as any);
                    return;
                }

                // Auth failed — token expired or invalid. Don't reconnect, prompt re-login.
                if (ev.code === 4001) {
                    console.log('[NW][ws] Auth failed (4001) — token expired');
                    this.onMessage({ type: 'auth_expired' } as any);
                    return;
                }

                // Schedule reconnect — always. Active = fast, idle = slow.
                const delays = this._pipelineActive ? RECONNECT_ACTIVE_MS : RECONNECT_IDLE_MS;
                const idx = Math.min(this._reconnectAttempt, delays.length - 1);
                const delay = delays[idx];
                this._reconnectAttempt++;
                console.log(`[NW][ws] Scheduling reconnect in ${delay}ms (attempt #${this._reconnectAttempt}, pipeline=${this._pipelineActive})`);

                // Only tell UI about disconnect after several failures
                if (this._reconnectAttempt >= DISCONNECT_NOTIFY_THRESHOLD) {
                    console.log('[NW][ws] Notifying UI of disconnect');
                    this.onMessage({ type: 'ws_status', state: 'reconnecting' } as any);
                }

                this._reconnectTimer = setTimeout(() => this.connectWs(), delay);
            };

            // Timeout — resolve false if not connected in 5s
            setTimeout(() => {
                if (this.ws?.readyState !== WebSocket.OPEN) resolve(false);
            }, 5000);
        });
    }

    /**
     * Send a message to the server. If WS is down, queue it for flush on reconnect.
     * Messages are NEVER dropped.
     */
    sendWs(msg: object): void {
        const t = (msg as any).type;
        if (this.ws?.readyState === WebSocket.OPEN) {
            this.ws.send(JSON.stringify(msg));
        } else {
            this._pendingOutbound.push(msg);
            console.log(`[NW][ws] Queued (${this._pendingOutbound.length} pending): type=${t}`);
        }
    }

    /** Restore session on webview reload — reconnect with full replay. */
    async restoreSession(): Promise<void> {
        console.log('[NW] restoreSession: resetting index to 0, reconnecting');
        this._lastMsgIndex = 0;
        if (this.ws?.readyState === WebSocket.OPEN) {
            this.sendWs({ type: 'reconnect', last_index: 0 });
            return;
        }
        await this.connectWs();
    }

    /** Push a chat-history transcript to the backend so the agent has prior
     *  context after a resume. The host reads the on-disk JSON and calls
     *  this; backend folds the messages into msg_buffer (only if empty —
     *  it won't clobber an actively-running session). */
    sendRehydrate(messages: object[]): void {
        if (!Array.isArray(messages) || messages.length === 0) { return; }
        console.log(`[NW] sendRehydrate: ${messages.length} messages`);
        this.sendWs({ type: 'rehydrate', messages });
    }

    /** Start a pipeline run, or forward a mid-run interjection. */
    async runPipeline(
        message: string,
        opts: { interject?: boolean; modelOverrides?: Record<string, string> } = {},
    ): Promise<void> {
        console.log(`[NW] runPipeline${opts.interject ? ' (interject)' : ''}: ${message.slice(0, 80)}`);
        if (!this.ws || this.ws.readyState !== WebSocket.OPEN) {
            const ok = await this.connectWs();
            if (!ok) {
                this.onMessage({ type: 'error', message: 'Failed to connect to server. Is the backend running?' });
                return;
            }
        }
        const scan = await this._scanWorkspace();
        this.sendWs({ type: 'workspace_path', path: this.workspacePath, workspace_summary: scan });
        // The interject flag tells the backend to route this message to the
        // answer queue (picked up by the running agent's interjection listener)
        // instead of spawning a fresh pipeline job.
        const payload: any = { type: 'message', text: message, interject: !!opts.interject };
        if (opts.modelOverrides && Object.keys(opts.modelOverrides).length > 0) {
            payload.model_overrides = opts.modelOverrides;
        }
        this.sendWs(payload);
        if (!opts.interject) {
            this._pipelineActive = true;
        }
    }

    private async _scanWorkspace(): Promise<string> {
        const lines: string[] = [`## Workspace: ${this.workspacePath}\n`];
        try {
            const stages = ['plan', 'hypothesis', 'coding', 'draft', 'review'];
            const foundStages: string[] = [];
            for (const stage of stages) {
                const res = await this.fsBridge.readFile(`.noteweave/context_${stage}.md`);
                if (res.ok && res.content) {
                    foundStages.push(stage);
                    lines.push(`### Prior ${stage} context\n${res.content.slice(0, 500)}\n`);
                }
            }
            if (foundStages.length > 0) {
                lines.splice(1, 0, `**Prior work found:** ${foundStages.join(', ')}\n`);
            } else {
                lines.splice(1, 0, '**Fresh workspace** — no prior Noteweave context.\n');
            }

            // Live .noteweave/ file index. The agent's prompts say "only
            // mention a file if it's in the workspace block" — this is
            // that block. Without it the model defaults to claiming files
            // like .noteweave/memory.md exist when they don't.
            const ntwListing = await this._listNoteweaveTree();
            if (ntwListing) {
                lines.push(`### .noteweave/ contents (live index — paths NOT in this list do not exist on disk)\n\`\`\`\n${ntwListing}\n\`\`\`\n`);
            } else {
                lines.push('### .noteweave/ contents\n_(empty — no files have been written yet this session)_\n');
            }
        } catch { /* non-critical */ }
        return lines.join('\n');
    }

    /** Recursively list `.noteweave/` files (relative paths), capped so we
     *  don't blow the prompt budget. Skips paper PDFs but keeps their
     *  metadata + analyses. */
    private async _listNoteweaveTree(): Promise<string> {
        const out: string[] = [];
        const MAX_ENTRIES = 80;
        const walk = async (relDir: string): Promise<void> => {
            if (out.length >= MAX_ENTRIES) { return; }
            const listing = await this.fsBridge.listFiles(relDir);
            if (listing.startsWith('Error:') || listing === '(empty directory)') {
                return;
            }
            for (const line of listing.split('\n')) {
                if (out.length >= MAX_ENTRIES) { break; }
                const name = line.trim();
                if (!name) { continue; }
                const child = `${relDir}/${name.replace(/\/$/, '')}`;
                if (name.endsWith('/')) {
                    await walk(child);
                } else if (/\.pdf$/i.test(name)) {
                    // PDFs are binary; list the directory but not the file itself.
                    continue;
                } else {
                    out.push(child);
                }
            }
        };
        try {
            await walk('.noteweave');
        } catch {
            return '';
        }
        if (out.length === MAX_ENTRIES) {
            out.push(`(...truncated at ${MAX_ENTRIES} entries)`);
        }
        return out.sort().join('\n');
    }

    sendUserAnswer(text: string): void {
        console.log(`[NW] sendUserAnswer: ${text.slice(0, 80)}`);
        this.sendWs({ type: 'user_answer', text });
    }
    sendApproval(decision: 'approve' | 'cycle'): void {
        console.log(`[NW] sendApproval: ${decision}`);
        this.sendWs({ type: 'approval', decision });
    }
    sendModeChange(mode: 'ask' | 'auto' | 'plan' | 'execute'): void {
        console.log(`[NW] sendModeChange: ${mode}`);
        this.sendWs({ type: 'mode_change', mode });
    }
    sendToolApproval(payload: { approved: boolean; tool: string; remember?: boolean; reason?: string }): void {
        console.log(`[NW] sendToolApproval: tool=${payload.tool} approved=${payload.approved} remember=${!!payload.remember}`);
        this.sendWs({
            type: 'tool_approval',
            approved: payload.approved,
            tool: payload.tool,
            remember: Boolean(payload.remember),
            reason: payload.reason || '',
        });
    }
    sendStop(): void {
        console.log('[NW] sendStop');
        this.sendWs({ type: 'stop' }); this._pipelineActive = false;
    }

    /** Request immediate compaction of the conversation history. The
     *  backend will summarize older turns into `session.state['history_summary']`
     *  and emit a `context_usage` event so the meter drops back. */
    sendCompactRequest(): void {
        console.log('[NW] sendCompactRequest');
        this.sendWs({ type: 'compact' });
    }

    /**
     * Switch to a new chat session. Closes the old WS cleanly and reconnects
     * with the new session ID. Token and client are reused — no re-auth needed.
     */
    async switchSession(newSessionId: string): Promise<void> {
        console.log(`[NW] switchSession: ${this.sessionId} → ${newSessionId}`);
        this.sessionId = newSessionId;
        this._lastMsgIndex = 0;
        this._pipelineActive = false;
        this._pendingOutbound = [];

        // Close old WS without triggering auto-reconnect
        if (this._reconnectTimer) { clearTimeout(this._reconnectTimer); this._reconnectTimer = null; }
        if (this.ws) {
            this.ws.onclose = null;  // prevent reconnect to old session
            this.ws.close();
            this.ws = null;
        }

        // Connect fresh with new session ID
        await this.connectWs();
    }

    disconnect(): void {
        console.log('[NW] disconnect called');
        this._destroyed = true;
        if (this._reconnectTimer) clearTimeout(this._reconnectTimer);
        this.ws?.close();
    }

    // ═══════════════════════════════════════════════════════════════════════════
    // ── Message handler ──
    // ═══════════════════════════════════════════════════════════════════════════

    private async _handleMessage(msg: any): Promise<void> {
        const t = msg.type;

        // ── Heartbeat ──
        if (t === 'ping') { this.sendWs({ type: 'pong' }); return; }

        // Log all non-ping messages
        if (t !== 'stream') {  // stream is too noisy
            console.log(`[NW][msg] type=${t}${msg._synthetic ? ' (synthetic)' : ''}`);
        }

        // ── Control messages (not in Redis buffer — don't increment index) ──
        if (t === 'reconnected') {
            console.log(`[NW][msg] Reconnected: replayed=${msg.replayed}`);
            return;
        }

        // Restore control messages — not in buffer, don't increment index.
        // While restoring, client-side tool actions must NOT re-execute —
        // just display them. The worker already has the original observations
        // stored in Redis; re-running write_file / run_code would be a bug.
        if (t === 'restore_start') {
            this._isRestoring = true;
            this.onMessage(msg);
            return;
        }
        if (t === 'restore_end') {
            this._isRestoring = false;
            this.onMessage(msg);
            return;
        }

        if (t === 'idle_timeout') {
            console.log('[NW][msg] Idle timeout from server');
            this._pipelineActive = false;
            this.onMessage(msg);
            return;
        }

        if (t === 'session_snapshot') {
            console.log(`[NW][msg] Snapshot: status=${msg.status} pipeline=${msg.pipeline_active} pending=${msg.pending_input?.kind || 'none'} history=${msg.history_count}`);
            this._pipelineActive = !!msg.pipeline_active;

            // If worker is blocked waiting for a client-side tool result that was
            // lost when the WS dropped, re-execute it now.
            const pending = msg.pending_input;
            if (pending?.kind === 'client_tool' && pending.tool && pending.args) {
                console.log(`[NW][msg] Re-executing pending client tool: ${pending.tool}`);
                const synthetic = { type: 'action', agent: pending.agent || 'system', tool: pending.tool, args: pending.args, _synthetic: true };
                await this._handleMessage(synthetic);
            }
            // If worker is blocked waiting for a user permission decision,
            // re-surface the prompt to the UI.
            if (pending?.kind === 'permission_request' && pending.tool) {
                console.log(`[NW][msg] Re-surfacing pending permission_request: ${pending.tool}`);
                this.onMessage({
                    type: 'permission_request',
                    agent: pending.agent || 'agent',
                    tool: pending.tool,
                    args: pending.args || {},
                    summary: `Agent wants to call ${pending.tool}.`,
                } as any);
            }

            this.onMessage(msg);
            return;
        }

        // ── Buffered message types — track index for replay ──
        // Don't increment for synthetic actions (re-executed from session_snapshot)
        if (BUFFERED_TYPES.has(t) && !msg._synthetic) {
            this._lastMsgIndex++;
        }

        // ── Client-side tool execution ──
        if (t === 'action') {
            await this._handleAction(msg);
            return;
        }

        // ── Pipeline lifecycle ──
        if (t === 'done' || t === 'error') {
            console.log(`[NW][msg] Pipeline ${t}: ${msg.message || ''}`);
            this._pipelineActive = false;
        }

        // ── Everything else → forward to UI ──
        this.onMessage(msg);
    }

    private _reportToolFailure(tool: string, error: unknown): void {
        const message = error instanceof Error ? error.message : String(error);
        console.error(`[NW][tool] ${tool} FAILED: ${message}`);
        this.sendWs({ type: 'observation', tool, result: `Error: ${message}` });
        this.onMessage({ type: 'tool_result', tool, result: `Error: ${message}` });
    }

    // Whitelist of basenames that should auto-open when the agent writes
    // them. Restricting to high-value artifacts avoids noise from per-stage
    // machine-internal files (context_scoping.md, context_orchestrator.md,
    // metadata.json, etc.). PDFs are handled separately by extension below.
    private static readonly _AUTO_OPEN_MD_BASENAMES: ReadonlySet<string> = new Set([
        'context_exploration.md',
        'papers_found.md',
        'analysis.md',          // per-paper E3 critique
        'deep-analysis.md',     // parent cross-paper synthesis
        'instructions.md',      // master experimental plan
    ]);

    /**
     * Auto-open a freshly-written file in the editor using a preview tab.
     *
     * Two reasons this matters:
     *   1. UX — the user sees the artifact materialize as soon as the
     *      agent writes it, without needing to click anything.
     *   2. Tab management — previous behavior used `preview: false` so
     *      EVERY write opened a NEW permanent tab. A turn that wrote
     *      papers_found.md → analysis.md → instructions.md ended with
     *      3 tabs side-by-side. `preview: true` (Cursor-like) reuses
     *      the same italic-titled tab so the THIRD write replaces the
     *      first two, leaving exactly 1 tab showing the latest file.
     *
     * Respects `noteweave.autoOpenWrittenFiles` setting (default true).
     * Whitelisted to .md basenames in _AUTO_OPEN_MD_BASENAMES plus all
     * .pdf files. Other writes (paper.tex, references.bib, code files,
     * metadata.json) are silent — user can still click the inline CTA
     * pill to open them.
     */
    private async _maybeAutoOpen(rawPath: string): Promise<void> {
        if (!rawPath) return;
        if (this._isRestoring) return;  // history replay — don't pop tabs
        try {
            const cfg = vscode.workspace.getConfiguration('noteweave');
            if (!cfg.get<boolean>('autoOpenWrittenFiles', true)) return;
        } catch { /* missing config object → default true */ }

        const lowered = rawPath.toLowerCase();
        const basename = path.basename(lowered);
        const isPdf = lowered.endsWith('.pdf');
        const isWhitelistedMd = basename.endsWith('.md')
            && AgentClient._AUTO_OPEN_MD_BASENAMES.has(basename);
        if (!isPdf && !isWhitelistedMd) return;

        // Resolve relative path against workspace root (matches the
        // path resolution already used by the open_file message handler
        // in ChatHost.ts).
        const resolved = path.isAbsolute(rawPath)
            ? rawPath
            : this.workspacePath
                ? path.join(this.workspacePath, rawPath)
                : rawPath;
        const uri = vscode.Uri.file(resolved);

        // The file was JUST written by fsBridge.writeFile — it's
        // guaranteed to exist. No fs.stat needed (saves an IO roundtrip).
        try {
            if (isPdf) {
                // VS Code's PDF preview uses the built-in 'vscode.open'
                // command. The 'preview: true' option here also enables
                // tab reuse for PDFs.
                await vscode.commands.executeCommand('vscode.open', uri, {
                    preview: true,
                    preserveFocus: true,  // don't yank focus off the chat
                });
            } else {
                const doc = await vscode.workspace.openTextDocument(uri);
                await vscode.window.showTextDocument(doc, {
                    preview: true,        // reuse same preview tab
                    preserveFocus: true,  // keep cursor in chat
                });
            }
        } catch (e) {
            // Best-effort. If the editor can't open (e.g. file just got
            // deleted by user, or workspace permissions), don't bubble.
            console.warn(`[NW] auto-open failed for ${rawPath}:`,
                e instanceof Error ? e.message : String(e));
        }
    }


    private async _handleAction(msg: any): Promise<void> {
        const tool: string = msg.tool;
        const args: Record<string, any> = msg.args || {};
        // Backend marks internal probes (e.g. pipeline path migration checks)
        // with silent:true. We still execute the tool and send the observation
        // back over WS, but suppress tool_call / tool_result UI events so they
        // don't render as pills.
        const silent: boolean = !!msg.silent;
        const uiEmit = (m: any) => { if (!silent) this.onMessage(m); };
        console.log(`[NW][tool] Action: agent=${msg.agent} tool=${tool}${silent ? ' (silent)' : ''}${msg._synthetic ? ' (re-exec)' : ''}${this._isRestoring ? ' (restore — display only)' : ''}`);

        // During history replay, show the tool call but do NOT re-execute.
        // Re-running write_file / run_code / bash etc. would clobber files
        // and crash the host on malformed replayed args.
        if (this._isRestoring) {
            if (tool === 'ask_user') {
                this.onMessage(msg);
                return;
            }
            const argsStr = typeof args === 'string' ? args : JSON.stringify(args);
            this.onMessage({ type: 'tool_call', agent: msg.agent, tool, args: argsStr });
            return;
        }

        // ask_user → forward to UI
        if (tool === 'ask_user') {
            console.log(`[NW][tool] ask_user: ${(args.question || '').slice(0, 80)}`);
            this.onMessage(msg);
            return;
        }

        // ── Client-side tools ──

        if (tool === 'write_file') {
            uiEmit({ type: 'tool_call', agent: msg.agent, tool, args: JSON.stringify(args) });
            try {
                await this.fsBridge.writeFile(args.path, args.content);
                this.sendWs({ type: 'observation', tool: 'write_file', result: JSON.stringify({ success: true }) });
                uiEmit({ type: 'tool_result', tool, result: `✓ Wrote ${args.path}` });
                // Auto-open the file in the editor (preview tab → next
                // auto-open reuses the same tab, so a turn that writes
                // 3 files ends with 1 tab showing the latest, not 3
                // stacked tabs).
                if (!silent) void this._maybeAutoOpen(args.path);
                // If the agent just wrote the master plan (`instructions.md`)
                // AND the user has Claude Code installed, surface a CTA so
                // they can hand the plan off in one click. Detection happens
                // here (host side) — webview can't query vscode.extensions.
                if (!silent
                    && typeof args.path === 'string'
                    && path.basename(args.path).toLowerCase() === 'instructions.md'
                    && isClaudeCodeInstalled()) {
                    uiEmit({
                        type: 'claude_code_offer',
                        path: args.path,
                    });
                }
            } catch (e) { this._reportToolFailure(tool, e); }
            return;
        }

        if (tool === 'write_file_binary') {
            // Strip content from the preview the UI sees — base64 blobs are huge.
            const previewArgs = { path: args.path, size_b64: (args.content || '').length };
            this.onMessage({ type: 'tool_call', agent: msg.agent, tool, args: JSON.stringify(previewArgs) });
            try {
                await this.fsBridge.writeFileBinary(args.path, args.content || '');
                this.sendWs({ type: 'observation', tool: 'write_file_binary', result: JSON.stringify({ success: true }) });
                this.onMessage({ type: 'tool_result', tool, result: `✓ Wrote ${args.path} (binary)` });
                // Auto-open binary writes too — PDFs benefit (paper.pdf
                // is the only common case; opens in VS Code's PDF
                // preview pane via vscode.open command).
                void this._maybeAutoOpen(args.path);
            } catch (e) { this._reportToolFailure(tool, e); }
            return;
        }

        if (tool === 'fetch_pdf') {
            // Client-side PDF download for non-arXiv papers. Uses the user's
            // residential IP + a browser User-Agent to bypass Cloudflare's
            // bot wall on bioRxiv/medRxiv/PMC that 403s our EC2.
            const candidates: string[] = Array.isArray(args.urls) ? args.urls : [];
            const slug: string = String(args.slug || 'paper');
            const previewArgs = {
                slug,
                source: args.source,
                doi: args.doi,
                paper_title: args.paper_title,
                url_count: candidates.length,
            };
            this.onMessage({ type: 'tool_call', agent: msg.agent, tool, args: JSON.stringify(previewArgs) });
            try {
                const result = await fetchPdf(candidates, slug, this.workspacePath);
                // Send a compact observation; the base64 payload is big but
                // the backend needs it for extraction. Don't echo into UI.
                this.sendWs({ type: 'observation', tool: 'fetch_pdf', result: JSON.stringify(result) });
                const summary = result.ok
                    ? `✓ Fetched ${result.size} bytes from ${result.url_used}`
                    : `✗ Could not fetch (${result.attempts.length} URLs tried)`;
                this.onMessage({ type: 'tool_result', tool, result: summary });
                if (result.ok) {
                    void this._maybeAutoOpen(`.noteweave/papers/${slug}/paper.pdf`);
                }
            } catch (e) { this._reportToolFailure(tool, e); }
            return;
        }

        if (tool === 'read_file') {
            uiEmit({ type: 'tool_call', agent: msg.agent, tool, args: JSON.stringify(args) });
            try {
                const res = await this.fsBridge.readFile(args.path, args.offset, args.limit);
                let observation: string;
                let uiPreview: string;
                if (!res.ok) {
                    observation = res.reason === 'not_found'
                        ? `(file not found: ${args.path})`
                        : `(read_file error: ${res.message})`;
                    uiPreview = observation;
                } else if (res.size === 0) {
                    observation = `(file is empty: ${args.path})`;
                    uiPreview = observation;
                } else if (res.pastEof) {
                    observation = `(offset ${args.offset || 0} is past end of file; file size = ${res.size} bytes)`;
                    uiPreview = observation;
                } else if (res.content === '') {
                    // limit=0 or empty slice on a non-empty file — agent asked for zero bytes.
                    observation = `(empty slice; file size = ${res.size} bytes, offset = ${args.offset || 0}, limit = ${args.limit || 0})`;
                    uiPreview = observation;
                } else {
                    observation = res.content;
                    uiPreview = res.content.slice(0, 500);
                }
                this.sendWs({ type: 'observation', tool: 'read_file', result: observation });
                uiEmit({ type: 'tool_result', tool, result: uiPreview });
            } catch (e) { this._reportToolFailure(tool, e); }
            return;
        }

        if (tool === 'run_code' || tool === 'bash') {
            this.onMessage({ type: 'tool_call', agent: msg.agent, tool: 'bash', args: JSON.stringify(args) });
            try {
                const result = await this.fsBridge.runCommand(args.command, args.cwd || this.workspacePath);
                this.sendWs({ type: 'observation', tool, result: JSON.stringify(result) });
                const output = result.stdout ? result.stdout.slice(0, 500) : (result.stderr ? result.stderr.slice(0, 300) : '(no output)');
                this.onMessage({ type: 'tool_result', tool: 'bash', result: output });
            } catch (e) { this._reportToolFailure(tool, e); }
            return;
        }

        if (tool === 'list_files') {
            uiEmit({ type: 'tool_call', agent: msg.agent, tool, args: JSON.stringify(args) });
            try {
                const result = await this.fsBridge.listFiles(args.path || '.');
                this.sendWs({ type: 'observation', tool: 'list_files', result });
                uiEmit({ type: 'tool_result', tool, result: result.slice(0, 500) });
            } catch (e) { this._reportToolFailure(tool, e); }
            return;
        }

        if (tool === 'grep_file') {
            this.onMessage({ type: 'tool_call', agent: msg.agent, tool, args: JSON.stringify(args) });
            try {
                const res = await this.fsBridge.grepFile(args.path, args.pattern);
                let observation: string;
                if (!res.ok) {
                    observation = res.reason === 'not_found'
                        ? `(file not found: ${args.path})`
                        : res.reason === 'bad_pattern'
                            ? `(grep_file: ${res.message})`
                            : `(grep_file error: ${res.message})`;
                } else if (res.matches.length === 0) {
                    observation = `(no matches for '${args.pattern}')`;
                } else {
                    observation = res.matches.join('\n');
                    if (res.truncated) observation += `\n(truncated at ${res.matches.length} matches)`;
                }
                this.sendWs({ type: 'observation', tool: 'grep_file', result: observation });
                this.onMessage({ type: 'tool_result', tool, result: observation.slice(0, 500) });
            } catch (e) { this._reportToolFailure(tool, e); }
            return;
        }

        if (tool === 'run_bfts') {
            this.onMessage({ type: 'tool_call', agent: msg.agent, tool, args: JSON.stringify(args) });
            try {
                this._bftsRunner = new BftsRunner(
                    this.serverUrl, this.authToken, this.workspacePath,
                    (m) => this.sendWs(m),
                    (log) => this.onMessage({ type: 'stream', agent: msg.agent, text: `  ${log}\n` }),
                    args.python_path || 'python3',
                );
                const result = await this._bftsRunner.start(args.config || 'bfts_config.yaml', args.experiment_dir || '.');
                this.sendWs({ type: 'observation', tool: 'run_bfts', result: JSON.stringify(result) });
                this.onMessage({ type: 'tool_result', tool, result: JSON.stringify(result).slice(0, 500) });
            } catch (e) { this._reportToolFailure(tool, e); }
            return;
        }

        if (tool === 'bfts_stop') {
            if (this._bftsRunner?.isRunning) {
                this._bftsRunner.sendStop();
                this.sendWs({ type: 'observation', tool: 'bfts_stop', result: JSON.stringify({ stopped: true }) });
            } else {
                this.sendWs({ type: 'observation', tool: 'bfts_stop', result: JSON.stringify({ stopped: false, reason: 'BFTS not running' }) });
            }
            return;
        }

        if (tool === 'bfts_query') {
            if (this._bftsRunner?.isRunning) {
                const extra = { ...args }; delete extra.target;
                this._bftsRunner.sendQuery(args.target || 'journal', extra);
            } else {
                this.sendWs({ type: 'observation', tool: 'bfts_query', result: JSON.stringify({ error: 'BFTS not running' }) });
            }
            return;
        }

        // Server-side tool — just show it
        this.onMessage(msg);
    }
}
