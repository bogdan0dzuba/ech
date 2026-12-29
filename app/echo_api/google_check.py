"""Санкции Google: раз в месяц человек смотрит два отчета Search Console (Issue #2037, docs/ADMIN.md, раздел 4г-1).

Ручные меры и проблемы безопасности Google через API не отдает, они видны только в самом Search Console. Здесь: кого
пора проверить, сообщение команде и отметка сотрудника.

Клиента пора проверить, если его сайт выбран в Search Console, обслуживание не остановлено и о нем не просили и его не
отмечали с начала месяца и `GAP` дней до него: все, чей срок подошел, попадают в одно сообщение в начале месяца, а новый
клиент в ближайшее. Проверка прежнего сайта (после `site.moved`) не считается. Просят в рабочий день с 10 до 20 по
Москве, как «Ждет вас» (решение 2039): строка на клиента и ссылка в его карточку. Не ушло: повтор через `RETRY`.

Новых таблиц нет. Просьба это запись журнала платформы (`client.google_check_asked`, object_id = id клиента), поэтому
перезапуск службы ее не повторяет. Отметка это запись журнала клиента (`google_checked`: итог и что написал Google),
она стирается вместе с клиентом. «Есть запись» ставит паузу публикаций, снимает ее админ. Паузу, которую до этого
поставил клиент, она заменяет своей: иначе клиент снял бы ее сам, и статьи пошли бы на сайт с санкцией.

Ссылки на сами отчеты есть только в карточке, в Telegram их нет: адрес ресурса мы получили от Google, а политика
обещает не передавать его данные другим лицам (решение 1507).
"""
import logging
import sys
import urllib.parse
import uuid
from collections import Counter
from datetime import UTC, datetime, timedelta
from typing import NamedTuple

from sqlalchemy import exists, func, select
from sqlalchemy.dialects.postgresql import distinct_on
from sqlalchemy.orm import Session, aliased

from echo_api import (
    alert_sites,
    alerts,
    client_overview,
    domain_moves,
    hidden_projects,
    service_hold,
    tg_format,
)
from echo_api.client_stall import DIGEST_HOURS, MSK, workday
from echo_api.collect_run import run_lock
from echo_api.models import AuditLog, Client, PlatformAuditLog, Site
from echo_api.publishing import content

log = logging.getLogger("echo_api.google_check")

ASKED, FAILED = "client.google_check_asked", "client.google_check_failed"
MARKED, MOVED = "google_checked", "site.moved"
CLEAN, FOUND = "clean", "found"
SAID = {CLEAN: "пусто", FOUND: "есть запись"}
GAP = timedelta(days=14)  # проверили в конце месяца: следующий пропускаем
RETRY = timedelta(hours=6)
LOCK_KEY = 2037_001
MAX_NOTE = 400  # знаков: вместе с началом причина паузы помещается в свои 500
PAUSE = "Запись Google о сайте: %s"
CLIENT_PAUSED = " (до этого паузу поставил клиент)"
PAGE = "/google"  # карточка клиента открывается сразу на этой проверке
HEAD = "Проверить санкции Google"
REPORTS = {"actions": "manual-actions", "security": "security-issues"}


class Mark(NamedTuple):
    at: datetime
    result: str
    note: str


class Row(NamedTuple):
    client_id: uuid.UUID
    site: str
    before: str


def links(resource: str | None) -> dict | None:
    """Адреса двух отчетов Search Console на ресурсе клиента."""
    if not resource:
        return None
    return {key: "https://search.google.com/search-console/%s?resource_id=%s" % (
        report, urllib.parse.quote(resource, safe="")) for key, report in REPORTS.items()}


def marks(db: Session, client_ids) -> dict[uuid.UUID, Mark]:
    """Последняя отметка каждого клиента о его нынешнем сайте."""
    moved = aliased(AuditLog)
    found = db.execute(select(AuditLog.client_id, AuditLog.created_at, AuditLog.detail).ext(
        distinct_on(AuditLog.client_id)).where(AuditLog.action == MARKED, AuditLog.client_id.in_(list(client_ids)),
               ~exists().where(moved.client_id == AuditLog.client_id, moved.action == MOVED, moved.id > AuditLog.id))
        .order_by(AuditLog.client_id, AuditLog.id.desc()))
    return {cid: Mark(at, detail["result"], detail.get("note", "")) for cid, at, detail in found}


def view(db: Session, client_id) -> dict:
    """Для карточки клиента. links null: сайт в Search Console не выбран."""
    last = marks(db, [client_id]).get(client_id)
    return {"links": links(db.scalar(select(Site.gsc_site_url).where(Site.client_id == client_id))),
            "last": None if last is None else {"at": last.at.isoformat(), "result": last.result, "note": last.note}}


