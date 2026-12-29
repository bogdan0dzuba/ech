"""Почему готовые статьи сейчас не выходят на сайт сами: одна причина для списка, карточки и «Обзора» (docs/CABINET.md).

Только чтение, по тем же проверкам, что у публикатора. Коды по важности:
held: обслуживание остановлено (service_hold: сайт отключен, клиент остановлен, заявка на удаление);
place: место публикации не готово, ход за человеком (что сделать, говорит «Подключение блога»);
setup: подключение доделываем мы; paused: выпуск на паузе; index: запрет новых статей (page_watch_gate);
publisher: публикатор стоит;
merge: запрос статьи (PR) в репозитории принимает владелец сайта. None: ничего из этого не мешает."""
from datetime import datetime, time, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from echo_api import connections as conns
from echo_api import page_watch, page_watch_gate, publish_connection, service_hold
from echo_api import site_health as sh
from echo_api.models import Client, PageWatch, Publication, Site

DAILY_AT = time(6, 30)  # суточный проход, ops/systemd/echo-token-health.timer


def reason(db: Session, client: Client, now: datetime) -> str | None:
    if service_hold.is_held(db, client.id, service_hold.LIGHT, now):
        return "held"
    connection = publish_connection.status(db, client.id)
    if connection["reason"] == "manual_section":
        return None  # статью ставит на сайт сам клиент: своего выхода у нее нет
    if connection["state"] == "team_pending" and connection["format_wait"] not in ("article", "confirm"):
        return "setup"
    if connection["state"] != "connected":
        return "place"
    if client.publishing_paused_at is not None:
        return "paused"
    if page_watch_gate.blocked(db, client.id, now):
        return "index"
    if connection["publisher"] != "on":
        return "publisher"
    return "merge" if connection["merge"] == "manual" else None


def index_detail(db: Session, client: Client, now: datetime) -> dict:
    """Подробность причины index для кабинета: почему именно и что дальше.
    why: share (Google взял мало страниц), recent (не берет последние статьи), both; запрет одного владельца проекта:
    low (страниц мало), unchecked (проверены не все), stale (свежей проверки нет), no_data (проверки не было).
    checking: проверка включена и Google доступен, ограничение может сняться само.
    needs_google: проверка не идет, потому что нет доступа к Google или не выбран сайт Search Console.
    starts_itself: Google готов, а выключил проверку не человек (отключали Google): ближайший проход включит ее сам.
    next_check: день ближайшего прохода по Москве; None: проверка не идет или прошлый проход пропущен, даты не знаем.
    then_merge: и без ограничения запрос каждой статьи в репозитории принимает человек."""
    row = db.get(PageWatch, client.id, populate_existing=True)
    if row is None:  # запрет сняли между двумя чтениями
        return {"why": "stale", "checking": False, "needs_google": False, "starts_itself": False,
                "next_check": None, "then_merge": False}
    by = page_watch_gate.held_by(row)
    if by:
        why = "both" if len(by) > 1 else by[0]
    elif row.gate_at is None:
        why = "no_data"
    elif row.gate_at < now - page_watch_gate.GATE_FRESH:
        why = "stale"
    else:
        why = row.gate_reason if row.gate_reason in ("low", "unchecked") else "stale"
    site = db.scalar(select(Site).where(Site.client_id == client.id))
    needs_google = sh.gsc_closed(site, conns.get(db, client.id, provider=conns.GOOGLE)) is not None
    checking = row.enabled and not needs_google
    day = _next_pass(row.run_at, now) if checking else None
    return {"why": why, "checking": checking, "needs_google": needs_google,
            "starts_itself": not needs_google and page_watch.starts_itself(db, row),
            "next_check": day.isoformat() if day else None,
            "then_merge": publish_connection.status(db, client.id)["merge"] == "manual"}


def _next_pass(run_at: datetime | None, now: datetime):
    """День первого суточного прохода после прошлого. Прошел этот день без прохода: сбой, срока не называем."""
    if run_at is None:
        return None
    last = run_at.astimezone(sh.MSK)
    day = last.date() if last.time() < DAILY_AT else last.date() + timedelta(days=1)
    return day if day >= now.astimezone(sh.MSK).date() else None


def concerns(pub: Publication | None) -> bool:
    """Строка сайта, которую публикатор еще не брал: у начатой своя подпись, ручную ставит человек."""
    return pub is not None and pub.status == "pending" and pub.mode == "auto"
