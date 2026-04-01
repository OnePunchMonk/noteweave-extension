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

    // Keys panel elements
    const btnKeys       = document.getElementById('btn-keys');
    const keysPanel     = document.getElementById('keys-panel');
    const byokFields    = document.getElementById('byok-fields');
    const btnSaveKeys   = document.getElementById('btn-save-keys');
    const keyAnthropic  = document.getElementById('key-anthropic');
    const keyOpenAI     = document.getElementById('key-openai');
    const keyS2         = document.getElementById('key-s2');
    const modeRadios    = document.querySelectorAll('input[name="keys-mode"]');

    let currentStreamMsg = null;   // the message div currently being streamed into

    // ── Keys panel ────────────────────────────────────────────────────────────
    btnKeys.addEventListener('click', () => {
        keysPanel.classList.toggle('hidden');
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

    // ── Tell the extension host we're ready ───────────────────────────────────
    vscode.postMessage({ type: 'ready' });

    // ── Send button / Enter key ───────────────────────────────────────────────
    function sendMessage() {
        const text = inputEl.value.trim();
        if (!text) { return; }
        appendUserMessage(text);
        vscode.postMessage({ type: 'userMessage', text });
        inputEl.value = '';
        sendBtn.disabled = true;
    }

    sendBtn.addEventListener('click', sendMessage);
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
                // Restore saved key settings into the panel (values masked as •••)
                if (!msg.use_platform_keys) {
                    document.querySelector('input[name="keys-mode"][value="own"]').checked = true;
                    byokFields.classList.remove('hidden');
                    // Show placeholder dots so user knows a key is stored; don't expose the value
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
                appendAgentSwitch(msg.agent, msg.description);
                break;

            case 'stream':
                appendStream(msg.agent, msg.text);
                break;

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

            case 'waiting_input':
                finalizeStream();
                sendBtn.disabled = false;
                inputEl.focus();
                appendSystemMessage('Your turn — please reply above.');
                break;

            case 'done':
                finalizeStream();
                sendBtn.disabled = false;
                appendSystemMessage(`✓ ${msg.message}`);
                break;

            case 'error':
                finalizeStream();
                sendBtn.disabled = false;
                appendErrorMessage(msg.message);
                break;
        }
    });

    // ── DOM helpers ───────────────────────────────────────────────────────────

    function setAgent(agent) {
        agentBadge.textContent = `● ${agent}`;
        agentBadge.className = agent;
    }

    function appendUserMessage(text) {
        finalizeStream();
        const div = document.createElement('div');
        div.className = 'msg user';
        div.innerHTML = `<div class="msg-role">you</div><div class="msg-body">${escapeHtml(text)}</div>`;
        messagesEl.appendChild(div);
        scrollBottom();
    }

    function appendAgentSwitch(agent, description) {
        const div = document.createElement('div');
        div.className = 'agent-switch';
        div.textContent = `${agent}  —  ${description}`;
        messagesEl.appendChild(div);
        scrollBottom();
    }

    function appendStream(agent, text) {
        if (!currentStreamMsg || currentStreamMsg.dataset.agent !== agent) {
            finalizeStream();
            currentStreamMsg = document.createElement('div');
            currentStreamMsg.className = 'msg agent';
            currentStreamMsg.dataset.agent = agent;
            currentStreamMsg.innerHTML = `<div class="msg-role">${escapeHtml(agent)}</div><div class="msg-body streaming"></div>`;
            messagesEl.appendChild(currentStreamMsg);
        }
        const body = currentStreamMsg.querySelector('.msg-body');
        body.textContent += text;
        scrollBottom();
    }

    function finalizeStream() {
        if (currentStreamMsg) {
            const body = currentStreamMsg.querySelector('.msg-body');
            if (body) { body.classList.remove('streaming'); }
            currentStreamMsg = null;
        }
    }

    function appendAgentMessage(agent, text) {
        const div = document.createElement('div');
        div.className = 'msg agent';
        div.innerHTML = `<div class="msg-role">${escapeHtml(agent)}</div><div class="msg-body">${escapeHtml(text)}</div>`;
        messagesEl.appendChild(div);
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
        messagesEl.appendChild(div);
        scrollBottom();
    }

    function appendSystemMessage(text) {
        const div = document.createElement('div');
        div.className = 'msg agent';
        div.innerHTML = `<div class="msg-role">system</div><div class="msg-body">${escapeHtml(text)}</div>`;
        messagesEl.appendChild(div);
        scrollBottom();
    }

    function appendErrorMessage(text) {
        const div = document.createElement('div');
        div.className = 'msg agent';
        div.innerHTML = `<div class="msg-role" style="color:var(--vscode-errorForeground)">error</div><div class="msg-body" style="border-color:var(--vscode-inputValidation-errorBorder)">${escapeHtml(text)}</div>`;
        messagesEl.appendChild(div);
        scrollBottom();
    }

    function scrollBottom() {
        messagesEl.scrollTop = messagesEl.scrollHeight;
    }

    // ── Dataset picker ────────────────────────────────────────────────────────

    function renderDatasetPicker(msg) {
        const results  = msg.results  || [];
        const suggested = msg.suggested || null;  // {source, id} from instructions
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
                <input class="ds-manual-id"     placeholder="owner/dataset-name" />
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

        // ── Wire up interactions ──────────────────────────────────────────────

        // Use suggested (from instructions)
        const useSuggestedBtn = wrap.querySelector('.ds-use-suggested');
        if (useSuggestedBtn) {
            useSuggestedBtn.addEventListener('click', () => {
                disablePicker(wrap);
                appendSystemMessage(`Dataset: [${suggested.source}] ${suggested.id}`);
                vscode.postMessage({ type: 'dataset_choice', choice: 'suggested' });
            });
        }

        // Search for a different one — re-enable the manual row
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

        // Click a row from search results
        wrap.querySelectorAll('.ds-row').forEach(row => {
            row.addEventListener('click', () => {
                const idx = row.dataset.idx;
                disablePicker(wrap);
                const d = results[parseInt(idx) - 1];
                appendSystemMessage(`Dataset: [${d.source}] ${d.id}`);
                vscode.postMessage({ type: 'dataset_choice', choice: idx, results });
            });
        });

        // Manual entry + skip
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
