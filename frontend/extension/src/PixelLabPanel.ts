/**
 * PixelLabPanel — owns the "Open Lab" webview panel.
 *
 * - Single-instance: clicking "Open Lab" again focuses the existing panel
 *   instead of spawning duplicates.
 * - Loads the vendored pixel-agents webview build from
 *   `pixel-lab/dist/webview/`.
 * - Receives Noteweave WS events from SidebarProvider via `onAgentEvent()`,
 *   runs them through PixelLabBridge, and forwards the bridged events to
 *   the lab webview as if they were the upstream extension's messages.
 *
 * The chat sidebar stays untouched — both views share the same
 * AgentClient subscription via the SidebarProvider relay.
 */
import * as fs from 'fs';
import * as path from 'path';
import * as vscode from 'vscode';

import { PixelLabBridge } from './PixelLabBridge';

const VIEW_TYPE = 'noteweave.pixelLab';
const PANEL_TITLE = 'Noteweave Lab';
const BAKED_ASSETS_VERSION = 1;

/** Shape of `pixel-lab/dist/baked-assets.json` — produced by
 *  `pixel-lab/scripts/bake-assets.ts`. Pixel data is `string[][]` arrays
 *  of hex color strings, one per pixel. We don't validate deeply — if
 *  the structure is malformed the upstream webview's typed handlers
 *  will surface the error in the dev console. */
interface BakedAssets {
    version: number;
    bakedAt: string;
    characters: unknown[];
    floors: unknown[];
    walls: unknown[];
    furniture: { catalog: unknown[]; sprites: Record<string, unknown> };
    layout: unknown | null;
}

export class PixelLabPanel {
    private static current: PixelLabPanel | undefined;

    private readonly panel: vscode.WebviewPanel;
    private readonly bridge = new PixelLabBridge();
    private readonly disposables: vscode.Disposable[] = [];

    /** Decoded sprite payload. Loaded once per process from
     *  `pixel-lab/dist/baked-assets.json` and reused across panel opens. */
    private static bakedAssetsCache: BakedAssets | null | undefined = undefined;

    private constructor(panel: vscode.WebviewPanel, private readonly extensionPath: string) {
        this.panel = panel;
        this.panel.webview.options = {
            enableScripts: true,
            localResourceRoots: [
                vscode.Uri.file(path.join(extensionPath, 'pixel-lab', 'dist', 'webview')),
            ],
        };
        this.panel.webview.html = this.buildHtml();

        // Webview → extension. Most upstream messages (saveLayout,
        // loadFurnitureAssets, etc.) we intentionally drop because we don't
        // own a layout-persistence backend. The lab still works in its
        // default office state.
        this.panel.webview.onDidReceiveMessage(
            msg => this.handleWebviewMessage(msg),
            null, this.disposables,
        );

        this.panel.onDidDispose(() => this.dispose(), null, this.disposables);
    }

    /** Open the lab beside the current sidebar (Beside column) and focus it. */
    static show(extensionPath: string): void {
        const column = vscode.window.activeTextEditor?.viewColumn ?? vscode.ViewColumn.Beside;
        if (PixelLabPanel.current) {
            PixelLabPanel.current.panel.reveal(column);
            return;
        }
        const panel = vscode.window.createWebviewPanel(
            VIEW_TYPE,
            PANEL_TITLE,
            { viewColumn: column, preserveFocus: false },
            { enableScripts: true, retainContextWhenHidden: true },
        );
        // Default VS Code panel icon — pixel-art glyph would be nicer; out of scope for v1.
        panel.iconPath = vscode.Uri.file(
            path.join(extensionPath, 'media', 'noteweave-symbol.jpg'),
        );
        PixelLabPanel.current = new PixelLabPanel(panel, extensionPath);
    }

    /** True if the panel is currently open. SidebarProvider checks this to
     *  decide whether to bother bridging events. */
    static isOpen(): boolean {
        return PixelLabPanel.current !== undefined;
    }

    /** Forward a Noteweave WS event into the lab. Called by SidebarProvider
     *  for every agent event it receives. Cheap when the panel is closed. */
    static onAgentEvent(msg: Record<string, unknown>): void {
        const inst = PixelLabPanel.current;
        if (!inst) { return; }
        const events = inst.bridge.translate(msg);
        for (const ev of events) {
            inst.panel.webview.postMessage(ev);
        }
    }

    /** Reset bridge state and tell the webview to drop all characters.
     *  Called on session switch / chat clear. */
    static onSessionReset(): void {
        const inst = PixelLabPanel.current;
        if (!inst) { return; }
        const events = inst.bridge.reset();
        for (const ev of events) {
            inst.panel.webview.postMessage(ev);
        }
    }

