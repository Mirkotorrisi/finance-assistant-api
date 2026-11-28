"""JWT (HS256) issue and verification. Claims: sub, kind (session | pat | service), iat, exp, jti, ver."""

from __future__ import annotations

import secrets
import time
from dataclasses import dataclass
from typing import Optional

import jwt

from src.auth.config import auth_secret

ALGORITHM = "HS256"
KINDS = ("session", "pat", "service")
SERVICE_SUBJECT = "gateway"  # a service token acting for a workspace rather than for a user


class TokenError(Exception):
    """The token is missing, malformed, expired, forged or of an unknown kind."""


@dataclass(frozen=True)
class Claims:
    sub: str
    kind: str
    iat: int
    exp: int
    jti: str
    ver: int
    raw: str

    @property
    def lifetime(self) -> int:
        return self.exp - self.iat

    def remaining(self, now: Optional[float] = None) -> float:
        return self.exp - (time.time() if now is None else now)


def issue(sub: str, kind: str, ttl: int, ver: int = 1, jti: Optional[str] = None, now: Optional[int] = None) -> str:
    if kind not in KINDS:
        raise ValueError(f"unknown token kind {kind!r}")
    iat = int(time.time()) if now is None else int(now)
    payload = {"sub": sub, "kind": kind, "iat": iat, "exp": iat + int(ttl), "jti": jti or secrets.token_urlsafe(16), "ver": int(ver)}
    return jwt.encode(payload, auth_secret(), algorithm=ALGORITHM)


def verify(token: str) -> Claims:
    try:
        payload = jwt.decode(
            token,
            auth_secret(),
            algorithms=[ALGORITHM],
            options={"require": ["exp", "iat", "sub"]},
        )
    except jwt.PyJWTError as e:
        raise TokenError(str(e)) from e
    kind = payload.get("kind")
    if kind not in KINDS:
        raise TokenError("unknown token kind")
    sub = payload.get("sub")
    if not isinstance(sub, str) or not sub:
        raise TokenError("missing subject")
    try:
        ver = int(payload.get("ver", 1))
    except (TypeError, ValueError):
        raise TokenError("invalid version")
    return Claims(sub=sub, kind=kind, iat=int(payload["iat"]), exp=int(payload["exp"]), jti=str(payload.get("jti") or ""), ver=ver, raw=token)
