"""rfq lifecycle

Two nullable columns (inquiries.description, line_items.specification) and a wider status CHECK
on inquiries. Existing rows keep their data. Statuses are backfilled so each existing request
reflects the comparison / approval records it already has (those records are not modified), and
every changed row gets an audit_logs entry (action rfq.status_backfilled). Downgrade maps the new
states back to 'open' and drops the two columns (their content is lost; this is a rollback path).

Revision ID: 0009
Revises: 0008
Create Date: 2026-10-26 12:00:00
"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = '0009'
down_revision: str | None = '0008'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

OLD = "('draft', 'imported', 'open', 'closed', 'cancelled')"
NEW = (
    "('draft', 'imported', 'open', 'evaluation', 'approval_pending', 'approved', 'rejected', "
    "'closed', 'cancelled')"
)
CHECK = 'ck_inquiries_inquiry_status'

BACKFILL = """
WITH derived AS (
    SELECT i.id, i.organization_id, i.status AS old_status,
        CASE
            WHEN EXISTS (SELECT 1 FROM approval_requests r JOIN comparisons c
                         ON c.organization_id = r.organization_id AND c.id = r.comparison_id
                         WHERE c.organization_id = i.organization_id AND c.inquiry_id = i.id
                           AND r.status = 'pending') THEN 'approval_pending'
            WHEN (SELECT r.status FROM approval_requests r JOIN comparisons c
                  ON c.organization_id = r.organization_id AND c.id = r.comparison_id
                  WHERE c.organization_id = i.organization_id AND c.inquiry_id = i.id
                    AND r.status IN ('approved', 'rejected')
                  ORDER BY r.created_at DESC LIMIT 1) = 'approved' THEN 'approved'
            WHEN (SELECT r.status FROM approval_requests r JOIN comparisons c
                  ON c.organization_id = r.organization_id AND c.id = r.comparison_id
                  WHERE c.organization_id = i.organization_id AND c.inquiry_id = i.id
                    AND r.status IN ('approved', 'rejected')
                  ORDER BY r.created_at DESC LIMIT 1) = 'rejected' THEN 'rejected'
            WHEN EXISTS (SELECT 1 FROM comparisons c WHERE c.organization_id = i.organization_id
                         AND c.inquiry_id = i.id) THEN 'evaluation'
            WHEN i.status = 'draft' AND EXISTS (SELECT 1 FROM quotes q
                         WHERE q.organization_id = i.organization_id AND q.inquiry_id = i.id)
                 THEN 'open'
        END AS new_status
    FROM inquiries i
    WHERE i.status IN ('draft', 'imported', 'open')
), changed AS (
    UPDATE inquiries i SET status = d.new_status
    FROM derived d
    WHERE d.id = i.id AND d.new_status IS NOT NULL AND d.new_status <> d.old_status
    RETURNING i.id, i.organization_id, d.old_status, d.new_status
)
INSERT INTO audit_logs (organization_id, actor_user_id, action, entity_type, entity_id, details)
SELECT organization_id, NULL, 'rfq.status_backfilled', 'inquiry', id,
       jsonb_build_object('from', old_status, 'to', new_status, 'migration', '0009')
FROM changed
"""


def upgrade() -> None:
    op.add_column('inquiries', sa.Column('description', sa.Text(), nullable=True))
    op.add_column('line_items', sa.Column('specification', sa.Text(), nullable=True))
    op.drop_constraint(op.f(CHECK), 'inquiries', type_='check')
    op.create_check_constraint(op.f(CHECK), 'inquiries', f'status IN {NEW}')
    op.execute(BACKFILL)


def downgrade() -> None:
    op.execute(
        "UPDATE inquiries SET status = 'open' "
        "WHERE status IN ('evaluation', 'approval_pending', 'approved', 'rejected')"
    )
    op.drop_constraint(op.f(CHECK), 'inquiries', type_='check')
    op.create_check_constraint(op.f(CHECK), 'inquiries', f'status IN {OLD}')
    op.drop_column('line_items', 'specification')
    op.drop_column('inquiries', 'description')
