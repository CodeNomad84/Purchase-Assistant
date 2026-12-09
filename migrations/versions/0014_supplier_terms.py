"""supplier commercial standing, payment terms and Incoterms

Additive and reversible. Four nullable/defaulted columns on ``suppliers``, so every existing row
keeps working and nobody is silently marked trusted:

* ``is_trusted`` - the organization has vetted this supplier. Defaults to false.
* ``credit_rating`` - A+/A/B/C or NULL. A CHECK constraint enforces the vocabulary, so a typo
  cannot enter through any code path.
* ``payment_terms`` - free text of what the supplier normally offers (e.g. "Net 30").
* ``incoterms`` - the delivery rule the supplier normally quotes under (EXW/FOB/CIF/DPU), CHECKed.

Nothing here is derived from search results or AI: these are facts a buyer records.

Revision ID: 0014
Revises: 0013
Create Date: 2026-12-08 00:00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0014"
down_revision: str | None = "0013"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "suppliers",
        sa.Column("is_trusted", sa.Boolean(), server_default=sa.text("false"), nullable=False),
    )
    op.add_column("suppliers", sa.Column("credit_rating", sa.String(length=2), nullable=True))
    op.add_column("suppliers", sa.Column("payment_terms", sa.String(length=200), nullable=True))
    op.add_column("suppliers", sa.Column("incoterms", sa.String(length=3), nullable=True))
    op.create_check_constraint(
        "credit_rating",
        "suppliers",
        "credit_rating IS NULL OR credit_rating IN ('A+', 'A', 'B', 'C')",
    )
    op.create_check_constraint(
        "incoterms", "suppliers", "incoterms IS NULL OR incoterms IN ('EXW', 'FOB', 'CIF', 'DPU')"
    )


def downgrade() -> None:
    op.drop_constraint(op.f("ck_suppliers_incoterms"), "suppliers", type_="check")
    op.drop_constraint(op.f("ck_suppliers_credit_rating"), "suppliers", type_="check")
    op.drop_column("suppliers", "incoterms")
    op.drop_column("suppliers", "payment_terms")
    op.drop_column("suppliers", "credit_rating")
    op.drop_column("suppliers", "is_trusted")
