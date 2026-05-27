import * as vscode from 'vscode';
import * as path from 'path';
import * as fs from 'fs';
import * as os from 'os';
import { AgentClient } from './AgentClient';
import { PixelLabPanel } from './PixelLabPanel';
import { track, identify, clearIdentity } from './analytics';
import { openInClaudeCode } from './ClaudeCodeBridge';

const SECRET_TOKEN = 'noteweave.authToken';
const API_KEYS_SECRET = 'noteweave.apiKeys';
// globalState fallback used only when SecretStorage is unavailable on the
// platform (typical on headless Linux without libsecret/gnome-keyring). The
// token is stored unencrypted in this fallback path — see _safeStoreSecret.
const SECRET_TOKEN_FALLBACK = 'noteweave.authTokenFallback';

// Build the platform telemetry headers sent on every auth check. Lets the
// backend log which platforms (linux/darwin/win32) actually reach auth and
// which fail — see backend/routes/auth.py:verify_token_endpoint.
function buildPlatformHeaders(extVersion: string, secretStoreState: string): Record<string, string> {
    return {
        'X-NW-Platform': process.platform || 'unknown',
        'X-NW-OS-Release': (os.release() || '').slice(0, 64),
        'X-NW-Secret-Store': secretStoreState,
        'X-NW-Ext-Version': extVersion,
    };
}

export type ChatSurface = 'sidebar' | 'editor';

export class ChatHost {
    private client?: AgentClient;
    private _chatHistory: { role: string; content: string }[] = [];
    private _terminal?: vscode.Terminal;
    private _sessionId?: string;  // persist session ID across webview reloads
  private _instanceId?: string;
  private _webviewReady = false;
  private _pendingWebviewMessages: object[] = [];
  private _disposed = false;

  // Client-side chat history writer. Replaces the old backend chat_export so
  // transcripts are saved incrementally (not just on send_done), even across
  // crashes and mid-pipeline session switches. State is per session_id so
  // switching chats doesn't clobber the other one.
  private _chatLog = new Map<string, {
      title: string;
      createdAt: string;
      updatedAt: string;
      messages: object[];
  }>();
  private _chatLogFlushTimer: NodeJS.Timeout | null = null;
  private _chatLogDirtySessions = new Set<string>();
  private _healthPollTimer: NodeJS.Timeout | null = null;

    constructor(
        private readonly context: vscode.ExtensionContext,
        private readonly _webview: vscode.Webview,
        private readonly _surface: ChatSurface,
        private readonly _onDispose?: () => void,
        // Container hook: called whenever the chat title changes so the
        // hosting panel can mirror it onto its tab/view title. ChatPanel
        // passes a callback that does `panel.title = t`. Sidebar passes
        // nothing (its title is fixed by package.json).
        private readonly _onTitleChange?: (title: string) => void,
    ) {
        this._webviewReady = false;
        this._webview.html = this._getHtml(this._webview);
        this._registerListeners();
    }

    /** Public teardown — call when the owning view/panel disposes. */
    dispose(): void {
        if (this._disposed) { return; }
        this._disposed = true;
        try { this.client?.disconnect(); } catch { /* noop */ }
        this.client = undefined;
        if (this._chatLogFlushTimer) {
            clearTimeout(this._chatLogFlushTimer);
            this._chatLogFlushTimer = null;
        }
        if (this._chatIndexFlushTimer) {
            clearTimeout(this._chatIndexFlushTimer);
            this._chatIndexFlushTimer = null;
        }
        if (this._healthPollTimer) {
            clearInterval(this._healthPollTimer);
            this._healthPollTimer = null;
        }
        try { this._terminal?.dispose(); } catch { /* noop */ }
        this._terminal = undefined;
        try { this._onDispose?.(); } catch { /* noop */ }
    }

    private _postAuthState(authenticated: boolean, userName?: string | null): void {
      this._postToWebview({ type: 'auth_state', authenticated, userName: userName || null });
    }

    private _byokApiBase(): string {
      const config = vscode.workspace.getConfiguration('noteweave');
      const raw = config.get<string>('serverUrl', 'https://api.noteweave.io')
        || 'https://api.noteweave.io';
      return raw.replace('ws://', 'http://').replace('wss://', 'https://');
    }

    /** Poll the backend's /health every 30s and push a health_state
     *  message to the webview so the header pill can render live status.
     *  Started on first webview-ready; cleaned up in dispose(). */
    private _startHealthPolling(): void {
      if (this._healthPollTimer) return;
      const url = `${this._byokApiBase()}/health`;
      const tick = async (): Promise<void> => {
        if (this._disposed) return;
        try {
          const ctrl = new AbortController();
          const to = setTimeout(() => ctrl.abort(), 5000);
          const resp = await fetch(url, { signal: ctrl.signal });
          clearTimeout(to);
          if (!resp.ok) throw new Error(`http ${resp.status}`);
          const data = await resp.json() as { status?: string; queued_jobs?: number };
          this._postToWebview({
            type: 'health_state',
            ok: data.status === 'ok',
            queued: data.queued_jobs ?? null,
          });
        } catch {
          this._postToWebview({ type: 'health_state', ok: false, queued: null });
        }
      };
      // Fire immediately + every 30s. Webview pill stays "Checking…"
      // until the first response.
      void tick();
      this._healthPollTimer = setInterval(() => { void tick(); }, 30_000);
    }

    private async _getSavedApiKeys(): Promise<{
      use_platform_keys: boolean;
      anthropic_api_key: boolean;
      openai_api_key: boolean;
      s2_api_key: boolean;
    }> {
      // BYOK lives in the backend DB (encrypted at rest). The server returns
      // booleans only — never the raw keys — so the settings UI can show
      // "(saved)" indicators without trusting the local SecretStorage as the
      // source of truth.
      try {
        const token = await this._getToken();
        if (token) {
          const resp = await fetch(`${this._byokApiBase()}/api/byok`, {
            method: 'GET',
            headers: { 'Authorization': `Bearer ${token}` },
          });
          if (resp.ok) {
            const data = await resp.json() as {
              use_platform_keys?: boolean;
              openai?: boolean;
              anthropic?: boolean;
              s2?: boolean;
            };
            return {
              use_platform_keys: data.use_platform_keys !== false,
              anthropic_api_key: Boolean(data.anthropic),
              openai_api_key: Boolean(data.openai),
              s2_api_key: Boolean(data.s2),
            };
          }
        }
      } catch (e) {
        console.warn('[BYOK] /api/byok GET failed, falling back to local cache:', e);
      }
      // Fallback: local SecretStorage (legacy path; also used when the
      // backend is unreachable so the UI still shows something sensible).
      const raw = await this.context.secrets.get(API_KEYS_SECRET);
      if (!raw) {
        return {
          use_platform_keys: true,
          anthropic_api_key: false,
          openai_api_key: false,
          s2_api_key: false,
        };
      }
      try {
        const parsed = JSON.parse(raw) as {
          use_platform_keys?: boolean;
          anthropic_api_key?: string;
          openai_api_key?: string;
          s2_api_key?: string;
        };
        return {
          use_platform_keys: parsed.use_platform_keys !== false,
          anthropic_api_key: Boolean(parsed.anthropic_api_key),
          openai_api_key: Boolean(parsed.openai_api_key),
          s2_api_key: Boolean(parsed.s2_api_key),
        };
      } catch {
        return {
          use_platform_keys: true,
          anthropic_api_key: false,
          openai_api_key: false,
          s2_api_key: false,
        };
      }
    }

    private async _saveApiKeys(payload: {
      use_platform_keys: boolean;
      anthropic_api_key?: string;
      openai_api_key?: string;
      s2_api_key?: string;
    }): Promise<void> {
      // Persist to the backend (authoritative — keys are encrypted with a
      // per-user salt and used by the agent pipeline in the worker process).
      // We still mirror a minimal flag to local SecretStorage so the UI can
      // load instantly without a round-trip on first paint.
      const token = await this._getToken();
      if (token) {
        try {
          const resp = await fetch(`${this._byokApiBase()}/api/byok`, {
            method: 'POST',
            headers: {
              'Authorization': `Bearer ${token}`,
              'Content-Type': 'application/json',
            },
            body: JSON.stringify({
              use_platform_keys: payload.use_platform_keys,
              // null means "leave as-is"; empty string means "delete".
              // When switching to platform mode, we don't wipe the stored
              // keys — the user might toggle back. The backend simply
              // ignores them while use_platform_keys=true.
              openai_api_key: payload.use_platform_keys
                ? null
                : (payload.openai_api_key ?? null),
              anthropic_api_key: payload.use_platform_keys
                ? null
                : (payload.anthropic_api_key ?? null),
              s2_api_key: payload.use_platform_keys
                ? null
                : (payload.s2_api_key ?? null),
            }),
          });
          if (!resp.ok) {
            const body = await resp.text();
            console.warn('[BYOK] /api/byok POST failed:', resp.status, body.slice(0, 200));
            throw new Error(`Save failed (${resp.status})`);
          }
        } catch (e) {
          // Surface to the webview so the settings panel can show an error.
          this._postToWebview({
            type: 'keys_error',
            message: `Could not save BYOK keys: ${(e as Error).message}`,
          });
          throw e;
        }
      }
      // Local mirror — booleans+flag only, no raw keys (the DB is the
      // source of truth; storing raw keys both places risks divergence).
      await this.context.secrets.store(API_KEYS_SECRET, JSON.stringify({
        use_platform_keys: payload.use_platform_keys,
        anthropic_api_key: '',
        openai_api_key: '',
        s2_api_key: '',
      }));
    }

    private async _logout(): Promise<void> {
      await this._safeDeleteToken();
      this.client?.disconnect();
      this.client = undefined;
    }

    private _sessionStorageKey(): string | undefined {
        const workspacePath = vscode.workspace.workspaceFolders?.[0]?.uri.fsPath;
        return workspacePath ? `noteweave.sessionId:${workspacePath}` : undefined;
    }

    private _instanceStorageKey(): string | undefined {
      const workspacePath = vscode.workspace.workspaceFolders?.[0]?.uri.fsPath;
      return workspacePath ? `noteweave.instanceId:${workspacePath}` : undefined;
    }

    private async _loadPersistedSessionId(): Promise<void> {
        // Editor-tab hosts intentionally never restore from workspaceState.
        // workspaceState is global to the workspace, so loading it would
        // make every new editor tab clone whatever session the sidebar
        // (or another tab) is currently using — which is exactly the
        // duplicate-conversation bug we hit. Each editor tab is meant to
        // be a fresh, independent conversation, like a new ChatGPT tab.
        if (this._surface === 'editor') {
            return;
        }
        if (this._sessionId) {
            return;
        }
        const key = this._sessionStorageKey();
        if (!key) {
            return;
        }
        this._sessionId = this.context.workspaceState.get<string>(key);
    }

      private async _loadPersistedInstanceId(): Promise<void> {
        // See _loadPersistedSessionId — editor tabs don't share instance state.
        // Mint a fresh instance_id in memory so the WS still has one, but
        // don't write it to workspaceState (which would clobber sidebar's
        // value).
        if (this._surface === 'editor') {
          this._instanceId = this._instanceId || `inst_${Date.now()}`;
          return;
        }
        if (this._instanceId) {
          return;
        }
        const key = this._instanceStorageKey();
        if (!key) {
          return;
        }
        this._instanceId = this.context.workspaceState.get<string>(key);
        if (!this._instanceId) {
          this._instanceId = `inst_${Date.now()}`;
          await this.context.workspaceState.update(key, this._instanceId);
          return;
        }
      }

    private async _persistSessionId(sessionId?: string): Promise<void> {
        // Editor tabs are intentionally ephemeral — they must never write
        // back to workspaceState (which is shared with the sidebar). If
        // they did, opening a panel would clobber the sidebar's persisted
        // session and the sidebar would resume into the wrong chat next
        // launch.
        if (this._surface === 'editor') {
            return;
        }
        const key = this._sessionStorageKey();
        if (!key) {
            return;
        }
        await this.context.workspaceState.update(key, sessionId);
    }

    private async _resetSession(): Promise<void> {
        // Don't destroy the client — just switch session ID and reconnect.
        // Token is reused, no re-auth needed.
        const newSessionId = `ext_${Date.now()}`;
        this._sessionId = newSessionId;
        this._chatHistory = [];
        await this._persistSessionId(newSessionId);

        if (this.client) {
            await this.client.switchSession(newSessionId);
        }
        // New session → wipe characters from the lab too (no-op when closed).
        try { PixelLabPanel.onSessionReset(); } catch { /* never break the chat path */ }
    }

    // ── Client-side chat history helpers ─────────────────────────────────────

