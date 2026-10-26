"""quotation management

Additive only: two nullable columns, one CHECK and one partial unique index. Existing quotes and
the immutable revisions are untouched (rows keep NULL for the new fields). The append-only trigger
on quote_revisions guards UPDATE/DELETE of rows, not the table definition.

Revision ID: 0008
Revises: 0007
Create Date: 2026-10-26 09:00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0008"
down_revision: str | None = "0007"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("quotes", sa.Column("quotation_reference", sa.String(length=100), nullable=True))
    op.create_check_constraint(
        op.f("ck_quotes_quotation_reference_not_blank"),
        "quotes",
        "quotation_reference IS NULL OR length(trim(quotation_reference)) > 0",
    )
    op.execute(
        "CREATE UNIQUE INDEX uq_quotes_org_supplier_reference ON quotes "
        "(organization_id, supplier_id, lower(quotation_reference)) "
        "WHERE quotation_reference IS NOT NULL"
    )
    op.add_column("quote_revisions", sa.Column("quoted_on", sa.Date(), nullable=True))
    op.create_check_constraint(
        op.f("ck_quote_revisions_validity_not_before_quote_date"),
        "quote_revisions",
        "quoted_on IS NULL OR valid_until IS NULL OR valid_until >= quoted_on",
    )


def downgrade() -> None:
    op.drop_constraint(
        op.f("ck_quote_revisions_validity_not_before_quote_date"), "quote_revisions", type_="check"
    )
    op.drop_column("quote_revisions", "quoted_on")
    op.execute("DROP INDEX uq_quotes_org_supplier_reference")
    op.drop_constraint(op.f("ck_quotes_quotation_reference_not_blank"), "quotes", type_="check")
    op.drop_column("quotes", "quotation_reference")
