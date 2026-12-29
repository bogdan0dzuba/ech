"""Оповещение команды о застое в ходе работы клиента (поручение владельца 18.12, направление 6: «не допускать ситуации,
когда клиент подключился, а процесс остановился без уведомления команды и понятной причины»).

Источник правды о том, что мешает, один: `client_progress` (шаги blocked, их код и кто действует). Здесь только время
и оповещение:
- шаг стал blocked (или сменился исполнитель): запись `client.stall_seen`, с этого момента считается застой; смена
  кода при том же исполнителе отсчет не сбрасывает, в сообщении код и слова текущие (приемка PR 964, Н1);
- после оповещения смена кода тоже начинает новый отсчет: это уже другая причина;
- шаг blocked с тем же исполнителем дольше порога (`THRESHOLD`: ждем клиента 72 часа, команду или сервер 24 часа):
  шаг попадает в общее сообщение команде в Telegram (`alerts.send`), после доставки запись `client.stall_alert`;
  повторно не шлется, пока шаг не сдвинется (один раз на причину: шаг и исполнитель);
- шаг сдвинулся (сделан, ждет другого шага или сменился исполнитель): `client.stall_cleared` или новый
  `client.stall_seen`; новая причина считается заново;
- чата оповещений нет (ни привязанного в админке, ни `TELEGRAM_ALERT_CHAT_ID`; `alerts.resolve_chat`, решение 1228):
  отправка не пробуется и записей о ней нет, застой виден в карточке;
- неудачная отправка при заданном чате: одна запись `client.stall_alert_failed` на проход, следующая попытка не
  раньше, чем через `RETRY_FAILED` (приемка PR 964, С1);
- сообщение собирается по пределу длины `alerts.MAX_TEXT`: доставленными отмечаются только вошедшие строки (С2).
Клиент с остановленным обслуживанием (`service_hold`: пауза, закрытие, удаление, сайт отключен) не оповещается: его
открытые застои закрываются. Так же и с проектами, которые не клиенты: тестовыми и пустыми проектами сотрудников
(`client_overview.not_client_ids`).
Если ход работы клиента не посчитался (`progress.build` упал), это свой застой `progress_failed` за командой с порогом
24 часа и одним сообщением (Issue #1271): иначе клиент, у которого расчет падает всегда, молчал бы. Уже открытые
застои его шагов при этом не меняются и не присылаются; первый удачный расчет закрывает `progress_failed`.

Состояние хранится в журнале платформы (`platform_audit_log`, object_id = id клиента, detail: шаг, код, исполнитель),
как у оповещений по заявкам на удаление (`deletion_alerts`): новых таблиц и миграции нет. Отметка последнего расчета
(`client.stall_scan`) это одна строка, время в ней обновляется: журнал админки не получает 24 записи в сутки.
В тексте сообщения только адрес сайта клиента (домен, без пути), название шага, слова сервера о причине и ссылка в
карточку клиента (решение 1873): без названий клиентов, имен, почт, телефонов и полных адресов сайтов (Telegram
зарубежный сервис, 152-ФЗ; правило `alerts`). Одно сообщение на проход, не больше `MAX_LINES` строк: остальное уходит
следующим проходом. Сбой публикации (`publish_problem`) публикатор сообщает сразу (решения 93 и 95); здесь он
приходит через сутки напоминанием.

Запускается проходом `echo-notify` (каждые 5 минут), но считает не чаще раза в час (`client.stall_scan`), и вручную:
`python -m echo_api.client_stall` (по тому же правилу «не чаще раза в час») или с `--force`: расчет сразу, даже если
предыдущий был только что. `--force` не меняет пороги, «одно сообщение на причину» и паузу `RETRY_FAILED` после
неудачной отправки. Сбой здесь сводкам клиентам не мешает.
"""
import logging
import sys
import uuid
from collections import Counter
from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from echo_api import (
    alert_sites,
    alerts,
    client_overview,
    domain_moves,
    hidden_projects,
    service_hold,
    stall_words,
    tg_format,
)
from echo_api import client_progress as progress
from echo_api.models import Client, PlatformAuditLog, Site
from echo_api.publishing import old_prices