    private _newChatEntry(): {
        title: string;
        createdAt: string;
        updatedAt: string;
        messages: object[];
    } {
        const now = new Date().toISOString();
        return { title: '', createdAt: now, updatedAt: now, messages: [] };
    }

    // ── Chat index ──────────────────────────────────────────────────────────
    //
    // `.noteweave/chats/_index.json` holds metadata for every saved chat so
    // the History panel can render in <50ms regardless of how many sessions
    // exist or how big they are. Each entry holds title, timestamps, a short
    // first-user-message preview, and the file size — JUST enough to render a
    // list row. The full transcript stays in `<sid>.json` and is only read
    // when the user opens that specific session.
    //
    // Schema:
    //   { "ext_1234567890": { title, created_at, updated_at, preview, size_bytes } }
    //
    // Robustness:
    //   - Missing/corrupt → fall back to a one-shot directory scan (capped).
    //   - Out-of-sync (chat file exists but no index entry) → opportunistically
    //     add on next flush.
    //   - In-memory cache means repeated panel-opens don't re-read disk.
    private _chatIndexCache: Record<string, {
        title: string;
        created_at: string;
        updated_at: string;
        preview: string;
        size_bytes: number;
    }> | null = null;
    private _chatIndexLoaded = false;
    private _chatIndexFlushTimer: NodeJS.Timeout | null = null;

    private _chatIndexUri(): vscode.Uri | null {
        const wp = vscode.workspace.workspaceFolders?.[0]?.uri;
        if (!wp) { return null; }
        return vscode.Uri.joinPath(wp, '.noteweave', 'chats', '_index.json');
    }

    /**
     * Load the index from disk. Cached after first call; subsequent calls
     * return the same in-memory object. If the index file is missing or
     * unreadable, `_chatIndexCache` stays null and `_rebuildChatIndex()`
     * is the recovery path.
     */
    private async _loadChatIndex(): Promise<Record<string, any> | null> {
        if (this._chatIndexLoaded) { return this._chatIndexCache; }
        const uri = this._chatIndexUri();
        if (!uri) { this._chatIndexLoaded = true; return null; }
        try {
            const bytes = await vscode.workspace.fs.readFile(uri);
            const parsed = JSON.parse(Buffer.from(bytes).toString('utf-8'));
            if (parsed && typeof parsed === 'object') {
                this._chatIndexCache = parsed as Record<string, any>;
            }
        } catch {
            // Missing or corrupt — leave cache null; caller will rebuild.
        }
        this._chatIndexLoaded = true;
        return this._chatIndexCache;
    }

    /**
     * One-shot scan of `.noteweave/chats/*.json` to rebuild the index.
     * Used when the index file is missing (first run after upgrade) or
     * corrupted. Caps reads to the newest 100 files by name (sessions
     * are `ext_<ms>` so lexicographic ≈ chronological) so users with
     * 500+ chats don't pay a multi-second open. The rest land in the
     * index lazily — on next flush — without blocking the panel.
     */
    private async _rebuildChatIndex(): Promise<Record<string, any>> {
        const idx: Record<string, any> = {};
        const wp = vscode.workspace.workspaceFolders?.[0]?.uri;
        if (!wp) { this._chatIndexCache = idx; return idx; }
        const chatsDir = vscode.Uri.joinPath(wp, '.noteweave', 'chats');
        let entries: [string, vscode.FileType][] = [];
        try {
            entries = await vscode.workspace.fs.readDirectory(chatsDir);
        } catch { /* dir doesn't exist yet */ }

        // Filter + sort newest-first, then cap.
        const files = entries
            .filter(([name, kind]) => kind === vscode.FileType.File && name.endsWith('.json') && name !== '_index.json')
            .map(([name]) => name)
            .sort()
            .reverse()
            .slice(0, 100);

        // Per-file size cap to avoid reading multi-MB blobs during the rebuild.
        const MAX_SCAN_FILE_BYTES = 1 * 1024 * 1024;  // 1 MB

        for (const name of files) {
            const fileUri = vscode.Uri.joinPath(chatsDir, name);
            try {
                const stat = await vscode.workspace.fs.stat(fileUri);
                const sid = name.replace(/\.json$/, '');
                if (stat.size > MAX_SCAN_FILE_BYTES) {
                    // Big file — record metadata without reading content.
                    idx[sid] = {
                        title: '',
                        created_at: '',
                        updated_at: '',
                        preview: '(large session — open to load)',
                        size_bytes: stat.size,
                    };
                    continue;
                }
                const bytes = await vscode.workspace.fs.readFile(fileUri);
                const parsed = JSON.parse(Buffer.from(bytes).toString('utf-8'));
                const realSid = String(parsed.session_id || sid);
                const messages: any[] = Array.isArray(parsed.messages) ? parsed.messages : [];
                let preview = '';
                for (const m of messages) {
                    if (m && m.type === 'user' && typeof m.text === 'string' && m.text.trim()) {
                        preview = m.text.trim().slice(0, 120);
                        break;
                    }
                }
                idx[realSid] = {
                    title: String(parsed.title || ''),
                    created_at: String(parsed.created_at || ''),
                    updated_at: String(parsed.updated_at || ''),
                    preview,
                    size_bytes: stat.size,
                };
            } catch { /* skip corrupt file */ }
        }
        this._chatIndexCache = idx;
        this._chatIndexLoaded = true;
        // Persist the rebuild so subsequent panel-opens don't repeat it.
        this._scheduleChatIndexFlush(/* eager */ true);
        return idx;
    }

    /**
     * Update a single entry in the in-memory index and schedule a debounced
     * write. Called from _flushChatLog after each chat-file write so the
     * index stays in sync. Cheap because we never re-read the chat file —
     * the caller already has the data we need.
     */
    private _updateChatIndexEntry(sessionId: string, fields: {
        title?: string;
        created_at?: string;
        updated_at?: string;
        preview?: string;
        size_bytes?: number;
    }): void {
        if (!this._chatIndexCache) { this._chatIndexCache = {}; }
        const existing = this._chatIndexCache[sessionId] || {
            title: '', created_at: '', updated_at: '', preview: '', size_bytes: 0,
        };
        this._chatIndexCache[sessionId] = { ...existing, ...fields };
        this._chatIndexLoaded = true;
        this._scheduleChatIndexFlush();
    }

    private _scheduleChatIndexFlush(eager: boolean = false): void {
        // Coalesce: 800ms after the last update, or 50ms if eager.
        if (this._chatIndexFlushTimer) { clearTimeout(this._chatIndexFlushTimer); }
        const delay = eager ? 50 : 800;
        this._chatIndexFlushTimer = setTimeout(() => {
            this._chatIndexFlushTimer = null;
            this._flushChatIndex().catch(err => console.warn('[NW] chat index flush failed:', err));
        }, delay);
    }

    private async _flushChatIndex(): Promise<void> {
        if (!this._chatIndexCache) { return; }
        const uri = this._chatIndexUri();
        if (!uri) { return; }
        try {
            // Ensure parent dir exists.
            await vscode.workspace.fs.createDirectory(vscode.Uri.joinPath(uri, '..'));
        } catch { /* exists */ }
        const out = Buffer.from(JSON.stringify(this._chatIndexCache, null, 2), 'utf-8');
        await vscode.workspace.fs.writeFile(uri, out);
    }

    /**
     * Shape webview events into the persisted-chat schema.
     *
     * Disk format keeps three event types:
     *   - {type: 'user',      text}
     *   - {type: 'agent',     agent, text}
     *   - {type: 'tool_call', tool, agent, args, result_preview?}
     *
     * Several webview-only event types map back to `tool_call` because
     * they ARE tool calls visualized as cards:
     *   - {type: 'questionnaire', args} → {tool_call, tool: 'ask_user_batch', args}
     *   - {type: 'scope_brief',   args} → {tool_call, tool: 'finalize_scope', args}
     *   - {type: 'plan',          args} → {tool_call, tool: 'plan',           args}
     *   - {type: 'plan_update',   args} → {tool_call, tool: 'plan_update',    args}
     *
     * `tool_result` events are merged into the most recent `tool_call` as
     * a 200-char `result_preview` rather than stored as a separate entry —
     * the LLM doesn't need the full result on resume.
     *
     * `thought`, `switch`, `system` are dropped from disk (the live event
     * stream still renders them — this filter is disk-only).
     */
    private _filterEventForPersistence(
        event: any,
        existing: object[],
    ): object | null {
        if (!event || typeof event !== 'object') { return null; }
        const t = String(event.type || '');

        if (t === 'user') {
            return { type: 'user', text: String(event.text || '') };
        }
        if (t === 'agent') {
            return {
                type: 'agent',
                agent: String(event.agent || ''),
                text: String(event.text || ''),
            };
        }
        if (t === 'tool_call') {
            return {
                type: 'tool_call',
                tool: String(event.tool || ''),
                agent: String(event.agent || ''),
                args: event.args ?? '',
            };
        }
        // Webview-synthesized card events that are really tool calls under
        // the hood. Persist them as tool_call so they survive resume + so
        // the LLM rehydration path sees them as actions, not opaque blobs.
        const SYNTHETIC_TOOL_TYPES: Record<string, string> = {
            'questionnaire': 'ask_user_batch',
            'scope_brief':   'finalize_scope',
            'plan':          'plan',
            'plan_update':   'plan_update',
        };
        if (SYNTHETIC_TOOL_TYPES[t]) {
            return {
                type: 'tool_call',
                tool: SYNTHETIC_TOOL_TYPES[t],
                agent: String(event.agent || ''),
                args: event.args ?? {},
            };
        }
        if (t === 'tool_result') {
            // Merge into the most recent tool_call in `existing`. If there
            // isn't one (rare race), drop the event silently rather than
            // creating a tool_call without args.
            const preview = String(event.result || '').slice(0, 200);
            for (let i = existing.length - 1; i >= 0; i--) {
                const prev: any = existing[i];
                if (prev && prev.type === 'tool_call') {
                    prev.result_preview = preview;
                    break;
                }
                // Don't reach back past another `user` or `agent` boundary —
                // the result definitively belongs to a recent tool call.
                if (prev && (prev.type === 'user' || prev.type === 'agent')) { break; }
            }
            return null;
        }
        // Drop thought / switch / system / unknown.
        return null;
    }

    /**
     * Read the persisted chat transcript for a session from disk.
     * Returns the (already-migrated, on next list_chats_request anyway)
     * messages array, or [] if no file or the file is unreadable.
     *
     * Used by `resume_session` to feed the backend its prior context
     * after a Redis eviction.
     */
    private async _loadPersistedTranscript(sessionId: string): Promise<object[]> {
        const wp = vscode.workspace.workspaceFolders?.[0]?.uri;
        if (!wp) { return []; }
        const fileUri = vscode.Uri.joinPath(wp, '.noteweave', 'chats', `${sessionId}.json`);
        try {
            const bytes = await vscode.workspace.fs.readFile(fileUri);
            const parsed = JSON.parse(Buffer.from(bytes).toString('utf-8'));
            const raw = Array.isArray(parsed?.messages) ? parsed.messages : [];
            // Run the migration filter so the backend always sees the new
            // schema, even if this file is still in the old format and
            // hasn't been list_chats_request'd yet this session.
            const { migrated } = this._migrateMessages(raw);
            return migrated;
        } catch {
            return [];
        }
    }

