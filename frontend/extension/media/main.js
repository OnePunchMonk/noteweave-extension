// main.js — Noteweave webview UI logic
// Runs inside the VSCode webview (no Node.js, browser-like environment).
// Communicates with the extension host via acquireVsCodeApi().

(function () {
    const vscode = acquireVsCodeApi();

    const messagesEl   = document.getElementById('messages');
    const inputEl      = document.getElementById('input');
    const sendBtn      = document.getElementById('btn-send');
    const reviewPanel  = document.getElementById('review-panel');
    const approveBtn   = document.getElementById('btn-approve');
    const cycleBtn     = document.getElementById('btn-cycle');
    const statusBadge  = document.getElementById('status-badge');
    const btnAttach    = document.getElementById('btn-attach');
    const btnSlash     = document.getElementById('btn-slash');
    const btnMic       = document.getElementById('btn-mic');
    const voiceStatusEl = document.getElementById('voice-status');
    const inputAreaEl   = document.getElementById('input-area');
    const fileContext  = document.getElementById('file-context');
    const fileCtxText  = document.getElementById('file-context-text');
    let _pipelineActive = false;

    /** Title case for UI labels (pills, headings): each word capitalized. */
    function titleCaseWords(s) {
        if (!s || typeof s !== 'string') return '';
        return s
            .trim()
            .replace(/_/g, ' ')
            .split(/\s+/)
            .map((w) => (w.length ? w.charAt(0).toUpperCase() + w.slice(1).toLowerCase() : w))
            .join(' ');
    }

    /** Scope card grid values: leading cap + rest lower (relevance / RELEVANCE → Relevance). */
    function sentenceCaseDisplay(s) {
        const t = String(s ?? '').trim().replace(/_/g, ' ');
        if (!t) {
            return '';
        }
        return t.charAt(0).toUpperCase() + t.slice(1).toLowerCase();
    }

    messagesEl?.addEventListener('click', (event) => {
        const toggle = event.target instanceof Element ? event.target.closest('.nw-tool-stream-bundle-toggle') : null;
        if (toggle && messagesEl.contains(toggle)) {
            event.preventDefault();
            const bundle = toggle.closest('.nw-tool-stream-bundle');
            if (!bundle) {
                return;
            }
            const open = bundle.classList.toggle('nw-tool-stream-bundle--open');
            toggle.setAttribute('aria-expanded', open ? 'true' : 'false');
            const rid = toggle.getAttribute('aria-controls');
            const rows = (rid && document.getElementById(rid)) || bundle.querySelector('.nw-tool-stream-bundle-rows');
            if (rows) {
                rows.setAttribute('aria-hidden', open ? 'false' : 'true');
            }
            return;
        }

        const target = event.target instanceof Element ? event.target.closest('[data-file-link="true"]') : null;
        if (target) {
            event.preventDefault();
            const filePath = target.getAttribute('data-file-path') || '';
            const lineStart = parseInt(target.getAttribute('data-line-start') || '1', 10);
            const lineEnd = parseInt(target.getAttribute('data-line-end') || String(lineStart), 10);

            if (!filePath) {
                return;
            }

            vscode.postMessage({
                type: 'open_file',
                path: filePath,
                lineStart,
                lineEnd,
            });
            return;
        }

        // Fallback: any <a> with a non-protocol href is a relative-path file
        // link emitted by markdown-it (e.g. the agent wrote
        // `[exploration.md](.noteweave/context_exploration.md)`). Without
        // this, the webview falls through to the default browser open,
        // which is wrong — these are workspace files. Route them through
        // open_file so the host can stat + showTextDocument (or surface a
        // "Could not find file" toast if the agent hallucinated the path).
        const anchor = event.target instanceof Element ? event.target.closest('a[href]') : null;
        if (!anchor) {
            return;
        }
        const href = anchor.getAttribute('href') || '';
        if (!href || href.startsWith('#')) {
            return;
        }
        const isProtocol = /^(https?:|mailto:|vscode:|file:|data:)/i.test(href);
        if (isProtocol) {
            return; // let the default handler (browser open via host) run
        }
        event.preventDefault();
        vscode.postMessage({ type: 'open_file', path: href, lineStart: 1, lineEnd: 1 });
    });

    // ── Voice input (recording handled by extension host) ─────────────────
    // Flow: webview click → host spawns arecord → host POSTs WAV to /transcribe
    // (Sarvam batch API) → host posts voice_result | voice_error back.
    //
    // States: idle → recording → transcribing → idle (or error → idle).
    //
    // Flip VOICE_ENABLED to true to re-enable the mic UI + recording path.
    // Disabled in v0.2.8 because Sarvam STT was hallucinating on laptop-mic
    // captures (clipping + auto-gain produced junk audio → model pattern-
    // matched to unrelated training phrases). Will come back once we wire
    // a browser MediaRecorder / VAD path. Code kept intact below.
    const VOICE_ENABLED = false;
    if (!VOICE_ENABLED) {
        btnMic?.style.setProperty('display', 'none');
        voiceStatusEl?.style.setProperty('display', 'none');
    }
    let _voiceState = 'idle';
    let _voiceBaselineInput = '';  // input value before the user started dictating

    function setVoiceState(state, text = '') {
        _voiceState = state;
        btnMic?.classList.remove('recording', 'transcribing');
        voiceStatusEl?.classList.remove('hidden', 'recording', 'transcribing', 'error');
        inputAreaEl?.classList.remove('voice-recording', 'voice-transcribing');

        if (state === 'recording') {
            btnMic?.classList.add('recording');
            if (voiceStatusEl) {
                voiceStatusEl.textContent = text || 'Listening… Click the mic again to stop.';
                voiceStatusEl.classList.add('recording');
            }
            inputAreaEl?.classList.add('voice-recording');
            return;
        }

        if (state === 'transcribing') {
            btnMic?.classList.add('transcribing');
            if (voiceStatusEl) {
                voiceStatusEl.textContent = text || 'Transcribing voice to text…';
                voiceStatusEl.classList.add('transcribing');
            }
            inputAreaEl?.classList.add('voice-transcribing');
            return;
        }

        if (state === 'error') {
            if (voiceStatusEl) {
                voiceStatusEl.textContent = text || 'Voice input failed.';
                voiceStatusEl.classList.remove('hidden');
            }
            return;
        }

        voiceStatusEl?.classList.add('hidden');
    }

    function startVoiceRecording() {
        if (_voiceState !== 'idle') return;
        // Remember the input content so we can cleanly append (on success) or
        // restore (on error) after the recording round-trip.
        _voiceBaselineInput = inputEl ? inputEl.value : '';
        setVoiceState('recording');
        vscode.postMessage({ type: 'voice_start' });
    }

    function stopVoiceRecording() {
        if (_voiceState !== 'recording') return;
        setVoiceState('transcribing', 'Uploading audio…');
        vscode.postMessage({ type: 'voice_stop' });
    }

    if (btnMic && VOICE_ENABLED) {
        btnMic.addEventListener('click', () => {
            if (_voiceState === 'recording') {
                stopVoiceRecording();
                return;
            }
            if (_voiceState === 'idle') {
                startVoiceRecording();
            }
        });
    }

    // Capture welcome logo src for /clear re-render
    const _welcomeLogoSrc = (() => {
        const img = document.querySelector('.welcome-logo');
        return img ? img.getAttribute('src') : '';
    })();

    let _userName = null;

    // Trim a full name down to the first whitespace-separated token so the
    // welcome greeting stays compact ("Welcome Yashwardhan" not
    // "Welcome Yashwardhan Singh Jadon"). Returns null/empty unchanged.
    function _firstName(full) {
        if (!full || typeof full !== 'string') return full;
        const trimmed = full.trim();
        if (!trimmed) return trimmed;
        return trimmed.split(/\s+/)[0];
    }

    function welcomeScreenMarkup() {
        const src = _welcomeLogoSrc || '';
        const greeting = _userName
            ? `<div class="welcome-greeting">Welcome ${escapeHtml(_firstName(_userName))}!</div>`
            : '';
        return `<div id="welcome-screen">
        <img class="welcome-logo" src="${src}" alt="Noteweave" />
        ${greeting}
      </div>`;
    }

    // Capture header logo (symbol) for system messages
    const _symbolLogoSrc = (() => {
        const img = document.getElementById('nw-symbol-src');
        return img ? img.getAttribute('src') : '';
    })();

    // Keys panel elements
    const btnKeys       = document.getElementById('btn-keys');
    const keysPanel     = document.getElementById('keys-panel');
    const byokFields    = document.getElementById('byok-fields');
    const btnSaveKeys   = document.getElementById('btn-save-keys');
    const keyAnthropic  = document.getElementById('key-anthropic');
    const keyOpenAI     = document.getElementById('key-openai');
    const keyS2         = document.getElementById('key-s2');
    const keysTogglePlatform = document.getElementById('keys-toggle-platform');
    const keysToggleOwn = document.getElementById('keys-toggle-own');

    /** Lucide `clock` — matches Session History menu icon. */
    const HISTORY_CLOCK_SVG = '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="10"/><polyline points="12 6 12 12 16 14"/></svg>';

    function getKeysMode() {
        return keysToggleOwn?.classList.contains('selected') ? 'own' : 'platform';
    }

    function setKeysMode(mode) {
        const platform = mode === 'platform';
        keysTogglePlatform?.classList.toggle('selected', platform);
        keysToggleOwn?.classList.toggle('selected', !platform);
        keysTogglePlatform?.setAttribute('aria-pressed', platform ? 'true' : 'false');
        keysToggleOwn?.setAttribute('aria-pressed', platform ? 'false' : 'true');
        if (byokFields) {
            byokFields.classList.toggle('hidden', platform);
        }
    }

    // Model picker (chat-bar dropdown). Replaces the old 3-dots agent-models
    // panel. The user picks ONE model and it applies to scoping, exploration,
    // AND orchestrator — the per-agent reasoning_effort knob (set on each
    // backend agent class) decides how much reasoning each one uses.
    const btnModel      = document.getElementById('btn-model');
    const modelPanel    = document.getElementById('model-panel');
    const modelBtnLabel = btnModel?.querySelector('.model-btn-label');
    const DEFAULT_MODEL = 'gpt-5.4';
    // Old agent-models panel was deleted, but several "close all panels"
    // helpers below still reference `agentModelsPanel`. Keep it declared as
    // null so those `?.classList.add('hidden')` calls remain valid no-ops
    // instead of throwing ReferenceError.
    const agentModelsPanel = null;

    // History panel elements
    const btnHistory    = document.getElementById('btn-history');
    const historyPanel  = document.getElementById('history-panel');
    const historyList   = document.getElementById('history-list');
    const btnClearHist  = document.getElementById('btn-clear-history');
    const btnLogin      = document.getElementById('btn-login');
    const tokenLimitPopup = document.getElementById('token-limit-popup');
    const tokenLimitReturnTime = document.getElementById('token-limit-return-time');
    const btnCloseTokenLimit = document.getElementById('btn-close-token-limit');
    const btnTokenLimitWait = document.getElementById('btn-token-limit-wait');
    const btnTokenLimitByok = document.getElementById('btn-token-limit-byok');

    let _isAuthenticated = false;

    const LOGIN_ICON = '<path d="M15 3h4a2 2 0 0 1 2 2v14a2 2 0 0 1-2 2h-4"/><polyline points="10 17 15 12 10 7"/><line x1="15" y1="12" x2="3" y2="12"/>';
    const LOGOUT_ICON = '<path d="M9 21H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h4"/><polyline points="16 17 21 12 16 7"/><line x1="21" y1="12" x2="9" y2="12"/>';

    function clamp(value, min, max) {
        return Math.min(Math.max(value, min), max);
    }

    function positionFloatingPanel(panel, anchor, align = 'left') {
        if (!panel || !anchor) { return; }

        const anchorRect = anchor.getBoundingClientRect();
        const margin = 8;
        const gap = 6;
        const viewportWidth = window.innerWidth;
        const viewportHeight = window.innerHeight;
        const panelWidth = panel.offsetWidth;
        const panelHeight = panel.offsetHeight;

        let left = align === 'right'
            ? anchorRect.right - panelWidth
            : anchorRect.left;
        left = clamp(left, margin, viewportWidth - panelWidth - margin);

        let top = anchorRect.top - panelHeight - gap;
        if (top < margin) {
            top = Math.min(anchorRect.bottom + gap, viewportHeight - panelHeight - margin);
        }

        panel.style.left = `${Math.round(left)}px`;
        panel.style.top = `${Math.round(top)}px`;
    }

    function syncFloatingPanels() {
        if (modesPanel && !modesPanel.classList.contains('hidden')) {
            positionFloatingPanel(modesPanel, btnMode, 'right');
        }
        if (slashMenu && !slashMenu.classList.contains('hidden')) {
            positionFloatingPanel(slashMenu, btnSlash, 'left');
        }
        if (keysPanel && !keysPanel.classList.contains('hidden')) {
            positionFloatingPanel(keysPanel, btnMore, 'right');
        }
        if (historyPanel && !historyPanel.classList.contains('hidden')) {
            positionFloatingPanel(historyPanel, btnMore, 'right');
        }
        if (agentModelsPanel && !agentModelsPanel.classList.contains('hidden')) {
            positionFloatingPanel(agentModelsPanel, btnMore, 'right');
        }
    }

    let currentStreamMsg   = null;   // the message div currently being streamed into
    let currentSessionMsgs = [];    // messages in current live session (for saving)
    let viewingHistory     = false;  // true when showing a past session
    let _waitingForAnswer  = false;  // true when agent asked ask_user, next send = answer
    let _typingIndicatorEl = null;   // transient typing indicator while Noteweave is preparing a response
    let _lastAskUserQuestion = '';   // deduplicate consecutive ask_user questions
    let _lastThoughtDiv = null;      // track last thought div so we can remove it if ask_user follows
    let _forceOwnKeysMode = false;
    let _lastNoteweaveEventKey = null;
    let _lastNoteweaveEventEl = null;
    let _lastNoteweaveEventSessionIndex = -1;
    let _pendingNoteweaveEventKey = null;
    /** Shown while streaming; one phrase at a time, crossfades slowly (see startAnswerStatusUpdates).
     *  Phrases are grouped by what the agent is actually doing — the picker
     *  biases toward the active stage (see _stageForCurrentAgent +
     *  pickStreamingWaitPhrase) so a scoping turn shows mostly scoping vibes,
     *  an analysis turn shows analysis vibes, etc.
     *
     *  `vibes` is always mixed in regardless of stage — it's the personality
     *  layer that keeps the loading state from feeling clinical.
     */
    const WAIT_PHRASES_BY_STAGE = {
        vibes: [
            'Bla bli blu-ing…',
            'Kinda-cooking…',
            'Hmm-ing…',
            'Doodling…',
            'Output Maxing…',
            'Aura Farming…',
            'Rizzing…',
            'Locked in…',
            'Cracking the case…',
            'Brewing thoughts…',
        ],
        scoping: [
            'Booting scoping…',
            'Routing to scoping…',
            'Sharpening the question…',
            'Picking the right pill…',
            'Mapping the scope…',
            'Drafting the brief…',
            'Picking keywords…',
        ],
        exploration: [
            'Booting exploration…',
            'Routing to exploration…',
            'Sweeping arXiv…',
            'Pinging 12 providers…',
            'Hunting citations…',
            'Cross-referencing sources…',
            'Deduping results…',
            'Yanking PDFs…',
            'Skimming abstracts…',
            'Parsing figures…',
            'Reading like a grad student…',
            'Running E3…',
            'Channeling the reviewer…',
            'Stress-testing claims…',
            'Synthesizing findings…',
            'Connecting the dots…',
            'Drafting the plan…',
        ],
        coding: [
            'Booting coding…',
            'Routing to coding…',
            'Wiring the experiment…',
            'Sketching the code…',
            'Wrangling dependencies…',
            'Lining up the run…',
            'Polishing the answer…',
        ],
        // Catch-all for orchestrator / route_to_agent / unknown.
        general: [
            'Locked in…',
            'Polishing the answer…',
            'Brewing thoughts…',
        ],
    };
    // Flat fallback (used when stage bias is off or phrases run out). Kept as
    // a name some callers reach for; resolves to every phrase across stages.
    const STREAMING_WAIT_PHRASES = Object.values(WAIT_PHRASES_BY_STAGE).flat();
    const GOOFY_ROTATE_MS = 5200;
    const GOOFY_CROSSFADE_MS = 700;
    // Minimum time the loading phrase stays on screen after a turn starts.
    // For fast replies (~ms backend stream), the goofy phrase would otherwise
    // flash and vanish — buffer streamed chunks until this hold elapses so
    // the user actually reads "Brewing thoughts…" before the answer appears.
    const GOOFY_MIN_HOLD_MS = 2200;
    let _goofyPhraseInterval = null;
    // Per-stream-card hold state: { startedAt, buffered, flushed }
    let _streamHoldState = null;
    let _scrollBottomRaf = null;
    // True when the user is currently pinned to the bottom of the chat.
    // Updated on every scroll event; gates auto-scroll during streaming so
    // we don't yank them down while they're reading earlier content.
    let _userAtBottom = true;
    // Pixels of slack — if within this distance of the bottom we still
    // count as "at bottom" (smooth scroll, sub-pixel rounding, etc.).
    const _SCROLL_PIN_SLOP_PX = 64;

    // ── Pipeline bar ──────────────────────────────────────────────────────────
    const AGENT_TO_STAGE = {
        orchestrator: 'explore', exploration: 'explore', execution: 'explore',
        lead: 'exploration', search_sub: 'exploration', analyze_sub: 'exploration',
        writer_sub: 'exploration',
    };
    const STAGE_ORDER = ['explore'];

    function updatePipelineBar(agent, allDone = false) {
        const currentStage = allDone ? null : AGENT_TO_STAGE[agent];
        const currentIdx   = currentStage ? STAGE_ORDER.indexOf(currentStage) : STAGE_ORDER.length;

        STAGE_ORDER.forEach((stage, i) => {
            const el = document.getElementById(`pipe-${stage}`);
            if (!el) { return; }
            el.classList.remove('done', 'active', 'pending');
            if (allDone || i < currentIdx)      { el.classList.add('done'); }
            else if (i === currentIdx)           { el.classList.add('active'); }
            else                                 { el.classList.add('pending'); }
        });
        for (let i = 1; i <= 4; i++) {
            const line = document.getElementById(`pipe-line-${i}`);
            if (line) { line.classList.toggle('done', allDone || i <= currentIdx); }
        }
    }

    // ── Chat title (top header, left of actions) ─────────────────────────────
    const chatTitleText = document.getElementById('chat-title-text');

    /** Header topic pill removed — keep as no-op so callers stay stable. */
    function setChatPill(_pill) {}

    function setChatTitle(title, { persist = true } = {}) {
        const t = (title || '').toString().trim();
        if (!t) {
            if (chatTitleText) {
                chatTitleText.textContent = '';
                chatTitleText.classList.add('hidden');
            }
            return;
        }
        if (chatTitleText) {
            chatTitleText.textContent = t;
            chatTitleText.classList.remove('hidden');
        }
        // Persist on disk — client-owned history (backend no longer writes).
        // Skip while replaying a past session so we don't overwrite the file.
        // `persist: false` is also used when previewing a restored chat's
        // title in the header before the host has switched _sessionId, which
        // would otherwise overwrite the *current* session's title on disk.
        if (persist && !viewingHistory) {
            vscode.postMessage({ type: 'chat_title_set', title: t });
        }
    }

    // ── Client-side chat history writer ──────────────────────────────────────
    // Each time we render a meaningful event (user/agent/tool/switch/system),
    // push into the in-memory `currentSessionMsgs` AND forward to the host so
    // it can append to workspace/.noteweave/chats/<sid>.json. Replaces the
    // old backend chat_export that only fired on send_done — now the file
    // grows incrementally as the conversation unfolds.
    function _pushSessionMsg(entry) {
        const i = currentSessionMsgs.push(entry) - 1;
        if (!viewingHistory) {
            vscode.postMessage({ type: 'chat_event', event: entry });
        }
        return i;
    }

    function resetPipelineBar() {
        STAGE_ORDER.forEach(s => {
            const el = document.getElementById(`pipe-${s}`);
            if (el) { el.classList.remove('done', 'active'); el.classList.add('pending'); }
        });
        for (let i = 1; i <= 4; i++) {
            document.getElementById(`pipe-line-${i}`)?.classList.remove('done');
        }
    }

    // ── History storage helpers ───────────────────────────────────────────────
    const HISTORY_KEY = 'nw_session_history';
    const MAX_HISTORY = 20;

    function loadHistory() {
        try { return JSON.parse(localStorage.getItem(HISTORY_KEY) || '[]'); } catch { return []; }
    }

    function saveHistory(sessions) {
        try { localStorage.setItem(HISTORY_KEY, JSON.stringify(sessions)); } catch {}
    }

    function recordSession(_preview) {
        // No-op: disk (.noteweave/chats/*.json) is now authoritative for
        // session history. Writing to localStorage too produced duplicate
        // entries in the history panel — the disk copy used the LLM-generated
        // title and the localStorage copy used the first user message, so
        // preview-based dedupe couldn't match them.
        currentSessionMsgs = [];
    }


    btnClearHist.addEventListener('click', () => {
        saveHistory([]);
        renderHistoryList();
        historyPanel.classList.add('hidden');
    });

    btnCloseTokenLimit?.addEventListener('click', hideTokenLimitPopup);
    btnTokenLimitWait?.addEventListener('click', hideTokenLimitPopup);
    btnTokenLimitByok?.addEventListener('click', openKeysPanelForOwnKeys);

    function requestLogin() {
        document.getElementById('more-menu')?.classList.add('hidden');
        vscode.postMessage({ type: 'login' });
    }

    function requestLogout() {
        document.getElementById('more-menu')?.classList.add('hidden');
        vscode.postMessage({ type: 'logout' });
    }

    function setAuthAction(authenticated) {
        _isAuthenticated = !!authenticated;
        if (!btnLogin) {
            return;
        }
        const icon = btnLogin.querySelector('svg');
        const label = btnLogin.querySelector('span');
        if (icon) {
            icon.innerHTML = _isAuthenticated ? LOGOUT_ICON : LOGIN_ICON;
        }
        if (label) {
            label.textContent = _isAuthenticated ? 'Logout' : 'Login';
        }
        btnLogin.dataset.nwTip = _isAuthenticated ? 'Log out' : 'Log in';
    }

    function showKeysStatus(message, tone = 'success') {
        const statusEl = document.getElementById('keys-status');
        if (!statusEl) {
            return;
        }
        statusEl.classList.remove('success', 'error');
        if (!message) {
            statusEl.textContent = '';
            return;
        }
        statusEl.classList.add(tone);
        if (tone === 'success') {
            statusEl.innerHTML = '<svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><polyline points="20 6 9 17 4 12"/></svg> ' + escapeHtml(message);
            return;
        }
        statusEl.textContent = message;
    }

    function selectOwnKeysMode() {
        setKeysMode('own');
        showKeysStatus('');
    }

    function formatReturnTimeAfter24Hours() {
        const returnAt = new Date(Date.now() + 24 * 60 * 60 * 1000);
        return new Intl.DateTimeFormat(undefined, {
            weekday: 'short',
            month: 'short',
            day: 'numeric',
            hour: 'numeric',
            minute: '2-digit',
        }).format(returnAt);
    }

    function hideTokenLimitPopup() {
        tokenLimitPopup?.classList.add('hidden');
    }

    function showTokenLimitPopup() {
        if (tokenLimitReturnTime) {
            tokenLimitReturnTime.textContent = `Come back after 24 hours: ${formatReturnTimeAfter24Hours()}`;
        }
        tokenLimitPopup?.classList.remove('hidden');
    }

    function openKeysPanelForOwnKeys() {
        hideTokenLimitPopup();
        moreMenu?.classList.add('hidden');
        historyPanel.classList.add('hidden');
        agentModelsPanel?.classList.add('hidden');
        keysPanel.classList.remove('hidden');
        _forceOwnKeysMode = true;
        selectOwnKeysMode();
        vscode.postMessage({ type: 'load_keys' });
        requestAnimationFrame(() => positionFloatingPanel(keysPanel, btnMore, 'right'));
        keyAnthropic.focus();
    }

    function isTokenExhaustedError(text) {
        const normalized = String(text || '').toLowerCase();
        return [
            'out of tokens',
            'tokens exhausted',
            'token limit',
            'daily limit',
            'usage limit',
            'quota exceeded',
            'quota reached',
            'credits exhausted',
            'credit limit',
            '429',
        ].some(fragment => normalized.includes(fragment));
    }

    // In-memory merge of chats from disk (authoritative) + localStorage (legacy).
    // Keyed by session_id when available, else synthetic id for legacy entries.
    let _diskChats = [];

    // Promise infrastructure for `load_chat_request` → `chat_loaded` round-trip.
    // The list now ships only metadata, so when the user clicks a session we
    // ask the host for the full transcript, await it, then replay. This map
    // keys pending requests by session_id so multiple in-flight loads don't
    // collide.
    const _pendingChatLoads = new Map();
    function _requestChatLoad(sessionId) {
        return new Promise((resolve) => {
            _pendingChatLoads.set(sessionId, resolve);
            vscode.postMessage({ type: 'load_chat_request', session_id: sessionId });
            // Safety timeout — resolve empty so the UI doesn't hang forever.
            setTimeout(() => {
                if (_pendingChatLoads.has(sessionId)) {
                    _pendingChatLoads.delete(sessionId);
                    resolve({ messages: [], truncated: false });
                }
            }, 15000);
        });
    }
    function _resolvePendingChatLoad(payload) {
        const sid = String(payload?.session_id || '');
        const resolver = _pendingChatLoads.get(sid);
        if (resolver) {
            _pendingChatLoads.delete(sid);
            resolver(payload || { messages: [], truncated: false });
        }
    }

    function renderHistoryList() {
        historyList.innerHTML = '<div class="history-empty">Loading…</div>';
        btnClearHist.classList.add('hidden');
        // Ask the extension host to read .noteweave/chats/*.json from the workspace.
        vscode.postMessage({ type: 'list_chats_request' });
    }

    // LLMs (especially smaller variants) regularly emit "1. foo\n\n1. bar\n\n1. baz"
    // even when the prompt forbids it — the blank lines split markdown into
    // separate one-item ordered lists, so the rendered output is "1.\n1.\n1."
    // instead of "1.\n2.\n3.". This rewriter detects those broken sequences
    // and renumbers them in-place.
    //
    // Heuristic: walk lines; whenever we see two ordered-list items in a row
    // (allowing intervening blank/indented continuation lines) where the
    // numbering doesn't strictly increment, rebuild the sequence as 1..N.
    // Conservative — only touches groups of ≥2 numbered items.
    function _normalizeStoredMarkdown(text) {
        if (!text || typeof text !== 'string') { return text || ''; }
        const lines = text.split('\n');
        const orderedItem = /^(\s*)(\d+)\.\s+(\S.*)$/;

        // Pass 1: tag each line with whether it's an ordered-list item, plus
        // its indent + content. Group consecutive items (allowing blank lines
        // and indented continuations between them) into runs.
        const runs = [];   // [{startIdx, endIdx, items: [{lineIdx, indent, content}]}]
        let cur = null;
        for (let i = 0; i < lines.length; i++) {
            const m = orderedItem.exec(lines[i]);
            if (m) {
                if (!cur) {
                    cur = { startIdx: i, endIdx: i, items: [] };
                    runs.push(cur);
                }
                cur.items.push({ lineIdx: i, indent: m[1] || '', content: m[3] });
                cur.endIdx = i;
                continue;
            }
            // Allow blank lines and indented continuations to belong to the run
            // (don't break it). Anything else closes the run.
            if (cur) {
                const blank = lines[i].trim() === '';
                const indented = /^\s{2,}\S/.test(lines[i]);
                if (blank || indented) {
                    cur.endIdx = i;
                    continue;
                }
                cur = null;
            }
        }

        // Pass 2: for each run with ≥2 items where numbering isn't strictly
        // 1, 2, 3, …, rewrite as 1..N. Strictly: items[k] should be k+1.
        const out = lines.slice();
        for (const run of runs) {
            if (run.items.length < 2) { continue; }
            let needsFix = false;
            for (let k = 0; k < run.items.length; k++) {
                const expected = k + 1;
                const actual = parseInt(orderedItem.exec(lines[run.items[k].lineIdx])[2], 10);
                if (actual !== expected) { needsFix = true; break; }
            }
            if (!needsFix) { continue; }
            // Rewrite each numbered line. Also collapse double blank lines
            // BETWEEN items to a single blank line so markdown-it joins them
            // into one <ol> instead of N separate ones.
            for (let k = 0; k < run.items.length; k++) {
                const it = run.items[k];
                const m = orderedItem.exec(lines[it.lineIdx]);
                out[it.lineIdx] = `${m[1]}${k + 1}. ${m[3]}`;
            }
        }

        // Pass 3: collapse blank lines that sit between two ordered-list
        // items (any indent). markdown-it CommonMark joins items separated
        // by ONE blank line into a single list; two+ blank lines split.
        const final = [];
        for (let i = 0; i < out.length; i++) {
            if (
                out[i].trim() === '' &&
                i > 0 && i + 1 < out.length &&
                orderedItem.test(out[i - 1]) &&
                out[i + 1].trim() === '' &&
                i + 2 < out.length &&
                orderedItem.test(out[i + 2])
            ) {
                continue;  // drop the second blank in a "blank, blank, item" run
            }
            final.push(out[i]);
        }
        return final.join('\n');
    }

    // Pick a readable preview string from the first user entry in the export.
    function _firstUserText(messages) {
        if (!Array.isArray(messages)) { return ''; }
        for (const m of messages) {
            if (!m) continue;
            // New client-written shape: {type: 'user', text: '...'}
            if (m.type === 'user' && m.text) { return m.text; }
            // Legacy backend-export shape: {role: 'user', content: '...'}
            if (m.role === 'user' && m.content) { return m.content; }
        }
        return '';
    }

    // Normalize a stored event to the renderable shape restoreSession expects.
    // Handles two sources:
    //   (a) Client-written (post-v0.2.9): already in webview shape
    //       {type: 'user'|'agent'|'tool_call'|'tool_result'|'switch'|'system', ...}
    //   (b) Backend-written (pre-v0.2.9 export): {role, content, kind, ...}
    // Returns null to skip (empty fragments, unknown kinds).
    function _diskEntryToRenderable(m) {
        if (!m || typeof m !== 'object') { return null; }
        // Path (a): already in webview shape — pass through almost as-is.
        if (typeof m.type === 'string') {
            if (m.type === 'user' || m.type === 'agent' || m.type === 'switch'
                || m.type === 'system' || m.type === 'tool_call' || m.type === 'tool_result'
                || m.type === 'plan' || m.type === 'plan_update' || m.type === 'thought'
                || m.type === 'scope_brief') {
                return m;
            }
            return null;
        }
        // Path (b): translate the old backend role-based shape.
        if (m.role === 'user') {
            return { type: 'user', text: String(m.content || '') };
        }
        if (m.role === 'assistant') {
            if (m.kind === 'draft_section' && m.content) {
                const title = m.section_title ? `**${m.section_title}**\n\n` : '';
                return { type: 'agent', agent: m.agent || 'assistant', text: title + m.content };
            }
            if (m.content) {
                return { type: 'agent', agent: m.agent || 'assistant', text: String(m.content) };
            }
            return null;
        }
        if (m.role === 'tool') {
            if (m.kind === 'call') {
                const args = typeof m.args === 'string' ? m.args : JSON.stringify(m.args || {});
                return { type: 'tool_call', tool: m.tool || 'tool', agent: m.agent || '', args };
            }
            if (m.kind === 'result') {
                return { type: 'tool_result', tool: m.tool || 'tool', result: String(m.result || '') };
            }
            return null;
        }
        if (m.role === 'system') {
            if (m.kind === 'agent_switch') {
                return { type: 'switch', agent: m.agent || '', desc: m.description || '' };
            }
            if (m.kind === 'error') {
                return { type: 'system', text: `⚠ ${m.message || 'error'}` };
            }
            return null;
        }
        return null;
    }

    // Best-effort timestamp for sorting/display. Falls back through
    // updated_at → created_at → ms embedded in the session id (ext_<ms>) → 0.
    // Never falls back to "now" — that would float stale entries to the top.
    function _sessionTimestamp(s) {
        const u = Date.parse(s.updated_at || '');
        if (!Number.isNaN(u)) { return u; }
        const c = Date.parse(s.created_at || '');
        if (!Number.isNaN(c)) { return c; }
        const m = /^ext_(\d+)$/.exec(s.session_id || '');
        if (m) { return Number(m[1]); }
        const d = Date.parse(s.date || '');
        return Number.isNaN(d) ? 0 : d;
    }

    function _renderMergedHistory() {
        const legacy = loadHistory();
        const diskItems = _diskChats.map(c => ({
            _source: 'disk',
            _sessionId: c.session_id,
            _ts: _sessionTimestamp(c),
            // The host now ships only metadata (title + first-user preview) in
            // the chats_list payload. Use the index's preview field directly;
            // _firstUserText is the fallback for active in-memory sessions
            // that DO carry messages.
            preview: c.title || c.preview || _firstUserText(c.messages) || '(untitled)',
            // messages stays empty for disk-backed entries; restoreSession
            // fetches the full transcript via load_chat_request when the user
            // actually clicks the row.
            messages: (c.messages || []).map(m => _diskEntryToRenderable(m)).filter(Boolean),
        }));

        // Dedupe: if a localStorage entry's preview matches a disk title, prefer disk.
        const seen = new Set(diskItems.map(d => (d.preview || '').trim().toLowerCase()));
        const legacyItems = legacy
            .filter(s => !seen.has((s.preview || '').trim().toLowerCase()))
            .map(s => ({ ...s, _source: 'local', _ts: _sessionTimestamp(s) }));

        const sessions = [...diskItems, ...legacyItems]
            .sort((a, b) => b._ts - a._ts);

        historyList.innerHTML = '';
        if (!sessions.length) {
            btnClearHist.classList.add('hidden');
            historyList.innerHTML = '<div class="history-empty">No previous sessions yet.</div>';
            return;
        }
        // Clear button only clears the localStorage half — disk chats are user-owned files.
        btnClearHist.classList.toggle('hidden', legacyItems.length === 0);
        sessions.forEach(sess => {
            const item = document.createElement('div');
            item.className = 'history-item';
            const dateStr = sess._ts
                ? new Date(sess._ts).toLocaleString(undefined, {
                    month: 'short', day: 'numeric',
                    hour: '2-digit', minute: '2-digit',
                })
                : '—';
            const badge = sess._source === 'disk'
                ? '<span class="history-item-badge" title="Saved to .noteweave/chats">disk</span>'
                : '';
            item.innerHTML = `
                <span class="history-item-icon" aria-hidden="true">${HISTORY_CLOCK_SVG}</span>
                <div class="history-item-body">
                    <div class="history-item-date">${dateStr}${badge}</div>
                    <div class="history-item-preview">${escapeHtml(sess.preview)}</div>
                </div>`;
            item.dataset.nwTip = 'Open this session';
            item.dataset.nwTipPos = 'top';
            item.addEventListener('click', () => restoreSession(sess, item));
            historyList.appendChild(item);
        });
    }

    // One-shot context prefix: when the user reopens a disk-backed chat, the
    // FIRST message they send is prefixed with a compact transcript so the
    // agent has continuity. Cleared after the first send. LocalStorage-only
    // sessions stay read-only because we have no reliable way to reconstruct
    // their agent state for continuation.
    let _pendingContinuationContext = null;  // string or null

    function _buildContinuationContext(sess) {
        const msgs = Array.isArray(sess.messages) ? sess.messages : [];
        if (!msgs.length) { return null; }
        const lines = ['Prior conversation (summarize before replying, then answer the new user message below):\n'];
        const MAX_TURNS = 12;
        const MAX_CHARS_PER_TURN = 1500;
        // Only user/assistant text is useful as LLM context — drop tool
        // call/result entries. Messages at this point have already been
        // normalized by _diskEntryToRenderable to the webview shape.
        const tail = msgs.slice(-MAX_TURNS);
        for (const m of tail) {
            const role = m.type === 'user' ? 'User' : (m.type === 'agent' ? 'Assistant' : null);
            if (!role) { continue; }
            let c = String(m.text || m.content || '').trim();
            if (!c) { continue; }
            if (c.length > MAX_CHARS_PER_TURN) { c = c.slice(0, MAX_CHARS_PER_TURN) + '…'; }
            lines.push(`${role}: ${c}`);
        }
        if (lines.length <= 1) { return null; }
        lines.push('\n---\nNew user message:');
        return lines.join('\n\n');
    }

    /**
     * Dispatch a stored event to the right append helper. Used by both the
     * pre-first-user passthrough and the per-turn replay loop in
     * restoreSession. Mirrors the live WS handler's switch-on-type but
     * without the side effects (status updates, scroll, sendBtn toggling).
     */
    function _replayEvent(m) {
        if (!m || !m.type) { return; }

        // The new persisted schema collapses card-style events into tool_call
        // entries. On replay, route them BACK to the card renderers using
        // `tool` as the discriminator. (Old files may still carry the legacy
        // {type:'questionnaire'} / {type:'plan'} / etc. — those are handled
        // by the dedicated cases below.)
        if (m.type === 'tool_call') {
            const tool = String(m.tool || '');
            const args = (typeof m.args === 'string')
                ? (() => { try { return JSON.parse(m.args); } catch { return {}; } })()
                : (m.args || {});
            if (tool === 'ask_user_batch') {
                renderQuestionnaireCard(args);
                return;
            }
            if (tool === 'finalize_scope') {
                renderScopeBrief(args);
                if (args.pill) { setChatPill(args.pill); }
                return;
            }
            if (tool === 'plan') {
                renderPlanChecklist(args);
                return;
            }
            if (tool === 'plan_update') {
                applyPlanUpdate(args);
                return;
            }
            // Generic tool — render the standard tool-call card. Use the
            // serialized args string when present so the card has the same
            // look the live path produces.
            if (typeof appendToolCall === 'function') {
                const argsStr = (typeof m.args === 'string') ? m.args : JSON.stringify(m.args || {});
                appendToolCall(m.agent || '', tool, argsStr);
                // If the entry carries a result_preview from the old session,
                // attach it as the tool's OUT slot so the user sees what came
                // back without us re-running the call.
                if (m.result_preview && typeof appendToolResult === 'function') {
                    appendToolResult(tool, String(m.result_preview));
                }
            }
            return;
        }

        switch (m.type) {
            case 'user':
                _appendUserMsgEl(m.text);
                break;
            case 'agent':
                _appendAgentMsgEl(m.agent, _normalizeStoredMarkdown(m.text));
                break;
            case 'switch':
                _appendAgentSwitchEl(m.agent, m.desc);
                break;
            case 'system':
                _appendSystemMsgEl(m.text);
                break;
            case 'tool_result':
                if (typeof appendToolResult === 'function') {
                    appendToolResult(m.tool, m.result);
                }
                break;
            case 'plan':
                renderPlanChecklist(m.args || {});
                break;
            case 'plan_update':
                applyPlanUpdate(m.args || {});
                break;
            case 'questionnaire':
                renderQuestionnaireCard(m.args || {});
                break;
            case 'scope_brief':
                renderScopeBrief(m.args || {});
                if (m.args?.pill) { setChatPill(m.args.pill); }
                break;
            case 'thought':
                if (m.text) {
                    _appendAgentMsgEl(m.agent || 'agent', _normalizeStoredMarkdown(m.text));
                }
                break;
        }
    }

    async function restoreSession(sess, itemEl) {
        // Mark active
        historyList.querySelectorAll('.history-item').forEach(i => i.classList.remove('active'));
        itemEl.classList.add('active');
        historyPanel.classList.add('hidden');

        // Disk-backed chats (_source === 'disk') are *continuable*: we stash a
        // transcript prefix that gets spliced into the user's next message so
        // the agent retains context. LocalStorage-only legacy chats remain
        // read-only — their agent state was never exported.
        const continuable = sess._source === 'disk';
        viewingHistory = !continuable;
        messagesEl.innerHTML = '';
        _resetToolStreamBundleRef();

        // Banner
        const banner = document.createElement('div');
        banner.className = 'history-banner';
        const ts = sess._ts || _sessionTimestamp(sess);
        const dateStr = ts
            ? new Date(ts).toLocaleString(undefined, {
                month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit',
            })
            : '—';
        if (continuable) {
            banner.innerHTML = `Continuing session from ${dateStr} — type below to pick up where you left off.
                <button class="history-banner-new" id="btn-new-session">+ New session</button>`;
        } else {
            banner.innerHTML = `Session from ${dateStr} — read only
                <button class="history-banner-new" id="btn-new-session">+ New session</button>`;
        }
        messagesEl.appendChild(banner);

        // Lazy-load the actual transcript. The history list now ships only
        // metadata (title + first-user preview) so the panel can render in
        // <50ms even with hundreds of chats. The full messages array comes
        // back via `chat_loaded`. Legacy localStorage entries already carry
        // their messages inline; skip the round-trip there.
        let allMsgs = sess.messages || [];
        let truncated = false;
        if (continuable && (!allMsgs || allMsgs.length === 0) && sess._sessionId) {
            // Show a brief loading hint while the host reads + parses the file.
            const loading = document.createElement('div');
            loading.className = 'history-loading';
            loading.textContent = 'Loading transcript…';
            messagesEl.appendChild(loading);

            const payload = await _requestChatLoad(sess._sessionId);
            loading.remove();

            const rawLoaded = Array.isArray(payload?.messages) ? payload.messages : [];
            allMsgs = rawLoaded.map(m => _diskEntryToRenderable(m)).filter(Boolean);
            truncated = !!payload?.truncated;

            // Mutate the session object so _buildContinuationContext below
            // sees the messages it needs to summarize.
            sess.messages = allMsgs;

            if (truncated) {
                const truncBanner = document.createElement('div');
                truncBanner.className = 'history-banner history-banner-truncated';
                truncBanner.textContent = 'Showing recent activity; older entries truncated for display.';
                messagesEl.appendChild(truncBanner);
            }
        }

        // Replay stored messages. Disk-backed chats carry the full event
        // trail (user / agent / switch / tool_call / tool_result / system);
        // legacy localStorage chats only have user/agent/switch/system.
        //
        // Flat replay — each event renders through _replayEvent which
        // dispatches to the right append helper. No turn-wrapping; events
        // land in the chat in the order they were saved.
        for (const m of allMsgs) {
            _replayEvent(m);
        }

        document.getElementById('btn-new-session')?.addEventListener('click', startNewSession);
        scrollBottom();

        if (continuable) {
            // Build the one-shot prefix, enable input, and restore title if any.
            // Display-only — the host's _sessionId still points at the current
            // chat, so persisting this title would overwrite *that* chat's
            // title on disk.
            _pendingContinuationContext = _buildContinuationContext(sess);
            if (sess.preview) { setChatTitle(sess.preview, { persist: false }); }
            sendBtn.disabled = false;
            inputEl.placeholder = 'Continue this chat…';
            setStatus('ready', 'connected');
        } else {
            sendBtn.disabled = true;
            inputEl.placeholder = 'Viewing history — click "+ New session" to start fresh.';
        }
    }

    function startNewSession() {
        viewingHistory = false;
        _pendingContinuationContext = null;
        // Show welcome UI immediately — do not wait on host session switch.
        messagesEl.innerHTML = welcomeScreenMarkup();
        _resetToolStreamBundleRef();
        currentSessionMsgs = [];
        resetNoteweaveEventDedup();
        setChatTitle('');
        setChatPill('');
        sendBtn.disabled = false;
        inputEl.placeholder = 'Describe your research goal…';
        setStatus('ready', 'connected');
        setAgent('system');
        resetPipelineBar();
        // Wipe per-session UI state — context meter, paper tray, docked
        // CTAs. Without these resets the new chat would inherit stale
        // percentages, in-flight loading bars, and yesterday's "View 40
        // papers" buttons that point at a long-since-deleted session.
        clearCtxMeter();
        clearPaperTray();
        _currentGroup = _currentGroupContent = _currentSwitchRow = null;
        vscode.postMessage({ type: 'new_session' });
    }

    // ── New-chat button ───────────────────────────────────────────────────────
    document.getElementById('btn-new-chat')?.addEventListener('click', () => {
        historyPanel.classList.add('hidden');
        // In editor-tab surface, "+" spawns another independent chat tab
        // (multi-session). In the sidebar it does in-place reset of the
        // current session. Surface flag is injected by ChatHost._getHtml.
        if (window.__nw_surface === 'editor') {
            vscode.postMessage({ type: 'open_chat_tab' });
        } else {
            startNewSession();
        }
    });

    // ── Open Lab (More menu) ──────────────────────────────────────────────────
    document.getElementById('btn-open-lab')?.addEventListener('click', () => {
        document.getElementById('more-menu')?.classList.add('hidden');
        document.getElementById('btn-more')?.classList.remove('open');
        vscode.postMessage({ type: 'open_lab' });
    });

    // ── Feedback button ───────────────────────────────────────────────────────
    document.getElementById('btn-feedback')?.addEventListener('click', () => {
        vscode.postMessage({ type: 'open_feedback' });
    });

    btnLogin?.addEventListener('click', () => {
        if (_isAuthenticated) {
            requestLogout();
        } else {
            requestLogin();
        }
    });

    // ── More menu toggle ──────────────────────────────────────────────────────
    const moreMenu = document.getElementById('more-menu');
    const btnMore = document.getElementById('btn-more');
    document.getElementById('btn-more')?.addEventListener('click', (e) => {
        e.stopPropagation();
        moreMenu?.classList.toggle('hidden');
        // Toggle open state on button
        btnMore?.classList.toggle('open', !moreMenu?.classList.contains('hidden'));
        // Close other panels
        historyPanel.classList.add('hidden');
        keysPanel.classList.add('hidden');
        agentModelsPanel?.classList.add('hidden');
    });

    // Close more menu when clicking outside
    document.addEventListener('click', (e) => {
        if (moreMenu && !moreMenu.classList.contains('hidden')) {
            const wrap = document.querySelector('.more-menu-wrap');
            if (wrap && !wrap.contains(e.target)) {
                moreMenu.classList.add('hidden');
                btnMore?.classList.remove('open');
            }
        }
    });

    // Close header floating panels (API Keys, History, Agent Models) when clicking outside
    document.addEventListener('click', (e) => {
        const wrap = document.querySelector('.more-menu-wrap');
        if (!wrap) { return; }
        [keysPanel, historyPanel, agentModelsPanel].forEach((panel) => {
            if (!panel || panel.classList.contains('hidden')) { return; }
            if (!panel.contains(e.target) && !wrap.contains(e.target)) {
                panel.classList.add('hidden');
            }
        });
    });

    // ── History panel ─────────────────────────────────────────────────────────
    btnHistory.addEventListener('click', () => {
        moreMenu?.classList.add('hidden');
        historyPanel.classList.toggle('hidden');
        if (!historyPanel.classList.contains('hidden')) {
            keysPanel.classList.add('hidden');
            agentModelsPanel?.classList.add('hidden');
            renderHistoryList();
            requestAnimationFrame(() => positionFloatingPanel(historyPanel, btnMore, 'right'));
        }
    });

    // ── Mode & agent (controlled via slash commands) ──────────────────────────
    const toolApprovalPanel = document.getElementById('tool-approval-panel');
    const btnToolApprove   = document.getElementById('btn-tool-approve');
    const btnToolDeny      = document.getElementById('btn-tool-deny');
    const btnMode          = document.getElementById('btn-mode');
    const modesPanel       = document.getElementById('modes-panel');

    let currentMode   = 'auto';
    let currentEffort = 'medium';
    let _pendingToolCallId = null;
    let _pendingPermissionTool = null;  // name of tool awaiting user decision (ask-mode permission)
    const _savedState = vscode.getState() || {};
    // Whitelist persisted target_agent — older builds allowed planner/reviewer/etc.
    // If stale state still holds a defunct agent, snap back to default.
    // Default to 'exploration' because the UI defaults the slash command to
    // /explore; keeping the two in sync avoids the orchestrator being invoked
    // (and then calling route_to_agent -> exploration) when the user already
    // visibly picked Explore.
    const VALID_TARGET_AGENTS = new Set(['auto', 'exploration', 'scoping', 'execution', 'smart_coding']);
    let currentTargetAgent = VALID_TARGET_AGENTS.has(_savedState.targetAgent)
        ? _savedState.targetAgent
        : 'auto';
    if (currentTargetAgent !== _savedState.targetAgent) {
        vscode.setState({ ..._savedState, targetAgent: currentTargetAgent });
    }

    const MODE_LABELS = { ask: 'Ask', execute: 'Edit automatically', auto: 'Auto', plan: 'Plan mode' };
    // Lucide paths — must match SidebarProvider mode-item SVGs; toolbar icons are 16px.
    const MODE_ICONS = {
        auto: '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="m12 3-1.912 5.813a2 2 0 0 1-1.275 1.275L3 12l5.813 1.912a2 2 0 0 1 1.275 1.275L12 21l1.912-5.813a2 2 0 0 1 1.275-1.275L21 12l-5.813-1.912a2 2 0 0 1-1.275-1.275L12 3Z"/><path d="M5 3v4"/><path d="M3 5h4"/><path d="M19 17v4"/><path d="M17 19h4"/></svg>',
        ask: '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M18 12.5V10a2 2 0 0 0-2-2a2 2 0 0 0-2 2v1.4"/><path d="M14 11V9a2 2 0 1 0-4 0v2"/><path d="M10 10.5V5a2 2 0 1 0-4 0v9"/><path d="m7 15-1.76-1.76a2 2 0 0 0-2.83 2.82l3.6 3.6C7.5 21.14 9.2 22 12 22h2a8 8 0 0 0 8-8V7a2 2 0 1 0-4 0v5"/></svg>',
        plan: '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M13 5h8"/><path d="M13 12h8"/><path d="M13 19h8"/><path d="m3 17 2 2 4-4"/><rect width="6" height="6" x="3" y="4" rx="1"/></svg>',
        execute: '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><polyline points="16 18 22 12 16 6"/><polyline points="8 6 2 12 8 18"/></svg>',
    };

    function setMode(mode) {
        currentMode = mode;
        const icon = btnMode.querySelector('.mode-btn-icon');
        const label = btnMode.querySelector('.mode-btn-label');
        if (icon && MODE_ICONS[mode]) { icon.outerHTML = MODE_ICONS[mode].replace('<svg', '<svg class="mode-btn-icon"'); }
        if (label) { label.textContent = MODE_LABELS[mode] || mode; }
        btnMode.className = 'input-tool-btn mode-btn ' + mode;
        // Update input area accent color
        const inputArea = document.getElementById('input-area');
        if (inputArea) {
            inputArea.classList.remove('mode-auto', 'mode-ask', 'mode-plan', 'mode-execute');
            inputArea.classList.add('mode-' + mode);
        }
        // Update checkmarks
        modesPanel.querySelectorAll('.mode-item').forEach(item => {
            const isSelected = item.dataset.mode === mode;
            item.classList.toggle('selected', isSelected);
        });
        vscode.postMessage({ type: 'agent_mode', mode, effort: currentEffort });
        modesPanel.classList.add('hidden');
    }

    setMode('auto');

    btnMode.addEventListener('click', (e) => {
        e.stopPropagation();
        modesPanel.classList.toggle('hidden');
        // Toggle open state on button
        btnMode.classList.toggle('open', !modesPanel.classList.contains('hidden'));
        if (!modesPanel.classList.contains('hidden')) {
            historyPanel.classList.add('hidden');
            keysPanel.classList.add('hidden');
            agentModelsPanel?.classList.add('hidden');
            positionFloatingPanel(modesPanel, btnMode, 'right');
        }
    });

    modesPanel.querySelectorAll('.mode-item').forEach(item => {
        item.addEventListener('click', () => setMode(item.dataset.mode));
    });

    document.addEventListener('click', (e) => {
        if (!modesPanel.contains(e.target) && !btnMode.contains(e.target)) {
            modesPanel.classList.add('hidden');
            btnMode.classList.remove('open');
        }
    });

    window.addEventListener('resize', syncFloatingPanels);
    window.addEventListener('scroll', syncFloatingPanels, true);

    // ── Tool approval (ask-mode permission modal) ─────────────────────────────
    const chkToolRemember = document.getElementById('chk-tool-remember');
    const reasonEl = document.getElementById('tool-approval-reason');

    function _resolveToolApproval(choice) {
        // choice: 'approve' | 'remember' | 'deny'
        const approved = choice !== 'deny';
        const remember = choice === 'remember';
        const reason = (reasonEl && reasonEl.value || '').trim();
        toolApprovalPanel.classList.add('hidden');
        document.removeEventListener('keydown', _toolApprovalKeyHandler, true);

        if (_pendingPermissionTool) {
            vscode.postMessage({
                type: 'tool_approval',
                approved,
                tool: _pendingPermissionTool,
                remember,
                reason,
            });
        } else {
            // Legacy local tool_approval_request path (kept for compatibility).
            vscode.postMessage({ type: 'tool_approval', approved, id: _pendingToolCallId });
        }
        _pendingPermissionTool = null;
        _pendingToolCallId = null;
        if (chkToolRemember) { chkToolRemember.checked = false; }
        if (reasonEl) { reasonEl.value = ''; }
    }

    function _toolApprovalKeyHandler(e) {
        if (toolApprovalPanel.classList.contains('hidden')) { return; }
        // If the reason textbox is focused, let typing flow except for Esc / Cmd+Enter.
        const typingInReason = reasonEl && document.activeElement === reasonEl;
        if (e.key === 'Escape') { e.preventDefault(); _resolveToolApproval('deny'); return; }
        if (typingInReason) {
            if ((e.metaKey || e.ctrlKey) && e.key === 'Enter') {
                e.preventDefault(); _resolveToolApproval('approve');
            }
            return;
        }
        if (e.key === '1') { e.preventDefault(); _resolveToolApproval('approve'); }
        else if (e.key === '2') { e.preventDefault(); _resolveToolApproval('remember'); }
        else if (e.key === '3') { e.preventDefault(); _resolveToolApproval('deny'); }
        else if (e.key === 'Enter') { e.preventDefault(); _resolveToolApproval('approve'); }
    }

    // Wire the new numbered choice buttons
    toolApprovalPanel.querySelectorAll('.tool-approval-choice').forEach(btn => {
        btn.addEventListener('click', () => _resolveToolApproval(btn.dataset.choice || 'approve'));
    });
    // Legacy hidden buttons still trigger approve/deny if anything invokes them.
    if (btnToolApprove) { btnToolApprove.addEventListener('click', () => _resolveToolApproval('approve')); }
    if (btnToolDeny)    { btnToolDeny.addEventListener('click', () => _resolveToolApproval('deny')); }

    /** First line only — multi-line summaries should not show continuation in the permission prompt. */
    function _firstLine(s) {
        if (s == null) { return ''; }
        const t = String(s).trim();
        const i = t.indexOf('\n');
        return i === -1 ? t : t.slice(0, i).trim();
    }

    // Human-readable noun phrase for each permission-gated tool. Keep these
    // short — they go straight into "Allow <noun>?" so the whole prompt fits
    // on one line. Falls back to the tool name with underscores replaced.
    const _TOOL_PERMISSION_NOUNS = {
        search_papers:        'paper search',
        deep_analysis:        'paper analysis',
        deep_analysis_batch:  'batch paper analysis',
        download_and_read:    'paper download',
        write_instructions:   'instructions write',
        search_datasets:      'dataset search',
        read_url:             'URL fetch',
        bash:                 'shell command',
        run_code:             'code run',
        run_bfts:             'BFTS run',
        prepare_bfts:         'BFTS setup',
        write_file:           'file write',
        write_file_binary:    'paper download',
        read_file:            'file read',
        list_files:           'file listing',
        grep_file:            'in-file search',
        grep:                 'workspace search',
    };
    function _permissionNounForTool(tool) {
        if (!tool) { return 'this action'; }
        return _TOOL_PERMISSION_NOUNS[tool] || String(tool).replace(/_/g, ' ');
    }

    function showPermissionRequest(msg) {
        _pendingPermissionTool = msg.tool || '';
        _pendingToolCallId = null;
        if (chkToolRemember) { chkToolRemember.checked = false; }
        if (reasonEl) { reasonEl.value = ''; }

        const titleEl = document.getElementById('tool-approval-title');
        const nameEl  = toolApprovalPanel.querySelector('.tool-approval-name');
        const argsEl  = toolApprovalPanel.querySelector('.tool-approval-args');
        const iconEl  = toolApprovalPanel.querySelector('.tool-approval-icon');
        const rememberLabel = toolApprovalPanel.querySelector('.choice-tool-name');
        // Single-line ask: "Allow paper search?" — the body line that used to
        // explain "Agent wants to call X" is redundant once the title speaks
        // human, so we hide the body row entirely (CSS via the
        // `.tool-approval-permission` modifier).
        if (titleEl) {
            titleEl.textContent = `Allow ${_permissionNounForTool(msg.tool)}?`;
        }
        if (nameEl) {
            nameEl.textContent = '';
            nameEl.classList.remove('tool-approval-primary-arg');
        }
        if (argsEl) { argsEl.textContent = ''; }
        toolApprovalPanel.classList.add('tool-approval-permission');
        if (iconEl) {
            iconEl.innerHTML = '';
        }
        if (rememberLabel) { rememberLabel.textContent = _permissionNounForTool(msg.tool); }

        toolApprovalPanel.classList.remove('hidden');
        document.removeEventListener('keydown', _toolApprovalKeyHandler, true);
        document.addEventListener('keydown', _toolApprovalKeyHandler, true);
        const firstChoice = toolApprovalPanel.querySelector('.tool-approval-choice');
        if (firstChoice) { firstChoice.focus(); }
        scrollBottom();
    }

    function showToolApproval(tool, args, callId) {
        _pendingToolCallId = callId;
        _pendingPermissionTool = null;
        if (chkToolRemember) { chkToolRemember.checked = false; }
        if (reasonEl) { reasonEl.value = ''; }
        const svgIcons = {
            read_file: '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M15 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V7Z"/><path d="M14 2v4a2 2 0 0 0 2 2h4"/></svg>',
            write_file: '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M12 3H5a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h14a2 2 0 0 0 2-2v-7"/><path d="M18.375 2.625a1 1 0 0 1 3 3l-9.013 9.014a2 2 0 0 1-.853.505l-2.873.84a.5.5 0 0 1-.62-.62l.84-2.873a2 2 0 0 1 .506-.852z"/></svg>',
            bash: '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><polyline points="4 17 10 11 4 5"/><line x1="12" y1="19" x2="20" y2="19"/></svg>',
            grep: '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><circle cx="11" cy="11" r="8"/><line x1="21" y1="21" x2="16.65" y2="16.65"/></svg>',
        };
        const iconSvg = svgIcons[tool] || '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="3"/><path d="M19.4 15a1.65 1.65 0 0 0 .33 1.82l.06.06a2 2 0 0 1 0 2.83 2 2 0 0 1-2.83 0l-.06-.06a1.65 1.65 0 0 0-1.82-.33 1.65 1.65 0 0 0-1 1.51V21a2 2 0 0 1-2 2 2 2 0 0 1-2-2v-.09A1.65 1.65 0 0 0 9 19.4a1.65 1.65 0 0 0-1.82.33l-.06.06a2 2 0 0 1-2.83 0 2 2 0 0 1 0-2.83l.06-.06A1.65 1.65 0 0 0 4.68 15a1.65 1.65 0 0 0-1.51-1H3a2 2 0 0 1-2-2 2 2 0 0 1 2-2h.09A1.65 1.65 0 0 0 4.6 9a1.65 1.65 0 0 0-.33-1.82l-.06-.06a2 2 0 0 1 0-2.83 2 2 0 0 1 2.83 0l.06.06A1.65 1.65 0 0 0 9 4.68a1.65 1.65 0 0 0 1-1.51V3a2 2 0 0 1 2-2 2 2 0 0 1 2 2v.09a1.65 1.65 0 0 0 1 1.51 1.65 1.65 0 0 0 1.82-.33l.06-.06a2 2 0 0 1 2.83 0 2 2 0 0 1 0 2.83l-.06.06a1.65 1.65 0 0 0-.33 1.82V9a1.65 1.65 0 0 0 1.51 1H21a2 2 0 0 1 2 2 2 2 0 0 1-2 2h-.09a1.65 1.65 0 0 0-1.51 1z"/></svg>';
        let argPreview = args;
        try {
            const parsed = JSON.parse(args);
            argPreview = parsed.command || parsed.path || parsed.pattern || args;
        } catch (_) {}

        toolApprovalPanel.classList.remove('tool-approval-permission');
        // Reset the title — without this, an ask-mode prompt that follows a
        // permission-mode prompt would still show the previous "Allow X?"
        // string. Stays generic for ask-mode since the body box already
        // displays the tool + args.
        const titleEl = document.getElementById('tool-approval-title');
        if (titleEl) { titleEl.textContent = 'Allow this tool call?'; }
        const legacyIconEl = toolApprovalPanel.querySelector('.tool-approval-icon');
        if (legacyIconEl) {
            legacyIconEl.style.display = '';
            legacyIconEl.innerHTML = iconSvg;
        }
        const legacyName = toolApprovalPanel.querySelector('.tool-approval-name');
        if (legacyName) {
            legacyName.textContent = tool;
            legacyName.classList.remove('tool-approval-primary-arg');
        }
        const legacyArgs = toolApprovalPanel.querySelector('.tool-approval-args');
        if (legacyArgs) { legacyArgs.textContent = String(argPreview).slice(0, 2000); }
        toolApprovalPanel.classList.remove('hidden');
        document.removeEventListener('keydown', _toolApprovalKeyHandler, true);
        document.addEventListener('keydown', _toolApprovalKeyHandler, true);
        const firstChoiceAsk = toolApprovalPanel.querySelector('.tool-approval-choice');
        if (firstChoiceAsk) { firstChoiceAsk.focus(); }
        scrollBottom();
    }

    // ── Keys panel ────────────────────────────────────────────────────────────
    btnKeys.addEventListener('click', () => {
        moreMenu?.classList.add('hidden');
        hideTokenLimitPopup();
        keysPanel.classList.toggle('hidden');
        if (!keysPanel.classList.contains('hidden')) {
            historyPanel.classList.add('hidden');
            agentModelsPanel?.classList.add('hidden');
            showKeysStatus('');
            vscode.postMessage({ type: 'load_keys' });
            requestAnimationFrame(() => positionFloatingPanel(keysPanel, btnMore, 'right'));
        }
    });

    // ── Agent Models panel ────────────────────────────────────────────────────
    // Source of truth lives in the extension host's globalState (so it
    // survives across new webview instances — opening a new chat tab used
    // to reset the picker because per-webview vscode.getState() doesn't
    // share across instances). Backend gets a copy on every send.
    // Single model applies to every agent. `_currentAgentModels()` still
    // One model applies to all agents in the session. The backend reads
    // model_overrides keyed by agent name; we set every known agent name
    // plus a _global sentinel that the recommender/infra helpers fall back to.
    let _currentModel = DEFAULT_MODEL;
    function _currentAgentModels() {
        return {
            // New LeadAgent architecture
            lead: _currentModel,
            search_sub: _currentModel,
            analyze_sub: _currentModel,
            writer_sub: _currentModel,
            // Legacy aliases (old extension state / direct-agent links)
            scoping: _currentModel,
            exploration: _currentModel,
            orchestrator: _currentModel,
            // Global sentinel — infra helpers (recommender, rerank, etc.)
            // read this when no per-agent key matches
            _global: _currentModel,
        };
    }
    function _updateModelButtonLabel() {
        if (modelBtnLabel) { modelBtnLabel.textContent = _currentModel; }
    }
    function _markSelectedModelItem() {
        if (!modelPanel) { return; }
        modelPanel.querySelectorAll('.mode-item[data-model]').forEach(item => {
            item.classList.toggle('selected', item.getAttribute('data-model') === _currentModel);
        });
    }
    function _setModel(model, opts) {
        const persist = !opts || opts.persist !== false;
        const normalized = (model || '').trim() || DEFAULT_MODEL;
        if (normalized === _currentModel && !opts?.force) { return; }
        _currentModel = normalized;
        _updateModelButtonLabel();
        _markSelectedModelItem();
        if (persist) {
            // Backend stores the per-agent override map; we send the same
            // model under all three keys so a future surface that reads
            // session.state["model_overrides"] sees a complete map.
            vscode.postMessage({ type: 'save_agent_models', overrides: _currentAgentModels() });
        }
    }
    // Ask the extension for the persisted choice on startup.
    vscode.postMessage({ type: 'load_agent_models' });
    if (btnModel && modelPanel) {
        btnModel.addEventListener('click', (e) => {
            e.stopPropagation();
            modelPanel.classList.toggle('hidden');
            btnModel.classList.toggle('open', !modelPanel.classList.contains('hidden'));
            if (!modelPanel.classList.contains('hidden')) {
                modesPanel?.classList.add('hidden');
                btnMode?.classList.remove('open');
                _markSelectedModelItem();
                requestAnimationFrame(() => positionFloatingPanel(modelPanel, btnModel, 'right'));
            }
        });
        modelPanel.querySelectorAll('.mode-item[data-model]').forEach(item => {
            item.addEventListener('click', () => {
                const m = item.getAttribute('data-model') || DEFAULT_MODEL;
                _setModel(m);
                modelPanel.classList.add('hidden');
                btnModel.classList.remove('open');
            });
        });
        document.addEventListener('click', (e) => {
            if (!modelPanel.contains(e.target) && !btnModel.contains(e.target)) {
                modelPanel.classList.add('hidden');
                btnModel.classList.remove('open');
            }
        });
    }
    _updateModelButtonLabel();
    _markSelectedModelItem();

    // ── Panel close buttons ───────────────────────────────────────────────────
    document.querySelectorAll('.panel-close-btn').forEach(btn => {
        btn.addEventListener('click', () => {
            const panelId = btn.getAttribute('data-panel');
            if (panelId) {
                document.getElementById(panelId)?.classList.add('hidden');
            }
        });
    });

    function _onKeysModeToggleUi() {
        showKeysStatus('');
        if (!keysPanel.classList.contains('hidden')) {
            requestAnimationFrame(() => positionFloatingPanel(keysPanel, btnMore, 'right'));
        }
    }

    keysTogglePlatform?.addEventListener('click', () => {
        setKeysMode('platform');
        _onKeysModeToggleUi();
    });
    keysToggleOwn?.addEventListener('click', () => {
        setKeysMode('own');
        _onKeysModeToggleUi();
    });

    btnSaveKeys.addEventListener('click', () => {
        const usePlatform = getKeysMode() === 'platform';
        const anthropic = keyAnthropic.value.trim();
        const openai = keyOpenAI.value.trim();
        const s2 = keyS2.value.trim();
        // Allow per-provider BYOK: at least one key is enough. The backend
        // stores what's provided; missing-provider errors surface as a
        // clean popup at LLM call time. Asking users to fill all three was
        // a footgun — most people only have OpenAI or only have Anthropic.
        if (!usePlatform && !anthropic && !openai && !s2) {
            showKeysStatus('Enter at least one API key, or use platform keys.', 'error');
            return;
        }
        vscode.postMessage({
            type: 'save_keys',
            use_platform_keys: usePlatform,
            anthropic_api_key: anthropic,
            openai_api_key:    openai,
            s2_api_key:        s2,
        });
    });

    // ── @ file picker ─────────────────────────────────────────────────────────
    const filePicker      = document.getElementById('file-picker');
    const fileSearchInput = document.getElementById('file-search-input');
    const filePickerList  = document.getElementById('file-picker-list');
    const fileChipsEl     = document.getElementById('file-chips');

    let _allFiles      = [];     // full workspace file list (fetched at boot + on @)
    let _selectedFiles = [];     // list of selected relative paths
    let _atActive      = false;  // is @ picker open?
    let _atStart       = -1;     // cursor position where @ was typed (reserved for inline replace)
    let _focusedIdx    = -1;     // keyboard navigation index

    // Indexes built from _allFiles for fast lookup. Rebuilt whenever the host
    // sends a fresh files_list event. Used by the inline-prose linkifier so
    // we never render a clickable file pill for a path that doesn't exist.
    let _filesByPath     = new Set();   // exact relative paths
    let _filesByBasename = new Set();   // basename only (e.g. "instructions.md")
    function _rebuildFileIndex() {
        _filesByPath = new Set(_allFiles);
        _filesByBasename = new Set(_allFiles.map(f => f.split('/').pop()));
    }
    function _isKnownWorkspaceFile(path) {
        if (!path) { return false; }
        const p = String(path).replace(/^\.\//, '');
        if (_filesByPath.has(p)) { return true; }
        // Match by basename so the agent saying "see instructions.md" still
        // resolves when the actual file lives at ".noteweave/instructions.md".
        const base = p.split('/').pop();
        if (base && _filesByBasename.has(base)) { return true; }
        return false;
    }
    // Eagerly fetch the workspace file list at boot so links are gated even
    // before the user types `@` to open the picker.
    vscode.postMessage({ type: 'list_files_request' });

    function openFilePicker() {
        _atActive = true;
        _focusedIdx = -1;
        keysPanel?.classList.add('hidden');
        historyPanel?.classList.add('hidden');
        agentModelsPanel?.classList.add('hidden');
        filePicker.classList.remove('hidden');
        btnAttach?.classList.add('open');
        fileSearchInput.value = '';
        renderFilePickerList('');
        // request file list if not yet loaded
        if (_allFiles.length === 0) {
            vscode.postMessage({ type: 'list_files_request' });
        }
        setTimeout(() => fileSearchInput.focus(), 0);
    }

    function closeFilePicker() {
        _atActive = false;
        filePicker.classList.add('hidden');
        btnAttach?.classList.remove('open');
        inputEl.focus();
    }

    const filePickerCloseBtn = document.getElementById('file-picker-close');
    if (filePickerCloseBtn) {
        filePickerCloseBtn.addEventListener('click', (e) => {
            e.preventDefault();
            e.stopPropagation();
            closeFilePicker();
        });
    }

    function triggerAtFilePicker() {
        const start = inputEl.selectionStart ?? inputEl.value.length;
        const end = inputEl.selectionEnd ?? start;
        const value = inputEl.value;
        const nextValue = `${value.slice(0, start)}@${value.slice(end)}`;

        inputEl.value = nextValue;
        _atStart = start;
        inputEl.focus();
        inputEl.setSelectionRange(start + 1, start + 1);
        inputEl.style.height = 'auto';
        inputEl.style.height = inputEl.scrollHeight + 'px';
        updateSendBtn();
        openFilePicker();
    }

    function renderFilePickerList(filter) {
        const q = filter.toLowerCase();
        const filtered = _allFiles.filter(f => !q || f.toLowerCase().includes(q)).slice(0, 80);
        filePickerList.innerHTML = '';
        if (_allFiles.length === 0) {
            filePickerList.innerHTML = '<div class="file-picker-empty">Loading files…</div>';
            return;
        }
        if (filtered.length === 0) {
            filePickerList.innerHTML = '<div class="file-picker-empty">No matching files</div>';
            return;
        }
        filtered.forEach((f) => {
            const item = document.createElement('div');
            item.className = 'file-picker-item' + (_selectedFiles.includes(f) ? ' selected' : '');
            item.dataset.path = f;
            const parts = f.split('/');
            const name  = parts.pop();
            const dir   = parts.join('/');
            item.innerHTML = `<span class="fp-icon">${_iconForFile(f, 14)}</span>
                <span class="fp-name">
                  ${escapeHtml(name)}<span class="fp-dir"> ${escapeHtml(dir)}</span>
                </span>`;
            item.dataset.nwTip = f;
            item.setAttribute('data-nw-tip-wrap', '');
            item.addEventListener('click', () => toggleFileSelection(f));
            filePickerList.appendChild(item);
        });
    }

    function toggleFileSelection(path) {
        const idx = _selectedFiles.indexOf(path);
        if (idx === -1) {
            _selectedFiles.push(path);
        } else {
            _selectedFiles.splice(idx, 1);
        }
        renderFilePickerList(fileSearchInput.value);
        renderFileChips();
        updateSendBtn();
    }

    function renderFileChips() {
        fileChipsEl.innerHTML = '';
        if (_selectedFiles.length === 0) {
            fileChipsEl.classList.add('hidden');
            return;
        }
        fileChipsEl.classList.remove('hidden');
        _selectedFiles.forEach(path => {
            const chip = document.createElement('div');
            chip.className = 'file-chip';
            const name = path.split('/').pop();
            chip.innerHTML = `<span class="fp-icon">${_iconForFile(path, 10)}</span>
                <span class="file-chip-name">${escapeHtml(name)}</span>
                <button type="button" class="file-chip-remove" aria-label="Remove attachment"><svg width="10" height="10" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M18 6 6 18"/><path d="m6 6 12 12"/></svg></button>`;
            chip.querySelector('.file-chip-remove').addEventListener('click', () => {
                _selectedFiles = _selectedFiles.filter(p => p !== path);
                renderFileChips();
            });
            fileChipsEl.appendChild(chip);
        });
    }

    // Detect @ in textarea
    inputEl.addEventListener('keydown', (e) => {
        if (_atActive) {
            if (e.key === 'Escape') { e.preventDefault(); closeFilePicker(); return; }
            if (e.key === 'Enter') { e.preventDefault(); closeFilePicker(); return; }
            // let search input handle typing — we forward to it
        }
    });

    inputEl.addEventListener('input', () => {
        const val  = inputEl.value;
        const pos  = inputEl.selectionStart;
        // detect freshly typed @
        if (val[pos - 1] === '@') {
            _atStart = pos - 1;
            openFilePicker();
        }
        // Toggle send button disabled state
        updateSendBtn();
    });

    fileSearchInput.addEventListener('input', () => {
        renderFilePickerList(fileSearchInput.value);
    });

    fileSearchInput.addEventListener('keydown', (e) => {
        if (e.key === 'Escape') { closeFilePicker(); }
        if (e.key === 'Enter') {
            const focused = filePickerList.querySelector('.file-picker-item.focused');
            if (focused) { toggleFileSelection(focused.dataset.path); }
            else { closeFilePicker(); }
        }
        if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
            const items = [...filePickerList.querySelectorAll('.file-picker-item')];
            items.forEach(i => i.classList.remove('focused'));
            _focusedIdx = e.key === 'ArrowDown'
                ? Math.min(_focusedIdx + 1, items.length - 1)
                : Math.max(_focusedIdx - 1, 0);
            if (items[_focusedIdx]) {
                items[_focusedIdx].classList.add('focused');
                items[_focusedIdx].scrollIntoView({ block: 'nearest' });
            }
            e.preventDefault();
        }
    });

    // Close picker when clicking outside
    document.addEventListener('click', (e) => {
        if (_atActive && !filePicker.contains(e.target) && e.target !== inputEl && e.target !== btnAttach && !btnAttach?.contains?.(e.target)) {
            closeFilePicker();
        }
    });

    // Receive file list from extension host
    // (handled in the message switch below — case 'files_list')

    // ── Tell the extension host we're ready ───────────────────────────────────
    vscode.postMessage({ type: 'ready' });

    // ── Send button / Enter key ───────────────────────────────────────────────
    function sendMessage() {
        if (viewingHistory) { return; }
        const text = inputEl.value.trim();
        if (!text && _selectedFiles.length === 0) { return; }
        closeFilePicker();

        // New user turn → clear any plan-card pointer from the previous turn.
        // Without this, a `plan` event in this turn would replace the LAST
        // turn's plan card. We only want in-turn replacement.
        _currentPlanBlock = null;
        _currentPlanItems = [];


        // If agent asked ask_user, route as answer
        if (_waitingForAnswer) {
            appendUserMessage(text);
            vscode.postMessage({ type: 'user_answer', text });
            inputEl.value = '';
            _waitingForAnswer = false;
            sendBtn.disabled = true;
            setStatus('thinking', 'active');
            showTypingIndicator();
            return;
        }

        // Show file chips in the user message preview
        const attachedFiles = _selectedFiles.slice();
        appendUserMessage(text, { files: attachedFiles });
        // If the user is continuing a reopened disk chat, prepend the stored
        // transcript to the outgoing message ONCE so the agent has context.
        // After this turn the session has its own Redis-backed history and we
        // drop the prefix. The visible user bubble stays clean (text only).
        let outgoingText = text;
        if (_pendingContinuationContext) {
            outgoingText = `${_pendingContinuationContext}\n\n${text}`;
            _pendingContinuationContext = null;
        }
        vscode.postMessage({
            type: 'userMessage',
            text: outgoingText,
            mode:          currentMode,
            effort:        currentEffort,
            target_agent:  currentTargetAgent,
            context_files: _selectedFiles.slice(),
            model_overrides: _currentAgentModels(),
        });
        inputEl.value = '';
        _selectedFiles = [];
        renderFileChips();
        // Fresh dedup state for the new run so ask_user questions from a previous
        // run with identical text are not silently swallowed.
        _lastAskUserQuestion = '';
        sendBtn.disabled = true;
        setStatus('thinking', 'active');
        showTypingIndicator();
    }

    // Send button doubles as stop button when pipeline is active.
    // Any click stops the current run; if there is text, sendMessage()
    // will then start a fresh pipeline.
    sendBtn.addEventListener('click', () => {
        if (_pipelineActive) {
            const hasText = inputEl.value.trim().length > 0;
            _pendingNoteweaveEventKey = 'pipeline-stopped';
            vscode.postMessage({ type: 'stop_pipeline' });
            _setPipelineActive(false);
            setStatus('stopped', 'error');
            // CRITICAL: clear the "waiting for ask_user answer" flag.
            // If the agent was paused on an ask_user when the user stopped
            // it, that question is now dead — the worker is gone. Without
            // this reset the NEXT message would be misrouted as an answer
            // to the dead question, get pushed into a Redis queue with no
            // listener, and silently disappear.
            _waitingForAnswer = false;
            _lastAskUserQuestion = '';
            if (hasText) {
                sendMessage();            // fresh run after stopping
            }
        } else {
            sendMessage();
        }
    });

    // + button opens file picker
    if (btnAttach) {
        btnAttach.addEventListener('click', (e) => {
            e.preventDefault();
            e.stopPropagation();
            triggerAtFilePicker();
        });
    }

    // / button toggles slash command menu
    const slashMenu = document.getElementById('slash-menu');
    const _agentToSlashCmd = {
        auto: '/auto', exploration: '/explore', execution: '/execution',
        smart_coding: '/coding',
    };
    let currentSlashCmd = _agentToSlashCmd[currentTargetAgent] ?? '/auto';
    if (btnSlash && slashMenu) {
        btnSlash.addEventListener('click', (e) => {
            e.stopPropagation();
            slashMenu.classList.toggle('hidden');
            // Toggle open state on button
            btnSlash.classList.toggle('open', !slashMenu.classList.contains('hidden'));
            if (!slashMenu.classList.contains('hidden')) {
                keysPanel?.classList.add('hidden');
                historyPanel?.classList.add('hidden');
                agentModelsPanel?.classList.add('hidden');
                positionFloatingPanel(slashMenu, btnSlash, 'left');
            }
        });

        // Close slash menu when clicking outside
        document.addEventListener('click', (e) => {
            if (!slashMenu.classList.contains('hidden')) {
                if (!btnSlash.contains(e.target) && !slashMenu.contains(e.target)) {
                    slashMenu.classList.add('hidden');
                    btnSlash.classList.remove('open');
                }
            }
        });

        function setSlashCmd(cmd) {
            currentSlashCmd = cmd;
            // Update button icon + label from selected menu item
            const selectedItem = slashMenu.querySelector(`.slash-item[data-cmd="${cmd}"]`);
            const iconWrap = btnSlash.querySelector('.slash-btn-icon');
            const label = btnSlash.querySelector('.slash-label');
            if (selectedItem) {
                const icon = selectedItem.querySelector('.slash-icon');
                const cmdLabel = selectedItem.querySelector('.slash-cmd');
                if (iconWrap && icon) { iconWrap.innerHTML = icon.innerHTML; }
                if (label && cmdLabel) { label.textContent = cmdLabel.textContent || ''; }
            } else if (label) {
                const raw = cmd.replace(/^\//, '');
                label.textContent = raw.charAt(0).toUpperCase() + raw.slice(1);
            }
            // Update selected state in menu
            slashMenu.querySelectorAll('.slash-item').forEach(el => {
                el.classList.toggle('selected', el.dataset.cmd === cmd);
            });
            // Update placeholder text based on mode
            const placeholders = {
                '/auto':       'Ask anything — an agent will be picked automatically for your task…',
                '/scope':      'Describe your research goal — I\'ll ask a few clarifying questions…',
                '/explore':    'Search papers, analyze, or plan research…',
                '/execution':  'Run experiments, code, or refine implementation…',
                '/coding':     'Describe your ML experiment — will plan, generate code, ask approval, then run…',
            };
            inputEl.placeholder = placeholders[cmd] || 'Scope, Explore, Execute…';
        }

        slashMenu.querySelectorAll('.slash-item').forEach(item => {
            item.addEventListener('click', () => {
                const cmd = item.dataset.cmd;
                slashMenu.classList.add('hidden');
                btnSlash.classList.remove('open');

                if (cmd === '/clear') {
                    messagesEl.innerHTML = '';
                    // Re-add welcome screen
                    messagesEl.innerHTML = welcomeScreenMarkup();
                    _resetToolStreamBundleRef();
                    currentSessionMsgs = [];
                    clearPaperTray();
                    clearCtxMeter();
                    inputEl.focus();
                    return;
                }

                if (cmd === '/status') {
                    // Show status inline
                    inputEl.value = 'Show me the current pipeline status and what has been completed so far';
                    inputEl.focus();
                    updateSendBtn();
                    return;
                }

                // For pipeline commands, set as current and map to agent
                const agentMap = {
                    '/auto':       { agent: 'auto',         text: '' },
                    '/scope':      { agent: 'scoping',      text: '' },
                    '/explore':    { agent: 'exploration',  text: '' },
                    '/execution':  { agent: 'execution',    text: '' },
                    '/coding':     { agent: 'smart_coding', text: '' },
                };
                const mapping = agentMap[cmd];
                if (mapping) {
                    setSlashCmd(cmd);
                    currentTargetAgent = mapping.agent;
                    vscode.setState({ ...(vscode.getState() || {}), targetAgent: currentTargetAgent });
                    // Preserve the user's draft when switching agents mid-compose.
                    // Only seed `mapping.text` if the input is empty AND the
                    // mapping actually carries seed text (currently none do).
                    if (mapping.text && !inputEl.value) {
                        inputEl.value = mapping.text;
                    }
                    inputEl.focus();
                }
            });
        });

        setSlashCmd(currentSlashCmd);

    }

    function _setPipelineActive(active) {
        _pipelineActive = active;
        // Toggle send button icon between ↑ (send) and ■ (stop)
        if (active) {
            sendBtn.innerHTML = '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><rect x="6" y="6" width="12" height="12" rx="1"/></svg>';
            sendBtn.dataset.nwTip = 'Stop';
            sendBtn.setAttribute('aria-label', 'Stop');
            sendBtn.classList.add('stop-active');
            sendBtn.disabled = false;
        } else {
            sendBtn.innerHTML = '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="m5 12 7-7 7 7"/><path d="M12 19V5"/></svg>';
            sendBtn.dataset.nwTip = 'Send';
            sendBtn.setAttribute('aria-label', 'Send');
            sendBtn.classList.remove('stop-active');
            updateSendBtn();
        }
    }

    function updateSendBtn() {
        if (_pipelineActive) return; // stop button always enabled
        const hasText  = inputEl.value.trim().length > 0;
        const hasFiles = _selectedFiles && _selectedFiles.length > 0;
        sendBtn.disabled = !(hasText || hasFiles);
    }

    inputEl.addEventListener('keydown', (e) => {
        if (e.key === 'Enter' && !e.shiftKey) {
            e.preventDefault();
            sendMessage();
        }
    });

    // ── Review buttons ────────────────────────────────────────────────────────
    approveBtn.addEventListener('click', () => {
        reviewPanel.classList.add('hidden');
        vscode.postMessage({ type: 'approve' });
        appendSystemMessage('Session approved. Finishing up…');
    });

    cycleBtn.addEventListener('click', () => {
        reviewPanel.classList.add('hidden');
        vscode.postMessage({ type: 'cycle' });
        appendSystemMessage('Starting a new research cycle…');
    });

    // ── Messages from the extension host ─────────────────────────────────────
    let _isRestoring = false;  // true while replaying stored messages after webview recreation

    window.addEventListener('message', (event) => {
        const msg = event.data;

        switch (msg.type) {
            // Handle chat history restoration after webview is recreated (e.g., tab switch)
            case 'restore_start':
                _isRestoring = true;
                // Clear any existing content before restoration
                messagesEl.innerHTML = '';
                _resetToolStreamBundleRef();
                _currentGroup = null;
                _currentGroupContent = null;
                currentStreamMsg = null;
                resetNoteweaveEventDedup();
                _waitingForAnswer = false;
                _typingIndicatorEl = null;
                _lastAskUserQuestion = '';
                clearPaperTray();
                clearCtxMeter();
                break;

            case 'restore_end':
                _isRestoring = false;
                // Scroll to bottom after restoration
                messagesEl.scrollTop = messagesEl.scrollHeight;
                break;

            // Restore user messages during chat history restoration
            case 'user_message':
                appendUserMessage(msg.text, { store: false });
                break;

            case 'session_choice_needed':
                showSessionChoice();
                break;

            case 'session_snapshot': {
                _pipelineActive = !!msg.pipeline_active;
                hideTypingIndicator();
                // Backend publishes title in the snapshot so reconnects pick
                // up the existing chat title without a fresh LLM call.
                if (typeof msg.title === 'string') {
                    setChatTitle(msg.title);
                }
                // Re-sync mode to backend on every fresh session connect so
                // plan/ask mode is preserved across session switches.
                // Only send if non-default (auto) to avoid no-op traffic.
                if (currentMode && currentMode !== 'auto' && !msg.pipeline_active) {
                    vscode.postMessage({ type: 'agent_mode', mode: currentMode });
                }

                if (msg.pending_input?.kind === 'ask_user') {
                    _waitingForAnswer = true;
                    _lastAskUserQuestion = msg.pending_input.question || _lastAskUserQuestion;
                    sendBtn.disabled = false;
                    inputEl.focus();
                    setStatus('waiting', 'waiting for answer');
                } else if (_pipelineActive) {
                    _waitingForAnswer = false;
                    // Keep the button enabled — it's the dual-mode stop /
                    // interject control while a pipeline is running.
                    sendBtn.disabled = false;
                    setStatus(msg.current_agent || 'active', 'active');
                } else if (msg.status === 'done') {
                    _waitingForAnswer = false;
                    sendBtn.disabled = false;
                    setStatus('done', 'done');
                } else {
                    _waitingForAnswer = false;
                    sendBtn.disabled = false;
                    setStatus('ready', 'connected');
                }
                break;
            }

            case 'keys_loaded':
                const usePlatformKeys = _forceOwnKeysMode ? false : !!msg.use_platform_keys;
                setKeysMode(usePlatformKeys ? 'platform' : 'own');
                keyAnthropic.value = '';
                keyOpenAI.value = '';
                keyS2.value = '';
                keyAnthropic.placeholder = msg.anthropic_api_key ? '••••••••  (saved)' : 'sk-ant-…';
                keyOpenAI.placeholder = msg.openai_api_key ? '••••••••  (saved)' : 'sk-…';
                keyS2.placeholder = msg.s2_api_key ? '••••••••  (saved)' : 'API key';
                _forceOwnKeysMode = false;
                showKeysStatus('');
                break;

            case 'keys_saved': {
                showKeysStatus('Saved', 'success');
                keysPanel.classList.add('hidden');
                setTimeout(() => { showKeysStatus(''); }, 2000);
                break;
            }

            case 'agent_models_loaded': {
                // Extension pushed the persisted overrides from globalState.
                // The old shape had per-agent entries; we just need any one
                // of them since the user now picks one model for everything.
                // Prefer `exploration` (most representative), fall back to
                // scoping, then orchestrator, then default.
                const stored = (msg.overrides && typeof msg.overrides === 'object') ? msg.overrides : {};
                const picked = stored.exploration || stored.scoping || stored.orchestrator || DEFAULT_MODEL;
                _setModel(picked, { persist: false, force: true });
                break;
            }

            case 'agent_models_saved': {
                // No-op — auto-save fires on every pick, no toast needed.
                break;
            }

            case 'keys_error': {
                showKeysStatus(msg.message || 'Fill API keys', 'error');
                break;
            }

            case 'agent_switch': {
                hideTypingIndicator();
                finalizeStream();
                setAgent(msg.agent);
                // Don't show inline banner — the header badge is sufficient
                // But still create a new group so subsequent messages are grouped
                if (_currentGroup) { _currentGroup.classList.add('done'); }
                if (_currentSwitchRow) { _currentSwitchRow.classList.remove('streaming'); }

                const group = document.createElement('div');
                group.className = 'agent-group';
                group.dataset.agent = msg.agent;
                const content = document.createElement('div');
                content.className = 'agent-group-content';
                group.appendChild(content);
                messagesEl.appendChild(group);

                _currentGroup = group;
                _currentGroupContent = content;
                _currentSwitchRow = null;

                setStatus(msg.agent, 'active');
                // Always show the typing indicator inside the new agent group.
                // The hand-off from orchestrator → exploration can take several
                // seconds (route_to_agent → child agent boot → first LLM call).
                // Without an indicator here, the previous agent's reply just
                // sits there silently — looks like a hang. The indicator is
                // torn down automatically when the next agent's first stream /
                // thought / action arrives (see appendStream, thought handler).
                showTypingIndicator();
                break;
            }

            case 'stream':
                appendStream(msg.agent, msg.text);
                break;

            case 'system':
                appendSystemMessage(msg.text || '');
                break;

            case 'paper_progress':
                handlePaperProgress(msg);
                break;

            case 'context_usage':
                handleContextUsage(msg);
                break;

            case 'thought': {
                // Extract Thought and Action lines
                const lines = (msg.text || '').split('\n');
                let thoughtText = '';
                let actionText = '';
                for (const line of lines) {
                    const t = line.trim();
                    if (t.startsWith('Thought:')) {
                        thoughtText = t.replace('Thought:', '').trim();
                    } else if (t.startsWith('Action:')) {
                        actionText = t.replace('Action:', '').trim();
                    }
                }
                // If no Thought: prefix found, use the full text as thought
                if (!thoughtText && !actionText && msg.text) {
                    thoughtText = msg.text.trim();
                }

                // Skip rendering entirely for ask_user / ask_user_batch — the
                // action block (question / questionnaire) is the visual itself.
                // BUT: don't tear down the typing indicator either. The
                // questionnaire arrives a few hundred ms after this thought,
                // and tearing the indicator down here leaves a blank gap. Let
                // it keep rotating; the questionnaire-render path will hide
                // it when the form is actually on screen.
                if (actionText === 'ask_user' || actionText === 'ask_user_batch') { break; }

                if (thoughtText) {
                    // Keep the waiting / streaming shell: inject thought into the same card
                    // the stream will fill, instead of finalizeStream() nuking an empty bubble.
                    if (currentStreamMsg && _isStreamLiveEmpty(currentStreamMsg)) {
                        injectThoughtIntoStreamCard(thoughtText);
                    } else {
                        hideTypingIndicator();
                        finalizeStream();
                        const div = document.createElement('div');
                        div.className = 'msg nw-response';
                        div.innerHTML = `<div class="msg-body formatted-answer">${renderAssistantAnswer(thoughtText)}</div>`;
                        renderPendingKatex(div);
                        _groupAppend(div);
                        _lastThoughtDiv = div;
                    }
                    _pushSessionMsg({ type: 'thought', agent: msg.agent || '', text: thoughtText });
                }

                scrollBottom({ instant: true });
                break;
            }

            case 'action': {
                // For ask_user / ask_user_batch we defer hiding the typing
                // indicator until AFTER the question/form is on screen —
                // otherwise there's a visible blank gap (thought arrives, we
                // tear down the indicator, then ~200ms later the form
                // renders). For all other tool calls, hide immediately as
                // before.
                const isAskTool = msg.tool === 'ask_user' || msg.tool === 'ask_user_batch';
                if (!isAskTool) {
                    hideTypingIndicator();
                    finalizeStream();
                }
                if (msg.tool === 'ask_user') {
                    const question = msg.args?.question || '';
                    // Deduplicate consecutive identical ask_user questions
                    if (question === _lastAskUserQuestion) { break; }
                    _lastAskUserQuestion = question;
                    // Remove the preceding thought div since ask_user shows the question itself
                    if (_lastThoughtDiv) {
                        _lastThoughtDiv.remove();
                        _lastThoughtDiv = null;
                    }
                    // Show question prominently + enable input
                    const qDiv = document.createElement('div');
                    qDiv.className = 'msg nw-response';
                    qDiv.innerHTML = `<div class="msg-body formatted-answer"><div class="answer-content">${renderFormattedMessage(question)}</div></div>`;
                    renderPendingKatex(qDiv);
                    // Render option chips if provided (e.g. approve/edit/cancel for plan gate)
                    const options = msg.args?.options;
                    if (Array.isArray(options) && options.length) {
                        const chipsDiv = document.createElement('div');
                        chipsDiv.className = 'ask-user-options';
                        chipsDiv.style.cssText = 'display:flex;gap:6px;flex-wrap:wrap;padding:6px 0 0 36px;';
                        options.forEach(opt => {
                            const btn = document.createElement('button');
                            btn.className = 'option-chip';
                            btn.textContent = opt;
                            btn.style.cssText = 'padding:4px 12px;border-radius:6px;border:1px solid var(--vscode-button-border,#555);background:var(--vscode-button-secondaryBackground);color:var(--vscode-button-secondaryForeground);cursor:pointer;font-size:12px;';
                            btn.addEventListener('click', () => {
                                inputEl.value = opt;
                                sendMessage();
                            });
                            chipsDiv.appendChild(btn);
                        });
                        qDiv.appendChild(chipsDiv);
                    }
                    if (_currentGroupContent) {
                        _currentGroupContent.appendChild(qDiv);
                    } else {
                        messagesEl.appendChild(qDiv);
                    }
                    // Tear down the deferred typing indicator now that the
                    // question is on screen — eliminates the visible gap.
                    hideTypingIndicator();
                    finalizeStream();
                    sendBtn.disabled = false;
                    inputEl.focus();
                    setStatus('waiting', 'waiting for answer');
                    _waitingForAnswer = true;
                } else if (msg.tool === 'ask_user_batch') {
                    // Multi-question form — render as a single questionnaire
                    // card. The whole form is submitted as one user_answer
                    // event (JSON-stringified dict keyed by question id).
                    if (_lastThoughtDiv) {
                        _lastThoughtDiv.remove();
                        _lastThoughtDiv = null;
                    }
                    renderQuestionnaireCard(msg.args || {});
                    _pushSessionMsg({ type: 'questionnaire', args: msg.args || {} });
                    // renderQuestionnaireCard now tears down the typing
                    // indicator + finalizes the stream itself, AFTER the
                    // form is in the DOM. No need to repeat here.
                    setStatus('waiting', 'waiting for answer');
                    // Don't set _waitingForAnswer — typing in the chat input
                    // would route as a free-form ask_user reply. The card has
                    // its own Submit button that wraps the answers and sends.
                } else if (msg.tool === 'plan') {
                    renderPlanChecklist(msg.args || {});
                    _pushSessionMsg({ type: 'plan', args: msg.args || {} });
                    // Agent recorded a plan → flip the mode indicator so the
                    // user sees "Plan mode is on" in the chat bar. The agent
                    // is now operating against a checklist; mode lives until
                    // every item is `done` (see applyPlanUpdate) or the user
                    // toggles off.
                    if (currentMode !== 'plan') { setMode('plan'); }
                } else if (msg.tool === 'plan_update') {
                    applyPlanUpdate(msg.args || {});
                    _pushSessionMsg({ type: 'plan_update', args: msg.args || {} });
                } else if (msg.tool === 'finalize_scope') {
                    renderScopeBrief(msg.args || {});
                    _pushSessionMsg({ type: 'scope_brief', args: msg.args || {} });
                    if (msg.args?.pill) { setChatPill(msg.args.pill); }
                } else {
                    // Tool call — render with IN/OUT card style
                    const argsStr = typeof msg.args === 'string' ? msg.args : JSON.stringify(msg.args || {});
                    appendToolCall(msg.agent || '', msg.tool, argsStr);
                }
                scrollBottom();
                break;
            }

            case 'needs_login':
                hideTypingIndicator();
                finalizeStream();
                setAuthAction(false);
                appendLoginPromptMessage(msg.message || 'Login to start using Noteweave.');
                break;

            case 'login_success':
                hideTypingIndicator();
                setAuthAction(true);
                if (msg.userName) { _userName = msg.userName; }
                // Drop the login prompt banner and any previous chat content,
                // then re-render the welcome screen with the user's name.
                document.getElementById('login-prompt-banner')?.remove();
                messagesEl.innerHTML = welcomeScreenMarkup();
                currentSessionMsgs = [];
                resetNoteweaveEventDedup();
                setChatTitle('');
                break;

            case 'logout_success':
                hideTypingIndicator();
                setAuthAction(false);
                _userName = null;
                setChatTitle('');
                appendSystemMessage('Logged out successfully.');
                break;

            case 'health_state': {
                // Backend health is now communicated through a main-window
                // banner that only appears when /health fails. The old
                // header pill ("Checking…/Live/Down") created visual noise
                // on every load; the banner-on-failure pattern is silent
                // when everything is fine. ChatHost still polls /health
                // every 30s — first poll fires immediately on connect.
                const ok = !!msg.ok;
                let banner = document.getElementById('systems-down-banner');
                if (!ok) {
                    if (!banner) {
                        banner = document.createElement('div');
                        banner.id = 'systems-down-banner';
                        banner.setAttribute('role', 'alert');
                        banner.innerHTML = '<span class="systems-down-dot"></span><span>Currently all systems are down. We\'ll reconnect automatically — try again in a moment.</span>';
                        // Insert at the top of #messages so it's the first
                        // thing the user sees, above the welcome screen.
                        if (messagesEl) {
                            messagesEl.insertBefore(banner, messagesEl.firstChild);
                        }
                    }
                } else if (banner) {
                    banner.remove();
                }
                break;
            }

            case 'auth_state':
                setAuthAction(!!msg.authenticated);
                if (msg.authenticated && msg.userName) {
                    _userName = msg.userName;
                    // If the welcome screen is on-screen with no greeting yet
                    // (e.g. user was already logged in on reload), re-render it
                    // so the name appears.
                    const welcome = document.getElementById('welcome-screen');
                    if (welcome && !welcome.querySelector('.welcome-greeting')) {
                        document.getElementById('login-prompt-banner')?.remove();
                        messagesEl.innerHTML = welcomeScreenMarkup();
                    }
                } else if (!msg.authenticated) {
                    _userName = null;
                }
                break;

            case 'tool_call':
                // Same deferral as case 'action' — when the upcoming tool is
                // a question/questionnaire, hold the indicator until the
                // question UI is on screen (rendered by 'action' handler) so
                // the user doesn't see a blank gap.
                if (msg.tool !== 'ask_user' && msg.tool !== 'ask_user_batch') {
                    hideTypingIndicator();
                    finalizeStream();
                }
                appendToolCall(msg.agent, msg.tool, msg.args);
                break;

            case 'tool_result':
                appendToolResult(msg.tool, msg.result);
                // When the agent writes (or binary-writes) a file, the
                // workspace file index goes stale — _filesByPath was
                // populated once at boot and never refreshes. Without
                // this, freshly-written paths render as grey (non-
                // clickable) pills because looksLikeClickableFilePath
                // rejects them at the existence check. Fire-and-forget;
                // the host responds with a fresh files_list event.
                if (msg.tool === 'write_file' || msg.tool === 'write_file_binary') {
                    vscode.postMessage({ type: 'list_files_request' });
                }
                break;

            case 'tool_approval_request':
                showToolApproval(msg.tool, msg.args, msg.id);
                break;

            case 'chat_title':
                setChatTitle(msg.title);
                break;

            case 'permission_request':
                showPermissionRequest(msg);
                break;

            case 'chats_list':
                _diskChats = Array.isArray(msg.chats) ? msg.chats : [];
                _renderMergedHistory();
                break;

            case 'chat_loaded':
                // Host responded with the full transcript for a session the
                // user clicked in History. Hand off to whoever's waiting.
                _resolvePendingChatLoad(msg);
                break;

            case 'files_list':
                _allFiles = msg.files || [];
                _rebuildFileIndex();
                renderFilePickerList(fileSearchInput.value);
                // The index may have just learned about files written
                // server-side mid-turn (analysis.md, instructions.md, etc.).
                // Any path the agent mentioned in prose BEFORE this refresh
                // rendered as plain <code> because the existence check
                // failed. Now that we know they exist, upgrade them to
                // clickable file pills.
                _upgradeKnownPathCodeSpans();
                break;

            case 'file_context': {
                if (fileContext && fileCtxText) {
                    if (msg.fileName) {
                        const label = msg.linesSelected > 0
                            ? `${msg.linesSelected} line${msg.linesSelected > 1 ? 's' : ''} selected`
                            : msg.fileName;
                        fileCtxText.textContent = label;
                        fileCtxText.title = msg.filePath || '';
                        fileContext.classList.remove('hidden');
                    } else {
                        fileContext.classList.add('hidden');
                    }
                }
                break;
            }

            case 'dataset_picker':
                hideTypingIndicator();
                finalizeStream();
                renderDatasetPicker(msg);
                break;

            case 'draft_section':
                hideTypingIndicator();
                finalizeStream();
                appendDraftSection(msg.section_title, msg.content);
                break;

            case 'review':
                hideTypingIndicator();
                finalizeStream();
                appendAgentMessage('reviewer', msg.feedback);
                if (msg.ask_continue) {
                    reviewPanel.classList.remove('hidden');
                }
                break;

            case 'suggested_actions':
                // CTA pill-buttons rendered inline after an agent finishes.
                // Each entry: {label, command, hint?}. Click sends `command`
                // as a new user message (use `[DIRECT:agent]` prefix to
                // bypass the orchestrator).
                if (Array.isArray(msg.actions) && msg.actions.length) {
                    appendSuggestedActions(msg.actions);
                }
                break;

            case 'claude_code_offer':
                // Emitted by AgentClient when `instructions.md` is written
                // AND the user has the Claude Code extension installed.
                // Renders a single CTA pill that asks the host to hand the
                // file off via ClaudeCodeBridge.
                if (msg.path) {
                    appendClaudeCodeOffer(msg.path);
                }
                break;

            case 'chat_done':
                hideTypingIndicator();
                finalizeStream();
                sendBtn.disabled = false;
                inputEl.focus();
                setStatus('ready', 'connected');
                break;

            case 'ws_status':
                if (msg.state === 'connected') {
                    setStatus('ready', 'connected');
                    sendBtn.disabled = false;
                } else if (msg.state === 'reconnecting') {
                    // Finalize any in-flight stream so its partial text lands
                    // on disk even if the reconnect drops subsequent chunks.
                    finalizeStream();
                    setStatus('reconnecting', 'reconnecting\u2026');
                } else {
                    finalizeStream();
                    setStatus('offline', 'disconnected');
                }
                break;

            case 'idle_timeout':
                hideTypingIndicator();
                finalizeStream();
                _pipelineActive = false;
                sendBtn.disabled = false;
                setStatus('offline', 'disconnected');
                appendSystemMessage('Session timed out after inactivity. Send a new message to reconnect.');
                break;

            case 'voice_uploading':
                // Recording stopped; audio is being uploaded + processed by
                // Sarvam's batch API. Typical wait: 5-15s depending on length.
                setVoiceState('transcribing', 'Transcribing voice to text…');
                break;

            case 'voice_result':
                setVoiceState('idle');
                if (msg.text && inputEl) {
                    // Append to whatever was already in the input before the user
                    // started dictating.
                    inputEl.value = _voiceBaselineInput
                        ? `${_voiceBaselineInput.replace(/\s+$/, '')} ${msg.text}`
                        : msg.text;
                    inputEl.style.height = 'auto';
                    inputEl.style.height = inputEl.scrollHeight + 'px';
                    inputEl.focus();
                    updateSendBtn();
                }
                break;

            case 'voice_error':
                setVoiceState('error', msg.message || 'Voice input failed.');
                if (inputEl) {
                    inputEl.value = _voiceBaselineInput;
                    updateSendBtn();
                }
                setTimeout(() => {
                    if (_voiceState === 'error') {
                        setVoiceState('idle');
                    }
                }, 2200);
                break;

            case 'backend_restarted':
                hideTypingIndicator();
                finalizeStream();
                showBackendRestartedBanner();
                break;

            case 'waiting_input':
                hideTypingIndicator();
                finalizeStream();
                sendBtn.disabled = false;
                inputEl.focus();
                setStatus('waiting', 'waiting');
                break;

            case 'done':
                hideTypingIndicator();
                finalizeStream();
                _stopAllVerbRotators();
                _lastAskUserQuestion = '';
                _waitingForAnswer = false;
                sendBtn.disabled = false;
                setStatus('done', 'done');
                setAgent('system');
                if (_currentGroup) { _currentGroup.classList.add('done'); }
                _currentSwitchRow && _currentSwitchRow.classList.remove('streaming');
                _currentGroup = _currentGroupContent = _currentSwitchRow = null;
                // Turn finished — pull a fresh workspace index. The host
                // replies with files_list, which runs
                // _upgradeKnownPathCodeSpans to linkify any paths the agent
                // named in its final reply that landed server-side just
                // before the prose rendered (analysis.md, instructions.md…).
                vscode.postMessage({ type: 'list_files_request' });
                // Save session to history
                const firstUser = currentSessionMsgs.find(m => m.type === 'user');
                recordSession(firstUser ? firstUser.text.slice(0, 80) : 'Session');
                break;

            case 'error':
                hideTypingIndicator();
                finalizeStream();
                _stopAllVerbRotators();
                _lastAskUserQuestion = '';
                _waitingForAnswer = false;
                sendBtn.disabled = false;
                if (_isRestoring) {
                    console.warn('[NW] Suppressing replayed error during restore:', msg.message);
                    break;
                }
                // Tagged user-facing errors render verbatim instead of being
                // collapsed into the canonical "contact support" message.
                // Currently used for `no_workspace` so the user gets an
                // actionable prompt + Open Folder button.
                if (msg.kind === 'no_workspace') {
                    appendNoWorkspaceMessage(msg.message);
                } else {
                    appendErrorMessage(msg.message);
                }
                setStatus('waiting', 'waiting');
                setAgent('system');
                recordSession('Error session');
                break;

            case 'quota_exceeded':
                hideTypingIndicator();
                finalizeStream();
                sendBtn.disabled = true;
                appendQuotaMessage(msg.message);
                setStatus('offline', 'quota exceeded');
                break;
        }
    });

    // ── Status indicator ──────────────────────────────────────────────────────
    function setStatus(label, dotClass) {
        const active = dotClass === 'active' || dotClass === 'thinking' || label === 'waiting for answer';
        _setPipelineActive(active);

        // Update header status badge (hidden - kept for future use)
        if (statusBadge) {
            if (dotClass === 'disconnected' || label === 'offline') {
                statusBadge.className = 'hidden offline';
                statusBadge.innerHTML = '<span class="status-badge-dot"></span>Offline';
                statusBadge.title = 'Backend is unreachable';
            } else if (active) {
                statusBadge.className = 'hidden active';
                statusBadge.innerHTML = '<span class="status-badge-dot"></span>' + label.charAt(0).toUpperCase() + label.slice(1);
                statusBadge.title = 'Agent is working on your request';
            } else {
                statusBadge.className = 'hidden';
                statusBadge.innerHTML = '<span class="status-badge-dot"></span>Operational';
                statusBadge.title = 'All services are operational';
            }
        }
    }

    function setAnswerCardStatus(root, statusText) {
        if (!root) {
            return;
        }
        const inner = root.querySelector('.nw-goofy-pill-text');
        if (inner) {
            inner.textContent = statusText || STREAMING_WAIT_PHRASES[0];
            return;
        }
        const label = root.querySelector('.answer-status-pill');
        if (label) {
            label.textContent = statusText || STREAMING_WAIT_PHRASES[0];
        }
    }

    // Track the last shown phrase so we never repeat back-to-back — even with
    // a 30+ phrase pool a Math.random() pick can collide and the user notices.
    let _lastWaitPhrase = '';
    function pickStreamingWaitPhrase() {
        const stage = _stageForCurrentAgent();
        const stagePhrases = WAIT_PHRASES_BY_STAGE[stage] || WAIT_PHRASES_BY_STAGE.general;
        const vibes = WAIT_PHRASES_BY_STAGE.vibes;
        // 70% stage, 30% vibes. A pure-vibes day for general stage too — that
        // group already maps to a tiny pool, so the vibes fold-in keeps it
        // from getting stale.
        const useVibes = Math.random() < 0.30;
        const pool = useVibes ? vibes : stagePhrases;
        for (let attempt = 0; attempt < 4; attempt++) {
            const pick = pool[Math.floor(Math.random() * pool.length)];
            if (pick && pick !== _lastWaitPhrase) {
                _lastWaitPhrase = pick;
                return pick;
            }
        }
        // Pool was tiny and we kept hitting the previous phrase; just take
        // anything from the full list.
        const pick = STREAMING_WAIT_PHRASES[Math.floor(Math.random() * STREAMING_WAIT_PHRASES.length)];
        _lastWaitPhrase = pick;
        return pick;
    }

    function crossfadeGoofyPhrase(root, newText) {
        const textEl = root?.querySelector('.nw-goofy-pill-text');
        if (!textEl || textEl.textContent === newText) {
            return;
        }
        let settled = false;
        const apply = () => {
            if (settled) {
                return;
            }
            settled = true;
            textEl.textContent = newText;
            textEl.classList.remove('nw-goofy-pill-text--out');
        };
        textEl.classList.remove('nw-goofy-pill-text--out');
        void textEl.offsetWidth;
        textEl.classList.add('nw-goofy-pill-text--out');
        textEl.addEventListener('transitionend', (e) => {
            if (e.propertyName === 'opacity') {
                apply();
            }
        }, { once: true });
        setTimeout(apply, GOOFY_CROSSFADE_MS + 120);
    }

    function stopAnswerStatusUpdates(finalStatus) {
        if (_goofyPhraseInterval) {
            clearInterval(_goofyPhraseInterval);
            _goofyPhraseInterval = null;
        }
        if (currentStreamMsg && typeof finalStatus === 'string' && finalStatus.length > 0) {
            setAnswerCardStatus(currentStreamMsg, finalStatus);
        }
    }

    /** Slow phrase rotation with opacity crossfade; respects prefers-reduced-motion. */
    function startAnswerStatusUpdates(root) {
        stopAnswerStatusUpdates();
        const textEl = root?.querySelector('.nw-goofy-pill-text');
        if (!textEl) {
            setAnswerCardStatus(root, pickStreamingWaitPhrase());
            return;
        }
        textEl.classList.remove('nw-goofy-pill-text--out');
        textEl.textContent = pickStreamingWaitPhrase();
        const reduceMotion = window.matchMedia?.('(prefers-reduced-motion: reduce)')?.matches;
        if (reduceMotion) {
            return;
        }
        _goofyPhraseInterval = setInterval(() => {
            crossfadeGoofyPhrase(root, pickStreamingWaitPhrase());
        }, GOOFY_ROTATE_MS);
    }

    // ── DOM helpers ───────────────────────────────────────────────────────────

    // Most recently active backend agent. The agent badge was removed but we
    // still need this for stage-biased wait phrases.
    let _activeAgent = '';
    function setAgent(agent) {
        _activeAgent = String(agent || '');
    }

    // Map backend agent names → wait-phrase stage. Anything unmapped falls
    // through to 'general'. The 'auto' / 'orchestrator' route shows mostly
    // vibes since the user hasn't committed to a specific phase yet.
    const _AGENT_TO_STAGE = {
        scoping: 'scoping',
        exploration: 'exploration',
        execution: 'coding',
        smart_coding: 'coding',
        coding: 'coding',
        orchestrator: 'general',
        auto: 'general',
    };
    function _stageForCurrentAgent() {
        // Prefer the live backend signal; fall back to the user's selected
        // target agent in the sidebar (set when they pick from the slash menu).
        const a = _activeAgent || currentTargetAgent || 'auto';
        return _AGENT_TO_STAGE[a] || 'general';
    }

    function hideWelcome() {
        const w = document.getElementById('welcome-screen');
        if (w) { w.remove(); }
    }

    // Streaming placeholder card: same DOM node is adopted by appendStream on
    // first token — do not call hideTypingIndicator() before appendStream or
    // the empty card is removed and recreated (visible flash).
    function showTypingIndicator() {
        hideWelcome();
        if (currentStreamMsg) { return; }

        const div = document.createElement('div');
        div.className = 'msg nw-response nw-streaming nw-streaming-placeholder';
        div.dataset.agent = 'orchestrator';
        div.innerHTML = `<div class="msg-body formatted-answer streaming-answer">${renderAssistantAnswer('', { streaming: true })}</div>`;
        _groupAppend(div);
        currentStreamMsg = div;
        _typingIndicatorEl = div;
        _streamHoldState = { startedAt: Date.now(), buffered: '', flushed: false, timer: null };
        startAnswerStatusUpdates(div);
        scrollBottom();
    }

    function hideTypingIndicator() {
        // Never remove the streaming card from here — that caused millisecond flashes
        // when `thought` / `session_snapshot` / etc. ran before the first stream token.
        // Cleanup is finalizeStream() or explicit error paths only.
        _typingIndicatorEl = null;
    }

    function _streamLiveContentEl(root) {
        return root?.querySelector('.answer-content-live') || null;
    }

    function _isStreamLiveEmpty(root) {
        const live = _streamLiveContentEl(root);
        return !!live && !live.textContent.trim();
    }

    /** Renders agent "Thought:" into the active streaming row (same bubble as the reply). */
    function injectThoughtIntoStreamCard(thoughtText) {
        if (!currentStreamMsg || !thoughtText) {
            return;
        }
        const body = currentStreamMsg.querySelector('.msg-body');
        if (!body) {
            return;
        }
        let slot = body.querySelector('.nw-stream-thought');
        if (!slot) {
            slot = document.createElement('div');
            slot.className = 'nw-stream-thought';
            const live = _streamLiveContentEl(currentStreamMsg);
            const shell = currentStreamMsg.querySelector('.nw-streaming-reply-shell');
            const anchorParent = shell && live && shell.contains(live) ? shell : body;
            if (live) {
                anchorParent.insertBefore(slot, live);
            } else {
                anchorParent.appendChild(slot);
            }
        }
        const innerHtml = renderFormattedMessage(thoughtText.trim(), { collapsibleHeadings: false });
        slot.innerHTML = `<div class="nw-thought-body">${innerHtml}</div>`;
        renderPendingKatex(slot);
        _lastThoughtDiv = slot;
    }

    function resetNoteweaveEventDedup() {
        _lastNoteweaveEventKey = null;
        _lastNoteweaveEventEl = null;
        _lastNoteweaveEventSessionIndex = -1;
        _pendingNoteweaveEventKey = null;
    }

    function classifyNoteweaveEvent(text) {
        const normalized = String(text || '').trim().toLowerCase();
        if (!normalized) {
            return null;
        }
        if (
            normalized === 'stopped.' ||
            normalized === 'stopped' ||
            normalized.includes('pipeline stopped')
        ) {
            return 'pipeline-stopped';
        }
        if (normalized.includes('logged in successfully')) {
            return 'auth-login-success';
        }
        if (normalized.includes('logged out successfully')) {
            return 'auth-logout-success';
        }
        if (normalized.includes('daily token limit reached')) {
            return 'token-limit';
        }
        return null;
    }

    function rememberNoteweaveEvent(eventKey, element, sessionIndex) {
        _lastNoteweaveEventKey = eventKey;
        _lastNoteweaveEventEl = element;
        _lastNoteweaveEventSessionIndex = sessionIndex;
        if (_pendingNoteweaveEventKey === eventKey) {
            _pendingNoteweaveEventKey = null;
        }
    }

    function shouldSuppressNoteweaveStatusText(text) {
        const eventKey = classifyNoteweaveEvent(text);
        if (!eventKey) {
            return false;
        }
        return _pendingNoteweaveEventKey === eventKey || _lastNoteweaveEventKey === eventKey;
    }

    function isHiddenSystemAgent(agent) {
        return String(agent || '').trim().toLowerCase() === 'system';
    }

    function stripDirectPrefix(text) {
        if (typeof text !== 'string') {
            return text;
        }
        return text.replace(/^\s*\[DIRECT:[^\]]+\]\s*/i, '');
    }

    function _stripAttachedFiles(text) {
        // Backend prepends "Attached files:\n\n### path\n```content```\n\n---\n\nOriginal text"
        const match = text.match(/^Attached files:\s*\n([\s\S]*?)\n---\s*\n\n?([\s\S]*)$/);
        if (!match) return { text: text, files: [] };
        const fileBlock = match[1];
        const originalText = match[2];
        // Extract file paths from ### headers
        const files = [];
        const headerRe = /^###\s+(.+)$/gm;
        let m;
        while ((m = headerRe.exec(fileBlock)) !== null) {
            files.push(m[1].trim());
        }
        return { text: originalText, files };
    }

    function appendUserMessage(text, options = {}) {
        hideWelcome();
        hideTypingIndicator();
        finalizeStream();
        _sealToolStreamBundle();
        resetNoteweaveEventDedup();
        // Strip file content injected by backend, extract filenames
        const stripped = _stripAttachedFiles(text);
        const displayText = stripDirectPrefix(stripped.text);
        const files = options.files && options.files.length ? options.files : stripped.files;
        const div = document.createElement('div');
        div.className = 'msg user';
        let chipsHtml = '';
        if (files.length) {
            const fileIcon = '<svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"/><polyline points="14 2 14 8 20 8"/></svg>';
            const chips = files.map(f => {
                const name = f.split('/').pop();
                return `<span class="user-file-chip">${fileIcon}<span class="user-file-chip-name">${escapeHtml(name)}</span></span>`;
            }).join('');
            chipsHtml = `<div class="user-file-chips">${chips}</div>`;
        }
        div.innerHTML = `<div class="msg-body">${escapeHtml(displayText)}${chipsHtml}</div>`;
        if (_currentGroupContent) {
            _currentGroupContent.appendChild(div);
        } else {
            messagesEl.appendChild(div);
        }
        if (options.store !== false) {
            _pushSessionMsg({ type: 'user', text: displayText });
        }
        // User just sent a message — they want to see it land at the
        // bottom regardless of where they were scrolled.
        _userAtBottom = true;
        scrollBottom({ force: true });
    }

    function _appendUserMsgEl(text) {
        const stripped = _stripAttachedFiles(text);
        const displayText = stripDirectPrefix(stripped.text);
        const files = stripped.files;
        _sealToolStreamBundle();
        resetNoteweaveEventDedup();
        const div = document.createElement('div');
        div.className = 'msg user';
        let chipsHtml = '';
        if (files.length) {
            const fileIcon = '<svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"/><polyline points="14 2 14 8 20 8"/></svg>';
            const chips = files.map(f => {
                const name = f.split('/').pop();
                return `<span class="user-file-chip">${fileIcon}<span class="user-file-chip-name">${escapeHtml(name)}</span></span>`;
            }).join('');
            chipsHtml = `<div class="user-file-chips">${chips}</div>`;
        }
        div.innerHTML = `<div class="msg-body">${escapeHtml(displayText)}${chipsHtml}</div>`;
        messagesEl.appendChild(div);
    }

    let _currentGroup     = null;   // .agent-group wrapper for the active agent
    let _currentGroupContent = null;  // .agent-group-content div (messages go here)
    let _currentSwitchRow = null;   // .agent-switch-row header for streaming indicator

    // Append agent content to the current group, or fall back to messagesEl
    function _groupAppend(el) {
        (_currentGroupContent || messagesEl).appendChild(el);
    }

    function appendSuggestedActions(actions) {
        // Inline file-shortcut pills emitted by the backend after a turn.
        // Each {label, path, hint?} renders as a clickable button; on
        // click the file is opened in VS Code via the host's open_file
        // handler (same plumbing as inline file pills in chat).
        //
        // Legacy fallback: if the entry has `command` instead of `path`,
        // submit it as a message — kept so old chat history that gets
        // replayed still works.
        if (!Array.isArray(actions) || actions.length === 0) return;
        finalizeStream();
        _sealToolStreamBundle();

        // Intro line above the CTA buttons. Phrasing adapts to what the
        // buttons actually point at so it reads naturally:
        //   - analysis present  → "I've prepared an analysis for you."
        //   - papers list        → "Here's what I found for you."
        //   - report/plan/other  → "Here's what I put together for you."
        const _labels = actions.map((a) => (a && a.label ? String(a.label).toLowerCase() : '')).join(' ');
        let _introText;
        if (_labels.includes('analysis')) {
            _introText = "I've prepared an analysis for you.";
        } else if (_labels.includes('papers') || _labels.includes('paper')) {
            _introText = "Here's what I found for you.";
        } else {
            _introText = "Here's what I put together for you.";
        }
        const intro = document.createElement('div');
        intro.className = 'nw-suggested-actions-intro';
        intro.textContent = _introText;
        // 16px left margin matches .tool-block / .nw-tool-stream-bundle so
        // the intro line, the CTA buttons, and the workspace-files dropdown
        // all share the same left edge.
        intro.style.cssText = 'margin:14px 16px 6px 16px;font-size:13px;color:var(--muted,#aaa);font-family:inherit;';
        _groupAppend(intro);

        const wrap = document.createElement('div');
        wrap.className = 'nw-suggested-actions';
        // Left margin matches the intro + tool bundle (16px) so buttons
        // line up flush with the workspace-files dropdown above/below them.
        wrap.style.cssText = 'display:flex;flex-wrap:wrap;gap:10px;margin:0 16px 14px 16px;padding:0;';

        // Lucide `corner-up-left` icon — single icon used on every CTA
        // button. Replaces the prior external-link arrow.
        const fileIconSvg = '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true" style="flex-shrink:0;"><polyline points="9 14 4 9 9 4"/><path d="M20 20v-7a4 4 0 0 0-4-4H4"/></svg>';

        actions.forEach((a) => {
            if (!a || !a.label) return;
            // Accept either new shape (path) or legacy shape (command).
            const isFileShortcut = typeof a.path === 'string' && a.path.length > 0;
            if (!isFileShortcut && !a.command) return;
            const btn = document.createElement('button');
            btn.className = 'nw-suggested-action';
            btn.type = 'button';
            btn.innerHTML = `${fileIconSvg}<span>${escapeHtml(a.label)}</span>`;
            if (a.hint) btn.title = a.hint;
            // Darker primary colour (#9b4848) replaces the prior wash pink
            // (#c97171). Border radius dropped 10px → 6px to match other
            // button shapes used elsewhere in the UI.
            btn.style.cssText = 'display:inline-flex;align-items:center;gap:8px;padding:9px 16px;border-radius:6px;border:none;background:#9b4848;color:#fff;cursor:pointer;font-size:13px;font-weight:500;font-family:inherit;transition:background 0.12s, transform 0.08s;';
            btn.addEventListener('mouseenter', () => {
                btn.style.background = '#b35555';
            });
            btn.addEventListener('mouseleave', () => {
                btn.style.background = '#9b4848';
            });
            btn.addEventListener('mousedown', () => {
                btn.style.transform = 'scale(0.98)';
            });
            btn.addEventListener('mouseup', () => {
                btn.style.transform = '';
            });
            btn.addEventListener('click', () => {
                if (isFileShortcut) {
                    // Same plumbing as inline file pills: ask the host to
                    // open the file. Host stats it first and shows a toast
                    // if missing — so a stale CTA won't crash anything.
                    vscode.postMessage({
                        type: 'open_file',
                        path: a.path,
                        lineStart: 1,
                        lineEnd: 1,
                    });
                    return;
                }
                // Legacy: command pill — submit as a message.
                wrap.querySelectorAll('button').forEach((b) => {
                    b.disabled = true;
                    b.style.opacity = '0.55';
                    b.style.cursor = 'default';
                });
                inputEl.value = a.command;
                sendMessage();
            });
            wrap.appendChild(btn);
        });

        _groupAppend(wrap);
        scrollBottom();
    }

    function appendClaudeCodeOffer(filePath) {
        // Single-pill CTA shown when instructions.md is written AND the host
        // detected the Claude Code extension. Distinct visual treatment
        // (dark, with Claude wordmark) so it reads as a hand-off, not a
        // generic file shortcut.
        finalizeStream();
        _sealToolStreamBundle();

        const wrap = document.createElement('div');
        wrap.className = 'nw-claude-code-offer';
        wrap.style.cssText = 'display:flex;flex-wrap:wrap;gap:10px;margin:8px 0 14px 0;';

        const btn = document.createElement('button');
        btn.type = 'button';
        btn.title = 'Hand the plan off to Claude Code (a new terminal opens with `claude <path>` pre-typed).';
        btn.style.cssText = 'display:inline-flex;align-items:center;gap:8px;padding:9px 16px;border-radius:10px;border:1px solid #d97706;background:#1f1f1f;color:#f0b34a;cursor:pointer;font-size:13px;font-weight:500;font-family:inherit;transition:background 0.12s, transform 0.08s;';
        btn.innerHTML = `<span style="font-size:15px;">✦</span><span>Open in Claude Code</span>`;
        btn.addEventListener('mouseenter', () => { btn.style.background = '#2a2a2a'; });
        btn.addEventListener('mouseleave', () => { btn.style.background = '#1f1f1f'; });
        btn.addEventListener('mousedown', () => { btn.style.transform = 'scale(0.98)'; });
        btn.addEventListener('mouseup', () => { btn.style.transform = ''; });
        btn.addEventListener('click', () => {
            btn.disabled = true;
            btn.style.opacity = '0.6';
            btn.style.cursor = 'default';
            vscode.postMessage({ type: 'open_in_claude_code', path: filePath });
        });
        wrap.appendChild(btn);

        _groupAppend(wrap);
        scrollBottom();
    }

    function appendAgentSwitch(agent, description) {
        hideTypingIndicator();
        finalizeStream();
        _sealToolStreamBundle();
        resetNoteweaveEventDedup();

        // Mark previous group as done
        if (_currentGroup) { _currentGroup.classList.add('done'); }
        if (_currentSwitchRow) { _currentSwitchRow.classList.remove('streaming'); }

        // Build new group
        const group = document.createElement('div');
        group.className = `agent-group`;
        group.dataset.agent = agent;

        const row = document.createElement('div');
        row.className = 'agent-switch-row streaming';
        row.innerHTML = `<span class="agent-group-dot ${escapeHtml(agent)}"></span>
            <span class="agent-switch-name">${escapeHtml(agent)}</span>
            <span class="agent-switch-desc">${escapeHtml(description)}</span>`;

        const content = document.createElement('div');
        content.className = 'agent-group-content';

        group.appendChild(row);
        group.appendChild(content);
        messagesEl.appendChild(group);

        _currentGroup       = group;
        _currentGroupContent = content;
        _currentSwitchRow   = row;

        _pushSessionMsg({ type: 'switch', agent, desc: description });
        scrollBottom();
    }

    function _appendAgentSwitchEl(agent, description) {
        // Used by history replay — creates a group without setting current state
        const group = document.createElement('div');
        group.className = 'agent-group done';
        group.innerHTML = `
            <div class="agent-switch-row">
                <span class="agent-group-dot ${escapeHtml(agent)}"></span>
                <span class="agent-switch-name">${escapeHtml(agent)}</span>
                <span class="agent-switch-desc">${escapeHtml(description)}</span>
            </div>
            <div class="agent-group-content"></div>`;
        messagesEl.appendChild(group);
        return group;
    }

    function appendStream(agent, text) {
        if (isHiddenSystemAgent(agent)) {
            return;
        }
        // If showTypingIndicator set up a placeholder streaming card, adopt it
        // (just re-tag with the real agent). This avoids a visible swap.
        if (currentStreamMsg && _typingIndicatorEl === currentStreamMsg) {
            currentStreamMsg.dataset.agent = agent;
            _typingIndicatorEl = null;   // stop treating it as a placeholder
        } else if (!currentStreamMsg || currentStreamMsg.dataset.agent !== agent) {
            let rescuedThoughtBodyHtml = '';
            if (currentStreamMsg && currentStreamMsg.dataset.agent !== agent && _isStreamLiveEmpty(currentStreamMsg)) {
                const tb = currentStreamMsg.querySelector('.nw-stream-thought .nw-thought-body');
                if (tb) {
                    rescuedThoughtBodyHtml = tb.innerHTML;
                }
            }
            finalizeStream({ discardEmptyShell: true });
            _sealToolStreamBundle();
            currentStreamMsg = document.createElement('div');
            currentStreamMsg.className = 'msg nw-response nw-streaming nw-streaming-placeholder';
            currentStreamMsg.dataset.agent = agent;
            currentStreamMsg.innerHTML = `<div class="msg-body formatted-answer streaming-answer">${renderAssistantAnswer('', { streaming: true })}</div>`;
            _groupAppend(currentStreamMsg);
            _streamHoldState = { startedAt: Date.now(), buffered: '', flushed: false, timer: null };
            startAnswerStatusUpdates(currentStreamMsg);
            if (rescuedThoughtBodyHtml) {
                const newBody = currentStreamMsg.querySelector('.msg-body');
                const liveEl = _streamLiveContentEl(currentStreamMsg);
                const shell = currentStreamMsg.querySelector('.nw-streaming-reply-shell');
                const anchor = shell && liveEl && shell.contains(liveEl) ? shell : newBody;
                if (anchor && liveEl) {
                    const slot = document.createElement('div');
                    slot.className = 'nw-stream-thought';
                    slot.innerHTML = `<div class="nw-thought-body">${rescuedThoughtBodyHtml}</div>`;
                    anchor.insertBefore(slot, liveEl);
                    renderPendingKatex(slot);
                    _lastThoughtDiv = slot;
                }
            }
        }
        const contentEl = _streamLiveContentEl(currentStreamMsg) || currentStreamMsg.querySelector('.answer-content');
        if (contentEl) {
            const hasText = String(text || '').trim().length > 0;
            // Render every chunk immediately. The previous 2.2s min-hold
            // gate buffered the first chunks behind a goofy-phrase delay,
            // which made short replies feel laggy (drop instead of stream).
            // The incremental renderer now live-paints markdown into the
            // tail span per chunk, so users see token-by-token output the
            // way ChatGPT / Claude.ai do.
            _incrAppend(contentEl, text);
            if (hasText) {
                if (_streamHoldState) { _streamHoldState.flushed = true; }
                currentStreamMsg.classList.remove('nw-streaming-placeholder');
                // First real content chunk arrived — kill the goofy/spinner
                // indicator immediately.
                stopAnswerStatusUpdates();
                const waitEl = currentStreamMsg.querySelector('.nw-streaming-wait');
                if (waitEl) { waitEl.remove(); }
            }
        }
        scrollBottom({ instant: true });
    }

    function finalizeStream(options) {
        const opts = options || {};
        const discardEmptyShell = !!opts.discardEmptyShell;

        // Drain any pending min-hold buffer before computing what was streamed —
        // otherwise a fast reply could finalize while the buffered first chunk
        // is still queued, and the card would appear empty.
        if (_streamHoldState && !_streamHoldState.flushed && _streamHoldState.buffered) {
            const liveEl = _streamLiveContentEl(currentStreamMsg) || currentStreamMsg?.querySelector('.answer-content');
            if (liveEl) {
                _incrAppend(liveEl, _streamHoldState.buffered);
            }
            _streamHoldState.buffered = '';
            _streamHoldState.flushed = true;
        }
        if (_streamHoldState?.timer) {
            clearTimeout(_streamHoldState.timer);
        }
        _streamHoldState = null;

        if (!currentStreamMsg) {
            if (_currentSwitchRow) { _currentSwitchRow.classList.remove('streaming'); }
            return;
        }
        const body = currentStreamMsg.querySelector('.msg-body');
        if (!body) {
            currentStreamMsg = null;
            if (_currentSwitchRow) { _currentSwitchRow.classList.remove('streaming'); }
            return;
        }

        const liveContent = _streamLiveContentEl(currentStreamMsg);
        // Prefer the raw markdown captured by the incremental renderer over
        // liveContent.textContent (which is a mix of rendered HTML text +
        // tail raw text after incremental flushes).
        const incrState = liveContent ? _streamIncrState.get(liveContent) : null;
        const streamRaw = incrState
            ? (incrState.committed + (incrState.committed && incrState.pending ? '\n\n' : '') + incrState.pending)
            : (liveContent?.textContent || '');
        const readStatsExtract = _consumeLeadingPaperReadStats(streamRaw);
        if (readStatsExtract.stats) {
            _injectReadStatsIntoLastBinaryToolRow(readStatsExtract.stats);
        }
        const streamBody = readStatsExtract.text;
        const streamTrim = streamBody.trim();
        const thoughtSlot = currentStreamMsg.querySelector('.nw-stream-thought');
        const thoughtTrim = thoughtSlot?.textContent.trim() || '';

        // No streamed tokens yet
        if (!streamTrim) {
            stopAnswerStatusUpdates();
            if (thoughtTrim && !discardEmptyShell) {
                // Thought-only turn (no model tokens) — commit without flashing a second shell
                body.classList.remove('streaming', 'streaming-answer');
                currentStreamMsg.classList.remove('nw-streaming', 'nw-streaming-placeholder');
                if (shouldSuppressNoteweaveStatusText(thoughtTrim)) {
                    currentStreamMsg.remove();
                } else if (_isSearchStatus(thoughtTrim)) {
                    currentStreamMsg.remove();
                } else {
                    const rendered = renderAssistantAnswer(finalText);
                    // Safety net: if the markdown renderer dropped a large
                    // chunk (e.g. unclosed code fence, broken list), surface
                    // the original text rather than show a near-empty card.
                    const renderedPlain = rendered.replace(/<[^>]+>/g, '');
                    const tooShort = finalText.length > 400 && renderedPlain.trim().length < finalText.length * 0.4;
                    if (tooShort) {
                        console.warn('[noteweave] markdown render lost content; falling back to plain text');
                        const safe = escapeHtml(finalText).replace(/\n/g, '<br>');
                        body.innerHTML = `<div class="answer-content">${safe}</div>`;
                    } else {
                        body.innerHTML = rendered;
                    }
                    renderPendingKatex(body);
                    body.classList.add('formatted-answer');
                    // Stash the raw streamed text for debugging — inspect in DevTools.
                    currentStreamMsg.dataset.rawText = finalText;
                    _pushSessionMsg({
                        type: 'agent',
                        agent: currentStreamMsg.dataset.agent || 'agent',
                        text: thoughtTrim,
                    });
                }
            } else {
                currentStreamMsg.remove();
            }
            currentStreamMsg = null;
            if (_currentSwitchRow) { _currentSwitchRow.classList.remove('streaming'); }
            return;
        }

        stopAnswerStatusUpdates();
        body.classList.remove('streaming', 'streaming-answer');
        currentStreamMsg.classList.remove('nw-streaming', 'nw-streaming-placeholder');

        if (shouldSuppressNoteweaveStatusText(streamBody)) {
            currentStreamMsg.remove();
        } else if (_isSearchStatus(streamBody)) {
            currentStreamMsg.remove();
        } else {
            // Renumber any 1./1./1. / 1./2./1. sequences before rendering.
            // LLMs sometimes ignore the prompt's "use a single list" rule;
            // the markdown-it renderer otherwise emits multiple <ol start="1">
            // blocks side-by-side. _normalizeStoredMarkdown rewrites and
            // collapses extra blank lines so the rendered output is clean.
            const cleanStream = _normalizeStoredMarkdown(streamBody);
            let sessionText = cleanStream;
            // Fast path: if the incremental renderer was used and the
            // normalize pass didn't change anything (no list renumbering
            // needed), just flush the pending tail into the existing
            // committed DOM — no full re-render, no flash.
            const canFastFinalize = incrState
                && cleanStream === streamBody
                && !readStatsExtract.stats
                && !thoughtTrim;
            if (canFastFinalize) {
                _incrFlushAll(liveContent);
                body.classList.add('formatted-answer');
            } else {
                let inner = renderAssistantAnswer(cleanStream);
                if (thoughtTrim) {
                    sessionText = `${thoughtTrim}\n\n${cleanStream.trim()}`;
                    inner = `<div class="nw-thought-persist">${thoughtSlot.innerHTML}</div>${inner}`;
                }
                body.innerHTML = inner;
                renderPendingKatex(body);
                body.classList.add('formatted-answer');
            }
            // Persist via _pushSessionMsg (NOT bare currentSessionMsgs.push) so
            // the host receives a chat_event and writes to disk. Without this,
            // every streamed agent reply was being skipped from .noteweave/chats
            // — saved files only had user + tool_call, no assistant text.
            _pushSessionMsg({
                type: 'agent',
                agent: currentStreamMsg.dataset.agent || 'agent',
                text: sessionText,
            });
        }
        currentStreamMsg = null;
        if (_currentSwitchRow) { _currentSwitchRow.classList.remove('streaming'); }
    }

    // Detect search-status messages that should be hidden
    const _SEARCH_STATUS_RE = /^\s*(?:Searching papers|Searching datasets|searching papers|searching datasets)/i;

    function _isSearchStatus(text) {
        return _SEARCH_STATUS_RE.test(String(text || ''));
    }

    /** download_and_read streams this first; we attach it to the write_file_binary tool row. */
    const _PAPER_READ_STATS_RE = /^\s*Read (\d+) pages, ([\d,]+) chars extracted\.\s*(?:\n+)?/i;

    function _consumeLeadingPaperReadStats(raw) {
        const s = String(raw || '');
        const m = s.match(_PAPER_READ_STATS_RE);
        if (!m) {
            return { text: s, stats: null };
        }
        const stats = m[0].replace(/^\s+/, '').replace(/\s+$/g, '').replace(/\n+$/g, '').trim();
        const rest = s.slice(m[0].length);
        return { text: rest, stats };
    }

    function _injectReadStatsIntoLastBinaryToolRow(statsText) {
        if (!statsText || !messagesEl) {
            return;
        }
        const rows = messagesEl.querySelectorAll(
            '.tool-block.nw-tool.done[data-tool="write_file_binary"] .nw-tool-row'
        );
        if (!rows.length) {
            return;
        }
        const row = rows[rows.length - 1];
        if (row.querySelector('.nw-tool-meta')) {
            return;
        }
        const span = document.createElement('span');
        span.className = 'nw-tool-meta';
        span.textContent = statsText;
        row.appendChild(span);
    }

    function appendAgentMessage(agent, text) {
        if (isHiddenSystemAgent(agent)) {
            return;
        }
        if (shouldSuppressNoteweaveStatusText(text)) {
            return;
        }
        if (_isSearchStatus(text)) {
            // Silently suppress search status messages
            return;
        }
        _appendAgentMsgEl(agent, text);
        _pushSessionMsg({
            type: 'agent',
            agent,
            text: _consumeLeadingPaperReadStats(text).text,
        });
        scrollBottom();
    }

    function _appendAgentMsgEl(agent, text) {
        if (isHiddenSystemAgent(agent)) {
            return;
        }
        _sealToolStreamBundle();
        _sweepOrphanToolBlocks();
        resetNoteweaveEventDedup();
        const extracted = _consumeLeadingPaperReadStats(text);
        if (extracted.stats) {
            _injectReadStatsIntoLastBinaryToolRow(extracted.stats);
        }
        const bodyText = extracted.text;
        const div = document.createElement('div');
        div.className = 'msg nw-response';
        div.innerHTML = `<div class="msg-body formatted-answer">${renderAssistantAnswer(bodyText)}</div>`;
        renderPendingKatex(div);
        _groupAppend(div);
    }

    // ── Tool call blocks (Claude Code style) ─────────────────────────────────

    let _lastToolBlock = null;  // reuse when appending result to same tool call
    /** Open bundle that accepts consecutive workspace file tools (read/list/write). */
    let _openToolStreamBundle = null;

    function _resetToolStreamBundleRef() {
        _openToolStreamBundle = null;
    }

    function _isWorkspaceFileStreamTool(tool, argsJson) {
        // Tools that get grouped under the collapsible "Workspace files"
        // bundle. All write_file / write_file_binary calls now go into the
        // bundle — previously .md writes were promoted to inline pills,
        // but per-turn write counts (5-10 .md files across scoping +
        // exploration + paper analyses) cluttered the chat. The CTA
        // buttons emitted by inline_file_cta at end-of-turn still expose
        // the important deliverables (papers_found.md, analysis.md,
        // instructions.md), so users don't lose discoverability.
        if (tool === 'write_file' || tool === 'write_file_binary') {
            return true;
        }
        return ['read_file', 'list_files', 'grep_file'].includes(tool);
    }

    // A per-paper artifact write (analysis.md or the paper PDF) — each one
    // gets its OWN workspace-files dropdown so a multi-paper deep_analysis
    // shows "[dropdown: paper 1 analysis] → [CTA] → [dropdown: paper 2
    // analysis] → [CTA]" rather than collapsing all writes into one group.
    function _isPerPaperArtifactWrite(tool, argsJson) {
        if (tool !== 'write_file' && tool !== 'write_file_binary') { return false; }
        try {
            const p = (JSON.parse(argsJson || '{}').path || '').toLowerCase();
            return p.includes('/papers/') && (p.endsWith('/analysis.md') || p.endsWith('/paper.pdf'));
        } catch (_) {
            return false;
        }
    }

    function _sealToolStreamBundle() {
        if (_openToolStreamBundle && _openToolStreamBundle.isConnected) {
            _openToolStreamBundle.classList.remove('nw-tool-stream-bundle--open');
            _openToolStreamBundle.classList.add('nw-tool-stream-bundle--sealed');
            const t = _openToolStreamBundle.querySelector('.nw-tool-stream-bundle-toggle');
            if (t) {
                t.setAttribute('aria-expanded', 'false');
                const rid = t.getAttribute('aria-controls');
                const rows = (rid && document.getElementById(rid)) || _openToolStreamBundle.querySelector('.nw-tool-stream-bundle-rows');
                if (rows) {
                    rows.setAttribute('aria-hidden', 'true');
                }
            }
            // Sweep orphan rows inside this bundle. A row that's still
            // `nw-tool` without `.done` means we issued a tool_call but
            // never got a tool_result back (the action errored mid-flight,
            // or the agent gave up and emitted its final reply instead).
            // For paper-download rows specifically, drop them entirely —
            // there's no file on disk to point at. For other tools, mark
            // them as failed so the spinner stops and the user sees the
            // terminal state.
            const orphans = _openToolStreamBundle.querySelectorAll(
                '.nw-tool-stream-bundle-rows > .tool-block.nw-tool:not(.done)'
            );
            orphans.forEach((block) => {
                const tool = block.getAttribute('data-tool') || '';
                _stopVerbRotation(block);
                if (tool === 'write_file_binary') {
                    block.remove();
                    return;
                }
                const argsJson = block.dataset.argsJson || '';
                const row = block.querySelector('.nw-tool-row');
                if (row) {
                    row.innerHTML = _renderToolActionRow(tool, argsJson, 'done', 'Error: no result');
                }
                block.classList.add('done', 'failed');
            });
            _updateToolStreamBundleCount(_openToolStreamBundle);
            // Bundle emptied out by removals? Drop the whole shell.
            const rows = _openToolStreamBundle.querySelector('.nw-tool-stream-bundle-rows');
            if (rows && !rows.children.length) {
                _openToolStreamBundle.remove();
            }
        }
        _openToolStreamBundle = null;
    }

    /** Sweep standalone tool blocks (outside the workspace-files bundle)
     *  that are still in their active state. Called when the assistant's
     *  final reply lands — at that point any orphan row represents a
     *  tool_call whose tool_result never arrived (parallel batch where
     *  only the last got a result, or a server-side crash mid-tool). */
    function _sweepOrphanToolBlocks() {
        const orphans = document.querySelectorAll(
            '#messages .tool-block.nw-tool:not(.done):not(.nw-tool-stream-bundle .tool-block)'
        );
        orphans.forEach((block) => {
            const tool = block.getAttribute('data-tool') || '';
            _stopVerbRotation(block);
            // Paper-download rows that never completed shouldn't remain —
            // no PDF landed, "Downloaded paper" would be a lie. Drop them.
            if (tool === 'write_file_binary' || tool === 'download_and_read') {
                block.remove();
                return;
            }
            const argsJson = block.dataset.argsJson || '';
            const row = block.querySelector('.nw-tool-row');
            if (row) {
                row.innerHTML = _renderToolActionRow(tool, argsJson, 'done', 'Error: no result');
            }
            block.classList.add('done', 'failed');
        });
        // Clear _lastToolBlock pointer if it referred to a removed block.
        if (_lastToolBlock && !_lastToolBlock.isConnected) {
            _lastToolBlock = null;
        }
    }

    function _updateToolStreamBundleCount(bundle) {
        if (!bundle || !bundle.isConnected) {
            return;
        }
        const rows = bundle.querySelector('.nw-tool-stream-bundle-rows');
        const meta = bundle.querySelector('.nw-tool-stream-bundle-meta');
        if (!rows || !meta) {
            return;
        }
        const total = rows.querySelectorAll(':scope > .tool-block').length;
        const done = rows.querySelectorAll(':scope > .tool-block.nw-tool.done').length;
        if (!total) {
            meta.textContent = '';
        } else if (done < total) {
            meta.textContent = `${done} of ${total} done`;
        } else {
            meta.textContent = `${total} ${total === 1 ? 'action' : 'actions'}`;
        }
    }

    function _createToolStreamBundleShell() {
        const bid = `nw-tsb-${Date.now()}-${Math.random().toString(36).slice(2, 8)}`;
        const bundle = document.createElement('div');
        bundle.className = 'nw-tool-stream-bundle';
        bundle.innerHTML = `
            <button type="button" class="nw-tool-stream-bundle-toggle" aria-expanded="false" aria-controls="${bid}">
                <span class="nw-tool-stream-bundle-label">Workspace files</span>
                <span class="nw-tool-stream-bundle-meta"></span>
                <svg class="nw-tool-stream-bundle-chevron" width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><polyline points="6 9 12 15 18 9"/></svg>
            </button>
            <div id="${bid}" class="nw-tool-stream-bundle-rows" aria-hidden="true"></div>`;
        return bundle;
    }


    const TOOL_LABELS = {
        read_file:       { label: 'Read',     desc: 'Reading file' },
        list_files:      { label: 'Read',     desc: 'Listing files' },
        write_file:      { label: 'Write',    desc: 'Writing file' },
        bash:            { label: 'Bash',     desc: '' },
        run_code:        { label: 'Bash',     desc: 'Running code' },
        grep_file:       { label: 'Grep',     desc: 'Searching file' },
        grep:            { label: 'Grep',     desc: 'Searching' },
        search_datasets: { label: 'Search',   desc: 'Searching datasets' },
        run_extractor:   { label: 'Bash',     desc: 'Running extractor' },
        search_papers:   { label: 'Search',   desc: 'Searching papers' },
        search_papers_v2:{ label: 'Search',   desc: 'Searching papers' },
        run_bfts:        { label: 'BFTS',     desc: 'Running tree search' },
        bfts_query:      { label: 'BFTS',     desc: 'Querying BFTS state' },
        bfts_stop:       { label: 'BFTS',     desc: 'Stopping BFTS' },
        bfts_status:     { label: 'BFTS',     desc: 'Status update' },
        prepare_bfts:    { label: 'Write',    desc: 'Preparing BFTS config' },
        ask_user:        { label: 'Ask',      desc: '' },
        chat:            { label: 'Chat',     desc: '' },
        route_to_agent:  { label: 'Route',    desc: 'Routing to agent' },
    };

    function _toolInputDisplay(tool, argsJson) {
        try {
            const parsed = JSON.parse(argsJson);
            if (tool === 'bash' || tool === 'run_code') return parsed.command || argsJson;
            if (tool === 'read_file' || tool === 'list_files') return parsed.path || argsJson;
            if (tool === 'write_file') return parsed.path || argsJson;
            if (tool === 'grep_file' || tool === 'grep') return `${parsed.path || ''} → ${parsed.pattern || ''}`;
            if (tool === 'run_bfts') return `${parsed.experiment_dir || '.'} (${parsed.config || 'bfts_config.yaml'})`;
            if (tool === 'bfts_query') return parsed.target || 'journal';
            if (tool === 'route_to_agent') return `${parsed.agent || ''}: ${parsed.task || ''}`;
            return parsed.command || parsed.path || parsed.question || parsed.message || argsJson;
        } catch (_) { return argsJson; }
    }

    function _parseWriteFileArgs(argsJson) {
        try {
            const parsed = JSON.parse(argsJson);
            return {
                path: parsed.path || '',
                content: parsed.content != null ? String(parsed.content) : '',
            };
        } catch (_) {
            return { path: '', content: '' };
        }
    }

    function _isCompactMarkdownWrite(tool, argsJson) {
        if (tool !== 'write_file') {
            return false;
        }
        const parsed = _parseWriteFileArgs(argsJson);
        return /\.md$/i.test(parsed.path || '');
    }

    function _inferWriteAction(resultText) {
        const normalized = String(resultText || '').trim().toLowerCase();
        if (!normalized) {
            return 'Saving';
        }
        if (/\b(created|made|new file)\b/.test(normalized)) {
            return 'Made';
        }
        if (/\b(updated|edited|modified|rewrote|patched)\b/.test(normalized)) {
            return 'Updated';
        }
        if (/\b(wrote|saved|written)\b/.test(normalized)) {
            return 'Saved';
        }
        return 'Saved';
    }

    // Action verbs per tool (active vs done)
    const _TOOL_ACTIONS = {
        // ── Research-flow tools (user-oriented labels, not internal names) ──
        search_papers:        { active: 'Searching papers', done: 'Searched papers' },
        search_papers_v2:     { active: 'Searching papers', done: 'Searched papers' },
        download_and_read:    { active: 'Downloading paper', done: 'Downloaded paper' },
        deep_analysis:        { active: 'Analyzing paper', done: 'Analyzed paper' },
        deep_analysis_batch:  { active: 'Analyzing papers', done: 'Analyzed papers' },
        write_instructions:   { active: 'Writing experimental plan', done: 'Wrote experimental plan' },
        finalize_scope:       { active: 'Locking in scope', done: 'Locked in scope' },
        ask_user_batch:       { active: 'Asking you a question', done: 'Asked you a question' },
        read_doc:             { active: 'Reading doc', done: 'Read doc' },
        read_url:             { active: 'Reading URL', done: 'Read URL' },
        search_datasets:      { active: 'Searching datasets', done: 'Searched datasets' },

        // ── System tools ──
        read_file:   { active: 'Reading file',  done: 'Read file' },
        list_files:  { active: 'Listing files', done: 'Listed files' },
        write_file:  { active: 'Writing file',  done: 'Wrote file' },
        // write_file_binary is the bridge action download_and_read uses to
        // persist a paper PDF on the client. Show it as a paper download
        // since that's what the user actually cares about.
        write_file_binary: { active: 'Downloading paper', done: 'Downloaded paper' },
        grep_file:   { active: 'Searching file', done: 'Searched file' },
        grep:        { active: 'Searching', done: 'Searched' },
        bash:        { active: 'Running',  done: 'Ran' },
        run_code:    { active: 'Running',  done: 'Ran' },
        run_extractor: { active: 'Extracting', done: 'Extracted' },
        run_bfts:    { active: 'Running BFTS', done: 'Ran BFTS' },
        bfts_query:  { active: 'Querying',   done: 'Queried' },
        bfts_stop:   { active: 'Stopping',   done: 'Stopped' },
        bfts_status: { active: 'Checking',   done: 'Checked' },
        prepare_bfts:{ active: 'Preparing',  done: 'Prepared' },
    };

    // ── Active-state verb rotators (same shell as the streaming card) ──────
    //
    // For long-running tools (paper search, deep analysis, plan write) we
    // reuse the EXACT same shell the streaming assistant card uses —
    // spinner dot + goofy-pill text element that crossfades between
    // synonyms. Same look and timing as "Rizzing…" / "Bla bli blu-ing…"
    // on the streaming card; just with a topical synonym pool per tool.
    //
    // First entry MUST equal `_TOOL_ACTIONS[tool].active` so the row's
    // initial render lines up with the rotation. Synonyms stay accurate
    // — no "Aura Farming" on a paper search.
    const _TOOL_VERB_ROTATIONS = {
        search_papers: [
            'Searching papers', 'Hunting citations', 'Sweeping arXiv',
            'Pulling abstracts', 'Scanning the literature',
        ],
        search_papers_v2: [
            'Searching papers', 'Hunting citations', 'Sweeping arXiv',
            'Pulling abstracts', 'Scanning the literature',
        ],
        search_datasets: [
            'Searching datasets', 'Probing HuggingFace', 'Scouring Kaggle',
            'Hunting benchmarks',
        ],
        download_and_read: [
            'Downloading paper', 'Fetching PDF', 'Pulling full text',
            'Reading the paper',
        ],
        deep_analysis: [
            'Analyzing paper', 'Reading like a reviewer', 'Stress-testing claims',
            'Channeling the critic', 'Cross-referencing methods',
        ],
        deep_analysis_batch: [
            'Analyzing papers', 'Reading like a reviewer', 'Stress-testing claims',
            'Channeling the critic', 'Cross-referencing methods',
        ],
        write_instructions: [
            'Writing experimental plan', 'Drafting recipe', 'Synthesizing findings',
            'Connecting the dots', 'Composing the brief',
        ],
        read_url: [
            'Reading URL', 'Fetching page', 'Extracting content',
        ],
        read_doc: [
            'Reading doc', 'Pulling context', 'Parsing the file',
        ],
    };

    // Active intervals keyed on the block element so we can clear them when
    // the row transitions to `.done` (or gets removed). WeakMap lets the
    // GC reclaim entries if a block gets removed without going through .done.
    const _verbRotators = new WeakMap();
    const _VERB_ROTATE_MS = 5200;  // match GOOFY_ROTATE_MS — same cadence as streaming pill

    function _startVerbRotation(block, tool) {
        const pool = _TOOL_VERB_ROTATIONS[tool];
        if (!pool || pool.length < 2) {
            return;
        }
        const reduceMotion = window.matchMedia?.('(prefers-reduced-motion: reduce)')?.matches;
        if (reduceMotion) {
            return;
        }
        let idx = 0;
        const tick = () => {
            // crossfadeGoofyPhrase looks for .nw-goofy-pill-text inside the
            // root and swaps its content with the same opacity transition
            // the streaming pill uses. So this rotator and the streaming
            // pill share visual language exactly.
            if (block.classList.contains('done') || !block.isConnected) {
                _stopVerbRotation(block);
                return;
            }
            idx = (idx + 1) % pool.length;
            crossfadeGoofyPhrase(block, pool[idx]);
        };
        const handle = setInterval(tick, _VERB_ROTATE_MS);
        _verbRotators.set(block, handle);
    }

    function _stopVerbRotation(block) {
        const handle = _verbRotators.get(block);
        if (handle !== undefined) {
            clearInterval(handle);
            _verbRotators.delete(block);
        }
    }

    /** Stop every active rotator across the chat. Called on the pipeline
     *  `done` / `error` event as a safety net for tool rows whose
     *  tool_result never arrived (some backend tools — search_papers_v2,
     *  search_datasets — return their results inline via `stream` rather
     *  than emitting a discrete tool_result event, so the row never
     *  transitions to `.done` and the rotator would spin forever).
     *  WeakMap can't be iterated, so we walk the DOM for active blocks. */
    function _stopAllVerbRotators() {
        const blocks = document.querySelectorAll('.tool-block.nw-tool:not(.done)');
        blocks.forEach((block) => {
            _stopVerbRotation(block);
            // Also visually mark the row as done so the spinner stops
            // and the row doesn't look perpetually mid-flight in the
            // saved transcript. We pick the verb's `.active` label since
            // we don't know whether the tool succeeded — it's still
            // accurate ("Searched papers" without ✓ checkmark detail).
            const tool = block.getAttribute('data-tool') || '';
            const argsJson = block.dataset.argsJson || '';
            const row = block.querySelector('.nw-tool-row');
            if (row) {
                row.innerHTML = _renderToolActionRow(tool, argsJson, 'done', '');
                block.classList.add('done', 'ok');
            }
        });
    }

    // Tools whose `args` are MEANT to be the UI (questionnaire, scope brief).
    // For everything else, hide the args chip — user only sees "Searching
    // papers" + spinner + ✓/✗.
    const _TOOLS_SHOW_ARGS = new Set(['ask_user_batch', 'finalize_scope']);

    // File icon (lucide "file-text" outline)
    const _FILE_ICON_SVG = '<svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"/><polyline points="14 2 14 8 20 8"/></svg>';
    const _TERMINAL_ICON_SVG = '<svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><polyline points="4 17 10 11 4 5"/><line x1="12" y1="19" x2="20" y2="19"/></svg>';

    function _filePillHtml(path, openable, asAnchor = false) {
        const safePath = String(path || '').trim() || 'file';
        const attrs = openable
            ? `data-file-link="true" data-file-path="${escapeAttribute(safePath)}" data-line-start="1" data-line-end="1"`
            : '';
        if (openable && asAnchor) {
            return `<a href="#" class="nw-file-pill" ${attrs}><span class="nw-file-pill-path">${escapeHtml(safePath)}</span></a>`;
        }
        const tag = openable ? 'button' : 'span';
        const typeAttr = openable ? 'type="button"' : '';
        return `<${tag} ${typeAttr} class="nw-file-pill" ${attrs}><span class="nw-file-pill-path">${escapeHtml(safePath)}</span></${tag}>`;
    }

    function _commandPillHtml(cmd) {
        const safe = String(cmd || '').trim() || 'command';
        const display = safe.length > 60 ? safe.slice(0, 57) + '…' : safe;
        return `<span class="nw-file-pill nw-cmd-pill">${_TERMINAL_ICON_SVG}<span class="nw-file-pill-path">${escapeHtml(display)}</span></span>`;
    }

    // Re-scan already-rendered prose for plain <code> spans that hold a
    // file path which is NOW a known workspace file, and upgrade them to
    // clickable file pills. Runs whenever a fresh files_list arrives —
    // closes the race where the agent's final reply renders before the
    // index learns about files written server-side earlier in the turn.
    // Only upgrades; never downgrades a real pill, never touches code
    // that isn't a known file (so non-path inline code stays as <code>).
    function _upgradeKnownPathCodeSpans() {
        if (!messagesEl || _filesByPath.size === 0) { return; }
        const codes = messagesEl.querySelectorAll('code');
        codes.forEach((code) => {
            // Skip code already inside a pill/anchor, and multi-token code.
            if (code.closest('.nw-file-pill') || code.closest('a')) { return; }
            const raw = (code.textContent || '').trim();
            if (!raw || /\s/.test(raw)) { return; }
            if (!looksLikeClickableFilePath(raw)) { return; }  // includes the existence check
            const pathForOpen = normalizeLooseFilePath(raw);
            if (!_isKnownWorkspaceFile(pathForOpen)) { return; }
            // Replace the <code> node with a clickable file pill.
            const tmp = document.createElement('span');
            tmp.innerHTML = _filePillHtml(pathForOpen, true, true);
            const pill = tmp.firstChild;
            if (pill) { code.replaceWith(pill); }
        });
    }

    function _toolPathFromArgs(tool, argsJson) {
        try {
            const parsed = JSON.parse(argsJson);
            if (tool === 'read_file' || tool === 'write_file' || tool === 'list_files') return parsed.path || '';
            if (tool === 'grep_file') return parsed.path || '';
            if (tool === 'prepare_bfts') return parsed.experiment_dir || parsed.path || '';
            return '';
        } catch (_) { return ''; }
    }

    function _toolCommandFromArgs(tool, argsJson) {
        try {
            const parsed = JSON.parse(argsJson);
            if (tool === 'bash' || tool === 'run_code') return parsed.command || '';
            if (tool === 'grep' || tool === 'grep_file') return parsed.pattern || '';
            if (tool === 'run_bfts') return parsed.config || 'bfts_config.yaml';
            if (tool === 'bfts_query') return parsed.target || '';
            return '';
        } catch (_) { return ''; }
    }

    // Cheap signal that a tool observation reported "file not found" or another
    // error. We don't want to render an openable pill for a path the agent
    // failed to read — clicking it just opens an empty editor + warning toast.
    const _TOOL_ERROR_RE = /\b(error|errno|not\s*found|no\s*such\s*file|cannot|could\s*not|failed)\b/i;
    function _toolResultIsError(result) {
        if (result == null) { return false; }
        const s = String(result);
        if (!s) { return false; }
        // First ~200 chars is enough — tool outputs put errors at the top.
        return _TOOL_ERROR_RE.test(s.slice(0, 200));
    }

    function _renderToolActionRow(tool, argsJson, state, result) {
        // state: 'active' | 'done'
        const verbs = _TOOL_ACTIONS[tool] || { active: tool, done: tool };
        const verb = verbs[state] || verbs.active;
        const checkIcon = state === 'done' ? '<svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5" stroke-linecap="round" stroke-linejoin="round" style="vertical-align:-1px;margin-right:3px"><polyline points="20 6 9 17 4 12"></polyline></svg>' : '';

        // Hide args chip for high-level research tools — the user just sees
        // "Searching papers" + spinner + ✓. File tools and bash still show
        // their path/command chip because that's the primary affordance.
        // ask_user_batch and finalize_scope render their own custom cards
        // upstream (renderQuestionnaire / renderScopeBrief) and bypass this
        // function, so they're not in the showcase here.
        const fileBackedTool = ['read_file', 'write_file', 'list_files', 'grep_file'].includes(tool);
        const commandBackedTool = ['bash', 'run_code'].includes(tool);
        if (!fileBackedTool && !commandBackedTool && !_TOOLS_SHOW_ARGS.has(tool)) {
            // ACTIVE state for long-running research tools: use the same
            // spinner-dot + crossfading-goofy-pill shell the streaming
            // assistant card uses. The .nw-goofy-pill-text element is
            // what _startVerbRotation crossfades through the synonym pool.
            // DONE state: drop the spinner shell and just show the check
            // + verb so it reads as completed.
            if (state === 'active') {
                return (
                    `<div class="answer-status-stack nw-tool-pulse" aria-hidden="true">`
                    + `<span class="answer-status-spinner"></span>`
                    + `<div class="answer-status-pill nw-goofy-pill">`
                    + `<span class="nw-goofy-pill-text">${escapeHtml(verb)}</span>`
                    + `</div>`
                    + `</div>`
                );
            }
            return `<span class="nw-action-verb">${checkIcon}${escapeHtml(verb)}</span>`;
        }

        const filePath = _toolPathFromArgs(tool, argsJson);
        const command  = _toolCommandFromArgs(tool, argsJson);
        let chip = '';
        if (filePath) {
            // Files are openable for read/write/list — UNLESS the observation
            // came back with an error (e.g. read_file on a missing path). In
            // that case render a disabled span so the user can't click into a
            // non-existent file. While the call is still 'active' we
            // optimistically allow the click.
            const failed = state === 'done' && _toolResultIsError(result);
            const openable = fileBackedTool && !failed;
            chip = _filePillHtml(filePath, openable);
        } else if (command) {
            chip = _commandPillHtml(command);
        } else {
            chip = `<span class="nw-file-pill nw-cmd-pill">${_TERMINAL_ICON_SVG}<span class="nw-file-pill-path">${escapeHtml(tool)}</span></span>`;
        }
        return `<span class="nw-action-verb">${checkIcon}${escapeHtml(verb)}</span>${chip}`;
    }

    // ── Plan checklist (live TODO list) ───────────────────────────────────────
    let _currentPlanBlock = null;  // DOM node of the active plan card (for plan_update targets)
    let _currentPlanItems = [];     // mirror of backend checklist so updates can re-render

    function _planIconFor(status) {
        if (status === 'done') {
            return '<svg class="plan-check" width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5" stroke-linecap="round" stroke-linejoin="round"><polyline points="20 6 9 17 4 12"/></svg>';
        }
        if (status === 'in_progress') {
            return '<svg class="plan-check" width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="10"/><polyline points="12 6 12 12 16 14"/></svg>';
        }
        return '<svg class="plan-check" width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><rect x="4" y="4" width="16" height="16" rx="3"/></svg>';
    }

    function _normalizeChecklist(input) {
        if (!Array.isArray(input)) { return []; }
        return input.map(it => {
            if (it && typeof it === 'object') {
                return { text: String(it.text || ''), status: String(it.status || 'pending') };
            }
            return { text: String(it), status: 'pending' };
        });
    }

    function _renderPlanItems(items) {
        return items.map((it, i) => {
            const cls = `plan-item plan-${it.status || 'pending'}`;
            const text = (it.text || '').replace(/[<>&]/g, c => ({'<':'&lt;','>':'&gt;','&':'&amp;'}[c]));
            return `<li class="${cls}" data-index="${i}">${_planIconFor(it.status)}<span class="plan-item-text">${text}</span></li>`;
        }).join('');
    }

    function renderPlanChecklist(args) {
        hideTypingIndicator();
        finalizeStream();
        _sealToolStreamBundle();
        const checklist = _normalizeChecklist(args.checklist);
        const steps = Array.isArray(args.steps) ? args.steps : [];
        const rationale = String(args.rationale || '');
        _currentPlanItems = checklist;

        const stepsHtml = steps.length
            ? `<div class="plan-section-label">Steps</div><ol class="plan-steps">${steps.map(s => `<li>${String(s).replace(/[<>&]/g, c => ({'<':'&lt;','>':'&gt;','&':'&amp;'}[c]))}</li>`).join('')}</ol>`
            : '';
        const checklistHtml = checklist.length
            ? `<div class="plan-section-label">Update Todos</div><ul class="plan-checklist">${_renderPlanItems(checklist)}</ul>`
            : '';
        const rationaleHtml = rationale
            ? `<div class="plan-rationale">${rationale.replace(/[<>&]/g, c => ({'<':'&lt;','>':'&gt;','&':'&amp;'}[c]))}</div>`
            : '';
        const innerHtml = `
            <div class="nw-plan-header"><span class="plan-title">Plan</span></div>
            ${rationaleHtml}
            ${checklistHtml}
            ${stepsHtml}
        `;

        // In-turn replacement: if the agent already emitted a plan card this
        // turn, the LLM is revising — overwrite the existing card instead of
        // stacking a second one. _currentPlanBlock is reset per turn in
        // sendMessage(), so cross-turn plans still get their own card.
        if (_currentPlanBlock && _currentPlanBlock.isConnected) {
            _currentPlanBlock.innerHTML = innerHtml;
            // Brief visual ping so the user notices the card was updated
            // rather than thinking it just sat there.
            _currentPlanBlock.classList.remove('nw-plan-revised');
            // force reflow so the animation re-triggers
            void _currentPlanBlock.offsetWidth;
            _currentPlanBlock.classList.add('nw-plan-revised');
            scrollBottom();
            return;
        }

        const block = document.createElement('div');
        block.className = 'msg nw-plan-block';
        block.innerHTML = innerHtml;
        _groupAppend(block);
        _currentPlanBlock = block;
        scrollBottom();
    }

    /** Drop redundant "Custom range" chip when Other… covers custom input. */
    function _filterQuestionnaireSelectOptions(options, allowOther) {
        const arr = Array.isArray(options) ? options.slice() : [];
        if (!allowOther || !arr.length) { return arr; }
        return arr.filter((o) => !/^custom\s*range$/i.test(String(o).trim()));
    }

    /** Strip trailing boilerplate sometimes appended to the finalized question. */
    function _stripScopeQuestionBoilerplate(s) {
        return String(s || '')
            .trim()
            .replace(/\s+in\s+a\s+custom\s+time\s+range\.?$/i, '')
            .trim();
    }

    // ── Questionnaire (ask_user_batch) ───────────────────────────────────────
    // Scoping agent emits ONE batch of questions in a single tool call.
    // Render them as a form (single-select chips, multi-select chips, text,
    // textarea) + submit-all. Unanswered fields default to "_skip". Answers are
    // JSON.stringified into the user_answer event so the backend tool's
    // wait_user_answer() resolves with the whole batch at once.
    //
    // Sentinels in the submitted dict (the agent prompt knows to look for):
    //   "_skip"       → user skipped; agent should pick a sensible default
    //   "_other:..."  → user typed a custom value into the "Other..." input
    function renderQuestionnaireCard(args) {
        // Do NOT hide the typing indicator before we've built the form.
        // Tearing it down here used to leave a blank ~100-300ms gap while
        // the questionnaire DOM was being constructed. Order is now:
        //   1. Build form DOM
        //   2. Append to chat
        //   3. THEN hide indicator + finalize stream
        // So the user sees the typing pulse continuously until the form
        // is on screen.
        _sealToolStreamBundle();
        const questions = Array.isArray(args.questions) ? args.questions : [];
        if (!questions.length) {
            // No content to render — still clean up indicators so the UI
            // isn't stuck "thinking" forever.
            hideTypingIndicator();
            finalizeStream();
            return;
        }

        const block = document.createElement('div');
        block.className = 'msg nw-questionnaire-block';
        const headerHtml = `
            <div class="nw-questionnaire-header">
                <span class="nw-questionnaire-title">Quick questions</span>
            </div>
        `;

        const sectionsHtml = questions.map((q, idx) => _renderQuestionSection(q, idx)).join('');
        const footerHtml = `
            <div class="nw-questionnaire-footer">
                <button class="nw-questionnaire-submit" type="button">Continue</button>
            </div>
        `;
        block.innerHTML = headerHtml + `<div class="nw-questionnaire-body">${sectionsHtml}</div>` + footerHtml;
        _groupAppend(block);
        // Now that the form is on screen, tear down the streaming shell +
        // typing indicator. The next paint will swap them in a single
        // frame instead of showing a gap.
        hideTypingIndicator();
        finalizeStream({ discardEmptyShell: true });
        scrollBottom();

        _wireQuestionnaireCard(block, questions);
    }

    function _renderQuestionSection(q, idx) {
        const safeId = String(q.id || '').replace(/[^a-zA-Z0-9_-]/g, '_') || `q${idx}`;
        const labelEsc = escapeHtml(String(q.label || ''));
        const helpTitle = q.help ? escapeAttribute(String(q.help)) : '';
        const helpBtn = q.help
            ? `<button type="button" class="nw-q-help-btn" title="${helpTitle}" aria-label="${helpTitle}"><svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="10"/><path d="M9.09 9a3 3 0 0 1 5.83 1c0 2-3 3-3 3"/><path d="M12 17h.01"/></svg></button>`
            : '';
        const labelRow = `<div class="nw-q-label-row"><span class="nw-q-label">${labelEsc}</span>${helpBtn}</div>`;
        const allowOther = !!q.allow_other;
        const placeholder = escapeAttribute(String(q.placeholder || ''));

        let bodyHtml = '';
        if (q.type === 'single_select' || q.type === 'multi_select') {
            const options = _filterQuestionnaireSelectOptions(q.options, allowOther);
            const chips = options.map((opt, i) => {
                const optEsc = escapeHtml(String(opt));
                return `<button type="button" class="nw-q-chip" data-q="${safeId}" data-opt-idx="${i}" data-opt-value="${escapeAttribute(String(opt))}">${optEsc}</button>`;
            }).join('');
            // Always show "Other…" chip so users can write their own answer
            const otherChip = `<button type="button" class="nw-q-chip nw-q-chip-other" data-q="${safeId}" data-opt-other="1">Other…</button>`;
            const otherInput = `<input type="text" class="nw-q-other-input hidden" data-q="${safeId}" placeholder="Type your own…" />`;
            bodyHtml = `<div class="nw-q-chips">${chips}${otherChip}</div>${otherInput}`;
        } else if (q.type === 'textarea') {
            bodyHtml = `<textarea class="nw-q-textarea" data-q="${safeId}" rows="3" placeholder="${placeholder}"></textarea>`;
        } else {
            // text (single line) — also default for unknown types
            bodyHtml = `<input type="text" class="nw-q-text" data-q="${safeId}" placeholder="${placeholder}" />`;
        }

        return `
            <div class="nw-q-section" data-q-section="${safeId}" data-q-type="${escapeAttribute(String(q.type || 'text'))}">
                ${labelRow}
                ${bodyHtml}
            </div>
        `;
    }

    function _wireQuestionnaireCard(block, questions) {
        // For each section, manage selection state on the chips. Multi-select
        // toggles, single-select swaps. "Other…" reveals the text input and
        // deselects other chips (single) or coexists with multi.
        const sections = block.querySelectorAll('.nw-q-section');
        const sectionState = new Map();   // qid -> {type, value}
        questions.forEach(q => {
            const safeId = String(q.id || '').replace(/[^a-zA-Z0-9_-]/g, '_') || '';
            sectionState.set(safeId, { type: q.type, value: null });
        });

        function setActive(qid, opts) {
            const sec = block.querySelector(`[data-q-section="${qid}"]`);
            if (!sec) { return; }
            sec.querySelectorAll('.nw-q-chip').forEach(el => el.classList.remove('selected'));
            if (opts.activeIndices) {
                opts.activeIndices.forEach(i => {
                    const el = sec.querySelector(`.nw-q-chip[data-opt-idx="${i}"]`);
                    if (el) { el.classList.add('selected'); }
                });
            }
            if (opts.activeOther) {
                const el = sec.querySelector('.nw-q-chip[data-opt-other="1"]');
                if (el) { el.classList.add('selected'); }
            }
        }

        sections.forEach(sec => {
            const qid = sec.getAttribute('data-q-section');
            const qtype = sec.getAttribute('data-q-type');
            const state = sectionState.get(qid);
            if (!state) { return; }

            const otherInput = sec.querySelector('.nw-q-other-input');

            sec.querySelectorAll('.nw-q-chip').forEach(chip => {
                chip.addEventListener('click', () => {
                    if (chip.dataset.optOther) {
                        const otherAlreadySelected = chip.classList.contains('selected');
                        if (otherAlreadySelected) {
                            // Toggle off — hide input and deselect
                            if (otherInput) { otherInput.classList.add('hidden'); otherInput.value = ''; }
                            if (qtype === 'single_select') {
                                state.value = null;
                                setActive(qid, { activeIndices: [] });
                            } else {
                                const arr = Array.isArray(state.value) ? state.value.filter(v => !(typeof v === 'string' && v.startsWith('_other:'))) : [];
                                state.value = arr;
                                const activeIndices = Array.from(sec.querySelectorAll('.nw-q-chip[data-opt-value]'))
                                    .filter(el => arr.includes(el.dataset.optValue))
                                    .map(el => Number(el.dataset.optIdx));
                                setActive(qid, { activeIndices });
                            }
                            return;
                        }
                        // Other → reveal input. For single, deselect option chips.
                        if (otherInput) {
                            otherInput.classList.remove('hidden');
                            otherInput.focus();
                        }
                        if (qtype === 'single_select') {
                            state.value = '_other:';   // pending; updated on input
                            setActive(qid, { activeOther: true });
                        } else {
                            // multi_select: keep prior chips selected; mark Other active
                            const arr = Array.isArray(state.value) ? state.value : [];
                            if (!arr.some(v => typeof v === 'string' && v.startsWith('_other:'))) {
                                arr.push('_other:');
                            }
                            state.value = arr;
                            const activeIndices = arr
                                .map((v, i) => v && !String(v).startsWith('_other:') ? sec.querySelector(`.nw-q-chip[data-opt-value="${CSS.escape(String(v))}"]`) : null)
                                .filter(Boolean)
                                .map(el => Number(el.dataset.optIdx));
                            setActive(qid, { activeIndices, activeOther: true });
                        }
                        return;
                    }
                    // Regular option chip
                    if (otherInput) { otherInput.classList.add('hidden'); otherInput.value = ''; }
                    const optValue = chip.dataset.optValue || '';
                    if (qtype === 'multi_select') {
                        const arr = Array.isArray(state.value) ? state.value.filter(v => v !== '_skip' && !(typeof v === 'string' && v.startsWith('_other:'))) : [];
                        const present = arr.indexOf(optValue);
                        if (present >= 0) {
                            arr.splice(present, 1);
                        } else {
                            arr.push(optValue);
                        }
                        state.value = arr;
                        const activeIndices = Array.from(sec.querySelectorAll('.nw-q-chip[data-opt-value]'))
                            .filter(el => arr.includes(el.dataset.optValue))
                            .map(el => Number(el.dataset.optIdx));
                        setActive(qid, { activeIndices });
                    } else {
                        // single_select — clicking the already-selected chip deselects it
                        if (state.value === optValue) {
                            state.value = null;
                            setActive(qid, { activeIndices: [] });
                        } else {
                            state.value = optValue;
                            setActive(qid, { activeIndices: [Number(chip.dataset.optIdx)] });
                        }
                    }
                });
            });

            if (otherInput) {
                otherInput.addEventListener('input', () => {
                    const txt = otherInput.value;
                    if (qtype === 'multi_select') {
                        const arr = Array.isArray(state.value) ? state.value.filter(v => !(typeof v === 'string' && v.startsWith('_other:'))) : [];
                        if (txt) { arr.push(`_other:${txt}`); }
                        state.value = arr;
                    } else {
                        state.value = `_other:${txt}`;
                    }
                });
            }

            const textInput = sec.querySelector('.nw-q-text, .nw-q-textarea');
            if (textInput) {
                textInput.addEventListener('input', () => {
                    state.value = textInput.value;
                });
            }
        });

        const submitBtn = block.querySelector('.nw-questionnaire-submit');
        submitBtn.addEventListener('click', () => {
            // Collect answers. Empty / null → "_skip" (sentinel for "agent picks").
            const answers = {};
            for (const q of questions) {
                const safeId = String(q.id || '').replace(/[^a-zA-Z0-9_-]/g, '_') || '';
                const state = sectionState.get(safeId);
                let v = state ? state.value : null;
                if (v === null || v === undefined || v === '' || (Array.isArray(v) && v.length === 0)) {
                    v = '_skip';
                }
                answers[q.id] = v;
            }

            // Lock the card visually so the user can see what they submitted
            // but can't re-edit (matches single-ask_user behavior — once
            // answered, the bubble stays in chat as history).
            block.classList.add('submitted');
            block.querySelectorAll('button, input, textarea').forEach(el => {
                el.disabled = true;
            });
            submitBtn.textContent = 'Submitted';

            // Send as user_answer (JSON-stringified). Backend's
            // ask_user_batch tool wraps wait_user_answer and returns this
            // string straight to the agent.
            vscode.postMessage({ type: 'user_answer', text: JSON.stringify(answers) });
            setStatus('thinking', 'active');
            showTypingIndicator();
        });
    }

    // ── Scope brief (from scoping agent) ──────────────────────────────────────
    // When scoping finishes, it calls finalize_scope(...). The action event
    // lands here with tool='finalize_scope'. Render as a structured card so
    // the user can see (and trust) what exploration is about to search for.
    function renderScopeBrief(args) {
        hideTypingIndicator();
        finalizeStream();
        _sealToolStreamBundle();
        const esc = (s) => String(s ?? '').replace(/[<>&]/g, c => ({'<':'&lt;','>':'&gt;','&':'&amp;'}[c]));
        const pillRaw = String(args.pill || 'general').trim();
        const q          = esc(_stripScopeQuestionBoilerplate(args.research_question || ''));
        const keywords   = Array.isArray(args.keywords) ? args.keywords : [];
        const yearFrom   = args.year_from;
        const yearTo     = args.year_to;
        const sort       = esc(sentenceCaseDisplay(args.sort || 'relevance'));
        const depth      = esc(sentenceCaseDisplay(args.depth || 'thorough'));
        const openAccess = !!args.open_access_only;
        const notes      = esc(args.notes || '');

        const kwChips = keywords.length
            ? keywords.map(k => `<span class="scope-chip">${esc(k)}</span>`).join('')
            : '<span class="scope-muted">(none)</span>';
        const years = (yearFrom || yearTo)
            ? `${yearFrom || '…'}–${yearTo || '…'}`
            : sentenceCaseDisplay('any');
        const pillLabel = titleCaseWords(pillRaw.replace(/_/g, ' '));

        const block = document.createElement('div');
        block.className = 'msg nw-scope-block';
        block.innerHTML = `
            <div class="nw-scope-header">
                <span class="scope-title">Research scope</span>
                <span class="scope-pill">${esc(pillLabel)}</span>
            </div>
            ${q ? `<div class="scope-question">${q}</div>` : ''}
            <div class="scope-fields">
                <div class="scope-field">
                    <div class="scope-field-label">Keywords</div>
                    <div class="scope-field-value scope-field-chips">${kwChips}</div>
                </div>
                <div class="scope-field-grid">
                    <div class="scope-field">
                        <div class="scope-field-label">Years</div>
                        <div class="scope-field-value">${esc(years)}</div>
                    </div>
                    <div class="scope-field">
                        <div class="scope-field-label">Sort</div>
                        <div class="scope-field-value">${sort}</div>
                    </div>
                    <div class="scope-field">
                        <div class="scope-field-label">Depth</div>
                        <div class="scope-field-value">${depth}</div>
                    </div>
                    <div class="scope-field">
                        <div class="scope-field-label">Access</div>
                        <div class="scope-field-value">${openAccess ? esc(sentenceCaseDisplay('open-access only')) : esc(sentenceCaseDisplay('any'))}</div>
                    </div>
                </div>
            </div>
            ${notes ? `<div class="scope-notes"><div class="scope-field-label">Notes</div>${notes}</div>` : ''}
        `;
        _groupAppend(block);
        scrollBottom();
    }

    function applyPlanUpdate(args) {
        const idx = Number(args.index);
        const status = String(args.status || 'done');
        // Prefer the authoritative checklist from the backend payload; fall back
        // to local mutation if it wasn't included.
        if (Array.isArray(args.checklist) && args.checklist.length) {
            _currentPlanItems = _normalizeChecklist(args.checklist);
        } else if (Number.isFinite(idx) && idx >= 0 && idx < _currentPlanItems.length) {
            _currentPlanItems[idx] = { ..._currentPlanItems[idx], status };
        } else {
            return;
        }
        if (!_currentPlanBlock) {
            // Plan_update arrived before plan — synthesize a minimal card so the
            // UI still shows progress.
            renderPlanChecklist({ checklist: _currentPlanItems });
            return;
        }
        const list = _currentPlanBlock.querySelector('.plan-checklist');
        if (list) {
            list.innerHTML = _renderPlanItems(_currentPlanItems);
        }
        scrollBottom();
    }

    function appendToolCall(_agent, tool, argsJson) {
        hideTypingIndicator();
        finalizeStream();
        resetNoteweaveEventDedup();

        // Every tool call is persisted on disk so reopening a saved chat
        // shows the full trail — even for tools we hide from the live UI.
        _pushSessionMsg({ type: 'tool_call', tool, agent: _agent || '', args: argsJson });

        // Suppress tool calls that just duplicate the actual chat response.
        // Search tools used to be hidden in auto mode because the backend
        // also streamed "Searching papers..." as assistant text — that
        // text stream was removed earlier this session, so the tool row
        // is now the ONLY visual feedback during a search. Showing it
        // gives the user a proper "Searching papers" pill with spinner
        // instead of just the goofy phrase rotator running on an empty
        // card.
        const HIDDEN_TOOLS = ['chat', 'route_to_agent', 'ask_user', 'ask_user_batch'];
        if (HIDDEN_TOOLS.includes(tool)) {
            _lastToolBlock = null;
            return;
        }

        if (!_isWorkspaceFileStreamTool(tool, argsJson)) {
            _sealToolStreamBundle();
        }

        const block = document.createElement('div');
        block.className = 'tool-block nw-tool';
        block.setAttribute('data-tool', tool);
        block.dataset.argsJson = argsJson || '';

        // Deduplicate: if same tool+path as the previous tool block, replace it
        const newPath = _toolPathFromArgs(tool, argsJson);
        if (_lastToolBlock && _lastToolBlock.getAttribute('data-tool') === tool && newPath) {
            const prevPath = _toolPathFromArgs(tool, _lastToolBlock.dataset.argsJson || '');
            if (prevPath === newPath) {
                const prevBundle = _lastToolBlock.closest('.nw-tool-stream-bundle');
                _lastToolBlock.remove();
                if (prevBundle) {
                    _updateToolStreamBundleCount(prevBundle);
                }
            }
        }

        block.innerHTML = `<div class="nw-tool-row">${_renderToolActionRow(tool, argsJson, 'active')}</div>`;

        if (_isWorkspaceFileStreamTool(tool, argsJson)) {
            // Per-paper artifact writes (analysis.md, paper.pdf) get their
            // OWN dropdown — never batched with the previous paper's. The
            // backend emits them write→CTA→write→CTA, and the user expects
            // each "Workspace files" group to map to exactly one paper.
            // Other workspace tools (reads, lists, papers_found.md) still
            // accumulate into a shared bundle as before.
            const isStandalonePaperWrite = _isPerPaperArtifactWrite(tool, argsJson);
            let rowsHost = null;
            if (!isStandalonePaperWrite && _openToolStreamBundle && _openToolStreamBundle.isConnected) {
                rowsHost = _openToolStreamBundle.querySelector('.nw-tool-stream-bundle-rows');
            }
            if (!rowsHost) {
                _sealToolStreamBundle();
                const bundle = _createToolStreamBundleShell();
                _groupAppend(bundle);
                rowsHost = bundle.querySelector('.nw-tool-stream-bundle-rows');
                // A standalone paper-write bundle isn't kept "open" for the
                // next tool to join — seal it conceptually by NOT tracking
                // it as the active bundle. The next paper write makes its
                // own fresh bundle.
                _openToolStreamBundle = isStandalonePaperWrite ? null : bundle;
                if (isStandalonePaperWrite) {
                    // Still need a host ref for this single row.
                    rowsHost = bundle.querySelector('.nw-tool-stream-bundle-rows');
                    rowsHost.appendChild(block);
                    _updateToolStreamBundleCount(bundle);
                    _lastToolBlock = block;
                    _startVerbRotation(block, tool);
                    scrollBottom();
                    return;
                }
            }
            rowsHost.appendChild(block);
            _updateToolStreamBundleCount(_openToolStreamBundle);
        } else {
            _groupAppend(block);
        }

        _lastToolBlock = block;
        // Kick off the verb rotator for tools that take >5s. Tools not in
        // _TOOL_VERB_ROTATIONS (read_file, write_file, bash, etc.) skip
        // this entirely — they finish too fast for rotation to be useful.
        _startVerbRotation(block, tool);
        scrollBottom();
    }

    function appendToolResult(_tool, result) {
        // Persist even when there is no active live tool card (the call may
        // have been a hidden-tools-list entry). Tool name is preferred from
        // the live block; fall back to the arg if provided.
        const toolName = (_lastToolBlock && _lastToolBlock.getAttribute('data-tool')) || _tool || '';
        _pushSessionMsg({ type: 'tool_result', tool: toolName, result: String(result || '') });

        if (!_lastToolBlock) { return; }
        const tool = _lastToolBlock.getAttribute('data-tool') || '';
        const argsJson = _lastToolBlock.dataset.argsJson || '';
        const isError = _toolResultIsError(result);

        // Paper-download rows that errored (write_file_binary) shouldn't
        // leave a "Downloaded paper" pill in the Workspace files bundle —
        // there's no file on disk for the user to click, and the agent's
        // text already explains it failed. Drop the row entirely so the
        // bundle reflects what actually landed.
        if (isError && tool === 'write_file_binary') {
            const bundleForMeta = _lastToolBlock.closest('.nw-tool-stream-bundle');
            _stopVerbRotation(_lastToolBlock);
            _lastToolBlock.remove();
            _lastToolBlock = null;
            if (bundleForMeta) {
                _updateToolStreamBundleCount(bundleForMeta);
                // Bundle is now empty? Remove the whole shell.
                const rows = bundleForMeta.querySelector('.nw-tool-stream-bundle-rows');
                if (rows && !rows.children.length) {
                    bundleForMeta.remove();
                    if (_openToolStreamBundle === bundleForMeta) {
                        _openToolStreamBundle = null;
                    }
                }
            }
            scrollBottom();
            return;
        }

        const row = _lastToolBlock.querySelector('.nw-tool-row');
        if (row) {
            row.innerHTML = _renderToolActionRow(tool, argsJson, 'done', result);
            _lastToolBlock.classList.add('done', isError ? 'failed' : 'ok');
            // Stop the active-verb rotator now that the row is `.done`.
            _stopVerbRotation(_lastToolBlock);
        }
        const bundleForMeta = _lastToolBlock && _lastToolBlock.closest('.nw-tool-stream-bundle');
        _lastToolBlock = null;
        if (bundleForMeta) {
            _updateToolStreamBundleCount(bundleForMeta);
        }
        scrollBottom();
    }

    function appendDraftSection(title, content) {
        resetNoteweaveEventDedup();
        const div = document.createElement('div');
        div.className = 'msg agent';
        div.innerHTML = `
            <div class="msg-role">draft</div>
            <div class="msg-body draft-section">
                <div class="draft-section-title">${escapeHtml(title)}</div>
                <pre>${escapeHtml(content)}</pre>
            </div>`;
        _groupAppend(div);
        _pushSessionMsg({ type: 'agent', agent: 'draft', text: `${title}\n${content}` });
        scrollBottom();
    }

    function appendSystemMessage(text) {
        hideTypingIndicator();
        const { element, eventKey, reused } = _appendSystemMsgEl(text);
        if (reused && _lastNoteweaveEventSessionIndex >= 0) {
            currentSessionMsgs[_lastNoteweaveEventSessionIndex] = { type: 'system', text };
            if (eventKey) {
                rememberNoteweaveEvent(eventKey, element, _lastNoteweaveEventSessionIndex);
            }
        } else {
            const sessionIndex = _pushSessionMsg({ type: 'system', text });
            if (eventKey) {
                rememberNoteweaveEvent(eventKey, element, sessionIndex);
            } else {
                resetNoteweaveEventDedup();
            }
        }
        scrollBottom();
    }

    function buildSessionTlDr() {
        const candidateTexts = currentSessionMsgs
            .filter((entry) => entry && (entry.type === 'agent' || entry.type === 'draft'))
            .map((entry) => extractTlDr(entry.text || '').content)
            .map((text) => String(text || '').trim())
            .filter(Boolean)
            .filter((text) => !/^(searching papers|routing to agent|searching datasets|preparing|status update|logged in successfully|logged out successfully)\b/i.test(text));

        const sourceText = candidateTexts.join('\n\n').trim();
        if (!sourceText) {
            return '';
        }

        const flattened = sourceText
            .replace(/```[\s\S]*?```/g, ' ')
            .replace(/#{1,6}\s+/g, '')
            .replace(/[*_`>#-]/g, ' ')
            .replace(/\[[^\]]+\]\(([^)]+)\)/g, '$1')
            .replace(/\s+/g, ' ')
            .trim();

        if (!flattened) {
            return '';
        }

        const sentences = flattened.match(/[^.!?]+(?:[.!?]+|$)/g)?.map((part) => part.trim()).filter(Boolean) || [flattened];
        const summary = sentences.slice(0, 3).join(' ').trim() || flattened;
        return summary.length > 280 ? `${summary.slice(0, 277).trimEnd()}…` : summary;
    }

    function appendSessionTlDr() {
        resetNoteweaveEventDedup();
        const div = document.createElement('div');
        div.className = 'msg system session-summary-msg';
        div.innerHTML = `
            <div class="msg-role"><img src="${_symbolLogoSrc}" alt="Noteweave" class="system-logo" /></div>
            <div class="msg-body">completed</div>`;
        messagesEl.appendChild(div);
        _pushSessionMsg({ type: 'system', text: 'completed' });
        scrollBottom();
    }

    function _appendSystemMsgEl(text) {
        const eventKey = classifyNoteweaveEvent(text);
        const reused = !!eventKey && _lastNoteweaveEventEl && _lastNoteweaveEventKey === eventKey;
        const div = reused ? _lastNoteweaveEventEl : document.createElement('div');
        const shouldFormat = shouldFormatRichText(text);
        if (shouldFormat) {
            div.className = 'msg nw-response';
            div.innerHTML = `<div class="msg-body formatted-answer">${renderAssistantAnswer(text)}</div>`;
        } else {
            div.className = 'msg system';
            div.innerHTML = `<div class="msg-role"><img src="${_symbolLogoSrc}" alt="Noteweave" class="system-logo" /></div><div class="msg-body">${escapeHtml(text)}</div>`;
        }
        if (shouldFormat) { renderPendingKatex(div); }
        if (!reused) {
            messagesEl.appendChild(div);
        }
        return { element: div, eventKey, reused };
    }

    function appendLoginPromptMessage(text) {
        resetNoteweaveEventDedup();
        document.getElementById('login-prompt-banner')?.remove();
        const banner = document.createElement('div');
        banner.id = 'login-prompt-banner';
        banner.className = 'restart-banner';
        banner.innerHTML = `
            <div class="restart-title">Login</div>
            <div class="restart-sub">Access your account to continue.</div>
            <div class="session-choice-actions">
                <button type="button" class="restart-action-primary" id="btn-login-prompt-login">Login</button>
            </div>`;
        messagesEl.appendChild(banner);
        document.getElementById('btn-login-prompt-login')?.addEventListener('click', () => {
            requestLogin();
        });
        _pushSessionMsg({ type: 'system', text: text });
        scrollBottom();
    }

    // "No workspace open" — same card chrome as welcome back; Open folder
    // posts to the host for the native folder picker.
    function appendNoWorkspaceMessage(text) {
        resetNoteweaveEventDedup();
        document.getElementById('no-workspace-footer')?.remove();
        // Gate the rest of the UI: hides the chat composer via CSS — there's
        // nothing to type until a folder is open.
        document.body.classList.add('nw-no-workspace');

        // Render the full centered welcome state: logo + greeting (if signed
        // in) + a centered card prompting the user to open a folder. Matches
        // the design mock. The folder-open card replaces the old bottom-
        // docked bar so the empty state reads as a clear single CTA.
        const src = _welcomeLogoSrc || '';
        const greeting = _userName
            ? `<div class="welcome-greeting">Welcome, ${escapeHtml(_firstName(_userName))}!</div>`
            : '';
        const folderIcon = '<svg width="22" height="22" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M20 20a2 2 0 0 0 2-2V8a2 2 0 0 0-2-2h-7.9a2 2 0 0 1-1.69-.9L9.6 3.9A2 2 0 0 0 7.93 3H4a2 2 0 0 0-2 2v13a2 2 0 0 0 2 2Z"/></svg>';
        messagesEl.innerHTML = `
          <div id="welcome-screen" class="nw-no-workspace-welcome">
            <img class="welcome-logo" src="${src}" alt="Noteweave" />
            ${greeting}
            <div class="nw-open-folder-card">
              <div class="nw-open-folder-icon">${folderIcon}</div>
              <div class="nw-open-folder-text">Select or open a folder to<br>begin your research</div>
              <button type="button" class="nw-open-folder-btn" id="btn-workspace-open">Open Folder</button>
            </div>
          </div>`;
        document.getElementById('btn-workspace-open')?.addEventListener('click', () => {
            try { vscode.postMessage({ type: 'open_folder' }); } catch (e) { console.warn('[NW] open_folder post failed', e); }
        });

        _pushSessionMsg({ type: 'system', text: text || 'No workspace open.' });
    }

    // Canonical user-facing message for any backend/api failure. Mirrors
    // the backend's SAFE_USER_ERROR_MESSAGE constant in services/pipeline.py.
    // We intentionally override whatever `text` was passed in — exception
    // strings, prompt fragments, or LLM error bodies must never reach the
    // user. Keep these two strings in sync if either changes.
    //
    // The copy is intentionally neutral: most "errors" that surface here
    // are transient (deploy in progress, worker restart, network blip).
    // Telling users to email support for what's a 30-second outage is
    // worse than a calm "we're on it." If support is needed they'll find
    // the contact page in their own time.
    const SAFE_USER_ERROR_HTML =
        '<strong>Our systems are temporarily down.</strong><br>' +
        "We're on it — they should be back shortly. Please retry in a moment.";
    const SAFE_USER_ERROR_TEXT =
        "Our systems are temporarily down. We're on it — they should be back shortly. Please retry in a moment.";

    function appendErrorMessage(_text) {
        // _text is logged for debugging but never rendered — see comment above.
        if (_text) {
            try { console.warn('[NW] backend error (suppressed):', String(_text).slice(0, 500)); } catch { /* noop */ }
        }
        hideTypingIndicator();
        resetNoteweaveEventDedup();
        const div = document.createElement('div');
        div.className = 'msg error';
        div.innerHTML = `<div class="msg-role"><img src="${_symbolLogoSrc}" alt="Noteweave" class="system-logo" /></div><div class="msg-body">${SAFE_USER_ERROR_HTML}</div>`;
        messagesEl.appendChild(div);
        _pushSessionMsg({ type: 'system', text: `[error] ${SAFE_USER_ERROR_TEXT}` });
        scrollBottom();
    }

    // Quota-exceeded is a known, friendly state — not a backend failure — so
    // it bypasses appendErrorMessage's "mask everything as contact support"
    // path and renders the actual quota message verbatim. Escapes HTML so the
    // text from the backend can't inject markup.
    function appendQuotaMessage(text) {
        hideTypingIndicator();
        resetNoteweaveEventDedup();
        const safe = String(text || 'You’ve used all your tokens. Upgrade your plan or contact support.')
            .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');
        const div = document.createElement('div');
        div.className = 'msg system quota';
        div.innerHTML = `<div class="msg-role"><img src="${_symbolLogoSrc}" alt="Noteweave" class="system-logo" /></div><div class="msg-body">${safe}</div>`;
        messagesEl.appendChild(div);
        _pushSessionMsg({ type: 'system', text: `[quota] ${safe}` });
        scrollBottom();
    }

    function showSessionChoice() {
        // Remove an existing prompt if the host re-sends (e.g. reconnect).
        document.getElementById('session-choice-banner')?.remove();

        const last = loadHistory()[0] || null;
        const banner = document.createElement('div');
        banner.id = 'session-choice-banner';
        banner.className = 'restart-banner';

        let lastHtml = '';
        if (last) {
            const dateStr = new Date(last.date).toLocaleString(undefined, {
                month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit',
            });
            lastHtml = `
                <div class="restart-last">
                    <span class="restart-last-label">Last session (${dateStr}):</span>
                    <span class="restart-last-preview">${escapeHtml(last.preview)}</span>
                </div>`;
        }

        banner.innerHTML = `
            <div class="restart-title">Welcome back</div>
            <div class="restart-sub">Pick up where you left off, or start fresh?</div>
            ${lastHtml}
            <div class="session-choice-actions">
                <button type="button" class="restart-action-secondary" id="btn-session-resume">Resume previous session</button>
                <button type="button" class="restart-action-primary" id="btn-session-new">Start new session</button>
            </div>`;
        messagesEl.appendChild(banner);

        sendBtn.disabled = true;
        inputEl.placeholder = 'Choose to resume or start a new session above…';

        document.getElementById('btn-session-resume')?.addEventListener('click', () => {
            banner.remove();
            inputEl.placeholder = 'Describe your research goal…';
            sendBtn.disabled = false;
            // Open the history panel so the user picks WHICH session to
            // resume — the single-click `resume_session` post was a no-op
            // for most users because the host has no concept of a
            // "default last session" to load. The history list is the
            // source of truth and already wires click → restoreSession.
            moreMenu?.classList.add('hidden');
            keysPanel?.classList.add('hidden');
            agentModelsPanel?.classList.add('hidden');
            historyPanel.classList.remove('hidden');
            renderHistoryList();
            requestAnimationFrame(() => {
                positionFloatingPanel(historyPanel, btnMore, 'right');
                // Brief highlight so the user notices the panel that
                // just appeared — otherwise the click can feel inert
                // again (panel renders off to the side).
                historyPanel.classList.add('nw-history-flash');
                setTimeout(() => historyPanel.classList.remove('nw-history-flash'), 900);
            });
        });
        document.getElementById('btn-session-new')?.addEventListener('click', () => {
            banner.remove();
            startNewSession();
        });

        scrollBottom();
    }

    function showBackendRestartedBanner() {
        // Find the last session from history to offer as resume context
        const sessions = loadHistory();
        const last = sessions[0] || null;

        const banner = document.createElement('div');
        banner.className = 'restart-banner';

        let resumeHtml = '';
        if (last) {
            const dateStr = new Date(last.date).toLocaleString(undefined, {
                month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit',
            });
            resumeHtml = `
                <div class="restart-last">
                    <span class="restart-last-label">Last session (${dateStr}):</span>
                    <span class="restart-last-preview">${escapeHtml(last.preview)}</span>
                </div>
                <button class="restart-resume-btn" id="btn-resume-session">Resume this context</button>`;
        }

        banner.innerHTML = `
            <div class="restart-title">Backend restarted — session reset</div>
            <div class="restart-sub">Previous pipeline state was lost. Start a new research goal below.</div>
            ${resumeHtml}`;
        messagesEl.appendChild(banner);

        // Wire resume button — prefills input with the last session's preview
        if (last) {
            document.getElementById('btn-resume-session')?.addEventListener('click', () => {
                inputEl.value = `Resume research from last session:\n\n${last.preview}`;
                inputEl.focus();
                sendBtn.disabled = false;
                banner.querySelector('.restart-resume-btn')?.remove();
            });
        }

        sendBtn.disabled = false;
        scrollBottom();
    }

    function scrollBottom(opts) {
        const force = !!(opts && opts.force);
        const instant = !!(opts && opts.instant);
        // If the user has scrolled up to read earlier content, don't yank
        // them back down. They opt back in by scrolling near the bottom.
        // Callers that explicitly want to override (e.g. user sends a new
        // message, "Resume from session" click) pass force:true.
        if (!force && !_userAtBottom) { return; }
        if (_scrollBottomRaf) {
            cancelAnimationFrame(_scrollBottomRaf);
        }
        _scrollBottomRaf = requestAnimationFrame(() => {
            _scrollBottomRaf = null;
            messagesEl.scrollTo({
                top: messagesEl.scrollHeight,
                behavior: instant ? 'auto' : 'smooth',
            });
        });
    }

    // ── Paper analysis tray ──────────────────────────────────────────────────
    // Loading bars per paper, docked above the input. Source of truth is a
    // Map keyed by slug — backend emits paper_progress events with phase
    // start|progress|done|error. Click a done bar → open the .md file.
    const _paperTrayState = new Map();   // slug -> {title, percent, phase, mdPath}
    let _paperTrayCollapsed = false;
    // Debounce the render: deep_analysis_batch fires N "start" events
    // within microseconds. Without coalescing the user briefly sees
    // "0/1 done", then "0/2 done", etc. as papers spawn — visual noise.
    // Wait 250ms after the last paper_progress event before painting so
    // all spawn events from one batch coalesce into a single render.
    let _paperTrayRenderTimer = null;
    function _schedulePaperTrayRender() {
        if (_paperTrayRenderTimer) { return; }
        _paperTrayRenderTimer = setTimeout(() => {
            _paperTrayRenderTimer = null;
            renderPaperTray();
        }, 250);
    }
    function handlePaperProgress(msg) {
        const slug = msg && msg.slug;
        if (!slug) { return; }
        const prev = _paperTrayState.get(slug) || {};
        const phase = msg.phase || prev.phase || 'progress';
        // Percent is monotonic — never let a stale event reduce it.
        const incomingPct = Math.max(0, Math.min(100, Number(msg.percent) || 0));
        const percent = Math.max(prev.percent || 0, incomingPct);
        _paperTrayState.set(slug, {
            title: msg.title || prev.title || slug,
            percent,
            phase,
            mdPath: msg.md_path || prev.mdPath || '',
        });
        // "done" / "error" are terminal — paint immediately so the user
        // sees the checkmark / open link without delay. Spawn/progress
        // events get debounced to avoid the 0/1 → 0/2 flicker.
        if (phase === 'done' || phase === 'error') {
            if (_paperTrayRenderTimer) {
                clearTimeout(_paperTrayRenderTimer);
                _paperTrayRenderTimer = null;
            }
            renderPaperTray();
        } else {
            _schedulePaperTrayRender();
        }
    }
    function renderPaperTray() {
        const tray = document.getElementById('paper-tray');
        const list = document.getElementById('paper-tray-list');
        const summaryEl = tray && tray.querySelector('.paper-tray-summary');
        if (!tray || !list || !summaryEl) { return; }
        if (_paperTrayState.size === 0) {
            tray.classList.add('hidden');
            tray.classList.remove('collapsed');
            list.innerHTML = '';
            list.classList.remove('collapsed');
            const tgl = document.getElementById('paper-tray-toggle');
            if (tgl) { tgl.setAttribute('aria-expanded', 'true'); }
            return;
        }
        tray.classList.remove('hidden');
        // Summary line — "2 of 3 papers analyzed" or "Analyzing 3 papers"
        let done = 0, errored = 0;
        for (const v of _paperTrayState.values()) {
            if (v.phase === 'done') { done++; }
            else if (v.phase === 'error') { errored++; }
        }
        const total = _paperTrayState.size;
        summaryEl.textContent = (done + errored === total)
            ? `${done} of ${total} paper${total === 1 ? '' : 's'} analyzed${errored ? ` (${errored} failed)` : ''}`
            : `Analyzing ${total} paper${total === 1 ? '' : 's'}… (${done}/${total} done)`;
        // Body — one compact row per paper (same list rhythm as file picker)
        const rows = [];
        for (const [slug, v] of _paperTrayState.entries()) {
            const isDone = v.phase === 'done';
            const isError = v.phase === 'error';
            const cls = ['paper-tray-item'];
            if (isDone) { cls.push('done'); }
            if (isError) { cls.push('error'); }
            // Cap in-progress % at 95 — backend can emit 100% during the final
            // synthesis step, but the analysis isn't actually openable until
            // `phase: 'done'` lands. Showing "100%" then nothing-clickable
            // confuses users; "Open" on done is the only true terminal state.
            const rawPct = Math.round(v.percent);
            const pct = isError ? 100 : isDone ? 100 : Math.min(95, rawPct);
            const titleSafe = (v.title || '').replace(/[<>&"]/g, c =>
                ({'<':'&lt;','>':'&gt;','&':'&amp;','"':'&quot;'}[c]));
            const mdPath = v.mdPath || '';
            const pdfPath = /(^|\/)analysis\.md$/i.test(mdPath)
                ? mdPath.replace(/analysis\.md$/i, 'paper.pdf')
                : `.noteweave/papers/${slug}/paper.pdf`;
            const mdAttr = mdPath.replace(/&/g, '&amp;').replace(/"/g, '&quot;').replace(/</g, '&lt;');
            const pdfAttr = pdfPath.replace(/&/g, '&amp;').replace(/"/g, '&quot;').replace(/</g, '&lt;');
            const slugAttr = String(slug).replace(/&/g, '&amp;').replace(/"/g, '&quot;');
            const tipAttrs = (!isDone && !isError)
                ? ' data-nw-tip-pos="top" data-nw-tip="Analysis in progress"'
                : '';
            const rowPdfAttr = (!isError && pdfPath) ? ` data-pdf="${pdfAttr}"` : '';
            let rightCol;
            if (isError) {
                rightCol = '<span class="paper-tray-pct paper-tray-pct--error">failed</span>';
            } else if (isDone && mdPath) {
                /* Lucide "arrow-up-right" — icon after text; no hover tip (visible copy is enough). */
                const lucideArrowUpRight = '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M7 7h10v10"/><path d="M7 17 17 7"/></svg>';
                const openArrow = '<span class="slash-label">open</span><span class="slash-btn-icon paper-tray-open-icon">' + lucideArrowUpRight + '</span>';
                rightCol = `<button type="button" class="input-tool-btn paper-tray-open-btn" data-md="${mdAttr}">${openArrow}</button>`;
            } else if (isDone) {
                rightCol = '<span class="paper-tray-pct paper-tray-pct--error">—</span>';
            } else {
                rightCol = `<span class="paper-tray-pct">${pct}%</span>`;
            }
            rows.push(
                `<div class="${cls.join(' ')}" data-slug="${slugAttr}" role="listitem"${tipAttrs}${rowPdfAttr}>`
                + `<div class="paper-tray-item-top">`
                + `<div class="paper-tray-item-title">${titleSafe}</div>`
                + `<div class="paper-tray-item-meta">${rightCol}</div>`
                + `</div>`
                + `<div class="paper-tray-bar"><div class="paper-tray-bar-fill" style="width: ${pct}%"></div></div>`
                + `</div>`
            );
        }
        list.innerHTML = rows.join('');
        list.classList.toggle('collapsed', _paperTrayCollapsed);
        list.querySelectorAll('.paper-tray-open-btn').forEach(btn => {
            btn.addEventListener('click', e => {
                e.preventDefault();
                e.stopPropagation();
                const md = btn.getAttribute('data-md');
                if (md) { vscode.postMessage({ type: 'open_file', path: md }); }
            });
        });
        list.querySelectorAll('.paper-tray-item[data-pdf]').forEach(row => {
            row.addEventListener('click', e => {
                if (e.target instanceof Element && e.target.closest('.paper-tray-open-btn')) {
                    return;
                }
                const pdf = row.getAttribute('data-pdf');
                if (pdf) { vscode.postMessage({ type: 'open_file', path: pdf }); }
            });
        });
    }
    // Tray collapse/expand toggle + close. Wire once on DOM ready.
    function _wirePaperTray() {
        const toggle = document.getElementById('paper-tray-toggle');
        if (toggle && !toggle._nwWired) {
            toggle._nwWired = true;
            toggle.addEventListener('click', () => {
                _paperTrayCollapsed = !_paperTrayCollapsed;
                toggle.setAttribute('aria-expanded', String(!_paperTrayCollapsed));
                const tray = document.getElementById('paper-tray');
                const listEl = document.getElementById('paper-tray-list');
                if (tray) { tray.classList.toggle('collapsed', _paperTrayCollapsed); }
                if (listEl) { listEl.classList.toggle('collapsed', _paperTrayCollapsed); }
            });
        }
        const closeBtn = document.getElementById('paper-tray-close');
        if (closeBtn && !closeBtn._nwWired) {
            closeBtn._nwWired = true;
            closeBtn.addEventListener('click', (e) => {
                e.preventDefault();
                e.stopPropagation();
                clearPaperTray();
            });
        }
    }
    _wirePaperTray();
    // Clear the tray on session-clear / new chat. Hooked in when we find the
    // /clear handler — for now expose a helper.
    function clearPaperTray() {
        _paperTrayState.clear();
        _paperTrayCollapsed = false;
        renderPaperTray();
    }

    // ── Context usage meter ──────────────────────────────────────────────────
    // Tiny ring near the input. Backend emits `context_usage` after every
    // LLM call with {tokens_used, tokens_limit, percent, compacting}. The
    // ring fills clockwise, color goes amber at ≥75 (compaction trigger),
    // and pulses while `compacting:true` is set.
    const _CTX_RING_CIRCUMFERENCE = 37.7;  // 2π·r where r=6
    function _formatTokens(n) {
        if (!n) { return '0'; }
        if (n >= 1000) { return `${(n / 1000).toFixed(n >= 10000 ? 0 : 1)}K`; }
        return String(n);
    }
    // User-prompt threshold: at this fill we surface a soft "Compact now?"
    // suggestion in the meter panel. The backend's auto-compact line is at
    // 60% of the EFFECTIVE context ceiling (the research-backed reasoning
    // ceiling, not the advertised max — see utils/llm_utils.py). Long-context
    // benchmarks (Lost-in-the-Middle, RULER, NoLiMa) all show measurable
    // reasoning drops well before the model's claimed 1M / 400K window.
    // We surface the soft prompt at 45% so the user can compact at a logical
    // task boundary BEFORE we cross into the degraded-reasoning zone.
    const _CTX_PROMPT_AT = 45;
    const _CTX_PROMPT_UNTIL = 60;
    function _updateCtxTooltip(pct, used, limit, compacting, isIdle) {
        const root = document.getElementById('ctx-meter');
        if (!root) { return; }
        const tipBar = root.querySelector('.ctx-meter-tooltip-bar-fill');
        const tipUsed = root.querySelector('.ctx-meter-tooltip-used');
        const tipLimit = root.querySelector('.ctx-meter-tooltip-limit');
        const tipStatus = root.querySelector('.ctx-meter-tooltip-status');
        const suggest = document.getElementById('ctx-meter-suggest');
        if (tipBar) { tipBar.style.width = `${pct}%`; }
        if (tipUsed) { tipUsed.textContent = _formatTokens(used); }
        if (tipLimit) {
            tipLimit.textContent = limit ? `${_formatTokens(limit)} tokens` : '— tokens';
        }
        if (tipStatus) {
            if (isIdle) {
                tipStatus.textContent = 'Send a message to start tracking context usage.';
            } else if (compacting) {
                tipStatus.textContent = 'Summarizing older turns…';
            } else if (pct >= _CTX_PROMPT_UNTIL) {
                tipStatus.textContent = 'At the auto-compact line — older turns will be summarized on the next LLM call.';
            } else if (pct >= _CTX_PROMPT_AT) {
                tipStatus.textContent = 'Context is filling up — consider compacting at a natural break.';
            } else {
                const remaining = Math.max(0, _CTX_PROMPT_UNTIL - pct);
                tipStatus.textContent =
                    `${remaining}% remaining until auto-compact.`;
            }
        }
        // Show the soft "Compact now?" suggestion in the 55–74% band.
        // Hidden while compacting, while idle, or after the user dismissed
        // it for this session (state lives in the suggest element itself).
        if (suggest) {
            const dismissed = suggest.dataset.dismissed === '1';
            const shouldShow =
                !isIdle && !compacting && !dismissed
                && pct >= _CTX_PROMPT_AT && pct < _CTX_PROMPT_UNTIL;
            suggest.classList.toggle('hidden', !shouldShow);
        }
    }
    function handleContextUsage(msg) {
        const root = document.getElementById('ctx-meter');
        const ring = root && root.querySelector('.ctx-meter-fill');
        const pctEl = root && root.querySelector('.ctx-meter-pct');
        if (!root || !ring || !pctEl) { return; }
        const pct = Math.max(0, Math.min(100, Number(msg.percent) || 0));
        const used = Number(msg.tokens_used) || 0;
        const limit = Number(msg.tokens_limit) || 0;
        const compacting = !!msg.compacting;
        // Real data arrived — drop the idle state so the ring fills with
        // the primary color instead of the muted outline.
        root.classList.remove('hidden', 'idle');
        const offset = _CTX_RING_CIRCUMFERENCE * (1 - pct / 100);
        ring.style.strokeDashoffset = String(offset);
        pctEl.textContent = `${pct}%`;
        // Thresholds align with the backend's effective-ceiling logic:
        // 45-60% is the "user nudge" band; ≥60% triggers auto-compact;
        // ≥80% means even with auto-compact the prompt is degraded.
        root.classList.toggle('warn', pct >= 45 && pct < 60);
        root.classList.toggle('crit', pct >= 60);
        root.classList.toggle('compacting', compacting);
        _updateCtxTooltip(pct, used, limit, compacting, false);
    }
    function clearCtxMeter() {
        // After a "+ New chat" / restore, drop back to the idle 0% state —
        // the meter stays visible so the user can still open usage details,
        // but it's clearly empty.
        const root = document.getElementById('ctx-meter');
        if (!root) { return; }
        root.classList.remove('hidden', 'warn', 'crit', 'compacting');
        root.classList.add('idle');
        const ring = root.querySelector('.ctx-meter-fill');
        const pctEl = root.querySelector('.ctx-meter-pct');
        if (ring) { ring.style.strokeDashoffset = String(_CTX_RING_CIRCUMFERENCE); }
        if (pctEl) { pctEl.textContent = '0%'; }
        // New chat → reset the "user dismissed" suggestion flag so the
        // 55% prompt fires again for this fresh thread.
        const suggest = document.getElementById('ctx-meter-suggest');
        if (suggest) { suggest.dataset.dismissed = ''; suggest.classList.add('hidden'); }
        _updateCtxTooltip(0, 0, 0, false, true);
    }
    // First paint: prime the tooltip in idle state so a hover before any
    // LLM call still shows useful copy instead of the empty static HTML.
    _updateCtxTooltip(0, 0, 0, false, true);

    // ── Ctx meter: click-toggle the panel; overlay-style panel has an X close.
    const _ctxMeterRoot = document.getElementById('ctx-meter');
    const _ctxMeterTooltip = document.getElementById('ctx-meter-tooltip');
    const _ctxMeterPanelClose = document.getElementById('ctx-meter-panel-close');

    function _closeCtxMeterPanel() {
        if (!_ctxMeterRoot) { return; }
        _ctxMeterRoot.classList.remove('open');
        if (_ctxMeterTooltip) { _ctxMeterTooltip.setAttribute('aria-hidden', 'true'); }
    }
    function _toggleCtxMeterPanel() {
        if (!_ctxMeterRoot) { return; }
        const willOpen = !_ctxMeterRoot.classList.contains('open');
        _ctxMeterRoot.classList.toggle('open', willOpen);
        if (_ctxMeterTooltip) { _ctxMeterTooltip.setAttribute('aria-hidden', String(!willOpen)); }
    }

    if (_ctxMeterRoot) {
        _ctxMeterRoot.addEventListener('click', (e) => {
            // Clicks inside the panel (e.g. close X) should not toggle the meter.
            // Outside-click close is wired separately below.
            if (_ctxMeterTooltip && _ctxMeterTooltip.contains(e.target)) { return; }
            _toggleCtxMeterPanel();
        });
        _ctxMeterRoot.addEventListener('keydown', (e) => {
            if (e.key === 'Enter' || e.key === ' ') {
                e.preventDefault();
                _toggleCtxMeterPanel();
            } else if (e.key === 'Escape') {
                _closeCtxMeterPanel();
            }
        });
    }
    if (_ctxMeterPanelClose) {
        _ctxMeterPanelClose.addEventListener('click', (e) => {
            e.stopPropagation();
            _closeCtxMeterPanel();
        });
    }
    // ── "Compact now" button (shown in the 55-74% band) ─────────────────
    // Posts request_compact → ChatHost → WS {type:'compact'} → backend
    // enqueues jobs.compact_job. Backend then re-emits context_usage with
    // compacting:true (pulse ring) and a final post-compaction value.
    const _ctxCompactBtn = document.getElementById('ctx-meter-compact-btn');
    if (_ctxCompactBtn) {
        _ctxCompactBtn.addEventListener('click', (e) => {
            e.stopPropagation();
            try { vscode.postMessage({ command: 'request_compact' }); } catch (_) {}
            // Optimistic UI: hide the suggest row + show a transient
            // "Summarizing…" status while the backend job runs. The next
            // context_usage event from the backend will overwrite this.
            const suggest = document.getElementById('ctx-meter-suggest');
            if (suggest) {
                suggest.dataset.dismissed = '1';
                suggest.classList.add('hidden');
            }
            const root = document.getElementById('ctx-meter');
            if (root) { root.classList.add('compacting'); }
            const tipStatus = root && root.querySelector('.ctx-meter-tooltip-status');
            if (tipStatus) { tipStatus.textContent = 'Summarizing older turns…'; }
        });
    }
    // Close the panel on any click outside the meter.
    document.addEventListener('click', (e) => {
        if (!_ctxMeterRoot || !_ctxMeterRoot.classList.contains('open')) { return; }
        if (_ctxMeterRoot.contains(e.target)) { return; }
        _closeCtxMeterPanel();
    });

    // Track whether the user is pinned near the bottom of the chat.
    // Wire once after messagesEl exists. Listener is passive for perf —
    // we only read scrollTop/scrollHeight, never preventDefault.
    function _wireScrollTracking() {
        if (!messagesEl || messagesEl._nwScrollTracked) { return; }
        messagesEl._nwScrollTracked = true;
        const recompute = () => {
            const distFromBottom =
                messagesEl.scrollHeight - messagesEl.scrollTop - messagesEl.clientHeight;
            _userAtBottom = distFromBottom <= _SCROLL_PIN_SLOP_PX;
        };
        messagesEl.addEventListener('scroll', recompute, { passive: true });
        // Recompute on resize too — clientHeight changes when the input
        // grows/shrinks, which can shift "near the bottom" boundary.
        window.addEventListener('resize', recompute, { passive: true });
        recompute();
    }
    _wireScrollTracking();

    // ── Dataset picker ────────────────────────────────────────────────────────

    function renderDatasetPicker(msg) {
        const results   = msg.results   || [];
        const suggested = msg.suggested || null;
        const fromInstructions = !!msg.from_instructions;

        const wrap = document.createElement('div');
        wrap.className = 'msg agent';

        let html = `<div class="msg-role">coding — dataset</div>
        <div class="msg-body dataset-picker">`;

        if (fromInstructions && suggested) {
            html += `<p>Dataset found in instructions: <strong>[${escapeHtml(suggested.source)}] ${escapeHtml(suggested.id)}</strong></p>
            <div class="ds-btn-row">
                <button class="ds-btn ds-use-suggested">Use this dataset</button>
                <button class="ds-btn ds-search-other">Search for a different one</button>
                <button class="ds-btn ds-skip">Skip / use synthetic data</button>
            </div>`;
        } else {
            if (results.length > 0) {
                html += `<p>Found ${results.length} datasets. Pick one or enter manually:</p>
                <table class="ds-table">
                    <thead><tr><th>#</th><th>Source</th><th>ID</th><th>Description</th></tr></thead>
                    <tbody>`;
                results.forEach((d, i) => {
                    const badge = d.source === 'huggingface'
                        ? '<span class="ds-badge hf">HuggingFace</span>'
                        : '<span class="ds-badge kg">Kaggle</span>';
                    html += `<tr class="ds-row" data-idx="${i + 1}">
                        <td>${i + 1}</td><td>${badge}</td>
                        <td><code>${escapeHtml(d.id)}</code></td>
                        <td>${escapeHtml(d.snippet || '')}</td>
                    </tr>`;
                });
                html += `</tbody></table>`;
            } else {
                html += `<p>No datasets found via search. Enter one manually or skip.</p>`;
            }
            html += `<div class="ds-manual-row">
                <input class="ds-manual-id" placeholder="owner/dataset-name" />
                <select class="ds-manual-source">
                    <option value="huggingface">HuggingFace</option>
                    <option value="kaggle">Kaggle</option>
                </select>
                <button class="ds-btn ds-use-manual">Use this</button>
                <button class="ds-btn ds-skip">Skip</button>
            </div>`;
        }

        html += `</div>`;
        wrap.innerHTML = html;

        // Wire up interactions
        const useSuggestedBtn = wrap.querySelector('.ds-use-suggested');
        if (useSuggestedBtn) {
            useSuggestedBtn.addEventListener('click', () => {
                disablePicker(wrap);
                appendSystemMessage(`Dataset: [${suggested.source}] ${suggested.id}`);
                vscode.postMessage({ type: 'dataset_choice', choice: 'suggested' });
            });
        }

        const searchOtherBtn = wrap.querySelector('.ds-search-other');
        if (searchOtherBtn) {
            searchOtherBtn.addEventListener('click', () => {
                searchOtherBtn.remove();
                useSuggestedBtn && useSuggestedBtn.remove();
                const manualRow = document.createElement('div');
                manualRow.className = 'ds-manual-row';
                manualRow.innerHTML = `<input class="ds-manual-id" placeholder="owner/dataset-name" />
                    <select class="ds-manual-source">
                        <option value="huggingface">HuggingFace</option>
                        <option value="kaggle">Kaggle</option>
                    </select>
                    <button class="ds-btn ds-use-manual">Use this</button>`;
                wrap.querySelector('.msg-body').appendChild(manualRow);
                wireManualButton(wrap, results);
            });
        }

        wrap.querySelectorAll('.ds-row').forEach(row => {
            row.addEventListener('click', () => {
                const idx = row.dataset.idx;
                disablePicker(wrap);
                const d = results[parseInt(idx) - 1];
                appendSystemMessage(`Dataset: [${d.source}] ${d.id}`);
                vscode.postMessage({ type: 'dataset_choice', choice: idx, results });
            });
        });

        wireManualButton(wrap, results);

        wrap.querySelector('.ds-skip')?.addEventListener('click', () => {
            disablePicker(wrap);
            appendSystemMessage('No dataset — will use synthetic data.');
            vscode.postMessage({ type: 'dataset_choice', choice: '0' });
        });

        messagesEl.appendChild(wrap);
        scrollBottom();
    }

    function wireManualButton(wrap, results) {
        wrap.querySelector('.ds-use-manual')?.addEventListener('click', () => {
            const id  = wrap.querySelector('.ds-manual-id')?.value.trim();
            const src = wrap.querySelector('.ds-manual-source')?.value || 'huggingface';
            if (!id) { return; }
            disablePicker(wrap);
            appendSystemMessage(`Dataset: [${src}] ${id}`);
            vscode.postMessage({ type: 'dataset_choice', choice: 'm', manual_id: id, manual_source: src, results });
        });
    }

    function disablePicker(wrap) {
        wrap.querySelectorAll('button, input, select').forEach(el => el.disabled = true);
        wrap.querySelectorAll('.ds-row').forEach(r => r.style.cursor = 'default');
    }

    function escapeHtml(str) {
        return String(str)
            .replace(/&/g, '&amp;')
            .replace(/</g, '&lt;')
            .replace(/>/g, '&gt;')
            .replace(/"/g, '&quot;');
    }

    function escapeAttribute(str) {
        return escapeHtml(str).replace(/'/g, '&#39;');
    }

    // ── File-extension icons ────────────────────────────────────────────────
    // Returns an SVG markup string for a path. Inline (not <img>) so it picks
    // up currentColor and the existing .fp-icon styling. Lucide-style strokes,
    // 24x24 viewBox, callers pass the rendered size (12 for picker, 10 for chip).
    const _ICON_GENERIC_FILE = (sz) => `<svg width="${sz}" height="${sz}" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M15 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V7Z"/><path d="M14 2v4a2 2 0 0 0 2 2h4"/></svg>`;

    // Group → SVG. Each SVG is a file-base + a small glyph that hints the type.
    const _ICON_BY_GROUP = {
        code: (sz) => `<svg width="${sz}" height="${sz}" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M15 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V7Z"/><path d="M14 2v4a2 2 0 0 0 2 2h4"/><polyline points="10 13 8 15 10 17"/><polyline points="14 13 16 15 14 17"/></svg>`,
        markup: (sz) => `<svg width="${sz}" height="${sz}" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M15 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V7Z"/><path d="M14 2v4a2 2 0 0 0 2 2h4"/><path d="M9 15l-1 2 1 2"/><path d="M15 15l1 2-1 2"/></svg>`,
        markdown: (sz) => `<svg width="${sz}" height="${sz}" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M15 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V7Z"/><path d="M14 2v4a2 2 0 0 0 2 2h4"/><path d="M8 17v-4l2 2 2-2v4"/><path d="M15 13v4l-1.5-1.5"/><path d="M15 17l1.5-1.5"/></svg>`,
        json: (sz) => `<svg width="${sz}" height="${sz}" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M15 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V7Z"/><path d="M14 2v4a2 2 0 0 0 2 2h4"/><path d="M10 13c-1 0-1.5.5-1.5 1.5S9 16 9 17s-.5 1.5-1.5 1.5"/><path d="M14 13c1 0 1.5.5 1.5 1.5S15 16 15 17s.5 1.5 1.5 1.5"/></svg>`,
        config: (sz) => `<svg width="${sz}" height="${sz}" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M15 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V7Z"/><path d="M14 2v4a2 2 0 0 0 2 2h4"/><circle cx="12" cy="16" r="2"/><path d="M12 13v1"/><path d="M12 18v1"/><path d="M9 16h1"/><path d="M14 16h1"/></svg>`,
        image: (sz) => `<svg width="${sz}" height="${sz}" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><rect x="3" y="3" width="18" height="18" rx="2"/><circle cx="9" cy="9" r="2"/><path d="m21 15-3.1-3.1a2 2 0 0 0-2.8 0L6 21"/></svg>`,
        pdf: (sz) => `<svg width="${sz}" height="${sz}" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M15 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V7Z"/><path d="M14 2v4a2 2 0 0 0 2 2h4"/><text x="7" y="18" font-size="6" font-weight="700" fill="currentColor" stroke="none">PDF</text></svg>`,
        archive: (sz) => `<svg width="${sz}" height="${sz}" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M21 8v13H3V8"/><path d="M1 3h22v5H1z"/><path d="M10 12h4"/></svg>`,
        notebook: (sz) => `<svg width="${sz}" height="${sz}" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M2 4h16a2 2 0 0 1 2 2v14a2 2 0 0 1-2 2H6a2 2 0 0 1-2-2V4"/><path d="M2 8h2"/><path d="M2 14h2"/><path d="M2 20h2"/></svg>`,
        spreadsheet: (sz) => `<svg width="${sz}" height="${sz}" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><rect x="3" y="3" width="18" height="18" rx="2"/><path d="M3 9h18"/><path d="M3 15h18"/><path d="M9 3v18"/><path d="M15 3v18"/></svg>`,
        terminal: (sz) => `<svg width="${sz}" height="${sz}" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><polyline points="4 17 10 11 4 5"/><line x1="12" y1="19" x2="20" y2="19"/></svg>`,
        lock: (sz) => `<svg width="${sz}" height="${sz}" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><rect x="3" y="11" width="18" height="11" rx="2"/><path d="M7 11V7a5 5 0 0 1 10 0v4"/></svg>`,
    };

    // Extension → group. Anything unmatched falls through to the generic file
    // icon. Keep the table compact: single-letter extensions handled via the
    // group switch below for `.c`, `.h`, `.r`, `.go` etc.
    const _EXT_TO_GROUP = {
        // code
        ts: 'code', tsx: 'code', js: 'code', jsx: 'code', mjs: 'code', cjs: 'code',
        py: 'code', pyi: 'code', rs: 'code', go: 'code', java: 'code', kt: 'code',
        kts: 'code', swift: 'code', cpp: 'code', cxx: 'code', cc: 'code', c: 'code',
        h: 'code', hpp: 'code', hxx: 'code', cs: 'code', rb: 'code', php: 'code',
        scala: 'code', dart: 'code', lua: 'code', vim: 'code', el: 'code',
        // markup / web
        html: 'markup', htm: 'markup', xml: 'markup', svg: 'markup', vue: 'markup', svelte: 'markup',
        css: 'markup', scss: 'markup', sass: 'markup', less: 'markup',
        // markdown
        md: 'markdown', mdx: 'markdown', markdown: 'markdown', rst: 'markdown',
        // json/yaml-ish
        json: 'json', json5: 'json', jsonc: 'json', yaml: 'config', yml: 'config',
        toml: 'config', ini: 'config', cfg: 'config', conf: 'config', env: 'config',
        editorconfig: 'config', properties: 'config',
        // images
        png: 'image', jpg: 'image', jpeg: 'image', gif: 'image', webp: 'image',
        bmp: 'image', ico: 'image', tiff: 'image', avif: 'image',
        // pdf / docs
        pdf: 'pdf',
        // archives
        zip: 'archive', tar: 'archive', gz: 'archive', tgz: 'archive', bz2: 'archive',
        xz: 'archive', '7z': 'archive', rar: 'archive',
        // data
        csv: 'spreadsheet', tsv: 'spreadsheet', xls: 'spreadsheet', xlsx: 'spreadsheet', parquet: 'spreadsheet',
        // notebook
        ipynb: 'notebook',
        // shell / scripts
        sh: 'terminal', bash: 'terminal', zsh: 'terminal', fish: 'terminal',
        ps1: 'terminal', bat: 'terminal', cmd: 'terminal',
        // lock files
        lock: 'lock',
    };

    // Special filenames (no extension or ambiguous extension).
    const _SPECIAL_FILENAMES = {
        'dockerfile': 'config',
        'makefile': 'terminal',
        'license': 'markdown',
        '.gitignore': 'config',
        '.gitattributes': 'config',
        '.dockerignore': 'config',
        '.npmrc': 'config',
        '.nvmrc': 'config',
        'package.json': 'json',
        'package-lock.json': 'lock',
        'pnpm-lock.yaml': 'lock',
        'yarn.lock': 'lock',
        'cargo.lock': 'lock',
        'poetry.lock': 'lock',
        'requirements.txt': 'config',
        'pyproject.toml': 'config',
    };

    function _iconForFile(path, size) {
        const sz = size || 12;
        const name = String(path || '').split('/').pop().toLowerCase();
        if (_SPECIAL_FILENAMES[name]) {
            return _ICON_BY_GROUP[_SPECIAL_FILENAMES[name]](sz);
        }
        const dotIdx = name.lastIndexOf('.');
        if (dotIdx > 0 && dotIdx < name.length - 1) {
            const ext = name.slice(dotIdx + 1);
            const group = _EXT_TO_GROUP[ext];
            if (group && _ICON_BY_GROUP[group]) {
                return _ICON_BY_GROUP[group](sz);
            }
        }
        return _ICON_GENERIC_FILE(sz);
    }

    function shouldFormatRichText(text) {
        const value = String(text || '');
        return /(^|\s)#{1,6}\s|\*\*[^*]+\*\*|(^|\n)\s*[-*+]\s|(^|\n)\s*\d+[.)]\s|`[^`]+`|\n\n/.test(value);
    }

    const FILE_PATH_PATTERN = /(^|[^\w/.-])((?:~\/|\/|\.\.\/|\.\/)?(?:[\w.-]+\/)*[\w.-]+\.[\w-]{1,10})(?::(\d+)(?:-(\d+))?)?(?=$|[^\w/.-])/g;

    function normalizeLooseFilePath(s) {
        let t = String(s || '').trim();
        if (!t) { return t; }
        t = t.replace(/^\.\s+/, './');
        t = t.replace(/\s+\.(md|markdown|txt|json|yaml|yml|toml|py|ts|tsx|js|jsx|mjs|c|h|cpp|hpp|cc|go|rs|java|rb|php|sql|swift|vue|xml|html|htm|css|scss|sh|ini|cfg|log)$/i, '.$1');
        return t;
    }

    function looksLikeClickableFilePath(s) {
        const n = normalizeLooseFilePath(s);
        if (!n || n.length > 500 || /[\n\r<>|]/.test(String(s))) { return false; }
        if (!/\.[a-z0-9]{1,14}$/i.test(n)) { return false; }
        const matchesShape = (
            n.includes('/') || n.startsWith('.') || n.startsWith('~')
            || /^[A-Za-z]:[\\/]/.test(n)
            || /^[\w.-]+\.(md|markdown|txt|json|ya?ml|py|ts|tsx?|js|jsx|mjs|rs|go|java|rb|php|html?|css|sh)$/i.test(n)
        );
        if (!matchesShape) { return false; }
        // When we have a workspace index, require the file to actually exist.
        // Empty index = optimistic (haven't loaded yet) → fall through to true.
        if (_filesByPath.size > 0 && !_isKnownWorkspaceFile(n)) { return false; }
        return true;
    }

    function createFileLink(match, prefix, filePath, lineStart, lineEnd) {
        const normalizedPath = normalizeLooseFilePath(filePath);
        if (!normalizedPath || /^https?:/i.test(normalizedPath) || normalizedPath.includes('@')) {
            return match;
        }

        const hasDirectoryHint = normalizedPath.includes('/') || normalizedPath.startsWith('.') || normalizedPath.startsWith('~');
        const looksCodeLike = /\.(c|cc|cpp|cs|css|go|html|java|js|json|jsx|kt|mjs|md|php|py|rb|rs|scss|sh|sql|swift|tsx?|txt|vue|xml|yaml|yml)$/i.test(normalizedPath);
        if (!hasDirectoryHint && !looksCodeLike) {
            return match;
        }

        // If we already know what's in the workspace, don't linkify paths that
        // aren't actually there — clicking would just open an empty editor +
        // "Could not find file" toast. When the index hasn't loaded yet we
        // optimistically allow the link (better than missing real files).
        if (_filesByPath.size > 0 && !_isKnownWorkspaceFile(normalizedPath)) {
            return match;
        }

        const start = lineStart ? parseInt(lineStart, 10) : 1;
        const end = lineEnd ? parseInt(lineEnd, 10) : start;
        const label = `${normalizedPath}${lineStart ? `:${lineStart}${lineEnd ? `-${lineEnd}` : ''}` : ''}`;

        return `${prefix}<a href="#" class="file-path-link" data-file-link="true" data-file-path="${escapeAttribute(normalizedPath)}" data-line-start="${start}" data-line-end="${end}">${escapeHtml(label)}</a>`;
    }

    function autoLinkFilePaths(text) {
        return text.replace(FILE_PATH_PATTERN, createFileLink);
    }

    function splitLongParagraph(text) {
        const normalized = String(text || '').replace(/\s+/g, ' ').trim();
        if (!normalized) {
            return [];
        }
        return [normalized];
    }

    function maybeRenderPaperList(lines) {
        const cleanedLines = (lines || []).map((line) => String(line || '').trim()).filter(Boolean);
        if (cleanedLines.length < 2) {
            return null;
        }

        const citationLike = cleanedLines.filter((line) => /\b(19|20)\d{2}\b/.test(line) || /^\d+[.)]\s+/.test(line) || /\bdoi\b|arxiv|conference|journal/i.test(line));
        if (citationLike.length < 2) {
            return null;
        }

        const items = cleanedLines.map((line) => {
            const clean = line.replace(/^\d+[.)]\s+/, '');
            const title = formatInlineMarkdown(clean);
            return `<li>${title}</li>`;
        });
        return `<ul class="paper-list">${items.join('')}</ul>`;
    }

    function _consolidatePaperMeta(lines) {
        // Detect blocks like:
        //   2025, arXiv:2504.09169
        //   Link: https://arxiv.org/abs/2504.09169
        // or:
        //   2023
        //   arXiv:2301.06474
        //   Link: https://arxiv.org/abs/2301.06474
        const joined = lines.join('\n');
        // Find a URL in the block
        const urlMatch = joined.match(/https?:\/\/[^\s]+/);
        // Check if this looks like paper metadata (has year + arxiv/doi/link)
        const hasYear = /\b(19|20)\d{2}\b/.test(joined);
        const hasMeta = /\b(arxiv|doi|link|source|url)\b/i.test(joined);
        if (!hasYear || !hasMeta) return null;
        if (!urlMatch) {
            // No URL found, check if it's just metadata without link
            const arxivMatch = joined.match(/arXiv[:\s]*([\d.]+)/i);
            if (arxivMatch) {
                const url = `https://arxiv.org/abs/${arxivMatch[1]}`;
                const linkSvg = '<svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M18 13v6a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V8a2 2 0 0 1 2-2h6"/><polyline points="15 3 21 3 21 9"/><line x1="10" y1="14" x2="21" y2="3"/></svg>';
                const display = `arxiv.org/abs/${arxivMatch[1]}`;
                return `<p class="paper-meta">arXiv: <a class="nw-link-pill" href="${url}" target="_blank" rel="noopener noreferrer">${linkSvg}<span class="nw-link-pill-text">${escapeHtml(display)}</span></a></p>`;
            }
            return null;
        }
        const url = urlMatch[0].replace(/[).,;]+$/, '');
        const display = url.replace(/^https?:\/\//, '').replace(/\/$/, '');
        const short = display.length > 50 ? display.slice(0, 47) + '\u2026' : display;
        const linkSvg = '<svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M18 13v6a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V8a2 2 0 0 1 2-2h6"/><polyline points="15 3 21 3 21 9"/><line x1="10" y1="14" x2="21" y2="3"/></svg>';
        const isArxiv = /arxiv\.org/i.test(url);
        const label = isArxiv ? 'arXiv' : 'Link';
        return `<p class="paper-meta">${escapeHtml(label)}:\u00A0 <a class="nw-link-pill" href="${url}" target="_blank" rel="noopener noreferrer">${linkSvg}<span class="nw-link-pill-text">${escapeHtml(short)}</span></a></p>`;
    }

    function formatLeadLabel(text) {
        const match = String(text || '').match(/^([A-Za-z][A-Za-z\s]{1,30}):\s+(.+)$/);
        if (!match) {
            return formatInlineMarkdown(text);
        }

        // Suppress labels like "Link:", "arXiv:", "URL:" — just show the content
        const label = match[1].trim().toLowerCase();
        if (/^(link|arxiv|url|doi|source|paper|ref)$/i.test(label)) {
            return formatInlineMarkdown(match[2]);
        }

        return `<span class="inline-label">${escapeHtml(match[1])}</span> ${formatInlineMarkdown(match[2])}`;
    }

    function extractTlDr(text) {
        const lines = String(text || '').split('\n');
        let explicit = '';
        const keptLines = [];

        for (const line of lines) {
            const match = line.match(/^\s*(tl;dr|tldr)\s*[:\-–]?\s*(.*)$/i);
            if (match) {
                explicit = explicit || match[2].trim();
                continue;
            }
            keptLines.push(line);
        }

        const content = keptLines.join('\n').trim();
        if (explicit) {
            return { content, summary: explicit };
        }

        const flattened = content
            .replace(/```[\s\S]*?```/g, ' ')
            .replace(/#{1,6}\s+/g, '')
            .replace(/[*_`>#-]/g, ' ')
            .replace(/\s+/g, ' ')
            .trim();

        const summary = flattened.match(/[^.!?]+(?:[.!?]+|$)/g)?.slice(0, 2).join(' ').trim() || flattened;
        return {
            content,
            summary: summary.length > 220 ? `${summary.slice(0, 217).trimEnd()}…` : summary,
        };
    }

    function formatInlineMarkdown(text) {
        let html = escapeHtml(text);
        const placeholders = [];

        html = html.replace(/`([^`]+)`/g, (_match, code) => {
            const token = `\u0002INLINE${placeholders.length}\u0002`;
            const raw = String(code);
            if (looksLikeClickableFilePath(raw)) {
                const pathForOpen = normalizeLooseFilePath(raw);
                placeholders.push(_filePillHtml(pathForOpen, true, true));
            } else {
                placeholders.push(`<code>${escapeHtml(raw)}</code>`);
            }
            return token;
        });

        html = html.replace(/\[([^\]]+)\]\(([^)\s]+)\)/g, (match, label, url) => {
            if (!/^(https?:|mailto:)/i.test(url)) { return match; }
            const token = `\u0002INLINE${placeholders.length}\u0002`;
            const linkSvg = '<svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M18 13v6a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V8a2 2 0 0 1 2-2h6"/><polyline points="15 3 21 3 21 9"/><line x1="10" y1="14" x2="21" y2="3"/></svg>';
            placeholders.push(`<a class="nw-link-pill" href="${url}" target="_blank" rel="noopener noreferrer">${linkSvg}<span class="nw-link-pill-text">${label}</span></a>`);
            return token;
        });
        html = html.replace(/\*\*([^*]+)\*\*/g, '<strong>$1</strong>');
        html = html.replace(/(^|[^*])\*([^*]+)\*(?!\*)/g, '$1<em>$2</em>');
        html = autoLinkFilePaths(html);

        // DOI identifiers — render as blue link pills that resolve via doi.org.
        // Matches `doi:10.NNNN/…` with the standard DOI registrant prefix.
        html = html.replace(
            /(?:^|[^a-zA-Z0-9_\/])doi\s*[:\-]?\s*(10\.\d{4,9}\/[^\s<>"',()\[\]]+)/gi,
            (full, doi) => {
                const lead = /[a-zA-Z0-9_\/]/.test(full.charAt(0)) ? '' : full.charAt(0);
                const url = `https://doi.org/${doi}`;
                const svg = '<svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="10"/><path d="M8 12h8"/><path d="M12 8v8"/></svg>';
                const token = `INLINE${placeholders.length}`;
                placeholders.push(`<a class="nw-link-pill nw-link-pill-doi" href="${url}" target="_blank" rel="noopener noreferrer">${svg}<span class="nw-link-pill-text">doi:${doi}</span></a>`);
                return lead + token;
            },
        );

        // arXiv IDs — match `arxiv:YYMM.NNNNN` (prefix required so we don't
        // accidentally linkify arbitrary decimals like "2.5"). Version suffix optional.
        html = html.replace(
            /(?:^|[^a-zA-Z0-9])arxiv\s*[:\-]?\s*(\d{4}\.\d{4,5}(?:v\d+)?)/gi,
            (full, aid) => {
                const lead = /^arxiv/i.test(full) ? '' : full.charAt(0);
                const clean = aid.replace(/v\d+$/, '');
                const url = `https://arxiv.org/abs/${clean}`;
                const svg = '<svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"/><polyline points="14 2 14 8 20 8"/></svg>';
                const token = `INLINE${placeholders.length}`;
                placeholders.push(`<a class="nw-link-pill nw-link-pill-arxiv" href="${url}" target="_blank" rel="noopener noreferrer">${svg}<span class="nw-link-pill-text">arxiv:${aid}</span></a>`);
                return lead + token;
            },
        );

        // Convert bare URLs into link pills
        html = html.replace(/(?:^|\s)(https?:\/\/[^\s<]+)/g, (_m, url) => {
            const display = url.replace(/^https?:\/\//, '').replace(/\/$/, '');
            const short = display.length > 50 ? display.slice(0, 47) + '…' : display;
            const linkSvg = '<svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M18 13v6a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V8a2 2 0 0 1 2-2h6"/><polyline points="15 3 21 3 21 9"/><line x1="10" y1="14" x2="21" y2="3"/></svg>';
            const token = `\u0002INLINE${placeholders.length}\u0002`;
            placeholders.push(` <a class="nw-link-pill" href="${url}" target="_blank" rel="noopener noreferrer">${linkSvg}<span class="nw-link-pill-text">${short}</span></a>`);
            return token;
        });

        return html.replace(/\u0002INLINE(\d+)\u0002/g, (_match, index) => placeholders[parseInt(index, 10)] || '');
    }

    // Provider source chips — fusion's search_papers tool result prefixes
    // each paper with "[source]" (e.g. "[openalex]", "[biorxiv]"). We don't
    // want to teach markdown-it about those, so we swap them for styled
    // chips in post-render HTML. Whitelist known sources so unrelated
    // bracketed text (e.g. "[Fig 1]") isn't accidentally rewritten.
    const _KNOWN_SOURCES = new Set([
        'arxiv', 's2', 'openalex', 'pubmed', 'pubchem',
        'europepmc', 'biorxiv', 'medrxiv', 'chemrxiv',
        'huggingface', 'clinicaltrials', 'isrctn',
    ]);
    const _SOURCE_CHIP_RE = /\[([a-z]+)\]/g;

    function _decorateSourceChips(html) {
        if (!html) { return html; }
        return html.replace(_SOURCE_CHIP_RE, (match, name) => {
            if (!_KNOWN_SOURCES.has(name)) { return match; }
            return `<span class="nw-source-chip src-${name}">${name}</span>`;
        });
    }

    function renderAssistantAnswer(text, options) {
        const opts = options || {};
        const extracted = extractTlDr(text);
        let bodyHtml = renderFormattedMessage(extracted.content, { collapsibleHeadings: false });
        bodyHtml = _decorateSourceChips(bodyHtml);
        const contentClass = opts.streaming ? 'answer-content answer-content-live' : 'answer-content';
        const pillInner = typeof opts.statusText === 'string' && opts.statusText.length
            ? escapeHtml(opts.statusText)
            : '';
        const statusHtml = opts.streaming
            ? `<div class="answer-status-stack nw-streaming-wait" aria-hidden="true"><span class="answer-status-spinner"></span><div class="answer-status-pill nw-goofy-pill"><span class="nw-goofy-pill-text">${pillInner}</span></div></div>`
            : '';
        const streamBlock = opts.streaming
            ? `<div class="nw-streaming-reply-shell"><div class="${contentClass}">${bodyHtml}</div></div>`
            : `<div class="${contentClass}">${bodyHtml}</div>`;
        return `${statusHtml}${streamBlock}`;
    }

    // ── Incremental block-level streaming render ─────────────────────────────
    // Splits the in-flight stream on blank-line boundaries. Everything before
    // the last blank line is rendered (markdown-it + DOMPurify + pills) and
    // appended as committed HTML; the remainder shows as raw text in a tail
    // span until its paragraph closes. Prose + tables + pills only — no
    // code-fence or LaTeX state tracking (we don't currently emit either).
    const _streamIncrState = new WeakMap();

    function _incrInitLiveEl(liveEl) {
        // Replace whatever's in liveEl (probably raw textContent from the
        // pre-incremental code path) with the committed/tail structure.
        const existing = liveEl.textContent || '';
        liveEl.textContent = '';
        const committed = document.createElement('div');
        committed.className = 'answer-committed';
        const tail = document.createElement('span');
        tail.className = 'answer-tail';
        liveEl.appendChild(committed);
        liveEl.appendChild(tail);
        const state = { committed: '', pending: existing, committedEl: committed, tailEl: tail };
        _streamIncrState.set(liveEl, state);
        return state;
    }

    function _incrAppend(liveEl, chunk) {
        let state = _streamIncrState.get(liveEl);
        if (!state) { state = _incrInitLiveEl(liveEl); }
        state.pending += chunk;
        _incrFlushBlocks(state);
        // Schedule a tail repaint via rAF so we re-parse markdown at most
        // ~60fps even if chunks arrive faster. This is what gives the
        // ChatGPT/Claude.ai feel: every chunk shows up, but the markdown
        // parser doesn't run for every single token (which would peg CPU
        // on long replies).
        _scheduleTailRepaint(state, chunk);
    }

    let _tailRafScheduled = false;
    const _tailRepaintQueue = new Set();
    function _scheduleTailRepaint(state, chunk) {
        state._lastChunk = chunk;
        _tailRepaintQueue.add(state);
        if (_tailRafScheduled) { return; }
        _tailRafScheduled = true;
        requestAnimationFrame(() => {
            _tailRafScheduled = false;
            const batch = Array.from(_tailRepaintQueue);
            _tailRepaintQueue.clear();
            for (const s of batch) {
                try {
                    _incrPaintTail(s, s._lastChunk || '');
                } catch (e) {
                    // Defensive — a renderer regression shouldn't kill the stream.
                    if (s.tailEl) { s.tailEl.textContent = s.pending; }
                }
            }
        });
    }

    // Make the in-flight markdown buffer safe to render in isolation:
    //  - close an odd code fence so the tail isn't stuck inside <code>,
    //  - close an odd $$ math block so KaTeX doesn't gobble the rest,
    //  - close an odd ` (inline code) span on the last line.
    // Returns {text, hasOpenFence, hasOpenMath}. Caller uses the open
    // flags to decide whether the closing block can be safely committed
    // (we never commit an open fence — it has to close first).
    function _balancePartialMarkdown(buf) {
        let text = buf;
        let hasOpenFence = false;
        let hasOpenMath = false;
        // Count fenced code blocks. ``` or ~~~ at line-start.
        const fenceMatches = text.match(/^(```|~~~)/gm);
        if (fenceMatches && fenceMatches.length % 2 === 1) {
            hasOpenFence = true;
            // Make sure the fence has a trailing newline before the close
            // so markdown-it treats it as a block, not an inline literal.
            if (!text.endsWith('\n')) { text += '\n'; }
            text += '```\n';
        }
        // Display-mode math $$ … $$. Only count when NOT inside a fence
        // (the balancer already closed an odd fence above, so it's safe).
        if (!hasOpenFence) {
            const mathMatches = text.match(/\$\$/g);
            if (mathMatches && mathMatches.length % 2 === 1) {
                hasOpenMath = true;
                text += '$$';
            }
        }
        // Inline code on the last line — only if it doesn't span multiple
        // lines (multi-line backticks are usually accidental and resolve
        // on next chunk; closing them would create flicker).
        if (!hasOpenFence) {
            const lastNl = text.lastIndexOf('\n');
            const lastLine = lastNl >= 0 ? text.slice(lastNl + 1) : text;
            const tickCount = (lastLine.match(/`/g) || []).length;
            if (tickCount % 2 === 1) { text += '`'; }
        }
        return { text, hasOpenFence, hasOpenMath };
    }

    // GFM table delimiter row: |---|:---:|---:| etc.
    const _TABLE_DELIM_RE = /^\s*\|?\s*:?-{3,}:?\s*(\|\s*:?-{3,}:?\s*)+\|?\s*$/m;

    function _pendingLooksLikeTable(pending) {
        const firstLine = pending.split('\n').find((l) => l.trim().length) || '';
        if (!firstLine.trim().startsWith('|')) { return false; }
        return _TABLE_DELIM_RE.test(pending);
    }

    function _incrPaintTail(state, chunk) {
        const pending = state.pending;
        if (!pending) {
            state.tailEl.textContent = '';
            state.tailIsHtml = false;
            return;
        }
        // Table mode: re-render the tail as HTML when a row just completed
        // (chunk ended with newline). Skip mid-row chunks so partial cells
        // don't flicker into half-rendered tables.
        if (_pendingLooksLikeTable(pending)) {
            const justFinishedRow = chunk.endsWith('\n');
            if (justFinishedRow || !state.tailIsHtml) {
                const html = renderFormattedMessage(pending);
                if (html) {
                    state.tailEl.innerHTML = html;
                    state.tailIsHtml = true;
                    return;
                }
            } else {
                // Mid-row chunk inside a table — keep last rendered HTML, don't repaint.
                return;
            }
        }
        // Live-markdown tail: render the in-flight buffer through
        // markdown-it on every chunk so headings, **bold**, lists, code,
        // and KaTeX math appear formatted as soon as the syntax is typed
        // — not after the paragraph closes. The balancer ensures partial
        // fences/math don't bleed into the tail's siblings.
        try {
            const { text: balanced } = _balancePartialMarkdown(pending);
            const html = renderFormattedMessage(balanced);
            if (html) {
                state.tailEl.innerHTML = html;
                renderPendingKatex(state.tailEl);
                state.tailIsHtml = true;
                return;
            }
        } catch (_e) {
            // Fall through to raw-text tail on any parser hiccup.
        }
        state.tailEl.textContent = pending;
        state.tailIsHtml = false;
    }

    function _incrFlushBlocks(state) {
        // First-flush gate: leading text might be a paper-read-stats line
        // that finalizeStream wants to strip and reroute to a tool row. Strip
        // it from pending here before any block render. Hold if it could
        // still be growing into a match.
        if (!state.statsChecked) {
            const m = state.pending.match(_PAPER_READ_STATS_RE);
            if (m) {
                state.pending = state.pending.slice(m[0].length);
                state.statsChecked = true;
            } else if (state.pending.length < 80 && /^\s*Read\b/i.test(state.pending)) {
                return;
            } else {
                state.statsChecked = true;
            }
        }

        const idx = state.pending.lastIndexOf('\n\n');
        if (idx < 0) { return; }
        const blockText = state.pending.slice(0, idx);

        // If the candidate block has an unclosed code fence or display-math
        // pair, the `\n\n` is INSIDE the fence/math — don't commit yet, or
        // we'd freeze a half-fence into the committed DOM and the rest of
        // the code would render as prose. Hold until the closer arrives.
        const probe = _balancePartialMarkdown(blockText);
        if (probe.hasOpenFence || probe.hasOpenMath) { return; }

        state.pending = state.pending.slice(idx + 2);
        if (!blockText.trim()) { return; }

        const html = renderFormattedMessage(blockText);
        if (!html) { return; }
        const tpl = document.createElement('template');
        tpl.innerHTML = html;
        // KaTeX render any math placeholders we just inserted.
        const wrap = document.createElement('div');
        wrap.appendChild(tpl.content);
        renderPendingKatex(wrap);
        while (wrap.firstChild) { state.committedEl.appendChild(wrap.firstChild); }
        state.committed += (state.committed ? '\n\n' : '') + blockText;
    }

    function _incrFlushAll(liveEl) {
        const state = _streamIncrState.get(liveEl);
        if (!state) { return null; }
        if (state.pending.trim()) {
            const html = renderFormattedMessage(state.pending);
            if (html) {
                const tpl = document.createElement('template');
                tpl.innerHTML = html;
                const wrap = document.createElement('div');
                wrap.appendChild(tpl.content);
                renderPendingKatex(wrap);
                while (wrap.firstChild) { state.committedEl.appendChild(wrap.firstChild); }
                state.committed += (state.committed ? '\n\n' : '') + state.pending;
            }
            state.pending = '';
        }
        state.tailEl.remove();
        return state;
    }

    // ── LaTeX / KaTeX support ────────────────────────────────────────────────
    // Pending math expressions registered during render; consumed by
    // renderPendingKatex() once the HTML is in the DOM. Lives in the closure so
    // IDs stay stable across calls.
    const _pendingKatex = new Map();
    let _pendingKatexSeq = 0;

    function _registerKatex(expr, display) {
        const id = 'kx_' + (++_pendingKatexSeq);
        _pendingKatex.set(id, { expr: expr, display: !!display });
        return id;
    }

    function renderPendingKatex(root) {
        if (!root || typeof katex === 'undefined') { return; }
        const pending = root.querySelectorAll('.katex-pending');
        pending.forEach((el) => {
            const id = el.getAttribute('data-kx');
            const entry = id ? _pendingKatex.get(id) : null;
            if (!entry) { return; }
            try {
                katex.render(entry.expr, el, {
                    displayMode: entry.display,
                    throwOnError: false,
                    strict: 'ignore',
                    output: 'html',
                });
                el.classList.remove('katex-pending');
            } catch (_e) {
                // Fall back to the raw source so users still see the intent.
                el.textContent = (entry.display ? '$$' : '$') + entry.expr + (entry.display ? '$$' : '$');
                el.classList.remove('katex-pending');
                el.classList.add('katex-error');
            } finally {
                _pendingKatex.delete(id);
            }
        });
    }

    // ── Markdown rendering: markdown-it + DOMPurify + custom pill decoration ──
    //
    // The webview loads vendor.bundle.js BEFORE main.js, exposing
    // window.markdownit + window.DOMPurify. We let markdown-it handle every
    // block construct (paragraphs, lists, GFM tables, code, headings, etc.)
    // and sanitize the result, then walk the DOM to layer in our custom pills
    // (file paths, DOI/arXiv ids, URL pills, source chips) — but only over
    // raw text nodes, never inside <a>/<code>/<pre>.
    const _md = (typeof window !== 'undefined' && typeof window.markdownit === 'function')
        ? window.markdownit({
            html: false,        // we sanitize anyway, but block raw HTML upstream
            linkify: true,      // bare URLs become <a> automatically
            breaks: false,      // single newlines collapse — paragraphs are paragraphs
            typographer: false, // no smart quotes; keep technical text exact
        })
        : null;
    const _purify = (typeof window !== 'undefined' && window.DOMPurify) ? window.DOMPurify : null;

    function renderFormattedMessage(text, _options) {
        let normalized = String(text || '')
            .replace(/\r\n/g, '\n')
            .replace(/\r/g, '\n')
            .replace(/\n{3,}/g, '\n\n')
            .trim();

        if (!normalized) {
            return '';
        }

        // Extract math BEFORE markdown-it sees it. markdown-it has no $…$
        // grammar, so inline math like $E=mc^2$ would otherwise leak through
        // and `_` inside expressions would be misread as italic. Display ($$)
        // before inline ($) so the inline regex doesn't swallow a pair.
        normalized = normalized.replace(/\$\$([\s\S]+?)\$\$/g, (_m, expr) => {
            const id = _registerKatex(expr.trim(), true);
            return `K${id}`;
        });
        normalized = normalized.replace(/\$(?!\s)([^\$\n]+?)(?<!\s)\$/g, (_m, expr) => {
            const id = _registerKatex(expr, false);
            return `K${id}`;
        });

        // Bibliography-like numbered items read better when the paper title is
        // visually separated from citation metadata such as DOI / URL.
        normalized = normalized.replace(
            /^(\s*\d+\.\s+)(.+?)(\s+[—-]\s+(?:doi|arxiv|https?:\/\/))/gim,
            (_m, lead, title, tail) => `${lead}**${title.trim()}**${tail}`,
        );

        // Convert `arxiv:XXXX.XXXXX` and `doi:10.XXXX/...` tokens into
        // proper markdown links BEFORE handing to markdown-it. The backend
        // (paper_linkify.py) injects these tokens to make paper citations
        // clickable, but they sit inside bold runs like
        // "**TextArena (arxiv:2504.11442)**" where the post-render arxiv
        // pill replacer doesn't reach. Pre-converting to markdown-link
        // syntax lets markdown-it produce a proper <a> inside the bold.
        //
        // Skip tokens already inside an explicit markdown link
        // [...](...) — those are user-written and should be left alone.
        normalized = normalized.replace(
            /(^|[^\w\/\[\(])arxiv\s*[:\-]?\s*(\d{4}\.\d{4,5}(?:v\d+)?)/gi,
            (_full, lead, aid) => {
                const clean = aid.replace(/v\d+$/, '');
                return `${lead}[arxiv:${aid}](https://arxiv.org/abs/${clean})`;
            },
        );
        normalized = normalized.replace(
            /(^|[^\w\/\[\(])doi\s*[:\-]?\s*(10\.\d{4,9}\/[^\s<>"',()\[\]]+)/gi,
            (_full, lead, doi) => `${lead}[doi:${doi}](https://doi.org/${doi})`,
        );

        let html;
        if (_md) {
            html = _md.render(normalized);
        } else {
            html = `<p>${escapeHtml(normalized).replace(/\n/g, '<br>')}</p>`;
        }

        if (_purify) {
            html = _purify.sanitize(html, {
                ADD_TAGS: ['svg', 'path', 'circle', 'polyline', 'line', 'polygon', 'rect', 'g'],
                ADD_ATTR: [
                    'target', 'rel', 'data-file-link', 'data-file-path',
                    'data-line-start', 'data-line-end', 'data-kx', 'data-display',
                    'data-lang', 'viewBox', 'fill', 'stroke', 'stroke-width',
                    'stroke-linecap', 'stroke-linejoin', 'd', 'cx', 'cy', 'r',
                    'x1', 'y1', 'x2', 'y2', 'points', 'aria-hidden',
                ],
            });
        }

        // Decorate text nodes with custom pills. Skip <a>/<code>/<pre> so we
        // don't double-link anything markdown-it already handled.
        html = _decoratePills(html);

        // Swap math placeholders for spans renderPendingKatex will fill in.
        return html.replace(/K(kx_\d+)/g, (_m, id) => {
            const entry = _pendingKatex.get(id);
            const display = entry && entry.display ? '1' : '0';
            return `<span class="katex-pending" data-kx="${id}" data-display="${display}"></span>`;
        });
    }

    // ── Pill decoration ──────────────────────────────────────────────────────
    // Walk the rendered HTML and replace patterns inside text nodes (NOT
    // inside <a>/<code>/<pre>/<script>/<style>) with our pill markup.
    const _PILL_SKIP_TAGS = new Set(['A', 'CODE', 'PRE', 'SCRIPT', 'STYLE', 'KBD', 'SAMP']);

    function _decoratePills(html) {
        if (typeof document === 'undefined') { return html; }
        const tpl = document.createElement('template');
        tpl.innerHTML = html;

        function walk(node) {
            if (node.nodeType === Node.ELEMENT_NODE) {
                if (_PILL_SKIP_TAGS.has(node.tagName)) { return; }
                const kids = Array.from(node.childNodes);
                for (const child of kids) { walk(child); }
                return;
            }
            if (node.nodeType === Node.TEXT_NODE) {
                _decorateTextNode(node);
            }
        }
        walk(tpl.content);
        return tpl.innerHTML;
    }

    function _decorateTextNode(textNode) {
        const original = textNode.nodeValue;
        if (!original || original.length < 3) { return; }

        let parts = [{ type: 'text', value: original }];

        // DOI pills
        parts = _applyPattern(parts, /(?:^|[^a-zA-Z0-9_\/])doi\s*[:\-]?\s*(10\.\d{4,9}\/[^\s<>"',()\[\]]+)/gi, (full, doi) => {
            const lead = /[a-zA-Z0-9_\/]/.test(full.charAt(0)) ? '' : full.charAt(0);
            const url = `https://doi.org/${doi}`;
            const svg = '<svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="10"/><path d="M8 12h8"/><path d="M12 8v8"/></svg>';
            return {
                lead,
                html: `<a class="nw-link-pill nw-link-pill-doi" href="${url}" target="_blank" rel="noopener noreferrer">${svg}<span class="nw-link-pill-text">doi:${escapeHtml(doi)}</span></a>`,
            };
        });

        // arXiv pills
        parts = _applyPattern(parts, /(?:^|[^a-zA-Z0-9])arxiv\s*[:\-]?\s*(\d{4}\.\d{4,5}(?:v\d+)?)/gi, (full, aid) => {
            const lead = /^arxiv/i.test(full) ? '' : full.charAt(0);
            const clean = aid.replace(/v\d+$/, '');
            const url = `https://arxiv.org/abs/${clean}`;
            const svg = '<svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"/><polyline points="14 2 14 8 20 8"/></svg>';
            return {
                lead,
                html: `<a class="nw-link-pill nw-link-pill-arxiv" href="${url}" target="_blank" rel="noopener noreferrer">${svg}<span class="nw-link-pill-text">arxiv:${escapeHtml(aid)}</span></a>`,
            };
        });

        // Source chips like "[arxiv]", "[openalex]" — only known sources.
        parts = _applyPattern(parts, /\[([a-z]+)\]/g, (full, name) => {
            if (!_KNOWN_SOURCES.has(name)) { return null; }
            return { lead: '', html: `<span class="nw-source-chip src-${name}">${escapeHtml(name)}</span>` };
        });

        if (parts.length === 1 && parts[0].type === 'text' && parts[0].value === original) {
            return;
        }
        const frag = document.createDocumentFragment();
        for (const p of parts) {
            if (p.type === 'text') {
                if (p.value) { frag.appendChild(document.createTextNode(p.value)); }
            } else {
                const span = document.createElement('span');
                span.innerHTML = p.value;
                while (span.firstChild) { frag.appendChild(span.firstChild); }
            }
        }
        textNode.parentNode.replaceChild(frag, textNode);
    }

    function _applyPattern(parts, regex, handler) {
        const out = [];
        for (const p of parts) {
            if (p.type !== 'text') { out.push(p); continue; }
            const text = p.value;
            let lastEnd = 0;
            let matched = false;
            let m;
            regex.lastIndex = 0;
            while ((m = regex.exec(text)) !== null) {
                const result = handler(m[0], m[1], m.index, text);
                if (!result) { continue; }
                matched = true;
                const { lead, html } = result;
                const before = text.slice(lastEnd, m.index);
                if (before) { out.push({ type: 'text', value: before }); }
                if (lead) { out.push({ type: 'text', value: lead }); }
                out.push({ type: 'html', value: html });
                lastEnd = m.index + m[0].length;
            }
            if (!matched) { out.push(p); continue; }
            const tail = text.slice(lastEnd);
            if (tail) { out.push({ type: 'text', value: tail }); }
        }
        return out;
    }
})();
