import * as vscode from 'vscode';
import * as path from 'path';
import { ChatHost } from './ChatHost';

/**
 * ChatPanel — owns a single editor-area chat tab.
 *
 * Each call to `create()` spawns an independent panel with its own
 * ChatHost (own session_id, own AgentClient WebSocket, own _chatLog).
 * Multi-tab is intentional, so we deliberately do NOT cache a singleton
 * the way PixelLabPanel.show does.
 *
 * Behavior modeled on Claude Code's docked-chat pattern:
 *  - First call: split the active editor and open the chat in a NEW
 *    right-side column (`ViewColumn.Beside`).
 *  - Subsequent calls: open as additional TABS in that same right-side
 *    column (NOT a third split). We track the column number on the live
 *    panels and reuse it.
 *  - When the last chat tab in that column is closed, we forget the
 *    column so the next click splits again.
 *  - The chat column is also "locked" so clicking files in the explorer
 *    won't open them into our chat group.
 */

let _panelCounter = 0;

/** Live chat panels — used to find the column to reuse on subsequent opens. */
const _live = new Set<ChatPanel>();
/** Whether we've already locked the chat group during this session. */
let _groupLocked = false;

export class ChatPanel {
    static create(context: vscode.ExtensionContext): ChatPanel {
        _panelCounter += 1;

        // Pick the column. If we already have a live chat panel, reuse its
        // column so the new panel becomes a tab next to it. Otherwise split
        // the active editor and put us in a new column to the right.
        const existing = ChatPanel._firstLive();
        const column: vscode.ViewColumn = existing
            ? (existing.panel.viewColumn ?? vscode.ViewColumn.Beside)
            : vscode.ViewColumn.Beside;

        const panel = vscode.window.createWebviewPanel(
            'noteweave.chatPanel',
            `Noteweave — Chat ${_panelCounter}`,
            { viewColumn: column, preserveFocus: false },
            {
                enableScripts: true,
                retainContextWhenHidden: true,
                localResourceRoots: [
                    vscode.Uri.file(path.join(context.extensionPath, 'media')),
                ],
            },
        );
        panel.iconPath = vscode.Uri.file(path.join(context.extensionPath, 'media', 'icon.png'));

        const instance = new ChatPanel(context, panel);
        _live.add(instance);

        // Lock the chat group on first creation so user clicks in the file
        // explorer don't pile their files into our chat column. Best-effort:
        // the command exists since 1.65, but if it ever fails (older host,
        // policy restriction) we just skip — the chats still work, they
        // just share the column with whatever else lands there.
        if (!_groupLocked) {
            _groupLocked = true;
            queueMicrotask(() => {
                vscode.commands.executeCommand('workbench.action.lockEditorGroup').then(
                    undefined,
                    () => { /* noop — non-fatal */ },
                );
            });
        }

        return instance;
    }

    /** First still-alive panel, if any. Used to pick the reuse column. */
    private static _firstLive(): ChatPanel | undefined {
        for (const p of _live) { return p; }
        return undefined;
    }

    private host: ChatHost;
    private constructor(
        context: vscode.ExtensionContext,
        private readonly panel: vscode.WebviewPanel,
    ) {
        this.host = new ChatHost(
            context,
            panel.webview,
            'editor',
            () => this.dispose(),
            // Mirror chat title onto the editor tab. VS Code shows up to ~30
            // chars before truncating with ellipsis, so we cap explicitly to
            // avoid jagged mid-word cuts. Newlines collapsed to spaces.
            (title) => {
                const t = title.replace(/\s+/g, ' ').trim().slice(0, 60);
                this.panel.title = t || `Noteweave — Chat ${_panelCounter}`;
            },
        );

        panel.onDidDispose(() => {
            _live.delete(this);
            this.host.dispose();
            // If this was the last chat tab, forget the locked-column state so
            // the next openChat splits fresh again.
            if (_live.size === 0) {
                _groupLocked = false;
            }
        });
    }

    private dispose(): void {
        // Triggered when ChatHost itself requests disposal. panel.dispose
        // tears down the webview, which then re-fires onDidDispose →
        // host.dispose, but that's idempotent thanks to the _disposed flag.
        try { this.panel.dispose(); } catch { /* noop */ }
    }
}