    /**
     * Migrate an old-schema messages array to the new disk schema.
     *
     * Old files may contain `thought` / `tool_result` / `plan` /
     * `questionnaire` / `scope_brief` / `switch` / `system` entries.
     * The new schema is just `user` / `agent` / `tool_call` (with optional
     * inline `result_preview` on tool_calls).
     *
     * Returns:
     *   - migrated: the new messages array
     *   - dirty:    true iff anything changed (caller writes file iff true)
     */
    private _migrateMessages(
        rawMessages: any[],
    ): { migrated: object[]; dirty: boolean } {
        const KEEP = new Set(['user', 'agent', 'tool_call']);
        // Same mapping as _filterEventForPersistence — synthetic card types
        // are really tool calls.
        const SYNTHETIC_TOOL_TYPES: Record<string, string> = {
            'questionnaire': 'ask_user_batch',
            'scope_brief':   'finalize_scope',
            'plan':          'plan',
            'plan_update':   'plan_update',
        };
        let dirty = false;
        const out: any[] = [];
        for (const m of rawMessages) {
            if (!m || typeof m !== 'object') { dirty = true; continue; }
            const t = String(m.type || '');
            if (KEEP.has(t)) {
                if (t === 'tool_call') {
                    out.push({
                        type: 'tool_call',
                        tool: String(m.tool || ''),
                        agent: String(m.agent || ''),
                        args: m.args ?? '',
                        ...(m.result_preview ? { result_preview: String(m.result_preview).slice(0, 200) } : {}),
                    });
                } else if (t === 'user') {
                    out.push({ type: 'user', text: String(m.text || '') });
                } else if (t === 'agent') {
                    out.push({
                        type: 'agent',
                        agent: String(m.agent || ''),
                        text: String(m.text || ''),
                    });
                }
                continue;
            }
            if (SYNTHETIC_TOOL_TYPES[t]) {
                out.push({
                    type: 'tool_call',
                    tool: SYNTHETIC_TOOL_TYPES[t],
                    agent: String(m.agent || ''),
                    args: m.args ?? {},
                });
                dirty = true;
                continue;
            }
            if (t === 'tool_result') {
                const preview = String(m.result || '').slice(0, 200);
                for (let i = out.length - 1; i >= 0; i--) {
                    const prev = out[i];
                    if (prev && prev.type === 'tool_call') {
                        prev.result_preview = preview;
                        break;
                    }
                    if (prev && (prev.type === 'user' || prev.type === 'agent')) { break; }
                }
                dirty = true;
                continue;
            }
            // thought / switch / system / unknown — drop.
            dirty = true;
        }
        return { migrated: out, dirty };
    }

    private _scheduleChatLogFlush(sessionId: string, eager: boolean = false): void {
        this._chatLogDirtySessions.add(sessionId);
        // Coalesce: a burst of events gets one write 300ms later. If eager
        // (title update), shorten to 50ms so the title appears fast.
        const delay = eager ? 50 : 300;
        if (this._chatLogFlushTimer) {
            clearTimeout(this._chatLogFlushTimer);
        }
        this._chatLogFlushTimer = setTimeout(() => {
            this._chatLogFlushTimer = null;
            const sids = Array.from(this._chatLogDirtySessions);
            this._chatLogDirtySessions.clear();
            for (const sid of sids) {
                this._flushChatLog(sid).catch(err => {
                    console.error(`[NW] chat_log flush failed for ${sid}:`, err);
                });
            }
        }, delay);
    }

    private async _flushChatLog(sessionId: string): Promise<void> {
        const entry = this._chatLog.get(sessionId);
        if (!entry || !entry.messages.length) { return; }
        const wp = vscode.workspace.workspaceFolders?.[0]?.uri;
        if (!wp) { return; }
        const chatsDir = vscode.Uri.joinPath(wp, '.noteweave', 'chats');
        const outFile = vscode.Uri.joinPath(chatsDir, `${sessionId}.json`);
        // Ensure the directory exists (createDirectory is idempotent).
        try { await vscode.workspace.fs.createDirectory(chatsDir); } catch { /* exists */ }
        // If a file already exists on disk and is older than memory, keep the
        // memory createdAt (we overwrite). If it exists and memory's createdAt
        // is just-now (new session in this process), prefer the on-disk one.
        let createdAt = entry.createdAt;
        try {
            const existing = await vscode.workspace.fs.readFile(outFile);
            const parsed = JSON.parse(Buffer.from(existing).toString('utf-8'));
            if (parsed && parsed.created_at) { createdAt = String(parsed.created_at); }
        } catch { /* fine, first write */ }
        const payload = {
            session_id: sessionId,
            title: entry.title,
            created_at: createdAt,
            updated_at: entry.updatedAt,
            messages: entry.messages,
        };
        const bytes = Buffer.from(JSON.stringify(payload, null, 2), 'utf-8');
        await vscode.workspace.fs.writeFile(outFile, bytes);

        // Mirror the metadata into _index.json so the History panel can
        // render this session in the next list_chats_request without
        // touching the (potentially huge) full transcript.
        let preview = '';
        for (const m of entry.messages as any[]) {
            if (m && m.type === 'user' && typeof m.text === 'string' && m.text.trim()) {
                preview = m.text.trim().slice(0, 120);
                break;
            }
        }
        // Initialize the cache if we haven't loaded the index yet — better
        // to start a fresh one than to skip the update and let the index
        // drift out of sync with the chat files.
        if (!this._chatIndexLoaded) {
            this._chatIndexLoaded = true;
            this._chatIndexCache = this._chatIndexCache || {};
        }
        this._updateChatIndexEntry(sessionId, {
            title: entry.title,
            created_at: createdAt,
            updated_at: entry.updatedAt,
            preview,
            size_bytes: bytes.length,
        });
    }

