import * as vscode from 'vscode';
import { FileSystemBridge } from './FileSystemBridge';
import { UserKeys } from './SidebarProvider';

export type BackendMessage =
    | { type: 'agent_switch';   agent: string; description: string }
    | { type: 'stream';         agent: string; text: string }
    | { type: 'tool_call';      agent: string; tool: string; args: string }
    | { type: 'tool_result';    agent: string; tool: string; result: string }
    | { type: 'write_file';     path: string;  content: string }
    | { type: 'run_code';       command: string; cwd: string; iteration: number }
    | { type: 'request_file';   path: string }
    | { type: 'request_plots' }
    | { type: 'draft_section';  section_key: string; section_title: string; content: string }
    | { type: 'review';         feedback: string; review_json: object; ask_continue: boolean }
    | { type: 'waiting_input' }
    | { type: 'done';           message: string }
    | { type: 'error';          message: string };

const RECONNECT_DELAYS_MS = [1000, 2000, 4000, 8000, 16000]; // 5 attempts

/** Manages the WebSocket connection to the NoteWeave backend. */
export class AgentClient {
    private ws: WebSocket | null = null;
    private sessionId: string;
    private fsBridge: FileSystemBridge;
    private _destroyed = false;
    private _reconnectAttempt = 0;
    private _reconnectTimer: ReturnType<typeof setTimeout> | null = null;
    private _everConnected = false;  // true after first successful open

    constructor(
        private readonly onMessage: (msg: BackendMessage) => void,
        private readonly workspacePath: string,
        _context: vscode.ExtensionContext,
        private readonly userKeys: UserKeys,
    ) {
        this.sessionId = `session_${Date.now()}`;
        this.fsBridge = new FileSystemBridge(workspacePath);
    }

    connect(): void {
        if (this._destroyed) { return; }

        const config = vscode.workspace.getConfiguration('noteweave');
        const backendUrl: string = config.get('backendUrl', 'ws://localhost:7432');
        const url = `${backendUrl}/ws/${this.sessionId}`;

        this.ws = new WebSocket(url);

        this.ws.onopen = () => {
            const isReconnect = this._everConnected;
            this._everConnected = true;
            this._reconnectAttempt = 0;

            this.send({ type: 'workspace_path', path: this.workspacePath });
            this.send({
                type: 'keys',
                anthropic_api_key: this.userKeys.anthropic_api_key,
                openai_api_key:    this.userKeys.openai_api_key,
                s2_api_key:        this.userKeys.s2_api_key,
            });

            // Signal the UI: WebSocket is live (green dot)
            this.onMessage({ type: 'ws_status', state: 'connected' } as any);

            if (isReconnect) {
                // Backend restarted — all pipeline state was wiped.
                this.onMessage({ type: 'backend_restarted' } as any);
            } else {
                // Kick off the supervisor immediately — no need for user to type first.
                this.send({ type: 'init' });
            }
        };

        this.ws.onmessage = async (event) => {
            const msg: BackendMessage = JSON.parse(event.data as string);
            await this.handleBackendMessage(msg);
        };

        this.ws.onerror = () => {
            // onerror is always followed by onclose — let onclose handle reconnect
        };

        this.ws.onclose = () => {
            if (this._destroyed) { return; }

            // Signal disconnected state (red dot)
            this.onMessage({ type: 'ws_status', state: 'disconnected' } as any);

            if (this._reconnectAttempt < RECONNECT_DELAYS_MS.length) {
                const delay = RECONNECT_DELAYS_MS[this._reconnectAttempt];
                this._reconnectAttempt++;
                this.onMessage({
                    type: 'stream', agent: 'system',
                    text: `\nDisconnected — reconnecting in ${delay / 1000}s (attempt ${this._reconnectAttempt}/${RECONNECT_DELAYS_MS.length})...\n`,
                });
                this._reconnectTimer = setTimeout(() => this.connect(), delay);
            } else {
                this.onMessage({
                    type: 'error',
                    message: 'Backend unreachable after 5 attempts. Restart the backend, then reload the panel.',
                });
            }
        };
    }

    send(msg: object): void {
        if (this.ws?.readyState === WebSocket.OPEN) {
            this.ws.send(JSON.stringify(msg));
        }
    }

    sendUserMessage(text: string): void {
        this.send({ type: 'message', text });
    }

    sendApproval(decision: 'approve' | 'cycle'): void {
        this.send({ type: decision });
    }

    disconnect(): void {
        this._destroyed = true;
        if (this._reconnectTimer) { clearTimeout(this._reconnectTimer); }
        this.ws?.close();
    }

    private async handleBackendMessage(msg: BackendMessage): Promise<void> {
        // Intercept file/code execution messages — handle locally, don't forward to UI
        if (msg.type === 'write_file') {
            await this.fsBridge.writeFile(msg.path, msg.content);
            return;
        }

        if (msg.type === 'run_code') {
            this.onMessage({ type: 'stream', agent: 'coding', text: `\n▶ Running: ${msg.command}\n` });
            const result = await this.fsBridge.runCommand(msg.command, msg.cwd || this.workspacePath);
            this.send({ type: 'exec_result', ...result });
            return;
        }

        if (msg.type === 'request_file') {
            const content = await this.fsBridge.readFile(msg.path);
            this.send({ type: 'file_content', path: msg.path, content, encoding: 'utf-8' });
            return;
        }

        if (msg.type === 'request_plots') {
            const paths = await this.fsBridge.findPlots();
            this.send({ type: 'file_content', paths, content: '', encoding: 'paths' });
            return;
        }

        // Everything else goes to the UI (stream, agent_switch, review, done, error, draft_section)
        this.onMessage(msg);
    }
}
