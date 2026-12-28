"""Калитка выпуска статей по индексации (Issue #609, B7.16, решение 147; кандидат К3 кейса Лиды,
docs/LIDA-ANALYTICS-CASE.md, раздел 2.3).

Что это: суточная проверка, успевает ли Яндекс брать в поиск статьи, которые мы выпускаем клиенту. Если среди последних
вышедших на сайт статей старше 14 дней в поиске меньше заданной доли, калитка закрывается: команде уходит оповещение в
Telegram (как оповещения публикатора, решение 95), в админке у клиента отметка «калитка закрыта». Публикатор эту
проверку не читает и выпуск сам не останавливает: паузу ставит человек существующей паузой клиента (решение 35),
админка подсказывает готовую причину для клиента (PAUSE_REASON). Автоматическая пауза возможна только отдельным
решением, меняющим решение 35.

Как считается (docs/INDEX-GATE.md):
- окно: ровно min_pages последних вышедших на сайт статей (не снятых) старше MIN_AGE_DAYS дней; в глубь истории окно
  не уходит, иначе старые проиндексированные статьи скрыли бы, что новые не берутся (приемка PR 678, Б1);
- у каждой статьи окна нужно свежее состояние в поиске Яндекса (article_result, источник yandex_index, проверено не
  раньше FRESH_DAYS дней назад, подключение Яндекса активно). Статья без него это «нет данных», не «не в поиске»: она
  считается в no_data, и вывода нет;
- вывода нет («мало данных», insufficient: few_pages, если зрелых статей меньше min_pages; no_data, если в окне есть
  статьи без данных; no_yandex): калитка не меняется (закрытая остается закрытой до полного расчета);
- закрывается: доля в поиске < min_share процентов; закрытая открывается только при доле >= min_share + REOPEN_MARGIN
  (запас от дребезга: одна статья, выпавшая и вернувшаяся в поиск, не дает оповещений каждый день);
- Google не участвует: показы страницы доказывают, что она в поиске, но их отсутствие не доказывает обратного
  (echo_api.article_results). Состояние в индексе Google по адресу даст URL Inspection (#355), тогда Google войдет
  отдельной строкой; Яндекс и Google не складываются (AGENTS.md, «Отчеты клиентам»).

Включена у всех, у кого работает подключение Яндекса: строку заводит суточный проход (Issue #1569, п. 2). Выключенную
человеком (строка с enabled false) он не включает. Пороги по умолчанию из кейса Лиды: 60% от 20 страниц; это
внутренняя мера, не требование поисковиков.
Оповещение: таблица, адрес сайта и ссылка в кабинет этого клиента, без имен и адресов статей (Telegram зарубежный
сервис, 152-ФЗ; echo_api.alerts). Тестовые, скрытые и убранные в архив проекты не считаются.
Запускается из token_health после сборщиков чисел (тот же суточный таймер) и отдельно: `python -m echo_api.index_gate`.
Клиент под остановкой обслуживания (service_hold, #627, любая ступень) не считается и оповещений не получает: выпуск у
него и так стоит; итог и неотправленное оповещение остаются до снятия остановки.
"""
import logging
import sys
from collections import Counter
from datetime import UTC, date, datetime, timedelta
from typing import Callable

from sqlalchemy import select, text, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from echo_api import article_results as ar
from echo_api import client_overview, domain_moves, hidden_projects, search_problems, tg_format
from echo_api import connections as conns
from echo_api import service_hold as sh
from echo_api.models import ArticleResult, Client, Connection, IndexGate, Site, now

log = logging.getLogger("echo_api.index_gate")

