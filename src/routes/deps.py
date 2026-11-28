"""Request-level dependencies: who is asking and which workspace (project) the request works in.

The identity is resolved once per request by ``src.auth.middleware`` (bearer, session cookie, or in auth mode ``off``
the legacy ``X-User-Id`` header) and read here from ``request.state``.
"""

from typing import Optional

from fastapi import Depends, Header, HTTPException, Request

from src.auth.service import ANONYMOUS, Identity
from src.database.workspaces import default_workspace_id


def current_identity(request: Request) -> Identity:
    return getattr(request.state, "identity", None) or ANONYMOUS


def require_user(identity: Identity = Depends(current_identity)) -> Identity:
    """A logged-in account (not a service token, not the legacy header)."""
    if identity.kind != "user" or not identity.user_id:
        raise HTTPException(status_code=401, detail="Authentication required")
    return identity


def require_admin(identity: Identity = Depends(require_user)) -> Identity:
    if not identity.is_admin:
        raise HTTPException(status_code=403, detail="Administrator only")
    return identity


def require_service(identity: Identity = Depends(current_identity)) -> Identity:
    """System routes (the gateway's scheduler): a service token, or anybody while auth is off."""
    from src.auth.config import auth_enabled

    if auth_enabled() and not identity.is_service:
        raise HTTPException(status_code=403, detail="Service token required")
    return identity


def resolve_workspace_id(
    x_workspace_id: Optional[int] = Header(default=None),
    identity: Identity = Depends(current_identity),
) -> int:
    """``X-Workspace-Id`` if given, else the caller's default workspace.

    A workspace that has an owner is refused unless the caller is that owner (no identity is never the owner); an
    unowned (legacy) one is open to everybody. The gateway's own service token (sub "gateway") passes the check; a
    service token issued for a user is that user.
    """
    from src.database.init import get_unscoped_session
    from src.database.models import Workspace

    session = get_unscoped_session()
    try:
        if x_workspace_id is None:
            return default_workspace_id(session, identity.user_id)
        workspace = session.get(Workspace, x_workspace_id)
        if workspace is None:
            raise HTTPException(status_code=404, detail=f"Workspace {x_workspace_id} not found")
        if workspace.owner_user_id and workspace.owner_user_id != identity.user_id and not identity.trusted:
            raise HTTPException(status_code=403, detail="This workspace belongs to another user")
        return workspace.id
    finally:
        session.close()
