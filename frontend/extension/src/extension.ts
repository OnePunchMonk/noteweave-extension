import * as vscode from 'vscode';
import { SidebarProvider } from './SidebarProvider';
import { ChatPanel } from './ChatPanel';
import { track, identifyFromCachedToken } from './analytics';
import { checkForExtensionUpdate } from './UpdateChecker';

const SEEN_INSTALL_KEY = 'noteweave.seenInstall';

export function activate(context: vscode.ExtensionContext) {
    const provider = new SidebarProvider(context);

    // Kick off a best-effort identify from the cached extension token before
    // we start firing events. Returning signed-in users land in Umami with
    // their real name/email/plan attached from the very next event onwards —
    // previously identify() only fired when the sidebar webview booted, so
    // most session activity stayed anonymous. Fire-and-forget — does NOT
    // block activate(), and is bounded by a 4s timeout inside.
    void identifyFromCachedToken(context);

    track(context, 'extension_activated');

    // Forks installed via curl (Cursor, Windsurf, VSCodium, code-server) have
    // no marketplace channel for updates. Check on every activate, but the
    // check itself caches for 24h so we hit /extension/latest at most daily.
    // Non-blocking and never throws.
    void checkForExtensionUpdate(context);

    context.subscriptions.push(
        vscode.window.registerWebviewViewProvider('noteweave.chatView', provider)
    );

    context.subscriptions.push(
        vscode.commands.registerCommand('noteweave.start', () => {
            track(context, 'command_invoked', { command: 'noteweave.start' });
            vscode.commands.executeCommand('noteweave.chatView.focus');
        })
    );

    context.subscriptions.push(
        vscode.commands.registerCommand('noteweave.openChat', () => {
            track(context, 'command_invoked', { command: 'noteweave.openChat' });
            ChatPanel.create(context);
        })
    );

    context.subscriptions.push(
        vscode.commands.registerCommand('noteweave.openSettings', () => {
            track(context, 'command_invoked', { command: 'noteweave.openSettings' });
            vscode.commands.executeCommand(
                'workbench.action.openSettings',
                'noteweave'
            );
        })
    );

    // First-install prompt: VS Code sometimes fails to render the activity-bar
    // icon / webview until the window is reloaded. Show a one-time nudge on
    // the very first activation so users aren't stuck with a blank sidebar.
    if (!context.globalState.get<boolean>(SEEN_INSTALL_KEY)) {
        void context.globalState.update(SEEN_INSTALL_KEY, true);
        void promptReloadAfterInstall(context);
    }
}

async function promptReloadAfterInstall(context: vscode.ExtensionContext): Promise<void> {
    track(context, 'install_reload_prompt_shown');
    const choice = await vscode.window.showInformationMessage(
        'Noteweave installed. Reload the window to finish setup.',
        'Reload Window',
        'Later',
    );
    if (choice === 'Reload Window') {
        track(context, 'install_reload_prompt_accepted');
        await vscode.commands.executeCommand('workbench.action.reloadWindow');
    } else {
        track(context, 'install_reload_prompt_dismissed');
    }
}

export function deactivate() {}
