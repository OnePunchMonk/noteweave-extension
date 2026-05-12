import * as cp from 'child_process';
import * as fs from 'fs';
import * as path from 'path';
import * as vscode from 'vscode';

/** Handles file system access and code execution on behalf of the backend. */
export class FileSystemBridge {
    constructor(private readonly workspacePath: string) {}

    /** Resolve a path — use as-is if absolute, otherwise join with workspace. */
    private resolve(relativePath: string): string {
        return path.isAbsolute(relativePath) ? relativePath : path.join(this.workspacePath, relativePath);
    }

    /** Write a file relative to workspace root. Creates parent dirs as needed. */
    async writeFile(relativePath: string, content: string): Promise<void> {
        const fullPath = this.resolve(relativePath);
        await fs.promises.mkdir(path.dirname(fullPath), { recursive: true });
        await fs.promises.writeFile(fullPath, content, 'utf-8');
    }

    /** Write a binary file from base64 content. Used for PDFs and other binary artifacts. */
    async writeFileBinary(relativePath: string, base64Content: string): Promise<void> {
        const fullPath = this.resolve(relativePath);
        await fs.promises.mkdir(path.dirname(fullPath), { recursive: true });
        const bytes = Buffer.from(base64Content, 'base64');
        await fs.promises.writeFile(fullPath, bytes);
    }

    /**
     * Read a file (or chunk) relative to workspace root.
     * Returns a tagged result so callers can distinguish missing-file, empty-file,
     * and offset-past-EOF — all three used to collapse to `''` and surface as the
     * misleading "(file empty or not found)" observation, which sent the agent
     * into retry loops.
     */
    async readFile(
        relativePath: string,
        offset?: number,
        limit?: number,
    ): Promise<
        | { ok: true; content: string; size: number; pastEof: boolean }
        | { ok: false; reason: 'not_found' | 'error'; message: string }
    > {
        const fullPath = this.resolve(relativePath);
        let content: string;
        try {
            content = await fs.promises.readFile(fullPath, 'utf-8');
        } catch (e: any) {
            const code = e?.code;
            if (code === 'ENOENT' || code === 'ENOTDIR') {
                return { ok: false, reason: 'not_found', message: `path does not exist: ${fullPath}` };
            }
            return { ok: false, reason: 'error', message: `${code || 'read failed'}: ${e?.message || String(e)}` };
        }
        const size = content.length;
        const start = Math.max(0, offset || 0);
        const pastEof = start >= size && size > 0;  // size==0 isn't "past eof", it's "empty file"
        const end = limit ? start + limit : undefined;
        return { ok: true, content: content.slice(start, end), size, pastEof };
    }

    /**
     * Search for a pattern in a file. Returns matching lines with line numbers.
     * Pattern is interpreted as a JS regex when it contains regex metacharacters
     * (most importantly `|` alternation, `()`, `[]`, `?`, `+`, `*`, `^`, `$`, `.`,
     * `\`). Otherwise it's a case-insensitive literal substring match. This
     * matches what agents naturally write (e.g. `_generate_ghibli|generate_image`)
     * — the prior pure-substring behavior silently returned "no matches" for any
     * pipe-alternation query.
     */
    async grepFile(
        relativePath: string,
        pattern: string,
    ): Promise<
        | { ok: true; matches: string[]; truncated: boolean }
        | { ok: false; reason: 'not_found' | 'bad_pattern' | 'error'; message: string }
    > {
        const fullPath = this.resolve(relativePath);
        let content: string;
        try {
            content = await fs.promises.readFile(fullPath, 'utf-8');
        } catch (e: any) {
            const code = e?.code;
            if (code === 'ENOENT' || code === 'ENOTDIR') {
                return { ok: false, reason: 'not_found', message: `path does not exist: ${fullPath}` };
            }
            return { ok: false, reason: 'error', message: `${code || 'read failed'}: ${e?.message || String(e)}` };
        }

        const pat = pattern || '';
        const isRegex = /[|()\[\]?+*^$.\\]/.test(pat);
        let test: (line: string) => boolean;
        if (isRegex) {
            try {
                const re = new RegExp(pat, 'i');
                test = (line) => re.test(line);
            } catch (e: any) {
                return { ok: false, reason: 'bad_pattern', message: `invalid regex: ${e?.message || String(e)}` };
            }
        } else {
            const lower = pat.toLowerCase();
            test = (line) => line.toLowerCase().includes(lower);
        }

        const lines = content.split('\n');
        const matches: string[] = [];
        const MAX = 30;
        let truncated = false;
        for (let i = 0; i < lines.length; i++) {
            if (test(lines[i])) {
                if (matches.length >= MAX) { truncated = true; break; }
                matches.push(`L${i + 1}: ${lines[i]}`);
            }
        }
        return { ok: true, matches, truncated };
    }

    /**
     * Run a shell command in the given cwd.
     * Returns stdout, stderr, and exit_code.
     * Capped at 120s timeout.
     */
    runCommand(command: string, cwd: string): Promise<{ stdout: string; stderr: string; exit_code: number }> {
        return new Promise((resolve) => {
            cp.exec(
                command,
                { cwd, timeout: 120_000, maxBuffer: 5 * 1024 * 1024, shell: '/bin/bash' },
                (err, stdout, stderr) => {
                    resolve({
                        stdout: stdout || '',
                        stderr: stderr || '',
                        exit_code: err?.code ?? 0,
                    });
                }
            );
        });
    }

    /** List files in a directory. Returns one entry per line, dirs end with /. */
    async listFiles(relativePath: string): Promise<string> {
        const fullPath = this.resolve(relativePath);
        try {
            const entries = await fs.promises.readdir(fullPath, { withFileTypes: true });
            const lines: string[] = [];
            for (const entry of entries) {
                if (entry.name.startsWith('.') && entry.name !== '.noteweave') { continue; }
                if (['__pycache__', 'node_modules', '.venv', '.git'].includes(entry.name)) { continue; }
                lines.push(entry.isDirectory() ? `${entry.name}/` : entry.name);
            }
            return lines.sort().join('\n') || '(empty directory)';
        } catch {
            return `Error: directory not found: ${fullPath}`;
        }
    }

    /** Recursively find all .png files under workspace (figures/, plots/, etc.). */
    async findPlots(): Promise<string[]> {
        const results: string[] = [];
        await this._walkDir(this.workspacePath, results);
        return results;
    }

    private async _walkDir(dir: string, results: string[]): Promise<void> {
        let entries: fs.Dirent[];
        try {
            entries = await fs.promises.readdir(dir, { withFileTypes: true });
        } catch {
            return;
        }
        for (const entry of entries) {
            if (entry.name.startsWith('.') || entry.name === 'node_modules') {
                continue;
            }
            const full = path.join(dir, entry.name);
            if (entry.isDirectory()) {
                await this._walkDir(full, results);
            } else if (entry.isFile() && entry.name.endsWith('.png')) {
                // Return path relative to workspace
                results.push(path.relative(this.workspacePath, full));
            }
        }
    }
}