    private _registerListeners(): void {
        // Track active editor for file context chip
        const updateFileContext = () => {
            const editor = vscode.window.activeTextEditor;
            if (editor) {
                const fileName = path.basename(editor.document.fileName);
                const sel = editor.selection;
                const lineCount = sel.isEmpty ? 0 : (sel.end.line - sel.start.line + 1);
                this._postToWebview({
                    type: 'file_context',
                    fileName,
                    filePath: editor.document.fileName,
                    linesSelected: lineCount,
                });
            } else {
                this._postToWebview({ type: 'file_context', fileName: '', filePath: '', linesSelected: 0 });
            }
        };
        vscode.window.onDidChangeActiveTextEditor(updateFileContext);
        vscode.window.onDidChangeTextEditorSelection(updateFileContext);
        updateFileContext();

        this._webview.onDidReceiveMessage(async (msg) => {
            switch (msg.type) {
                case 'ready': {
                    await this._loadPersistedSessionId();
                  await this._loadPersistedInstanceId();
                  this._webviewReady = true;
                  this._flushPendingWebviewMessages();
                  // Start backend-health polling so the header pill goes
                  // live → green/red based on /health. Idempotent — only
                  // creates the interval once per ChatHost instance.
                  this._startHealthPolling();
                    let token: string | null = await this._getToken() || null;
                    if (token) {
                    this._postAuthState(true);
                        await this._initClient();
                    } else {
                    this._postAuthState(false);
                    this._postToWebview({ type: 'needs_login', message: 'Login to start using Noteweave.' });
                    }
                    break;
                }

                case 'resume_session': {
                    if (this.client) {
                        await this.client.restoreSession();
                        // After reconnecting, push the on-disk chat history
                        // so the backend can rehydrate msg_buffer if Redis
                        // has been evicted. Backend skips if buffer is
                        // already populated, so this is safe to always
                        // call.
                        try {
                            const sid = this._sessionId;
                            if (sid) {
                                const transcript = await this._loadPersistedTranscript(sid);
                                if (transcript.length > 0) {
                                    this.client.sendRehydrate(transcript);
                                }
                            }
                        } catch (e) {
                            console.warn('[NW] rehydrate skip:', e);
                        }
                    }
                    break;
                }

                case 'userMessage': {
                    if (!this.client) {
                    this._postAuthState(false);
                        this._postToWebview({ type: 'needs_login', message: 'Login to start using Noteweave.' });
                        this._postToWebview({ type: 'chat_done' });
                        break;
                    }

                    // Read @-mentioned files for any path
                    let messageWithFiles = msg.text;
                    const files: string[] = msg.context_files ?? [];
                    if (files.length > 0) {
                        const wp = vscode.workspace.workspaceFolders?.[0]?.uri.fsPath ?? '';
                        const parts: string[] = [];
                        for (const rel of files.slice(0, 6)) {
                            try {
                                const uri = vscode.Uri.file(path.join(wp, rel));
                                const bytes = await vscode.workspace.fs.readFile(uri);
                                const content = Buffer.from(bytes).toString('utf-8').slice(0, 4000);
                                parts.push(`### ${rel}\n\`\`\`\n${content}\n\`\`\``);
                            } catch { /* skip */ }
                        }
                        if (parts.length > 0) {
                            messageWithFiles = `Attached files:\n\n${parts.join('\n\n')}\n\n---\n\n${msg.text}`;
                        }
                    }

                    const agent = msg.target_agent ?? 'auto';
                    const interject = !!msg.interject;
                    const modelOverrides = (msg.model_overrides && typeof msg.model_overrides === 'object')
                        ? msg.model_overrides as Record<string, string>
                        : undefined;

                    track(this.context, 'pipeline_started', { agent, interject });

                    // Always send via runPipeline — server checks Redis for pipeline state
                    // and routes correctly (new job vs user answer to running agent)
                    if (agent !== 'auto') {
                        // Specific agent selected → direct call (skip orchestrator)
                        await this.client?.runPipeline(`[DIRECT:${agent}] ${messageWithFiles}`, { interject, modelOverrides });
                    } else {
                        // auto mode → server decides: new job or route to running pipeline
                        await this.client?.runPipeline(messageWithFiles, { interject, modelOverrides });
                    }
                    break;
                }

                case 'list_files_request': {
                    const exclude = '{**/node_modules/**,**/.git/**,**/dist/**,**/__pycache__/**,**/*.pyc}';
                    const [workspaceUris, noteweaveUris] = await Promise.all([
                        vscode.workspace.findFiles('**/*', exclude, 400),
                        // Hidden workspace artifacts like `.noteweave/...` do not
                        // reliably show up in the broad glob above, but the webview
                        // still needs them in its existence index to make file pills clickable.
                        vscode.workspace.findFiles('.noteweave/**', exclude, 400),
                    ]);
                    const files = Array.from(new Set([
                        ...workspaceUris.map(u => vscode.workspace.asRelativePath(u)),
                        ...noteweaveUris.map(u => vscode.workspace.asRelativePath(u)),
                    ])).sort();
                    this._postToWebview({ type: 'files_list', files });
                    break;
                }

                case 'list_chats_request': {
                    // Read the lightweight metadata index (`.noteweave/chats/_index.json`)
                    // instead of scanning every chat file. The index holds title +
                    // timestamps + first-user preview per session — enough to render
                    // the History panel — and is updated on each chat flush. The full
                    // transcript is loaded lazily in `resume_session` only when the
                    // user actually picks one. Result: panel renders in <50ms even
                    // with 500+ chats, including multi-MB ones.
                    try {
                        type Chat = {
                            session_id: string;
                            title: string;
                            created_at: string;
                            updated_at: string;
                            messages: Array<{ role?: string; type?: string; [k: string]: any }>;
                            // First-user preview text. Pre-computed and cached in
                            // the index so we don't have to crack the chat file
                            // open just to render the list.
                            preview?: string;
                        };

                        let index = await this._loadChatIndex();
                        if (!index) {
                            // First run after upgrade — walk the chats dir once to
                            // build the index. Capped scan; bigger collections fill
                            // in lazily on subsequent flushes.
                            index = await this._rebuildChatIndex();
                        }

                        const chats: Chat[] = Object.entries(index || {}).map(([sid, meta]: [string, any]) => ({
                            session_id: sid,
                            title: String(meta?.title || ''),
                            created_at: String(meta?.created_at || ''),
                            updated_at: String(meta?.updated_at || ''),
                            // Empty messages array — the webview shows the row using
                            // title/preview. Real messages are loaded by resume_session.
                            messages: [],
                            preview: String(meta?.preview || ''),
                        }));

                        // Overlay / extend with in-memory state (the just-active
                        // session that hasn't been flushed yet wins over its
                        // index entry).
                        for (const [sid, inMem] of this._chatLog.entries()) {
                            if (!inMem.messages.length) { continue; }
                            let preview = '';
                            for (const m of inMem.messages as any[]) {
                                if (m && m.type === 'user' && typeof m.text === 'string' && m.text.trim()) {
                                    preview = m.text.trim().slice(0, 120);
                                    break;
                                }
                            }
                            const idx = chats.findIndex(c => c.session_id === sid);
                            const entry: Chat = {
                                session_id: sid,
                                title: inMem.title,
                                created_at: inMem.createdAt,
                                updated_at: inMem.updatedAt,
                                messages: inMem.messages as any,
                                preview,
                            };
                            if (idx >= 0) { chats[idx] = entry; } else { chats.push(entry); }
                        }

                        // Sort newest-first using a fallback ladder:
                        // updated_at → created_at → ms embedded in session id (ext_<ms>) → 0.
                        // Falling back to Date.now() would make stale chats float to the top.
                        const sortKey = (c: Chat): number => {
                            const u = Date.parse(c.updated_at);
                            if (!Number.isNaN(u)) { return u; }
                            const cr = Date.parse(c.created_at);
                            if (!Number.isNaN(cr)) { return cr; }
                            const m = /^ext_(\d+)$/.exec(c.session_id);
                            return m ? Number(m[1]) : 0;
                        };
                        chats.sort((a, b) => sortKey(b) - sortKey(a));
                        this._postToWebview({ type: 'chats_list', chats });
                    } catch (e) {
                        console.error('[NW] list_chats_request failed:', e);
                        this._postToWebview({ type: 'chats_list', chats: [] });
                    }
                    break;
                }

                case 'approve':
                    this.client?.sendApproval('approve');
                    break;

                case 'cycle':
                    this.client?.sendApproval('cycle');
                    break;

                case 'agent_mode':
                    // User toggled ask / auto / plan in the sidebar UI.
                    this.client?.sendModeChange(msg.mode);
                    break;

                case 'tool_approval':
                    // User approved or denied a tool call in ask mode.
                    this.client?.sendToolApproval({
                        approved: Boolean(msg.approved),
                        tool: msg.tool || '',
                        remember: Boolean(msg.remember),
                        reason: msg.reason || '',
                    });
                    break;

                case 'stop_pipeline':
                    this.client?.sendStop();
                    // Kill stuck terminal so next run gets a fresh one
                    if (this._terminal) {
                        this._terminal.dispose();
                        this._terminal = undefined;
                    }
                    break;

                case 'new_session':
                    await this._resetSession();
                    break;

                case 'chat_event': {
                    // Webview reports a newly-rendered event; append a
                    // *filtered* version to the per-session transcript. The
                    // disk file only stores user / agent / tool_call entries,
                    // since tool_results bloat the file and the LLM doesn't
                    // need them on resume — the args + a 200-char preview is
                    // enough context. Live in-memory event stream (used by
                    // the webview during the session) is unaffected by this
                    // filter; this only shapes what gets persisted.
                    const sid = this._sessionId;
                    if (!sid || !msg.event) { break; }
                    const entry = this._chatLog.get(sid) || this._newChatEntry();
                    const filtered = this._filterEventForPersistence(msg.event, entry.messages);
                    if (filtered) {
                        entry.messages.push(filtered);
                    }
                    entry.updatedAt = new Date().toISOString();
                    this._chatLog.set(sid, entry);
                    this._scheduleChatLogFlush(sid);
                    break;
                }

                case 'chat_title_set': {
                    // Backend generated a title (or the user switched chats
                    // into an existing one). Update the stored title and
                    // flush so the title lands on disk fast.
                    const sid = this._sessionId;
                    if (!sid || !msg.title) { break; }
                    const entry = this._chatLog.get(sid) || this._newChatEntry();
                    entry.title = String(msg.title);
                    entry.updatedAt = new Date().toISOString();
                    this._chatLog.set(sid, entry);
                    this._scheduleChatLogFlush(sid, /* eager */ true);
                    // Mirror onto the container's tab/view title (editor
                    // panel only — sidebar passes no callback).
                    try { this._onTitleChange?.(String(msg.title)); } catch { /* noop */ }
                    break;
                }

                case 'load_chat_request': {
                    // Webview clicked a row in History — load the full transcript
                    // from disk (or in-memory if it's the active session) and
                    // post it back. For huge files we tail-truncate to the last
                    // 100 messages so the webview doesn't choke replaying a 29 MB
                    // blob.
                    const sid = String(msg.session_id || '');
                    if (!sid) {
                        this._postToWebview({ type: 'chat_loaded', session_id: '', messages: [], truncated: false });
                        break;
                    }
                    try {
                        // Prefer in-memory state if this is the live session.
                        const inMem = this._chatLog.get(sid);
                        let title = '';
                        let createdAt = '';
                        let updatedAt = '';
                        let messages: any[] = [];
                        let truncated = false;

                        if (inMem && inMem.messages.length > 0) {
                            title = inMem.title;
                            createdAt = inMem.createdAt;
                            updatedAt = inMem.updatedAt;
                            messages = inMem.messages as any[];
                        } else {
                            const wp = vscode.workspace.workspaceFolders?.[0]?.uri;
                            if (wp) {
                                const fileUri = vscode.Uri.joinPath(wp, '.noteweave', 'chats', `${sid}.json`);
                                const bytes = await vscode.workspace.fs.readFile(fileUri);
                                const parsed = JSON.parse(Buffer.from(bytes).toString('utf-8'));
                                title = String(parsed.title || '');
                                createdAt = String(parsed.created_at || '');
                                updatedAt = String(parsed.updated_at || '');
                                const raw = Array.isArray(parsed.messages) ? parsed.messages : [];
                                // Migrate-in-memory; only persist the rewrite if the
                                // file is small enough that it's worth the I/O.
                                const { migrated, dirty } = this._migrateMessages(raw);
                                messages = migrated;
                                const MAX_MIGRATE_FILE_BYTES = 512 * 1024;
                                if (dirty && bytes.length <= MAX_MIGRATE_FILE_BYTES) {
                                    try {
                                        const newPayload = { ...parsed, messages: migrated };
                                        const out = Buffer.from(JSON.stringify(newPayload, null, 2), 'utf-8');
                                        await vscode.workspace.fs.writeFile(fileUri, out);
                                    } catch { /* not fatal */ }
                                }
                            }
                        }

                        // Tail-truncate huge sessions so the webview can replay
                        // them without freezing. 100 messages handles a long
                        // research session; the cutoff is generous.
                        const TAIL_LIMIT = 100;
                        if (messages.length > TAIL_LIMIT) {
                            messages = messages.slice(-TAIL_LIMIT);
                            truncated = true;
                        }

                        this._postToWebview({
                            type: 'chat_loaded',
                            session_id: sid,
                            title,
                            created_at: createdAt,
                            updated_at: updatedAt,
                            messages,
                            truncated,
                        });
                        // Mirror loaded chat's title onto the container's tab.
                        if (title) { try { this._onTitleChange?.(title); } catch { /* noop */ } }
                    } catch (e) {
                        console.error('[NW] load_chat_request failed:', e);
                        this._postToWebview({ type: 'chat_loaded', session_id: sid, messages: [], truncated: false });
                    }
                    break;
                }

                // User answers an ask_user question from an agent
                case 'user_answer':
                    this.client?.sendUserAnswer(msg.text);
                    break;

                case 'login': {
                    const token = await this._loginFlow();
                    if (token) {
                        // Destroy old client — new login may be a different user/token.
                        // _initClient will create a fresh client with the new token.
                        this.client?.disconnect();
                        this.client = undefined;
                        this._sessionId = `ext_${Date.now()}`;
                        await this._persistSessionId(this._sessionId);
                        // Re-verify to get user name for the welcome screen. Cheap
                        // (one HTTP call) and _initClient will verify again anyway.
                        let userName: string | null = null;
                        try {
                            const config = vscode.workspace.getConfiguration('noteweave');
                            const serverUrl: string = config.get('serverUrl', 'https://api.noteweave.io');
                            const httpUrl = serverUrl.replace('ws://', 'http://').replace('wss://', 'https://');
                            const info = await this._verifyToken(httpUrl, token);
                            if (info?.valid) { userName = info.name || null; }
                        } catch { /* fall through — name is best-effort */ }
                        this._postAuthState(true, userName);
                        this._postToWebview({ type: 'login_success', userName });
                        await this._initClient();
                    }
                    break;
                }

                case 'logout': {
                  track(this.context, 'logout');
                  clearIdentity();
                  await this._logout();
                  this._postAuthState(false);
                  this._postToWebview({ type: 'logout_success' });
                    this._postToWebview({ type: 'needs_login', message: 'Login to start using Noteweave.' });
                  break;
                }

                case 'load_keys': {
                  const saved = await this._getSavedApiKeys();
                  this._postToWebview({ type: 'keys_loaded', ...saved });
                  break;
                }

                case 'load_agent_models': {
                  // Agent-model overrides persist across webview instances and
                  // across editor-tab opens. globalState is the right scope
                  // (extension-wide, survives reloads). Per-webview state via
                  // vscode.getState() resets when a new chat tab opens.
                  const stored = this.context.globalState.get<Record<string, string>>('noteweave.agentModels') || {};
                  this._postToWebview({ type: 'agent_models_loaded', overrides: stored });
                  break;
                }

                case 'save_agent_models': {
                  const overrides = (msg.overrides && typeof msg.overrides === 'object') ? msg.overrides : {};
                  await this.context.globalState.update('noteweave.agentModels', overrides);
                  this._postToWebview({ type: 'agent_models_saved' });
                  break;
                }

                case 'save_keys': {
                  // BYOK is per-provider. Require at least one non-empty key
                  // when switching off platform mode; the backend tolerates
                  // missing providers (only the LLM call sites that hit a
                  // provider without a key will surface a clean error).
                  if (
                    !msg.use_platform_keys
                    && !msg.anthropic_api_key
                    && !msg.openai_api_key
                    && !msg.s2_api_key
                  ) {
                    this._postToWebview({ type: 'keys_error', message: 'Enter at least one API key, or keep platform keys enabled.' });
                    break;
                  }
                  try {
                    await this._saveApiKeys({
                      use_platform_keys: Boolean(msg.use_platform_keys),
                      anthropic_api_key: msg.anthropic_api_key,
                      openai_api_key: msg.openai_api_key,
                      s2_api_key: msg.s2_api_key,
                    });
                    this._postToWebview({ type: 'keys_saved' });
                  } catch (e) {
                    // _saveApiKeys already posted a keys_error to the webview
                    // on backend failure; just don't emit keys_saved on top.
                    console.warn('[BYOK] save_keys failed:', e);
                  }
                  break;
                }

                case 'voice_start':
                    await this._startVoiceRecording();
                    break;

                case 'voice_stop':
                    await this._stopVoiceRecording();
                    break;

                case 'open_lab':
                    PixelLabPanel.show(this.context.extensionPath);
                    break;

                case 'open_chat_tab':
                    vscode.commands.executeCommand('noteweave.openChat');
                    break;

                case 'open_feedback':
                    // Opens the Noteweave contact page in the user's browser.
                    // _safeOpenExternal falls back to clipboard if
                    // xdg-open is misconfigured (Linux) or the openExternal
                    // call returns false.
                    await this._safeOpenExternal('https://noteweave.io/contact-us');
                    break;

                case 'open_folder':
                    // Triggered by the inline "Open Folder…" button shown when
                    // Noteweave starts without a workspace. Use the built-in
                    // command so the user gets the native picker.
                    await vscode.commands.executeCommand('vscode.openFolder');
                    break;

                case 'request_compact':
                    // User clicked the context-meter ring → ask the backend
                    // to summarize older turns now (don't wait for the 75%
                    // threshold). Forwarded over WS as a typed message.
                    if (this.client) {
                        this.client.sendCompactRequest();
                    }
                    break;

                case 'open_file': {
                  const rawPath = typeof msg.path === 'string' ? msg.path : '';
                  if (!rawPath) {
                    break;
                  }

                  const workspacePath = vscode.workspace.workspaceFolders?.[0]?.uri.fsPath;
                  const resolvedPath = path.isAbsolute(rawPath)
                    ? rawPath
                    : workspacePath
                      ? path.join(workspacePath, rawPath)
                      : rawPath;

                  try {
                    await vscode.workspace.fs.stat(vscode.Uri.file(resolvedPath));
                  } catch {
                    vscode.window.showWarningMessage(`Could not find file: ${rawPath}`);
                    break;
                  }

                  const uri = vscode.Uri.file(resolvedPath);
                  // `preview: true` makes VS Code reuse the same preview
                  // tab on subsequent opens (italic title) — without it,
                  // every CTA click stacks a new permanent tab. A turn
                  // that writes papers_found.md → analysis.md →
                  // instructions.md previously left 3 tabs behind; now
                  // it's one tab showing the latest opened file.
                  if (/\.pdf$/i.test(rawPath)) {
                    await vscode.commands.executeCommand('vscode.open', uri, { preview: true, preserveFocus: false });
                    break;
                  }

                  const document = await vscode.workspace.openTextDocument(uri);
                  const editor = await vscode.window.showTextDocument(document, { preview: true, preserveFocus: false });
                  const maxLine = Math.max(0, document.lineCount - 1);
                  const startLine = Math.min(maxLine, Math.max(0, Number(msg.lineStart ?? 1) - 1));
                  const endLine = Math.min(maxLine, Math.max(startLine, Number(msg.lineEnd ?? msg.lineStart ?? 1) - 1));
                  const range = new vscode.Range(startLine, 0, endLine, document.lineAt(endLine).text.length);
                  editor.selection = new vscode.Selection(startLine, 0, startLine, 0);
                  editor.revealRange(range, vscode.TextEditorRevealType.InCenterIfOutsideViewport);
                  break;
                }

                case 'open_in_claude_code': {
                    const rawPath = typeof msg.path === 'string' ? msg.path : '';
                    if (!rawPath) break;
                    const workspacePath = vscode.workspace.workspaceFolders?.[0]?.uri.fsPath;
                    const resolvedPath = path.isAbsolute(rawPath)
                        ? rawPath
                        : workspacePath
                            ? path.join(workspacePath, rawPath)
                            : rawPath;
                    track(this.context, 'open_in_claude_code_clicked', { path: rawPath });
                    await openInClaudeCode(resolvedPath);
                    break;
                }
            }
        });
    }

