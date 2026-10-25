import uuid
from datetime import datetime
from typing import Annotated

from pydantic import BaseModel, ConfigDict, StringConstraints

from procurement.models.enums import OrganizationStatus
from procurement.schemas.common import InputModel, NonBlank

Slug = Annotated[str, StringConstraints(pattern=r"^[a-z0-9][a-z0-9-]*$", max_length=63)]
Email = Annotated[str, StringConstraints(pattern=r"^[^@\s]+@[^@\s]+\.[^@\s]+$", max_length=320)]


class OrganizationCreate(InputModel):
    name: NonBlank
    slug: Slug


class OrganizationRead(BaseModel):
    model_config = ConfigDict(extra="forbid", from_attributes=True, frozen=True)

    id: uuid.UUID
    name: str
    slug: str
    status: OrganizationStatus
    created_at: datetime


class UserCreate(InputModel):
    email: Email
    display_name: NonBlank


class UserRead(BaseModel):
    model_config = ConfigDict(extra="forbid", from_attributes=True, frozen=True)

    id: uuid.UUID
    email: str
    display_name: str
    is_active: bool


class RoleCreate(InputModel):
    name: NonBlank
    description: str | None = None


class RoleAssignmentCreate(InputModel):
    """``assigned_by`` and the organization come from the authenticated context, not the client."""

    user_id: uuid.UUID
    role_id: uuid.UUID
