"""sales layer (customers, sales requests, customer quotations)

Adds the customer-facing side: customers, sales_requests, customer_quotes and immutable
customer_quote_revisions. Revisions reuse the ``forbid_mutation()`` append-only guard from
migration 0001 so commercial history is never silently overwritten. Downgrade drops the two
triggers and the four tables.

Revision ID: 0010
Revises: 0009
Create Date: 2026-11-10 00:00:00
"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0010"
down_revision: str | None = "0009"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

ORIGINS = ("email", "manual", "internal")
REQUEST_STATUSES = ("draft", "open", "sent", "accepted", "rejected", "closed", "cancelled")
QUOTE_STATUSES = ("draft", "ready", "sent", "accepted", "rejected", "expired", "superseded")


def upgrade() -> None:
    op.create_table(
        "customers",
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column("name", sa.String(length=300), nullable=False),
        sa.Column("normalized_name", sa.String(length=300), nullable=False),
        sa.Column("contact_name", sa.String(length=200), nullable=True),
        sa.Column("email", sa.String(length=320), nullable=True),
        sa.Column("phone", sa.String(length=64), nullable=True),
        sa.Column("country_code", sa.String(length=2), nullable=True),
        sa.Column("currency", sa.String(length=3), nullable=True),
        sa.Column("notes", sa.Text(), nullable=True),
        sa.Column("is_demo", sa.Boolean(), server_default="false", nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint("length(trim(name)) > 0", name=op.f("ck_customers_name_not_blank")),
        sa.CheckConstraint(
            "country_code IS NULL OR country_code ~ '^[A-Z]{2}$'", name=op.f("ck_customers_country_code")
        ),
        sa.CheckConstraint(
            "currency IS NULL OR currency ~ '^[A-Z]{3}$'", name=op.f("ck_customers_currency_format")
        ),
        sa.ForeignKeyConstraint(
            ["organization_id"], ["organizations.id"],
            name=op.f("fk_customers_organization_id_organizations"), ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_customers")),
        sa.UniqueConstraint("organization_id", "id", name=op.f("uq_customers_organization_id_id")),
    )
    op.create_index("ix_customers_org_normalized_name", "customers", ["organization_id", "normalized_name"], unique=False)
    op.create_index("ix_customers_org_email", "customers", ["organization_id", "email"], unique=False)

    op.create_table(
        "sales_requests",
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column("customer_id", sa.Uuid(), nullable=False),
        sa.Column("reference", sa.String(length=100), nullable=False),
        sa.Column("title", sa.String(length=300), nullable=True),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column(
            "origin",
            sa.Enum(*ORIGINS, name="sales_request_origin", native_enum=False, create_constraint=False, length=32),
            nullable=False,
        ),
        sa.Column(
            "status",
            sa.Enum(*REQUEST_STATUSES, name="sales_request_status", native_enum=False, create_constraint=False, length=32),
            nullable=False,
        ),
        sa.Column("version", sa.Integer(), server_default="1", nullable=False),
        sa.Column("currency", sa.String(length=3), nullable=True),
        sa.Column("is_demo", sa.Boolean(), server_default="false", nullable=False),
        sa.Column("created_by_user_id", sa.Uuid(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint("length(trim(reference)) > 0", name=op.f("ck_sales_requests_reference_not_blank")),
        sa.CheckConstraint(
            "currency IS NULL OR currency ~ '^[A-Z]{3}$'", name=op.f("ck_sales_requests_currency_format")
        ),
        sa.CheckConstraint("version >= 1", name=op.f("ck_sales_requests_version_positive")),
        sa.CheckConstraint(f"origin IN {ORIGINS}", name=op.f("ck_sales_requests_sales_request_origin")),
        sa.CheckConstraint(
            f"status IN {REQUEST_STATUSES}", name=op.f("ck_sales_requests_sales_request_status")
        ),
        sa.ForeignKeyConstraint(
            ["organization_id", "customer_id"],
            ["customers.organization_id", "customers.id"],
            name=op.f("fk_sales_requests_organization_id_customer_id_customers"),
        ),
        sa.ForeignKeyConstraint(
            ["organization_id"], ["organizations.id"],
            name=op.f("fk_sales_requests_organization_id_organizations"), ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["created_by_user_id"], ["users.id"],
            name=op.f("fk_sales_requests_created_by_user_id_users"), ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_sales_requests")),
        sa.UniqueConstraint("organization_id", "id", name=op.f("uq_sales_requests_organization_id_id")),
        sa.UniqueConstraint("organization_id", "reference", name=op.f("uq_sales_requests_organization_id_reference")),
    )
    op.create_index("ix_sales_requests_org_customer", "sales_requests", ["organization_id", "customer_id"], unique=False)

    op.create_table(
        "customer_quotes",
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column("sales_request_id", sa.Uuid(), nullable=False),
        sa.Column(
            "status",
            sa.Enum(*QUOTE_STATUSES, name="customer_quote_status", native_enum=False, create_constraint=False, length=32),
            nullable=False,
        ),
        sa.Column("reference", sa.String(length=100), nullable=True),
        sa.Column("version", sa.Integer(), server_default="1", nullable=False),
        sa.Column("created_by_user_id", sa.Uuid(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint(
            "reference IS NULL OR length(trim(reference)) > 0",
            name=op.f("ck_customer_quotes_reference_not_blank"),
        ),
        sa.CheckConstraint("version >= 1", name=op.f("ck_customer_quotes_version_positive")),
        sa.CheckConstraint(
            f"status IN {QUOTE_STATUSES}", name=op.f("ck_customer_quotes_customer_quote_status")
        ),
        sa.ForeignKeyConstraint(
            ["organization_id", "sales_request_id"],
            ["sales_requests.organization_id", "sales_requests.id"],
            name=op.f("fk_customer_quotes_organization_id_sales_request_id_sales_requests"),
        ),
        sa.ForeignKeyConstraint(
            ["organization_id"], ["organizations.id"],
            name=op.f("fk_customer_quotes_organization_id_organizations"), ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["created_by_user_id"], ["users.id"],
            name=op.f("fk_customer_quotes_created_by_user_id_users"), ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_customer_quotes")),
        sa.UniqueConstraint("organization_id", "id", name=op.f("uq_customer_quotes_organization_id_id")),
    )
    op.create_index(
        "uq_customer_quotes_org_request_reference",
        "customer_quotes",
        ["organization_id", "sales_request_id", sa.text("lower(reference)")],
        unique=True,
        postgresql_where="reference IS NOT NULL",
    )
    op.create_index("ix_customer_quotes_org_sales_request", "customer_quotes", ["organization_id", "sales_request_id"], unique=False)

    op.create_table(
        "customer_quote_revisions",
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column("customer_quote_id", sa.Uuid(), nullable=False),
        sa.Column("revision_number", sa.Integer(), nullable=False),
        sa.Column("currency", sa.String(length=3), nullable=False),
        sa.Column("total_amount", sa.Numeric(precision=18, scale=4), nullable=False),
        sa.Column("quoted_on", sa.Date(), nullable=True),
        sa.Column("valid_until", sa.Date(), nullable=True),
        sa.Column("payload", postgresql.JSONB(astext_type=sa.Text()), server_default="{}", nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint("revision_number >= 1", name=op.f("ck_customer_quote_revisions_revision_positive")),
        sa.CheckConstraint("total_amount >= 0", name=op.f("ck_customer_quote_revisions_total_non_negative")),
        sa.CheckConstraint("currency ~ '^[A-Z]{3}$'", name=op.f("ck_customer_quote_revisions_currency_format")),
        sa.CheckConstraint(
            "valid_until IS NULL OR quoted_on IS NULL OR valid_until >= quoted_on",
            name=op.f("ck_customer_quote_revisions_validity_order"),
        ),
        sa.ForeignKeyConstraint(
            ["organization_id", "customer_quote_id"],
            ["customer_quotes.organization_id", "customer_quotes.id"],
            name=op.f("fk_customer_quote_revisions_organization_id_customer_quote_id_customer_quotes"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["organization_id"], ["organizations.id"],
            name=op.f("fk_customer_quote_revisions_organization_id_organizations"), ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_customer_quote_revisions")),
        sa.UniqueConstraint("organization_id", "id", name=op.f("uq_customer_quote_revisions_organization_id_id")),
        sa.UniqueConstraint(
            "organization_id", "customer_quote_id", "revision_number",
            name=op.f("uq_customer_quote_revisions_organization_id_customer_quote_id_revision_number"),
        ),
    )
    op.create_index("ix_customer_quote_revisions_org_quote", "customer_quote_revisions", ["organization_id", "customer_quote_id"], unique=False)

    # Reuses the forbid_mutation() append-only guard created in migration 0001.
    op.execute(
        "CREATE TRIGGER customer_quote_revisions_no_update_delete "
        "BEFORE UPDATE OR DELETE ON customer_quote_revisions "
        "FOR EACH ROW EXECUTE FUNCTION forbid_mutation()"
    )
    op.execute(
        "CREATE TRIGGER customer_quote_revisions_no_truncate "
        "BEFORE TRUNCATE ON customer_quote_revisions "
        "FOR EACH STATEMENT EXECUTE FUNCTION forbid_mutation()"
    )


def downgrade() -> None:
    op.execute("DROP TRIGGER customer_quote_revisions_no_truncate ON customer_quote_revisions")
    op.execute("DROP TRIGGER customer_quote_revisions_no_update_delete ON customer_quote_revisions")
    op.drop_table("customer_quote_revisions")
    op.drop_table("customer_quotes")
    op.drop_table("sales_requests")
    op.drop_table("customers")



