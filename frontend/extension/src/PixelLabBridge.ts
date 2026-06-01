/**
 * PixelLabBridge — translates Noteweave WS events into the message shapes
 * the vendored pixel-agents webview expects.
 *
 * Why this exists: the upstream webview was built around Claude Code's
 * transcript schema (Read / Write / Bash / Task tool names, numeric session
 * ids). Our backend speaks `agent_switch`, `tool_call`, `paper_progress`,
 * etc. The bridge is a pure translator — no I/O, just `translate(msg)` →
 * `BridgedEvent[]` (zero or more lab-webview messages).
 *
 * One Noteweave session = many agents in sequence (orchestrator → scoping →
 * exploration → ...). The bridge maps each agent NAME to a stable numeric
 * id so the lab can render them as separate characters.
 */

export type BridgedEvent = Record<string, unknown> & { type: string };

/** Stable numeric id per Noteweave agent name. The webview keys characters
 *  by number; we pin these so the same agent always gets the same seat. */
const AGENT_IDS: Record<string, number> = {
    lead: 1,
    search_sub: 2,
    analyze_sub: 3,
    writer_sub: 4,
    coding: 5,
    draft: 6,
    reviewer: 7,
    system: 8,
    // Legacy aliases kept so old transcripts don't break
    orchestrator: 1,
    scoping: 1,
    exploration: 1,
};

/** Display label for the character bubble / folderName field. */
const AGENT_LABELS: Record<string, string> = {
    lead: 'Noteweave',
    search_sub: 'Search',
    analyze_sub: 'Analyze',
    writer_sub: 'Writer',
    coding: 'Coding',
    draft: 'Draft',
    reviewer: 'Reviewer',
    system: 'System',
    // Legacy aliases
    orchestrator: 'Noteweave',
    scoping: 'Noteweave',
    exploration: 'Noteweave',
};

/** Map our tool-name vocabulary onto the upstream "Claude Code tool"
 *  vocabulary — the office animations key off these names. We pick the
 *  closest visual match (Read for "look at content", Write for "produce
 *  content", Bash for "run something", Glob/Grep for "search"). */
const TOOL_TO_CLAUDE_NAME: Record<string, string> = {
    // Read-flavored
    read_file:           'Read',
    read_doc:            'Read',
    read_url:            'WebFetch',
    read_memory:         'Read',
    download_and_read:   'WebFetch',
    deep_analysis:       'Read',
    deep_analysis_batch: 'Read',
    // Search-flavored
    search_papers:       'WebSearch',
    web_search:          'WebSearch',
    search_datasets:     'WebSearch',
    list_files:          'Glob',
    grep_file:           'Grep',
    // Write-flavored
    write_file:          'Write',
    write_file_binary:   'Write',
    write_memory:        'Write',
    write_section:       'Write',
    write_instructions:  'Write',
    finalize_scope:      'Write',
    finalize_brief:      'Write',
    plan:                'Write',
    plan_update:         'Write',
    // Run-flavored
    bash:                'Bash',
    run_code:            'Bash',
    // Routing / control flow
    route_to_agent:      'Task',
    run_continuation:    'Task',
    chat:                'AskUserQuestion',
    ask_user:            'AskUserQuestion',
    finish:              'Read', // benign idle-ish animation
};

/** Human-readable status string shown in the speech-bubble-style overlay.
 *  Mirrors the format pixel-agents' default formatter uses. */
