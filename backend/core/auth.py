"""
core/auth.py — Custom authentication: Google OAuth + email/password + JWT sessions.

Replaces Clerk. Three auth flows:
  1. Google OAuth — user signs in with Google, backend exchanges code for profile
  2. Email/password — signup with email+password, verify via 6-digit code
  3. Extension tokens (nw_ext_*) — for VS Code extension + CLI (unchanged)

All authenticated requests use self-issued JWTs (HS256, 7-day expiry).
"""
from __future__ import annotations

import hashlib
import logging
import secrets
import smtplib
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage

import jwt as pyjwt
import httpx

from core.config import get_settings

logger = logging.getLogger(__name__)

JWT_ALGORITHM = "HS256"
JWT_EXPIRY_DAYS = 7


class AuthError(Exception):
    pass


# ── JWT helpers ──────────────────────────────────────────────────────────────

def create_jwt(user_id: str, email: str, plan: str = "free") -> str:
    """Issue a self-signed JWT for a verified user. Includes a `jti` so the
    token can be individually revoked (logout) and an `iat` so a per-user
    revoke-all (account deletion) can invalidate every outstanding token."""
    s = get_settings()
    now = datetime.now(timezone.utc)
    payload = {
        "sub": user_id,
        "email": email,
        "plan": plan,
        "jti": secrets.token_urlsafe(16),
        "iat": now,
        "exp": now + timedelta(days=JWT_EXPIRY_DAYS),
    }
    return pyjwt.encode(payload, s.jwt_secret, algorithm=JWT_ALGORITHM)


# Redis key shapes — kept here to avoid circular-imports between auth/database/session_store.
def _revoked_jti_key(jti: str) -> str:
    return f"jwt:revoked:jti:{jti}"


def _user_revoke_floor_key(user_id: str) -> str:
    return f"jwt:revoke_floor:user:{user_id}"


def _user_ext_revoke_floor_key(user_id: str) -> str:
    """Mirror of the JWT floor for ext_tokens. Any ext_token with a
    last_used_at / created_at < this floor is rejected even if its DB row
    still exists, so a token issued before account-deletion can't be
    resurrected by reinserting the row or by a stale cache."""
    return f"ext:revoke_floor:user:{user_id}"


def user_kill_channel(user_id: str) -> str:
    """Pubsub channel used to force-disconnect every live WS owned by a user.
    Subscribed by routes/websocket.py; published by account-deletion paths."""
    return f"user:{user_id}:kill"


def decode_jwt(token: str) -> dict:
    """Decode and verify a self-issued JWT (signature + expiry + shape only).
    Revocation is checked separately in `verify_token` because it needs Redis.
    Returns {user_id, email, plan, jti, iat}."""
    s = get_settings()
    try:
        payload = pyjwt.decode(token, s.jwt_secret, algorithms=[JWT_ALGORITHM])
        # Validate required fields exist (our JWTs always have sub + email)
        if "sub" not in payload or "email" not in payload:
            # Log the payload keys to help diagnose what token was sent
            logger.warning("JWT missing required fields. Keys present: %s", list(payload.keys()))
            raise AuthError("Invalid token format: not a Noteweave JWT")
        return {
            "user_id": payload["sub"],
            "email": payload["email"],
            "plan": payload.get("plan", "free"),
            "jti": payload.get("jti", ""),
            "iat": int(payload.get("iat", 0)),
        }
    except pyjwt.ExpiredSignatureError:
        raise AuthError("Token expired")
    except pyjwt.InvalidTokenError as e:
        raise AuthError(f"Invalid token: {e}")


async def revoke_jti(jti: str, ttl_seconds: int = JWT_EXPIRY_DAYS * 86400) -> None:
    """Mark a single JWT as revoked. Set TTL >= remaining token lifetime so
    the entry self-cleans once the token would have expired anyway."""
    if not jti:
        return
    from core.redis_client import get_redis
    r = await get_redis()
    await r.set(_revoked_jti_key(jti), "1", ex=ttl_seconds)