    private dispose(): void {
        PixelLabPanel.current = undefined;
        for (const d of this.disposables.splice(0)) {
            try { d.dispose(); } catch { /* noop */ }
        }
        this.panel.dispose();
    }

    private handleWebviewMessage(msg: any): void {
        if (!msg || typeof msg !== 'object') { return; }

        // `webviewReady` is the upstream's "I'm alive, send me data" signal.
        // The webview is gated on `layoutReady` (App.tsx renders "Loading…"
        // until then) which only flips when we send `layoutLoaded`. So we
        // MUST respond to webviewReady or the lab hangs forever.
        //
        // We send the minimum to unblock rendering:
        //   - existingAgents: empty list (no characters yet — they'll be
        //     created live as the bridge translates agent_switch events).
        //   - layoutLoaded with `layout: null`: the webview's
        //     useExtensionMessages handler treats null as "use OfficeState's
        //     built-in default" (createDefaultLayout — bare walls + 2 floor
        //     tiles, no furniture). Good enough for v1.
        //   - settingsLoaded: silences the settings modal first-paint flash
        //     and turns off sound by default.
        //
        // We deliberately DON'T send characterSpritesLoaded / floorTilesLoaded /
        // wallTilesLoaded / furnitureAssetsLoaded yet — those need a
        // baked-asset pipeline (decode every PNG → ship pixel arrays).
        // Without them the canvas falls back to gray DEFAULT_FLOOR_SPRITE
        // and FALLBACK colors, so the lab renders as a low-fi gray office.
        // Sprite baking is the next milestone.
        if (msg.type === 'webviewReady') {
            // Ship sprite assets BEFORE layoutLoaded — the webview's
            // OfficeCanvas pulls floor/wall/furniture sprites the moment
            // layoutReady flips true. If layouts come first, the first
            // render frame uses fallback grey tiles for an instant.
            this.sendBakedAssets();
            this.sendExistingAgents();
            this.sendLayoutLoaded();
            this.sendSettingsLoaded();
            return;
        }

        // Some upstream messages we receive but deliberately drop:
        //   - saveLayout / saveAgentSeats: layout persistence isn't wired
        //     yet. The webview falls back to its own localStorage path.
        //   - openClaude / openSessionsFolder / exportLayout / importLayout
        //     / addExternalAssetDirectory / setSoundEnabled / setHooksInfoShown
        //     / focusAgent / closeAgent / setAlwaysShowLabels / etc.:
        //     features inherited from the upstream that don't apply to us.
        // No need to log them — silent drop is fine.
    }

    private sendExistingAgents(): void {
        this.panel.webview.postMessage({
            type: 'existingAgents',
            agents: [],
            agentMeta: {},
            folderNames: {},
        });
    }

    private sendLayoutLoaded(): void {
        // Prefer the pre-authored office layout from baked-assets.json
        // (21x22 grid, 36 furniture items — desks, chairs, plants, etc.).
        // Fall back to null when missing — webview then uses its built-in
        // createDefaultLayout() (bare walls + floors, no furniture).
        const baked = this.loadBakedAssets();
        const layout = baked?.layout ?? null;
        this.panel.webview.postMessage({
            type: 'layoutLoaded',
            layout,
            wasReset: false,
        });
    }

    private sendSettingsLoaded(): void {
        this.panel.webview.postMessage({
            type: 'settingsLoaded',
            soundEnabled: false,
            watchAllSessions: false,
            alwaysShowLabels: true,
            hooksEnabled: false,
            hooksInfoShown: true,
            externalAssetDirectories: [],
            // Match upstream version field shape so the changelog modal
            // doesn't re-trigger every time the panel opens.
            lastSeenVersion: '99.99',
            extensionVersion: '99.99',
        });
    }

    /** Ship pre-decoded sprite payloads to the webview. The upstream
     *  expects four separate postMessages with these exact shapes. See
     *  pixel-lab/webview-ui/src/hooks/useExtensionMessages.ts handlers
     *  for `characterSpritesLoaded`, `floorTilesLoaded`, `wallTilesLoaded`,
     *  and `furnitureAssetsLoaded` for the wire format we mirror. */
    private sendBakedAssets(): void {
        const baked = this.loadBakedAssets();
        if (!baked) {
            // No baked file → the webview falls back to grey-tile defaults.
            // Render still works; just looks low-fi. Already logged.
            return;
        }
        this.panel.webview.postMessage({
            type: 'characterSpritesLoaded',
            characters: baked.characters,
        });
        this.panel.webview.postMessage({
            type: 'floorTilesLoaded',
            sprites: baked.floors,
        });
        this.panel.webview.postMessage({
            type: 'wallTilesLoaded',
            sets: baked.walls,
        });
        this.panel.webview.postMessage({
            type: 'furnitureAssetsLoaded',
            catalog: baked.furniture.catalog,
            sprites: baked.furniture.sprites,
        });
    }

