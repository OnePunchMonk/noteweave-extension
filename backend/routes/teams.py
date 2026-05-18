"""
routes/teams.py — Team / organization management.

Surface area:

  GET    /teams/me                        — current user's team + members + my role
  GET    /teams/check-domain?email=...    — does a team exist for this email's domain? (unauth)
  POST   /teams/create                    — create a new team (user becomes super_admin)
  POST   /teams/invite                    — send an invite email (admin+ only)
  GET    /teams/invite-info?token=...     — preview invite details (unauth, used by accept page)
  POST   /teams/accept-invite             — finalize invite (auth required — recipient must be signed in)
  DELETE /teams/members/{user_id}         — remove member (admin: members only; super_admin: members + admins)
  POST   /teams/members/{user_id}/role    — change role (super_admin only)
  GET    /teams/usage?member_id=...       — per-member usage (admin+: any; member: own only)

Role rules (enforced server-side, not just in UI):
  super_admin: full control + delete members + delete admins + promote/demote anyone + pay
  admin      : invite + delete MEMBERS only + pay (cannot touch other admins or super_admins)
  member     : read team list, see own usage, cannot manage

Auth required on every route except check-domain (signup-time domain probe)
and invite-info (read-only invite preview).
"""
from __future__ import annotations

import logging
import secrets
import uuid
from datetime import datetime, timedelta, timezone
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, EmailStr

from core.database import get_pool
from routes._deps import require_auth

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/teams", tags=["teams"])


# ── Constants ────────────────────────────────────────────────────────────────

_INVITE_TTL_DAYS = 7
_VALID_ROLES = ("super_admin", "admin", "member")
_INVITABLE_ROLES = ("admin", "member")  # can't invite directly as super_admin

# Plan-based gating (replaces the old org_verified gate, 2026-05-18).
# Teams are available on Pro / Premium / Enterprise. Free + trial users
# get a 402 with upsell copy. Legacy plans (ultra_platinum/unlimited/
# team) and admin_override accounts are always allowed.
_PAID_TEAM_PLANS = {"pro", "premium", "enterprise",
                    "ultra_platinum", "unlimited", "team"}
_TEAM_SEAT_CAPS: dict[str, int] = {
    "pro": 5,
    "premium": 10,
    "enterprise": 100,
    # Legacy plans: effectively unlimited seats.
    "ultra_platinum": 100,
    "unlimited": 100,
    "team": 100,
}


def _plan_allows_teams(plan: str | None, admin_override: bool) -> bool:
    if admin_override:
        return True
    return (plan or "").lower() in _PAID_TEAM_PLANS


def _seat_cap_for_plan(plan: str | None) -> int:
    return _TEAM_SEAT_CAPS.get((plan or "").lower(), 5)


# ── Helpers ──────────────────────────────────────────────────────────────────

def _domain_of(email: str) -> str:
    """lowercase domain part, or '' if not a valid email shape."""
    if not email or "@" not in email:
        return ""
    return email.rsplit("@", 1)[1].strip().lower()


def _is_free_or_disposable(domain: str) -> bool:
    """True if the domain is a free-mail provider or known disposable host.
    Team creation is blocked for these to stop Gmail squatting."""
    try:
        from core.disposable_emails import is_free_mail_domain, is_disposable_email
    except Exception:
        return False
    fake = f"a@{domain}"
    return bool(is_free_mail_domain(domain) or is_disposable_email(fake))


async def _get_membership(user_id: str) -> Optional[dict]:
    """Return {team_id, role, team_name, team_domain} for the user, or None
    if they're not in a team."""
    pool = await get_pool()
    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            """
            SELECT tm.team_id, tm.role, t.name AS team_name, t.domain AS team_domain
            FROM team_members tm
            JOIN teams t ON t.id = tm.team_id
            WHERE tm.user_id = $1
            """,
            uuid.UUID(user_id),
        )
        return dict(row) if row else None


async def _require_membership(user_id: str) -> dict:
    """Same as _get_membership but raises 404 if not in a team."""
    m = await _get_membership(user_id)
    if not m:
        raise HTTPException(status_code=404, detail="You're not in a team")
    return m