async def revoke_all_user_tokens(user_id: str) -> None:
    """Revoke every JWT *and* ext_token issued to this user before "now"
    (used on account deletion). Implemented as a per-user issued-at floor:
    tokens with iat/created_at < floor are rejected."""
    if not user_id:
        return
    from core.redis_client import get_redis
    r = await get_redis()
    now_ts = int(datetime.now(timezone.utc).timestamp())
    # Keep both floors for the JWT lifetime — after that any pre-floor token
    # has expired naturally and the floor is no longer needed. The ext-token
    # floor reuses the same TTL: ext_tokens have a 90-day expires_at, well
    # under JWT_EXPIRY_DAYS, so the floor outlives every issued ext token.
    ttl = JWT_EXPIRY_DAYS * 86400
    await r.set(_user_revoke_floor_key(user_id), str(now_ts), ex=ttl)
    await r.set(_user_ext_revoke_floor_key(user_id), str(now_ts), ex=ttl)


async def is_ext_token_below_floor(user_id: str, created_ts: int) -> bool:
    """True if an ext_token (created at created_ts) was issued before the
    user's revoke floor. Called from verify_token / WS re-verify path."""
    if not user_id or created_ts <= 0:
        return False
    from core.redis_client import get_redis
    r = await get_redis()
    floor_raw = await r.get(_user_ext_revoke_floor_key(user_id))
    if floor_raw is None:
        return False
    try:
        floor = int(floor_raw if isinstance(floor_raw, str) else floor_raw.decode())
    except Exception:
        return False
    return created_ts < floor


async def _check_jwt_not_revoked(payload: dict) -> None:
    """Raise AuthError if this JWT was individually revoked or falls below
    its user's revoke-all floor."""
    from core.redis_client import get_redis
    r = await get_redis()
    jti = payload.get("jti", "")
    if jti:
        if await r.exists(_revoked_jti_key(jti)):
            raise AuthError("Token revoked")
    user_id = payload.get("user_id") or payload.get("sub", "")
    iat = int(payload.get("iat", 0))
    if user_id and iat:
        floor_raw = await r.get(_user_revoke_floor_key(user_id))
        if floor_raw is not None:
            try:
                floor = int(floor_raw if isinstance(floor_raw, str) else floor_raw.decode())
            except Exception:
                floor = 0
            if iat < floor:
                raise AuthError("Token revoked")


# ── Password helpers ─────────────────────────────────────────────────────────

def hash_password(password: str) -> str:
    """Hash a password using bcrypt."""
    import bcrypt
    return bcrypt.hashpw(password.encode(), bcrypt.gensalt()).decode()


def verify_password(password: str, hashed: str) -> bool:
    """Verify a password against its bcrypt hash."""
    import bcrypt
    return bcrypt.checkpw(password.encode(), hashed.encode())


# ── Email verification ───────────────────────────────────────────────────────

def generate_email_code() -> str:
    """Generate a 6-digit verification code."""
    return f"{secrets.randbelow(900000) + 100000}"


async def send_verification_email(to_email: str, code: str) -> None:
    """Send a 6-digit verification code as a multipart (text + HTML) email.

    Email clients are inconsistent — Outlook renders an old IE-based engine,
    Gmail strips some CSS, mobile clients differ wildly. So we use:
    - Inline styles only (no <link>, no external stylesheet, no @media).
    - Tables for layout (the email-dev cockroach pattern).
    - System font stack — web fonts won't load.
    - Brand palette from the site CSS variables, mapped to literal hex.
    - Plaintext alternative so spam filters see real content and accessibility
      tools / very old clients still get the code.
    """
    s = get_settings()
    if not s.smtp_host:
        logger.warning("SMTP not configured — code for %s is: %s", to_email, code)
        return

    plain = (
        f"Your Noteweave verification code is:\n\n"
        f"  {code}\n\n"
        f"This code expires in 10 minutes.\n"
        f"If you didn't request this, ignore this email.\n\n"
        f"— Noteweave\nhttps://noteweave.io"
    )

    # Each digit in its own slot so the visual matches the sign-up form's
    # 6-box code input. Letter-spacing is unreliable across clients, so we
    # use real per-digit cells instead.
    digit_cells = "".join(
        (
            '<td align="center" valign="middle" '
            'style="width:48px;height:56px;'
            'background:#FBFBFB;'
            'border:1px solid #D3D3D4;'
            'border-radius:6px;'
            'font-family:\'SF Mono\',ui-monospace,Menlo,Consolas,monospace;'
            'font-size:28px;font-weight:700;color:#252526;'
            'letter-spacing:0;">'
            f'{d}'
            '</td>'
            '<td style="width:8px;font-size:0;line-height:0;">&nbsp;</td>'
        )
        for d in code
    )
    # Trailing 8px spacer cell on the last digit is harmless — keeps layout
    # symmetric vs. trying to detect "last".

    html = f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <meta name="color-scheme" content="light only" />
  <meta name="supported-color-schemes" content="light only" />
  <title>Noteweave verification code</title>
