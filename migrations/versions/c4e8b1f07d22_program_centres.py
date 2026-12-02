"""program centres: centre location, centre on payment phases and expenses

Revision ID: c4e8b1f07d22
Revises: a7c3d9e21b40
Create Date: 2026-11-22

"""
from alembic import op
import sqlalchemy as sa


revision = 'c4e8b1f07d22'
down_revision = 'a7c3d9e21b40'
branch_labels = None
depends_on = None


def upgrade():
    op.add_column('workshop_sections', sa.Column('location', sa.Text(), nullable=True))
    op.add_column('payment_phases', sa.Column('section_id', sa.UUID(), nullable=True))
    op.create_foreign_key(op.f('fk_payment_phases_section_id_workshop_sections'), 'payment_phases',
                          'workshop_sections', ['section_id'], ['id'])
    op.add_column('expenses', sa.Column('section_id', sa.UUID(), nullable=True))
    op.create_foreign_key(op.f('fk_expenses_section_id_workshop_sections'), 'expenses',
                          'workshop_sections', ['section_id'], ['id'])
    op.create_index(op.f('ix_expenses_section_id'), 'expenses', ['section_id'], unique=False)


def downgrade():
    op.drop_index(op.f('ix_expenses_section_id'), table_name='expenses')
    op.drop_constraint(op.f('fk_expenses_section_id_workshop_sections'), 'expenses', type_='foreignkey')
    op.drop_column('expenses', 'section_id')
    op.drop_constraint(op.f('fk_payment_phases_section_id_workshop_sections'), 'payment_phases', type_='foreignkey')
    op.drop_column('payment_phases', 'section_id')
    op.drop_column('workshop_sections', 'location')
