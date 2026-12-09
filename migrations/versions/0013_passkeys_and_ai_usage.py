"""passkeys, metered AI usage, and per-organization BYOK

Three additive, reversible changes:

* ``webauthn_credentials`` stores one row per registered passkey. The COSE public key and the
  credential id are base64url text; the private key never leaves the authenticator.
* ``webauthn_challenges`` stores single-use registration/authentication challenges. The row is
  deleted atomically when redeemed, so a challenge is never valid twice.
* ``ai_usage_logs`` records provider-reported token counts per AI call, and ``organizations``
  gains an optional monthly token quota plus encrypted BYOK configuration. No prompt or model
  output is stored.

Existing organizations get ``ai_monthly_token_quota = NULL`` (no platform allowance) and BYOK
disabled, so deploying this revision does not silently enable paid AI calls.

Revision ID: 0013
Revises: 0012
Create Date: 2026-12-04 00:00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0013"
down_revision: str | None = "0012"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("organizations", sa.Column("ai_monthly_token_quota", sa.Integer(), nullable=True))
    op.add_column(
        "organizations",
        sa.Column(
            "ai_byok_enabled", sa.Boolean(), server_default=sa.text("false"), nullable=False
        ),
    )
    op.add_column(
        "organizations", sa.Column("ai_byok_api_base", sa.String(length=500), nullable=True)
    )
    op.add_column(
        "organizations", sa.Column("ai_byok_api_key_encrypted", sa.Text(), nullable=True)
    )
    op.add_column(
        "organizations", sa.Column("ai_byok_model", sa.String(length=120), nullable=True)
    )
    op.add_column(
        "organizations", sa.Column("ai_byok_updated_at", sa.DateTime(timezone=True), nullable=True)
    )

    op.create_table(
        "webauthn_credentials",
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("credential_id", sa.String(length=512), nullable=False),
        sa.Column("public_key", sa.Text(), nullable=False),
        sa.Column("sign_count", sa.Integer(), server_default="0", nullable=False),
        sa.Column("transports", sa.String(length=200), nullable=True),
        sa.Column("label", sa.String(length=100), server_default="Passkey", nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("last_used_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name=op.f("fk_webauthn_credentials_user_id_users"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_webauthn_credentials")),
        sa.UniqueConstraint(
            "credential_id", name=op.f("uq_webauthn_credentials_credential_id")
        ),
    )
    op.create_index(
        "ix_webauthn_credentials_user_id", "webauthn_credentials", ["user_id"]
    )


    op.create_table(
        "webauthn_challenges",
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("challenge", sa.String(length=128), nullable=False),
        sa.Column("purpose", sa.String(length=20), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=True),
        sa.Column("return_to", sa.Text(), server_default="/", nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name=op.f("fk_webauthn_challenges_user_id_users"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_webauthn_challenges")),
        sa.UniqueConstraint("challenge", name=op.f("uq_webauthn_challenges_challenge")),
    )
    op.create_index("ix_webauthn_challenges_user_id", "webauthn_challenges", ["user_id"])
    op.create_index(
        "ix_webauthn_challenges_expires_at", "webauthn_challenges", ["expires_at"]
    )

    op.create_table(
        "ai_usage_logs",
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=True),
        sa.Column("operation", sa.String(length=40), nullable=False),
        sa.Column("provider", sa.String(length=40), nullable=False),
        sa.Column("model", sa.String(length=120), nullable=False),
        sa.Column("key_source", sa.String(length=20), server_default="platform", nullable=False),
        sa.Column("prompt_tokens", sa.Integer(), server_default="0", nullable=False),
        sa.Column("completion_tokens", sa.Integer(), server_default="0", nullable=False),
        sa.Column("total_tokens", sa.Integer(), server_default="0", nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["organization_id"],
            ["organizations.id"],
            name=op.f("fk_ai_usage_logs_organization_id_organizations"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name=op.f("fk_ai_usage_logs_user_id_users"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_ai_usage_logs")),
    )
    op.create_index(
        "ix_ai_usage_logs_organization_id_created_at",
        "ai_usage_logs",
        ["organization_id", "created_at"],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_ai_usage_logs_organization_id_created_at", table_name="ai_usage_logs"
    )
    op.drop_table("ai_usage_logs")
    op.drop_index("ix_webauthn_challenges_expires_at", table_name="webauthn_challenges")
    op.drop_index("ix_webauthn_challenges_user_id", table_name="webauthn_challenges")
    op.drop_table("webauthn_challenges")
    op.drop_index("ix_webauthn_credentials_user_id", table_name="webauthn_credentials")
    op.drop_table("webauthn_credentials")
    op.drop_column("organizations", "ai_byok_updated_at")
    op.drop_column("organizations", "ai_byok_model")
    op.drop_column("organizations", "ai_byok_api_key_encrypted")
    op.drop_column("organizations", "ai_byok_api_base")
    op.drop_column("organizations", "ai_byok_enabled")
    op.drop_column("organizations", "ai_monthly_token_quota")