def mark(db: Session, client_id, user_id, result: str, note: str, now: datetime) -> bool:
    """Отметить итог проверки. True: поставлена пауза публикаций (пауза админа остается со своей причиной)."""
    content.lock_client(db, client_id)  # замок клиента в каждой транзакции идет первым
    paused = False
    if result == FOUND:
        reason = PAUSE % note
        if db.scalar(select(Client.publishing_paused_role).where(Client.id == client_id)) == "client":
            content.clear_pause(db, client_id, user_id=user_id, role="admin", now=now)
            db.flush()
            reason += CLIENT_PAUSED
        paused = content.set_pause(db, client_id, user_id=user_id, role="admin", reason=reason, now=now)
    content.audit(db, client_id, MARKED, role="admin", user_id=user_id, now=now, result=result,
                  **({"note": note} if note else {}))
    return paused


def due(db: Session, moment: datetime) -> list[Row]:
    """Кого пора проверить."""
    since = moment.astimezone(MSK).replace(day=1, hour=0, minute=0, second=0, microsecond=0) - GAP
    rows = db.execute(select(Client.id, Client.slug, Site.url).join(Site, Site.client_id == Client.id).where(
        Site.gsc_site_url.is_not(None), service_hold.not_held(Client.id, now=moment))
        .order_by(Client.created_at, Client.id)).all()
    if not rows:
        return []
    # чат команды общий: скрытые, тестовые и убранные в архив проекты в него не идут
    silent = client_overview.not_client_ids(db) | hidden_projects.ids(db) | set(domain_moves.unissued_ids(db))
    ids = [cid for cid, _, _ in rows]
    known = marks(db, ids)
    asked = dict(db.execute(select(PlatformAuditLog.object_id, func.max(PlatformAuditLog.created_at)).where(
        PlatformAuditLog.action == ASKED, PlatformAuditLog.created_at >= since).group_by(
        PlatformAuditLog.object_id)).all())
    moved = dict(db.execute(select(AuditLog.client_id, func.max(AuditLog.created_at)).where(
        AuditLog.action == MOVED, AuditLog.client_id.in_(ids)).group_by(AuditLog.client_id)).all())

    def done(cid) -> bool:
        at = asked.get(str(cid))
        return (at is not None and (cid not in moved or at > moved[cid])) or (cid in known and known[cid].at >= since)

    return [Row(cid, alert_sites.site_name(url, slug), _before(known.get(cid))) for cid, slug, url in rows
            if cid not in silent and not done(cid)]


def _before(last: Mark | None) -> str:
    if last is None:
        return "еще не было"
    return "%s, %s" % (last.at.astimezone(MSK).strftime("%d.%m.%Y"), SAID[last.result])


def message(rows: list[Row]) -> tg_format.Alert:
    lines, opens = [HEAD], []
    for row in rows:
        lines.append("- %s. Прошлая проверка: %s." % (row.site, row.before))
        link = alert_sites.client_link(row.client_id, PAGE)
        if link is not None:
            lines.append("Открыть: " + link)
            opens.append(alert_sites.anchor(link, row.site))
    rich = "<h3>%s</h3>" % HEAD + tg_format.table(["Сайт", "Прошлая проверка"], [[r.site, r.before] for r in rows])
    if opens:
        rich += "<p>Открыть: %s</p>" % ", ".join(opens)
    return tg_format.Alert("\n".join(lines), rich)


def _log(factory, action: str, client_ids: list, moment: datetime) -> None:
    with factory() as db:
        for cid in client_ids:
            db.add(PlatformAuditLog(actor_user_id=None, actor_role="system", action=action, object_id=str(cid),
                                    detail={}, created_at=moment))
        db.commit()


def run(factory, notify=alerts.send, now: datetime | None = None, ready=lambda: bool(alerts.resolve_chat())) -> Counter:
    """Проход `echo-notify` (раз в 5 минут): просьба команде о тех, кого пора проверить."""
    moment = now or datetime.now(UTC)
    local = moment.astimezone(MSK)
    if local.hour not in DIGEST_HOURS:
        return Counter()
    if not workday(local.date()):
        return Counter(skipped_rest=1)
    counts: Counter = Counter()
    with run_lock(factory, LOCK_KEY) as got:
        if not got:
            return Counter(busy=1)
        with factory() as db:
            rows = due(db, moment)
            wait = bool(rows) and db.scalar(select(PlatformAuditLog.id).where(
                PlatformAuditLog.action == FAILED, PlatformAuditLog.created_at > moment - RETRY).limit(1)) is not None
        if not rows or wait:
            return counts
        if not ready():
            return Counter(no_chat=len(rows))
        for part in alert_sites.batches(rows, message, alerts.MAX_TEXT):
            try:
                ok = bool(notify(message(part)))
            except Exception:  # noqa: BLE001 - сбой транспорта: повтор через RETRY
                log.error("просьба проверить санкции Google не отправлена (%s)", type(sys.exc_info()[1]).__name__)
                ok = False
            if not ok:
                _log(factory, FAILED, [""], moment)
                counts["send_failed"] += len(part)
                break
            _log(factory, ASKED, [row.client_id for row in part], moment)
            counts["sent"] += len(part)
    return counts