async def _require_role(user_id: str, *, min_role: str) -> dict:
    """Raise 403 if the user's role isn't at least min_role. Returns the
    membership dict."""
    m = await _require_membership(user_id)
    rank = {"member": 0, "admin": 1, "super_admin": 2}
    if rank.get(m["role"], -1) < rank[min_role]:
        raise HTTPException(
            status_code=403,
            detail=f"Requires {min_role.replace('_', ' ')} role",
        )
    return m


# ── Schemas ──────────────────────────────────────────────────────────────────

class CreateTeamRequest(BaseModel):
    name: str  # team display name
    # Domain is derived from the creator's verified org email; not user-provided.


class InviteRequest(BaseModel):
    email: EmailStr
    role: str = "member"  # "admin" or "member"


class RoleChangeRequest(BaseModel):
    role: str  # "super_admin", "admin", or "member"


class AcceptInviteRequest(BaseModel):
    token: str


# ── GET /teams/me ────────────────────────────────────────────────────────────

@router.get("/me")
async def get_my_team(user: dict = Depends(require_auth)) -> dict:
    """Return the current user's team (if any) + the full member list.

    Members can see all other members + their roles (transparency).
    """
    m = await _get_membership(user["user_id"])
    if not m:
        return {"team": None, "members": [], "my_role": None}

    pool = await get_pool()
    async with pool.acquire() as conn:
        members = await conn.fetch(
            """
            SELECT tm.user_id, tm.role, tm.joined_at, u.email, u.name, u.avatar_url,
                   COALESCE((SELECT SUM(input_tokens + output_tokens)::int FROM token_usage tu WHERE tu.user_id = tm.user_id), 0) AS tokens_used
            FROM team_members tm
            JOIN users u ON u.id = tm.user_id
            WHERE tm.team_id = $1
            ORDER BY
              CASE tm.role WHEN 'super_admin' THEN 0 WHEN 'admin' THEN 1 ELSE 2 END,
              tm.joined_at ASC
            """,
            m["team_id"],
        )
        team_row = await conn.fetchrow(
            "SELECT id, name, domain, plan, tokens_limit, created_at FROM teams WHERE id = $1",
            m["team_id"],
        )
        invites = await conn.fetch(
            """
            SELECT email, role, invited_by, created_at, expires_at
            FROM team_invites
            WHERE team_id = $1 AND accepted_at IS NULL AND expires_at > now()
            ORDER BY created_at DESC
            """,
            m["team_id"],
        )

    return {
        "team": {
            "id": str(team_row["id"]),
            "name": team_row["name"],
            "domain": team_row["domain"],
            "plan": team_row["plan"],
            "tokens_limit": team_row["tokens_limit"],
            "created_at": team_row["created_at"].isoformat() if team_row["created_at"] else None,
        },
        "my_role": m["role"],
        "members": [
            {
                "user_id": str(r["user_id"]),
                "email": r["email"],
                "name": r["name"],
                "avatar_url": r["avatar_url"],
                "role": r["role"],
                "joined_at": r["joined_at"].isoformat() if r["joined_at"] else None,
                "tokens_used": r["tokens_used"],
            }
            for r in members
        ],
        "pending_invites": [
            {
                "email": r["email"],
                "role": r["role"],
                "expires_at": r["expires_at"].isoformat() if r["expires_at"] else None,
            }
            for r in invites
        ],
    }


# ── GET /teams/check-domain ──────────────────────────────────────────────────

@router.get("/check-domain")
async def check_domain(email: str = Query(..., min_length=3)) -> dict:
    """Public probe used during signup. 'Does a team exist for this email's
    domain?' Returns minimal info — name + domain — so the frontend can show
    a 'join existing team or stay solo?' prompt.

    Unauthenticated on purpose: called before the user's account exists.
    """
    domain = _domain_of(email)
    if not domain or _is_free_or_disposable(domain):
        return {"team_exists": False, "domain": domain}

    pool = await get_pool()
    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            "SELECT id, name, domain FROM teams WHERE domain = $1", domain,
        )
    if not row:
        return {"team_exists": False, "domain": domain}
    return {
        "team_exists": True,
        "domain": domain,
        "team_name": row["name"],
        # Don't expose team_id or member count to unauth callers.
    }


# ── POST /teams/create ───────────────────────────────────────────────────────

