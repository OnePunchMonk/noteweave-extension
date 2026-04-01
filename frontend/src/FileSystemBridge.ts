import * as cp from 'child_process';
import * as fs from 'fs';
import * as path from 'path';
import * as vscode from 'vscode';

/** Handles file system access and code execution on behalf of the backend. */
export class FileSystemBridge {
    constructor(private readonly workspacePath: string) {}

    /** Write a file relative to workspace root. Creates parent dirs as needed. */
    async writeFile(relativePath: string, content: string): Promise<void> {
        const fullPath = path.join(this.workspacePath, relativePath);
        await fs.promises.mkdir(path.dirname(fullPath), { recursive: true });
        await fs.promises.writeFile(fullPath, content, 'utf-8');
    }

    /** Read a file relative to workspace root. Returns empty string if missing. */
    async readFile(relativePath: string): Promise<string> {
        const fullPath = path.join(this.workspacePath, relativePath);
        try {
            return await fs.promises.readFile(fullPath, 'utf-8');
        } catch {
            return '';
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
                { cwd, timeout: 120_000, maxBuffer: 5 * 1024 * 1024 },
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