</head>
<body style="margin:0;padding:0;background:#E5E5E5;font-family:'Helvetica Neue',Arial,sans-serif;color:#252526;">
  <!-- Preheader (preview text in inbox list) -->
  <div style="display:none;max-height:0;overflow:hidden;font-size:1px;line-height:1px;color:#E5E5E5;">
    Your Noteweave verification code is {code}. Expires in 10 minutes.
  </div>

  <table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" style="background:#E5E5E5;">
    <tr>
      <td align="center" style="padding:40px 20px;">

        <!-- Card -->
        <table role="presentation" width="520" cellpadding="0" cellspacing="0" border="0"
               style="max-width:520px;width:100%;background:#FBFBFB;border:1px solid #D3D3D4;border-radius:10px;">
          <tr>
            <td style="padding:32px 36px 8px 36px;">
              <!-- Wordmark — keep as text so it always renders even if images blocked -->
              <div style="font-family:'Helvetica Neue',Arial,sans-serif;font-weight:700;font-size:18px;letter-spacing:-0.02em;color:#252526;">
                noteweave
              </div>
            </td>
          </tr>
          <tr>
            <td style="padding:0 36px 8px 36px;">
              <h1 style="margin:24px 0 8px 0;font-family:'Helvetica Neue',Arial,sans-serif;font-weight:600;font-size:22px;line-height:1.25;color:#252526;letter-spacing:-0.01em;">
                Your verification code
              </h1>
              <p style="margin:0;font-size:15px;line-height:1.5;color:#7C7C7D;">
                Enter this code on the Noteweave sign-up page to verify your email.
              </p>
            </td>
          </tr>

          <!-- Code row -->
          <tr>
            <td style="padding:28px 36px 8px 36px;">
              <table role="presentation" cellpadding="0" cellspacing="0" border="0" align="center">
                <tr>{digit_cells}</tr>
              </table>
            </td>
          </tr>

          <!-- Expiry note -->
          <tr>
            <td style="padding:8px 36px 32px 36px;text-align:center;">
              <p style="margin:0;font-size:13px;line-height:1.5;color:#7C7C7D;">
                This code expires in <strong style="color:#252526;">10 minutes</strong>.
                If you didn't request it, you can safely ignore this email.
              </p>
            </td>
          </tr>

          <!-- Divider -->
          <tr>
            <td style="padding:0 36px;">
              <div style="height:1px;background:#D3D3D4;line-height:1px;font-size:0;">&nbsp;</div>
            </td>
          </tr>

          <!-- Footer -->
          <tr>
            <td style="padding:20px 36px 28px 36px;">
              <p style="margin:0;font-size:12px;line-height:1.5;color:#7C7C7D;">
                Noteweave — Intelligent Research Machines.<br />
                <a href="https://noteweave.io" style="color:#B75D57;text-decoration:none;">noteweave.io</a>
                &nbsp;·&nbsp;
                <a href="mailto:contact@noteweave.io" style="color:#B75D57;text-decoration:none;">contact@noteweave.io</a>
              </p>
            </td>
          </tr>
        </table>

        <!-- Outer footer -->
        <table role="presentation" width="520" cellpadding="0" cellspacing="0" border="0" style="max-width:520px;width:100%;">
          <tr>
            <td style="padding:16px 8px 0 8px;text-align:center;">
              <p style="margin:0;font-size:11px;line-height:1.5;color:#7C7C7D;">
                You're receiving this because someone (hopefully you) signed up at noteweave.io.
              </p>
            </td>
          </tr>
        </table>

      </td>
    </tr>
  </table>