@router.post("/create")
async def create_team(
    body: CreateTeamRequest,
    user: dict = Depends(require_auth),
) -> dict:
    """Create a new team. Caller becomes super_admin.

    Gates (new policy, 2026-05-18):
      * Caller must NOT already be in a team (one team per user).
      * Caller's plan must be Pro / Premium / Enterprise (or admin_override).
        Free users get a 402 with upsell copy.
      * No existing team with that domain (UNIQUE on teams.domain).
    Org-verification and free-mail gates removed — anyone on a paid plan
    can create a team regardless of email domain.
    """
    existing = await _get_membership(user["user_id"])
    if existing:
        raise HTTPException(status_code=400, detail="You're already in a team")

    email = (user.get("email") or "").strip().lower()
    domain = _domain_of(email)
    if not domain:
        raise HTTPException(status_code=400, detail="Account email is missing")

    # Plan gate — teams are a paid feature.
    pool = await get_pool()
    async with pool.acquire() as conn:
        urow = await conn.fetchrow(
            "SELECT plan, admin_override FROM users WHERE id = $1",
            uuid.UUID(user["user_id"]),
        )
    if not urow:
        raise HTTPException(status_code=404, detail="User not found")
    if not _plan_allows_teams(urow["plan"], urow["admin_override"]):
        raise HTTPException(
            status_code=402,
            detail="Teams are available on Pro and Premium. Upgrade to create a workspace.",
        )

    team_name = (body.name or "").strip()
    if not team_name:
        raise HTTPException(status_code=400, detail="Team name is required")
    if len(team_name) > 120:
        team_name = team_name[:120]

    # Insert team + first member in one transaction.
    async with pool.acquire() as conn:
        async with conn.transaction():
            try:
                team_row = await conn.fetchrow(
                    """
                    INSERT INTO teams (name, domain, created_by, plan, tokens_limit)
                    VALUES ($1, $2, $3, 'free', 5000000)
                    RETURNING id, name, domain
                    """,
                    team_name, domain, uuid.UUID(user["user_id"]),
                )
            except Exception as e:
                if "duplicate key" in str(e).lower() or "unique constraint" in str(e).lower():
                    raise HTTPException(
                        status_code=409,
                        detail=f"A team for {domain} already exists. Ask its super admin to invite you.",
                    )
                raise

            await conn.execute(
                """
                INSERT INTO team_members (team_id, user_id, role)
                VALUES ($1, $2, 'super_admin')
                """,
                team_row["id"], uuid.UUID(user["user_id"]),
            )

    logger.info("teams.created team_id=%s domain=%s by=%s", team_row["id"], domain, user["user_id"])
    return {
        "team": {
            "id": str(team_row["id"]),
            "name": team_row["name"],
            "domain": team_row["domain"],
        },
        "my_role": "super_admin",
    }


# ── POST /teams/invite ───────────────────────────────────────────────────────

