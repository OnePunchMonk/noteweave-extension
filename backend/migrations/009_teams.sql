-- Migration: Teams / Organizations
--
-- Introduces a first-class team concept on top of the existing per-user
-- `organization` text + `org_verified` boolean. A team is one organization
-- (e.g. acme.com). Multiple users belong to one team. One team = one billing
-- entity = one shared usage view for admins/super_admins.
--
-- Membership rules:
--   * One user belongs to AT MOST one team at a time (UNIQUE on user_id).
--   * Roles: super_admin (full control + payment), admin (kick members,
--     payment, invites), member (read-only on team, can use product).
--   * Auto-join is OFF by default: signups don't silently land in someone
--     else's team. Frontend detects domain-match and asks the user
--     whether to request to join, create their own, or stay solo.
--   * Org-verification (`org_verified=true`) is REQUIRED to create or
--     join a team. Prevents Gmail users from squatting company names.
--
-- Idempotent: safe to re-run.

CREATE TABLE IF NOT EXISTS teams (
    id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    name            TEXT NOT NULL,
    domain          TEXT NOT NULL UNIQUE,
    created_at      TIMESTAMPTZ DEFAULT now(),
    created_by      UUID REFERENCES users(id) ON DELETE SET NULL,
    plan            TEXT DEFAULT 'free' CHECK (plan IN ('free', 'pro', 'team', 'enterprise')),
    tokens_limit    INTEGER DEFAULT 5000000  -- team-wide cap (sum across members)
);

CREATE INDEX IF NOT EXISTS idx_teams_domain ON teams(domain);
CREATE INDEX IF NOT EXISTS idx_teams_created_by ON teams(created_by);


CREATE TABLE IF NOT EXISTS team_members (
    team_id         UUID NOT NULL REFERENCES teams(id) ON DELETE CASCADE,
    user_id         UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    role            TEXT NOT NULL CHECK (role IN ('super_admin','admin','member')),
    joined_at       TIMESTAMPTZ DEFAULT now(),
    invited_by      UUID REFERENCES users(id) ON DELETE SET NULL,
    PRIMARY KEY (team_id, user_id),
    -- One team per user. Drop this if multi-team is ever wanted.
    UNIQUE (user_id)
);

CREATE INDEX IF NOT EXISTS idx_team_members_team ON team_members(team_id);
CREATE INDEX IF NOT EXISTS idx_team_members_user ON team_members(user_id);


-- Pending invites. A magic-link token + email; expires in 7 days. Once
-- accepted, accepted_at is set and the token is single-use (lookup ignores
-- accepted rows).
CREATE TABLE IF NOT EXISTS team_invites (
    id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    team_id         UUID NOT NULL REFERENCES teams(id) ON DELETE CASCADE,
    email           TEXT NOT NULL,
    role            TEXT NOT NULL DEFAULT 'member' CHECK (role IN ('admin','member')),
    invited_by      UUID REFERENCES users(id) ON DELETE SET NULL,
    token           TEXT NOT NULL UNIQUE,
    created_at      TIMESTAMPTZ DEFAULT now(),
    expires_at      TIMESTAMPTZ NOT NULL,
    accepted_at     TIMESTAMPTZ
);

CREATE INDEX IF NOT EXISTS idx_team_invites_token ON team_invites(token) WHERE accepted_at IS NULL;
CREATE INDEX IF NOT EXISTS idx_team_invites_email ON team_invites(LOWER(email)) WHERE accepted_at IS NULL;
CREATE INDEX IF NOT EXISTS idx_team_invites_team ON team_invites(team_id);
