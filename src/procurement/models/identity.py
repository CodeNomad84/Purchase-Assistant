import json
import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from procurement.db.base import Base, created_at_col, enum_type, updated_at_col, uuid_pk
from procurement.models.enums import MembershipStatus, OrganizationStatus
from procurement.schemas.organization_settings import default_settings_document

INTERNATIONAL_SETTINGS_SQL = "'" + json.dumps(default_settings_document()) + "'::jsonb"


class Organization(Base):
    __tablename__ = "organizations"

    id: Mapped[uuid.UUID] = uuid_pk()
    name: Mapped[str] = mapped_column(String(200))
    slug: Mapped[str] = mapped_column(String(63))
    status: Mapped[OrganizationStatus] = mapped_column(
        enum_type(OrganizationStatus, "organization_status"), default=OrganizationStatus.ACTIVE
    )
    # Versioned settings document (schema: schemas/organization_settings.py). The default is the
    # International profile; ``settings_version`` is the optimistic-concurrency counter.
    settings: Mapped[dict[str, Any]] = mapped_column(
        JSONB, default=default_settings_document, server_default=text(INTERNATIONAL_SETTINGS_SQL)
    )
    settings_version: Mapped[int] = mapped_column(Integer, default=1, server_default="1")
    #: Monthly metered-token allowance shared by the whole organization. NULL = no platform
    #: AI allowance (the organization must bring its own key or AI features stay unavailable).
    ai_monthly_token_quota: Mapped[int | None] = mapped_column(Integer)
    #: Organization "bring your own key" settings. The key is Fernet-encrypted at rest and is
    #: never returned by any API, log, or audit entry.
    ai_byok_enabled: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    ai_byok_api_base: Mapped[str | None] = mapped_column(String(500))
    ai_byok_api_key_encrypted: Mapped[str | None] = mapped_column(Text)
    ai_byok_model: Mapped[str | None] = mapped_column(String(120))
    ai_byok_updated_at: Mapped[datetime | None]
    created_at: Mapped[datetime] = created_at_col()
    updated_at: Mapped[datetime] = updated_at_col()

    __table_args__ = (
        UniqueConstraint("slug"),
        CheckConstraint("slug ~ '^[a-z0-9][a-z0-9-]*$'", name="slug_format"),
    )


class User(Base):
    """Global identity record; authentication is delegated to an external identity provider."""

    __tablename__ = "users"

    id: Mapped[uuid.UUID] = uuid_pk()
    email: Mapped[str] = mapped_column(String(320))
    display_name: Mapped[str] = mapped_column(String(200))
    identity_provider: Mapped[str | None] = mapped_column(String(64))
    external_subject: Mapped[str | None] = mapped_column(String(255))
    is_active: Mapped[bool] = mapped_column(default=True, server_default="true")
    created_at: Mapped[datetime] = created_at_col()
    updated_at: Mapped[datetime] = updated_at_col()

    __table_args__ = (
        UniqueConstraint("email"),
        UniqueConstraint("identity_provider", "external_subject"),
        CheckConstraint("email = lower(email)", name="email_lowercase"),
        CheckConstraint(
            "(identity_provider IS NULL) = (external_subject IS NULL)", name="identity_pair"
        ),
    )


class Permission(Base):
    """Global permission catalogue (e.g. ``quote.approve``)."""

    __tablename__ = "permissions"

    id: Mapped[uuid.UUID] = uuid_pk()
    code: Mapped[str] = mapped_column(String(100))
    description: Mapped[str | None] = mapped_column(Text)

    __table_args__ = (
        UniqueConstraint("code"),
        CheckConstraint("code ~ '^[a-z_]+(\\.[a-z_]+)+$'", name="code_format"),
    )


class Role(Base):
    """Tenant-scoped role: each organization manages its own roles."""

    __tablename__ = "roles"

    id: Mapped[uuid.UUID] = uuid_pk()
    organization_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("organizations.id", ondelete="RESTRICT")
    )
    name: Mapped[str] = mapped_column(String(100))
    description: Mapped[str | None] = mapped_column(Text)
    # Stable key of the catalogue template this role was created from (None for custom roles).
    template_key: Mapped[str | None] = mapped_column(String(64))
    created_at: Mapped[datetime] = created_at_col()

    __table_args__ = (
        UniqueConstraint("organization_id", "name"),
        UniqueConstraint("organization_id", "id"),
        Index(
            "uq_roles_org_template_key",
            "organization_id",
            "template_key",
            unique=True,
            postgresql_where=text("template_key IS NOT NULL"),
        ),
    )


class RolePermission(Base):
    __tablename__ = "role_permissions"

    role_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("roles.id", ondelete="CASCADE"), primary_key=True
    )
    permission_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("permissions.id", ondelete="RESTRICT"), primary_key=True
    )

    __table_args__ = (Index("ix_role_permissions_permission_id", "permission_id"),)


class OrganizationMembership(Base):
    """A user's standing in ONE organization, independent of which roles they hold.

    ``job_title`` and ``department`` are descriptive only: they grant nothing. Permissions come
    from role assignments; approval duties come from approval policies.
    """

    __tablename__ = "organization_memberships"

    id: Mapped[uuid.UUID] = uuid_pk()
    organization_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("organizations.id", ondelete="RESTRICT")
    )
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="RESTRICT"))
    status: Mapped[MembershipStatus] = mapped_column(
        enum_type(MembershipStatus, "membership_status"), default=MembershipStatus.ACTIVE
    )
    job_title: Mapped[str | None] = mapped_column(String(200))
    department: Mapped[str | None] = mapped_column(String(200))
    invited_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="RESTRICT")
    )
    deactivated_at: Mapped[datetime | None]
    deactivated_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="RESTRICT")
    )
    created_at: Mapped[datetime] = created_at_col()
    updated_at: Mapped[datetime] = updated_at_col()

    __table_args__ = (
        UniqueConstraint("organization_id", "user_id"),
        Index("ix_organization_memberships_user_id", "user_id"),
    )


class PlatformAdmin(Base):
    """Platform-level operator. Entirely separate from tenant roles; created only by the audited
    operator CLI, never through an API or an identity-provider claim."""

    __tablename__ = "platform_admins"

    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="RESTRICT"), primary_key=True
    )
    created_at: Mapped[datetime] = created_at_col()


class UserRoleAssignment(Base):
    """Organization membership: a user holds a role *within* one organization.

    The composite FK to ``roles`` guarantees the role belongs to the same organization.
    ``assigned_by_user_id`` is server-managed.
    """

    __tablename__ = "user_role_assignments"

    id: Mapped[uuid.UUID] = uuid_pk()
    organization_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("organizations.id", ondelete="RESTRICT")
    )
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="RESTRICT"))
    role_id: Mapped[uuid.UUID]
    assigned_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="RESTRICT")
    )
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())

    __table_args__ = (
        ForeignKeyConstraint(
            ["organization_id", "role_id"],
            ["roles.organization_id", "roles.id"],
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["organization_id", "user_id"],
            ["organization_memberships.organization_id", "organization_memberships.user_id"],
            name="fk_ura_membership",
        ),
        UniqueConstraint("organization_id", "user_id", "role_id"),
        Index("ix_user_role_assignments_user_id", "user_id"),
    )
