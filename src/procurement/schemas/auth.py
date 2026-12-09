import uuid
from datetime import datetime
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from procurement.schemas.administration import Email, Password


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
    passkey_login_available: bool = False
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


PasskeyLabel = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)
]


class PasskeyOptionsOut(_Out):
    """A WebAuthn challenge id plus the exact options object to pass to the browser API."""

    challenge_id: uuid.UUID
    options: dict[str, Any]


class PasskeyRegistrationIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    challenge_id: uuid.UUID
    credential: dict[str, Any]
    label: PasskeyLabel = "Passkey"


class PasskeyAuthenticationOptionsIn(BaseModel):
    """``email`` is optional: a discoverable credential can be used without naming the account."""

    model_config = ConfigDict(extra="forbid")

    email: Email | None = None
    return_to: Annotated[str, StringConstraints(max_length=500)] | None = None


class PasskeyAuthenticationIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    challenge_id: uuid.UUID
    credential: dict[str, Any]


class PasskeyOut(_Out):
    id: uuid.UUID
    label: str
    created_at: datetime
    last_used_at: datetime | None = None
    transports: list[str] = Field(default_factory=list)


class PasskeyLoginOut(_Out):
    """The cookie is set on this response; the browser only needs the post-login destination."""

    return_to: str


class ResetTokenInfoOut(_Out):
    """What the public reset page may learn from a link before the password is changed."""

    valid: bool
    email: str | None = None
    expires_at: datetime | None = None


class RedeemResetToken(BaseModel):
    model_config = ConfigDict(extra="forbid")

    token: str = Field(min_length=20, max_length=200)
    password: Password


class ResetRedeemedOut(_Out):
    email: str