LOCK_KEY = 609_000_609  # pg_advisory_lock: один расчет за раз
MIN_AGE_DAYS = ar.MIN_AGE_DAYS  # 14: раньше судить рано (как у результатов статьи)
FRESH_DAYS = 7  # состояние в поиске старше этого не считается: сборщик Вебмастера мог не дойти до клиента
DEFAULT_SHARE = 60  # процентов в поиске (кейс Лиды)
DEFAULT_PAGES = 20  # статей в выборке (кейс Лиды)
SHARE_RANGE = (1, 100)
PAGES_RANGE = (5, 100)  # site_pages читает 200 новейших; больше 100 молодых (ручная публикация): few_pages
REOPEN_MARGIN = 10  # процентных пунктов сверх порога, чтобы закрытая калитка открылась
# готовая причина паузы для клиента; перенос по правилу владельца B14.3 (остаток на конец срока выходит после срока)
PAUSE_REASON = ("Выпуск приостановлен: поисковик не успевает индексировать новые статьи. Статьи, которые не вышли "
                "из-за паузы, не пропадают: они переносятся на следующий месяц.")
CLOSED_HEAD = "Яндекс не берет новые статьи в поиск"
REOPENED_HEAD = "Яндекс снова берет новые статьи в поиск"


def thresholds(gate: IndexGate | None) -> tuple[int, int]:
    """(доля в процентах, размер выборки) с учетом значений по умолчанию."""
    share = gate.min_share if gate is not None and gate.min_share is not None else DEFAULT_SHARE
    pages = gate.min_pages if gate is not None and gate.min_pages is not None else DEFAULT_PAGES
    return share, pages


def _aware(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=UTC)


def measure(db: Session, client_id, today: date, at: datetime, pages: int) -> dict:
    """Выборка клиента без записи: {sample, in_search, no_data, reason}. Только этот клиент."""
    yandex = conns.get(db, client_id)
    if yandex is None or yandex.status != "active":
        return {"sample": 0, "in_search": 0, "no_data": 0, "reason": "no_yandex"}
    window = [pid for pid, _url, day in ar.site_pages(db, client_id)
              if (today - day).days >= MIN_AGE_DAYS][:pages]  # site_pages: новые первыми
    states = {r.publication_id: r for r in db.scalars(
        select(ArticleResult).where(ArticleResult.client_id == client_id, ArticleResult.source == ar.SOURCE_INDEX,
                                    ArticleResult.status == "ok"))}
    fresh_from = at - timedelta(days=FRESH_DAYS)
    sample = in_search = no_data = 0
    for pid in window:
        row = states.get(pid)
        if row is None or row.fetched_at is None or _aware(row.fetched_at) < fresh_from:
            no_data += 1  # нет данных не значит «не в поиске»: такая статья лишает окно вывода
            continue
        sample += 1
        in_search += row.state == "in_search"
    reason = "few_pages" if len(window) < pages else ("no_data" if no_data else None)
    return {"sample": sample, "in_search": in_search, "no_data": no_data, "reason": reason}


def verdict(sample: int, in_search: int, share: int, pages: int, was_closed: bool = False) -> str:
    """open, closed или insufficient. Сравнение в целых числах: in_search * 100 < порог * sample. Закрытая калитка
    открывается только при доле не ниже share + REOPEN_MARGIN (не выше 100%)."""
    if sample < pages or sample <= 0:
        return "insufficient"
    bar = min(100, share + REOPEN_MARGIN) if was_closed else share
    return "closed" if in_search * 100 < bar * sample else "open"


