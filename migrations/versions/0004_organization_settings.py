"""organization settings and operating profiles

Adds a versioned settings document and an optimistic-concurrency counter to organizations, and the
global ``organization.configure`` permission. Existing organizations are backfilled with the
International defaults (their other data is untouched). The permission is NOT granted to any
existing tenant role here: roles are tenant-managed (the demo seed grants it to its manager role).

Revision ID: 0004
Revises: 0003
"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0004"
down_revision: str | None = "0003"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# Frozen copy of the International defaults at the time of this migration (do not import app code).
INTERNATIONAL_DEFAULTS = (
    '{"schema_version": 1, "operating_profile": "international", "language": "en", '
    '"region": "US", "time_zone": "UTC", "default_currency": "USD", "date_format": "locale", '
    '"number_format": "locale", "business_capabilities": '
    '{"sales_enabled": true, "procurement_enabled": true}}'
)
PERMISSION = "organization.configure"


def upgrade() -> None:
    op.add_column(
        "organizations",
        sa.Column(
            "settings",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text(f"'{INTERNATIONAL_DEFAULTS}'::jsonb"),
            nullable=False,
        ),
    )
    op.add_column(
        "organizations",
        sa.Column("settings_version", sa.Integer(), server_default="1", nullable=False),
    )
    op.execute(
        sa.text(
            "INSERT INTO permissions (id, code, description) "
            "VALUES (gen_random_uuid(), :code, :description) ON CONFLICT (code) DO NOTHING"
        ).bindparams(
            code=PERMISSION,
            description="Change organization settings (operating profile, language, currency)",
        )
    )


def downgrade() -> None:
    op.execute(
        sa.text(
            "DELETE FROM role_permissions WHERE permission_id IN "
            "(SELECT id FROM permissions WHERE code = :code)"
        ).bindparams(code=PERMISSION)
    )
    op.execute(sa.text("DELETE FROM permissions WHERE code = :code").bindparams(code=PERMISSION))
    op.drop_column("organizations", "settings_version")
    op.drop_column("organizations", "settings")