function formatStatus(toolName: string, args: unknown): string {
    const a = (args ?? {}) as Record<string, unknown>;
    const short = (s: unknown, max: number) => {
        if (typeof s !== 'string') { return ''; }
        return s.length > max ? `${s.slice(0, max - 1)}…` : s;
    };
    switch (toolName) {
        case 'search_papers':       return `Searching: ${short(a.query, 60)}`;
        case 'download_and_read':   return `Reading: ${short(a.title || a.arxiv_id || a.url || a.doi, 60)}`;
        case 'deep_analysis':       return `Analyzing: ${short(a.title, 60)}`;
        case 'deep_analysis_batch': {
            const titles = Array.isArray(a.titles) ? a.titles as unknown[] : [];
            return `Analyzing ${titles.length} papers in parallel`;
        }
        case 'read_url':            return `Fetching: ${short(a.url, 60)}`;
        case 'read_file':
        case 'read_doc':            return `Reading ${short(a.path, 50)}`;
        case 'read_memory':         return 'Reading memory';
        case 'write_file':
        case 'write_file_binary':   return `Writing ${short(a.path, 50)}`;
        case 'write_memory':        return 'Updating memory';
        case 'write_instructions':  return 'Writing instructions.md';
        case 'write_section':       return `Drafting ${short(a.section, 50)}`;
        case 'finalize_scope':      return `Finalizing scope (pill=${short(a.pill, 30)})`;
        case 'finalize_brief':      return 'Finalizing research brief';
        case 'list_files':          return `Listing ${short(a.path, 50)}`;
        case 'grep_file':           return `Searching ${short(a.path, 40)}`;
        case 'bash':                return `Running: ${short(a.command, 60)}`;
        case 'route_to_agent':      return `Routing to ${short(a.agent, 30)}`;
        case 'run_continuation':    return 'Continuing prior turn';
        case 'plan':                return 'Planning';
        case 'plan_update':         return 'Updating plan';
        case 'ask_user':            return short(a.question, 80) || 'Asking the user';
        case 'chat':                return short(a.message, 80) || 'Replying';
        case 'web_search':          return `Web search: ${short(a.query, 60)}`;
        case 'search_datasets':     return `Searching datasets: ${short(a.query, 50)}`;
        case 'finish':              return 'Done';
        default:                    return toolName;
    }
}

export class PixelLabBridge {
    /** Agents we've already announced via agentCreated. */
    private readonly seenAgents = new Set<number>();

    /** Map our tool_call.tool to a synthetic toolId so done can match it.
     *  Keyed as `${agentId}:${tool}:${counter}` — the counter is needed
     *  because the same tool can be called many times in one turn. */
    private readonly openTools = new Map<string, string>();
    private toolSeq = 0;

    /** Reset on a new pipeline run / session switch. */
    reset(): BridgedEvent[] {
        const closed: BridgedEvent[] = [];
        for (const id of this.seenAgents) {
            closed.push({ type: 'agentClosed', id });
        }
        this.seenAgents.clear();
        this.openTools.clear();
        this.toolSeq = 0;
        return closed;
    }

    /** Get the numeric id for an agent name, allocating one if unfamiliar. */
    private idFor(agentName: string): number {
        const known = AGENT_IDS[agentName];
        if (known !== undefined) { return known; }
        // Unknown agent name (extension or future addition) — hash to a stable
        // numeric id outside the reserved 1-7 range.
        let hash = 0;
        for (let i = 0; i < agentName.length; i++) {
            hash = ((hash << 5) - hash + agentName.charCodeAt(i)) | 0;
        }
        return 100 + (Math.abs(hash) % 9000);
    }

    /** Ensure the lab knows about this agent character. */
    private ensureCreated(agentName: string): BridgedEvent[] {
        const id = this.idFor(agentName);
        if (this.seenAgents.has(id)) { return []; }
        this.seenAgents.add(id);
        return [{
            type: 'agentCreated',
            id,
            folderName: AGENT_LABELS[agentName] || agentName,
        }];
    }

    /** Assign a synthetic toolId for an in-flight tool call so we can
     *  match the eventual tool_result back to it. */
    private allocateToolId(agentId: number, tool: string): string {
        const toolId = `nw:${agentId}:${tool}:${++this.toolSeq}`;
        this.openTools.set(`${agentId}:${tool}`, toolId);
        return toolId;
    }

    /** Pop the most recent toolId for (agentId, tool). Returns undefined if
     *  no matching open call (shouldn't happen but we don't want to crash). */
    private claimToolId(agentId: number, tool: string): string | undefined {
        const key = `${agentId}:${tool}`;
        const toolId = this.openTools.get(key);
        if (toolId) { this.openTools.delete(key); }
        return toolId;
    }

