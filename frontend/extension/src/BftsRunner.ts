/**
 * BftsRunner.ts — Manages a noteweave-bfts subprocess on the client side.
 *
 * Same logic as CLI bfts_runner.py but in TypeScript for the VS Code extension.
 *
 * Responsibilities:
 * 1. Check if noteweave-bfts is installed, install if missing
 * 2. Spawn BFTS process with control protocol (JSON lines on stdin/stdout)
 * 3. Forward LLM requests from BFTS → Noteweave backend (POST /bfts/llm)
 * 4. Forward status updates from BFTS → backend (WS observation messages)
 * 5. Handle control commands from backend (query, stop)
 */

import * as cp from 'child_process';
import * as path from 'path';
import * as readline from 'readline';

export interface BftsResult {
    success: boolean;
    error?: string;
    summary?: Record<string, any>;
}

export class BftsRunner {
    private proc: cp.ChildProcess | null = null;
    private running = false;

    private readonly resolvedPythonPath: string;

    constructor(
        private readonly serverUrl: string,
        private readonly authToken: string,
        private readonly workspacePath: string,
        private readonly sendWs: (msg: object) => void,
        private readonly onLog: (message: string) => void,
        pythonPath: string = 'python3',
    ) {
        // Resolve relative python paths against the workspace
        if (pythonPath && !path.isAbsolute(pythonPath) && pythonPath !== 'python3' && pythonPath !== 'python') {
            this.resolvedPythonPath = path.resolve(workspacePath, pythonPath);
        } else {
            this.resolvedPythonPath = pythonPath;
        }
    }

    /** Auto-detect a venv python if using system python and venvs exist in workspace. */
    private async autoDetectVenv(): Promise<void> {
        if (this.resolvedPythonPath !== 'python3' && this.resolvedPythonPath !== 'python') {
            return; // Already using a specific python
        }
        const fs = await import('fs');
        // Use find to locate venvs up to 4 levels deep
        try {
            const result = await this.exec(
                'find', [this.workspacePath, '-maxdepth', '4', '-name', 'python', '-path', '*/venv/bin/python', '-o', '-name', 'python', '-path', '*/.venv/bin/python'],
                5000,
            );
            if (result.exitCode === 0 && result.stdout.trim()) {
                const found = result.stdout.trim().split('\n')[0]; // first match
                this.onLog(`Auto-detected venv: ${found}`);
                (this as any).resolvedPythonPath = found;
                return;
            }
        } catch { /* ignore */ }
    }

    /** Check if noteweave-bfts is installed, install if missing. */
    async ensureInstalled(): Promise<boolean> {
        // Auto-detect venv if using system python
        await this.autoDetectVenv();

        try {
            const result = await this.exec(
                this.resolvedPythonPath,
                ['-c', 'import noteweave_bfts; print(noteweave_bfts.__version__)'],
            );
            if (result.exitCode === 0) {
                this.onLog(`noteweave-bfts v${result.stdout.trim()} found`);
                return true;
            }
        } catch { /* not installed */ }

        this.onLog('noteweave-bfts not found, installing...');
        try {
            // Detect if uv is available — prefer it over pip
            const hasUv = (await this.exec('uv', ['--version'], 5000)).exitCode === 0;

            // Try: 1) local dev package, 2) GitHub
            const localPkg = path.resolve(__dirname, '..', '..', '..', '..', 'noteweave-bfts');
            const fs = await import('fs');
            const isLocal = fs.existsSync(path.join(localPkg, 'pyproject.toml'));
            const source = isLocal ? localPkg : 'git+https://github.com/Sj0605-DataSci/noteweave-bfts.git';

            let installCmd: string;
            let installArgs: string[];
            if (hasUv) {
                // uv pip install --python <venv-python> <source>
                this.onLog('Using uv for installation');
                installCmd = 'uv';
                installArgs = ['pip', 'install', '--python', this.resolvedPythonPath];
                if (isLocal) { installArgs.push('-e'); }
                installArgs.push(source);
            } else {
                // python -m pip install <source>
                installCmd = this.resolvedPythonPath;
                installArgs = ['-m', 'pip', 'install'];
                if (isLocal) { installArgs.push('-e'); }
                installArgs.push(source);
            }

            const result = await this.exec(installCmd, installArgs, 300000);
            if (result.exitCode === 0) {
                this.onLog('noteweave-bfts installed successfully');
                return true;
            } else {
                this.onLog(`Failed to install: ${result.stderr.slice(0, 500)}`);
                return false;
            }
        } catch (e: any) {
            this.onLog(`Install error: ${e.message}`);
            return false;
        }
    }

