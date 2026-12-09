"""confidentiality flags and requested line items

Three related additions, all reversible:

* ``sales_requests.is_private`` and ``search_caches.is_private`` mark a record as visible to its
  creator and to holders of ``confidential.read_all`` (the executive level) only. Every existing
  row defaults to false, so nothing becomes hidden merely by deploying this revision.
* ``sales_request_items`` holds the customer's requested lines as extracted from an uploaded
  request document; ``sales_request_item_candidates`` links one line to one stored search result.
  The observation itself stays in the immutable search cache - only the link is stored here.
* ``search_cache_results`` gains ``(organization_id, id)`` as a unique key so the candidate table
  can reference a result with an organization-scoped composite foreign key, exactly like the other
  tenant-owned tables.
* every stored organization settings document gains the two new dual-profile keys with the values
  that keep its current behaviour (``second_profile: null``, ``price_denomination: "currency"``),
  so what the API returns is exactly what a fresh default document contains.

Revision ID: 0012
Revises: 0011
Create Date: 2026-12-02 00:00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0012"
down_revision: str | None = "0011"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

RESULTS_UNIQUE = "uq_search_cache_results_organization_id_id"
DUAL_PROFILE_DEFAULTS = '{"second_profile": null, "price_denomination": "currency"}'


def upgrade() -> None:
    op.add_column(
        "sales_requests",
        sa.Column("is_private", sa.Boolean(), server_default=sa.text("false"), nullable=False),
    )
    op.add_column(
        "search_caches",
        sa.Column("is_private", sa.Boolean(), server_default=sa.text("false"), nullable=False),
    )
    # Existing documents keep their behaviour; a missing key would also fall back to these values,
    # but writing them makes the stored document and the API response identical.
    op.execute(
        "UPDATE organizations SET settings = settings || '"
        + DUAL_PROFILE_DEFAULTS
        + "'::jsonb WHERE settings ? 'schema_version'"
    )
    op.create_unique_constraint(
        op.f(RESULTS_UNIQUE), "search_cache_results", ["organization_id", "id"]
    )

    op.create_table(
        "sales_request_items",
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column("sales_request_id", sa.Uuid(), nullable=False),
        sa.Column("source_document_id", sa.Uuid(), nullable=True),
        sa.Column("line_number", sa.Integer(), nullable=False),
        sa.Column("name", sa.String(length=300), nullable=False),
        sa.Column("normalized_name", sa.String(length=300), nullable=False),
        sa.Column("product_code", sa.String(length=100), nullable=True),
        sa.Column("manufacturer", sa.String(length=200), nullable=True),
        sa.Column("model", sa.String(length=200), nullable=True),
        sa.Column("quantity", sa.Numeric(precision=18, scale=6), nullable=True),
        sa.Column("unit", sa.String(length=32), nullable=True),
        sa.Column("search_cache_id", sa.Uuid(), nullable=True),
        sa.Column("searched_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("search_error", sa.String(length=200), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "length(trim(name)) > 0", name=op.f("ck_sales_request_items_name_not_blank")
        ),
        sa.CheckConstraint(
            "line_number >= 1", name=op.f("ck_sales_request_items_line_number_positive")
        ),
        sa.CheckConstraint(
            "quantity IS NULL OR quantity > 0",
            name=op.f("ck_sales_request_items_quantity_positive"),
        ),
        sa.ForeignKeyConstraint(
            ["organization_id", "sales_request_id"],
            ["sales_requests.organization_id", "sales_requests.id"],
            name=op.f("fk_sales_request_items_organization_id_sales_request_id_sales_requests"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["organization_id", "source_document_id"],
            ["source_documents.organization_id", "source_documents.id"],
            name=op.f("fk_sales_request_items_organization_id_source_document_id_source_documents"),
        ),
        sa.ForeignKeyConstraint(
            ["organization_id", "search_cache_id"],
            ["search_caches.organization_id", "search_caches.id"],
            name=op.f("fk_sales_request_items_organization_id_search_cache_id_search_caches"),
        ),
        sa.ForeignKeyConstraint(
            ["organization_id"],
            ["organizations.id"],
            name=op.f("fk_sales_request_items_organization_id_organizations"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_sales_request_items")),
        sa.UniqueConstraint(
            "organization_id", "id", name=op.f("uq_sales_request_items_organization_id_id")
        ),
        sa.UniqueConstraint(
            "organization_id",
            "sales_request_id",
            "line_number",
            name=op.f("uq_sales_request_items_organization_id_sales_request_id_line_number"),
        ),
    )
    op.create_index(
        "ix_sales_request_items_org_request",
        "sales_request_items",
        ["organization_id", "sales_request_id"],
        unique=False,
    )
    op.create_table(
        "sales_request_item_candidates",
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column("sales_request_item_id", sa.Uuid(), nullable=False),
        sa.Column("search_cache_id", sa.Uuid(), nullable=False),
        sa.Column("search_cache_result_id", sa.Uuid(), nullable=False),
        sa.Column("rank", sa.Integer(), server_default=sa.text("1"), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "rank >= 1", name=op.f("ck_sales_request_item_candidates_rank_positive")
        ),
        sa.ForeignKeyConstraint(
            ["organization_id", "sales_request_item_id"],
            ["sales_request_items.organization_id", "sales_request_items.id"],
            name=op.f(
                "fk_sales_request_item_candidates_organization_id_sales_request_item_id_"
                "sales_request_items"
            ),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["organization_id", "search_cache_id"],
            ["search_caches.organization_id", "search_caches.id"],
            name=op.f(
                "fk_sales_request_item_candidates_organization_id_search_cache_id_search_caches"
            ),
        ),
        sa.ForeignKeyConstraint(
            ["organization_id", "search_cache_result_id"],
            ["search_cache_results.organization_id", "search_cache_results.id"],
            name=op.f(
                "fk_sales_request_item_candidates_organization_id_search_cache_result_id_"
                "search_cache_results"
            ),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["organization_id"],
            ["organizations.id"],
            name=op.f("fk_sales_request_item_candidates_organization_id_organizations"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_sales_request_item_candidates")),
        sa.UniqueConstraint(
            "organization_id",
            "id",
            name=op.f("uq_sales_request_item_candidates_organization_id_id"),
        ),
        sa.UniqueConstraint(
            "organization_id",
            "sales_request_item_id",
            "search_cache_result_id",
            name=op.f(
                "uq_sales_request_item_candidates_organization_id_sales_request_item_id_"
                "search_cache_result_id"
            ),
        ),
    )
    op.create_index(
        "ix_sales_request_item_candidates_org_item",
        "sales_request_item_candidates",
        ["organization_id", "sales_request_item_id"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index(
        "ix_sales_request_item_candidates_org_item",
        table_name="sales_request_item_candidates",
    )
    op.drop_table("sales_request_item_candidates")
    op.drop_index("ix_sales_request_items_org_request", table_name="sales_request_items")
    op.drop_table("sales_request_items")
    op.drop_constraint(op.f(RESULTS_UNIQUE), "search_cache_results", type_="unique")
    op.drop_column("search_caches", "is_private")
    op.drop_column("sales_requests", "is_private")
    op.execute(
        "UPDATE organizations SET settings = settings - 'second_profile' - 'price_denomination'"
    )