    // ── Voice: record WAV via arecord/ffmpeg, POST to /transcribe ────────────
    //
    // Uses Sarvam's batch STT (see backend/routes/transcribe.py). No live
    // partials; flow is record → upload → poll → text. The batch endpoint has
    // no 30s cap, so long recordings are fine (typical end-to-end latency is
    // 5-15s).

    private _voiceProc: import('child_process').ChildProcess | null = null;
    private _voiceTmpPath: string = '';

    private async _startVoiceRecording(): Promise<void> {
        const os = require('os');
        const nodePath = require('path');
        const cp = require('child_process');

        if (this._voiceProc) {
            console.log('[Voice] already recording, ignoring start');
            return;
        }

        this._voiceTmpPath = nodePath.join(os.tmpdir(), `nw_voice_${Date.now()}.wav`);
        console.log('[Voice] Recording WAV to:', this._voiceTmpPath);

        try {
            // arecord: 16kHz mono WAV.
            this._voiceProc = cp.spawn('arecord', [
                '-f', 'S16_LE', '-r', '16000', '-c', '1', '-t', 'wav', '-q', this._voiceTmpPath,
            ]);
            this._voiceProc!.stderr?.on('data', (d: Buffer) => {
                const s = d.toString();
                if (/error|failed|cannot/i.test(s)) {
                    console.log('[Voice] arecord stderr:', s.trim());
                }
            });
            this._voiceProc!.on('error', (err: Error) => {
                console.log('[Voice] arecord error:', err.message, '— trying ffmpeg');
                this._voiceProc = cp.spawn('ffmpeg', [
                    '-loglevel', 'error', '-y', '-f', 'pulse', '-i', 'default',
                    '-ar', '16000', '-ac', '1', this._voiceTmpPath,
                ]);
                this._voiceProc!.stderr?.on('data', (d: Buffer) => console.log('[Voice] ffmpeg stderr:', d.toString().trim()));
                this._voiceProc!.on('error', (e: Error) => {
                    this._postToWebview({ type: 'voice_error', message: `No audio recorder: ${e.message}` });
                });
            });
            console.log('[Voice] recorder PID:', this._voiceProc!.pid);
        } catch (e) {
            this._postToWebview({ type: 'voice_error', message: 'No audio recorder found' });
        }
    }

    private async _stopVoiceRecording(): Promise<void> {
        const fs = require('fs');
        console.log('[Voice] stop requested');

        if (!this._voiceProc) {
            this._postToWebview({ type: 'voice_error', message: 'Recording not active' });
            return;
        }

        // SIGTERM is gentler than SIGINT — lets arecord flush the WAV header.
        try { this._voiceProc.kill('SIGTERM'); } catch {}
        await new Promise<void>(resolve => {
            this._voiceProc!.on('exit', () => resolve());
            setTimeout(resolve, 1500);
        });
        this._voiceProc = null;

        // Give the OS a moment to flush the file to disk.
        await new Promise(r => setTimeout(r, 300));

        const tmpPath = this._voiceTmpPath;
        this._voiceTmpPath = '';
        if (!tmpPath || !fs.existsSync(tmpPath)) {
            this._postToWebview({ type: 'voice_error', message: 'Recording failed' });
            return;
        }
        const stat = fs.statSync(tmpPath);
        if (stat.size < 5000) {
            try { fs.unlinkSync(tmpPath); } catch {}
            this._postToWebview({ type: 'voice_error', message: 'Recording too short' });
            return;
        }

        // Quick peak/RMS scan so we can tell if arecord captured silence.
        // WAV layout: 44-byte header, then s16le samples.
        try {
            const buf: Buffer = fs.readFileSync(tmpPath);
            const samples = buf.length >= 44 ? (buf.length - 44) / 2 : 0;
            let peak = 0;
            let sumSq = 0;
            for (let i = 44; i + 1 < buf.length; i += 2) {
                const s = buf.readInt16LE(i);
                const a = Math.abs(s);
                if (a > peak) peak = a;
                sumSq += s * s;
            }
            const rms = samples > 0 ? Math.sqrt(sumSq / samples) : 0;
            console.log(`[Voice] wav bytes=${buf.length} samples=${samples} peak=${peak}/32767 rms=${rms.toFixed(0)}`);
            // If the whole recording is essentially silence (peak < 400 ≈ -38dBFS,
            // rms < 60), the mic is either muted or pointed at nothing.
            if (peak < 400 && rms < 60) {
                try { fs.unlinkSync(tmpPath); } catch {}
                this._postToWebview({
                    type: 'voice_error',
                    message: 'Mic captured silence — check your microphone / input volume.',
                });
                return;
            }
        } catch (e) {
            console.log('[Voice] peak scan failed (non-fatal):', e);
        }

        // Signal the webview we've started uploading + waiting for Sarvam.
        this._postToWebview({ type: 'voice_uploading' });

        // Upload to backend /transcribe. The endpoint is Sarvam-batch-backed,
        // so the response can take 5-15s (or more for long audio).
        try {
            const config = vscode.workspace.getConfiguration('noteweave');
            const serverUrl = (config.get<string>('serverUrl', 'https://api.noteweave.io') || 'https://api.noteweave.io')
                .replace('ws://', 'http://').replace('wss://', 'https://');
            const token = await this._getToken();

            const fileBuffer: Buffer = fs.readFileSync(tmpPath);
            const blob = new Blob([fileBuffer], { type: 'audio/wav' });
            const formData = new FormData();
            formData.set('file', blob, 'recording.wav');

            console.log(`[Voice] POST ${serverUrl}/transcribe  bytes=${fileBuffer.length}`);
            const resp = await fetch(`${serverUrl}/transcribe`, {
                method: 'POST',
                headers: { 'Authorization': `Bearer ${token}` },
                body: formData,
            });
            console.log('[Voice] status:', resp.status);

            let transcribed = false;
            if (resp.ok) {
                const data = await resp.json() as { text?: string; language?: string; error?: string };
                if (data.text) {
                    transcribed = true;
                    this._postToWebview({ type: 'voice_result', text: data.text });
                } else {
                    this._postToWebview({ type: 'voice_error', message: data.error || 'No speech detected' });
                }
            } else {
                const body = await resp.text();
                console.log('[Voice] error body:', body.slice(0, 200));
                this._postToWebview({ type: 'voice_error', message: `Transcription failed: ${resp.status}` });
            }

            // On success, clean up. On failure, keep the WAV so the user can
            // inspect what the mic actually captured (path is logged above).
            if (transcribed) {
                try { fs.unlinkSync(tmpPath); } catch {}
            } else {
                console.log(`[Voice] kept recording for inspection: ${tmpPath}`);
            }
        } catch (err: any) {
            this._postToWebview({ type: 'voice_error', message: err.message || 'Transcription failed' });
            console.log(`[Voice] kept recording for inspection: ${tmpPath}`);
        }
    }

    // ── Auth ─────────────────────────────────────────────────────────────────

    // Cached secret-store health, set on first read/write. One of:
    //   "ok"        — store + readback worked
    //   "fallback"  — globalState fallback (token won't survive `Reset State`
    //                 but does survive a normal reload). Typical on headless
    //                 Linux without libsecret/gnome-keyring.
    //   "unknown"   — not yet probed
    private _secretStoreState: 'ok' | 'fallback' | 'unknown' = 'unknown';

    private get _extensionVersion(): string {
        try {
            return this.context.extension?.packageJSON?.version || '';
        } catch {
            return '';
        }
    }

    /**
     * Read the auth token from SecretStorage with a globalState fallback.
     * Linux installs without a keyring backend (libsecret/gnome-keyring) can
     * silently no-op `secrets.store`, so we fall back to globalState. Returns
     * '' if neither has a token.
     */
    private async _getToken(): Promise<string> {
        try {
            const t = await this.context.secrets.get(SECRET_TOKEN);
            if (t) {
                this._secretStoreState = 'ok';
                return t;
            }
        } catch (e) {
            console.warn('[NW] secrets.get failed, trying globalState fallback', e);
        }
        const fallback = this.context.globalState.get<string>(SECRET_TOKEN_FALLBACK) || '';
        if (fallback) {
            this._secretStoreState = 'fallback';
        }
        return fallback;
    }

    /**
     * Store the token in SecretStorage; verify it round-trips. If either fails
     * (common on Linux without a keyring), fall back to globalState and warn
     * the user with an actionable hint. Returns true if the token was saved
     * somewhere (encrypted or fallback).
     */
    private async _safeStoreToken(token: string): Promise<boolean> {
        try {
            await this.context.secrets.store(SECRET_TOKEN, token);
            const readBack = await this.context.secrets.get(SECRET_TOKEN);
            if (readBack === token) {
                this._secretStoreState = 'ok';
                // Clear any prior fallback so we don't have two copies.
                await this.context.globalState.update(SECRET_TOKEN_FALLBACK, undefined);
                return true;
            }
            console.warn('[NW] secrets.store did not round-trip — falling back to globalState');
        } catch (e) {
            console.warn('[NW] secrets.store threw — falling back to globalState', e);
        }
        // SecretStorage unavailable. Use globalState (per-machine, plaintext).
        try {
            await this.context.globalState.update(SECRET_TOKEN_FALLBACK, token);
            this._secretStoreState = 'fallback';
            const hint = process.platform === 'linux'
                ? 'Your token is saved locally but not encrypted (no keyring detected). For encrypted storage, install `gnome-keyring` or `libsecret`, or run VS Code with `--password-store=basic`.'
                : 'Your token is saved locally but not encrypted (your OS keyring is unavailable).';
            vscode.window.showWarningMessage(hint);
            return true;
        } catch (e) {
            console.error('[NW] both secrets.store and globalState.update failed', e);
            vscode.window.showErrorMessage('Could not save your Noteweave token. You will be asked to paste it again next time.');
            return false;
        }
    }

    /** Delete from BOTH SecretStorage and the globalState fallback. */
    private async _safeDeleteToken(): Promise<void> {
        try { await this.context.secrets.delete(SECRET_TOKEN); } catch (e) { console.warn('[NW] secrets.delete failed', e); }
        try { await this.context.globalState.update(SECRET_TOKEN_FALLBACK, undefined); } catch (e) { console.warn('[NW] globalState.update(undefined) failed', e); }
    }

    /**
     * Open a URL in the user's default browser, with a clipboard fallback.
     * `vscode.env.openExternal` shells out to `xdg-open` on Linux — if that's
     * misconfigured (no default browser association, headless session, snap
     * sandboxing) the call rejects or silently does nothing. We catch both,
     * copy the URL to the clipboard, and show an actionable message.
     */
    private async _safeOpenExternal(url: string): Promise<void> {
        try {
            const ok = await vscode.env.openExternal(vscode.Uri.parse(url));
            if (ok) { return; }
            console.warn('[NW] openExternal returned false for', url);
        } catch (e) {
            console.warn('[NW] openExternal threw for', url, e);
        }
        // Fallback: clipboard + notification.
        try { await vscode.env.clipboard.writeText(url); } catch { /* noop */ }
        vscode.window.showWarningMessage(
            `Couldn't open your browser automatically. The URL has been copied to your clipboard — paste it into your browser:\n${url}`,
        );
    }

    private async _verifyToken(serverUrl: string, token: string): Promise<any | null> {
        try {
            const resp = await fetch(`${serverUrl}/auth/verify-token`, {
                method: 'POST',
                headers: {
                    'Authorization': `Bearer ${token}`,
                    ...buildPlatformHeaders(this._extensionVersion, this._secretStoreState),
                },
            });
            if (resp.ok) {
                return await resp.json();
            }
            return null;
        } catch {
            return null;
        }
    }