def evaluate(db: Session, client_id, today: date | None = None, at: datetime | None = None) -> IndexGate | None:
    """Пересчитать калитку клиента под блокировкой строки и поставить оповещение при переходе. Не фиксирует
    транзакцию. Выключено или строки нет: None, ничего не меняется."""
    at = at or now()
    today = today or at.astimezone(UTC).date()
    gate = db.scalar(select(IndexGate).where(IndexGate.client_id == client_id).with_for_update()
                     .execution_options(populate_existing=True))
    if gate is None or not gate.enabled:
        return None
    share, pages = thresholds(gate)
    got = measure(db, client_id, today, at, pages)
    state = verdict(got["sample"], got["in_search"], share, pages, gate.closed_since is not None)
    gate.state, gate.reason = state, (got["reason"] or "few_pages" if state == "insufficient" else None)
    gate.sample, gate.in_search, gate.no_data = got["sample"], got["in_search"], got["no_data"]
    gate.evaluated_at = at
    if state == "closed" and gate.closed_since is None:
        gate.closed_since = at
        _raise(gate, "closed")
    elif state == "open" and gate.closed_since is not None:
        gate.closed_since = None
        if gate.alert_pending and gate.alert_kind == "closed":
            gate.alert_pending, gate.alert_kind, gate.alert_tries = False, None, 0  # закрылась и открылась до отправки
        else:
            _raise(gate, "reopened")
    return gate


def _raise(gate: IndexGate, kind: str) -> None:
    """Поставить оповещение с числами расчета перехода: повтор после сбоя Telegram пишет их, а не числа более позднего
    расчета, где данных уже могло не быть (приемка PR 678, Б2)."""
    gate.alert_pending, gate.alert_kind, gate.alert_tries = True, kind, 0
    gate.alert_sample, gate.alert_in_search, gate.alert_at = gate.sample, gate.in_search, gate.evaluated_at


def alert_text(gate: IndexGate, site: str, paused: bool) -> tg_format.Alert:
    """Таблица и ссылка на клиента. Числа расчета перехода (alert_*), не последнего расчета."""
    share, _pages = thresholds(gate)
    sample, found = gate.alert_sample or 0, gate.alert_in_search or 0
    pct = found * 100 // sample if sample else 0
    when = _aware(gate.alert_at).astimezone(UTC).strftime("%d.%m %H:%M UTC") if gate.alert_at else "?"
    if gate.alert_kind == "closed":
        head, bar = CLOSED_HEAD, "%d%%, тревога ниже" % share
        todo = ("Выпуск уже на паузе. Найти причину в разделе «Поиск»" if paused else
                "Выпуск идет. Найти причину в разделе «Поиск» и решить, ставить ли паузу")
    else:
        head, bar = REOPENED_HEAD, "%d%% и выше" % min(100, share + REOPEN_MARGIN)
        todo = "Снять паузу, если она была из-за поиска" if paused else "Ничего, выпуск идет"
    rows = [("В поиске", "%d из %d последних статей старше %d дней (%d%%)" % (found, sample, MIN_AGE_DAYS, pct)),
            ("Порог", bar), ("Расчет", when), ("Что делать", todo)]
    esc, link = tg_format.esc, search_problems.search_link(gate.client_id)
    plain = [head, "", site, *("- %s: %s." % row for row in rows)]
    rich = "<h3>%s</h3><h4>%s</h4>%s" % (esc(head), esc(site), tg_format.table(["Что", "Сейчас"], rows))
    if link is not None:
        plain.append("Открыть: " + link)
        rich += '<p><a href="%s">Открыть %s в кабинете</a></p>' % (esc(link), esc(site))
    return tg_format.Alert("\n".join(plain), rich)


def silent_ids(db: Session) -> set:
    """Проекты, о которых в общий чат команды не пишем: тестовые, архивные, скрытые, еще не выданные клиенту."""
    return client_overview.not_client_ids(db) | hidden_projects.ids(db) | set(domain_moves.unissued_ids(db))


