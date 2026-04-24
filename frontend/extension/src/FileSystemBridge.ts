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

    /** Read a file (or chunk) relative to workspace root. Returns empty string if missing. */
    async readFile(relativePath: string, offset?: number, limit?: number): Promise<string> {
        const fullPath = this.resolve(relativePath);
        try {
            const content = await fs.promises.readFile(fullPath, 'utf-8');
            const start = offset || 0;
            const end = limit ? start + limit : undefined;
            return content.slice(start, end);
        } catch {
            return '';
        }
    }

    /** Search for a pattern in a file. Returns matching lines with line numbers. */
    async grepFile(relativePath: string, pattern: string): Promise<string> {
        const fullPath = this.resolve(relativePath);
        try {
            const content = await fs.promises.readFile(fullPath, 'utf-8');
            const lowerPattern = (pattern || '').toLowerCase();
            const lines = content.split('\n');
            const matches: string[] = [];
            for (let i = 0; i < lines.length && matches.length < 30; i++) {
                if (lines[i].toLowerCase().includes(lowerPattern)) {
                    matches.push(`L${i + 1}: ${lines[i]}`);
                }
            }
            return matches.length > 0 ? matches.join('\n') : `(no matches for '${pattern}')`;
        } catch {
            return '(file not found)';
        }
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