</body>
</html>"""

    msg = EmailMessage()
    msg["Subject"] = f"Your Noteweave verification code: {code}"
    msg["From"] = s.smtp_from
    msg["To"] = to_email
    # set_content() puts plaintext as the primary body; add_alternative() adds
    # the HTML as the preferred alternative — RFC-compliant multipart/alternative.
    msg.set_content(plain)
    msg.add_alternative(html, subtype="html")

    try:
        with smtplib.SMTP(s.smtp_host, s.smtp_port) as server:
            if s.smtp_port == 587:
                server.starttls()
            if s.smtp_user:
                server.login(s.smtp_user, s.smtp_pass)
            server.send_message(msg)
        logger.info("Verification email sent to %s", to_email)
    except Exception as e:
        logger.error("Failed to send email to %s: %s", to_email, e)
        raise AuthError("Failed to send verification email")


async def send_org_verification_email(to_email: str, code: str, org_name: str) -> None:
    """Send the org-verification code to a user's claimed work email.

    Mirrors send_verification_email but with copy that explains the 1M-token
    upgrade so the recipient knows what they're verifying and why.
    """
    s = get_settings()
    if not s.smtp_host:
        logger.warning("SMTP not configured — org code for %s is: %s", to_email, code)
        return

    safe_org = (org_name or "your organization").strip() or "your organization"

    plain = (
        f"Verify {safe_org} on Noteweave\n\n"
        f"Your org verification code is:\n\n"
        f"  {code}\n\n"
        f"Enter this code on Noteweave to confirm you belong to {safe_org}.\n"
        f"Verifying unlocks the 1M-token tier (up from the 100k default).\n\n"
        f"This code expires in 15 minutes.\n"
        f"If you didn't request this, ignore this email.\n\n"
        f"— Noteweave\nhttps://noteweave.io"
    )

    digit_cells = "".join(
        (
            '<td align="center" valign="middle" '
            'style="width:48px;height:56px;'
            'background:#FBFBFB;'
            'border:1px solid #D3D3D4;'
            'border-radius:6px;'
            'font-family:\'SF Mono\',ui-monospace,Menlo,Consolas,monospace;'
            'font-size:28px;font-weight:700;color:#252526;'
            'letter-spacing:0;">'
            f'{d}'
            '</td>'
            '<td style="width:8px;font-size:0;line-height:0;">&nbsp;</td>'
        )
        for d in code
    )

    html = f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>Verify {safe_org} on Noteweave</title>
</head>
<body style="margin:0;padding:0;background:#E5E5E5;font-family:'Helvetica Neue',Arial,sans-serif;color:#252526;">
  <div style="display:none;max-height:0;overflow:hidden;font-size:1px;line-height:1px;color:#E5E5E5;">
    Your Noteweave org-verification code is {code}. Unlocks 1M tokens.
  </div>
  <table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" style="background:#E5E5E5;">
    <tr><td align="center" style="padding:40px 20px;">
      <table role="presentation" width="520" cellpadding="0" cellspacing="0" border="0"
             style="max-width:520px;width:100%;background:#FBFBFB;border:1px solid #D3D3D4;border-radius:10px;">
        <tr><td style="padding:32px 36px 8px 36px;">
          <div style="font-weight:700;font-size:18px;letter-spacing:-0.02em;color:#252526;">noteweave</div>
        </td></tr>
        <tr><td style="padding:0 36px 8px 36px;">
          <h1 style="margin:24px 0 8px 0;font-weight:600;font-size:22px;line-height:1.25;color:#252526;letter-spacing:-0.01em;">
            Verify {safe_org}
          </h1>
          <p style="margin:0;font-size:15px;line-height:1.5;color:#7C7C7D;">
            Enter this code on Noteweave to confirm you belong to <strong style="color:#252526;">{safe_org}</strong>.
            Verifying unlocks the <strong style="color:#252526;">1M-token tier</strong>.
          </p>
        </td></tr>
        <tr><td style="padding:28px 36px 8px 36px;">
          <table role="presentation" cellpadding="0" cellspacing="0" border="0" align="center">
            <tr>{digit_cells}</tr>
          </table>
        </td></tr>
        <tr><td style="padding:8px 36px 32px 36px;text-align:center;">
          <p style="margin:0;font-size:13px;line-height:1.5;color:#7C7C7D;">
            This code expires in <strong style="color:#252526;">15 minutes</strong>.
            If you didn't request it, you can safely ignore this email.
          </p>
        </td></tr>
        <tr><td style="padding:0 36px;">
          <div style="height:1px;background:#D3D3D4;line-height:1px;font-size:0;">&nbsp;</div>
        </td></tr>
        <tr><td style="padding:20px 36px 28px 36px;">
          <p style="margin:0;font-size:12px;line-height:1.5;color:#7C7C7D;">
            Noteweave — Intelligent Research Machines.<br />
            <a href="https://noteweave.io" style="color:#B75D57;text-decoration:none;">noteweave.io</a>
            &nbsp;·&nbsp;
            <a href="mailto:contact@noteweave.io" style="color:#B75D57;text-decoration:none;">contact@noteweave.io</a>
          </p>
        </td></tr>
      </table>
    </td></tr>
  </table>
</body>
</html>"""

    msg = EmailMessage()
    msg["Subject"] = f"Verify {safe_org} on Noteweave: {code}"
    msg["From"] = s.smtp_from
    msg["To"] = to_email
    msg.set_content(plain)
    msg.add_alternative(html, subtype="html")

    try:
        with smtplib.SMTP(s.smtp_host, s.smtp_port) as server:
            if s.smtp_port == 587:
                server.starttls()
            if s.smtp_user:
                server.login(s.smtp_user, s.smtp_pass)
            server.send_message(msg)
        logger.info("Org-verification email sent to %s (org=%s)", to_email, safe_org)
    except Exception as e:
        logger.error("Failed to send org-verification email to %s: %s", to_email, e)
        raise AuthError("Failed to send verification email")