    /** Read pixel-lab/dist/baked-assets.json once per process and cache.
     *  Returns null on missing/invalid file; the webview will then fall
     *  back to grey-tile defaults rather than crashing. */
    private loadBakedAssets(): BakedAssets | null {
        if (PixelLabPanel.bakedAssetsCache !== undefined) {
            return PixelLabPanel.bakedAssetsCache;
        }
        const bakedPath = path.join(
            this.extensionPath, 'pixel-lab', 'dist', 'baked-assets.json',
        );
        try {
            const raw = fs.readFileSync(bakedPath, 'utf-8');
            const data = JSON.parse(raw) as BakedAssets;
            if (data.version !== BAKED_ASSETS_VERSION) {
                console.warn(
                    `[PixelLab] baked-assets.json version mismatch: ` +
                    `got ${data.version}, expected ${BAKED_ASSETS_VERSION}. ` +
                    `Re-run scripts/build-pixel-lab.sh.`,
                );
                PixelLabPanel.bakedAssetsCache = null;
                return null;
            }
            PixelLabPanel.bakedAssetsCache = data;
            return data;
        } catch (e) {
            console.warn(
                `[PixelLab] could not load baked-assets.json from ${bakedPath}. ` +
                `Run scripts/build-pixel-lab.sh to generate it. ` +
                `Falling back to grey-tile defaults. Error: ${e}`,
            );
            PixelLabPanel.bakedAssetsCache = null;
            return null;
        }
    }

    /** Read the vite-built index.html, rewrite asset URIs through
     *  webview.asWebviewUri, and inject CSP. */
    private buildHtml(): string {
        const distRoot = path.join(this.extensionPath, 'pixel-lab', 'dist', 'webview');
        const indexPath = path.join(distRoot, 'index.html');

        let html: string;
        try {
            html = fs.readFileSync(indexPath, 'utf-8');
        } catch (e) {
            return errorHtml(
                'Pixel Lab is not built yet.',
                `Expected a built webview at <code>${indexPath}</code>. ` +
                'Run <code>cd frontend/extension/pixel-lab/webview-ui && npm run build</code>.',
            );
        }

        const webview = this.panel.webview;
        const baseUri = webview.asWebviewUri(vscode.Uri.file(distRoot));
        const cspSource = webview.cspSource;
        const nonce = makeNonce();

        // Vite emits relative `./assets/...` paths in index.html. Inject a
        // <base> so all relative URLs resolve under the webview-served root,
        // and rewrite the script/link tags to add the nonce.
        html = html.replace(
            /<head>/i,
            `<head><base href="${baseUri.toString()}/" />` +
            `<meta http-equiv="Content-Security-Policy" content="` +
              `default-src 'none'; ` +
              `img-src ${cspSource} data: blob:; ` +
              `font-src ${cspSource} data:; ` +
              `style-src ${cspSource} 'unsafe-inline'; ` +
              `script-src ${cspSource} 'nonce-${nonce}'; ` +
              `connect-src ${cspSource}; ` +
              `media-src ${cspSource} data:;` +
            `" />`,
        );
        // Add nonce to every <script type="module" src="...">
        html = html.replace(
            /<script\s+type="module"/g,
            `<script nonce="${nonce}" type="module"`,
        );
        return html;
    }
}

function makeNonce(): string {
    const chars = 'ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789';
    let nonce = '';
    for (let i = 0; i < 32; i++) {
        nonce += chars.charAt(Math.floor(Math.random() * chars.length));
    }
    return nonce;
}

function errorHtml(title: string, body: string): string {
    return `<!DOCTYPE html>
<html><head><meta charset="UTF-8"/><title>${title}</title>
<style>
  body { font-family: var(--vscode-font-family, system-ui); padding: 24px; color: var(--vscode-foreground); background: var(--vscode-editor-background); }
  h1 { font-size: 14px; margin: 0 0 8px; }
  p { font-size: 12px; margin: 0; opacity: 0.8; }
  code { background: var(--vscode-textCodeBlock-background); padding: 2px 6px; border-radius: 3px; font-size: 11.5px; }
</style></head>
<body><h1>${title}</h1><p>${body}</p></body></html>`;
}
