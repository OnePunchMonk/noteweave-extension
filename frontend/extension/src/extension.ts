import * as vscode from 'vscode';
import { SidebarProvider } from './SidebarProvider';
import { track } from './analytics';

export function activate(context: vscode.ExtensionContext) {
    const provider = new SidebarProvider(context);

    track(context, 'extension_activated');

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
        vscode.commands.registerCommand('noteweave.openSettings', () => {
            track(context, 'command_invoked', { command: 'noteweave.openSettings' });
            vscode.commands.executeCommand(
                'workbench.action.openSettings',
                'noteweave'
            );
        })
    );
}

export function deactivate() {}