# ── Team-invite emails ───────────────────────────────────────────────────────

async def send_team_invite_email(
    *, to_email: str, team_name: str, inviter_name: str,
    inviter_email: str, role: str, accept_url: str,
) -> None:
    """Email a magic-link invitation to join a team.

    The accept_url should be a fully-qualified https URL pointing at the
    webapp's /accept-invite handler with `?token=<invite-token>` appended.
    Recipient clicks it → frontend calls POST /teams/accept-invite to
    finalize membership.

    Best-effort: if SMTP isn't configured we log the URL so dev/local can
    still test by copy-paste. Production must have SMTP_* set in .env.
    """
    s = get_settings()
    if not s.smtp_host:
        logger.warning(
            "SMTP not configured — invite URL for %s is: %s",
            to_email, accept_url,
        )
        return

    safe_team = (team_name or "the team").strip() or "the team"
    safe_inviter = (inviter_name or inviter_email or "A teammate").strip()
    role_h = "admin" if role == "admin" else "member"

    plain = (
        f"{safe_inviter} ({inviter_email}) has invited you to join "
        f"{safe_team} on Noteweave as {role_h}.\n\n"
        f"Accept the invite:\n{accept_url}\n\n"
        "This link is valid for 7 days. If you didn't expect this email, "
        "you can safely ignore it.\n\n"
        "— Noteweave"
    )
    html = f"""\
<!doctype html><html><body style="font-family: -apple-system, system-ui, Segoe UI, Roboto, sans-serif; color: #1a1a1a; max-width: 540px; margin: 0 auto; padding: 24px;">
  <h2 style="margin: 0 0 16px 0;">You're invited to {safe_team}</h2>
  <p>{safe_inviter} (<a href="mailto:{inviter_email}">{inviter_email}</a>) invited you to join <strong>{safe_team}</strong> on Noteweave as <strong>{role_h}</strong>.</p>
  <p style="margin: 28px 0;">
    <a href="{accept_url}" style="display: inline-block; padding: 12px 24px; background: #0e639c; color: #fff; text-decoration: none; border-radius: 6px; font-weight: 600;">Accept invite</a>
  </p>
  <p style="color: #666; font-size: 13px;">
    Or paste this link into your browser:<br/>
    <code style="word-break: break-all;">{accept_url}</code>
  </p>
  <p style="color: #999; font-size: 12px; margin-top: 32px;">
    This invite expires in 7 days. If you didn't expect this email, you can safely ignore it.
  </p>
</body></html>"""

    msg = EmailMessage()
    msg["Subject"] = f"You're invited to {safe_team} on Noteweave"
    msg["From"] = s.smtp_from
    msg["To"] = to_email
    msg.set_content(plain)
    msg.add_alternative(html, subtype="html")

    try:
        with smtplib.SMTP(s.smtp_host, s.smtp_port) as server:
            if s.smtp_port == 587:
                server.starttls()
            if s.smtp_user:
                server.login(s.smtp_user, s.smtp_pass)
            server.send_message(msg)
        logger.info("Team invite sent to %s (team=%s, role=%s)", to_email, safe_team, role_h)
    except Exception as e:
        logger.error("Failed to send team invite to %s: %s", to_email, e)
        raise AuthError("Failed to send invite email")