    private async _loginFlow(): Promise<string | null> {
        const config = vscode.workspace.getConfiguration('noteweave');
        const serverUrl: string = config.get('serverUrl', 'https://api.noteweave.io')
            .replace('ws://', 'http://').replace('wss://', 'https://');
        const dashboardUrl: string = config.get('dashboardUrl', 'https://apps.noteweave.io');

        // Show options: open tokens page directly, or paste an existing token
        const choice = await vscode.window.showQuickPick(
            [
                { label: '$(globe) Open Tokens page on Noteweave', description: 'Sign in (if needed), then generate a token on the dashboard' },
                { label: '$(key) Paste Extension Token', description: 'Already have a token? Paste it here' },
            ],
            { placeHolder: 'Connect to Noteweave' },
        );
        if (!choice) { return null; }

        if (choice.label.includes('Open Tokens page')) {
            // Deep-link to the tokens page. If the user isn't signed in, the
            // dashboard will send them through auth and return them here. This
            // saves the "dashboard → overview → find tokens menu" hop.
            // _safeOpenExternal falls back to clipboard on Linux if xdg-open
            // can't find a default browser — without this fallback the user
            // saw a silent no-op and got stuck.
            await this._safeOpenExternal(`${dashboardUrl}/dashboard/tokens`);
            vscode.window.showInformationMessage(
                'Generate an extension token on the Noteweave tokens page, then paste it here.',
            );
            return this._promptForToken(serverUrl);
        }

        return this._promptForToken(serverUrl);
    }

    private async _promptForToken(serverUrl: string): Promise<string | null> {
        const token = await vscode.window.showInputBox({
            prompt: 'Paste your extension token from the Noteweave dashboard',
            placeHolder: 'nw_ext_...',
            password: true,
            ignoreFocusOut: true,
        });
        if (!token) { return null; }

        if (!token.startsWith('nw_ext_')) {
            vscode.window.showErrorMessage('Invalid token — must start with nw_ext_');
            return null;
        }

        const info = await this._verifyToken(serverUrl, token);
        if (info?.valid) {
            const stored = await this._safeStoreToken(token);
            if (!stored) {
                // Even the in-memory globalState write failed — extreme corner
                // case. Bail out so the user isn't told "Connected" when
                // they'll be re-prompted on every reload.
                return null;
            }
            vscode.window.showInformationMessage(`Connected as ${info.email} (${info.plan} plan)`);
            identify(this.context, { id: info.user_id, email: info.email, plan: info.plan, name: info.name });
            track(this.context, 'login_success', { plan: info.plan });
            return token;
        } else {
            vscode.window.showErrorMessage('Token is invalid or expired. Generate a new one from the dashboard.');
            return null;
        }
    }

    // ── Client init ──────────────────────────────────────────────────────────

    private async _initClient(): Promise<void> {
        const workspaceFolders = vscode.workspace.workspaceFolders;
        if (!workspaceFolders?.length) {
            this._postToWebview({
                type: 'error',
                message: 'No workspace is open. Please open a folder so Noteweave can save your research, analyses, and instructions there.',
                kind: 'no_workspace',
            });
            return;
        }

        let token = await this._getToken();
        if (!token) {
          this._postAuthState(false);
            this._postToWebview({ type: 'needs_login' });
            return;
        }

        const config = vscode.workspace.getConfiguration('noteweave');
        const serverUrl: string = config.get('serverUrl', 'https://api.noteweave.io');

        // Verify token is still valid
        const httpCheck = serverUrl.replace('ws://', 'http://').replace('wss://', 'https://');
        const info = await this._verifyToken(httpCheck, token);
        if (!info?.valid) {
            await this._safeDeleteToken();
            clearIdentity();
          this._postAuthState(false);
            this._postToWebview({ type: 'needs_login' });
            vscode.window.showWarningMessage('Session expired. Please log in again.');
            return;
        }
        identify(this.context, { id: info.user_id, email: info.email, plan: info.plan, name: info.name });
        this._postAuthState(true, info.name);
        // Convert to HTTP for REST calls
        const httpUrl = serverUrl.replace('ws://', 'http://').replace('wss://', 'https://');
        const workspacePath = workspaceFolders[0].uri.fsPath;

        // Reuse existing client — ensure WebSocket is connected
        if (this.client) {
            if (this.client.isConnected) {
                this._postToWebview({ type: 'ws_status', state: 'connected' });
            } else {
                this._postToWebview({ type: 'ws_status', state: 'reconnecting' });
            }
            return;
        }

        // First time setup — create client with new or restored session ID
        this._sessionId = this._sessionId || `ext_${Date.now()}`;
        await this._persistSessionId(this._sessionId);
        this.client = new AgentClient(
          async (msg) => {
            if ((msg as any).type === 'session_snapshot' && (msg as any).session_id) {
              this._sessionId = (msg as any).session_id;
              await this._persistSessionId(this._sessionId);
              if (this._sessionId) {
                this.client?.updateSessionId(this._sessionId);
              }
            }
            // Token expired — clear stored token and show login
            if ((msg as any).type === 'auth_expired') {
              await this._safeDeleteToken();
              this._postToWebview({ type: 'needs_login' });
              vscode.window.showWarningMessage('Session expired. Please generate a new token and log in again.');
              return;
            }
            // Pipeline telemetry
            if ((msg as any).type === 'done') {
              track(this.context, 'pipeline_completed');
            } else if ((msg as any).type === 'error') {
              track(this.context, 'pipeline_errored', { message: String((msg as any).message || '').slice(0, 200) });
            }
            // BYOK key errors surface as a native popup with a "Open Settings"
            // shortcut so the user can re-enter the bad key without hunting
            // through the webview settings tree. The same event is forwarded
            // to the webview below (so the settings panel can also show an
            // inline indicator next to the offending provider).
            if ((msg as any).type === 'byok_invalid_key' || (msg as any).type === 'byok_missing_key') {
              const provider = String((msg as any).provider || 'API');
              const isMissing = (msg as any).type === 'byok_missing_key';
              const action = isMissing ? 'Add key' : 'Update key';
              const text = isMissing
                ? `Bring-Your-Own-Key is on but no ${provider} key is configured.`
                : `Your ${provider} key was rejected by the provider.`;
              vscode.window.showWarningMessage(text, action, 'Use platform keys').then(async (choice) => {
                if (choice === action) {
                  this._postToWebview({ type: 'open_settings', focus: `${provider}_key` });
                } else if (choice === 'Use platform keys') {
                  try {
                    await this._saveApiKeys({ use_platform_keys: true });
                    vscode.window.showInformationMessage('Switched to platform keys. Try your request again.');
                  } catch { /* error already surfaced */ }
                }
              });
            }
            // Mirror to the Pixel Lab panel (no-op when the panel is closed).
            try { PixelLabPanel.onAgentEvent(msg as any); } catch { /* never break the chat path */ }
            this._postToWebview(msg);
          },
            workspacePath,
            httpUrl,
            token,
            (command, cwd) => this._runInTerminal(command, cwd, workspacePath),
            this._sessionId,  // pass session ID for reconnect
          this._instanceId,
        );

        // Health check via HTTP (same as CLI)
        const status = await this.client.health();
        if (status === 'unreachable') {
            this._postToWebview({ type: 'error', message: 'Server not reachable. Start the backend.' });
            return;
        }

        // Connect WS eagerly — keep it alive for the entire chat thread.
        // The ReconnectingWSClient handles all drops/reconnects automatically.
        await this.client.connectWs();
        this._postToWebview({ type: 'ws_status', state: 'connected' });
    }

    // ── Terminal execution ─────────────────────────────────────────────────

    /** Return the user's saved OpenAI key, or empty string if platform keys are in use. */
    private async _getSavedOpenAIKey(): Promise<string> {
        const raw = await this.context.secrets.get(API_KEYS_SECRET);
        if (!raw) {
            return '';
        }
        try {
            const parsed = JSON.parse(raw) as { openai_api_key?: string; use_platform_keys?: boolean };
            if (parsed.use_platform_keys) {
                return '';
            }
            return parsed.openai_api_key ?? '';
        } catch {
            return '';
        }
    }

