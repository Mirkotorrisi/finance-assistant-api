"""Authentication routes: registration (invite only after the first user), login, sessions, invites, PATs."""

from typing import List

from fastapi import APIRouter, Depends, HTTPException, Request, Response

from src.auth.config import auth_mode, cookie_secure
from src.auth.middleware import clear_session_cookie, request_is_https, set_session_cookie
from src.auth.service import AuthError, AuthService, Identity
from src.models.auth import (
    AuthStatus,
    InviteCreate,
    InviteResponse,
    LoginRequest,
    PasswordChange,
    RegisterRequest,
    TokenCreate,
    TokenResponse,
    UserResponse,
)
from src.routes.deps import current_identity, require_admin, require_user

router = APIRouter(prefix="/api/auth", tags=["auth"])


def get_auth_service():
    from src.database.init import get_unscoped_session

    session = get_unscoped_session()
    try:
        yield AuthService(session)
    finally:
        session.close()


def _guard(call):
    try:
        return call()
    except AuthError as e:
        raise HTTPException(status_code=e.status_code, detail=e.detail)


def _secure(request: Request) -> bool:
    from starlette.datastructures import Headers

    return cookie_secure(request_is_https(request.scope, Headers(scope=request.scope)))


def _require_mode_on() -> None:
    if auth_mode() != "on":
        raise HTTPException(status_code=409, detail="Authentication is disabled (FINANCE_AUTH_MODE=off)")


@router.get("/status", response_model=AuthStatus, summary="Whether login is required and registration is open")
def status(service: AuthService = Depends(get_auth_service)):
    return service.status(auth_mode())


@router.post("/register", response_model=UserResponse, status_code=201, summary="Create an account")
def register(body: RegisterRequest, request: Request, response: Response, service: AuthService = Depends(get_auth_service)):
    """The first account ever becomes the administrator and adopts the projects nobody owns; every later one needs an
    invite code. Logs the new user in (session cookie)."""
    _require_mode_on()
    user = _guard(lambda: service.register(body.email, body.password, body.display_name, body.invite_code))
    set_session_cookie(response, service.session_token(user), _secure(request))
    return user.to_dict()


@router.post("/login", response_model=UserResponse, summary="Log in (sets the session cookie)")
def login(body: LoginRequest, request: Request, response: Response, service: AuthService = Depends(get_auth_service)):
    _require_mode_on()
    ip = request.client.host if request.client else ""
    user = _guard(lambda: service.login(body.email, body.password, ip))
    set_session_cookie(response, service.session_token(user), _secure(request))
    return user.to_dict()


@router.post("/logout", summary="Log out of this browser")
def logout(request: Request, response: Response, identity: Identity = Depends(current_identity)):
    clear_session_cookie(response, _secure(request))
    return {"message": "Logged out"}


@router.post("/logout-all", summary="Log out everywhere (invalidates every session and token)")
def logout_all(request: Request, response: Response, identity: Identity = Depends(require_user), service: AuthService = Depends(get_auth_service)):
    user = _guard(lambda: service.user(identity.user_id))
    service.logout_all(user)
    clear_session_cookie(response, _secure(request))
    return {"message": "Logged out everywhere"}


@router.get("/me", response_model=UserResponse, summary="The logged-in user")
def me(identity: Identity = Depends(current_identity), service: AuthService = Depends(get_auth_service)):
    if auth_mode() != "on":
        raise HTTPException(status_code=404, detail="Authentication is disabled")
    if identity.kind != "user" or not identity.user_id:
        raise HTTPException(status_code=401, detail="Authentication required")
    return _guard(lambda: service.user(identity.user_id)).to_dict()


@router.post("/password", response_model=UserResponse, summary="Change the password (logs out everywhere else)")
def change_password(
    body: PasswordChange, request: Request, response: Response,
    identity: Identity = Depends(require_user), service: AuthService = Depends(get_auth_service),
):
    user = _guard(lambda: service.user(identity.user_id))
    _guard(lambda: service.change_password(user, body.current_password, body.new_password))
    set_session_cookie(response, service.session_token(user), _secure(request))
    return user.to_dict()


# ------------------------------------------------------------------ invites and users (admin)

@router.get("/invites", response_model=List[InviteResponse], summary="List invite codes")
def list_invites(identity: Identity = Depends(require_admin), service: AuthService = Depends(get_auth_service)):
    return service.list_invites()


@router.post("/invites", response_model=InviteResponse, status_code=201, summary="Create an invite code")
def create_invite(body: InviteCreate, identity: Identity = Depends(require_admin), service: AuthService = Depends(get_auth_service)):
    admin = _guard(lambda: service.user(identity.user_id))
    return _guard(lambda: service.create_invite(admin, body.email, body.expires_days)).to_dict()


@router.delete("/invites/{code}", summary="Delete an invite code")
def delete_invite(code: str, identity: Identity = Depends(require_admin), service: AuthService = Depends(get_auth_service)):
    _guard(lambda: service.delete_invite(code))
    return {"message": "Invite deleted"}


@router.get("/users", response_model=List[UserResponse], summary="List the accounts")
def list_users(identity: Identity = Depends(require_admin), service: AuthService = Depends(get_auth_service)):
    return service.list_users()


# ------------------------------------------------------------------ personal access tokens

@router.get("/tokens", response_model=List[TokenResponse], summary="List my personal access tokens")
def list_tokens(identity: Identity = Depends(require_user), service: AuthService = Depends(get_auth_service)):
    user = _guard(lambda: service.user(identity.user_id))
    return service.list_tokens(user)


@router.post("/tokens", response_model=TokenResponse, status_code=201, summary="Create a personal access token")
def create_token(body: TokenCreate, identity: Identity = Depends(require_user), service: AuthService = Depends(get_auth_service)):
    """For the Claude Code plugin (``FINANCE_AUTH_TOKEN``) and scripts. The token is returned once and never stored."""
    user = _guard(lambda: service.user(identity.user_id))
    row, token = _guard(lambda: service.create_token(user, body.name, body.days))
    return {**row.to_dict(), "token": token}


@router.delete("/tokens/{token_id}", summary="Revoke a personal access token")
def revoke_token(token_id: str, identity: Identity = Depends(require_user), service: AuthService = Depends(get_auth_service)):
    user = _guard(lambda: service.user(identity.user_id))
    _guard(lambda: service.revoke_token(user, token_id))
    return {"message": "Token revoked"}