async def send_role_change_email(
    *, to_email: str, team_name: str, new_role: str, changed_by: str,
) -> None:
    """Notify a user their role within a team has changed.

    Sent on promotions (member → admin → super_admin) AND demotions.
    Best-effort: SMTP failure is logged but doesn't raise (we don't want
    a flaky email server to block the role change itself).
    """
    s = get_settings()
    if not s.smtp_host:
        logger.warning(
            "SMTP not configured — role-change for %s in %s is: %s by %s",
            to_email, team_name, new_role, changed_by,
        )
        return

    safe_team = (team_name or "your team").strip() or "your team"
    role_h = {
        "super_admin": "super admin",
        "admin": "admin",
        "member": "member",
    }.get(new_role, new_role)

    webapp = s.webapp_url
    plain = (
        f"Your role in {safe_team} on Noteweave has been changed to "
        f"{role_h} by {changed_by}.\n\n"
        f"Sign in at {webapp} to see the change.\n\n"
        "— Noteweave"
    )
    html = f"""\
<!doctype html><html><body style="font-family: -apple-system, system-ui, Segoe UI, Roboto, sans-serif; color: #1a1a1a; max-width: 540px; margin: 0 auto; padding: 24px;">
  <h2 style="margin: 0 0 16px 0;">Your role in {safe_team} changed</h2>
  <p>Your role on Noteweave has been changed to <strong>{role_h}</strong> by <strong>{changed_by}</strong>.</p>
  <p style="margin: 28px 0;">
    <a href="{webapp}/dashboard/team" style="display: inline-block; padding: 12px 24px; background: #0e639c; color: #fff; text-decoration: none; border-radius: 6px; font-weight: 600;">View team</a>
  </p>
  <p style="color: #999; font-size: 12px; margin-top: 32px;">
    If you didn't expect this change, contact your team's super admin.
  </p>
</body></html>"""

    msg = EmailMessage()
    msg["Subject"] = f"Your role in {safe_team} on Noteweave has changed"
    msg["From"] = s.smtp_from
    msg["To"] = to_email
    msg.set_content(plain)
    msg.add_alternative(html, subtype="html")

    try:
        with smtplib.SMTP(s.smtp_host, s.smtp_port) as server:
            if s.smtp_port == 587:
                server.starttls()
            if s.smtp_user:
                server.login(s.smtp_user, s.smtp_pass)
            server.send_message(msg)
        logger.info("Role-change email sent to %s (team=%s, role=%s)", to_email, safe_team, role_h)
    except Exception as e:
        # Don't raise — role change in DB already happened. Email is
        # informational; SMTP failure shouldn't block the operation.
        logger.error("Failed to send role-change email to %s: %s", to_email, e)


