"""Проверка приема на страницах сайта с контрольной группой (Issue #861, docs/PAGE-TRIALS.md).

Только добавляющая: одна пустая таблица. Прежний код ее не знает и не пишет. Откат удаляет записи проверок; ссылки на
сайтах остаются.

Revision ID: 0115
Revises: 0114
Create Date: 2026-12-22
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = '0115'
down_revision: Union[str, Sequence[str], None] = '0114'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    ts = sa.DateTime(timezone=True)
    op.create_table(
        'page_trial',
        sa.Column('id', sa.Uuid(), nullable=False),
        sa.Column('client_id', sa.Uuid(), nullable=False),
        sa.Column('kind', sa.String(length=8), nullable=False),
        sa.Column('status', sa.String(length=8), nullable=False),
        sa.Column('pages', sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), 'postgresql'),
                  nullable=False),
        sa.Column('started_by', sa.Uuid(), nullable=True),
        sa.Column('started_at', ts, nullable=False),
        sa.Column('apply_until', ts, nullable=False),
        sa.Column('check_from', ts, nullable=True),
        sa.Column('finished_at', ts, nullable=True),
        sa.Column('result', sa.String(length=12), nullable=True),
        sa.Column('reason', sa.String(length=16), nullable=True),
        sa.CheckConstraint("kind IN ('links')", name='ck_page_trial_kind'),
        sa.CheckConstraint("status IN ('running', 'done', 'stopped')", name='ck_page_trial_status'),
        sa.CheckConstraint("result IS NULL OR result IN ('helped', 'worse', 'not_proven', 'no_data')",
                           name='ck_page_trial_result'),
        sa.CheckConstraint("(status = 'done') = (result IS NOT NULL)", name='ck_page_trial_done'),
        sa.CheckConstraint("(status = 'running') = (finished_at IS NULL)", name='ck_page_trial_finished'),
        sa.ForeignKeyConstraint(['client_id'], ['client.id'], ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['started_by'], ['app_user.id'], name='fk_page_trial_started_by', ondelete='SET NULL'),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index('ux_page_trial_running', 'page_trial', ['client_id'], unique=True,
                    postgresql_where=sa.text("status = 'running'"))
    op.create_index('ix_page_trial_client', 'page_trial', ['client_id'])


def downgrade() -> None:
    op.drop_table('page_trial')
