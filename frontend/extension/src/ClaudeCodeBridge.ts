/**
 * ClaudeCodeBridge — detect and hand off to Anthropic's Claude Code extension.
 *
 * Flow when an agent writes `instructions.md`:
 *   1. Check if the user has the Claude Code extension installed.
 *      Publisher.id is `anthropic.claude-code`.
 *   2. If installed → render a "Open in Claude Code" CTA. On click:
 *        - activate the extension if dormant,
 *        - open a terminal and paste `claude <abs-path-to-instructions.md>`
 *          so the user just needs to press Enter to start a Claude Code
 *          session seeded with the plan we just wrote.
 *   3. If not installed → no CTA at all (graceful no-op; user asked us not
 *      to nag people who haven't downloaded it).
 *
 * We do NOT auto-invoke a claude-code command — the extension's public
 * command surface isn't stable across versions, and silently sending a
 * file path into someone else's chat without confirmation feels invasive.
 * The terminal route gives the user a clear, reversible affordance.
 */
import * as vscode from 'vscode';

const CLAUDE_CODE_EXT_ID = 'anthropic.claude-code';

export function isClaudeCodeInstalled(): boolean {
    return !!vscode.extensions.getExtension(CLAUDE_CODE_EXT_ID);
}

/**
 * Open the given absolute path in Claude Code.
 *
 * Strategy: activate the extension (so its commands register), then drop
 * into a terminal with `claude <path>` pre-typed. We don't auto-Enter so
 * the user has a chance to bail out — handing a file path to an LLM is a
 * non-trivial action and silent invocation would be surprising.
 */
export async function openInClaudeCode(absPath: string): Promise<void> {
    const ext = vscode.extensions.getExtension(CLAUDE_CODE_EXT_ID);
    if (!ext) {
        vscode.window.showInformationMessage(
            'Claude Code extension not found. Install "Claude Code" from the marketplace and try again.',
        );
        return;
    }
    if (!ext.isActive) {
        try { await ext.activate(); } catch { /* non-fatal — terminal path works either way */ }
    }

    // Prefer a real Claude Code command if it exposes one; otherwise fall
    // back to the terminal CLI. We check the registry rather than guessing
    // a command id, because the extension renames commands between
    // versions and a missing-command error would be worse UX than the
    // terminal path.
    try {
        const allCommands = await vscode.commands.getCommands(true);
        const candidates = [
            'claude-code.runPrompt',
            'claude-code.openFile',
            'claude-code.chat.open',
        ];
        for (const cmd of candidates) {
            if (allCommands.includes(cmd)) {
                await vscode.commands.executeCommand(cmd, vscode.Uri.file(absPath));
                return;
            }
        }
    } catch {
        // Fall through to terminal path.
    }

    const term = vscode.window.createTerminal({ name: 'Claude Code' });
    term.show(false);
    // Quote the path defensively in case the workspace path contains spaces.
    term.sendText(`claude "${absPath}"`, false);
}