    /**
     * Translate one Noteweave WS message into zero or more lab-webview
     * messages. Idempotent for unknown / unsupported types — returns [].
     */
    translate(msg: Record<string, unknown>): BridgedEvent[] {
        const type = msg.type as string | undefined;
        if (!type) { return []; }

        const agent = (msg.agent as string | undefined) || 'system';
        const out: BridgedEvent[] = [];

        switch (type) {
            case 'agent_switch': {
                const id = this.idFor(agent);
                out.push(...this.ensureCreated(agent));
                out.push({ type: 'agentSelected', id });
                out.push({ type: 'agentStatus', id, status: 'active' });
                return out;
            }

            case 'tool_call': {
                const tool = (msg.tool as string) || 'unknown';
                let argsRaw = msg.args as unknown;
                if (typeof argsRaw === 'string') {
                    try { argsRaw = JSON.parse(argsRaw); } catch { /* leave raw */ }
                }
                const id = this.idFor(agent);
                out.push(...this.ensureCreated(agent));
                const toolId = this.allocateToolId(id, tool);
                const toolName = TOOL_TO_CLAUDE_NAME[tool] || 'Read';
                out.push({
                    type: 'agentToolStart',
                    id,
                    toolId,
                    toolName,
                    status: formatStatus(tool, argsRaw),
                });
                return out;
            }

            case 'tool_result':
            case 'observation': {
                const tool = (msg.tool as string) || 'unknown';
                const id = this.idFor(agent);
                const toolId = this.claimToolId(id, tool);
                if (toolId) {
                    out.push({ type: 'agentToolDone', id, toolId });
                }
                return out;
            }

            case 'paper_progress': {
                // Treat the per-paper analysis as a virtual tool: the bar in our
                // chat tray is the source-of-truth visual; here we mirror it as
                // a Read animation on whichever agent ran deep_analysis (always
                // exploration). Phase=start opens, phase=done closes.
                const slug = (msg.slug as string) || '';
                const title = (msg.title as string) || slug;
                const phase = (msg.phase as string) || '';
                if (!slug) { return []; }
                const id = this.idFor('exploration');
                out.push(...this.ensureCreated('exploration'));
                const synthTool = `paper:${slug}`;
                if (phase === 'start') {
                    const toolId = this.allocateToolId(id, synthTool);
                    out.push({
                        type: 'agentToolStart',
                        id,
                        toolId,
                        toolName: 'Read',
                        status: `Analyzing: ${title.length > 60 ? title.slice(0, 59) + '…' : title}`,
                    });
                } else if (phase === 'done' || phase === 'error') {
                    const toolId = this.claimToolId(id, synthTool);
                    if (toolId) {
                        out.push({ type: 'agentToolDone', id, toolId });
                    }
                }
                return out;
            }

            case 'permission_request': {
                const id = this.idFor(agent);
                out.push(...this.ensureCreated(agent));
                out.push({ type: 'agentToolPermission', id });
                return out;
            }

            case 'permission_decision': {
                const id = this.idFor(agent);
                out.push({ type: 'agentToolPermissionClear', id });
                return out;
            }

            case 'done': {
                // Pipeline finished — clear all in-flight tools and drop status.
                for (const id of this.seenAgents) {
                    out.push({ type: 'agentToolsClear', id });
                    out.push({ type: 'agentStatus', id, status: 'active' });
                }
                this.openTools.clear();
                return out;
            }

            case 'error': {
                for (const id of this.seenAgents) {
                    out.push({ type: 'agentStatus', id, status: 'error' });
                }
                return out;
            }

            // Types we deliberately don't surface in the lab — chat-only or
            // out-of-band UI signals.
            case 'stream':
            case 'thought':
            case 'paper_progress_summary':
            case 'context_usage':
            case 'session_snapshot':
            case 'workspace_path':
            case 'ws_status':
            case 'auth_expired':
            case 'chat_done':
            case 'user_message':
            case 'restore_start':
            case 'restore_end':
            case 'quota_exceeded':
                return [];

            default:
                return [];
        }
    }
}
