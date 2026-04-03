"""
core/auth.py — Dummy auth system with JWT tokens.

Simple JSON-file user store. Replace with a proper DB in production.
"""
from __future__ import annotations

import hashlib
import json
import time
import uuid
from pathlib import Path

import jwt
from pydantic import BaseModel

from core.config import get_settings

# User store — persisted as JSON file
_USERS_FILE = Path(__file__).parent.parent / "data" / "users.json"


class User(BaseModel):
    id: str
    email: str
    password_hash: str
    plan: str = "free"
    created_at: float = 0.0


class AuthError(Exception):
    pass


def _hash_password(password: str) -> str:
    return hashlib.sha256(password.encode()).hexdigest()


def _load_users() -> dict[str, User]:
    if not _USERS_FILE.is_file():
        return {}
    data = json.loads(_USERS_FILE.read_text())
    return {email: User(**u) for email, u in data.items()}


def _save_users(users: dict[str, User]) -> None:
    _USERS_FILE.parent.mkdir(parents=True, exist_ok=True)
    data = {email: u.model_dump() for email, u in users.items()}
    _USERS_FILE.write_text(json.dumps(data, indent=2))


def signup(email: str, password: str) -> dict:
    """Create a new user. Returns {token, plan}."""
    users = _load_users()
    if email in users:
        raise AuthError("Email already registered")

    user = User(
        id=str(uuid.uuid4()),
        email=email,
        password_hash=_hash_password(password),
        plan="free",
        created_at=time.time(),
    )
    users[email] = user
    _save_users(users)

    token = _create_token(user)
    return {"token": token, "plan": user.plan, "user_id": user.id}


def login(email: str, password: str) -> dict:
    """Authenticate user. Returns {token, plan}."""
    users = _load_users()
    user = users.get(email)
    if not user:
        raise AuthError("User not found", 404)
    if user.password_hash != _hash_password(password):
        raise AuthError("Invalid password", 401)

    token = _create_token(user)
    return {"token": token, "plan": user.plan, "user_id": user.id}


def verify_token(token: str) -> dict:
    """Verify JWT token. Returns {user_id, email, plan}."""
    secret = get_settings().jwt_secret
    try:
        payload = jwt.decode(token, secret, algorithms=["HS256"])
        return payload
    except jwt.ExpiredSignatureError:
        raise AuthError("Token expired")
    except jwt.InvalidTokenError:
        raise AuthError("Invalid token")


def _create_token(user: User) -> str:
    secret = get_settings().jwt_secret
    payload = {
        "user_id": user.id,
        "email": user.email,
        "plan": user.plan,
        "exp": int(time.time()) + 86400 * 30,  # 30 days
    }
    return jwt.encode(payload, secret, algorithm="HS256")