log = logging.getLogger("echo_api.client_stall")

SEEN, CLEARED, ALERT, FAILED, SCAN = ("client.stall_seen", "client.stall_cleared", "client.stall_alert",
                                      "client.stall_alert_failed", "client.stall_scan")
NOTE = "client.stall_note"  # до оповещения сменилась причина: отсчет тот же, в очереди новая причина
STATE_ACTIONS = (SEEN, CLEARED, ALERT, NOTE)
THRESHOLD = {"client": timedelta(hours=72), "team": timedelta(hours=24), "system": timedelta(hours=24)}
SCAN_EVERY = timedelta(minutes=55)  # таймер раз в 5 минут, расчет хода работы раз в час
RETRY_FAILED = timedelta(hours=6)
MAX_LINES = 15
DIGEST = "client.queue_digest"  # суточная сводка очереди ушла
DIGEST_FAILED = "client.queue_digest_failed"  # отдельно от FAILED: сбой сводки не должен глушить оповещения о застое
DIGEST_HOURS = range(10, 20)  # по Москве
DIGEST_WHO = ("team", "client")  # что доделывает сервер, команду не ждет: в утренней таблице этого нет
# нерабочие праздничные дни (статья 112 ТК РФ); переносы выходных по годам не учитываются
HOLIDAYS = frozenset([(1, d) for d in range(1, 9)] + [(2, 23), (3, 8), (5, 1), (5, 9), (6, 12), (11, 4)])
MSK = ZoneInfo("Europe/Moscow")

LOCK_KEY = 1257_001  # pg_try_advisory_lock: ручной запуск и таймер не шлют одно сообщение дважды (Н2)
OLD_PRICES = "Поправить цены в вышедших статьях: %d"
OLD_PRICES_TEXT = "В брифе сменились цены, а в вышедших статьях прежние. Список: «Ждет решения»."
PROGRESS_FAILED = "progress_failed"  # ход работы не посчитался: не шаг из `progress.STEPS`
PROGRESS_FAILED_TEXT = ("Расчет падает с ошибкой, в карточке вместо хода работы «нет данных»: смотрите журнал службы "
                        "echo-notify.")


def _aware(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=UTC)


def open_stalls(db: Session, client_ids=None) -> dict[tuple[str, str], dict]:
    """{(client_id, step): {code, who, since, alerted}} для шагов, у которых последний `seen` не закрыт `cleared`.
    Один запрос по журналу (только действия состояния застоя), порядок по id: последнее событие решает. События до
    последнего `cleared` шага отсеивает база: журнал за годы работы сюда не читается."""
    key_of = (PlatformAuditLog.object_id, PlatformAuditLog.detail["step"].as_string())
    query = select(PlatformAuditLog.id, PlatformAuditLog.action, PlatformAuditLog.object_id, PlatformAuditLog.detail,
                   PlatformAuditLog.created_at, func.max(PlatformAuditLog.id).filter(PlatformAuditLog.action == CLEARED)
                   .over(partition_by=key_of).label("cleared")).where(PlatformAuditLog.action.in_(STATE_ACTIONS))
    if client_ids is not None:
        query = query.where(PlatformAuditLog.object_id.in_([str(c) for c in client_ids]))
    e = query.subquery()
    out: dict[tuple[str, str], dict] = {}
    for action, obj, detail, at in db.execute(
            select(e.c.action, e.c.object_id, e.c.detail, e.c.created_at)
            .where(e.c.id > func.coalesce(e.c.cleared, 0)).order_by(e.c.id)):
        step = (detail or {}).get("step")
        if not step:
            continue
        key = (obj, step)
        if action == SEEN:
            out[key] = {"code": detail.get("code"), "who": detail.get("who"), "text": detail.get("text", ""),
                        "since": _aware(at), "alerted": False}
        elif action == NOTE:
            if key in out:
                out[key].update(code=detail.get("code"), text=detail.get("text", ""))
        elif key in out:  # ALERT: запоминаем, о какой причине сообщили
            out[key]["alerted"] = True
            out[key]["code"] = (detail or {}).get("code")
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
    limit = THRESHOLD.get(state["who"])
    return limit is not None and moment - state["since"] >= limit


