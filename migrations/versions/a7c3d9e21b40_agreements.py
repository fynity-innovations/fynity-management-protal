"""agreements for engagements and employees

Revision ID: a7c3d9e21b40
Revises: f80ebacb662f
Create Date: 2026-11-22

"""
from alembic import op
import sqlalchemy as sa


revision = 'a7c3d9e21b40'
down_revision = 'f80ebacb662f'
branch_labels = None
depends_on = None


def upgrade():
    op.create_table('agreements',
    sa.Column('entity_type', sa.Text(), nullable=False),
    sa.Column('entity_id', sa.UUID(), nullable=False),
    sa.Column('agreement_no', sa.Text(), nullable=True),
    sa.Column('title', sa.Text(), nullable=True),
    sa.Column('status', sa.Text(), server_default='draft', nullable=False),
    sa.Column('signed_on', sa.Date(), nullable=True),
    sa.Column('valid_from', sa.Date(), nullable=True),
    sa.Column('valid_until', sa.Date(), nullable=True),
    sa.Column('amount', sa.Numeric(precision=14, scale=2), nullable=True),
    sa.Column('payment_terms', sa.Text(), nullable=True),
    sa.Column('terms', sa.Text(), nullable=True),
    sa.Column('notes', sa.Text(), nullable=True),
    sa.Column('file_id', sa.UUID(), nullable=True),
    sa.Column('id', sa.UUID(), server_default=sa.text('gen_random_uuid()'), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('created_by', sa.UUID(), nullable=True),
    sa.Column('updated_by', sa.UUID(), nullable=True),
    sa.CheckConstraint("entity_type IN ('engagement', 'employee')", name=op.f('ck_agreements_entity_type_valid')),
    sa.CheckConstraint("status IN ('draft', 'sent', 'signed', 'expired', 'terminated')", name=op.f('ck_agreements_status_valid')),
    sa.CheckConstraint('amount IS NULL OR amount >= 0', name=op.f('ck_agreements_amount_non_negative')),
    sa.CheckConstraint('valid_until IS NULL OR valid_from IS NULL OR valid_until >= valid_from', name=op.f('ck_agreements_date_order')),
    sa.ForeignKeyConstraint(['file_id'], ['files.id'], name=op.f('fk_agreements_file_id_files')),
    sa.ForeignKeyConstraint(['created_by'], ['users.id'], name=op.f('fk_agreements_created_by_users')),
    sa.ForeignKeyConstraint(['updated_by'], ['users.id'], name=op.f('fk_agreements_updated_by_users')),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_agreements')),
    sa.UniqueConstraint('entity_type', 'entity_id', name='uq_agreements_entity')
    )


def downgrade():
    op.drop_table('agreements')
