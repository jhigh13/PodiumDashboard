"""Email + password accounts for the Project Podium benchmark dashboard.

Kept separate from the TrainingPeaks OAuth identities: a portal session lives
under its own session key, so it never grants access to the TP coach pages.

Passwords are hashed with scrypt from the standard library (no extra package).
Accounts are created by an admin with ``scripts/portal_users.py``; there is no
self sign-up.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import os
import time
from dataclasses import dataclass
from datetime import datetime, timezone

from sqlalchemy import func, select

from app.data.db import get_session
from app.models.tables import PortalUser

ROLES = ("admin", "coach", "athlete")
MIN_PASSWORD_LENGTH = 10

_SCRYPT_N, _SCRYPT_R, _SCRYPT_P = 2 ** 14, 8, 1


def hash_password(password: str) -> str:
    salt = os.urandom(16)
    digest = hashlib.scrypt(password.encode("utf-8"), salt=salt, n=_SCRYPT_N, r=_SCRYPT_R, p=_SCRYPT_P, dklen=32)
    b64 = lambda b: base64.b64encode(b).decode("ascii")  # noqa: E731
    return f"scrypt${_SCRYPT_N}${_SCRYPT_R}${_SCRYPT_P}${b64(salt)}${b64(digest)}"


def verify_password(password: str, stored: str) -> bool:
    try:
        scheme, n, r, p, salt_b64, digest_b64 = stored.split("$")
        if scheme != "scrypt":
            return False
        salt, expected = base64.b64decode(salt_b64), base64.b64decode(digest_b64)
        got = hashlib.scrypt(password.encode("utf-8"), salt=salt, n=int(n), r=int(r), p=int(p), dklen=len(expected))
    except (ValueError, TypeError):
        return False
    return hmac.compare_digest(got, expected)


_dummy_hash: str | None = None


def _burn_time(password: str) -> None:
    """Spend the same work as a real check, so a missing email can't be told apart by timing."""
    global _dummy_hash
    if _dummy_hash is None:
        _dummy_hash = hash_password("placeholder-password")
    verify_password(password, _dummy_hash)


@dataclass(frozen=True)
class PortalIdentity:
    id: int
    email: str
    name: str | None
    role: str
    athlete_id: int | None

    @property
    def can_see_all(self) -> bool:
        return self.role in ("admin", "coach")

    @property
    def display(self) -> str:
        return self.name or self.email


def _identity(u: PortalUser) -> PortalIdentity:
    return PortalIdentity(int(u.id), u.email, u.name, u.role, int(u.athlete_id) if u.athlete_id else None)


def _norm_email(email: str) -> str:
    return (email or "").strip().lower()


def authenticate(email: str, password: str) -> PortalIdentity | None:
    with get_session() as s:
        u = s.execute(select(PortalUser).where(PortalUser.email == _norm_email(email))).scalars().first()
        if u is None or not u.is_active:
            _burn_time(password)
            return None
        if not verify_password(password, u.password_hash):
            return None
        u.last_login_at = datetime.now(timezone.utc)
        s.commit()
        return _identity(u)


def get_identity(user_id: int) -> PortalIdentity | None:
    with get_session() as s:
        u = s.get(PortalUser, int(user_id))
        return _identity(u) if u is not None and u.is_active else None


def _check_password(password: str) -> None:
    if len(password or "") < MIN_PASSWORD_LENGTH:
        raise ValueError(f"Password must be at least {MIN_PASSWORD_LENGTH} characters.")


def create_user(email: str, password: str, *, name: str | None = None, role: str = "coach",
                athlete_id: int | None = None) -> PortalIdentity:
    email = _norm_email(email)
    if "@" not in email:
        raise ValueError("A valid email is required.")
    if role not in ROLES:
        raise ValueError(f"Role must be one of {', '.join(ROLES)}.")
    if role == "athlete" and not athlete_id:
        raise ValueError("Athlete accounts must be linked to an athlete.")
    _check_password(password)
    with get_session() as s:
        if s.execute(select(func.count()).select_from(PortalUser).where(PortalUser.email == email)).scalar():
            raise ValueError(f"An account for {email} already exists.")
        u = PortalUser(email=email, name=name, password_hash=hash_password(password), role=role,
                       athlete_id=athlete_id, is_active=True)
        s.add(u)
        s.commit()
        s.refresh(u)
        return _identity(u)


def set_password(email: str, password: str) -> None:
    _check_password(password)
    with get_session() as s:
        u = s.execute(select(PortalUser).where(PortalUser.email == _norm_email(email))).scalars().first()
        if u is None:
            raise ValueError(f"No account for {email}.")
        u.password_hash = hash_password(password)
        s.commit()


def set_active(email: str, active: bool) -> None:
    with get_session() as s:
        u = s.execute(select(PortalUser).where(PortalUser.email == _norm_email(email))).scalars().first()
        if u is None:
            raise ValueError(f"No account for {email}.")
        u.is_active = bool(active)
        s.commit()


def list_users() -> list[PortalUser]:
    with get_session() as s:
        return list(s.execute(select(PortalUser).order_by(PortalUser.email)).scalars().all())


# ---- Failed-login throttle (per process; good enough for a small staff tool) ----

MAX_FAILURES = 5
LOCKOUT_SECONDS = 15 * 60
_failures: dict[str, list[float]] = {}


def _recent(key: str) -> list[float]:
    cutoff = time.time() - LOCKOUT_SECONDS
    hits = [t for t in _failures.get(key, []) if t > cutoff]
    _failures[key] = hits
    return hits


def is_locked(key: str) -> bool:
    return len(_recent(key)) >= MAX_FAILURES


def record_failure(key: str) -> None:
    _recent(key).append(time.time())


def clear_failures(key: str) -> None:
    _failures.pop(key, None)
