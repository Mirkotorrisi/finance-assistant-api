"""Registration, login, invites, personal access tokens and the identity behind a token.

Works on an unscoped session (users are not workspace rows). Every error is an ``AuthError`` with the HTTP status the
route should answer; wrong credentials, unknown accounts and disabled accounts all give the same generic 401.
"""

from __future__ import annotations

import re
import secrets
import time
import uuid
from collections import defaultdict, deque
from dataclasses import dataclass
from datetime import timedelta
from typing import Any, Deque, Dict, List, Optional, Tuple

from sqlalchemy import func
from sqlalchemy.orm import Session

from src.auth import tokens
from src.auth.config import session_days
from src.auth.passwords import MIN_PASSWORD_LENGTH, hash_password, needs_rehash, verify_password
from src.clock import utc_now
from src.database.models import ApiToken, Invite, User, Workspace

EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
LOGIN_ATTEMPTS = 10
LOGIN_WINDOW = 60.0
SERVICE_TOKEN_TTL = 300
MAX_PAT_DAYS = 365
INVALID_CREDENTIALS = "Invalid email or password"


class AuthError(Exception):
    def __init__(self, status_code: int, detail: str):
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail


@dataclass(frozen=True)
class Identity:
    """Who a request acts for.

    ``kind``: ``user`` (a logged-in account: session cookie, bearer or PAT), ``service`` (the gateway's own token,
    acting for ``user_id`` or for a workspace alone when it is None), ``legacy`` (``X-User-Id`` with auth off),
    ``anonymous`` (no identity at all, auth off).
    """

    user_id: Optional[str]
    kind: str
    is_admin: bool = False
    token: Optional[str] = None
    claims: Optional[tokens.Claims] = None
    # the gateway's own token (sub "gateway"): acts on any workspace named by X-Workspace-Id and for any user it
    # attributes with X-User-Id. A service token issued for a user is just that user.
    trusted: bool = False

    @property
    def is_service(self) -> bool:
        return self.kind == "service"

    @property
    def authenticated(self) -> bool:
        return self.kind in ("user", "service")


ANONYMOUS = Identity(None, "anonymous")


# ----------------------------------------------------------------------------- login rate limit (in memory)

class RateLimiter:
    def __init__(self, attempts: int = LOGIN_ATTEMPTS, window: float = LOGIN_WINDOW) -> None:
        self.attempts = attempts
        self.window = window
        self._hits: Dict[Tuple[str, str], Deque[float]] = defaultdict(deque)

    def check(self, key: Tuple[str, str], now: Optional[float] = None) -> None:
        now = time.monotonic() if now is None else now
        hits = self._hits[key]
        while hits and now - hits[0] > self.window:
            hits.popleft()
        if len(hits) >= self.attempts:
            raise AuthError(429, "Too many login attempts, try again in a minute")
        hits.append(now)
        if len(self._hits) > 10_000:  # forgetful, never unbounded
            for k in [k for k, v in self._hits.items() if not v or now - v[-1] > self.window]:
                self._hits.pop(k, None)

    def reset(self) -> None:
        self._hits.clear()


login_limiter = RateLimiter()


# ----------------------------------------------------------------------------- the service

def _normalise_email(email: str) -> str:
    email = (email or "").strip().lower()
    if not EMAIL_RE.match(email) or len(email) > 255:
        raise AuthError(422, "Invalid email address")
    return email


def _check_password(password: str) -> None:
    if not password or len(password) < MIN_PASSWORD_LENGTH:
        raise AuthError(422, f"Password must be at least {MIN_PASSWORD_LENGTH} characters")
    if len(password) > 1024:
        raise AuthError(422, "Password too long")


