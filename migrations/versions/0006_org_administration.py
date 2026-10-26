"""organization memberships, platform administrators, platform audit

Additive and reversible. Membership (a user's standing in one organization) is separated from role
assignment: existing assignments are backfilled into ``organization_memberships`` (status active),
then a composite foreign key makes every role assignment require a membership. No existing row is
modified or deleted, and no role/permission is added or removed.

Revision ID: 0006
Revises: 0005
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0006"
down_revision: str | None = "0005"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "organization_memberships",
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column(
            "status",
            sa.Enum(
                "active",
                "deactivated",
                name="membership_status",
                native_enum=False,
                create_constraint=False,
                length=32,
            ),
            nullable=False,
        ),
        sa.Column("job_title", sa.String(200), nullable=True),
        sa.Column("department", sa.String(200), nullable=True),
        sa.Column("invited_by_user_id", sa.Uuid(), nullable=True),
        sa.Column("deactivated_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("deactivated_by_user_id", sa.Uuid(), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
        ),
        sa.CheckConstraint(
            "status IN ('active', 'deactivated')",
            name=op.f("ck_organization_memberships_membership_status"),
        ),
        sa.ForeignKeyConstraint(
            ["organization_id"],
            ["organizations.id"],
            name=op.f("fk_organization_memberships_organization_id_organizations"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name=op.f("fk_organization_memberships_user_id_users"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["invited_by_user_id"],
            ["users.id"],
            name=op.f("fk_organization_memberships_invited_by_user_id_users"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["deactivated_by_user_id"],
            ["users.id"],
            name=op.f("fk_organization_memberships_deactivated_by_user_id_users"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_organization_memberships")),
        sa.UniqueConstraint(
            "organization_id", "user_id", name=op.f("uq_organization_memberships_organization_id_user_id")
        ),
    )
    op.create_index(
        "ix_organization_memberships_user_id", "organization_memberships", ["user_id"]
    )
    # Backfill: every existing assignment implies an active membership.
    op.execute(
        """
        INSERT INTO organization_memberships (organization_id, user_id, status, created_at)
        SELECT organization_id, user_id, 'active', min(created_at)
        FROM user_role_assignments GROUP BY organization_id, user_id
        """
    )
    op.create_foreign_key(
        "fk_ura_membership",
        "user_role_assignments",
        "organization_memberships",
        ["organization_id", "user_id"],
        ["organization_id", "user_id"],
    )

    op.add_column("roles", sa.Column("template_key", sa.String(64), nullable=True))
    op.create_index(
        "uq_roles_org_template_key",
        "roles",
        ["organization_id", "template_key"],
        unique=True,
        postgresql_where=sa.text("template_key IS NOT NULL"),
    )

    op.create_table(
        "platform_admins",
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name=op.f("fk_platform_admins_user_id_users"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("user_id", name=op.f("pk_platform_admins")),
    )

    op.create_table(
        "platform_audit_events",
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("actor_user_id", sa.Uuid(), nullable=True),
        sa.Column("action", sa.String(100), nullable=False),
        sa.Column("target_type", sa.String(64), nullable=False),
        sa.Column("target_id", sa.Uuid(), nullable=True),
        sa.Column(
            "details",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default="{}",
            nullable=False,
        ),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
        ),
        sa.ForeignKeyConstraint(
            ["actor_user_id"],
            ["users.id"],
            name=op.f("fk_platform_audit_events_actor_user_id_users"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_platform_audit_events")),
    )
    op.create_index("ix_platform_audit_events_created_at", "platform_audit_events", ["created_at"])
    op.execute(
        "CREATE TRIGGER platform_audit_events_no_update_delete BEFORE UPDATE OR DELETE "
        "ON platform_audit_events FOR EACH ROW EXECUTE FUNCTION forbid_mutation()"
    )
    op.execute(
        "CREATE TRIGGER platform_audit_events_no_truncate BEFORE TRUNCATE "
        "ON platform_audit_events FOR EACH STATEMENT EXECUTE FUNCTION forbid_mutation()"
    )


def downgrade() -> None:
    op.execute("DROP TRIGGER platform_audit_events_no_truncate ON platform_audit_events")
    op.execute("DROP TRIGGER platform_audit_events_no_update_delete ON platform_audit_events")
    op.drop_table("platform_audit_events")
    op.drop_table("platform_admins")
    op.drop_index("uq_roles_org_template_key", table_name="roles")
    op.drop_column("roles", "template_key")
    op.drop_constraint("fk_ura_membership", "user_role_assignments", type_="foreignkey")
    op.drop_table("organization_memberships")
