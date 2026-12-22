"""Что именно подключено на сайте, для строки «Мои сайты» (Issue #1316): счетчик, сайт Вебмастера, канал, сообщество и
последний отчет в Telegram. Только чтение и только названия: ни ключей, ни чисел. Свежесть данных Google не отдаем
(решение 110), дата у Google это проверка доступа (`client_stage`)."""
from datetime import date
from urllib.parse import urlsplit

from sqlalchemy import and_, or_, select
from sqlalchemy.dialects.postgresql import distinct_on
from sqlalchemy.orm import Session

from echo_api import client_stage, publish_connection
from echo_api import webmaster as wm
from echo_api.models import NotifyChat, NotifyReportMessage, Site, TgChannel, VkChannelAccess
from echo_api.notify import report as notify_report

STATE = {"off": "off", "todo": "act", "reauth": "act", "problem": "act", "waiting": "wait", "error": "wait"}
PUBLISH = {"connected": "on", "manual": "on", "action_required": "off", "developer_pending": "wait",
           "team_pending": "wait", "error": "act"}
CHANNEL = {"active": "on", "needs_action": "act"}
# отправку отменил человек или остановка работ, причины пишет notify.link.cancel_pending: это не сбой
CHOSEN = ("paused", "kind_removed", "stopped", "unlinked", "service_hold")


def _gsc(value: str | None) -> str | None:
    """Ресурс Search Console как адрес: sc-domain:имя или адрес-префикс."""
    if not value or value.startswith("sc-domain:"):
        return value.removeprefix("sc-domain:") if value else None
    try:
        return urlsplit(value).hostname
    except ValueError:  # адрес приходит от Google: нечитаемый оставляет сервис без имени, а не роняет список
        return None


def google(sources: dict) -> dict:
    """{gsc, ga4: состояние}. Необязательны порознь: невыбранный при работающем соседе не действие."""
    states = {k: sources[k]["state"] for k in ("gsc", "ga4")}
    if any(s not in ("off", "todo") for s in states.values()):
        return {k: "off" if s == "todo" else s for k, s in states.items()}
    return states


def view(db: Session, client_id) -> list[dict]:
    """[{key, state, name, kind, checked_at, checked, note, optional}] в порядке показа, состояния как в сводке
    `sites_overview`. name None: имени нет или не подключено. note: no_visits или stale, только у Яндекса (свежесть
    чисел Google не отдаем). optional: не подключено, но второй источник Google уже есть."""
    site = db.scalar(select(Site).where(Site.client_id == client_id))
    sources = client_stage.source_states(db, [client_id])[client_id]
    names = {} if site is None else {
        "metrika": str(site.metrika_counter_id) if site.metrika_counter_id else None,
        "webmaster": urlsplit(wm.origin_of(site.webmaster_host_id or "") or "").hostname,
        "gsc": _gsc(site.gsc_site_url), "ga4": site.ga4_property_id}
    pair, out = google(sources), []

    def add(key, state, name=None, kind=None, at=None, checked=None, note=None, optional=False):
        off = state == "off"
        out.append({"key": key, "state": state, "name": None if off else name or None, "kind": None if off else kind,
                    "checked_at": None if off else at, "checked": checked if at and not off else None, "note": note,
                    "optional": optional})

    for key in ("metrika", "webmaster"):
        s = sources[key]
        add(key, STATE.get(s["state"], "on"), names.get(key), at=s["checked_at"], checked=s["checked"],
            note=s["state"] if s["state"] in ("no_visits", "stale") else None)
    for key, other in (("gsc", "ga4"), ("ga4", "gsc")):
        add(key, STATE.get(pair[key], "on"), names.get(key), at=sources[key]["checked_at"],
            checked=sources[key]["checked"], optional=pair[key] == "off" and pair[other] not in ("off", "todo"))
    if site is None:
        add("site", "off")
    else:
        # тот же расчет, что в сводке: сбой чтения это «нет данных», а не ошибка всего списка
        state = PUBLISH.get(publish_connection.states(db, [client_id])[client_id], "unknown")
        kind = None if state in ("off", "unknown") else publish_connection.status(db, client_id)
        add("site", state, kind=kind and ("manual" if kind["state"] == "manual" else kind["kind"]))
    tg = db.scalar(select(TgChannel).where(TgChannel.client_id == client_id))
    vk = db.scalar(select(VkChannelAccess).where(VkChannelAccess.client_id == client_id))
    for key, row, name in (("telegram", tg, tg and (tg.chat_title or tg.chat_username and "@" + tg.chat_username)),
                           ("vk", vk, vk and (vk.group_name or vk.screen_name))):
        at = row.checked_at.isoformat() if row is not None and row.checked_at else None
        add(key, CHANNEL.get(row.status, "off") if row is not None else "off", name, at=at, checked="access")
    return out


def reports(db: Session, ids: list) -> dict:
    """{client_id: {auto, sent_at, week_start, problem}}. auto: отчет приходит сам хотя бы в один чат (то же условие,
    что у сборки недели, `notify_report.enqueue`). sent_at: когда бот последний раз отправил отчет, сам или по нажатию.
    problem: что с неделей не старше отправленной: failed (не ушла), unknown (ответа Telegram нет, могла дойти)."""
    auto = set(db.scalars(select(NotifyChat.client_id).where(NotifyChat.client_id.in_(ids), *notify_report.weekly())))
    rows = {cid: {} for cid in ids}
    m = NotifyReportMessage
    # Отмена человеком (CHOSEN) и все в отвязанном, остановленном или выключенном чате это не сбой. Последняя строка
    # каждого состояния на сайт: число строк не растет с числом недель.
    listens = or_(and_(*notify_report.weekly()), NotifyChat.status == "blocked")
    for cid, status, week, at in db.execute(
            select(m.client_id, m.status, m.week_start, m.send_started_at).join(NotifyChat, NotifyChat.id == m.chat_id)
            .where(m.client_id.in_(ids), or_(
                m.status == "sent", and_(m.status.in_(("failed", "unknown")), listens),
                and_(m.status == "cancelled", listens, or_(m.error.is_(None), m.error.not_in(CHOSEN)))))
            .ext(distinct_on(m.client_id, m.status))
            .order_by(m.client_id, m.status, m.week_start.desc(), m.send_started_at.desc().nulls_last())):
        rows[cid][status] = (week, at)
    out = {}
    for cid, got in rows.items():
        week, at = got.get("sent", (date.min, None))
        lost = max((got[s][0] for s in ("failed", "cancelled") if s in got), default=None)
        unsure = got["unknown"][0] if "unknown" in got else None
        # одна неделя уходит в несколько чатов: сбой в одном не прячем за отправкой в другой
        problem = "failed" if lost and lost >= max(week, unsure or date.min) else \
            "unknown" if unsure and unsure >= week else None
        out[cid] = {"auto": cid in auto, "sent_at": at.isoformat() if at else None,
                    "week_start": week.isoformat() if "sent" in got else None, "problem": problem}
    return out
