from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from src.models.user import UserRole


class LoginRequest(BaseModel):
    """Email is unique per distributor only, so the distributor is required."""

    model_config = ConfigDict(extra="forbid")

    distributor_id: UUID
    email: str = Field(min_length=3, max_length=255)
    # Upper bound limits hashing work per request; no strength rule on login.
    password: str = Field(min_length=1, max_length=128)
    device_info: str | None = Field(default=None, max_length=255)


class RefreshRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    refresh_token: str = Field(min_length=20, max_length=200)
    device_info: str | None = Field(default=None, max_length=255)


class LogoutRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    refresh_token: str = Field(min_length=1, max_length=200)


class ChangePasswordRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    current_password: str = Field(min_length=1, max_length=128)
    # Strength is checked in the service, which knows the user's name and e-mail.
    new_password: str = Field(min_length=1, max_length=128)


class TokenResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    expires_in: int
    access_expires_at: datetime
    refresh_token: str
    refresh_expires_at: datetime


class UserProfile(BaseModel):
    """Never includes password_hash."""

    model_config = ConfigDict(from_attributes=True)

    id: UUID
    distributor_id: UUID
    name: str
    email: str
    role: UserRole
    is_active: bool
    created_at: datetime
    permissions: list[str] = []
