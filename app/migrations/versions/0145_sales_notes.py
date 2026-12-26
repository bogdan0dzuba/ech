"""Заметки по заявке, следующий шаг и откуда пришла заявка (Issue #1671).

Только добавляющая: новая таблица и колонки без значения, прежний код их не читает. Заметки уходят вместе с заявкой:
каскадом при удалении отчета и функцией 0101 при отзыве, сроке хранения или замене контакта.
Откат кода: заметки остаются в базе и стираются по тем же правилам. Обратный переход запрещен, пока есть записи.

Revision ID: 0145
Revises: 0144
Create Date: 2026-12-27
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = '0145'
down_revision: Union[str, Sequence[str], None] = '0144'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

ERASE = """
    CREATE OR REPLACE FUNCTION erase_audit_lead_history() RETURNS trigger LANGUAGE plpgsql AS $$
    BEGIN
        DELETE FROM finance.lead_credit WHERE report_id = OLD.id;
        DELETE FROM audit_proposal WHERE audit_report_id = OLD.id;
        DELETE FROM sales_event WHERE report_id = OLD.id;%s
        RETURN NEW;
    END;
    $$
"""


def upgrade() -> None:
    op.create_table(
        'sales_note',
        sa.Column('id', sa.Uuid(), primary_key=True),
        sa.Column('report_id', sa.Uuid(), sa.ForeignKey('audit_report.id', ondelete='CASCADE'), nullable=False),
        sa.Column('author_id', sa.Uuid(), sa.ForeignKey('app_user.id', ondelete='SET NULL'), nullable=True),
        sa.Column('body_enc', sa.LargeBinary(), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('edited_at', sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index('ix_sales_note_report', 'sales_note', ['report_id', 'created_at'])
    op.add_column('sales_event', sa.Column('step_enc', sa.LargeBinary(), nullable=True))
    op.add_column('sales_event', sa.Column('source', sa.String(12), nullable=True))
    op.execute(ERASE % "\n        DELETE FROM sales_note WHERE report_id = OLD.id;")


def downgrade() -> None:
    op.execute("""
    DO $$ BEGIN
        IF EXISTS (SELECT 1 FROM sales_note)
            OR EXISTS (SELECT 1 FROM sales_event WHERE step_enc IS NOT NULL OR source IS NOT NULL) THEN
            RAISE EXCEPTION 'Есть сохраненные заметки. Сохраните 0145 и выпустите исправление с ее поддержкой';
        END IF;
    END $$
    """)
    op.execute(ERASE % "")
    op.drop_column('sales_event', 'source')
    op.drop_column('sales_event', 'step_enc')
    op.drop_table('sales_note')
