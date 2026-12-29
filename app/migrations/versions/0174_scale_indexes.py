"""Индексы под запас на 1000 клиентов (Issue #634, #832).

Удаление строки, на которую ссылаются другие таблицы, искало ссылки полным чтением таблицы, и так на каждую удаляемую
строку: удаление одного клиента росло вместе с числом всех клиентов. Журнал платформы читали целиком, чтобы найти
событие по названию. Замеры до и после: scripts/load/README.md.

Только новые индексы: прежний код их не замечает. На время создания запись в таблицу ждет, на нынешнем объеме это доли
секунды. Откат: downgrade удаляет индексы, данных он не касается.

Revision ID: 0174
Revises: 0173
Create Date: 2026-12-29
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = '0174'
down_revision: Union[str, Sequence[str], None] = '0173'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_index('ix_membership_client', 'membership', ['client_id'])
    op.create_index('ix_brief_export_client', 'brief_export', ['client_id'],
                    postgresql_where=sa.text('client_id IS NOT NULL'))
    op.create_index('ix_site_edit_publication', 'site_edit', ['publication_id'],
                    postgresql_where=sa.text('publication_id IS NOT NULL'))
    op.create_index('ix_site_edit_event_client', 'site_edit_event', ['client_id'])
    op.create_index('ix_site_edit_event_edit', 'site_edit_event', ['edit_id'],
                    postgresql_where=sa.text('edit_id IS NOT NULL'))
    op.create_index('ix_page_edit_rollback_of', 'page_edit', ['rollback_of'],
                    postgresql_where=sa.text('rollback_of IS NOT NULL'))
    op.create_index('ix_page_improve_edit', 'page_improve', ['edit_id'],
                    postgresql_where=sa.text('edit_id IS NOT NULL'))
    op.create_index('ix_page_improve_back', 'page_improve', ['back_id'],
                    postgresql_where=sa.text('back_id IS NOT NULL'))
    op.create_index('ix_page_improve_site_edit', 'page_improve', ['site_edit_id'],
                    postgresql_where=sa.text('site_edit_id IS NOT NULL'))
    op.create_index('ix_page_merge_item_batch', 'page_merge_item', ['batch_id'],
                    postgresql_where=sa.text('batch_id IS NOT NULL'))
    op.create_index('ix_page_merge_item_rollback', 'page_merge_item', ['rollback_id'],
                    postgresql_where=sa.text('rollback_id IS NOT NULL'))
    op.create_index('ix_article_media_client', 'article_media', ['client_id'])
    op.create_index('ix_article_variant_client', 'article_variant', ['client_id'])
    op.create_index('ix_publication_variant', 'publication', ['variant_id'],
                    postgresql_where=sa.text('variant_id IS NOT NULL'))
    op.create_index('ix_platform_audit_log_action', 'platform_audit_log', ['action', 'object_id'])
    op.create_index('ix_notify_message_client', 'notify_message', ['client_id'])
    op.create_index('ix_ai_probe_answer_client', 'ai_probe_answer', ['client_id'])
    op.create_index('ix_ai_probe_answer_question', 'ai_probe_answer', ['panel_id', 'question_key'])
    op.create_index('ix_ai_probe_spend_question', 'ai_probe_spend', ['panel_id', 'question_key'])


def downgrade() -> None:
    op.drop_index('ix_ai_probe_spend_question', table_name='ai_probe_spend')
    op.drop_index('ix_ai_probe_answer_question', table_name='ai_probe_answer')
    op.drop_index('ix_ai_probe_answer_client', table_name='ai_probe_answer')
    op.drop_index('ix_notify_message_client', table_name='notify_message')
    op.drop_index('ix_platform_audit_log_action', table_name='platform_audit_log')
    op.drop_index('ix_publication_variant', table_name='publication')
    op.drop_index('ix_article_variant_client', table_name='article_variant')
    op.drop_index('ix_article_media_client', table_name='article_media')
    op.drop_index('ix_page_merge_item_rollback', table_name='page_merge_item')
    op.drop_index('ix_page_merge_item_batch', table_name='page_merge_item')
    op.drop_index('ix_page_improve_site_edit', table_name='page_improve')
    op.drop_index('ix_page_improve_back', table_name='page_improve')
    op.drop_index('ix_page_improve_edit', table_name='page_improve')
    op.drop_index('ix_page_edit_rollback_of', table_name='page_edit')
    op.drop_index('ix_site_edit_event_edit', table_name='site_edit_event')
    op.drop_index('ix_site_edit_event_client', table_name='site_edit_event')
    op.drop_index('ix_site_edit_publication', table_name='site_edit')
    op.drop_index('ix_brief_export_client', table_name='brief_export')
    op.drop_index('ix_membership_client', table_name='membership')
