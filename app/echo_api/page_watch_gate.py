"""Запрет новых статей, пока мало страниц в индексе Google (решение 1344): что читает публикатор.

Отдельно от page_watch, чтобы публикатор не тянул сборщики. Запретов два.
hold_new: включает и снимает владелец проекта. Новая статья выходит только при свежем итоге «открыто»: доля адресов
карты сайта в индексе не ниже порога. Нет итога, итог старше GATE_FRESH или данные стерты: выпуска нет, потому что доля
неизвестна.
auto_state и recent_state: ставит и снимает сама проверка по двум правилам, доле страниц (decide_auto) и последним
статьям (page_watch_recent). «held» только когда затор доказан, неизвестность выпуск не останавливает. Поставленный
запрет держит, пока его правило не отпустит или владелец не снимет («released»): молчание Google и отключение проверки
его не открывают. Стоят оба: выпуск идет, когда отпустили оба.
Ручную публикацию и уже вышедшие статьи запрет не трогает."""
from datetime import datetime, timedelta

from sqlalchemy import and_, case, delete, func, or_, select, update
from sqlalchemy.orm import Session

from echo_api.models import PageImprove, PageLift, PageTrial, PageWatch, PageWatchDay, PageWatchPage, SearchProblem

HOLD_REASON = "index_share_hold"  # publication.last_reason: PR статьи ждет доли страниц, а не человека
AUTO_MIN_STUCK = 50  # столько страниц карты Google не прочитал или не взял: меньше это обычная жизнь сайта, а не затор
STUCK_BUCKETS = ("not_crawled", "crawled_not_indexed")  # состояния page_watch, из которых складывается затор
GATE_FRESH = timedelta(days=3)  # проход суточный; три дня без итога значат, что доля неизвестна


def forget(db: Session, client_id, **values) -> None:
    """Стереть собранное проверкой страниц (без commit): адреса, историю, числа, проверки приемов
    (page_trials), причины Google (search_problem), числа и выводы улучшения страниц (page_improve), ссылок (page_lift)
    и итог запрета.
    Зовут при отключении Google, выключении проверки, смене адреса сайта и сайта Search Console: доля прежнего сайта не
    открывает выпуск новому. Согласие (enabled) и запреты (hold_new, *_state) меняет только вызывающий через values.
    Строка клиента блокируется первой, как у сборщиков (page_watch._write, record_yandex): иначе они держат ее и ждут
    адрес, а мы держим адрес и ждем ее."""
    db.execute(select(PageWatch.client_id).where(PageWatch.client_id == client_id).with_for_update())
    db.execute(delete(PageWatchPage).where(PageWatchPage.client_id == client_id))
    db.execute(delete(PageWatchDay).where(PageWatchDay.client_id == client_id))
    db.execute(delete(PageTrial).where(PageTrial.client_id == client_id))
    db.execute(delete(SearchProblem).where(SearchProblem.client_id == client_id, SearchProblem.engine == "google"))
    db.execute(delete(PageLift).where(PageLift.client_id == client_id, PageLift.engine == "google"))
    db.execute(update(PageImprove).where(PageImprove.client_id == client_id).values(
        base=None, after=None, result=None,
        # причина итога это тоже вывод по числам; то, что прежнее вернули, видно и по самой странице
        reason=case((and_(PageImprove.result.is_not(None),
                          func.coalesce(PageImprove.reason, "").not_in(("returned", "not_returned"))),
                     "numbers_erased"), else_=PageImprove.reason)))
    db.execute(update(PageWatch).where(PageWatch.client_id == client_id).values(
        subject=None, run_at=None, run_status=None, run_error=None, total=None, checked=None, indexed=None,
        gate_state=None, gate_reason=None, gate_at=None, numbers_from=None, numbers_to=None, numbers_at=None, **values))


def decide_auto(row: PageWatch, buckets) -> bool:
    """Поставить или снять запрет самим по только что посчитанному итогу. buckets: сколько свежих страниц в каком
    состоянии (Counter). Ответ: запрет поставлен сейчас. Ставим, только когда доля ниже порога при любом ответе о
    непроверенных и не меньше AUTO_MIN_STUCK страниц Google не прочитал или прочитал и не взял. Отказ Google и
    незнакомый ответ (other) считаем неизвестностью, как непроверенную страницу; noindex, 404 и переадресации в 50
    страниц не идут: это ошибки сайта, а не затор. Снятый владельцем запрет сам не вернется, пока доля хоть раз не
    дойдет до порога."""
    total = row.total or 0
    may_be_in = (row.indexed or 0) + total - (row.checked or 0) + buckets["other"]
    if row.gate_state == "open":
        row.auto_state = None
    elif (row.auto_state is None and not row.hold_new and may_be_in * 100 < row.min_share * total
          and sum(buckets[b] for b in STUCK_BUCKETS) >= AUTO_MIN_STUCK):
        row.auto_state = "held"
        return True
    return False


def held_by(row: PageWatch) -> list[str]:
    """Правила самой проверки, запрет которых сейчас стоит: share (доля страниц), recent (последние статьи)."""
    return [name for name, state in (("share", row.auto_state), ("recent", row.recent_state)) if state == "held"]


def holds(row: PageWatch | None, now: datetime) -> bool:
    if row is None:
        return False
    return bool(held_by(row)) or owner_holds(row, now)


def owner_holds(row: PageWatch, now: datetime) -> bool:
    """Держит ли выпуск запрет владельца проекта: он строже, неизвестная доля тоже держит."""
    if not row.hold_new:
        return False
    return row.gate_state != "open" or row.gate_at is None or row.gate_at < now - GATE_FRESH


def blocked(db: Session, client_id, now: datetime) -> bool:
    return holds(db.get(PageWatch, client_id, populate_existing=True), now)


def released_at(db: Session, client_id) -> datetime | None:
    return db.scalar(select(PageWatch.released_at).where(PageWatch.client_id == client_id))


def blocking(column, now: datetime):
    """То же условием SQL (EXISTS) для выбора клиентов публикатором. column: столбец с id клиента."""
    return select(PageWatch.client_id).where(
        PageWatch.client_id == column,
        or_(PageWatch.auto_state == "held", PageWatch.recent_state == "held",
            and_(PageWatch.hold_new.is_(True),
                 or_(PageWatch.gate_state.is_(None), PageWatch.gate_state != "open", PageWatch.gate_at.is_(None),
                     PageWatch.gate_at < now - GATE_FRESH)))).exists()