async def send_member_removed_email(
    *, to_email: str, team_name: str, removed_by: str,
) -> None:
    """Notify a user they've been removed from a team. Best-effort."""
    s = get_settings()
    if not s.smtp_host:
        logger.warning("SMTP not configured — removal notice for %s from %s", to_email, team_name)
        return
    safe_team = (team_name or "the team").strip() or "the team"
    webapp = s.webapp_url
    plain = (
        f"You've been removed from {safe_team} on Noteweave by {removed_by}.\n\n"
        f"Your individual account is unaffected. Sign in at "
        f"{webapp} to keep using Noteweave solo.\n\n"
        "— Noteweave"
    )
    html = f"""\
<!doctype html><html><body style="font-family: -apple-system, system-ui, Segoe UI, Roboto, sans-serif; color: #1a1a1a; max-width: 540px; margin: 0 auto; padding: 24px;">
  <h2 style="margin: 0 0 16px 0;">You've been removed from {safe_team}</h2>
  <p>You've been removed from <strong>{safe_team}</strong> on Noteweave by <strong>{removed_by}</strong>.</p>
  <p>Your individual account is unaffected — you can keep using Noteweave solo.</p>
  <p style="margin: 28px 0;">
    <a href="{webapp}" style="display: inline-block; padding: 12px 24px; background: #0e639c; color: #fff; text-decoration: none; border-radius: 6px; font-weight: 600;">Open Noteweave</a>
  </p>
</body></html>"""
    msg = EmailMessage()
    msg["Subject"] = f"You were removed from {safe_team} on Noteweave"
    msg["From"] = s.smtp_from
    msg["To"] = to_email
    msg.set_content(plain)
    msg.add_alternative(html, subtype="html")
    try:
        with smtplib.SMTP(s.smtp_host, s.smtp_port) as server:
            if s.smtp_port == 587:
                server.starttls()
            if s.smtp_user:
                server.login(s.smtp_user, s.smtp_pass)
            server.send_message(msg)
        logger.info("Removal email sent to %s (team=%s)", to_email, safe_team)
    except Exception as e:
        logger.error("Failed to send removal email to %s: %s", to_email, e)


# ── Google OAuth ─────────────────────────────────────────────────────────────

async def google_exchange_code(code: str, redirect_uri: str) -> dict:
    """Exchange a Google OAuth authorization code for user info.

    Returns: {google_id, email, name, avatar_url, email_verified}
    """
    s = get_settings()
    if not s.google_client_id or not s.google_client_secret:
        raise AuthError("Google OAuth not configured")

    async with httpx.AsyncClient() as client:
        # Exchange code for tokens
        token_resp = await client.post(
            "https://oauth2.googleapis.com/token",
            data={
                "code": code,
                "client_id": s.google_client_id,
                "client_secret": s.google_client_secret,
                "redirect_uri": redirect_uri,
                "grant_type": "authorization_code",
            },
        )
        if token_resp.status_code != 200:
            raise AuthError(f"Google token exchange failed: {token_resp.text}")

        tokens = token_resp.json()
        access_token = tokens.get("access_token")
        if not access_token:
            raise AuthError("No access token in Google response")

        # Get user info
        userinfo_resp = await client.get(
            "https://www.googleapis.com/oauth2/v2/userinfo",
            headers={"Authorization": f"Bearer {access_token}"},
        )
        if userinfo_resp.status_code != 200:
            raise AuthError("Failed to fetch Google user info")

        info = userinfo_resp.json()
        return {
            "google_id": info["id"],
            "email": info["email"],
            "name": info.get("name", ""),
            "avatar_url": info.get("picture", ""),
            "email_verified": info.get("verified_email", False),
        }


# ── Unified token verification ──────────────────────────────────────────────

async def verify_token(token: str) -> dict:
    """Verify any token type:
    - nw_ext_* → extension token (hash lookup in DB)
    - anything else → self-issued JWT

    Returns {user_id, email, plan}.
    """
    if token.startswith("nw_ext_"):
        from core.database import verify_ext_token
        user = await verify_ext_token(token)
        if not user:
            raise AuthError("Invalid or revoked extension token")
        return {"user_id": user["id"], "email": user["email"], "plan": user["plan"]}
    else:
        decoded = decode_jwt(token)
        await _check_jwt_not_revoked(decoded)
        return {
            "user_id": decoded["user_id"],
            "email": decoded["email"],
            "plan": decoded["plan"],
            # Surface the jti so /auth/logout can revoke the exact token
            # that authenticated the call without re-decoding the header.
            "jti": decoded.get("jti", ""),
        }