@router.post("/invite")
async def invite_member(
    body: InviteRequest,
    user: dict = Depends(require_auth),
) -> dict:
    """Send a magic-link invite email. Admin or super_admin only.

    The invitee receives an email with a one-time magic link that lands on
    /accept-invite in the webapp; the frontend then POSTs to
    /teams/accept-invite (auth-required, so they must sign in first).
    """
    m = await _require_role(user["user_id"], min_role="admin")
    invite_role = (body.role or "member").lower()
    if invite_role not in _INVITABLE_ROLES:
        raise HTTPException(
            status_code=400,
            detail=f"Role must be one of {_INVITABLE_ROLES}",
        )
    if invite_role == "admin" and m["role"] != "super_admin":
        raise HTTPException(
            status_code=403,
            detail="Only super admins can invite admins",
        )

    invitee_email = body.email.strip().lower()
    # Domain-match gate removed (2026-05-18): anyone can invite anyone.

    # Seat-cap gate: count current members + pending invites against the
    # inviter's plan's seat cap.
    pool = await get_pool()
    async with pool.acquire() as conn:
        urow = await conn.fetchrow(
            "SELECT plan, admin_override FROM users WHERE id = $1",
            uuid.UUID(user["user_id"]),
        )
        if not urow:
            raise HTTPException(status_code=404, detail="User not found")
        if not _plan_allows_teams(urow["plan"], urow["admin_override"]):
            raise HTTPException(
                status_code=402,
                detail="Inviting requires Pro or Premium. Upgrade to add teammates.",
            )
        cap = _seat_cap_for_plan(urow["plan"]) if not urow["admin_override"] else 100
        used = await conn.fetchval(
            """SELECT (SELECT COUNT(*) FROM team_members WHERE team_id = $1)
                    + (SELECT COUNT(*) FROM team_invites
                        WHERE team_id = $1
                          AND accepted_at IS NULL AND expires_at > now())""",
            m["team_id"],
        )
        if (used or 0) >= cap:
            raise HTTPException(
                status_code=402,
                detail=f"Seat cap reached ({cap}). Upgrade plan or remove a member to invite more.",
            )

        existing_member = await conn.fetchrow(
            """
            SELECT tm.team_id, t.name AS team_name
            FROM team_members tm
            JOIN users u ON u.id = tm.user_id
            JOIN teams t ON t.id = tm.team_id
            WHERE LOWER(u.email) = $1
            """,
            invitee_email,
        )
        if existing_member:
            if str(existing_member["team_id"]) == str(m["team_id"]):
                raise HTTPException(status_code=400, detail="Already in this team")
            raise HTTPException(
                status_code=400,
                detail=f"Already in another team ({existing_member['team_name']})",
            )

        # Reject if there's already a pending invite for this email+team.
        pending = await conn.fetchrow(
            """
            SELECT id FROM team_invites
            WHERE team_id = $1 AND LOWER(email) = $2
              AND accepted_at IS NULL AND expires_at > now()
            """,
            m["team_id"], invitee_email,
        )
        if pending:
            raise HTTPException(
                status_code=400,
                detail="A pending invite already exists for this email",
            )

        token = secrets.token_urlsafe(32)
        expires_at = datetime.now(timezone.utc) + timedelta(days=_INVITE_TTL_DAYS)
        await conn.execute(
            """
            INSERT INTO team_invites (team_id, email, role, invited_by, token, expires_at)
            VALUES ($1, $2, $3, $4, $5, $6)
            """,
            m["team_id"], invitee_email, invite_role,
            uuid.UUID(user["user_id"]), token, expires_at,
        )

    # Send the email. Best-effort — if SMTP fails the invite ROW still exists
    # so the admin can resend or share the link manually.
    try:
        from core.auth import send_team_invite_email
        from core.config import get_settings
        # Mode-aware: --local → http://localhost:3000, --prod → https://apps.noteweave.io.
        # Both values live in backend/.env as WEBAPP_LOCAL_URL / WEBAPP_PROD_URL.
        webapp_base = get_settings().webapp_url
        accept_url = f"{webapp_base}/accept-invite?token={token}"
        inviter_email = (user.get("email") or "").strip()
        # Inviter name — fall back to email's local part if no name set.
        inviter_name = ""
        async with (await get_pool()).acquire() as conn:
            row = await conn.fetchrow("SELECT name FROM users WHERE id = $1", uuid.UUID(user["user_id"]))
            if row:
                inviter_name = (row["name"] or "").strip()
        if not inviter_name:
            inviter_name = inviter_email.split("@")[0] if inviter_email else "A teammate"

        await send_team_invite_email(
            to_email=invitee_email,
            team_name=m["team_name"],
            inviter_name=inviter_name,
            inviter_email=inviter_email,
            role=invite_role,
            accept_url=accept_url,
        )
    except Exception as e:
        logger.warning("teams.invite email send failed (invite stored): %s", e)

    logger.info(
        "teams.invited team_id=%s email=%s role=%s by=%s",
        m["team_id"], invitee_email, invite_role, user["user_id"],
    )
    return {"ok": True, "email": invitee_email, "role": invite_role, "expires_at": expires_at.isoformat()}


class ResendInviteRequest(BaseModel):
    email: str


