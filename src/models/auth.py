"""Pydantic schemas of the auth routes."""

from typing import List, Optional

from pydantic import BaseModel, Field


class AuthStatus(BaseModel):
    mode: str = Field(..., description="off | on")
    registration: str = Field(..., description="open (no users yet: the first account becomes admin) | invite")
    has_users: bool


class RegisterRequest(BaseModel):
    email: str = Field(..., max_length=255)
    password: str = Field(..., min_length=1, max_length=1024)
    display_name: Optional[str] = Field(default=None, max_length=120)
    invite_code: Optional[str] = Field(default=None, max_length=64)


class LoginRequest(BaseModel):
    email: str = Field(..., max_length=255)
    password: str = Field(..., max_length=1024)


class PasswordChange(BaseModel):
    current_password: str = Field(..., max_length=1024)
    new_password: str = Field(..., max_length=1024)


class UserResponse(BaseModel):
    id: str
    email: str
    display_name: Optional[str] = None
    is_admin: bool
    disabled: bool = False
    created_at: Optional[str] = None
    last_login_at: Optional[str] = None


class InviteCreate(BaseModel):
    email: Optional[str] = Field(default=None, max_length=255)
    expires_days: Optional[int] = Field(default=None, ge=1, le=365)


class InviteResponse(BaseModel):
    code: str
    email: Optional[str] = None
    created_by: str
    created_at: Optional[str] = None
    expires_at: Optional[str] = None
    used_by: Optional[str] = None
    used_at: Optional[str] = None


class TokenCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=120)
    days: int = Field(default=90, ge=1, le=365)


class TokenResponse(BaseModel):
    id: str
    name: str
    created_at: Optional[str] = None
    expires_at: Optional[str] = None
    last_used_at: Optional[str] = None
    revoked_at: Optional[str] = None
    token: Optional[str] = Field(default=None, description="The JWT itself, only in the creation response")


class UserList(BaseModel):
    users: List[UserResponse]