class AuthService:
    def __init__(self, session: Session):
        self.session = session

    # ------------------------------------------------------------------ status

    def has_users(self) -> bool:
        return self.session.query(func.count(User.id)).scalar() > 0

    def status(self, mode: str) -> Dict[str, Any]:
        has_users = self.has_users()
        return {"mode": mode, "registration": "invite" if has_users else "open", "has_users": has_users}

    # ------------------------------------------------------------------ registration and login

    def register(self, email: str, password: str, display_name: Optional[str] = None, invite_code: Optional[str] = None) -> User:
        email = _normalise_email(email)
        _check_password(password)
        first = not self.has_users()
        invite: Optional[Invite] = None
        if not first:
            invite = self._usable_invite(invite_code, email)
        if self.session.query(User).filter(User.email == email).first() is not None:
            raise AuthError(409, "An account with this email already exists")
        user = User(
            id=str(uuid.uuid4()),
            email=email,
            password_hash=hash_password(password),
            display_name=(display_name or "").strip()[:120] or None,
            is_admin=first,
            disabled=False,
            token_version=1,
            created_at=utc_now(),
            last_login_at=utc_now(),
        )
        self.session.add(user)
        if invite is not None:
            invite.used_by = user.id
            invite.used_at = utc_now()
        if first:
            # the legacy single-user data (projects nobody owns) becomes the admin's
            self.session.query(Workspace).filter(Workspace.owner_user_id.is_(None)).update(
                {Workspace.owner_user_id: user.id}, synchronize_session=False
            )
        self.session.commit()
        return user

    def _usable_invite(self, code: Optional[str], email: str) -> Invite:
        if not code:
            raise AuthError(403, "Registration requires an invite code")
        invite = self.session.get(Invite, code.strip())
        if invite is None or invite.used_at is not None:
            raise AuthError(403, "Invalid or already used invite code")
        if invite.expires_at is not None and invite.expires_at < utc_now():
            raise AuthError(403, "This invite code has expired")
        if invite.email and invite.email.lower() != email:
            raise AuthError(403, "This invite code was issued to another email address")
        return invite

    def login(self, email: str, password: str, client_ip: str = "") -> User:
        try:
            email = _normalise_email(email)
        except AuthError:
            raise AuthError(401, INVALID_CREDENTIALS)
        login_limiter.check((client_ip or "", email))
        user = self.session.query(User).filter(User.email == email).first()
        if user is None or user.disabled or not verify_password(password or "", user.password_hash):
            raise AuthError(401, INVALID_CREDENTIALS)
        if needs_rehash(user.password_hash):
            user.password_hash = hash_password(password)
        user.last_login_at = utc_now()
        self.session.commit()
        return user

    def session_token(self, user: User) -> str:
        return tokens.issue(user.id, "session", session_days() * 86400, ver=user.token_version)

    def logout_all(self, user: User) -> None:
        user.token_version = (user.token_version or 1) + 1
        self.session.commit()

    def change_password(self, user: User, current_password: str, new_password: str) -> None:
        if not verify_password(current_password or "", user.password_hash):
            raise AuthError(403, "Current password is wrong")
        _check_password(new_password)
        user.password_hash = hash_password(new_password)
        user.token_version = (user.token_version or 1) + 1
        self.session.commit()

    # ------------------------------------------------------------------ invites (admin)

    def list_invites(self) -> List[Dict[str, Any]]:
        return [i.to_dict() for i in self.session.query(Invite).order_by(Invite.created_at.desc()).all()]

    def create_invite(self, admin: User, email: Optional[str] = None, expires_days: Optional[int] = None) -> Invite:
        invite = Invite(
            code=secrets.token_urlsafe(24),
            email=_normalise_email(email) if email else None,
            created_by=admin.id,
            created_at=utc_now(),
            expires_at=utc_now() + timedelta(days=int(expires_days)) if expires_days else None,
        )
        self.session.add(invite)
        self.session.commit()
        return invite

    def delete_invite(self, code: str) -> None:
        invite = self.session.get(Invite, code)
        if invite is None:
            raise AuthError(404, "Invite not found")
        self.session.delete(invite)
        self.session.commit()

    def list_users(self) -> List[Dict[str, Any]]:
        return [u.to_dict() for u in self.session.query(User).order_by(User.created_at).all()]

    # ------------------------------------------------------------------ personal access tokens

    def list_tokens(self, user: User) -> List[Dict[str, Any]]:
        rows = self.session.query(ApiToken).filter(ApiToken.user_id == user.id).order_by(ApiToken.created_at.desc()).all()
        return [t.to_dict() for t in rows]

    def create_token(self, user: User, name: str, days: int = 90) -> Tuple[ApiToken, str]:
        name = (name or "").strip()[:120]
        if not name:
            raise AuthError(422, "The token needs a name")
        days = int(days or 90)
        if not 1 <= days <= MAX_PAT_DAYS:
            raise AuthError(422, f"days must be between 1 and {MAX_PAT_DAYS}")
        row = ApiToken(
            id=str(uuid.uuid4()),
            user_id=user.id,
            name=name,
            created_at=utc_now(),
            expires_at=utc_now() + timedelta(days=days),
        )
        self.session.add(row)
        self.session.commit()
        token = tokens.issue(user.id, "pat", days * 86400, ver=user.token_version, jti=row.id)
        return row, token

    def revoke_token(self, user: User, token_id: str) -> None:
        row = self.session.query(ApiToken).filter(ApiToken.id == token_id, ApiToken.user_id == user.id).first()
        if row is None:
            raise AuthError(404, "Token not found")
        if row.revoked_at is None:
            row.revoked_at = utc_now()
            self.session.commit()

    # ------------------------------------------------------------------ identity behind a token

    def identify(self, token: str) -> Identity:
        """The identity a verified token stands for, or ``AuthError(401)``."""
        try:
            claims = tokens.verify(token)
        except tokens.TokenError as e:
            raise AuthError(401, f"Invalid token: {e}")
        if claims.kind == "service":
            if claims.sub == tokens.SERVICE_SUBJECT:
                return Identity(None, "service", token=token, claims=claims, trusted=True)
            user = self.session.get(User, claims.sub)
            if user is None or user.disabled:
                raise AuthError(401, "Unknown user")
            return Identity(user.id, "service", token=token, claims=claims)
        user = self.session.get(User, claims.sub)
        if user is None or user.disabled or (user.token_version or 1) != claims.ver:
            raise AuthError(401, "This session is no longer valid")
        if claims.kind == "pat":
            row = self.session.get(ApiToken, claims.jti) if claims.jti else None
            if row is None or row.user_id != user.id or row.revoked_at is not None or row.expires_at < utc_now():
                raise AuthError(401, "This token has been revoked or has expired")
            try:  # best effort: a lost "last used" timestamp is not worth failing the request
                row.last_used_at = utc_now()
                self.session.commit()
            except Exception:  # noqa: BLE001
                self.session.rollback()
        return Identity(user.id, "user", is_admin=bool(user.is_admin), token=token, claims=claims)

    def user(self, user_id: str) -> User:
        user = self.session.get(User, user_id)
        if user is None:
            raise AuthError(404, "User not found")
        return user


def service_token(user_id: Optional[str], ttl: int = SERVICE_TOKEN_TTL) -> str:
    """A short-lived token for the gateway's own jobs (tests and local tooling; the gateway signs its own)."""
    return tokens.issue(user_id or tokens.SERVICE_SUBJECT, "service", ttl)