    private async _runInTerminal(
        command: string,
        cwd: string,
        workspacePath: string,
    ): Promise<{ stdout: string; stderr: string; exit_code: number }> {
        // Create or reuse terminal with Noteweave branding
        if (!this._terminal || this._terminal.exitStatus !== undefined) {
            this._terminal = vscode.window.createTerminal({
                name: 'Noteweave Agent',
                cwd: workspacePath,
                shellPath: '/bin/bash',
                iconPath: new vscode.ThemeIcon('beaker'),
                message: '── Noteweave Agent Terminal ── Commands run here are controlled by the AI agent.',
            });
            this._terminal.sendText('export PS1="\\[\\e[36m\\]Noteweave\\[\\e[0m\\] $ "');
            this._terminal.sendText(`cd "${workspacePath}"`);
        }
        this._terminal.show(false); // Show terminal panel but don't steal focus

        // Run in terminal — capture output via temp file while showing clean output
        const tmpFile = `/tmp/nw_cmd_${Date.now()}.out`;
        const scriptFile = `/tmp/nw_script_${Date.now()}.sh`;
        const effectiveCwd = cwd || workspacePath;
        const headerText = command.replace(/"/g, '\\"').replace(/\n/g, ' ').slice(0, 120);

        // For multi-line commands (heredocs etc.), write to a script file to avoid shell parsing issues
        const isMultiLine = command.includes('\n');
        const fs = await import('fs');

        if (isMultiLine) {
            fs.writeFileSync(scriptFile, `#!/bin/bash\ncd "${effectiveCwd}"\n${command}\n`, { mode: 0o755 });
            const wrappedCmd = `printf "\\n\\e[2m─── \\e[0m\\e[33m▶ ${headerText}\\e[0m\\n" && ( bash "${scriptFile}" 2>&1 | tee "${tmpFile}" ; echo "__NW_EXIT_\${PIPESTATUS[0]}__" >> "${tmpFile}" ; rm -f "${scriptFile}" )`;
            this._terminal.sendText(wrappedCmd);
        } else {
            const wrappedCmd = `printf "\\n\\e[2m─── \\e[0m\\e[33m▶ ${headerText}\\e[0m\\n" && ( cd "${effectiveCwd}" && { ${command} ; } 2>&1 | tee "${tmpFile}" ; echo "__NW_EXIT_\${PIPESTATUS[0]}__" >> "${tmpFile}" )`;
            this._terminal.sendText(wrappedCmd);
        }

        // Poll temp file for completion
        const startTime = Date.now();
        const timeout = 300_000; // 5 minutes

        return new Promise((resolve) => {
            const poll = setInterval(() => {
                try {
                    if (fs.existsSync(tmpFile)) {
                        const content = fs.readFileSync(tmpFile, 'utf-8');
                        if (content.includes('__NW_EXIT_')) {
                            clearInterval(poll);
                            const parts = content.split('__NW_EXIT_');
                            const stdout = parts[0].trim();
                            const exitCode = parseInt(parts[1]?.replace('__', '').trim() || '0', 10);
                            try { fs.unlinkSync(tmpFile); } catch {}
                            resolve({ stdout, stderr: '', exit_code: exitCode });
                        }
                    }
                    if (Date.now() - startTime > timeout) {
                        clearInterval(poll);
                        try { fs.unlinkSync(tmpFile); } catch {}
                        // Kill stuck terminal on timeout so next command gets a fresh one
                        if (this._terminal) {
                            this._terminal.dispose();
                            this._terminal = undefined;
                        }
                        resolve({ stdout: '', stderr: 'Timeout after 5 minutes', exit_code: -1 });
                    }
                } catch {}
            }, 500);
        });
    }

    private _postToWebview(msg: object): void {
      if (this._webviewReady && !this._disposed) {
            this._webview.postMessage(msg);
        return;
        }

      this._pendingWebviewMessages.push(msg);
      if (this._pendingWebviewMessages.length > 1000) {
        this._pendingWebviewMessages.shift();
      }
    }


    private _flushPendingWebviewMessages(): void {
      if (!this._webviewReady || this._disposed || this._pendingWebviewMessages.length === 0) {
        return;
      }

      for (const msg of this._pendingWebviewMessages) {
        this._webview.postMessage(msg);
      }
      this._pendingWebviewMessages = [];
    }

    // ── HTML ─────────────────────────────────────────────────────────────────

    private _getHtml(webview: vscode.Webview): string {
        const mediaBase = vscode.Uri.file(path.join(this.context.extensionPath, 'media'));
        // Cache-bust webview assets by appending each file's mtime as a query
        // param. Without this, VS Code's webview cache happily serves a stale
        // style.css / main.js after we rebuild — which silently broke the
        // questionnaire UI until we tracked the cache down. The query param
        // changes whenever the file changes, so the webview always fetches
        // the current bytes.
        const stamp = (rel: string): string => {
            try {
                const full = path.join(this.context.extensionPath, 'media', rel);
                return String(fs.statSync(full).mtimeMs | 0);
            } catch {
                return String(Date.now());
            }
        };
        const withStamp = (uri: vscode.Uri, rel: string) =>
            uri.with({ query: `v=${stamp(rel)}` });

        const scriptUri = withStamp(
            webview.asWebviewUri(vscode.Uri.joinPath(mediaBase, 'main.js')),
            'main.js',
        );
        const vendorUri = withStamp(
            webview.asWebviewUri(vscode.Uri.joinPath(mediaBase, 'vendor.bundle.js')),
            'vendor.bundle.js',
        );
        const styleUri = withStamp(
            webview.asWebviewUri(vscode.Uri.joinPath(mediaBase, 'style.css')),
            'style.css',
        );
        const logoUri = webview.asWebviewUri(vscode.Uri.joinPath(mediaBase, 'noteweave-symbol.jpg'));
        const wordmarkUri = webview.asWebviewUri(vscode.Uri.joinPath(mediaBase, 'noteweave-logo.png'));
        const katexCssUri = webview.asWebviewUri(vscode.Uri.joinPath(mediaBase, 'katex', 'katex.min.css'));
        const katexJsUri = webview.asWebviewUri(vscode.Uri.joinPath(mediaBase, 'katex', 'katex.min.js'));
        const nonce = _nonce();

        return /* html */ `<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8">
  <meta http-equiv="Content-Security-Policy"
    content="default-src 'none';
             style-src ${webview.cspSource} 'unsafe-inline' https://api.fontshare.com https://cdn.fontshare.com;
             font-src ${webview.cspSource} https://cdn.fontshare.com data:;
             script-src 'nonce-${nonce}';
             connect-src ws: wss: http: https:;
             media-src mediastream:;
             img-src ${webview.cspSource} data:;">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  <link rel="preconnect" href="https://api.fontshare.com">
  <link href="${styleUri}" rel="stylesheet">
  <link href="${katexCssUri}" rel="stylesheet">
  <script nonce="${nonce}">window.__nw_surface=${JSON.stringify(this._surface)};</script>
  <script nonce="${nonce}" src="${katexJsUri}"></script>
  <script nonce="${nonce}" src="${vendorUri}"></script>
  <title>Noteweave</title>
</head>
<body>
  <div id="app">
    <div id="header">
      <img id="nw-symbol-src" class="hidden" src="${logoUri}" alt="" width="1" height="1" decoding="async" aria-hidden="true" />
      <span id="chat-title-text" class="header-chat-title hidden"></span>
      <span id="status-badge" data-nw-tip="Backend connection" data-nw-tip-pos="bottom" role="status" aria-label="Checking backend"><span class="status-badge-dot"></span><span class="status-badge-label">Checking…</span></span>
      <div class="header-right">
        <button id="btn-feedback" class="header-icon-btn header-feedback-btn" data-nw-tip="Send feedback" aria-label="Send feedback"><svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M7.9 20A9 9 0 1 0 4 16.1L2 22z"/><line x1="12" y1="8" x2="12" y2="12"/><line x1="12" y1="16" x2="12.01" y2="16"/></svg><span class="header-feedback-label">Feedback</span></button>
        <button id="btn-new-chat" class="header-icon-btn" data-nw-tip="New chat" aria-label="New chat"><svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M21 15a2 2 0 0 1-2 2H7l-4 4V5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2z"/><path d="M12 7v6"/><path d="M9 10h6"/></svg></button>
        <div class="more-menu-wrap">
          <button id="btn-more" class="header-icon-btn" data-nw-tip="More" aria-label="More"><svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="1"/><circle cx="19" cy="12" r="1"/><circle cx="5" cy="12" r="1"/></svg></button>
          <div id="more-menu" class="hidden">
            <div class="more-menu-item" id="btn-open-lab" data-nw-tip-pos="top" data-nw-tip="Open Noteweave Lab"><svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><rect x="3" y="3" width="6" height="6" rx="1"/><rect x="15" y="3" width="6" height="6" rx="1"/><rect x="3" y="15" width="6" height="6" rx="1"/><rect x="15" y="15" width="6" height="6" rx="1"/></svg><span>Noteweave Lab</span></div>
            <div class="more-menu-item" id="btn-history" data-nw-tip-pos="top" data-nw-tip="Session history"><svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="10"/><polyline points="12 6 12 12 16 14"/></svg><span>Session History</span></div>
            <div class="more-menu-item" id="btn-keys" data-nw-tip-pos="top" data-nw-tip="API keys"><svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="m15.5 7.5 2.3 2.3a1 1 0 0 0 1.4 0l2.1-2.1a1 1 0 0 0 0-1.4L19 4"/><path d="m21 2-9.6 9.6"/><circle cx="7.5" cy="15.5" r="5.5"/></svg><span>API Keys</span></div>
            <div class="more-menu-item" id="btn-login" data-nw-tip-pos="top" data-nw-tip="Log in"><svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M15 3h4a2 2 0 0 1 2 2v14a2 2 0 0 1-2 2h-4"/><polyline points="10 17 15 12 10 7"/><line x1="15" y1="12" x2="3" y2="12"/></svg><span>Login</span></div>
          </div>
        </div>
      </div>
    </div>

    <!-- Keys panel (floating shell matches #slash-menu) -->
    <div id="keys-panel" class="hidden floating-panel">
      <div class="floating-panel-head">
        <span class="floating-panel-title">API Keys</span>
        <button type="button" class="panel-close-btn file-picker-close" data-panel="keys-panel" aria-label="Close"><svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M18 6 6 18"/><path d="m6 6 12 12"/></svg></button>
      </div>
      <div class="floating-panel-body floating-panel-body--scroll">
        <div class="keys-mode-toggle" role="group" aria-label="API key source">
          <button type="button" class="keys-toggle-btn selected" id="keys-toggle-platform" data-keys-mode="platform" aria-pressed="true">Use platform keys</button>
          <button type="button" class="keys-toggle-btn" id="keys-toggle-own" data-keys-mode="own" aria-pressed="false">Bring your own keys</button>
        </div>
        <div id="byok-fields" class="hidden byok-fields">
          <label class="key-label">Anthropic<input id="key-anthropic" type="password" placeholder="sk-ant-…" /></label>
          <label class="key-label">OpenAI<input id="key-openai" type="password" placeholder="sk-…" /></label>
          <label class="key-label">Semantic Scholar<input id="key-s2" type="password" placeholder="API key" /></label>
        </div>
      </div>
      <div class="floating-panel-footer">
        <span id="keys-status"></span>
        <button type="button" id="btn-save-keys" class="floating-primary-btn">Save</button>
      </div>
    </div>

    <!-- History panel -->
    <div id="history-panel" class="hidden floating-panel">
      <div class="floating-panel-head">
        <span class="floating-panel-title">Session History</span>
        <div class="floating-panel-head-actions">
          <button type="button" id="btn-clear-history" class="history-clear-btn hidden" data-nw-tip-pos="top" data-nw-tip="Clear all saved sessions">Clear</button>
          <button type="button" class="panel-close-btn file-picker-close" data-panel="history-panel" aria-label="Close"><svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M18 6 6 18"/><path d="m6 6 12 12"/></svg></button>
        </div>
      </div>
      <div class="floating-panel-body floating-panel-body--scroll">
        <div id="history-list"></div>
      </div>
    </div>

    <div id="token-limit-popup" class="hidden">
      <div class="token-limit-card" role="dialog" aria-modal="true" aria-labelledby="token-limit-title">
        <div class="panel-header">
          <span class="panel-title" id="token-limit-title">Daily Limit Reached</span>
          <div class="panel-header-actions">
            <button id="btn-close-token-limit" class="panel-close-btn" aria-label="Close"><svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M18 6 6 18"/><path d="m6 6 12 12"/></svg></button>
          </div>
        </div>
        <div class="panel-body token-limit-body">
          <div class="token-limit-message">You’ve used all of your Noteweave tokens for now.</div>
          <div class="token-limit-subtext">You can come back after 24 hours, or continue right away with your own API keys.</div>
          <div class="token-limit-return" id="token-limit-return-time"></div>
          <div class="token-limit-actions">
            <button id="btn-token-limit-wait" class="token-limit-secondary-btn" type="button" data-nw-tip-pos="top" data-nw-tip="Dismiss until tomorrow">Come back in 24 hours</button>
            <button id="btn-token-limit-byok" class="token-limit-primary-btn" type="button" data-nw-tip-pos="top" data-nw-tip="Open API keys">Use your own API keys</button>
          </div>
        </div>
      </div>
    </div>

    <div id="messages">
      <div id="welcome-screen">
        <img class="welcome-logo" src="${wordmarkUri}" alt="Noteweave" />
      </div>
    </div>

    <div id="review-panel" class="hidden">
      <button id="btn-approve" data-nw-tip="Accept and finish session"><svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><polyline points="20 6 9 17 4 12"/></svg> Accept &amp; Finish</button>
      <button id="btn-cycle" data-nw-tip="Request revisions"><svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M21 2v6h-6"/><path d="M3 12a9 9 0 0 1 15-6.7L21 8"/><path d="M3 22v-6h6"/><path d="M21 12a9 9 0 0 1-15 6.7L3 16"/></svg> Revise</button>
    </div>

    <!-- @ file picker popup (layout + tokens match #slash-menu) -->
    <div id="file-picker" class="hidden">
      <div class="file-picker-header">
        <input id="file-search-input" type="text" placeholder="Search files…" />
        <button id="file-picker-close" class="file-picker-close" type="button" aria-label="Close file picker"><svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M18 6 6 18"/><path d="m6 6 12 12"/></svg></button>
      </div>
      <div id="file-picker-list"></div>
    </div>

    <!-- Tool approval — same DOM stack + chrome as #file-picker (above composer) -->
    <div id="tool-approval-panel" class="hidden" role="dialog" aria-modal="true" aria-labelledby="tool-approval-title">
      <div class="tool-approval-modal">
        <div class="tool-approval-head">
          <span class="tool-approval-icon"></span>
          <span class="tool-approval-title" id="tool-approval-title">Allow this tool call?</span>
        </div>
        <div class="tool-approval-body-box">
          <div class="tool-approval-name"></div>
          <div class="tool-approval-args"></div>
        </div>
        <div class="tool-approval-choices">
          <button class="tool-approval-choice" data-choice="approve" data-nw-tip-pos="top" data-nw-tip="Approve once (1)"><span class="choice-num">1</span><span class="choice-label">Yes</span></button>
          <button class="tool-approval-choice" data-choice="remember" data-nw-tip-pos="top" data-nw-tip="Allow this tool for the session (2)"><span class="choice-num">2</span><span class="choice-label">Yes, allow <span class="choice-tool-name">this tool</span> for <u>this session</u></span></button>
          <button class="tool-approval-choice" data-choice="deny" data-nw-tip-pos="top" data-nw-tip="Deny tool call (3)"><span class="choice-num">3</span><span class="choice-label">No</span></button>
        </div>
        <textarea id="tool-approval-reason" class="tool-approval-reason" placeholder="Tell the agent what to do instead" rows="1"></textarea>
        <div class="tool-approval-hint">Esc to cancel · 1 / 2 / 3 to choose</div>
        <input id="chk-tool-remember" type="checkbox" class="hidden" />
        <button id="btn-tool-approve" class="hidden"></button>
        <button id="btn-tool-deny" class="hidden"></button>
      </div>
    </div>

    <!-- Paper analysis — same stack + shell + close as #file-picker (above composer) -->
    <div id="paper-tray" class="hidden" aria-label="Paper analysis progress">
      <div class="paper-tray-header">
        <button id="paper-tray-toggle" class="paper-tray-collapse-btn" type="button" aria-expanded="true" aria-label="Expand or collapse paper list">
          <svg class="paper-tray-chevron" width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5" stroke-linecap="round" stroke-linejoin="round"><polyline points="6 9 12 15 18 9"/></svg>
        </button>
        <div class="paper-tray-header-main">
          <span class="paper-tray-cap">Paper analysis</span>
          <span class="paper-tray-summary-delim" aria-hidden="true">·</span>
          <span class="paper-tray-summary"></span>
        </div>
        <button id="paper-tray-close" class="file-picker-close" type="button" aria-label="Dismiss paper tray"><svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M18 6 6 18"/><path d="m6 6 12 12"/></svg></button>
      </div>
      <div id="paper-tray-list" class="paper-tray-list"></div>
    </div>

    <!-- CTA dock: mirrors the suggested-action buttons emitted during
         this turn so the user can still find them after the chat
         scrolls. Lives directly above the composer; cleared whenever a
         new user message is sent. -->
    <div id="cta-dock" class="hidden" aria-label="Quick actions"></div>

    <!-- Input area (composer) -->
    <div id="input-area">
      <div id="file-chips" class="hidden"></div>
      <div class="input-text-row">
        <textarea id="input" placeholder="Scope, Explore, Execute…" rows="2"></textarea>
        <button id="btn-mic" class="input-tool-btn" data-nw-tip="Voice input" aria-label="Voice input"><svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M12 2a3 3 0 0 0-3 3v7a3 3 0 0 0 6 0V5a3 3 0 0 0-3-3Z"/><path d="M19 10v2a7 7 0 0 1-14 0v-2"/><line x1="12" x2="12" y1="19" y2="22"/></svg></button>
      </div>
      <div id="voice-status" class="voice-status hidden" aria-live="polite"></div>
      <div class="input-actions">
        <div class="input-left-actions">
          <button id="btn-attach" class="input-tool-btn" data-nw-tip="Attach files" aria-label="Attach files"><svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M5 12h14"/><path d="M12 5v14"/></svg></button>
          <button id="btn-slash" class="input-tool-btn" data-nw-tip="Change agents" aria-label="Commands, choose agent"><span class="slash-btn-icon"><svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><line x1="21" x2="14" y1="4" y2="4"/><line x1="10" x2="3" y1="4" y2="4"/><line x1="21" x2="12" y1="12" y2="12"/><line x1="8" x2="3" y1="12" y2="12"/><line x1="21" x2="16" y1="20" y2="20"/><line x1="12" x2="3" y1="20" y2="20"/><line x1="14" x2="14" y1="2" y2="6"/><line x1="8" x2="8" y1="10" y2="14"/><line x1="16" x2="16" y1="18" y2="22"/></svg></span><span class="slash-label">Agent</span></button>
          <div id="slash-menu" class="hidden">
            <div class="slash-menu-title">Commands</div>
            <div class="slash-item selected" data-cmd="/auto" data-desc="Automatically picks the right agent for you based on your message and context" data-nw-tip-pos="top" data-nw-tip="Change agents">
              <span class="slash-icon"><svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><line x1="21" x2="14" y1="4" y2="4"/><line x1="10" x2="3" y1="4" y2="4"/><line x1="21" x2="12" y1="12" y2="12"/><line x1="8" x2="3" y1="12" y2="12"/><line x1="21" x2="16" y1="20" y2="20"/><line x1="12" x2="3" y1="20" y2="20"/><line x1="14" x2="14" y1="2" y2="6"/><line x1="8" x2="8" y1="10" y2="14"/><line x1="16" x2="16" y1="18" y2="22"/></svg></span>
              <span class="slash-text"><span class="slash-cmd">Agent</span><span class="slash-desc">Automatically picks the right agent for you</span></span>
            </div>
            <div class="slash-item" data-cmd="/scope" data-desc="Scope the research question with a few clarifying questions — hands off to Explore" data-nw-tip-pos="top" data-nw-tip="Scope research">
              <span class="slash-icon"><svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M3 6h18"/><path d="M7 12h10"/><path d="M10 18h4"/></svg></span>
              <span class="slash-text"><span class="slash-cmd">Scope</span><span class="slash-desc">Clarify research question &amp; pick the domain</span></span>
            </div>
            <div class="slash-item" data-cmd="/explore" data-desc="Search papers across 12 providers (pill-routed), read PDFs, domain-specific deep analysis" data-nw-tip-pos="top" data-nw-tip="Explore papers">
              <span class="slash-icon"><svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="10"/><polygon points="16.24 7.76 14.12 14.12 7.76 16.24 9.88 9.88 16.24 7.76"/></svg></span>
              <span class="slash-text"><span class="slash-cmd">Explore</span><span class="slash-desc">Search, read &amp; analyze papers</span></span>
            </div>
            <div class="slash-item disabled" data-cmd="/execution" data-desc="Code, experiments, and implementation (coming soon)" aria-disabled="true" data-nw-tip-pos="top" data-nw-tip="Execution (coming soon)">
              <span class="slash-icon"><svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><polyline points="16 18 22 12 16 6"/><polyline points="8 6 2 12 8 18"/></svg></span>
              <span class="slash-text"><span class="slash-cmd">Execution</span><span class="slash-desc">Code &amp; experiments</span></span>
              <span class="nw-coming-soon-pill">Coming soon</span>
            </div>
            <div class="slash-item hidden" data-cmd="/status" data-desc="Show current pipeline state" data-nw-tip-pos="top" data-nw-tip="Pipeline status">
              <span class="slash-icon"><svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M3 3v18h18"/><path d="m19 9-5 5-4-4-3 3"/></svg></span>
              <span class="slash-text"><span class="slash-cmd">Status</span><span class="slash-desc">Show pipeline state</span></span>
            </div>
            <div class="slash-item hidden" data-cmd="/clear" data-desc="Clear chat and start fresh" data-nw-tip-pos="top" data-nw-tip="Clear chat">
              <span class="slash-icon"><svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M3 6h18"/><path d="M19 6v14c0 1-1 2-2 2H7c-1 0-2-1-2-2V6"/><path d="M8 6V4c0-1 1-2 2-2h4c1 0 2 1 2 2v2"/></svg></span>
              <span class="slash-text"><span class="slash-cmd">Clear</span><span class="slash-desc">Clear chat, start fresh</span></span>
            </div>
          </div>
          <span id="file-context" class="file-context hidden" data-nw-tip="Active file context"><svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M15 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V7Z"/><path d="M14 2v4a2 2 0 0 0 2 2h4"/><path d="M10 13H8"/><path d="M16 17H8"/><path d="M16 13h-2"/></svg><span id="file-context-text"></span></span>
        </div>
        <div class="input-right-actions">
          <div id="ctx-meter" class="ctx-meter idle" aria-label="Context usage" role="button" tabindex="0" data-nw-tip="Context usage">
            <svg class="ctx-meter-ring" width="16" height="16" viewBox="0 0 16 16">
              <circle class="ctx-meter-track" cx="8" cy="8" r="6" fill="none" stroke-width="2"/>
              <circle class="ctx-meter-fill"  cx="8" cy="8" r="6" fill="none" stroke-width="2"
                stroke-dasharray="37.7" stroke-dashoffset="37.7" stroke-linecap="round"
                transform="rotate(-90 8 8)"/>
            </svg>
            <span class="ctx-meter-pct">0%</span>
            <div id="ctx-meter-tooltip" class="ctx-meter-tooltip" role="dialog" aria-hidden="true" aria-labelledby="ctx-meter-tooltip-title">
              <div class="ctx-meter-tooltip-head">
                <div id="ctx-meter-tooltip-title" class="ctx-meter-tooltip-title">Context usage</div>
                <button type="button" id="ctx-meter-panel-close" class="panel-close-btn ctx-meter-panel-close" aria-label="Close"><svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M18 6 6 18"/><path d="m6 6 12 12"/></svg></button>
              </div>
              <div class="ctx-meter-tooltip-body">
                <div class="ctx-meter-tooltip-status">Idle — nothing to compact yet.</div>
                <div class="ctx-meter-tooltip-bar"><div class="ctx-meter-tooltip-bar-fill"></div></div>
                <div class="ctx-meter-tooltip-stats">
                  <span class="ctx-meter-tooltip-used">0</span>
                  <span class="ctx-meter-tooltip-sep">/</span>
                  <span class="ctx-meter-tooltip-limit">— tokens</span>
                </div>
                <div class="ctx-meter-tooltip-suggest hidden" id="ctx-meter-suggest">
                  <span class="ctx-meter-tooltip-suggest-text">Context is filling up. Compact older turns now to free room?</span>
                  <button type="button" id="ctx-meter-compact-btn" class="ctx-meter-compact-btn">Compact now</button>
                </div>
              </div>
            </div>
          </div>
          <div class="model-select-wrap">
            <button id="btn-model" class="input-tool-btn model-btn" data-nw-tip="Model — applies to all agents" aria-label="Model"><span class="model-btn-icon"><svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M12 2v6"/><path d="M12 16v6"/><path d="M4.93 4.93l4.24 4.24"/><path d="M14.83 14.83l4.24 4.24"/><path d="M2 12h6"/><path d="M16 12h6"/><path d="M4.93 19.07l4.24-4.24"/><path d="M14.83 9.17l4.24-4.24"/></svg></span><span class="model-btn-label">gpt-5.4</span></button>
            <div id="model-panel" class="hidden">
              <div class="modes-header">Model</div>
              <div class="modes-subheader">Applies to scoping, exploration, and orchestrator.</div>
              <div class="model-group-label">OpenAI</div>
              <div class="mode-item" data-model="gpt-5-nano"><div class="mode-content"><span class="mode-name">gpt-5-nano</span><span class="mode-desc">Fastest. Best for quick lookups.</span></div></div>
              <div class="mode-item selected" data-model="gpt-5.4"><div class="mode-content"><span class="mode-name">gpt-5.4</span><span class="mode-desc">Balanced default.</span></div></div>
              <div class="mode-item" data-model="gpt-5.5"><div class="mode-content"><span class="mode-name">gpt-5.5</span><span class="mode-desc">Strongest OpenAI reasoning.</span></div></div>
              <div class="model-group-label">Anthropic Claude</div>
              <div class="mode-item" data-model="claude-haiku-4-5"><div class="mode-content"><span class="mode-name">claude-haiku-4-5</span><span class="mode-desc">Fast Claude.</span></div></div>
              <div class="mode-item" data-model="claude-sonnet-4-6"><div class="mode-content"><span class="mode-name">claude-sonnet-4-6</span><span class="mode-desc">Long context (1M).</span></div></div>
              <div class="mode-item" data-model="claude-opus-4-7"><div class="mode-content"><span class="mode-name">claude-opus-4-7</span><span class="mode-desc">Strongest Claude.</span></div></div>
            </div>
          </div>
          <div class="mode-select-wrap">
            <button id="btn-mode" class="input-tool-btn mode-btn" data-nw-tip="Agent run mode" aria-label="Agent mode"><span class="mode-btn-icon"></span><span class="mode-btn-label">Auto</span></button>
            <div id="modes-panel" class="hidden">
              <div class="modes-header">Modes</div>
              <div class="mode-item selected" data-mode="auto" data-nw-tip-pos="top" data-nw-tip="Auto mode — agent chooses tools">
                <span class="mode-icon"><svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="m12 3-1.912 5.813a2 2 0 0 1-1.275 1.275L3 12l5.813 1.912a2 2 0 0 1 1.275 1.275L12 21l1.912-5.813a2 2 0 0 1 1.275-1.275L21 12l-5.813-1.912a2 2 0 0 1-1.275-1.275L12 3Z"/><path d="M5 3v4"/><path d="M3 5h4"/><path d="M19 17v4"/><path d="M17 19h4"/></svg></span>
                <div class="mode-content">
                  <span class="mode-name">Auto</span>
                  <span class="mode-desc">Agent chooses tools freely; may self-plan.</span>
                </div>
              </div>
              <div class="mode-item" data-mode="ask" data-nw-tip-pos="top" data-nw-tip="Permission mode — confirm each tool">
                <span class="mode-icon"><svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M18 12.5V10a2 2 0 0 0-2-2a2 2 0 0 0-2 2v1.4"/><path d="M14 11V9a2 2 0 1 0-4 0v2"/><path d="M10 10.5V5a2 2 0 1 0-4 0v9"/><path d="m7 15-1.76-1.76a2 2 0 0 0-2.83 2.82l3.6 3.6C7.5 21.14 9.2 22 12 22h2a8 8 0 0 0 8-8V7a2 2 0 1 0-4 0v5"/></svg></span>
                <div class="mode-content">
                  <span class="mode-name">Permission mode</span>
                  <span class="mode-desc">Every tool call asks before running.</span>
                </div>
              </div>
              <div class="mode-item" data-mode="plan" data-nw-tip-pos="top" data-nw-tip="Plan mode — plan then execute">
                <span class="mode-icon"><svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M13 5h8"/><path d="M13 12h8"/><path d="M13 19h8"/><path d="m3 17 2 2 4-4"/><rect width="6" height="6" x="3" y="4" rx="1"/></svg></span>
                <div class="mode-content">
                  <span class="mode-name">Plan mode</span>
                  <span class="mode-desc">Agent writes a plan first, then executes.</span>
                </div>
              </div>
            </div>
          </div>
          <button id="btn-send" data-nw-tip="Send" aria-label="Send"><svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="m5 12 7-7 7 7"/><path d="M12 19V5"/></svg></button>
        </div>
      </div>
    </div>
  </div>
  <script nonce="${nonce}" src="${scriptUri}"></script>
</body>
</html>`;
    }
}

function _nonce(): string {
    let text = '';
    const possible = 'ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789';
    for (let i = 0; i < 32; i++) {
        text += possible.charAt(Math.floor(Math.random() * possible.length));
    }
    return text;
}