    /** Start the BFTS process. Resolves when BFTS completes. */
    async start(configPath: string, experimentDir: string = '.'): Promise<BftsResult> {
        if (!(await this.ensureInstalled())) {
            return { success: false, error: 'Failed to install noteweave-bfts' };
        }

        const cwd = path.resolve(this.workspacePath, experimentDir);
        const env = { ...process.env, NOTEWEAVE_BFTS_BACKEND: 'noteweave', NOTEWEAVE_SERVER_URL: this.serverUrl, NOTEWEAVE_AUTH_TOKEN: this.authToken };

        // Ensure cwd exists
        const fsSync = await import('fs');
        if (!fsSync.existsSync(cwd)) {
            this.onLog(`Experiment dir not found: ${cwd}, creating it...`);
            fsSync.mkdirSync(cwd, { recursive: true });
        }

        // Verify python path exists
        if (!fsSync.existsSync(this.resolvedPythonPath)) {
            return { success: false, error: `Python not found at: ${this.resolvedPythonPath}` };
        }

        this.onLog(`Starting BFTS: python -m noteweave_bfts --config ${configPath}`);
        this.onLog(`  cwd: ${cwd}`);

        return new Promise<BftsResult>((resolve) => {
            this.proc = cp.spawn(
                this.resolvedPythonPath,
                ['-m', 'noteweave_bfts', '--config', configPath, '--mode', 'noteweave'],
                { cwd, env, stdio: ['pipe', 'pipe', 'pipe'] },
            );
            this.running = true;

            let finalResult: BftsResult = { success: false, error: 'Process ended unexpectedly' };

            // Read stdout (control protocol JSON lines)
            const rl = readline.createInterface({ input: this.proc.stdout! });
            rl.on('line', async (line) => {
                line = line.trim();
                if (!line) { return; }
                let msg: any;
                try { msg = JSON.parse(line); } catch { return; }

                const type = msg.type;

                if (type === 'status') {
                    this.sendWs({ type: 'observation', tool: 'bfts_status', result: JSON.stringify(msg) });
                    this.onLog(`BFTS: stage=${msg.stage} node=${msg.node_id} metric=${msg.metric}`);
                } else if (type === 'log') {
                    this.onLog(`BFTS: ${msg.message}`);
                } else if (type === 'llm_request') {
                    await this.handleLlmRequest(msg);
                } else if (type === 'query_result') {
                    this.sendWs({ type: 'observation', tool: 'bfts_query', result: JSON.stringify(msg) });
                } else if (type === 'done') {
                    finalResult = { success: msg.success ?? false, summary: msg.summary ?? {} };
                } else if (type === 'error') {
                    this.onLog(`BFTS error: ${msg.message}`);
                }
            });

            // Read stderr (regular logging)
            const stderrRl = readline.createInterface({ input: this.proc.stderr! });
            stderrRl.on('line', (line) => {
                if (line.trim()) { this.onLog(line.trim()); }
            });

            this.proc.on('close', () => {
                this.running = false;
                this.proc = null;
                resolve(finalResult);
            });

            this.proc.on('error', (err) => {
                this.running = false;
                this.proc = null;
                resolve({ success: false, error: err.message });
            });
        });
    }

    /** Forward LLM request to backend /bfts/llm and return response to BFTS. */
    private async handleLlmRequest(msg: any): Promise<void> {
        const reqId = msg.req_id ?? '';
        let content: string;

        try {
            const resp = await fetch(`${this.serverUrl}/bfts/llm`, {
                method: 'POST',
                headers: {
                    'Authorization': `Bearer ${this.authToken}`,
                    'Content-Type': 'application/json',
                },
                body: JSON.stringify({
                    system: msg.system,
                    user: msg.user,
                    model: msg.model ?? '',
                    temperature: msg.temperature ?? 0.7,
                    func_spec: msg.func_spec,
                    max_tokens: msg.max_tokens,
                }),
            });

            if (resp.ok) {
                const data = await resp.json() as any;
                content = data.content ?? '';
            } else {
                content = `Error: LLM proxy returned ${resp.status}`;
            }
        } catch (e: any) {
            content = `Error: LLM request failed: ${e.message}`;
        }

        this.sendToProcess({ type: 'llm_response', req_id: reqId, content });
    }

    /** Send JSON message to BFTS process stdin. */
    private sendToProcess(msg: object): void {
        if (this.proc?.stdin?.writable) {
            try {
                this.proc.stdin.write(JSON.stringify(msg) + '\n');
            } catch { /* pipe broken */ }
        }
    }

    /** Send stop command to BFTS. */
    sendStop(): void {
        this.sendToProcess({ type: 'command', action: 'stop' });
    }

    /** Send query command to BFTS. */
    sendQuery(target: string, extra: Record<string, any> = {}): void {
        this.sendToProcess({ type: 'command', action: 'query', target, ...extra });
    }

    get isRunning(): boolean {
        return this.running && this.proc !== null;
    }

    /** Helper: run a command and capture output. */
    private exec(cmd: string, args: string[], timeout = 10000): Promise<{ stdout: string; stderr: string; exitCode: number }> {
        return new Promise((resolve) => {
            const child = cp.spawn(cmd, args, { timeout });
            let stdout = '';
            let stderr = '';
            child.stdout?.on('data', (d) => { stdout += d.toString(); });
            child.stderr?.on('data', (d) => { stderr += d.toString(); });
            child.on('close', (code) => { resolve({ stdout, stderr, exitCode: code ?? 1 }); });
            child.on('error', (e) => { resolve({ stdout, stderr: e.message, exitCode: 1 }); });
        });
    }
}
