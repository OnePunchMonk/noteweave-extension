-- Migration: tool_calls table
--
-- Until now, the usage breakdown only showed LLM token consumption.
-- Non-LLM work — embedding reranking, S2/arXiv searches, paper downloads,
-- deep-analysis critic runs — cost time and money but were invisible.
--
-- This table captures every agent tool invocation so users see the full
-- picture on their Usage page: LLM usage (from token_usage) + tool usage
-- (from tool_calls), both attributed per agent.
--
-- Idempotent: safe to re-run.

CREATE TABLE IF NOT EXISTS tool_calls (
  id BIGSERIAL PRIMARY KEY,
  user_id UUID REFERENCES users(id),
  session_id TEXT NOT NULL,
  agent TEXT NOT NULL,
  tool_name TEXT NOT NULL,
  duration_ms INT DEFAULT 0,
  status TEXT DEFAULT 'ok',         -- 'ok' | 'error'
  error TEXT,                        -- null on success
  created_at TIMESTAMPTZ DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_tool_calls_user ON tool_calls(user_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_tool_calls_session ON tool_calls(session_id);
CREATE INDEX IF NOT EXISTS idx_tool_calls_agent_tool ON tool_calls(agent, tool_name);
