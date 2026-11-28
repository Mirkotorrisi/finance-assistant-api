"""Resolve the request's identity once, before routing, and enforce ``FINANCE_AUTH_MODE=on``.

Pure ASGI (no ``BaseHTTPMiddleware``: the auto-generated MCP streams SSE through this app). The identity lands in
``request.state.identity`` for the route dependencies (``src.routes.deps``). In mode ``on`` a request without a valid
token gets 401 unless its path is public; a session cookie past half its life is renewed on the response.
"""

from __future__ import annotations

import json
import logging
from typing import Any, Optional, Tuple

import anyio
from starlette.datastructures import Headers
from starlette.responses import Response

from src.auth.config import SESSION_COOKIE, allowed_origins, auth_mode, cookie_secure, session_days
from src.auth.service import ANONYMOUS, AuthError, AuthService, Identity

logger = logging.getLogger(__name__)

PUBLIC_PATHS = frozenset({
    "/health", "/docs", "/redoc", "/openapi.json", "/docs/oauth2-redirect",
    "/api/auth/status", "/api/auth/login", "/api/auth/register",
})
SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})
USER_ID_PATTERN_MAX = 80


def request_is_https(scope: dict, headers: Headers) -> bool:
    forwarded = (headers.get("x-forwarded-proto") or "").split(",")[0].strip().lower()
    return scope.get("scheme") == "https" or forwarded == "https"


def set_session_cookie(response: Response, token: str, secure: bool) -> None:
    response.set_cookie(
        SESSION_COOKIE, token, max_age=session_days() * 86400, path="/", httponly=True, samesite="lax", secure=secure
    )


def clear_session_cookie(response: Response, secure: bool) -> None:
    response.delete_cookie(SESSION_COOKIE, path="/", httponly=True, samesite="lax", secure=secure)


def _cookie_value(headers: Headers, name: str) -> Optional[str]:
    raw = headers.get("cookie")
    if not raw:
        return None
    for part in raw.split(";"):
        key, _, value = part.strip().partition("=")
        if key == name and value:
            return value
    return None


def _csrf_ok(headers: Headers) -> bool:
    site = (headers.get("sec-fetch-site") or "").strip().lower()
    if site in ("same-origin", "none"):
        return True
    origin = (headers.get("origin") or "").strip().rstrip("/")
    return bool(origin) and origin in allowed_origins()


def resolve_identity(headers: Headers, method: str, public: bool) -> Tuple[Identity, Optional[str]]:
    """Identity of a request in mode ``on`` and, for a session cookie past half its life, a fresh token to set.

    Bearer first, then the cookie (with the CSRF rule on writes). Raises ``AuthError`` (401/403); on a public path an
    unusable token simply yields no identity, so a stale cookie never blocks the login page.
    """
    from src.database.init import get_unscoped_session

    authorization = headers.get("authorization") or ""
    bearer = authorization[7:].strip() if authorization.lower().startswith("bearer ") else None
    cookie = None if public else _cookie_value(headers, SESSION_COOKIE)  # login/status never read the cookie
    token = bearer or cookie
    if not token:
        return ANONYMOUS, None
    session = get_unscoped_session()
    try:
        try:
            identity = AuthService(session).identify(token)
        except AuthError:
            if public:
                return ANONYMOUS, None
            raise
    finally:
        session.close()
    if identity.is_service and identity.user_id is None:
        # the gateway acting for a workspace (sub "gateway") may name the user it writes for
        attributed = (headers.get("x-user-id") or "").strip()
        if attributed and len(attributed) <= USER_ID_PATTERN_MAX:
            identity = Identity(attributed, "service", token=identity.token, claims=identity.claims, trusted=True)
    renew = None
    if bearer is None:  # cookie-authenticated
        if method not in SAFE_METHODS and not _csrf_ok(headers):
            raise AuthError(403, "Cross-site request refused")
        claims = identity.claims
        if claims is not None and claims.kind == "session" and claims.remaining() < claims.lifetime / 2:
            from src.auth import tokens

            renew = tokens.issue(claims.sub, "session", session_days() * 86400, ver=claims.ver)
    return identity, renew


def legacy_identity(headers: Headers) -> Identity:
    """Mode ``off``: the client-side ``X-User-Id`` of today, or nobody."""
    user_id = (headers.get("x-user-id") or "").strip()
    if not user_id or len(user_id) > USER_ID_PATTERN_MAX:
        return ANONYMOUS
    return Identity(user_id, "legacy")


class AuthMiddleware:
    def __init__(self, app: Any) -> None:
        self.app = app

    async def __call__(self, scope: dict, receive: Any, send: Any) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        headers = Headers(scope=scope)
        method = scope.get("method", "GET")
        path = scope.get("path", "")
        state = scope.setdefault("state", {})
        if method == "OPTIONS" or auth_mode() == "off":
            state["identity"] = legacy_identity(headers) if method != "OPTIONS" else ANONYMOUS
            await self.app(scope, receive, send)
            return

        public = path in PUBLIC_PATHS or path.startswith("/docs/")
        try:
            identity, renew = await anyio.to_thread.run_sync(resolve_identity, headers, method, public)
        except AuthError as e:
            await _json_response(send, e.status_code, e.detail)
            return
        if not identity.authenticated and not public:
            await _json_response(send, 401, "Authentication required")
            return
        state["identity"] = identity

        if renew is None:
            await self.app(scope, receive, send)
            return

        cookie_header = _set_cookie_header(renew, cookie_secure(request_is_https(scope, headers)))

        async def send_with_cookie(message: dict) -> None:
            if message["type"] == "http.response.start":
                message = {**message, "headers": list(message.get("headers") or []) + [cookie_header]}
            await send(message)

        await self.app(scope, receive, send_with_cookie)


def _set_cookie_header(token: str, secure: bool) -> Tuple[bytes, bytes]:
    probe = Response()
    set_session_cookie(probe, token, secure)
    return (b"set-cookie", probe.headers["set-cookie"].encode("latin-1"))


async def _json_response(send: Any, status: int, detail: str) -> None:
    body = json.dumps({"detail": detail}).encode()
    await send({
        "type": "http.response.start",
        "status": status,
        "headers": [(b"content-type", b"application/json"), (b"content-length", str(len(body)).encode())],
    })
    await send({"type": "http.response.body", "body": body})