def send_alerts(factory, send: Callable[[str], bool], counts: Counter, silent: set) -> None:
    """Отправить поставленные оповещения. Флаг снимается только после того, как Telegram принял сообщение, и только если
    за время отправки не поставлено новое (условный UPDATE по виду и числу попыток)."""
    with factory() as db:
        todo = db.execute(
            select(IndexGate.client_id, Client.slug, Site.url, Client.publishing_paused_at.is_not(None))
            .join(Client, Client.id == IndexGate.client_id).outerjoin(Site, Site.client_id == Client.id)
            .where(IndexGate.alert_pending.is_(True), IndexGate.enabled.is_(True),
                   sh.not_held(IndexGate.client_id, sh.LIGHT))  # остановленному клиенту оповещение ждет снятия
            .order_by(IndexGate.evaluated_at.nulls_first(), IndexGate.client_id)).all()
        db.rollback()
    for client_id, slug, url, paused in todo:
        if client_id in silent:
            continue
        with factory() as db:
            gate = db.get(IndexGate, client_id)
            if gate is None or not gate.alert_pending or not gate.enabled:
                continue
            kind, tries, message = gate.alert_kind, gate.alert_tries, alert_text(
                gate, search_problems.site_name(url, slug), paused)
            db.rollback()  # между запросом к Telegram строка не держится
            ok = False
            try:
                ok = send(message) is True
            except Exception as e:  # noqa: BLE001 - сбой отправки одного клиента не останавливает остальных
                log.error("Калитка индексации: оповещение упало (%s)", type(e).__name__)
            match = (IndexGate.client_id == client_id, IndexGate.alert_pending.is_(True),
                     IndexGate.alert_kind == kind, IndexGate.alert_tries == tries)
            if ok:
                db.execute(update(IndexGate).where(*match).values(alert_pending=False, alert_sent_at=now()))
                counts["alert_sent"] += 1
            else:
                db.execute(update(IndexGate).where(*match).values(alert_tries=min(tries + 1, 32000)))
                counts["alert_failed"] += 1
            db.commit()


def run(factory, send: Callable[[str], bool] | None = None, at: datetime | None = None) -> Counter:
    """Один расчет по всем клиентам с работающим Яндексом, кому калитку не выключили, затем отправка оповещений.
    Счетчики без данных клиентов."""
    if send is None:
        from echo_api import alerts
        send = alerts.send
    engine = factory.kw["bind"]
    counts = Counter()
    with engine.connect() as lock:
        if not lock.scalar(text("SELECT pg_try_advisory_lock(:k)"), {"k": LOCK_KEY}):
            lock.commit()
            return Counter(busy=1)
        lock.commit()
        try:
            with factory() as db:
                known = dict(db.execute(select(IndexGate.client_id, IndexGate.enabled)).all())
                fresh = {cid for cid in db.scalars(select(Connection.client_id).where(
                    Connection.provider == "yandex", Connection.status == "active")) if cid not in known}
                silent = silent_ids(db)
                ids = sorted(({cid for cid, enabled in known.items() if enabled} | fresh) - silent)
                db.rollback()
            for client_id in ids:
                try:
                    with factory() as db:
                        if sh.is_held(db, client_id, sh.LIGHT, at):  # остановка клиента (#627): выпуск и так стоит
                            counts["held"] += 1
                            db.rollback()
                            continue
                        if client_id in fresh:  # выключил человек в ту же минуту: его строка остается
                            db.execute(insert(IndexGate).values(client_id=client_id, enabled=True)
                                       .on_conflict_do_nothing())
                        gate = evaluate(db, client_id, at=at)
                        if gate is not None:
                            counts[gate.state] += 1
                        db.commit()
                except Exception as e:  # noqa: BLE001 - один клиент не останавливает остальных
                    log.error("Калитка индексации: расчет клиента упал (%s)", type(e).__name__)
                    counts["client_failed"] += 1
            send_alerts(factory, send, counts, silent)
        finally:
            lock.execute(text("SELECT pg_advisory_unlock(:k)"), {"k": LOCK_KEY})
            lock.commit()
    return counts


def failed(counts: Counter) -> bool:
    return bool(counts["client_failed"] or counts["alert_failed"])


# ---------- ответ админки ----------

