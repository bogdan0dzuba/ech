"""«О компании» с автозаполнением с сайта: пять таблиц (решение 935, docs/COMPANY-PROFILE.md, раздел 5, пакет П0).

Только расширяющая: новые таблицы, существующие не меняются. Что хранится:
- company_profile_run: запуск извлечения сведений с сайта (три последних на клиента и хост);
- company_profile_fact: факт с дословной цитатой, страницей и правилом (только добавление внутри запуска);
- company_profile_draft: черновик, одна строка на клиента; анкету (`brief.data`) не трогает;
- company_profile_change: предложения повторного обхода (добавить, заменить, убрать);
- company_profile_confirm: журнал подтверждений без значений полей.
Все таблицы с client_id и ON DELETE CASCADE от client; запуск привязан к сайту составным ключом (решение 88, миграция
0035: чужой сайт не сослать); ссылки на человека ON DELETE SET NULL, как у brief.updated_by. Данных у таблиц до выката
кода пакетов П1-П2 нет, выключатель ECHO_COMPANY_PROFILE по умолчанию off.

Номер 0090, родитель 0087 (голова main на 18.12.2026). Номер предварительный: в очереди PR #937 с 0088 и автопубликация
с 0089 (веток с миграциями 0088 и 0089 в main еще нет). Перед слиянием номер = следующий после головы main, родитель =
голова main на момент слияния, голова одна (docs/COORDINATION.md, раздел 6).
Откат: таблицы удаляются (данные черновиков и журнала подтверждений теряются, анкета остается).

Revision ID: 0090
Revises: 0087
Create Date: 2026-12-18
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = '0090'
down_revision: Union[str, Sequence[str], None] = '0087'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _json():
    return sa.JSON().with_variant(postgresql.JSONB(), 'postgresql')


def upgrade() -> None:
    op.create_table(
        'company_profile_run',
        sa.Column('id', sa.Uuid(), nullable=False),
        sa.Column('client_id', sa.Uuid(), nullable=False),
        sa.Column('site_id', sa.Uuid(), nullable=False),
        sa.Column('host', sa.String(length=255), nullable=False),
        sa.Column('trigger', sa.String(length=16), nullable=False),
        sa.Column('requested_by', sa.Uuid(), nullable=True),
        sa.Column('status', sa.String(length=16), server_default='queued', nullable=False),
        sa.Column('reason', sa.String(length=64), nullable=True),
        sa.Column('pages_planned', sa.Integer(), server_default='0', nullable=False),
        sa.Column('pages_read', sa.Integer(), server_default='0', nullable=False),
        sa.Column('facts_count', sa.Integer(), server_default='0', nullable=False),
        sa.Column('extractor_version', sa.Integer(), server_default='0', nullable=False),
        sa.Column('started_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('finished_at', sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint("trigger IN ('site_saved', 'start', 'refresh')", name='ck_company_profile_run_trigger'),
        sa.CheckConstraint("status IN ('queued', 'running', 'done', 'partial', 'unavailable', 'skipped', 'failed')",
                           name='ck_company_profile_run_status'),
        sa.ForeignKeyConstraint(['client_id'], ['client.id'], ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['requested_by'], ['app_user.id'], ondelete='SET NULL'),
        sa.ForeignKeyConstraint(['site_id', 'client_id'], ['site.id', 'site.client_id'], ondelete='CASCADE',
                                name='fk_company_profile_run_site'),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('id', 'client_id', name='uq_company_profile_run_id_client'),
    )
    op.create_index('ix_company_profile_run_client', 'company_profile_run', ['client_id', 'host', 'started_at'])

    op.create_table(
        'company_profile_fact',
        sa.Column('id', sa.Uuid(), nullable=False),
        sa.Column('run_id', sa.Uuid(), nullable=False),
        sa.Column('client_id', sa.Uuid(), nullable=False),
        sa.Column('field', sa.String(length=32), nullable=False),
        sa.Column('kind', sa.String(length=24), nullable=False),
        sa.Column('value', sa.String(length=500), nullable=False),
        sa.Column('quote', sa.String(length=700), nullable=False),
        sa.Column('page_path', sa.String(length=500), nullable=False),
        sa.Column('page_title', sa.String(length=200), nullable=True),
        sa.Column('rule', sa.String(length=64), nullable=False),
        sa.Column('sensitive', sa.Boolean(), server_default='false', nullable=False),
        sa.Column('group_key', sa.String(length=200), nullable=True),
        sa.Column('captured_at', sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(['client_id'], ['client.id'], ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['run_id', 'client_id'],
                                ['company_profile_run.id', 'company_profile_run.client_id'], ondelete='CASCADE',
                                name='fk_company_profile_fact_run'),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index('ix_company_profile_fact_run', 'company_profile_fact', ['client_id', 'run_id'])

    op.create_table(
        'company_profile_draft',
        sa.Column('client_id', sa.Uuid(), nullable=False),
        sa.Column('host', sa.String(length=255), nullable=False),
        sa.Column('version', sa.Integer(), server_default='1', nullable=False),
        sa.Column('data', _json(), nullable=False),
        sa.Column('answers', _json(), nullable=False),
        sa.Column('base', _json(), nullable=False),
        sa.Column('first_opened_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('updated_by', sa.Uuid(), nullable=True),
        sa.Column('confirmed_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('confirmed_by', sa.Uuid(), nullable=True),
        sa.ForeignKeyConstraint(['client_id'], ['client.id'], ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['updated_by'], ['app_user.id'], ondelete='SET NULL'),
        sa.ForeignKeyConstraint(['confirmed_by'], ['app_user.id'], ondelete='SET NULL'),
        sa.PrimaryKeyConstraint('client_id'),
    )

    op.create_table(
        'company_profile_change',
        sa.Column('id', sa.Uuid(), nullable=False),
        sa.Column('client_id', sa.Uuid(), nullable=False),
        sa.Column('run_id', sa.Uuid(), nullable=True),  # без внешнего ключа: старый запуск удаляется, снимок остается
        sa.Column('field', sa.String(length=32), nullable=False),
        sa.Column('action', sa.String(length=8), nullable=False),
        sa.Column('item_id', sa.String(length=64), nullable=True),
        sa.Column('old_text', sa.Text(), nullable=True),
        sa.Column('new_text', sa.Text(), nullable=True),
        sa.Column('sources', _json(), nullable=False),
        sa.Column('status', sa.String(length=16), server_default='pending', nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('decided_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('decided_by', sa.Uuid(), nullable=True),
        sa.CheckConstraint("action IN ('add', 'replace', 'remove')", name='ck_company_profile_change_action'),
        sa.CheckConstraint("status IN ('pending', 'accepted', 'rejected', 'superseded')",
                           name='ck_company_profile_change_status'),
        sa.ForeignKeyConstraint(['client_id'], ['client.id'], ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['decided_by'], ['app_user.id'], ondelete='SET NULL'),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index('ix_company_profile_change_client', 'company_profile_change', ['client_id', 'status'])

    op.create_table(
        'company_profile_confirm',
        sa.Column('id', sa.Uuid(), nullable=False),
        sa.Column('client_id', sa.Uuid(), nullable=False),
        sa.Column('user_id', sa.Uuid(), nullable=True),
        sa.Column('confirmed_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('fields', _json(), nullable=False),
        sa.Column('brief_sha_before', sa.String(length=64), nullable=True),
        sa.Column('brief_sha_after', sa.String(length=64), nullable=True),
        sa.Column('sources', _json(), nullable=False),
        sa.Column('answers_hash', sa.String(length=64), nullable=True),
        sa.ForeignKeyConstraint(['client_id'], ['client.id'], ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['user_id'], ['app_user.id'], ondelete='SET NULL'),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index('ix_company_profile_confirm_client', 'company_profile_confirm', ['client_id', 'confirmed_at'])


def downgrade() -> None:
    op.drop_index('ix_company_profile_confirm_client', table_name='company_profile_confirm')
    op.drop_table('company_profile_confirm')
    op.drop_index('ix_company_profile_change_client', table_name='company_profile_change')
    op.drop_table('company_profile_change')
    op.drop_table('company_profile_draft')
    op.drop_index('ix_company_profile_fact_run', table_name='company_profile_fact')
    op.drop_table('company_profile_fact')
    op.drop_index('ix_company_profile_run_client', table_name='company_profile_run')
    op.drop_table('company_profile_run')
