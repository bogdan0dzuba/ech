"""Бесплатный аудит по адресу сайта на лендинге: отчеты, заявки (контакт и согласие), счетчики лимитов (решение 55).

Только расширяющая: две новые таблицы, существующие не меняются, старый код их не читает. Контакт посетителя в
audit_report.contact_enc лежит зашифрованным (crypto.py). Сбор контактов на сервере выключен, пока не задана версия
текста согласия (ECHO_AUDIT_CONSENT_VERSION или настройка audit_consent_version). На проде не применять до копии
вне сервера и проверки восстановления (#18).

Revision ID: 0013
Revises: 0012
Create Date: 2026-12-09
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = '0013'
down_revision: Union[str, Sequence[str], None] = '0012'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table('audit_hit',
    sa.Column('id', sa.BigInteger(), autoincrement=True, nullable=False),
    sa.Column('kind', sa.String(length=12), nullable=False),
    sa.Column('subject', sa.String(length=64), nullable=False),
    sa.Column('at', sa.DateTime(timezone=True), nullable=False),
    sa.PrimaryKeyConstraint('id')
    )
    op.create_index('ix_audit_hit_at', 'audit_hit', ['at'], unique=False)
    op.create_index('ix_audit_hit_subject', 'audit_hit', ['kind', 'subject', 'at'], unique=False)
    op.create_table('audit_report',
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('key_sha256', sa.String(length=64), nullable=False),
    sa.Column('host', sa.String(length=255), nullable=False),
    sa.Column('url', sa.String(length=300), nullable=False),
    sa.Column('status', sa.String(length=10), server_default='queued', nullable=False),
    sa.Column('site_status', sa.String(length=16), nullable=True),
    sa.Column('result', sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), 'postgresql'), nullable=True),
    sa.Column('checked_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('error_code', sa.String(length=16), nullable=True),
    sa.Column('copied_from', sa.Uuid(), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('finished_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('contact_kind', sa.String(length=8), nullable=True),
    sa.Column('contact_enc', sa.LargeBinary(), nullable=True),
    sa.Column('consent_version', sa.String(length=32), nullable=True),
    sa.Column('lead_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('lead_status', sa.String(length=12), nullable=True),
    sa.Column('client_id', sa.Uuid(), nullable=True),
    sa.Column('claimed_at', sa.DateTime(timezone=True), nullable=True),
    sa.CheckConstraint("contact_kind IS NULL OR contact_kind IN ('telegram', 'phone')",
                       name='ck_audit_report_contact_kind'),
    sa.CheckConstraint("status IN ('queued', 'running', 'done', 'failed')", name='ck_audit_report_status'),
    sa.CheckConstraint('(contact_kind IS NULL) = (contact_enc IS NULL) AND (contact_kind IS NULL) = '
                       '(consent_version IS NULL) AND (contact_kind IS NULL) = (lead_at IS NULL)',
                       name='ck_audit_report_lead_whole'),
    sa.ForeignKeyConstraint(['client_id'], ['client.id'], ondelete='SET NULL'),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('key_sha256', name='uq_audit_report_key')
    )
    op.create_index('ix_audit_report_created', 'audit_report', ['created_at'], unique=False)
    op.create_index('ix_audit_report_host', 'audit_report', ['host', 'finished_at'], unique=False)


def downgrade() -> None:
    op.drop_index('ix_audit_report_host', table_name='audit_report')
    op.drop_index('ix_audit_report_created', table_name='audit_report')
    op.drop_table('audit_report')
    op.drop_index('ix_audit_hit_subject', table_name='audit_hit')
    op.drop_index('ix_audit_hit_at', table_name='audit_hit')
    op.drop_table('audit_hit')
