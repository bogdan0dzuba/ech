"""Оповещение команды о застое в ходе работы клиента (поручение владельца 18.12, направление 6: «не допускать ситуации,
когда клиент подключился, а процесс остановился без уведомления команды и понятной причины»).

Источник правды о том, что мешает, один: `client_progress` (шаги blocked, их код и кто действует). Здесь только время
и оповещение:
- шаг стал blocked с кодом C: запись `client.stall_seen` (с этого момента считается застой);
- шаг blocked с тем же кодом и тем же исполнителем дольше порога (`THRESHOLD`: ждем клиента 72 часа, команду или
  сервер 24 часа): шаг попадает в общее сообщение команде в Telegram (`alerts.send`), после доставки запись
  `client.stall_alert`; повторно по той же причине не шлется, пока шаг не сдвинется (один раз на причину);
- шаг сдвинулся (сделан, ждет другого шага или код и исполнитель сменились): `client.stall_cleared` или новый
  `client.stall_seen`; новая причина считается заново;
- неудачная отправка (`client.stall_alert_failed`) повторяется не раньше, чем через 6 часов: пока на сервере не задан
  чат оповещений (`TELEGRAM_ALERT_CHAT_ID`), журнал не растет на 15 строк каждый час.
Клиент с остановленным обслуживанием (`service_hold`: пауза, закрытие, удаление, сайт отключен) не оповещается: его
открытые застои закрываются.

Состояние хранится в журнале платформы (`platform_audit_log`, object_id = id клиента, detail: шаг, код, исполнитель),
как у оповещений по заявкам на удаление (`deletion_alerts`): новых таблиц и миграции нет. В тексте сообщения только
slug клиента (служебное имя папки), название шага и слова сервера о причине: без имен, почт, адресов сайтов
(Telegram зарубежный сервис, 152-ФЗ; правило `alerts`). Одно сообщение на проход, не больше `MAX_LINES` строк: остальное
уходит следующим проходом.

Запускается проходом `echo-notify` (каждые 5 минут), но считает не чаще раза в час (`client.stall_scan`), и вручную:
`python -m echo_api.client_stall`. Сбой здесь сводкам клиентам не мешает.
"""
import logging
import sys
from collections import Counter
from datetime import UTC, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from echo_api import alerts, service_hold
from echo_api import client_progress as progress
from echo_api.models import Client, PlatformAuditLog

log = logging.getLogger("echo_api.client_stall")

SEEN, CLEARED, ALERT, FAILED, SCAN = ("client.stall_seen", "client.stall_cleared", "client.stall_alert",
                                      "client.stall_alert_failed", "client.stall_scan")
STATE_ACTIONS = (SEEN, CLEARED, ALERT, FAILED)
THRESHOLD = {"client": timedelta(hours=72), "team": timedelta(hours=24), "system": timedelta(hours=24)}
SCAN_EVERY = timedelta(minutes=55)  # таймер раз в 5 минут, расчет хода работы раз в час
RETRY_FAILED = timedelta(hours=6)
MAX_LINES = 15
WHO_TEXT = {"client": "ждем клиента", "team": "за Echo AI", "system": "ждем сервер"}


def _aware(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=UTC)


def open_stalls(db: Session, client_ids=None) -> dict[tuple[str, str], dict]:
    """{(client_id, step): {code, who, since, alerted, failed_at}} для шагов, у которых последний `seen` не закрыт
    `cleared`. Один запрос по журналу (только действия застоя), порядок по id: последнее событие решает."""
    query = select(PlatformAuditLog.action, PlatformAuditLog.object_id, PlatformAuditLog.detail,
                   PlatformAuditLog.created_at).where(PlatformAuditLog.action.in_(STATE_ACTIONS))
    if client_ids is not None:
        query = query.where(PlatformAuditLog.object_id.in_([str(c) for c in client_ids]))
    out: dict[tuple[str, str], dict] = {}
    for action, obj, detail, at in db.execute(query.order_by(PlatformAuditLog.id)):
        step = (detail or {}).get("step")
        if not step:
            continue
        key = (obj, step)
        if action == SEEN:
            out[key] = {"code": detail.get("code"), "who": detail.get("who"), "since": _aware(at), "alerted": False,
                        "failed_at": None}
        elif action == CLEARED:
            out.pop(key, None)
        elif key in out and detail.get("code") == out[key]["code"]:
            if action == ALERT:
                out[key]["alerted"] = True
            else:
                out[key]["failed_at"] = _aware(at)
    return out


def since_of(db: Session, client_id) -> dict[str, str]:
    """Для карточки: {шаг: с какого времени он мешает (ISO)} по открытым застоям клиента."""
    return {step: v["since"].isoformat() for (obj, step), v in open_stalls(db, [client_id]).items()
            if obj == str(client_id)}


