"""Запрет новых статей, пока мало страниц в индексе Google (решение 1341): что читает публикатор.

Отдельно от page_watch, чтобы публикатор не тянул сборщики. Запрет включает и снимает владелец проекта (hold_new,
решение 35: остановку выбирает человек). Пока он включен, новая статья выходит только при свежем итоге «открыто»: доля
адресов карты сайта в индексе не ниже порога. Нет итога, итог старше GATE_FRESH или данные стерты: выпуска нет, потому
что доля неизвестна. Ручную публикацию и уже вышедшие статьи запрет не трогает."""
from datetime import datetime, timedelta

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from echo_api.models import PageWatch

GATE_FRESH = timedelta(days=3)  # проход суточный; три дня без итога значат, что доля неизвестна


def holds(row: PageWatch | None, now: datetime) -> bool:
    if row is None or not row.hold_new:
        return False
    return row.gate_state != "open" or row.gate_at is None or row.gate_at < now - GATE_FRESH


def blocked(db: Session, client_id, now: datetime) -> bool:
    return holds(db.get(PageWatch, client_id, populate_existing=True), now)


def blocking(column, now: datetime):
    """То же условием SQL (EXISTS) для выбора клиентов публикатором. column: столбец с id клиента."""
    return select(PageWatch.client_id).where(
        PageWatch.client_id == column, PageWatch.hold_new.is_(True),
        or_(PageWatch.gate_state.is_(None), PageWatch.gate_state != "open", PageWatch.gate_at.is_(None),
            PageWatch.gate_at < now - GATE_FRESH)).exists()
