"""Organization and platform administration payloads."""

import uuid
from datetime import datetime
from typing import Annotated, Literal

from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    model_validator,
)

from procurement.core.passwords import MAX_LENGTH, MIN_LENGTH, validate_password_policy
from procurement.models.enums import MembershipStatus, OrganizationStatus
from procurement.schemas.common import InputModel

PASSWORD_MIN_LENGTH = MIN_LENGTH
PASSWORD_MAX_LENGTH = MAX_LENGTH

Email = Annotated[
    str,
    StringConstraints(
        strip_whitespace=True,
        to_lower=True,
        max_length=320,
        pattern=r"^[^@\s]+@[^@\s]+\.[^@\s]+$",
    ),
]
DisplayName = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
ShortText = Annotated[str, StringConstraints(strip_whitespace=True, max_length=200)]
#: Same policy the frontend form mirrors (see ``frontend/src/lib/password.ts``).
Password = Annotated[
    str,
    Field(min_length=PASSWORD_MIN_LENGTH, max_length=PASSWORD_MAX_LENGTH),
    AfterValidator(validate_password_policy),
]


class _Out(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class RoleRef(_Out):
    id: uuid.UUID
    name: str


class RoleOut(_Out):
    id: uuid.UUID
    name: str
    description: str | None
    template_key: str | None
    permissions: list[str]
    member_count: int


class MemberOut(_Out):
    user_id: uuid.UUID
    email: str
    display_name: str
    status: MembershipStatus
    job_title: str | None
    department: str | None
    roles: list[RoleRef]
    signed_in_before: bool  # identity linked, i.e. the person has completed a login
    created_at: datetime
    deactivated_at: datetime | None


class InviteMember(InputModel):
    email: Email
    display_name: DisplayName
    job_title: ShortText | None = None
    department: ShortText | None = None
    role_ids: list[uuid.UUID] = Field(default_factory=list, max_length=20)


class UpdateMemberProfile(InputModel):
    job_title: ShortText | None = None
    department: ShortText | None = None


class AssignRole(InputModel):
    role_id: uuid.UUID


class PermissionSummary(_Out):
    code: str
    description: str | None


class RolesOverview(_Out):
    roles: list[RoleOut]
    permissions: list[PermissionSummary]


# ----------------------------------------------------------------------------- platform
class ProvisionOrganization(InputModel):
    name: DisplayName
    slug: Annotated[str, StringConstraints(pattern=r"^[a-z0-9][a-z0-9-]*$", max_length=63)]
    first_admin_email: Email
    first_admin_name: DisplayName
    #: Optional: when omitted the server generates a temporary password (and returns it once).
    first_admin_password: Password | None = None


class ProvisionAdmin(InputModel):
    email: Email
    display_name: DisplayName
    #: Optional: when omitted the server generates a temporary password (and returns it once).
    password: Password | None = None


class SetOrganizationStatus(InputModel):
    status: OrganizationStatus


class ResetAdminPassword(InputModel):
    """Reset a tenant administrator's password.

    ``temporary`` sets a new password immediately; ``link`` issues a single-use, expiring URL the
    administrator redeems themselves, so the plaintext password never leaves their browser.
    """

    email: Email | None = None  # required when the organization has more than one admin
    mode: Literal["temporary", "link"] = "temporary"
    password: Password | None = None  # only with mode=temporary; omitted = server-generated

    @model_validator(mode="after")
    def _password_only_for_temporary(self) -> "ResetAdminPassword":
        if self.mode == "link" and self.password is not None:
            raise ValueError("A password can only be supplied with mode=temporary")
        return self


class PlatformOrganizationOut(_Out):
    """Deliberately metadata only: no commercial data is reachable from the platform API."""

    id: uuid.UUID
    name: str
    slug: str
    status: OrganizationStatus
    active_members: int
    active_admins: int
    created_at: datetime


class ProvisionedOrganizationOut(PlatformOrganizationOut):
    #: Present exactly once, only when the server generated the first administrator password.
    initial_admin_password: str | None = None


class PlatformAdminOut(_Out):
    user_id: uuid.UUID
    email: str
    display_name: str
    signed_in_before: bool


class AdminPasswordResetOut(_Out):
    mode: Literal["temporary", "link"]
    email: str
    temporary_password: str | None = None
    reset_url: str | None = None
    expires_at: datetime | None = None


class BackupOut(_Out):
    filename: str
    size_bytes: int
    created_at: datetime
