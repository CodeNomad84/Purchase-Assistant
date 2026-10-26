"""Organization and platform administration payloads."""

import uuid
from datetime import datetime
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from procurement.models.enums import MembershipStatus, OrganizationStatus
from procurement.schemas.common import InputModel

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


class ProvisionAdmin(InputModel):
    email: Email
    display_name: DisplayName


class PlatformOrganizationOut(_Out):
    """Deliberately metadata only: no commercial data is reachable from the platform API."""

    id: uuid.UUID
    name: str
    slug: str
    status: OrganizationStatus
    active_members: int
    active_admins: int
    created_at: datetime