@router.post("/invite/resend")
async def resend_invite(
    body: ResendInviteRequest,
    user: dict = Depends(require_auth),
) -> dict:
    """Re-email the existing pending invite for `email`. Admin or super_admin
    only. Keeps the same token + expiry — so the original link stays
    valid until it naturally expires. If the invite already expired or
    was accepted, returns 404 so the caller can create a fresh invite.
    """
    m = await _require_role(user["user_id"], min_role="admin")
    target = body.email.strip().lower()
    if not target:
        raise HTTPException(status_code=400, detail="email is required")

    pool = await get_pool()
    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            """SELECT token, role, expires_at
               FROM team_invites
               WHERE team_id = $1 AND LOWER(email) = $2
                 AND accepted_at IS NULL AND expires_at > now()
               ORDER BY created_at DESC
               LIMIT 1""",
            m["team_id"], target,
        )
    if not row:
        raise HTTPException(
            status_code=404,
            detail="No pending invite found for this email. Send a new invite instead.",
        )

    try:
        from core.auth import send_team_invite_email
        from core.config import get_settings
        webapp_base = get_settings().webapp_url
        accept_url = f"{webapp_base}/accept-invite?token={row['token']}"
        inviter_email = (user.get("email") or "").strip()
        inviter_name = ""
        async with (await get_pool()).acquire() as conn:
            urow = await conn.fetchrow(
                "SELECT name FROM users WHERE id = $1", uuid.UUID(user["user_id"]),
            )
            if urow:
                inviter_name = (urow["name"] or "").strip()
        if not inviter_name:
            inviter_name = inviter_email.split("@")[0] if inviter_email else "A teammate"

        await send_team_invite_email(
            to_email=target,
            team_name=m["team_name"],
            inviter_name=inviter_name,
            inviter_email=inviter_email,
            role=row["role"],
            accept_url=accept_url,
        )
    except Exception as e:
        logger.warning("teams.invite resend email failed: %s", e)
        raise HTTPException(status_code=502, detail=f"Email send failed: {e}")

    logger.info("teams.invite_resent team_id=%s email=%s by=%s",
                m["team_id"], target, user["user_id"])
    return {"ok": True, "email": target, "expires_at": row["expires_at"].isoformat()}


# ── GET /teams/invite-info ───────────────────────────────────────────────────

@router.get("/invite-info")
async def invite_info(token: str = Query(..., min_length=10)) -> dict:
    """Public lookup of invite details by token. Used by the /accept-invite
    page to show 'You've been invited to <team> as <role>' before the user
    signs in to accept.
    """
    pool = await get_pool()
    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            """
            SELECT i.email, i.role, i.expires_at, i.accepted_at,
                   t.name AS team_name, t.domain AS team_domain
            FROM team_invites i
            JOIN teams t ON t.id = i.team_id
            WHERE i.token = $1
            """,
            token,
        )
    if not row:
        raise HTTPException(status_code=404, detail="Invite not found")
    if row["accepted_at"] is not None:
        raise HTTPException(status_code=410, detail="Invite already used")
    if row["expires_at"] < datetime.now(timezone.utc):
        raise HTTPException(status_code=410, detail="Invite expired")
    return {
        "email": row["email"],
        "role": row["role"],
        "team_name": row["team_name"],
        "team_domain": row["team_domain"],
        "expires_at": row["expires_at"].isoformat(),
    }


# ── POST /teams/accept-invite ────────────────────────────────────────────────

@router.post("/accept-invite")
async def accept_invite(
    body: AcceptInviteRequest,
    user: dict = Depends(require_auth),
) -> dict:
    """Finalize an invite. The user must be signed in (so we know who's
    joining) AND their account email must match the invite email — prevents
    forwarded-link attacks where a colleague forwards their invite to someone
    else.

    On success: adds team_members row, marks invite accepted, returns the
    team payload (same shape as /teams/me).
    """
    token = body.token.strip()
    if not token:
        raise HTTPException(status_code=400, detail="Token required")

    existing = await _get_membership(user["user_id"])
    if existing:
        raise HTTPException(
            status_code=400,
            detail=f"Already in {existing['team_name']}. Leave that team first.",
        )

    pool = await get_pool()
    async with pool.acquire() as conn:
        async with conn.transaction():
            row = await conn.fetchrow(
                """
                SELECT id, team_id, email, role, expires_at, accepted_at
                FROM team_invites
                WHERE token = $1
                FOR UPDATE
                """,
                token,
            )
            if not row:
                raise HTTPException(status_code=404, detail="Invite not found")
            if row["accepted_at"] is not None:
                raise HTTPException(status_code=410, detail="Invite already used")
            if row["expires_at"] < datetime.now(timezone.utc):
                raise HTTPException(status_code=410, detail="Invite expired")

            user_email = (user.get("email") or "").strip().lower()
            if user_email != row["email"].strip().lower():
                raise HTTPException(
                    status_code=403,
                    detail=f"This invite is for {row['email']}, not your account ({user_email}).",
                )

            await conn.execute(
                """
                INSERT INTO team_members (team_id, user_id, role, invited_by)
                VALUES ($1, $2, $3, (SELECT invited_by FROM team_invites WHERE id = $4))
                """,
                row["team_id"], uuid.UUID(user["user_id"]), row["role"], row["id"],
            )
            await conn.execute(
                "UPDATE team_invites SET accepted_at = now() WHERE id = $1",
                row["id"],
            )

            team_row = await conn.fetchrow(
                "SELECT id, name, domain FROM teams WHERE id = $1", row["team_id"],
            )

    logger.info(
        "teams.invite_accepted team_id=%s user_id=%s role=%s",
        row["team_id"], user["user_id"], row["role"],
    )
    return {
        "team": {
            "id": str(team_row["id"]),
            "name": team_row["name"],
            "domain": team_row["domain"],
        },
        "my_role": row["role"],
    }


