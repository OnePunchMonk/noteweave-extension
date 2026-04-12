import * as vscode from 'vscode';
import * as path from 'path';
import { FileSystemBridge } from './FileSystemBridge';
import { BftsRunner } from './BftsRunner';

/**
 * NoteWeave client — same as CLI:
 *   HTTP for: auth, health, chat (SSE streaming)
 *   WebSocket for: full ReACT agent pipeline
 */

export type BackendMessage =
    | { type: 'agent_switch';  agent: string; description: string }
    | { type: 'thought';       agent: string; text: string }
    | { type: 'action';        agent: string; tool: string; args: Record<string, any> }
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
    | { type: 'reconnected';  replayed: number };

// Reconnect aggressively — pipelines can run 10-20h, WS may drop every ~15min
const RECONNECT_DELAYS_MS = [500, 1000, 2000, 4000, 8000, 8000, 8000, 8000, 8000];

export class AgentClient {
    private ws: WebSocket | null = null;
    private sessionId: string;
    private instanceId: string;
    private fsBridge: FileSystemBridge;
    private _destroyed = false;
    private _reconnectAttempt = 0;
    private _reconnectTimer: ReturnType<typeof setTimeout> | null = null;
    private _pipelineActive = false;
    private _bftsRunner: BftsRunner | null = null;
    private _lastMsgIndex = 0;  // tracks messages received for reconnect replay

    constructor(
        private readonly onMessage: (msg: BackendMessage) => void,
        private readonly workspacePath: string,
        private readonly serverUrl: string,
        private readonly authToken: string,
        private readonly onTerminalCommand?: (command: string, cwd: string) => Promise<{ stdout: string; stderr: string; exit_code: number }>,
        existingSessionId?: string,
        existingInstanceId?: string,
    ) {
        // Reuse existing session ID if provided (for reconnect across webview reloads)
        this.sessionId = existingSessionId || 'current';
        this.instanceId = existingInstanceId || `inst_${Date.now()}`;
        this.fsBridge = new FileSystemBridge(workspacePath);
    }

    /** Get the current session ID (for persistence) */
    getSessionId(): string {
        return this.sessionId;
    }

    updateSessionId(sessionId: string): void {
        if (sessionId) {
            this.sessionId = sessionId;
        }
    }

    getInstanceId(): string {
        return this.instanceId;
    }

    // ── HTTP endpoints (same as CLI) ─────────────────────────────────────────

    /** GET /health */
    async health(): Promise<string> {
        try {
            const resp = await fetch(`${this.serverUrl}/health`);
            return await resp.text();
        } catch {
            return 'unreachable';
        }
    }

    /** POST /chat — SSE streaming (same as CLI client.chat()) */
    async chat(message: string, history: { role: string; content: string }[] = []): Promise<string> {
        this.onMessage({ type: 'stream', agent: 'assistant', text: '' });

        const resp = await fetch(`${this.serverUrl}/chat`, {
            method: 'POST',
            headers: {
                'Content-Type': 'application/json',
                'Authorization': `Bearer ${this.authToken}`,
            },
            body: JSON.stringify({ message, history }),
        });

        if (!resp.ok) {
            this.onMessage({ type: 'error', message: `Chat error: ${resp.status}` });
            return '';
        }

        const reader = resp.body?.getReader();
        if (!reader) { return ''; }

        const decoder = new TextDecoder();
        let full = '';

        while (true) {
            const { done, value } = await reader.read();
            if (done) { break; }

            const text = decoder.decode(value, { stream: true });
            for (const line of text.split('\n')) {
                if (line.startsWith('data: ')) {
                    const chunk = line.slice(6);
                    if (chunk === '[DONE]') { break; }
                    full += chunk;
                    this.onMessage({ type: 'stream', agent: 'assistant', text: chunk });
                }
            }
        }

        return full;
    }

    // ── WebSocket (ReACT pipeline — same as CLI) ─────────────────────────────

