"""Запрет новых статей, пока мало страниц в индексе Google (решение 1344): что читает публикатор.

Отдельно от page_watch, чтобы публикатор не тянул сборщики. Запрет включает и снимает владелец проекта (hold_new,
решение 35: остановку выбирает человек). Пока он включен, новая статья выходит только при свежем итоге «открыто»: доля
адресов карты сайта в индексе не ниже порога. Нет итога, итог старше GATE_FRESH или данные стерты: выпуска нет, потому
что доля неизвестна. Ручную публикацию и уже вышедшие статьи запрет не трогает."""
from datetime import datetime, timedelta

from sqlalchemy import delete, or_, select, update
from sqlalchemy.orm import Session

from echo_api.models import PageTrial, PageWatch, PageWatchDay, PageWatchPage

HOLD_REASON = "index_share_hold"  # publication.last_reason: PR статьи ждет доли страниц, а не человека
GATE_FRESH = timedelta(days=3)  # проход суточный; три дня без итога значат, что доля неизвестна


def forget(db: Session, client_id, **values) -> None:
    """Стереть собранное проверкой страниц (без commit): адреса, историю, числа, проверки приемов
    (page_trials) и итог запрета. Зовут при отключении
    Google, выключении проверки, смене адреса сайта и сайта Search Console: доля прежнего сайта не открывает выпуск
    новому. Согласие (enabled) и запрет (hold_new) меняет только вызывающий через values.
    Строка клиента блокируется первой, как у сборщиков (page_watch._write, record_yandex): иначе они держат ее и ждут
    адрес, а мы держим адрес и ждем ее."""
    db.execute(select(PageWatch.client_id).where(PageWatch.client_id == client_id).with_for_update())
    db.execute(delete(PageWatchPage).where(PageWatchPage.client_id == client_id))
    db.execute(delete(PageWatchDay).where(PageWatchDay.client_id == client_id))
    db.execute(delete(PageTrial).where(PageTrial.client_id == client_id))
    db.execute(update(PageWatch).where(PageWatch.client_id == client_id).values(
        subject=None, run_at=None, run_status=None, run_error=None, total=None, checked=None, indexed=None,
        gate_state=None, gate_reason=None, gate_at=None, numbers_from=None, numbers_to=None, numbers_at=None, **values))


def holds(row: PageWatch | None, now: datetime) -> bool:
    if row is None or not row.hold_new:
        return False
    return row.gate_state != "open" or row.gate_at is None or row.gate_at < now - GATE_FRESH


def blocked(db: Session, client_id, now: datetime) -> bool:
    return holds(db.get(PageWatch, client_id, populate_existing=True), now)


def released_at(db: Session, client_id) -> datetime | None:
    return db.scalar(select(PageWatch.released_at).where(PageWatch.client_id == client_id))


def blocking(column, now: datetime):
    """То же условием SQL (EXISTS) для выбора клиентов публикатором. column: столбец с id клиента."""
    return select(PageWatch.client_id).where(
        PageWatch.client_id == column, PageWatch.hold_new.is_(True),
        or_(PageWatch.gate_state.is_(None), PageWatch.gate_state != "open", PageWatch.gate_at.is_(None),
            PageWatch.gate_at < now - GATE_FRESH)).exists()
