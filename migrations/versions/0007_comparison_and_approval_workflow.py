"""comparison and approval workflow

Additive only (new tables). Approval step decisions are made append-only with the same
forbid_mutation() trigger that protects the audit log. No existing table is altered.

Revision ID: 0007
Revises: 0006
Create Date: 2026-10-26 05:38:38.156352
"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = '0007'
down_revision: str | None = '0006'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table('approval_policies',
    sa.Column('id', sa.Uuid(), server_default=sa.text('gen_random_uuid()'), nullable=False),
    sa.Column('organization_id', sa.Uuid(), nullable=False),
    sa.Column('name', sa.String(length=200), nullable=False),
    sa.Column('is_active', sa.Boolean(), server_default=sa.text('true'), nullable=False),
    sa.Column('block_self_approval', sa.Boolean(), server_default=sa.text('true'), nullable=False),
    sa.Column('steps', postgresql.JSONB(astext_type=sa.Text()), nullable=False),
    sa.Column('version', sa.Integer(), server_default='1', nullable=False),
    sa.Column('updated_by_user_id', sa.Uuid(), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.ForeignKeyConstraint(['organization_id'], ['organizations.id'], name=op.f('fk_approval_policies_organization_id_organizations'), ondelete='RESTRICT'),
    sa.ForeignKeyConstraint(['updated_by_user_id'], ['users.id'], name=op.f('fk_approval_policies_updated_by_user_id_users'), ondelete='RESTRICT'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_approval_policies')),
    sa.UniqueConstraint('organization_id', 'id', name=op.f('uq_approval_policies_organization_id_id'))
    )
    op.create_index('uq_approval_policies_one_active', 'approval_policies', ['organization_id'], unique=True, postgresql_where=sa.text('is_active'))
    op.create_table('comparisons',
    sa.Column('id', sa.Uuid(), server_default=sa.text('gen_random_uuid()'), nullable=False),
    sa.Column('organization_id', sa.Uuid(), nullable=False),
    sa.Column('inquiry_id', sa.Uuid(), nullable=False),
    sa.Column('title', sa.String(length=300), nullable=True),
    sa.Column('status', sa.Enum('draft', 'recommended', name='comparison_status', native_enum=False, create_constraint=False, length=32), nullable=False),
    sa.Column('version', sa.Integer(), server_default='1', nullable=False),
    sa.Column('price_weight', sa.Numeric(precision=6, scale=2), nullable=False),
    sa.Column('lead_time_weight', sa.Numeric(precision=6, scale=2), nullable=False),
    sa.Column('recommended_quote_id', sa.Uuid(), nullable=True),
    sa.Column('recommended_quote_revision_id', sa.Uuid(), nullable=True),
    sa.Column('recommendation_rationale', sa.Text(), nullable=True),
    sa.Column('recommended_by_user_id', sa.Uuid(), nullable=True),
    sa.Column('recommended_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('created_by_user_id', sa.Uuid(), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.CheckConstraint("status IN ('draft', 'recommended')", name=op.f('ck_comparisons_comparison_status')),
    sa.CheckConstraint('(recommended_quote_id IS NULL) = (recommended_quote_revision_id IS NULL) AND (recommended_quote_id IS NULL) = (recommendation_rationale IS NULL) AND (recommended_quote_id IS NULL) = (recommended_by_user_id IS NULL) AND (recommended_quote_id IS NULL) = (recommended_at IS NULL)', name=op.f('ck_comparisons_recommendation_all_or_nothing')),
    sa.CheckConstraint('price_weight + lead_time_weight = 100', name=op.f('ck_comparisons_weights_sum_100')),
    sa.CheckConstraint('price_weight >= 0 AND lead_time_weight >= 0', name=op.f('ck_comparisons_weights_non_negative')),
    sa.CheckConstraint('recommendation_rationale IS NULL OR length(trim(recommendation_rationale)) > 0', name=op.f('ck_comparisons_rationale_not_blank')),
    sa.CheckConstraint('version >= 1', name=op.f('ck_comparisons_version_positive')),
    sa.ForeignKeyConstraint(['created_by_user_id'], ['users.id'], name=op.f('fk_comparisons_created_by_user_id_users'), ondelete='RESTRICT'),
    sa.ForeignKeyConstraint(['organization_id', 'inquiry_id'], ['inquiries.organization_id', 'inquiries.id'], name=op.f('fk_comparisons_organization_id_inquiry_id_inquiries')),
    sa.ForeignKeyConstraint(['organization_id', 'recommended_quote_id'], ['quotes.organization_id', 'quotes.id'], name=op.f('fk_comparisons_organization_id_recommended_quote_id_quotes')),
    sa.ForeignKeyConstraint(['organization_id', 'recommended_quote_revision_id'], ['quote_revisions.organization_id', 'quote_revisions.id'], name=op.f('fk_comparisons_organization_id_recommended_quote_revision_id_quote_revisions')),
    sa.ForeignKeyConstraint(['organization_id'], ['organizations.id'], name=op.f('fk_comparisons_organization_id_organizations'), ondelete='RESTRICT'),
    sa.ForeignKeyConstraint(['recommended_by_user_id'], ['users.id'], name=op.f('fk_comparisons_recommended_by_user_id_users'), ondelete='RESTRICT'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_comparisons')),
    sa.UniqueConstraint('organization_id', 'id', name=op.f('uq_comparisons_organization_id_id'))
    )
    op.create_index('ix_comparisons_org_inquiry', 'comparisons', ['organization_id', 'inquiry_id'], unique=False)
    op.create_table('approval_requests',
    sa.Column('id', sa.Uuid(), server_default=sa.text('gen_random_uuid()'), nullable=False),
    sa.Column('organization_id', sa.Uuid(), nullable=False),
    sa.Column('comparison_id', sa.Uuid(), nullable=False),
    sa.Column('comparison_version', sa.Integer(), nullable=False),
    sa.Column('status', sa.Enum('pending', 'approved', 'rejected', 'changes_requested', 'superseded', name='approval_request_status', native_enum=False, create_constraint=False, length=32), nullable=False),
    sa.Column('payload', postgresql.JSONB(astext_type=sa.Text()), nullable=False),
    sa.Column('payload_sha256', sa.String(length=64), nullable=False),
    sa.Column('policy_version', sa.Integer(), nullable=False),
    sa.Column('block_self_approval', sa.Boolean(), nullable=False),
    sa.Column('requested_by_user_id', sa.Uuid(), nullable=False),
    sa.Column('note', sa.Text(), nullable=True),
    sa.Column('idempotency_key', sa.String(length=100), nullable=True),
    sa.Column('completed_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.CheckConstraint("payload_sha256 ~ '^[0-9a-f]{64}$'", name=op.f('ck_approval_requests_payload_sha256_format')),
    sa.CheckConstraint("status IN ('pending', 'approved', 'rejected', 'changes_requested', 'superseded')", name=op.f('ck_approval_requests_approval_request_status')),
    sa.ForeignKeyConstraint(['organization_id', 'comparison_id'], ['comparisons.organization_id', 'comparisons.id'], name=op.f('fk_approval_requests_organization_id_comparison_id_comparisons')),
    sa.ForeignKeyConstraint(['organization_id'], ['organizations.id'], name=op.f('fk_approval_requests_organization_id_organizations'), ondelete='RESTRICT'),
    sa.ForeignKeyConstraint(['requested_by_user_id'], ['users.id'], name=op.f('fk_approval_requests_requested_by_user_id_users'), ondelete='RESTRICT'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_approval_requests')),
    sa.UniqueConstraint('organization_id', 'id', name=op.f('uq_approval_requests_organization_id_id'))
    )
    op.create_index('ix_approval_requests_org_status', 'approval_requests', ['organization_id', 'status'], unique=False)
    op.create_index('uq_approval_requests_idempotency', 'approval_requests', ['organization_id', 'idempotency_key'], unique=True, postgresql_where=sa.text('idempotency_key IS NOT NULL'))
    op.create_index('uq_approval_requests_one_pending', 'approval_requests', ['organization_id', 'comparison_id'], unique=True, postgresql_where=sa.text("status = 'pending'"))
    op.create_table('comparison_entries',
    sa.Column('id', sa.Uuid(), server_default=sa.text('gen_random_uuid()'), nullable=False),
    sa.Column('organization_id', sa.Uuid(), nullable=False),
    sa.Column('comparison_id', sa.Uuid(), nullable=False),
    sa.Column('quote_id', sa.Uuid(), nullable=False),
    sa.Column('quote_revision_id', sa.Uuid(), nullable=False),
    sa.ForeignKeyConstraint(['organization_id', 'comparison_id'], ['comparisons.organization_id', 'comparisons.id'], name=op.f('fk_comparison_entries_organization_id_comparison_id_comparisons'), ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['organization_id', 'quote_id'], ['quotes.organization_id', 'quotes.id'], name=op.f('fk_comparison_entries_organization_id_quote_id_quotes')),
    sa.ForeignKeyConstraint(['organization_id', 'quote_revision_id'], ['quote_revisions.organization_id', 'quote_revisions.id'], name=op.f('fk_comparison_entries_organization_id_quote_revision_id_quote_revisions')),
    sa.ForeignKeyConstraint(['organization_id'], ['organizations.id'], name=op.f('fk_comparison_entries_organization_id_organizations'), ondelete='RESTRICT'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_comparison_entries')),
    sa.UniqueConstraint('organization_id', 'comparison_id', 'quote_id', name=op.f('uq_comparison_entries_organization_id_comparison_id_quote_id'))
    )
    op.create_table('approval_steps',
    sa.Column('id', sa.Uuid(), server_default=sa.text('gen_random_uuid()'), nullable=False),
    sa.Column('organization_id', sa.Uuid(), nullable=False),
    sa.Column('request_id', sa.Uuid(), nullable=False),
    sa.Column('position', sa.Integer(), nullable=False),
    sa.Column('stage', sa.Integer(), nullable=False),
    sa.Column('name', sa.String(length=200), nullable=False),
    sa.Column('role_id', sa.Uuid(), nullable=False),
    sa.Column('department', sa.String(length=200), nullable=True),
    sa.Column('required_approvals', sa.Integer(), server_default='1', nullable=False),
    sa.Column('status', sa.Enum('waiting', 'active', 'approved', 'closed', name='approval_step_status', native_enum=False, create_constraint=False, length=32), nullable=False),
    sa.CheckConstraint("status IN ('waiting', 'active', 'approved', 'closed')", name=op.f('ck_approval_steps_approval_step_status')),
    sa.CheckConstraint('required_approvals >= 1', name=op.f('ck_approval_steps_required_positive')),
    sa.CheckConstraint('stage >= 1', name=op.f('ck_approval_steps_stage_positive')),
    sa.ForeignKeyConstraint(['organization_id', 'request_id'], ['approval_requests.organization_id', 'approval_requests.id'], name=op.f('fk_approval_steps_organization_id_request_id_approval_requests'), ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['organization_id', 'role_id'], ['roles.organization_id', 'roles.id'], name=op.f('fk_approval_steps_organization_id_role_id_roles')),
    sa.ForeignKeyConstraint(['organization_id'], ['organizations.id'], name=op.f('fk_approval_steps_organization_id_organizations'), ondelete='RESTRICT'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_approval_steps')),
    sa.UniqueConstraint('organization_id', 'id', name=op.f('uq_approval_steps_organization_id_id')),
    sa.UniqueConstraint('organization_id', 'request_id', 'position', name=op.f('uq_approval_steps_organization_id_request_id_position'))
    )
    op.create_table('approval_step_decisions',
    sa.Column('id', sa.Uuid(), server_default=sa.text('gen_random_uuid()'), nullable=False),
    sa.Column('organization_id', sa.Uuid(), nullable=False),
    sa.Column('request_id', sa.Uuid(), nullable=False),
    sa.Column('step_id', sa.Uuid(), nullable=False),
    sa.Column('actor_user_id', sa.Uuid(), nullable=False),
    sa.Column('decision', sa.Enum('approved', 'rejected', 'changes_requested', name='step_decision', native_enum=False, create_constraint=False, length=32), nullable=False),
    sa.Column('comment', sa.Text(), nullable=True),
    sa.Column('payload_sha256', sa.String(length=64), nullable=False),
    sa.Column('decided_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.CheckConstraint("decision = 'approved' OR length(trim(coalesce(comment, ''))) > 0", name=op.f('ck_approval_step_decisions_comment_required_unless_approved')),
    sa.CheckConstraint("decision IN ('approved', 'rejected', 'changes_requested')", name=op.f('ck_approval_step_decisions_step_decision')),
    sa.CheckConstraint("payload_sha256 ~ '^[0-9a-f]{64}$'", name=op.f('ck_approval_step_decisions_payload_sha256_format')),
    sa.ForeignKeyConstraint(['actor_user_id'], ['users.id'], name=op.f('fk_approval_step_decisions_actor_user_id_users'), ondelete='RESTRICT'),
    sa.ForeignKeyConstraint(['organization_id', 'request_id'], ['approval_requests.organization_id', 'approval_requests.id'], name=op.f('fk_approval_step_decisions_organization_id_request_id_approval_requests')),
    sa.ForeignKeyConstraint(['organization_id', 'step_id'], ['approval_steps.organization_id', 'approval_steps.id'], name=op.f('fk_approval_step_decisions_organization_id_step_id_approval_steps')),
    sa.ForeignKeyConstraint(['organization_id'], ['organizations.id'], name=op.f('fk_approval_step_decisions_organization_id_organizations'), ondelete='RESTRICT'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_approval_step_decisions')),
    sa.UniqueConstraint('organization_id', 'step_id', 'actor_user_id', name=op.f('uq_approval_step_decisions_organization_id_step_id_actor_user_id'))
    )
    op.create_index('ix_approval_step_decisions_org_request', 'approval_step_decisions', ['organization_id', 'request_id', 'decided_at'], unique=False)
    op.execute(
        "CREATE TRIGGER approval_step_decisions_no_update_delete BEFORE UPDATE OR DELETE "
        "ON approval_step_decisions FOR EACH ROW EXECUTE FUNCTION forbid_mutation()"
    )
    op.execute(
        "CREATE TRIGGER approval_step_decisions_no_truncate BEFORE TRUNCATE "
        "ON approval_step_decisions FOR EACH STATEMENT EXECUTE FUNCTION forbid_mutation()"
    )


def downgrade() -> None:
    op.execute("DROP TRIGGER approval_step_decisions_no_truncate ON approval_step_decisions")
    op.execute("DROP TRIGGER approval_step_decisions_no_update_delete ON approval_step_decisions")
    op.drop_index('ix_approval_step_decisions_org_request', table_name='approval_step_decisions')
    op.drop_table('approval_step_decisions')
    op.drop_table('approval_steps')
    op.drop_table('comparison_entries')
    op.drop_index('uq_approval_requests_one_pending', table_name='approval_requests', postgresql_where=sa.text("status = 'pending'"))
    op.drop_index('uq_approval_requests_idempotency', table_name='approval_requests', postgresql_where=sa.text('idempotency_key IS NOT NULL'))
    op.drop_index('ix_approval_requests_org_status', table_name='approval_requests')
    op.drop_table('approval_requests')
    op.drop_index('ix_comparisons_org_inquiry', table_name='comparisons')
    op.drop_table('comparisons')
    op.drop_index('uq_approval_policies_one_active', table_name='approval_policies', postgresql_where=sa.text('is_active'))
    op.drop_table('approval_policies')