def _log(db: Session, action: str, client_id, moment: datetime, **detail) -> None:
    db.add(PlatformAuditLog(actor_user_id=None, actor_role="system", action=action, object_id=str(client_id),
                            detail=detail, created_at=moment))


def _due(state: dict, moment: datetime) -> bool:
    if state["alerted"]:
        return False
    if state["failed_at"] is not None and moment - state["failed_at"] < RETRY_FAILED:
        return False
    limit = THRESHOLD.get(state["who"])
    return limit is not None and moment - state["since"] >= limit


def _days(delta: timedelta) -> str:
    hours = int(delta.total_seconds() // 3600)
    return "%d ч" % hours if hours < 48 else "%d дн." % (hours // 24)


def scan(db: Session, moment: datetime) -> tuple[Counter, list[dict]]:
    """Один расчет по всем клиентам: пишет seen и cleared, возвращает счетчики и застои, которым пора оповещение."""
    counts: Counter = Counter()
    known = open_stalls(db)
    due = []
    clients = db.execute(select(Client.id, Client.slug).order_by(Client.created_at, Client.id)).all()
    for cid, slug in clients:
        mine = {step: v for (obj, step), v in known.items() if obj == str(cid)}
        if service_hold.service_hold(db, cid) is not None:
            for step in mine:
                _log(db, CLEARED, cid, moment, step=step, why="service_hold")
            db.commit()
            counts["held"] += 1
            continue
        try:
            built = progress.build(db, db.get(Client, cid))
        except Exception as exc:  # noqa: BLE001 - один клиент не должен остановить остальных
            db.rollback()
            log.error("Ход работы клиента %s не посчитан: %s", slug, type(exc).__name__)
            counts["failed"] += 1
            continue
        blocked = {s["key"]: s for s in built["steps"] if s["state"] == "blocked"}
        for step in mine.keys() - blocked.keys():
            _log(db, CLEARED, cid, moment, step=step)
            counts["cleared"] += 1
        for step, s in blocked.items():
            state = mine.get(step)
            if state is None or state["code"] != s["code"] or state["who"] != s["who"]:
                _log(db, SEEN, cid, moment, step=step, code=s["code"], who=s["who"])
                counts["seen"] += 1
                continue
            if _due(state, moment):
                due.append({"client_id": cid, "slug": slug, "step": step, "code": s["code"], "who": s["who"],
                            "title": s["title"], "text": s["text"], "age": moment - state["since"]})
        db.commit()
        counts["clients"] += 1
    return counts, due


def message(items: list[dict], more: int) -> str:
    lines = ["Застой в работе с клиентами (одно сообщение на причину). Подробности: админка, «Клиенты», карточка "
             "клиента, раздел «Ход работы»."]
    for x in items:
        lines.append("- %s: «%s», %s, %s. %s" % (x["slug"], x["title"], WHO_TEXT.get(x["who"], x["who"]),
                                                 _days(x["age"]), x["text"]))
    if more:
        lines.append("И еще застоев: %d (придут следующим сообщением)." % more)
    return "\n".join(lines)


def run(factory, notify=alerts.send, now: datetime | None = None, force: bool = False) -> Counter:
    """Проход: не чаще раза в `SCAN_EVERY` (force: всегда), расчет, одно сообщение, отметки доставки."""
    moment = now or datetime.now(UTC)
    with factory() as db:
        if not force and db.scalar(select(PlatformAuditLog.id).where(
                PlatformAuditLog.action == SCAN, PlatformAuditLog.created_at > moment - SCAN_EVERY).limit(1)):
            return Counter({"skipped_recent": 1})
        _log(db, SCAN, "", moment)
        db.commit()
        counts, due = scan(db, moment)
    if not due:
        return counts
    due.sort(key=lambda x: (-x["age"], x["slug"], progress.STEPS.index(x["step"])))
    sent, more = due[:MAX_LINES], len(due) - MAX_LINES
    try:
        ok = bool(notify(message(sent, max(0, more))))
    except Exception as exc:  # noqa: BLE001 - сбой транспорта: повтор через RETRY_FAILED
        log.error("Оповещение о застое не отправлено: %s", type(exc).__name__)
        ok = False
    with factory() as db:
        for x in sent:
            _log(db, ALERT if ok else FAILED, x["client_id"], moment, step=x["step"], code=x["code"])
        db.commit()
    counts["sent" if ok else "send_failed"] += len(sent)
    if more > 0:
        counts["deferred"] += more
    return counts


def main(argv=None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    from echo_api.database import session_factory

    argv = sys.argv[1:] if argv is None else argv
    try:
        counts = run(session_factory(), force="--force" in argv)
    except Exception as exc:  # noqa: BLE001 - база недоступна и т. п.
        log.error("Застой клиентов: сбой (%s)", type(exc).__name__)
        return 1
    print("итог: " + (", ".join("%s=%d" % kv for kv in sorted(counts.items())) or "ничего не сделано"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