    async connectWs(): Promise<boolean> {
        const wsUrl = this.serverUrl.replace('http://', 'ws://').replace('https://', 'wss://');
        const url = `${wsUrl}/ws/${this.sessionId}?token=${this.authToken}&last_index=${this._lastMsgIndex}&instance_id=${encodeURIComponent(this.instanceId)}`;

        return new Promise((resolve) => {
            this.ws = new WebSocket(url);

            this.ws.onopen = () => {
                this._reconnectAttempt = 0;
                this._pipelineActive = true;
                this.sendWs({ type: 'workspace_path', path: this.workspacePath });
                this.onMessage({ type: 'ws_status', state: 'connected' } as any);
                resolve(true);
            };

            this.ws.onmessage = async (event) => {
                const msg = JSON.parse(event.data as string);
                await this._handleWsMessage(msg);
            };

            this.ws.onerror = () => {};

            this.ws.onclose = () => {
                this._pipelineActive = false;  // Mark as inactive so runPipeline will reconnect
                if (this._destroyed) { return; }
                this.onMessage({ type: 'ws_status', state: 'disconnected' } as any);

                // Keep reconnecting — pipeline runs in worker regardless of WS state
                const idx = Math.min(this._reconnectAttempt, RECONNECT_DELAYS_MS.length - 1);
                const delay = RECONNECT_DELAYS_MS[idx];
                this._reconnectAttempt++;
                this._reconnectTimer = setTimeout(() => this.connectWs(), delay);
            };

            setTimeout(() => {
                if (this.ws?.readyState !== WebSocket.OPEN) {
                    resolve(false);
                }
            }, 5000);
        });
    }

    sendWs(msg: object): void {
        if (this.ws?.readyState === WebSocket.OPEN) {
            this.ws.send(JSON.stringify(msg));
        }
    }

    async restoreSession(): Promise<void> {
        this._lastMsgIndex = 0;
        if (this.ws?.readyState === WebSocket.OPEN) {
            this.sendWs({ type: 'reconnect', last_index: 0 });
            return;
        }
        await this.connectWs();
    }

    /** Start a pipeline run (same as CLI @pipeline) */
    async runPipeline(message: string): Promise<void> {
        // Connect if WebSocket isn't open
        if (this.ws?.readyState !== WebSocket.OPEN) {
            await this.connectWs();
        }
        // Send workspace path + scan (same as CLI)
        const scan = await this._scanWorkspace();
        this.sendWs({ type: 'workspace_path', path: this.workspacePath, workspace_summary: scan });
        this.sendWs({ type: 'message', text: message });
    }

    /** Scan workspace files and .noteweave context — runs on client side */
    private async _scanWorkspace(): Promise<string> {
        const lines: string[] = [`## Workspace: ${this.workspacePath}\n`];
        try {
            // Check .noteweave context files
            const stages = ['plan', 'hypothesis', 'coding', 'draft', 'review'];
            const foundStages: string[] = [];
            for (const stage of stages) {
                const content = await this.fsBridge.readFile(`.noteweave/context_${stage}.md`);
                if (content) {
                    foundStages.push(stage);
                    lines.push(`### Prior ${stage} context\n${content.slice(0, 500)}\n`);
                }
            }
            if (foundStages.length > 0) {
                lines.splice(1, 0, `**Prior work found:** ${foundStages.join(', ')}\n`);
            } else {
                lines.splice(1, 0, '**Fresh workspace** — no prior NoteWeave context.\n');
            }

            // List key files
            const mdFiles = await this.fsBridge.readFile('.');  // This won't work for listing
            // For file listing, we'd need a separate mechanism — skip for now
        } catch { /* non-critical */ }

        return lines.join('\n');
    }

    /** Send user answer to an ask_user action (same as CLI) */
    sendUserAnswer(text: string): void {
        this.sendWs({ type: 'user_answer', text });
    }

    sendApproval(decision: 'approve' | 'cycle'): void {
        this.sendWs({ type: 'approval', decision });
    }

    /** Stop the running pipeline */
    sendStop(): void {
        this.sendWs({ type: 'stop' });
        this._pipelineActive = false;
    }

    get isPipelineActive(): boolean {
        return this._pipelineActive;
    }

    /** Check if WebSocket is currently connected */
    get isConnected(): boolean {
        return this.ws?.readyState === WebSocket.OPEN;
    }

    disconnect(): void {
        this._destroyed = true;
        if (this._reconnectTimer) { clearTimeout(this._reconnectTimer); }
        this.ws?.close();
    }

    // ── Handle WS messages (same logic as CLI client._handle) ────────────────

