"""certificate design templates and certificate email sending

Revision ID: e5b8c2d7a1f4
Revises: d2a6f4c1b9e3
Create Date: 2026-12-02

"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision = 'e5b8c2d7a1f4'
down_revision = 'd2a6f4c1b9e3'
branch_labels = None
depends_on = None


def upgrade():
    op.create_table('cert_templates',
    sa.Column('form_id', sa.UUID(), nullable=False),
    sa.Column('file_id', sa.UUID(), nullable=False),
    sa.Column('preview_file_id', sa.UUID(), nullable=True),
    sa.Column('page_w', sa.Float(), nullable=False),
    sa.Column('page_h', sa.Float(), nullable=False),
    sa.Column('layout', postgresql.JSONB(astext_type=sa.Text()), server_default=sa.text("'{}'::jsonb"), nullable=False),
    sa.Column('email_subject', sa.Text(), nullable=True),
    sa.Column('email_message', sa.Text(), nullable=True),
    sa.Column('id', sa.UUID(), server_default=sa.text('gen_random_uuid()'), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('created_by', sa.UUID(), nullable=True),
    sa.Column('updated_by', sa.UUID(), nullable=True),
    sa.ForeignKeyConstraint(['form_id'], ['reg_forms.id'], name=op.f('fk_cert_templates_form_id_reg_forms')),
    sa.ForeignKeyConstraint(['file_id'], ['files.id'], name=op.f('fk_cert_templates_file_id_files')),
    sa.ForeignKeyConstraint(['preview_file_id'], ['files.id'], name=op.f('fk_cert_templates_preview_file_id_files')),
    sa.ForeignKeyConstraint(['created_by'], ['users.id'], name=op.f('fk_cert_templates_created_by_users')),
    sa.ForeignKeyConstraint(['updated_by'], ['users.id'], name=op.f('fk_cert_templates_updated_by_users')),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_cert_templates')),
    sa.UniqueConstraint('form_id', name=op.f('uq_cert_templates_form_id')),
    )
    op.add_column('certificates', sa.Column('email_status', sa.Text(), server_default='not_sent', nullable=False))
    op.add_column('certificates', sa.Column('email_error', sa.Text(), nullable=True))
    op.add_column('certificates', sa.Column('emailed_at', sa.DateTime(timezone=True), nullable=True))
    op.add_column('certificates', sa.Column('email_to', sa.Text(), nullable=True))
    op.add_column('certificates', sa.Column('send_account_id', sa.UUID(), nullable=True))
    op.add_column('certificates', sa.Column('queued_at', sa.DateTime(timezone=True), nullable=True))
    op.create_foreign_key(op.f('fk_certificates_send_account_id_mail_accounts'), 'certificates', 'mail_accounts',
                          ['send_account_id'], ['id'])
    op.create_check_constraint(op.f('ck_certificates_email_status_valid'), 'certificates',
                               "email_status IN ('not_sent', 'queued', 'sending', 'sent', 'failed')")
    op.create_index('ix_certificates_email_status', 'certificates', ['form_id', 'email_status'])
    op.add_column('email_messages', sa.Column('certificate_id', sa.UUID(), nullable=True))
    op.create_foreign_key(op.f('fk_email_messages_certificate_id_certificates'), 'email_messages', 'certificates',
                          ['certificate_id'], ['id'])
    op.create_index(op.f('ix_email_messages_certificate_id'), 'email_messages', ['certificate_id'])


def downgrade():
    op.drop_index(op.f('ix_email_messages_certificate_id'), table_name='email_messages')
    op.drop_constraint(op.f('fk_email_messages_certificate_id_certificates'), 'email_messages', type_='foreignkey')
    op.drop_column('email_messages', 'certificate_id')
    op.drop_index('ix_certificates_email_status', table_name='certificates')
    op.drop_constraint(op.f('ck_certificates_email_status_valid'), 'certificates', type_='check')
    op.drop_constraint(op.f('fk_certificates_send_account_id_mail_accounts'), 'certificates', type_='foreignkey')
    for col in ('queued_at', 'send_account_id', 'email_to', 'emailed_at', 'email_error', 'email_status'):
        op.drop_column('certificates', col)
    op.drop_table('cert_templates')
