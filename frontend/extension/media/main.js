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
    const agentBadge   = document.getElementById('agent-badge');
    const statusDot    = document.getElementById('status-dot');
    const statusText   = document.getElementById('status-text');
    const btnAttach    = document.getElementById('btn-attach');
    const btnSlash     = document.getElementById('btn-slash');
    const fileContext  = document.getElementById('file-context');
    const fileCtxText  = document.getElementById('file-context-text');
    let _pipelineActive = false;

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

    let currentStreamMsg   = null;   // the message div currently being streamed into
    let currentSessionMsgs = [];    // messages in current live session (for saving)
    let viewingHistory     = false;  // true when showing a past session
    let _waitingForAnswer  = false;  // true when agent asked ask_user, next send = answer

    // ── Pipeline bar ──────────────────────────────────────────────────────────
    const AGENT_TO_STAGE = {
        orchestrator: 'plan', planner: 'plan',
        hypothesis: 'research', coding: 'code',
        draft: 'write', reviewer: 'review',
    };
    const STAGE_ORDER = ['plan', 'research', 'code', 'write', 'review'];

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
    });

    function renderHistoryList() {
        const sessions = loadHistory();
        historyList.innerHTML = '';
        if (!sessions.length) {
            historyList.innerHTML = '<div class="history-empty">No previous sessions yet.</div>';
            return;
        }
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
        banner.innerHTML = `📂 Session from ${dateStr} — read only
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
        viewingHistory = false;
        messagesEl.innerHTML = '';
        currentSessionMsgs = [];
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
        modesPanel.classList.add('hidden');
        startNewSession();
    });

    document.getElementById('btn-login')?.addEventListener('click', () => {
        vscode.postMessage({ type: 'login' });
    });

    // ── History panel ─────────────────────────────────────────────────────────
    btnHistory.addEventListener('click', () => {
        historyPanel.classList.toggle('hidden');
        if (!historyPanel.classList.contains('hidden')) {
            keysPanel.classList.add('hidden');
            modesPanel.classList.add('hidden');
            renderHistoryList();
        }
    });

    // ── Modes panel ───────────────────────────────────────────────────────────
    const modesPanel       = document.getElementById('modes-panel');
    const btnMode          = document.getElementById('btn-mode');
    const toolApprovalPanel = document.getElementById('tool-approval-panel');
    const btnToolApprove   = document.getElementById('btn-tool-approve');
    const btnToolDeny      = document.getElementById('btn-tool-deny');

    let currentMode   = 'auto';   // 'ask' | 'auto' | 'plan'
    let currentEffort = 'medium'; // 'low' | 'medium' | 'high'
    let _pendingToolCallId = null;

    const MODE_LABELS = { ask: 'ask', auto: 'auto', plan: 'plan' };

    function setMode(mode) {
        currentMode = mode;
        btnMode.textContent = MODE_LABELS[mode] || mode;
        btnMode.className = `input-icon-btn mode-btn ${mode}`;

        // Update checkmarks
        modesPanel.querySelectorAll('.mode-item').forEach(item => {
            const check = item.querySelector('.mode-check');
            const isSelected = item.dataset.mode === mode;
            item.classList.toggle('selected', isSelected);
            check.classList.toggle('hidden', !isSelected);
        });

        // Notify backend
        vscode.postMessage({ type: 'agent_mode', mode, effort: currentEffort });
        modesPanel.classList.add('hidden');
    }

    // Init default selection
    setMode('auto');

    btnMode.addEventListener('click', (e) => {
        e.stopPropagation();
        modesPanel.classList.toggle('hidden');
        if (!modesPanel.classList.contains('hidden')) {
            historyPanel.classList.add('hidden');
            keysPanel.classList.add('hidden');
        }
    });

    modesPanel.querySelectorAll('.mode-item').forEach(item => {
        item.addEventListener('click', () => setMode(item.dataset.mode));
    });

    modesPanel.querySelectorAll('.effort-pill').forEach(pill => {
        pill.addEventListener('click', () => {
            modesPanel.querySelectorAll('.effort-pill').forEach(p => p.classList.remove('active'));
            pill.classList.add('active');
            currentEffort = pill.dataset.effort;
            vscode.postMessage({ type: 'agent_mode', mode: currentMode, effort: currentEffort });
        });
    });

    // Close modes panel when clicking outside
    document.addEventListener('click', (e) => {
        if (!modesPanel.contains(e.target) && e.target !== btnMode) {
            modesPanel.classList.add('hidden');
        }
    });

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
        const icon = { read_file: '📄', write_file: '✏️', bash: '⬡', grep: '🔍' }[tool] || '⚙';
        let argPreview = args;
        try {
            const parsed = JSON.parse(args);
            argPreview = parsed.command || parsed.path || parsed.pattern || args;
        } catch (_) {}

        toolApprovalPanel.querySelector('.tool-approval-icon').textContent = icon;
        toolApprovalPanel.querySelector('.tool-approval-name').textContent = tool;
        toolApprovalPanel.querySelector('.tool-approval-args').textContent = String(argPreview).slice(0, 80);
        toolApprovalPanel.classList.remove('hidden');
        scrollBottom();
    }

    // ── Keys panel ────────────────────────────────────────────────────────────
    btnKeys.addEventListener('click', () => {
        keysPanel.classList.toggle('hidden');
        if (!keysPanel.classList.contains('hidden')) {
            historyPanel.classList.add('hidden');
            modesPanel.classList.add('hidden');
        }
    });

    modeRadios.forEach(radio => {
        radio.addEventListener('change', () => {
            const own = document.querySelector('input[name="keys-mode"]:checked').value === 'own';
            byokFields.classList.toggle('hidden', !own);
        });
    });

    btnSaveKeys.addEventListener('click', () => {
        const usePlatform = document.querySelector('input[name="keys-mode"]:checked').value === 'platform';
        vscode.postMessage({
            type: 'save_keys',
            use_platform_keys: usePlatform,
            anthropic_api_key: keyAnthropic.value.trim(),
            openai_api_key:    keyOpenAI.value.trim(),
            s2_api_key:        keyS2.value.trim(),
        });
    });

    // ── Agent selector ────────────────────────────────────────────────────────
    const agentSelectBtn  = document.getElementById('btn-agent-select');
    const agentDropdown   = document.getElementById('agent-dropdown');
    const _savedState = vscode.getState() || {};
    let currentTargetAgent = _savedState.targetAgent || 'auto';

    agentSelectBtn.addEventListener('click', (e) => {
        e.stopPropagation();
        agentDropdown.classList.toggle('hidden');
        if (!agentDropdown.classList.contains('hidden')) {
            modesPanel.classList.add('hidden');
            keysPanel.classList.add('hidden');
            historyPanel.classList.add('hidden');
        }
    });

    // Restore agent selector UI from persisted state
    if (currentTargetAgent !== 'auto') {
        agentDropdown.querySelectorAll('.agent-opt').forEach(o => o.classList.remove('selected'));
        const saved = agentDropdown.querySelector(`.agent-opt[data-agent="${currentTargetAgent}"]`);
        if (saved) { saved.classList.add('selected'); }
        const labelEl = agentSelectBtn.querySelector('.agent-label');
        if (labelEl) { labelEl.textContent = currentTargetAgent; }
        agentSelectBtn.classList.toggle('targeted', true);
    }

    agentDropdown.querySelectorAll('.agent-opt').forEach(opt => {
        opt.addEventListener('click', () => {
            currentTargetAgent = opt.dataset.agent;
            agentDropdown.querySelectorAll('.agent-opt').forEach(o => o.classList.remove('selected'));
            opt.classList.add('selected');
            const labelEl = agentSelectBtn.querySelector('.agent-label');
            if (labelEl) { labelEl.textContent = currentTargetAgent; }
            agentSelectBtn.classList.toggle('targeted', currentTargetAgent !== 'auto');
            agentDropdown.classList.add('hidden');
            // Persist selection
            vscode.setState({ ...(vscode.getState() || {}), targetAgent: currentTargetAgent });
        });
    });

    document.addEventListener('click', (e) => {
        if (!agentDropdown.contains(e.target) && e.target !== agentSelectBtn) {
            agentDropdown.classList.add('hidden');
        }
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
        inputEl.focus();
    }

    function renderFilePickerList(filter) {
        const q = filter.toLowerCase();
        const filtered = _allFiles.filter(f => !q || f.toLowerCase().includes(q)).slice(0, 80);
        filePickerList.innerHTML = '';
        filtered.forEach((f) => {
            const item = document.createElement('div');
            item.className = 'file-picker-item' + (_selectedFiles.includes(f) ? ' selected' : '');
            item.dataset.path = f;
            const parts = f.split('/');
            const name  = parts.pop();
            const dir   = parts.join('/');
            item.innerHTML = `<span class="fp-icon">📄</span>
                <span class="fp-name" title="${escapeHtml(f)}">
                  ${escapeHtml(name)}<span style="color:var(--faint);font-size:9px"> ${escapeHtml(dir)}</span>
                </span>
                ${_selectedFiles.includes(f) ? '<span class="fp-check">✓</span>' : ''}`;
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
            chip.innerHTML = `<span class="fp-icon" style="font-size:10px">📄</span>
                <span class="file-chip-name" title="${escapeHtml(path)}">${escapeHtml(name)}</span>
                <button class="file-chip-remove" title="Remove">✕</button>`;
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
        if (_atActive && !filePicker.contains(e.target) && e.target !== inputEl) {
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
            return;
        }

        // Show file chips in the user message preview
        const fileNote = _selectedFiles.length
            ? `\n\n📎 ${_selectedFiles.map(f => f.split('/').pop()).join(', ')}`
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
    }

    // Send button doubles as stop button when pipeline is active
    sendBtn.addEventListener('click', () => {
        if (_pipelineActive) {
            vscode.postMessage({ type: 'stop_pipeline' });
            appendSystemMessage('Pipeline stopped.');
            _setPipelineActive(false);
            setStatus('stopped', 'error');
        } else {
            sendMessage();
        }
    });

    // + button opens file picker
    if (btnAttach) {
        btnAttach.addEventListener('click', () => openFilePicker());
    }

    // / button toggles slash command menu
    const slashMenu = document.getElementById('slash-menu');
    if (btnSlash && slashMenu) {
        btnSlash.addEventListener('click', (e) => {
            e.stopPropagation();
            slashMenu.classList.toggle('hidden');
        });

        slashMenu.querySelectorAll('.slash-item').forEach(item => {
            item.addEventListener('click', () => {
                const cmd = item.dataset.cmd;
                slashMenu.classList.add('hidden');

                if (cmd === '/clear') {
                    messagesEl.innerHTML = '';
                    // Re-add welcome screen
                    messagesEl.innerHTML = `<div id="welcome-screen">
                        <div class="welcome-mascot"><svg width="80" height="80" viewBox="0 0 80 80" fill="none"><rect x="20" y="15" width="40" height="50" rx="6" fill="var(--vscode-editor-background, #1a1717)" stroke="currentColor" stroke-width="2" opacity="0.8"/><line x1="28" y1="28" x2="52" y2="28" stroke="currentColor" stroke-width="1.5" opacity="0.3"/><line x1="28" y1="35" x2="48" y2="35" stroke="currentColor" stroke-width="1.5" opacity="0.3"/><line x1="28" y1="42" x2="50" y2="42" stroke="currentColor" stroke-width="1.5" opacity="0.3"/><circle cx="33" cy="22" r="2.5" fill="currentColor" opacity="0.9"/><circle cx="47" cy="22" r="2.5" fill="currentColor" opacity="0.9"/><path d="M36 56 Q40 60 44 56" stroke="currentColor" stroke-width="1.5" fill="none" opacity="0.7"/><path d="M54 12 Q62 5 58 18 L54 25" stroke="#e8a838" stroke-width="2" fill="none"/></svg></div>
                        <div class="welcome-title">NoteWeave</div>
                        <div class="welcome-subtitle">Chat cleared</div>
                    </div>`;
                    currentSessionMsgs = [];
                    inputEl.focus();
                    return;
                }

                if (cmd === '/status') {
                    // Show status inline
                    inputEl.value = 'Show me the current pipeline status and what has been completed so far';
                    inputEl.focus();
                    return;
                }

                // For agent commands, map to the right agent and set input
                const agentMap = {
                    '/research': { agent: 'auto', text: '' },
                    '/plan': { agent: 'planner', text: '' },
                    '/code': { agent: 'coding', text: '' },
                    '/draft': { agent: 'draft', text: '' },
                    '/review': { agent: 'reviewer', text: '' },
                };
                const mapping = agentMap[cmd];
                if (mapping) {
                    // Set the agent selector
                    currentTargetAgent = mapping.agent;
                    const labelEl = agentSelectBtn.querySelector('.agent-label');
                    if (labelEl) { labelEl.textContent = currentTargetAgent; }
                    agentSelectBtn.classList.toggle('targeted', currentTargetAgent !== 'auto');
                    agentDropdown.querySelectorAll('.agent-opt').forEach(o => {
                        o.classList.toggle('selected', o.dataset.agent === currentTargetAgent);
                    });
                    vscode.setState({ ...(vscode.getState() || {}), targetAgent: currentTargetAgent });

                    inputEl.value = mapping.text;
                    inputEl.focus();
                }
            });
        });

        // Close slash menu on outside click
        document.addEventListener('click', (e) => {
            if (!slashMenu.contains(e.target) && e.target !== btnSlash) {
                slashMenu.classList.add('hidden');
            }
        });
    }

    function _setPipelineActive(active) {
        _pipelineActive = active;
        // Toggle send button icon between ↑ (send) and ■ (stop)
        if (active) {
            sendBtn.innerHTML = '<svg width="16" height="16" viewBox="0 0 24 24" fill="currentColor"><rect x="6" y="6" width="12" height="12" rx="2"/></svg>';
            sendBtn.title = 'Stop (Esc)';
            sendBtn.classList.add('stop-active');
            sendBtn.disabled = false;
        } else {
            sendBtn.innerHTML = '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5"><path d="M12 19V5M5 12l7-7 7 7"/></svg>';
            sendBtn.title = 'Send (Enter)';
            sendBtn.classList.remove('stop-active');
        }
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
    window.addEventListener('message', (event) => {
        const msg = event.data;

        switch (msg.type) {
            case 'keys_loaded':
                if (!msg.use_platform_keys) {
                    document.querySelector('input[name="keys-mode"][value="own"]').checked = true;
                    byokFields.classList.remove('hidden');
                    if (msg.anthropic_api_key) { keyAnthropic.placeholder = '••••••••  (saved)'; }
                    if (msg.openai_api_key)    { keyOpenAI.placeholder    = '••••••••  (saved)'; }
                    if (msg.s2_api_key)        { keyS2.placeholder        = '••••••••  (saved)'; }
                }
                break;

            case 'keys_saved': {
                const statusEl = document.getElementById('keys-status');
                statusEl.textContent = '✓ Saved';
                setTimeout(() => { statusEl.textContent = ''; }, 2000);
                break;
            }

            case 'agent_switch':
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
                appendStream(msg.agent, msg.text);
                break;

            case 'thought': {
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
                scrollToBottom();
                break;
            }

            case 'action': {
                finalizeStream();
                if (msg.tool === 'ask_user') {
                    // Show question prominently + enable input
                    const qDiv = document.createElement('div');
                    qDiv.className = 'ask-user-block';
                    qDiv.textContent = msg.args?.question || '';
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
                finalizeStream();
                appendSystemMessage('Please log in to continue.');
                vscode.postMessage({ type: 'login' });
                break;

            case 'login_success':
                appendSystemMessage('✓ Logged in successfully.');
                break;

            case 'tool_call':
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
                finalizeStream();
                renderDatasetPicker(msg);
                break;

            case 'draft_section':
                finalizeStream();
                appendDraftSection(msg.section_title, msg.content);
                break;

            case 'review':
                finalizeStream();
                appendAgentMessage('reviewer', msg.feedback);
                if (msg.ask_continue) {
                    reviewPanel.classList.remove('hidden');
                }
                break;

            case 'chat_done':
                finalizeStream();
                sendBtn.disabled = false;
                inputEl.focus();
                setStatus('ready', 'connected');
                break;

            case 'ws_status':
                if (msg.state === 'connected') {
                    setStatus('ready', 'connected');
                    sendBtn.disabled = false;
                } else {
                    setStatus('offline', 'disconnected');
                }
                break;

            case 'backend_restarted':
                finalizeStream();
                showBackendRestartedBanner();
                break;

            case 'waiting_input':
                finalizeStream();
                sendBtn.disabled = false;
                inputEl.focus();
                setStatus('waiting', 'waiting');
                break;

            case 'done':
                finalizeStream();
                sendBtn.disabled = false;
                appendSystemMessage(`✓ ${msg.message}`);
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
                finalizeStream();
                sendBtn.disabled = false;
                appendErrorMessage(msg.message);
                setStatus('waiting', 'waiting');
                setAgent('system');
                recordSession('Error session');
                break;
        }
    });

    // ── Status indicator ──────────────────────────────────────────────────────
    function setStatus(label, dotClass) {
        statusText.textContent = label;
        statusDot.className = `status-dot ${dotClass || ''}`.trim();
        const active = dotClass === 'active' || dotClass === 'thinking' || label === 'waiting for answer';
        _setPipelineActive(active);
    }

    // ── DOM helpers ───────────────────────────────────────────────────────────

    function setAgent(agent) {
        agentBadge.textContent = `● ${agent}`;
        agentBadge.className = agent;
    }

    function hideWelcome() {
        const w = document.getElementById('welcome-screen');
        if (w) { w.remove(); }
    }

    function appendUserMessage(text) {
        hideWelcome();
        finalizeStream();
        const div = document.createElement('div');
        div.className = 'msg user';
        div.innerHTML = `<div class="msg-body">${escapeHtml(text)}</div>`;
        // If pipeline is active, put user answer inside the agent group
        if (_currentGroupContent) {
            _currentGroupContent.appendChild(div);
        } else {
            messagesEl.appendChild(div);
        }
        currentSessionMsgs.push({ type: 'user', text });
        scrollBottom();
    }

    function _appendUserMsgEl(text) {
        // Used by history replay only
        const div = document.createElement('div');
        div.className = 'msg user';
        div.innerHTML = `<div class="msg-body">${escapeHtml(text)}</div>`;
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
        finalizeStream();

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
                currentSessionMsgs.push({
                    type: 'agent',
                    agent: currentStreamMsg.dataset.agent || 'agent',
                    text: body.textContent,
                });
            }
            currentStreamMsg = null;
        }
        if (_currentSwitchRow) { _currentSwitchRow.classList.remove('streaming'); }
    }

    function appendAgentMessage(agent, text) {
        _appendAgentMsgEl(agent, text);
        currentSessionMsgs.push({ type: 'agent', agent, text });
        scrollBottom();
    }

    function _appendAgentMsgEl(agent, text) {
        const div = document.createElement('div');
        div.className = 'msg agent';
        div.innerHTML = `<div class="msg-role">${escapeHtml(agent)}</div><div class="msg-body">${escapeHtml(text)}</div>`;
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
        finalizeStream();
        const info = TOOL_LABELS[tool] || { label: tool, desc: '' };
        const inputText = _toolInputDisplay(tool, argsJson);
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
                    <div class="tool-in" title="${escapeHtml(argsJson)}">
                        <span class="tool-section-tag">IN</span>
                        <span class="tool-in-text">${escapeHtml(String(inputText).slice(0, 200))}</span>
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
        if (status) { status.textContent = '✓'; status.className = 'tool-status tool-done'; }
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
        _appendSystemMsgEl(text);
        currentSessionMsgs.push({ type: 'system', text });
        scrollBottom();
    }

    function _appendSystemMsgEl(text) {
        const div = document.createElement('div');
        div.className = 'msg system';
        div.innerHTML = `<div class="msg-role">system</div><div class="msg-body">${escapeHtml(text)}</div>`;
        messagesEl.appendChild(div);
    }

    function appendErrorMessage(text) {
        const div = document.createElement('div');
        div.className = 'msg error';
        div.innerHTML = `<div class="msg-role">error</div><div class="msg-body">${escapeHtml(text)}</div>`;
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
                <button class="restart-resume-btn" id="btn-resume-session">↩ Resume this context</button>`;
        }

        banner.innerHTML = `
            <div class="restart-title">⚠ Backend restarted — session reset</div>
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
            html += `<p>📄 Dataset found in instructions: <strong>[${escapeHtml(suggested.source)}] ${escapeHtml(suggested.id)}</strong></p>
            <div class="ds-btn-row">
                <button class="ds-btn ds-use-suggested">Use this dataset</button>
                <button class="ds-btn ds-search-other">Search for a different one</button>
                <button class="ds-btn ds-skip">Skip / use synthetic data</button>
            </div>`;
        } else {
            if (results.length > 0) {
                html += `<p>🔍 Found ${results.length} datasets. Pick one or enter manually:</p>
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
})();