def view(db: Session, client_id) -> dict:
    """Состояние калитки клиента для админки: пороги, итог последнего расчета, отметка и готовая причина паузы."""
    gate = db.get(IndexGate, client_id, populate_existing=True)
    client = db.get(Client, client_id)
    share, pages = thresholds(gate)
    enabled = gate is not None and gate.enabled
    sample = gate.sample if gate is not None else None
    in_search = gate.in_search if gate is not None else None
    return {
        "enabled": enabled,
        "min_share": share, "min_pages": pages,
        "custom": {"min_share": gate.min_share if gate is not None else None,
                   "min_pages": gate.min_pages if gate is not None else None},
        "defaults": {"min_share": DEFAULT_SHARE, "min_pages": DEFAULT_PAGES},
        "limits": {"min_share": list(SHARE_RANGE), "min_pages": list(PAGES_RANGE)},
        "min_age_days": MIN_AGE_DAYS, "fresh_days": FRESH_DAYS, "reopen_margin": REOPEN_MARGIN,
        "source": ar.ORIGIN[ar.SOURCE_INDEX],
        # итог только у включенной: у выключенной прежний итог не показываем как текущий
        "state": gate.state if enabled else None,
        "reason": gate.reason if enabled else None,
        "sample": sample if enabled else None,
        "in_search": in_search if enabled else None,
        "no_data": gate.no_data if enabled else None,
        "share": (in_search * 100 // sample) if enabled and sample else None,
        "evaluated_at": gate.evaluated_at.isoformat() if enabled and gate.evaluated_at else None,
        "closed_since": gate.closed_since.isoformat() if enabled and gate.closed_since else None,
        "alert_pending": bool(enabled and gate.alert_pending),
        "publishing_paused": client is not None and client.publishing_paused_at is not None,
        "pause_reason": PAUSE_REASON,
    }


def configure(db: Session, client_id, *, enabled: bool, min_share: int | None, min_pages: int | None,
              user_id) -> IndexGate:
    """Включить или выключить калитку клиента и задать пороги (None = по умолчанию). Выключение сбрасывает итог и
    неотправленное оповещение: после повторного включения расчет начинается заново. Включенная сразу пересчитывается
    по уже собранным данным (без вызовов Яндекса). Не фиксирует транзакцию."""
    for value, (lo, hi) in ((min_share, SHARE_RANGE), (min_pages, PAGES_RANGE)):
        if value is not None and not lo <= value <= hi:
            raise ValueError("out_of_range")
    gate = db.scalar(select(IndexGate).where(IndexGate.client_id == client_id).with_for_update()
                     .execution_options(populate_existing=True))
    if gate is None:
        gate = IndexGate(client_id=client_id, enabled=False, alert_pending=False, alert_tries=0)
        db.add(gate)
    gate.enabled, gate.min_share, gate.min_pages = enabled, min_share, min_pages
    gate.updated_by, gate.updated_at = user_id, now()
    if not enabled:
        gate.state = gate.reason = gate.sample = gate.in_search = gate.no_data = None
        gate.evaluated_at = gate.closed_since = gate.alert_kind = None
        gate.alert_sample = gate.alert_in_search = gate.alert_at = None
        gate.alert_pending, gate.alert_tries = False, 0
    db.flush()
    if enabled:
        evaluate(db, client_id)
    return gate


def closed_ids(db: Session, ids) -> set:
    """Клиенты из списка с включенной и закрытой калиткой (отметка в списке клиентов админки)."""
    if not ids:
        return set()
    return set(db.scalars(select(IndexGate.client_id).where(
        IndexGate.client_id.in_(list(ids)), IndexGate.enabled.is_(True), IndexGate.closed_since.is_not(None))))


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    from echo_api.database import session_factory

    try:
        counts = run(session_factory())
    except Exception as e:  # noqa: BLE001 - база недоступна и т. п.
        log.error("Калитка индексации: расчет упал: %s", type(e).__name__)
        return 1
    print("итог калитки индексации: " + (", ".join("%s=%d" % kv for kv in sorted(counts.items())) or "нет клиентов"))
    return 1 if failed(counts) else 0


if __name__ == "__main__":
    sys.exit(main())
