import * as vscode from 'vscode';
import * as path from 'path';
import { ChatHost } from './ChatHost';

/**
 * Thin WebviewViewProvider for the activity-bar sidebar. All chat logic
 * lives in ChatHost — this class only wires the sidebar webview into one.
 * The editor-tab variant lives in ChatPanel.
 */
export class SidebarProvider implements vscode.WebviewViewProvider {
    private host?: ChatHost;

    constructor(private readonly context: vscode.ExtensionContext) {}

    resolveWebviewView(webviewView: vscode.WebviewView): void {
        webviewView.webview.options = {
            enableScripts: true,
            localResourceRoots: [
                vscode.Uri.file(path.join(this.context.extensionPath, 'media')),
            ],
        };
        // Sidebar webviews don't fire onDidDispose; they get re-resolved on
        // visibility changes. Replace the old host if one exists so the new
        // webview gets a fresh ChatHost bound to it.
        try { this.host?.dispose(); } catch { /* noop */ }
        this.host = new ChatHost(this.context, webviewView.webview, 'sidebar');
    }
}
