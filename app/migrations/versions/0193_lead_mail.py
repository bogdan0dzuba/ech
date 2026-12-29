"""Почта в заявке бесплатной диагностики (Refs #626, #202; echo_api.lead_mail).

Новая пустая таблица, прежний код о ней не знает. Строку удаляет каскад вместе с отчетом, а при отзыве, по сроку и
при замене заявки та же функция, что стирает историю переговоров: и после отката релиза почта заявку не переживет.
Выкат ручной: замена функции это SQL текстом.

Revision ID: 0193
Revises: 0191
Create Date: 2026-12-30
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = '0193'
down_revision: Union[str, Sequence[str], None] = '0191'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


ERASE = """
    CREATE OR REPLACE FUNCTION erase_audit_lead_history() RETURNS trigger LANGUAGE plpgsql AS $$
    BEGIN
        DELETE FROM finance.lead_credit WHERE report_id = OLD.id;
        DELETE FROM audit_proposal WHERE audit_report_id = OLD.id;
        DELETE FROM sales_event WHERE report_id = OLD.id;
        DELETE FROM sales_note WHERE report_id = OLD.id;%s
        RETURN NEW;
    END;
    $$
"""


def upgrade() -> None:
    op.create_table(
        'audit_mail',
        sa.Column('id', sa.Uuid(), nullable=False),
        sa.Column('report_id', sa.Uuid(), nullable=False),
        sa.Column('email_enc', sa.LargeBinary(), nullable=False),
        sa.Column('state', sa.String(length=8), nullable=False),
        sa.Column('news_version', sa.String(length=32), nullable=True),
        sa.Column('confirmed_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('stopped_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("state IN ('unknown', 'sent', 'failed', 'limited')", name='ck_audit_mail_state'),
        sa.CheckConstraint('news_version IS NOT NULL OR (confirmed_at IS NULL AND stopped_at IS NULL)',
                           name='ck_audit_mail_news'),
        sa.ForeignKeyConstraint(['report_id'], ['audit_report.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('report_id'),
    )
    op.execute(ERASE % "\n        DELETE FROM audit_mail WHERE report_id = OLD.id;")


def downgrade() -> None:
    op.execute(ERASE % "")
    op.drop_table('audit_mail')