# ── DELETE /teams/members/{user_id} ──────────────────────────────────────────

@router.delete("/members/{target_user_id}")
async def remove_member(
    target_user_id: str,
    user: dict = Depends(require_auth),
) -> dict:
    """Remove a member from the team.

    Rules:
      * admin can remove members only (not other admins, not super_admins)
      * super_admin can remove members + admins, but NOT another super_admin
        (have to demote a super_admin first)
      * Nobody can remove themselves via this endpoint — there's a separate
        "leave team" flow not implemented yet.
    """
    m = await _require_role(user["user_id"], min_role="admin")
    if target_user_id == user["user_id"]:
        raise HTTPException(status_code=400, detail="Use 'leave team' to remove yourself")

    pool = await get_pool()
    async with pool.acquire() as conn:
        async with conn.transaction():
            target = await conn.fetchrow(
                """
                SELECT tm.role, u.email, u.name
                FROM team_members tm
                JOIN users u ON u.id = tm.user_id
                WHERE tm.team_id = $1 AND tm.user_id = $2
                """,
                m["team_id"], uuid.UUID(target_user_id),
            )
            if not target:
                raise HTTPException(status_code=404, detail="Member not in this team")

            target_role = target["role"]
            if target_role == "super_admin":
                raise HTTPException(
                    status_code=403,
                    detail="Demote the super admin to admin first, then remove.",
                )
            if target_role == "admin" and m["role"] != "super_admin":
                raise HTTPException(
                    status_code=403,
                    detail="Only super admins can remove admins",
                )

            await conn.execute(
                "DELETE FROM team_members WHERE team_id = $1 AND user_id = $2",
                m["team_id"], uuid.UUID(target_user_id),
            )

    # Email the removed user. Best-effort.
    try:
        from core.auth import send_member_removed_email
        await send_member_removed_email(
            to_email=target["email"],
            team_name=m["team_name"],
            removed_by=(user.get("email") or "an admin"),
        )
    except Exception as e:
        logger.warning("removal email failed: %s", e)

    logger.info(
        "teams.member_removed team_id=%s removed=%s by=%s",
        m["team_id"], target_user_id, user["user_id"],
    )
    return {"ok": True, "removed_user_id": target_user_id}


# ── POST /teams/members/{user_id}/role ───────────────────────────────────────