    private async _handleWsMessage(msg: any): Promise<void> {
        const t = msg.type;

        // Heartbeat — respond to server pings
        if (t === 'ping') {
            this.sendWs({ type: 'pong' });
            return;
        }

        // Reconnect confirmation — server replayed missed messages
        if (t === 'reconnected') {
            return;
        }

        // Track message index for reconnect replay
        this._lastMsgIndex++;

        if (t === 'action') {
            const tool: string = msg.tool;
            const args: Record<string, any> = msg.args || {};

            // ask_user → forward to UI, user answers
            if (tool === 'ask_user') {
                this.onMessage(msg);
                return;
            }

            // Client-side tools: write_file, run_code, read_file, run_bfts
            // All emit tool_call/tool_result to webview for proper card rendering
            if (tool === 'write_file') {
                this.onMessage({ type: 'tool_call', agent: msg.agent, tool, args: JSON.stringify(args) });
                await this.fsBridge.writeFile(args.path, args.content);
                this.sendWs({ type: 'observation', tool: 'write_file', result: JSON.stringify({ success: true }) });
                this.onMessage({ type: 'tool_result', tool, result: `✓ Wrote ${args.path}` });
                return;
            }

            if (tool === 'run_code' || tool === 'bash') {
                this.onMessage({ type: 'tool_call', agent: msg.agent, tool: 'bash', args: JSON.stringify(args) });
                // Always use subprocess for bash — terminal gets stuck on queued commands
                const result = await this.fsBridge.runCommand(args.command, args.cwd || this.workspacePath);
                this.sendWs({ type: 'observation', tool, result: JSON.stringify(result) });
                const output = result.stdout ? result.stdout.slice(0, 500) : (result.stderr ? result.stderr.slice(0, 300) : '(no output)');
                this.onMessage({ type: 'tool_result', tool: 'bash', result: output });
                return;
            }

            if (tool === 'list_files') {
                this.onMessage({ type: 'tool_call', agent: msg.agent, tool, args: JSON.stringify(args) });
                const dirPath = args.path || '.';
                const result = await this.fsBridge.listFiles(dirPath);
                this.sendWs({ type: 'observation', tool: 'list_files', result });
                this.onMessage({ type: 'tool_result', tool, result: result.slice(0, 500) });
                return;
            }

            if (tool === 'read_file') {
                this.onMessage({ type: 'tool_call', agent: msg.agent, tool, args: JSON.stringify(args) });
                const content = await this.fsBridge.readFile(args.path, args.offset, args.limit);
                this.sendWs({ type: 'observation', tool: 'read_file', result: content || '(file empty or not found)' });
                this.onMessage({ type: 'tool_result', tool, result: (content || '(empty)').slice(0, 500) });
                return;
            }

            if (tool === 'grep_file') {
                this.onMessage({ type: 'tool_call', agent: msg.agent, tool, args: JSON.stringify(args) });
                const result = await this.fsBridge.grepFile(args.path, args.pattern);
                this.sendWs({ type: 'observation', tool: 'grep_file', result });
                this.onMessage({ type: 'tool_result', tool, result: result.slice(0, 500) });
                return;
            }

            if (tool === 'run_bfts') {
                this.onMessage({ type: 'tool_call', agent: msg.agent, tool, args: JSON.stringify(args) });
                const expDir = args.experiment_dir || '.';
                const configPath = args.config || 'bfts_config.yaml';
                this._bftsRunner = new BftsRunner(
                    this.serverUrl,
                    this.authToken,
                    this.workspacePath,
                    (m) => this.sendWs(m),
                    (log) => this.onMessage({ type: 'stream', agent: msg.agent, text: `  ${log}\n` }),
                    args.python_path || 'python3',
                );
                const result = await this._bftsRunner.start(configPath, expDir);
                this.sendWs({ type: 'observation', tool: 'run_bfts', result: JSON.stringify(result) });
                this.onMessage({ type: 'tool_result', tool, result: JSON.stringify(result).slice(0, 500) });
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
                const target = args.target || 'journal';
                if (this._bftsRunner?.isRunning) {
                    const extra = { ...args };
                    delete extra.target;
                    this._bftsRunner.sendQuery(target, extra);
                    // Response flows: BFTS stdout → BftsRunner → sendWs
                } else {
                    this.sendWs({ type: 'observation', tool: 'bfts_query', result: JSON.stringify({ error: 'BFTS not running' }) });
                }
                return;
            }

            // Server-side tool — just show it
            this.onMessage(msg);
            return;
        }

        if (t === 'done' || t === 'error') {
            this._pipelineActive = false;
        }

        // Everything else → forward to UI
        this.onMessage(msg);
    }
}
