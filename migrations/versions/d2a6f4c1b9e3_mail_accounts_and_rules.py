"""mail accounts (Brevo), automatic-email switches, richer email log

Revision ID: d2a6f4c1b9e3
Revises: 0f00499afc75
Create Date: 2026-12-02

"""
from alembic import op
import sqlalchemy as sa


revision = 'd2a6f4c1b9e3'
down_revision = '0f00499afc75'
branch_labels = None
depends_on = None

OLD_KINDS = "('invoice', 'payslip', 'welcome', 'agreement', 'feedback', 'custom')"
NEW_KINDS = ("('invoice', 'payslip', 'welcome', 'agreement', 'feedback', 'custom', 'invite', 'registration', "
             "'certificate', 'task', 'meeting', 'assignment', 'notification', 'reminder', 'account')")


def upgrade():
    op.create_table('mail_accounts',
    sa.Column('label', sa.Text(), nullable=False),
    sa.Column('from_name', sa.Text(), nullable=False),
    sa.Column('from_email', sa.Text(), nullable=False),
    sa.Column('smtp_host', sa.Text(), server_default='smtp-relay.brevo.com', nullable=False),
    sa.Column('smtp_port', sa.Integer(), server_default='587', nullable=False),
    sa.Column('smtp_username', sa.Text(), nullable=False),
    sa.Column('smtp_password_enc', sa.LargeBinary(), nullable=True),
    sa.Column('daily_limit', sa.Integer(), server_default='300', nullable=False),
    sa.Column('is_default', sa.Boolean(), server_default=sa.false(), nullable=False),
    sa.Column('is_active', sa.Boolean(), server_default=sa.true(), nullable=False),
    sa.Column('id', sa.UUID(), server_default=sa.text('gen_random_uuid()'), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('created_by', sa.UUID(), nullable=True),
    sa.Column('updated_by', sa.UUID(), nullable=True),
    sa.CheckConstraint('daily_limit > 0', name=op.f('ck_mail_accounts_daily_limit_positive')),
    sa.ForeignKeyConstraint(['created_by'], ['users.id'], name=op.f('fk_mail_accounts_created_by_users')),
    sa.ForeignKeyConstraint(['updated_by'], ['users.id'], name=op.f('fk_mail_accounts_updated_by_users')),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_mail_accounts')),
    sa.UniqueConstraint('from_email', name=op.f('uq_mail_accounts_from_email')),
    )
    op.create_index('ux_mail_accounts_default', 'mail_accounts', ['is_default'], unique=True,
                    postgresql_where=sa.text('is_default'))

    op.create_table('mail_rules',
    sa.Column('code', sa.Text(), nullable=False),
    sa.Column('enabled', sa.Boolean(), server_default=sa.true(), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('updated_by', sa.UUID(), nullable=True),
    sa.ForeignKeyConstraint(['updated_by'], ['users.id'], name=op.f('fk_mail_rules_updated_by_users')),
    sa.PrimaryKeyConstraint('code', name=op.f('pk_mail_rules')),
    )

    op.add_column('email_messages', sa.Column('trigger', sa.Text(), server_default='manual', nullable=False))
    op.add_column('email_messages', sa.Column('category', sa.Text(), nullable=True))
    op.add_column('email_messages', sa.Column('account_id', sa.UUID(), nullable=True))
    op.add_column('email_messages', sa.Column('from_addr', sa.Text(), nullable=True))
    op.create_foreign_key(op.f('fk_email_messages_account_id_mail_accounts'), 'email_messages', 'mail_accounts',
                          ['account_id'], ['id'])
    op.drop_constraint(op.f('ck_email_messages_kind_valid'), 'email_messages', type_='check')
    op.drop_constraint(op.f('ck_email_messages_status_valid'), 'email_messages', type_='check')
    op.create_check_constraint(op.f('ck_email_messages_kind_valid'), 'email_messages', f"kind IN {NEW_KINDS}")
    op.create_check_constraint(op.f('ck_email_messages_status_valid'), 'email_messages',
                               "status IN ('sent', 'failed', 'skipped')")
    op.create_check_constraint(op.f('ck_email_messages_trigger_valid'), 'email_messages', "trigger IN ('manual', 'auto')")
    op.create_index('ix_email_messages_sent_at', 'email_messages', ['sent_at'])
    op.create_index('ix_email_messages_account_day', 'email_messages', ['account_id', 'sent_at'])


def downgrade():
    op.drop_index('ix_email_messages_account_day', table_name='email_messages')
    op.drop_index('ix_email_messages_sent_at', table_name='email_messages')
    op.drop_constraint(op.f('ck_email_messages_trigger_valid'), 'email_messages', type_='check')
    op.drop_constraint(op.f('ck_email_messages_status_valid'), 'email_messages', type_='check')
    op.drop_constraint(op.f('ck_email_messages_kind_valid'), 'email_messages', type_='check')
    op.execute("DELETE FROM email_messages WHERE status = 'skipped' OR kind NOT IN " + OLD_KINDS)
    op.create_check_constraint(op.f('ck_email_messages_kind_valid'), 'email_messages', f"kind IN {OLD_KINDS}")
    op.create_check_constraint(op.f('ck_email_messages_status_valid'), 'email_messages', "status IN ('sent', 'failed')")
    op.drop_constraint(op.f('fk_email_messages_account_id_mail_accounts'), 'email_messages', type_='foreignkey')
    for col in ('from_addr', 'account_id', 'category', 'trigger'):
        op.drop_column('email_messages', col)
    op.drop_table('mail_rules')
    op.drop_index('ux_mail_accounts_default', table_name='mail_accounts')
    op.drop_table('mail_accounts')