@router.post("/members/{target_user_id}/role")
async def change_role(
    target_user_id: str,
    body: RoleChangeRequest,
    user: dict = Depends(require_auth),
) -> dict:
    """Change a member's role. Super admin only.

    Promotion (member → admin → super_admin) and demotion both supported.
    A super_admin can demote themselves only if another super_admin exists
    (prevents accidentally orphaning the team's admin chain).
    """
    m = await _require_role(user["user_id"], min_role="super_admin")
    new_role = (body.role or "").lower()
    if new_role not in _VALID_ROLES:
        raise HTTPException(status_code=400, detail=f"Role must be one of {_VALID_ROLES}")

    pool = await get_pool()
    async with pool.acquire() as conn:
        async with conn.transaction():
            target = await conn.fetchrow(
                """
                SELECT tm.role AS cur_role, u.email
                FROM team_members tm
                JOIN users u ON u.id = tm.user_id
                WHERE tm.team_id = $1 AND tm.user_id = $2
                """,
                m["team_id"], uuid.UUID(target_user_id),
            )
            if not target:
                raise HTTPException(status_code=404, detail="Member not in this team")
            if target["cur_role"] == new_role:
                return {"ok": True, "no_change": True}

            # Self-demote guard.
            if target_user_id == user["user_id"] and target["cur_role"] == "super_admin" and new_role != "super_admin":
                # Count other super_admins.
                other_supers = await conn.fetchval(
                    """
                    SELECT COUNT(*) FROM team_members
                    WHERE team_id = $1 AND role = 'super_admin' AND user_id <> $2
                    """,
                    m["team_id"], uuid.UUID(user["user_id"]),
                )
                if not other_supers:
                    raise HTTPException(
                        status_code=400,
                        detail="Can't demote yourself — promote another super admin first.",
                    )

            await conn.execute(
                "UPDATE team_members SET role = $3 WHERE team_id = $1 AND user_id = $2",
                m["team_id"], uuid.UUID(target_user_id), new_role,
            )

    # Email the affected user. Best-effort.
    try:
        from core.auth import send_role_change_email
        await send_role_change_email(
            to_email=target["email"],
            team_name=m["team_name"],
            new_role=new_role,
            changed_by=(user.get("email") or "a super admin"),
        )
    except Exception as e:
        logger.warning("role-change email failed: %s", e)

    logger.info(
        "teams.role_changed team_id=%s target=%s new_role=%s by=%s",
        m["team_id"], target_user_id, new_role, user["user_id"],
    )
    return {"ok": True, "user_id": target_user_id, "new_role": new_role}


# ── GET /teams/usage ─────────────────────────────────────────────────────────

@router.get("/usage")
async def team_usage(
    member_id: Optional[str] = Query(None),
    user: dict = Depends(require_auth),
) -> dict:
    """Per-member token usage.

    Authorization:
      * admin / super_admin: can view ANY member of their team (including self)
      * member: can view OWN usage only (member_id=None or member_id=self)

    Returns the same shape as /me/usage but for the chosen member.
    """
    m = await _require_membership(user["user_id"])

    target_id = (member_id or user["user_id"]).strip()
    if target_id != user["user_id"] and m["role"] == "member":
        raise HTTPException(
            status_code=403,
            detail="Members can only view their own usage",
        )

    # Confirm target is in the same team (admin can't peek into another team).
    pool = await get_pool()
    async with pool.acquire() as conn:
        same_team = await conn.fetchval(
            "SELECT 1 FROM team_members WHERE team_id = $1 AND user_id = $2",
            m["team_id"], uuid.UUID(target_id),
        )
        if not same_team:
            raise HTTPException(status_code=404, detail="That user isn't in your team")

        # Reuse the same shape as /me/usage. Aggregate per-agent + per-model.
        target_info = await conn.fetchrow(
            "SELECT email, name, avatar_url, tokens_used, tokens_limit, plan FROM users WHERE id = $1",
            uuid.UUID(target_id),
        )
        breakdown = await conn.fetch(
            """
            SELECT agent, model,
                   SUM(input_tokens)::int AS input_tokens,
                   SUM(output_tokens)::int AS output_tokens,
                   COUNT(*)::int AS calls
            FROM token_usage
            WHERE user_id = $1
            GROUP BY agent, model
            ORDER BY (SUM(input_tokens + output_tokens)) DESC
            """,
            uuid.UUID(target_id),
        )
        last_30d = await conn.fetch(
            """
            SELECT date_trunc('day', created_at) AS day,
                   SUM(input_tokens + output_tokens)::int AS tokens
            FROM token_usage
            WHERE user_id = $1 AND created_at > now() - interval '30 days'
            GROUP BY 1 ORDER BY 1
            """,
            uuid.UUID(target_id),
        )

    return {
        "user": {
            "id": target_id,
            "email": target_info["email"] if target_info else "",
            "name": target_info["name"] if target_info else "",
            "avatar_url": target_info["avatar_url"] if target_info else "",
            "tokens_used": (target_info["tokens_used"] if target_info else 0) or 0,
            "tokens_limit": (target_info["tokens_limit"] if target_info else 0) or 0,
            "plan": target_info["plan"] if target_info else "free",
        },
        "breakdown": [
            {
                "agent": r["agent"],
                "model": r["model"],
                "input_tokens": r["input_tokens"],
                "output_tokens": r["output_tokens"],
                "calls": r["calls"],
            }
            for r in breakdown
        ],
        "last_30d": [
            {"day": r["day"].isoformat(), "tokens": r["tokens"]}
            for r in last_30d
        ],
    }
