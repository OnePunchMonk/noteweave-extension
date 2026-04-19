// main.js — NoteWeave webview UI logic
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

    // ── Voice input (recording handled by extension host) ─────────────────
    let _voiceState = 'idle';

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
        setVoiceState('recording');
        vscode.postMessage({ type: 'voice_start' });
    }

    function stopVoiceRecording() {
        if (_voiceState !== 'recording') return;
        setVoiceState('transcribing');
        vscode.postMessage({ type: 'voice_stop' });
    }

    if (btnMic) {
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

    // Capture header logo (symbol) for system messages
    const _symbolLogoSrc = (() => {
        const img = document.getElementById('header-logo');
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
    const modeRadios    = document.querySelectorAll('input[name="keys-mode"]');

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
    }

    let currentStreamMsg   = null;   // the message div currently being streamed into
    let currentSessionMsgs = [];    // messages in current live session (for saving)
    let viewingHistory     = false;  // true when showing a past session
    let _waitingForAnswer  = false;  // true when agent asked ask_user, next send = answer
    let _typingIndicatorEl = null;   // transient typing indicator while NoteWeave is preparing a response
    let _lastAskUserQuestion = '';   // deduplicate consecutive ask_user questions
    let _lastThoughtDiv = null;      // track last thought div so we can remove it if ask_user follows
    let _forceOwnKeysMode = false;
    let _lastNoteweaveEventKey = null;
    let _lastNoteweaveEventEl = null;
    let _lastNoteweaveEventSessionIndex = -1;
    let _pendingNoteweaveEventKey = null;

    // ── Pipeline bar ──────────────────────────────────────────────────────────
    const AGENT_TO_STAGE = {
        orchestrator: 'explore', exploration: 'explore',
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

    function recordSession(preview) {
        if (!currentSessionMsgs.length) { return; }
        const sessions = loadHistory();
        sessions.unshift({
            id:       Date.now(),
            date:     new Date().toISOString(),
            preview:  preview || '(no preview)',
            messages: currentSessionMsgs.slice(),
        });
        if (sessions.length > MAX_HISTORY) { sessions.length = MAX_HISTORY; }
        saveHistory(sessions);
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
        document.querySelector('input[name="keys-mode"][value="own"]').checked = true;
        byokFields.classList.remove('hidden');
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
        keysPanel.classList.remove('hidden');
        _forceOwnKeysMode = true;
        selectOwnKeysMode();
        vscode.postMessage({ type: 'load_keys' });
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

    function renderHistoryList() {
        const sessions = loadHistory();
        historyList.innerHTML = '';
        // Show/hide clear button based on whether there are sessions
        if (!sessions.length) {
            btnClearHist.classList.add('hidden');
            historyList.innerHTML = '<div class="history-empty">No previous sessions yet.</div>';
            return;
        }
        btnClearHist.classList.remove('hidden');
        sessions.forEach(sess => {
            const item = document.createElement('div');
            item.className = 'history-item';
            const dateStr = new Date(sess.date).toLocaleString(undefined, {
                month: 'short', day: 'numeric',
                hour: '2-digit', minute: '2-digit',
            });
            item.innerHTML = `
                <div class="history-item-dot"></div>
                <div class="history-item-body">
                    <div class="history-item-date">${dateStr}</div>
                    <div class="history-item-preview">${escapeHtml(sess.preview)}</div>
                </div>`;
            item.addEventListener('click', () => restoreSession(sess, item));
            historyList.appendChild(item);
        });
    }

    function restoreSession(sess, itemEl) {
        // Mark active
        historyList.querySelectorAll('.history-item').forEach(i => i.classList.remove('active'));
        itemEl.classList.add('active');
        historyPanel.classList.add('hidden');

        viewingHistory = true;
        messagesEl.innerHTML = '';

        // Banner
        const banner = document.createElement('div');
        banner.className = 'history-banner';
        const dateStr = new Date(sess.date).toLocaleString(undefined, {
            month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit',
        });
        banner.innerHTML = `Session from ${dateStr} — read only
            <button class="history-banner-new" id="btn-new-session">+ New session</button>`;
        messagesEl.appendChild(banner);

        // Replay stored messages
        (sess.messages || []).forEach(m => {
            if (m.type === 'user') {
                _appendUserMsgEl(m.text);
            } else if (m.type === 'agent') {
                _appendAgentMsgEl(m.agent, m.text);
            } else if (m.type === 'switch') {
                _appendAgentSwitchEl(m.agent, m.desc);
            } else if (m.type === 'system') {
                _appendSystemMsgEl(m.text);
            }
        });

        document.getElementById('btn-new-session')?.addEventListener('click', startNewSession);
        scrollBottom();
        sendBtn.disabled = true;
        inputEl.placeholder = 'Viewing history — click "+ New session" to start fresh.';
    }

    function startNewSession() {
        vscode.postMessage({ type: 'new_session' });
        viewingHistory = false;
        messagesEl.innerHTML = '';
        currentSessionMsgs = [];
        resetNoteweaveEventDedup();
        sendBtn.disabled = false;
        inputEl.placeholder = 'Describe your research goal…';
        setStatus('ready', 'connected');
        setAgent('system');
        resetPipelineBar();
        _currentGroup = _currentGroupContent = _currentSwitchRow = null;
    }

    // ── New-chat button ───────────────────────────────────────────────────────
    document.getElementById('btn-new-chat')?.addEventListener('click', () => {
        historyPanel.classList.add('hidden');
        startNewSession();
    });

    btnLogin?.addEventListener('click', () => {
        if (_isAuthenticated) {
            requestLogout();
        } else {
            requestLogin();
        }
    });

    // ── Status button ─────────────────────────────────────────────────────────
    document.getElementById('btn-status')?.addEventListener('click', () => {
        // Show status by filling input and focusing
        inputEl.value = 'Show me the current pipeline status and what has been completed so far';
        inputEl.focus();
        updateSendBtn();
        // Close more menu
        document.getElementById('more-menu')?.classList.add('hidden');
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

    // ── History panel ─────────────────────────────────────────────────────────
    btnHistory.addEventListener('click', () => {
        moreMenu?.classList.add('hidden');
        historyPanel.classList.toggle('hidden');
        if (!historyPanel.classList.contains('hidden')) {
            keysPanel.classList.add('hidden');
            renderHistoryList();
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
    const _savedState = vscode.getState() || {};
    // Whitelist persisted target_agent — older builds allowed planner/reviewer/etc.
    // If stale state still holds a defunct agent, snap back to auto.
    const VALID_TARGET_AGENTS = new Set(['auto', 'exploration']);
    let currentTargetAgent = VALID_TARGET_AGENTS.has(_savedState.targetAgent)
        ? _savedState.targetAgent
        : 'auto';
    if (currentTargetAgent !== _savedState.targetAgent) {
        vscode.setState({ ..._savedState, targetAgent: currentTargetAgent });
    }

    const MODE_LABELS = { ask: 'Ask', auto: 'Auto', plan: 'Scheme' };
    const MODE_ICONS = {
        auto: '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M9.937 15.5A2 2 0 0 0 8.5 14.063l-6.135-1.582a.5.5 0 0 1 0-.962L8.5 9.936A2 2 0 0 0 9.937 8.5l1.582-6.135a.5.5 0 0 1 .963 0L14.063 8.5A2 2 0 0 0 15.5 9.937l6.135 1.581a.5.5 0 0 1 0 .964L15.5 14.063a2 2 0 0 0-1.437 1.437l-1.582 6.135a.5.5 0 0 1-.963 0z"/><path d="M20 3v4"/><path d="M22 5h-4"/></svg>',
        ask:  '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M7.9 20A9 9 0 1 0 4 16.1L2 22Z"/><path d="M9.09 9a3 3 0 0 1 5.83 1c0 2-3 3-3 3"/><path d="M12 17h.01"/></svg>',
        plan: '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><rect width="8" height="4" x="8" y="2" rx="1" ry="1"/><path d="M16 4h2a2 2 0 0 1 2 2v14a2 2 0 0 1-2 2H6a2 2 0 0 1-2-2V6a2 2 0 0 1 2-2h2"/><path d="M9 14h6"/><path d="M9 18h6"/></svg>',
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
            inputArea.classList.remove('mode-auto', 'mode-ask', 'mode-plan');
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

    // ── Tool approval ─────────────────────────────────────────────────────────
    btnToolApprove.addEventListener('click', () => {
        toolApprovalPanel.classList.add('hidden');
        vscode.postMessage({ type: 'tool_approval', approved: true, id: _pendingToolCallId });
        _pendingToolCallId = null;
    });

    btnToolDeny.addEventListener('click', () => {
        toolApprovalPanel.classList.add('hidden');
        vscode.postMessage({ type: 'tool_approval', approved: false, id: _pendingToolCallId });
        _pendingToolCallId = null;
    });

    function showToolApproval(tool, args, callId) {
        _pendingToolCallId = callId;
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

        toolApprovalPanel.querySelector('.tool-approval-icon').innerHTML = iconSvg;
        toolApprovalPanel.querySelector('.tool-approval-name').textContent = tool;
        toolApprovalPanel.querySelector('.tool-approval-args').textContent = String(argPreview).slice(0, 80);
        toolApprovalPanel.classList.remove('hidden');
        scrollBottom();
    }

    // ── Keys panel ────────────────────────────────────────────────────────────
    btnKeys.addEventListener('click', () => {
        moreMenu?.classList.add('hidden');
        hideTokenLimitPopup();
        keysPanel.classList.toggle('hidden');
        if (!keysPanel.classList.contains('hidden')) {
            historyPanel.classList.add('hidden');
            showKeysStatus('');
            vscode.postMessage({ type: 'load_keys' });
        }
    });

    // ── Panel close buttons ───────────────────────────────────────────────────
    document.querySelectorAll('.panel-close-btn').forEach(btn => {
        btn.addEventListener('click', () => {
            const panelId = btn.getAttribute('data-panel');
            if (panelId) {
                document.getElementById(panelId)?.classList.add('hidden');
            }
        });
    });

    modeRadios.forEach(radio => {
        radio.addEventListener('change', () => {
            const own = document.querySelector('input[name="keys-mode"]:checked').value === 'own';
            byokFields.classList.toggle('hidden', !own);
            showKeysStatus('');
        });
    });

    btnSaveKeys.addEventListener('click', () => {
        const usePlatform = document.querySelector('input[name="keys-mode"]:checked').value === 'platform';
        const anthropic = keyAnthropic.value.trim();
        const openai = keyOpenAI.value.trim();
        const s2 = keyS2.value.trim();
        if (!usePlatform && (!anthropic || !openai || !s2)) {
            showKeysStatus('Fill API keys', 'error');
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

    let _allFiles      = [];     // full workspace file list (fetched on @)
    let _selectedFiles = [];     // list of selected relative paths
    let _atActive      = false;  // is @ picker open?
    let _atStart       = -1;     // cursor position where @ was typed (reserved for inline replace)
    let _focusedIdx    = -1;     // keyboard navigation index

    function openFilePicker() {
        _atActive = true;
        _focusedIdx = -1;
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
            item.innerHTML = `<span class="fp-icon"><svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M15 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V7Z"/><path d="M14 2v4a2 2 0 0 0 2 2h4"/></svg></span>
                <span class="fp-name" title="${escapeHtml(f)}">
                  ${escapeHtml(name)}<span class="fp-dir"> ${escapeHtml(dir)}</span>
                </span>
                ${_selectedFiles.includes(f) ? '<span class="fp-check"><svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><polyline points="20 6 9 17 4 12"/></svg></span>' : ''}`;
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
            chip.innerHTML = `<span class="fp-icon"><svg width="10" height="10" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M15 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V7Z"/><path d="M14 2v4a2 2 0 0 0 2 2h4"/></svg></span>
                <span class="file-chip-name" title="${escapeHtml(path)}">${escapeHtml(name)}</span>
                <button class="file-chip-remove" title="Remove"><svg width="10" height="10" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M18 6 6 18"/><path d="m6 6 12 12"/></svg></button>`;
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
        const fileNote = _selectedFiles.length
            ? `\n\nAttached: ${_selectedFiles.map(f => f.split('/').pop()).join(', ')}`
            : '';
        appendUserMessage(text + fileNote);
        vscode.postMessage({
            type: 'userMessage',
            text,
            mode:          currentMode,
            effort:        currentEffort,
            target_agent:  currentTargetAgent,
            context_files: _selectedFiles.slice(),
        });
        inputEl.value = '';
        _selectedFiles = [];
        renderFileChips();
        sendBtn.disabled = true;
        setStatus('thinking', 'active');
        showTypingIndicator();
    }

    // Send button doubles as stop button when pipeline is active
    sendBtn.addEventListener('click', () => {
        if (_pipelineActive) {
            _pendingNoteweaveEventKey = 'pipeline-stopped';
            vscode.postMessage({ type: 'stop_pipeline' });
            _setPipelineActive(false);
            setStatus('stopped', 'error');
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
    let currentSlashCmd = '/explore';
    if (btnSlash && slashMenu) {
        btnSlash.addEventListener('click', (e) => {
            e.stopPropagation();
            slashMenu.classList.toggle('hidden');
            // Toggle open state on button
            btnSlash.classList.toggle('open', !slashMenu.classList.contains('hidden'));
            if (!slashMenu.classList.contains('hidden')) {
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
                '/explore':  'Search papers, analyze, or plan research…',
            };
            inputEl.placeholder = placeholders[cmd] || 'What do you want to research?';
        }

        slashMenu.querySelectorAll('.slash-item').forEach(item => {
            item.addEventListener('click', () => {
                const cmd = item.dataset.cmd;
                slashMenu.classList.add('hidden');
                btnSlash.classList.remove('open');

                if (cmd === '/clear') {
                    messagesEl.innerHTML = '';
                    // Re-add welcome screen
                    messagesEl.innerHTML = `<div id="welcome-screen">
                        <img class="welcome-logo" src="${_welcomeLogoSrc}" alt="Noteweave" />
                        <div class="welcome-title">Research with Noteweave</div>
                        <div class="welcome-sub">Plan research, search papers, analyze literature, and generate experiment plans.</div>
                    </div>`;
                    currentSessionMsgs = [];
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
                    '/explore': { agent: 'exploration', text: '' },
                };
                const mapping = agentMap[cmd];
                if (mapping) {
                    setSlashCmd(cmd);
                    currentTargetAgent = mapping.agent;
                    vscode.setState({ ...(vscode.getState() || {}), targetAgent: currentTargetAgent });
                    inputEl.value = mapping.text;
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
            sendBtn.title = 'Stop (Esc)';
            sendBtn.classList.add('stop-active');
            sendBtn.disabled = false;
        } else {
            sendBtn.innerHTML = '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="m5 12 7-7 7 7"/><path d="M12 19V5"/></svg>';
            sendBtn.title = 'Send (Enter)';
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
                _currentGroup = null;
                _currentGroupContent = null;
                currentStreamMsg = null;
                resetNoteweaveEventDedup();
                _waitingForAnswer = false;
                _typingIndicatorEl = null;
                _lastAskUserQuestion = '';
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

            case 'session_snapshot': {
                _pipelineActive = !!msg.pipeline_active;
                hideTypingIndicator();

                if (msg.pending_input?.kind === 'ask_user') {
                    _waitingForAnswer = true;
                    _lastAskUserQuestion = msg.pending_input.question || _lastAskUserQuestion;
                    sendBtn.disabled = false;
                    inputEl.focus();
                    setStatus('waiting', 'waiting for answer');
                } else if (_pipelineActive) {
                    _waitingForAnswer = false;
                    sendBtn.disabled = true;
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
                document.querySelector('input[name="keys-mode"][value="platform"]').checked = usePlatformKeys;
                document.querySelector('input[name="keys-mode"][value="own"]').checked = !usePlatformKeys;
                byokFields.classList.toggle('hidden', usePlatformKeys);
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

            case 'keys_error': {
                showKeysStatus(msg.message || 'Fill API keys', 'error');
                break;
            }

            case 'agent_switch':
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
                break;

            case 'stream':
                hideTypingIndicator();
                appendStream(msg.agent, msg.text);
                break;

            case 'thought': {
                hideTypingIndicator();
                finalizeStream();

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

                // Skip rendering entirely if action is ask_user — the action block shows the question
                if (actionText === 'ask_user') { break; }

                const thoughtDiv = document.createElement('div');
                thoughtDiv.className = 'step-block thought-block';

                if (thoughtText) {
                    const tEl = document.createElement('div');
                    tEl.className = 'thought-text';
                    tEl.textContent = thoughtText;
                    thoughtDiv.appendChild(tEl);
                }
                if (actionText) {
                    // Render action as a mini tool card instead of plain text
                    const info = TOOL_LABELS[actionText] || { label: actionText, desc: '' };
                    const aEl = document.createElement('div');
                    aEl.className = 'tool-block';
                    aEl.setAttribute('data-tool', actionText);
                    aEl.innerHTML = `
                        <div class="tool-row">
                            <span class="tool-dot"></span>
                            <div class="tool-content">
                                <div class="tool-label-row">
                                    <span class="tool-label">${escapeHtml(info.label)}</span>
                                    <span class="tool-desc">${escapeHtml(info.desc)}</span>
                                </div>
                            </div>
                        </div>`;
                    thoughtDiv.appendChild(aEl);
                }

                if (_currentGroupContent) {
                    _currentGroupContent.appendChild(thoughtDiv);
                } else {
                    messagesEl.appendChild(thoughtDiv);
                }
                _lastThoughtDiv = thoughtDiv;
                scrollToBottom();
                break;
            }

            case 'action': {
                hideTypingIndicator();
                finalizeStream();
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
                    qDiv.className = 'ask-user-block';
                    qDiv.textContent = question;
                    if (_currentGroupContent) {
                        _currentGroupContent.appendChild(qDiv);
                    } else {
                        messagesEl.appendChild(qDiv);
                    }
                    sendBtn.disabled = false;
                    inputEl.focus();
                    setStatus('waiting', 'waiting for answer');
                    _waitingForAnswer = true;
                } else {
                    // Tool call — render with IN/OUT card style
                    const argsStr = typeof msg.args === 'string' ? msg.args : JSON.stringify(msg.args || {});
                    appendToolCall(msg.agent || '', msg.tool, argsStr);
                }
                scrollToBottom();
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
                appendSystemMessage('Logged in successfully.');
                break;

            case 'logout_success':
                hideTypingIndicator();
                setAuthAction(false);
                appendSystemMessage('Logged out successfully.');
                break;

            case 'auth_state':
                setAuthAction(!!msg.authenticated);
                break;

            case 'tool_call':
                hideTypingIndicator();
                finalizeStream();
                appendToolCall(msg.agent, msg.tool, msg.args);
                break;

            case 'tool_result':
                appendToolResult(msg.tool, msg.result);
                break;

            case 'tool_approval_request':
                showToolApproval(msg.tool, msg.args, msg.id);
                break;

            case 'files_list':
                _allFiles = msg.files || [];
                renderFilePickerList(fileSearchInput.value);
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
                    // Transient drop — subtle indicator, don't alarm user
                    setStatus('reconnecting', 'reconnecting\u2026');
                } else {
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

            case 'voice_result':
                setVoiceState('idle');
                if (msg.text) {
                    inputEl.value += (inputEl.value ? ' ' : '') + msg.text;
                    inputEl.focus();
                    inputEl.style.height = 'auto';
                    inputEl.style.height = inputEl.scrollHeight + 'px';
                    updateSendBtn();
                }
                break;

            case 'voice_error':
                setVoiceState('error', msg.message || 'Voice input failed.');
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
                sendBtn.disabled = false;
                appendSystemMessage(msg.message);
                setStatus('done', 'done');
                setAgent('system');
                if (_currentGroup) { _currentGroup.classList.add('done'); }
                _currentSwitchRow && _currentSwitchRow.classList.remove('streaming');
                _currentGroup = _currentGroupContent = _currentSwitchRow = null;
                // Save session to history
                const firstUser = currentSessionMsgs.find(m => m.type === 'user');
                recordSession(firstUser ? firstUser.text.slice(0, 80) : 'Session');
                break;

            case 'error':
                hideTypingIndicator();
                finalizeStream();
                sendBtn.disabled = false;
                if (_isRestoring) {
                    console.warn('[NW] Suppressing replayed error during restore:', msg.message);
                    break;
                }
                appendErrorMessage(msg.message);
                setStatus('waiting', 'waiting');
                setAgent('system');
                recordSession('Error session');
                break;

            case 'quota_exceeded':
                hideTypingIndicator();
                finalizeStream();
                sendBtn.disabled = true;
                appendErrorMessage(msg.message || 'You\u2019ve used all your tokens. Upgrade your plan or contact support.');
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

    // ── DOM helpers ───────────────────────────────────────────────────────────

    function setAgent(agent) {
        // Agent badge removed — no-op
    }

    function hideWelcome() {
        const w = document.getElementById('welcome-screen');
        if (w) { w.remove(); }
    }

    function showTypingIndicator() {
        hideWelcome();
        if (_typingIndicatorEl) { return; }

        const div = document.createElement('div');
        div.className = 'msg system typing-indicator';
        div.innerHTML = `<div class="msg-role"><img src="${_symbolLogoSrc}" alt="Noteweave" class="system-logo" /></div><div class="msg-body"><span class="typing-dots" aria-label="Noteweave is typing" role="status"><span class="typing-dot"></span><span class="typing-dot"></span><span class="typing-dot"></span></span></div>`;
        messagesEl.appendChild(div);
        _typingIndicatorEl = div;
        scrollBottom();
    }

    function hideTypingIndicator() {
        if (_typingIndicatorEl) {
            _typingIndicatorEl.remove();
            _typingIndicatorEl = null;
        }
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

    function appendUserMessage(text, options = {}) {
        hideWelcome();
        hideTypingIndicator();
        finalizeStream();
        resetNoteweaveEventDedup();
        const displayText = stripDirectPrefix(text);
        const div = document.createElement('div');
        div.className = 'msg user';
        div.innerHTML = `<div class="msg-body">${escapeHtml(displayText)}</div>`;
        if (_currentGroupContent) {
            _currentGroupContent.appendChild(div);
        } else {
            messagesEl.appendChild(div);
        }
        if (options.store !== false) {
            currentSessionMsgs.push({ type: 'user', text: displayText });
        }
        scrollBottom();
    }

    function _appendUserMsgEl(text) {
        const displayText = stripDirectPrefix(text);
        resetNoteweaveEventDedup();
        const div = document.createElement('div');
        div.className = 'msg user';
        div.innerHTML = `<div class="msg-body">${escapeHtml(displayText)}</div>`;
        messagesEl.appendChild(div);
    }

    let _currentGroup     = null;   // .agent-group wrapper for the active agent
    let _currentGroupContent = null;  // .agent-group-content div (messages go here)
    let _currentSwitchRow = null;   // .agent-switch-row header for streaming indicator

    // Append agent content to the current group, or fall back to messagesEl
    function _groupAppend(el) {
        (_currentGroupContent || messagesEl).appendChild(el);
    }

    function appendAgentSwitch(agent, description) {
        hideTypingIndicator();
        finalizeStream();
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
            <span class="agent-switch-desc">— ${escapeHtml(description)}</span>`;

        const content = document.createElement('div');
        content.className = 'agent-group-content';

        group.appendChild(row);
        group.appendChild(content);
        messagesEl.appendChild(group);

        _currentGroup       = group;
        _currentGroupContent = content;
        _currentSwitchRow   = row;

        currentSessionMsgs.push({ type: 'switch', agent, desc: description });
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
                <span class="agent-switch-desc">— ${escapeHtml(description)}</span>
            </div>
            <div class="agent-group-content"></div>`;
        messagesEl.appendChild(group);
        return group;
    }

    function appendStream(agent, text) {
        if (isHiddenSystemAgent(agent)) {
            return;
        }
        hideTypingIndicator();
        if (!currentStreamMsg || currentStreamMsg.dataset.agent !== agent) {
            finalizeStream();
            currentStreamMsg = document.createElement('div');
            currentStreamMsg.className = 'msg agent';
            currentStreamMsg.dataset.agent = agent;
            currentStreamMsg.innerHTML = `<div class="msg-role">${escapeHtml(agent)}</div><div class="msg-body streaming"></div>`;
            _groupAppend(currentStreamMsg);
        }
        currentStreamMsg.querySelector('.msg-body').textContent += text;
        scrollBottom();
    }

    function finalizeStream() {
        if (currentStreamMsg) {
            const body = currentStreamMsg.querySelector('.msg-body');
            if (body) {
                body.classList.remove('streaming');
                const finalText = body.textContent || '';
                if (shouldSuppressNoteweaveStatusText(finalText)) {
                    currentStreamMsg.remove();
                } else {
                    body.innerHTML = renderFormattedMessage(finalText);
                    body.classList.add('formatted-answer');
                    currentSessionMsgs.push({
                        type: 'agent',
                        agent: currentStreamMsg.dataset.agent || 'agent',
                        text: finalText,
                    });
                }
            }
            currentStreamMsg = null;
        }
        if (_currentSwitchRow) { _currentSwitchRow.classList.remove('streaming'); }
    }

    function appendAgentMessage(agent, text) {
        if (isHiddenSystemAgent(agent)) {
            return;
        }
        if (shouldSuppressNoteweaveStatusText(text)) {
            return;
        }
        _appendAgentMsgEl(agent, text);
        currentSessionMsgs.push({ type: 'agent', agent, text });
        scrollBottom();
    }

    function _appendAgentMsgEl(agent, text) {
        if (isHiddenSystemAgent(agent)) {
            return;
        }
        resetNoteweaveEventDedup();
        const div = document.createElement('div');
        div.className = 'msg agent';
        div.innerHTML = `<div class="msg-role">${escapeHtml(agent)}</div><div class="msg-body formatted-answer">${renderFormattedMessage(text)}</div>`;
        _groupAppend(div);
    }

    // ── Tool call blocks (Claude Code style) ─────────────────────────────────

    let _lastToolBlock = null;  // reuse when appending result to same tool call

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

    function appendToolCall(_agent, tool, argsJson) {
        hideTypingIndicator();
        finalizeStream();
        resetNoteweaveEventDedup();
        const info = TOOL_LABELS[tool] || { label: tool, desc: '' };
        const descText = info.desc || _toolInputDisplay(tool, argsJson).slice(0, 60);

        const block = document.createElement('div');
        block.className = 'tool-block';
        block.setAttribute('data-tool', tool);
        block.innerHTML = `
            <div class="tool-row">
                <span class="tool-dot"></span>
                <div class="tool-content">
                    <div class="tool-label-row">
                        <span class="tool-label">${escapeHtml(info.label)}</span>
                        <span class="tool-desc">${escapeHtml(descText)}</span>
                        <span class="tool-status tool-spinner">…</span>
                    </div>
                    <div class="tool-out hidden">
                        <span class="tool-section-tag">OUT</span>
                        <pre class="tool-out-text"></pre>
                    </div>
                </div>
            </div>`;

        // Click label row to toggle output
        block.querySelector('.tool-label-row').addEventListener('click', () => {
            const out = block.querySelector('.tool-out');
            if (out && out.querySelector('.tool-out-text').textContent) {
                out.classList.toggle('hidden');
            }
        });

        _groupAppend(block);
        _lastToolBlock = block;
        scrollBottom();
    }

    function appendToolResult(_tool, result) {
        if (!_lastToolBlock) { return; }
        const status = _lastToolBlock.querySelector('.tool-status');
        if (status) { status.innerHTML = '<svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><polyline points="20 6 9 17 4 12"/></svg>'; status.className = 'tool-status tool-done'; }
        const outText = _lastToolBlock.querySelector('.tool-out-text');
        const outDiv = _lastToolBlock.querySelector('.tool-out');
        if (outText && outDiv) {
            outText.textContent = result;
            // Auto-expand if short
            if (result.length < 400) { outDiv.classList.remove('hidden'); }
        }
        _lastToolBlock = null;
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
        currentSessionMsgs.push({ type: 'agent', agent: 'draft', text: `${title}\n${content}` });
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
            const sessionIndex = currentSessionMsgs.push({ type: 'system', text }) - 1;
            if (eventKey) {
                rememberNoteweaveEvent(eventKey, element, sessionIndex);
            } else {
                resetNoteweaveEventDedup();
            }
        }
        scrollBottom();
    }

    function _appendSystemMsgEl(text) {
        const eventKey = classifyNoteweaveEvent(text);
        const reused = !!eventKey && _lastNoteweaveEventEl && _lastNoteweaveEventKey === eventKey;
        const div = reused ? _lastNoteweaveEventEl : document.createElement('div');
        div.className = 'msg system';
        const shouldFormat = shouldFormatRichText(text);
        div.innerHTML = `<div class="msg-role"><img src="${_symbolLogoSrc}" alt="Noteweave" class="system-logo" /></div><div class="msg-body${shouldFormat ? ' formatted-answer' : ''}">${shouldFormat ? renderFormattedMessage(text) : escapeHtml(text)}</div>`;
        if (!reused) {
            messagesEl.appendChild(div);
        }
        return { element: div, eventKey, reused };
    }

    function appendLoginPromptMessage(text) {
        resetNoteweaveEventDedup();
        const div = document.createElement('div');
        div.className = 'msg system login-prompt-msg';
        div.innerHTML = `<div class="msg-role"><img src="${_symbolLogoSrc}" alt="Noteweave" class="system-logo" /></div><div class="msg-body"><div class="login-prompt-text">${escapeHtml(text)}</div><button class="login-inline-btn" type="button">Login</button></div>`;
        div.querySelector('.login-inline-btn')?.addEventListener('click', () => {
            requestLogin();
        });
        messagesEl.appendChild(div);
        currentSessionMsgs.push({ type: 'system', text: text });
        scrollBottom();
    }

    function appendErrorMessage(text) {
        hideTypingIndicator();
        resetNoteweaveEventDedup();
        const div = document.createElement('div');
        div.className = 'msg error';
        div.innerHTML = `<div class="msg-role"><img src="${_symbolLogoSrc}" alt="Noteweave" class="system-logo" /></div><div class="msg-body">${escapeHtml(text)}</div>`;
        messagesEl.appendChild(div);
        currentSessionMsgs.push({ type: 'system', text: `[error] ${text}` });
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

    function scrollBottom() {
        messagesEl.scrollTop = messagesEl.scrollHeight;
    }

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

    function shouldFormatRichText(text) {
        const value = String(text || '');
        return /(^|\s)#{1,6}\s|\*\*[^*]+\*\*|(^|\n)\s*[-*+]\s|(^|\n)\s*\d+[.)]\s|`[^`]+`|\n\n/.test(value);
    }

    function formatInlineMarkdown(text) {
        let html = escapeHtml(text);
        html = html.replace(/`([^`]+)`/g, '<code>$1</code>');
        html = html.replace(/\*\*([^*]+)\*\*/g, '<strong>$1</strong>');
        html = html.replace(/(^|[^*])\*([^*]+)\*(?!\*)/g, '$1<em>$2</em>');
        return html;
    }

    function renderFormattedMessage(text) {
        const normalized = String(text || '')
            .replace(/\r\n/g, '\n')
            .replace(/\r/g, '\n')
            .replace(/\s(#{1,6}\s+)/g, '\n\n$1')
            .trim();

        if (!normalized) {
            return '';
        }

        const blocks = normalized.split(/\n\s*\n/).filter(Boolean);
        const htmlBlocks = [];

        for (const block of blocks) {
            const lines = block.split('\n').map(line => line.trim()).filter(Boolean);
            if (!lines.length) {
                continue;
            }

            if (lines.every(line => /^[-*+]\s+/.test(line))) {
                htmlBlocks.push(`<ul>${lines.map(line => `<li>${formatInlineMarkdown(line.replace(/^[-*+]\s+/, ''))}</li>`).join('')}</ul>`);
                continue;
            }

            if (lines.every(line => /^\d+[.)]\s+/.test(line))) {
                htmlBlocks.push(`<ol>${lines.map(line => `<li>${formatInlineMarkdown(line.replace(/^\d+[.)]\s+/, ''))}</li>`).join('')}</ol>`);
                continue;
            }

            const headingMatch = lines.length === 1 ? lines[0].match(/^(#{1,6})\s+(.*)$/) : null;
            if (headingMatch) {
                const level = Math.min(headingMatch[1].length + 1, 6);
                htmlBlocks.push(`<h${level}>${formatInlineMarkdown(headingMatch[2])}</h${level}>`);
                continue;
            }

            if (lines.every(line => /^>\s?/.test(line))) {
                const quote = lines.map(line => formatInlineMarkdown(line.replace(/^>\s?/, ''))).join(' ');
                htmlBlocks.push(`<blockquote>${quote}</blockquote>`);
                continue;
            }

            htmlBlocks.push(`<p>${formatInlineMarkdown(lines.join(' '))}</p>`);
        }

        return htmlBlocks.join('');
    }
})();
