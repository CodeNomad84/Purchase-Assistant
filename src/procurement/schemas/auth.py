import uuid
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict


class _Out(BaseModel):
    model_config = ConfigDict(extra="forbid")


class OrganizationChoice(_Out):
    id: uuid.UUID
    name: str


class SessionUser(_Out):
    email: str
    display_name: str


class AuthSessionOut(_Out):
    """What the browser may know about its own session. ``csrf_token`` is only present for the
    session's owner and must accompany every state-changing request."""

    authenticated: bool
    auth_mode: Literal["session", "development", "none"]
    login_available: bool
    dev_auth_enabled: bool
    user: SessionUser | None = None
    is_platform_admin: bool = False
    organization: OrganizationChoice | None = None
    organizations: list[OrganizationChoice] = []
    needs_organization: bool = False
    csrf_token: str | None = None
    expires_at: datetime | None = None


class SelectOrganization(BaseModel):
    model_config = ConfigDict(extra="forbid")
    organization_id: uuid.UUID


class LogoutOut(_Out):
    end_session_url: str | None = None