def _order(step: str) -> int:
    """Место шага в пути клиента для сортировки сообщения; сбой расчета раньше шагов."""
    return progress.STEPS.index(step) if step in progress.STEPS else -1


def _days(delta: timedelta) -> str:
    hours = int(delta.total_seconds() // 3600)
    return "%d ч" % hours if hours < 48 else "%d дн." % (hours // 24)


def scan(db: Session, moment: datetime) -> tuple[Counter, list[dict]]:
    """Один расчет по всем клиентам: пишет seen и cleared, возвращает счетчики и застои, которым пора оповещение."""
    counts: Counter = Counter()
    known = open_stalls(db)
    due = []
    unissued = domain_moves.unissued_ids(db)  # карточка переноса домена без владельца: работы по ней еще нет
    skip = client_overview.not_client_ids(db) | hidden_projects.ids(db)  # очередь уходит в общий чат команды
    clients = db.execute(select(Client.id, Client.slug).order_by(Client.created_at, Client.id)).all()
    sites = alert_sites.site_names(db, [cid for cid, _ in clients])
    for cid, slug in clients:
        mine = {step: v for (obj, step), v in known.items() if obj == str(cid)}
        why = "domain_move" if cid in unissued else "not_client" if cid in skip else None
        if why is None and service_hold.service_hold(db, cid) is not None:
            why = "service_hold"
        if why is not None:
            for step in mine:
                _log(db, CLEARED, cid, moment, step=step, why=why)
            db.commit()
            counts["held"] += 1
            continue
        try:
            built = progress.build(db, db.get(Client, cid))
        except Exception as exc:  # noqa: BLE001 - один клиент не должен остановить остальных
            db.rollback()
            log.error("Ход работы клиента %s не посчитан: %s", slug, type(exc).__name__)
            counts["failed"] += 1
            state = mine.get(PROGRESS_FAILED)
            if state is None:
                _log(db, SEEN, cid, moment, step=PROGRESS_FAILED, code=PROGRESS_FAILED, who="team",
                     text=PROGRESS_FAILED_TEXT)
                db.commit()
                counts["seen"] += 1
            elif _due(state, moment):
                due.append({"client_id": cid, "slug": slug, "site": sites[cid], "step": PROGRESS_FAILED,
                            "code": PROGRESS_FAILED, "who": "team", "title": stall_words.UNKNOWN,
                            "text": PROGRESS_FAILED_TEXT,
                            "age": moment - state["since"]})
            continue
        blocked = {s["key"]: s for s in built["steps"] if s["state"] == "blocked"}
        for step in mine.keys() - blocked.keys():
            _log(db, CLEARED, cid, moment, step=step)
            counts["cleared"] += 1
        for step, s in blocked.items():
            state = mine.get(step)
            # смена кода до оповещения не сброс (Н1); после оповещения новая причина считается заново
            if state is None or state["who"] != s["who"] or (state["alerted"] and state["code"] != s["code"]):
                _log(db, SEEN, cid, moment, step=step, code=s["code"], who=s["who"], text=s["text"])
                counts["seen"] += 1
                continue
            # очередь читает слова причины из журнала: при той же причине они тоже меняются (время следующей попытки)
            if ((not state["alerted"] and state["code"] != s["code"])
                    or (state["text"] != s["text"] and state["code"] == s["code"])):
                _log(db, NOTE, cid, moment, step=step, code=s["code"], text=s["text"])
            if _due(state, moment):
                due.append({"client_id": cid, "slug": slug, "site": sites[cid], "step": step, "code": s["code"],
                            "who": s["who"], "title": stall_words.todo(step, s["who"], s["code"]), "text": s["text"],
                            "age": moment - state["since"]})
        db.commit()
        counts["clients"] += 1
    return counts, due


HEAD = "Что доделать по клиентам"
MORE = "И еще застоев: %d (придут следующим сообщением)."


def _by_client(items: list[dict]) -> dict[str, list[dict]]:
    """Строки по клиентам, порядок клиентов по первой (самой давней) строке."""
    out: dict[str, list[dict]] = {}
    for x in items:
        out.setdefault(x["slug"], []).append(x)
    return out


def _part(lines: list, rich: list, title: str, columns: list, entries: list[tuple]) -> None:
    """Часть сообщения: таблица «клиент, дело» и под ней ссылки в карточки. entries: (подпись сайта, сайт для ссылки,
    client_id, ячейки после клиента, строка простого текста)."""
    rows, links = [], []
    for label, site, client_id, cells, line in entries:
        lines.append(line)
        rows.append([label, *cells])
        link = alert_sites.client_link(client_id)
        if link is not None:
            lines.append("Открыть: " + link)
            links.append(alert_sites.anchor(link, site))
    head = "<h4>%s</h4>" % title if title else ""
    rich.append(head + tg_format.table(columns, rows))
    if links:
        rich.append("<p>Открыть: %s</p>" % ", ".join(links))


def message(items: list[dict], more: int) -> str:
    """Пара слов на клиента и ссылка (слова Кати и Дарины 29.12.2026): что сделать, без объяснений причины. Части по
    тому, кто действует; причина и срок остаются в карточке клиента."""
    lines, rich = [HEAD], ["<h3>%s</h3>" % HEAD]
    for who, title, column in DIGEST_PARTS:
        groups = _by_client([x for x in items if x["who"] == who]).values()
        entries = []
        for group in groups:
            site, tasks = group[0]["site"], _tasks(group)
            entries.append((site, site, group[0]["client_id"], (tasks,),
                            "- %s: %s." % (site, tasks[0].lower() + tasks[1:])))
        if entries:
            lines += ["", title]
            _part(lines, rich, title, ["Клиент", column], entries)
    if more:
        lines += ["", MORE % more]
        rich.append("<p>%s</p>" % (MORE % more))
    return tg_format.Alert("\n".join(lines), "".join(rich), ("Открыть клиентов", "/admin/clients"))


def pack(due: list[dict], limit: int | None = None) -> tuple[list[dict], int]:
    """Сколько застоев войдет в одно сообщение: не больше `MAX_LINES` и не длиннее `limit` вместе со строкой «И еще»
    (alerts.send режет текст по `MAX_TEXT`: отрезанная строка считалась бы доставленной, приемка PR 964, С2)."""
    limit = alerts.MAX_TEXT if limit is None else limit
    sent: list[dict] = []
    for x in due[:MAX_LINES]:
        rest = len(due) - len(sent) - 1
        if sent and len(message(sent + [x], rest)) > limit:
            break
        sent.append(x)
    return sent, len(due) - len(sent)


def chat_set() -> bool:
    """Есть ли чат оповещений команды (привязанный в админке или из окружения). Нет: отправку не пробуем и записей о
    ней не пишем (приемка PR 964, С1)."""
    return bool(alerts.resolve_chat())


def _send_blocked(db: Session, moment: datetime, failed: str = FAILED) -> bool:
    """После неудачной отправки следующая попытка не раньше `RETRY_FAILED`: одна запись на проход, а не на застой."""
    return db.scalar(select(PlatformAuditLog.id).where(
        PlatformAuditLog.action == failed, PlatformAuditLog.created_at > moment - RETRY_FAILED).limit(1)) is not None


def run(factory, notify=alerts.send, now: datetime | None = None, force: bool = False, ready=chat_set) -> Counter:
    """Проход: не чаще раза в `SCAN_EVERY` (force: всегда), расчет, одно сообщение, отметки доставки. Один проход за
    раз (advisory lock на время прохода): ручной запуск во время таймера пропускается."""
    moment = now or datetime.now(UTC)
    with factory() as lock_db:
        if not lock_db.scalar(select(func.pg_try_advisory_lock(LOCK_KEY))):
            return Counter({"skipped_busy": 1})
        try:
            return _run(factory, notify, moment, force, ready)
        finally:
            lock_db.scalar(select(func.pg_advisory_unlock(LOCK_KEY)))


def _run(factory, notify, moment: datetime, force: bool, ready) -> Counter:
    with factory() as db:
        if not force and db.scalar(select(PlatformAuditLog.id).where(
                PlatformAuditLog.action == SCAN, PlatformAuditLog.created_at > moment - SCAN_EVERY).limit(1)):
            return Counter({"skipped_recent": 1})
        if not db.execute(update(PlatformAuditLog).where(PlatformAuditLog.action == SCAN)
                          .values(created_at=moment)).rowcount:
            _log(db, SCAN, "", moment)
        db.commit()
        counts, due = scan(db, moment)
        blocked_send = bool(due) and _send_blocked(db, moment)
        db.rollback()
    if not due:
        return counts
    if not ready():
        counts["no_chat"] += len(due)
        return counts
    if blocked_send:
        counts["send_waiting"] += len(due)
        return counts
    due.sort(key=lambda x: (-x["age"], x["slug"], _order(x["step"])))
    sent, more = pack(due)
    try:
        ok = bool(notify(message(sent, more)))
    except Exception as exc:  # noqa: BLE001 - сбой транспорта: повтор через RETRY_FAILED
        log.error("Оповещение о застое не отправлено: %s", type(exc).__name__)
        ok = False
    with factory() as db:
        if ok:
            for x in sent:
                _log(db, ALERT, x["client_id"], moment, step=x["step"], code=x["code"])
        else:
            _log(db, FAILED, "", moment, lines=len(sent))
        db.commit()
    counts["sent" if ok else "send_failed"] += len(sent)
    if more > 0:
        counts["deferred"] += more
    return counts


def queue(db: Session, moment: datetime) -> list[dict]:
    """Очередь оператора (Issue #626): все, что сейчас мешает по клиентам, самое давнее первым. Застои читает из журнала
    состояния: расчет раз в час ведет `run`, здесь работа по клиентам не пересчитывается. Вышедшие статьи с прежней
    ценой (Issue #388) это не застой шага, они считаются здесь же и команде уходят в суточной сводке."""
    known = open_stalls(db)
    for x in old_prices.queue(db, moment):
        known[(str(x["client_id"]), old_prices.STEP)] = {
            "code": None, "who": "team", "since": _aware(x["since"]), "title": OLD_PRICES % x["articles"],
            "text": OLD_PRICES_TEXT}
    if not known:
        return []
    # метку «тестовый» видно в очереди сразу, не дожидаясь ближайшего расчета
    ids = {obj for obj, _ in known} - {str(cid) for cid in client_overview.not_client_ids(db)}
    clients = {str(cid): (name, slug, url) for cid, name, slug, url in db.execute(
        select(Client.id, Client.name, Client.slug, Site.url).outerjoin(Site, Site.client_id == Client.id)
        .where(Client.id.in_([uuid.UUID(i) for i in ids])))}
    out = []
    for (obj, step), v in known.items():
        if obj not in clients:
            continue
        name, slug, url = clients[obj]
        out.append({"client_id": obj, "client_name": name, "slug": slug, "site_url": url, "step": step,
                    "title": v.get("title") or stall_words.todo(step, v["who"], v["code"]),
                    "text": v["text"], "who": v["who"],
                    "since": v["since"].isoformat(),
                    "hours": max(0, int((moment - v["since"]).total_seconds() // 3600))})
    out.sort(key=lambda x: (x["since"], x["slug"], _order(x["step"])))
    return out


# Части оповещения о застое по порядку: кто действует, заголовок, подпись столбца с делом
DIGEST_PARTS = (("client", "Напомнить клиенту", "Что ему сделать"),
                ("team", "Сделать нам", "Что сделать"),
                ("system", "Доделывает сервер", "Чего ждем"))
DIGEST_HEAD = "Ждет вас"


def _tasks(group: list[dict]) -> str:
    """Дела одного клиента одной фразой: «Подключить Яндекс, пройти «Подключение блога»»."""
    titles = list(dict.fromkeys(x["title"] for x in group))
    return ", ".join([titles[0], *(t[0].lower() + t[1:] for t in titles[1:])])


def _waiting(group: list[dict]) -> str:
    """Что ждет команду по клиенту: сначала наши дела, потом о чем напомнить ему."""
    ours = [x for x in group if x["who"] != "client"]
    theirs = [x for x in group if x["who"] == "client"]
    parts = [_tasks(ours)] if ours else []
    if theirs:
        said = _tasks(theirs)
        parts.append("Напомнить: " + said[0].lower() + said[1:])
    return ". ".join(parts)


def digest_message(items: list[dict], no_site: frozenset = frozenset()) -> str:
    """Одна таблица «Ждет вас»: строка на клиента, пара слов и ссылка в его карточку, без объяснений и сроков
    (слова Кати 29.12.2026). Самое давнее сверху. `no_site`: client_id без сайта, у них вместо адреса метка проекта,
    об этом и пишем. Не влезает в сообщение: строк меньше, остальные названы числом."""
    groups = sorted(_by_client(items).values(), key=lambda g: -max(x["hours"] for x in g))
    for limit in range(MAX_LINES, 0, -1):
        message = _digest(groups, no_site, limit)
        if len(message) <= alerts.MAX_TEXT:
            break
    return message


def _digest(groups: list, no_site: frozenset, limit: int) -> tg_format.Alert:
    lines, rich = [DIGEST_HEAD], ["<h3>%s</h3>" % DIGEST_HEAD]
    entries = []
    for group in groups[:limit]:
        client_id = group[0]["client_id"]
        site = alert_sites.site_name(group[0].get("site_url"), group[0]["slug"])
        label = site + (", сайт не добавлен" if client_id in no_site else "")
        words = _waiting(group)
        entries.append((label, site, client_id, (words,), "- %s: %s." % (label, words[0].lower() + words[1:])))
    _part(lines, rich, "", ["Клиент", "Что сделать"], entries)
    if len(groups) > limit:
        rest = "И еще клиентов: %d." % (len(groups) - limit)
        lines.append(rest)
        rich.append("<p>%s</p>" % rest)
    return tg_format.Alert("\n".join(lines), "".join(rich), ("Открыть список клиентов", "/admin/clients?tab=stalls"))


def workday(day: date) -> bool:
    return day.weekday() < 5 and (day.month, day.day) not in HOLIDAYS


def daily(factory, notify=alerts.send, now: datetime | None = None, ready=chat_set) -> Counter:
    """Утренняя таблица «Ждет вас»: раз в рабочий день с 10:00 по Москве (позже 20:00 не шлется), пустая не шлется.
    Повторяется каждый рабочий день, пока шаг не сдвинется."""
    moment = now or datetime.now(UTC)
    local = moment.astimezone(MSK)
    if local.hour not in DIGEST_HOURS:
        return Counter()
    if not workday(local.date()):
        return Counter({"skipped_rest": 1})
    day_start = local.replace(hour=0, minute=0, second=0, microsecond=0).astimezone(UTC)
    with factory() as lock_db:
        if not lock_db.scalar(select(func.pg_try_advisory_lock(LOCK_KEY))):
            return Counter({"skipped_busy": 1})
        try:
            with factory() as db:
                if db.scalar(select(PlatformAuditLog.id).where(
                        PlatformAuditLog.action == DIGEST, PlatformAuditLog.created_at >= day_start).limit(1)):
                    return Counter()
                # без исполнителя (запрет по доле страниц) это не застой: снимется сам, делать нечего
                # скрытый проект в общий чат не называем (решение 1687): в списке его видит только суперадмин
                hidden = {str(cid) for cid in hidden_projects.ids(db)}
                items = [x for x in queue(db, moment) if x["who"] in DIGEST_WHO and x["client_id"] not in hidden]
                if not items or not ready() or _send_blocked(db, moment, DIGEST_FAILED):
                    return Counter()
                with_site = {str(c) for c in db.scalars(select(Site.client_id))}
                no_site = frozenset(x["client_id"] for x in items if x["client_id"] not in with_site)
            try:
                ok = bool(notify(digest_message(items, no_site)))
            except Exception as exc:  # noqa: BLE001 - сбой транспорта: повтор через RETRY_FAILED
                log.error("Сводка очереди не отправлена: %s", type(exc).__name__)
                ok = False
            with factory() as db:
                _log(db, DIGEST if ok else DIGEST_FAILED, "", moment)
                db.commit()
            return Counter({"sent" if ok else "not_sent": 1})
        finally:
            lock_db.scalar(select(func.pg_advisory_unlock(LOCK_KEY)))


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
