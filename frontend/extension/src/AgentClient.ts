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
    | { type: 'draft_section'; section_key: string; section_title: string; content: string }
    | { type: 'done';          message: string }
    | { type: 'error';         message: string };

const RECONNECT_DELAYS_MS = [1000, 2000, 4000, 8000, 16000];

export class AgentClient {
    private ws: WebSocket | null = null;
    private sessionId: string;
    private fsBridge: FileSystemBridge;
    private _destroyed = false;
    private _reconnectAttempt = 0;
    private _reconnectTimer: ReturnType<typeof setTimeout> | null = null;
    private _pipelineActive = false;
    private _bftsRunner: BftsRunner | null = null;

    constructor(
        private readonly onMessage: (msg: BackendMessage) => void,
        private readonly workspacePath: string,
        private readonly serverUrl: string,
        private readonly authToken: string,
        private readonly onTerminalCommand?: (command: string, cwd: string) => Promise<{ stdout: string; stderr: string; exit_code: number }>,
    ) {
        this.sessionId = `ext_${Date.now()}`;
        this.fsBridge = new FileSystemBridge(workspacePath);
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
        const url = `${wsUrl}/ws/${this.sessionId}?token=${this.authToken}`;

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
                if (this._destroyed) { return; }
                this._pipelineActive = false;
                this.onMessage({ type: 'ws_status', state: 'disconnected' } as any);

                if (this._reconnectAttempt < RECONNECT_DELAYS_MS.length) {
                    const delay = RECONNECT_DELAYS_MS[this._reconnectAttempt++];
                    this._reconnectTimer = setTimeout(() => this.connectWs(), delay);
                }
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

    /** Start a pipeline run (same as CLI @pipeline) */
    async runPipeline(message: string): Promise<void> {
        if (!this._pipelineActive) {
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
        this.sendWs({ type: 'message', text });
    }

    sendApproval(decision: 'approve' | 'cycle'): void {
        this.sendWs({ type: 'approval', decision });
    }

    get isPipelineActive(): boolean {
        return this._pipelineActive;
    }

    disconnect(): void {
        this._destroyed = true;
        if (this._reconnectTimer) { clearTimeout(this._reconnectTimer); }
        this.ws?.close();
    }

    // ── Handle WS messages (same logic as CLI client._handle) ────────────────

    private async _handleWsMessage(msg: any): Promise<void> {
        const t = msg.type;

        if (t === 'action') {
            const tool: string = msg.tool;
            const args: Record<string, any> = msg.args || {};

            // ask_user → forward to UI, user answers
            if (tool === 'ask_user') {
                this.onMessage(msg);
                return;
            }

            // Client-side tools: write_file, run_code, read_file, run_bfts
            if (tool === 'write_file') {
                await this.fsBridge.writeFile(args.path, args.content);
                this.sendWs({ type: 'observation', tool: 'write_file', result: JSON.stringify({ success: true }) });
                this.onMessage({ type: 'stream', agent: msg.agent, text: `\nWrote ${args.path}\n` });
                return;
            }

            if (tool === 'run_code' || tool === 'bash') {
                this.onMessage({ type: 'stream', agent: msg.agent, text: `\n▶ ${args.command}\n` });
                // Use VS Code terminal if available, else fallback to subprocess
                const result = this.onTerminalCommand
                    ? await this.onTerminalCommand(args.command, args.cwd || this.workspacePath)
                    : await this.fsBridge.runCommand(args.command, args.cwd || this.workspacePath);
                this.sendWs({ type: 'observation', tool, result: JSON.stringify(result) });
                if (result.stdout) {
                    this.onMessage({ type: 'stream', agent: msg.agent, text: result.stdout.slice(0, 500) });
                }
                return;
            }

            if (tool === 'list_files') {
                const dirPath = args.path || '.';
                const result = await this.fsBridge.listFiles(dirPath);
                this.sendWs({ type: 'observation', tool: 'list_files', result });
                return;
            }

            if (tool === 'read_file') {
                const content = await this.fsBridge.readFile(args.path, args.offset, args.limit);
                this.sendWs({ type: 'observation', tool: 'read_file', result: content || '(file empty or not found)' });
                return;
            }

            if (tool === 'grep_file') {
                const result = await this.fsBridge.grepFile(args.path, args.pattern);
                this.sendWs({ type: 'observation', tool: 'grep_file', result });
                return;
            }

            if (tool === 'run_bfts') {
                this.onMessage({ type: 'stream', agent: msg.agent, text: '\n▶ Starting BFTS tree search...\n' });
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

        if (t === 'done') {
            this._pipelineActive = false;
        }

        // Everything else → forward to UI
        this.onMessage(msg);
    }
}
