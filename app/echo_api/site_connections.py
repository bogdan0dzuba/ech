"""Что именно подключено на сайте, для строки «Мои сайты» (Issue #1316): счетчик, сайт Вебмастера, канал, сообщество и
последний отчет в Telegram. Только чтение, названия и открытые адреса того, куда выходят статьи и анонсы: ни ключей, ни
чисел. Свежесть данных Google не отдаем (решение 110), дата у Google это проверка доступа (`client_stage`)."""
import re
from datetime import date
from urllib.parse import urlsplit

from sqlalchemy import and_, or_, select
from sqlalchemy import text as sql_text
from sqlalchemy.dialects.postgresql import distinct_on
from sqlalchemy.orm import Session

from echo_api import client_stage, dzen_setup, publish_connection, service_hold
from echo_api import webmaster as wm
from echo_api.models import (
    Client,
    ClientBlog,
    NotifyChat,
    NotifyReportMessage,
    Site,
    TgChannel,
    ThreadsChannelAccess,
    VkChannelAccess,
    now,
)
from echo_api.notify import link
from echo_api.notify import report as notify_report
from echo_api.publishing import crosspost

STATE = {"off": "off", "todo": "act", "reauth": "act", "problem": "act", "waiting": "wait", "error": "wait"}
PUBLISH = {"connected": "on", "manual": "on", "action_required": "off", "developer_pending": "wait",
           "team_pending": "wait", "error": "act"}
CHANNEL = {"active": "on", "needs_action": "act"}
# отправку отменил человек или остановка работ, причины пишет notify.link.cancel_pending: это не сбой. chat_not_allowed
# пишет notify.sender: к отправке чат уже был на паузе, без согласия или его человеку отключили вход
CHOSEN = ("paused", "kind_removed", "stopped", "unlinked", "service_hold", "chat_not_allowed")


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


def _telegram_url(username: str | None) -> str | None:
    """Адрес есть только у канала с публичным именем: ссылка t.me/c/... открывается лишь у подписчиков."""
    return "https://t.me/" + username if username and re.fullmatch(r"[A-Za-z0-9_]{4,32}", username) else None


def _site_url(db: Session, site: Site, kind: str | None) -> str | None:
    """Где на сайте читают статьи: раздел, подтвержденный поддомен блога или сам сайт, куда статьи кладет Echo AI."""
    if site.blog_url:
        return site.blog_url
    if kind == "blog":
        host = db.scalar(select(ClientBlog.host).where(ClientBlog.client_id == site.client_id,
                                                       ClientBlog.verified_at.is_not(None)))
        return "https://%s/" % host if host else None
    return site.url if kind in ("wordpress", "repo") else None


def _notify(db: Session, client_id) -> tuple[str, str | None, str | None]:
    """Чаты уведомлений этого сайта: (состояние, названия, пометка). Работает чат, в который отправка пишет: та же
    проверка, что в `notify/sender.py`. silent: чаты есть, но ни в один сообщения не уходят (пауза, /stop, нет согласия,
    не выбрано, что присылать, вход человека отключен, полная остановка клиента)."""
    chats = db.scalars(select(NotifyChat).where(NotifyChat.client_id == client_id, NotifyChat.status != "unlinked")
                       .order_by(NotifyChat.linked_at, NotifyChat.id)).all()
    if not chats:
        return "off", None, None
    names = lambda rows: ", ".join(dict.fromkeys(  # noqa: E731
        "личный чат" if c.chat_type == "private" else c.title or "группа" for c in rows))
    if any(c.status == "blocked" for c in chats):
        return "act", names(chats), None
    allowed = set(db.scalars(select(NotifyChat.id).where(NotifyChat.client_id == client_id,
                                                         sql_text(link.person_allowed()))))
    live = [c for c in chats if c.id in allowed and c.status == "active" and c.paused_at is None
            and c.consent_at is not None and c.kinds]
    if not live or service_hold.is_held(db, client_id, service_hold.FULL):
        return "act", names(chats), "silent"
    return "on", names(live), None  # молчащий чат среди работающих не называем


def view(db: Session, client_id, owner: bool = False) -> list[dict]:
    """[{key, state, name, kind, url, autopost, checked_at, checked, note, optional}] в порядке показа, состояния как в
    сводке `sites_overview`. name None: имени нет или не подключено. note: no_visits или stale только у Яндекса
    (свежесть чисел Google не отдаем), silent у чатов: сообщения не уходят. optional: можно не подключать (второй
    источник Google уже есть, Дзен, чаты уведомлений). url: публичный адрес, где читают статьи или анонсы; у сайта
    только при готовом подключении: сломанный поддомен и блог прежнего сайта не показываем. autopost: разрешены ли
    анонсы в канале.
    Строка notify только владельцу, как чаты в `site_report.view`."""
    site = db.scalar(select(Site).where(Site.client_id == client_id))
    sources = client_stage.source_states(db, [client_id])[client_id]
    names = {} if site is None else {
        "metrika": str(site.metrika_counter_id) if site.metrika_counter_id else None,
        "webmaster": urlsplit(wm.origin_of(site.webmaster_host_id or "") or "").hostname,
        "gsc": _gsc(site.gsc_site_url), "ga4": site.ga4_property_id}
    pair, out = google(sources), []

    def add(key, state, name=None, kind=None, at=None, checked=None, note=None, optional=False, url=None,
            autopost=None):
        off = state == "off"
        out.append({"key": key, "state": state, "name": None if off else name or None, "kind": None if off else kind,
                    "checked_at": None if off else at, "checked": checked if at and not off else None, "note": note,
                    "optional": optional, "url": None if off else url, "autopost": None if off else autopost})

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
        add("site", state, kind=kind and ("manual" if kind["state"] == "manual" else kind["kind"]),
            url=_site_url(db, site, kind["kind"] if kind else None) if state == "on" else None)
    tg = db.scalar(select(TgChannel).where(TgChannel.client_id == client_id))
    vk = db.scalar(select(VkChannelAccess).where(VkChannelAccess.client_id == client_id))
    for key, channel, row, name, url in (
            ("telegram", "tg", tg, tg and (tg.chat_title or tg.chat_username and "@" + tg.chat_username),
             tg and _telegram_url(tg.chat_username)),
            ("vk", "vk", vk, vk and (vk.group_name or vk.screen_name),
             vk and vk.group_id and "https://vk.com/club%d" % vk.group_id)):
        at = row.checked_at.isoformat() if row is not None and row.checked_at else None
        add(key, CHANNEL.get(row.status, "off") if row is not None else "off", name, at=at, checked="access",
            url=url or None, autopost=crosspost.enabled(db, client_id, channel) if row is not None else None)
    threads = db.scalar(select(ThreadsChannelAccess).where(ThreadsChannelAccess.client_id == client_id))
    if threads is not None and threads.status != "revoked":  # не подключен: строки нет, канал открыт не всем
        add("threads", CHANNEL[threads.status], "@%s" % threads.username, checked="access",
            at=threads.checked_at.isoformat() if threads.checked_at else None,
            url="https://www.threads.com/@%s" % threads.username, autopost=crosspost.enabled(db, client_id, "threads"))
    dzen = db.scalar(select(Client.dzen_url).where(Client.id == client_id))  # адрес со слов владельца, перенос не видим
    try:
        said = dzen_setup.news(db, client_id, now())
    except Exception:  # noqa: BLE001 - как у сайта выше: сбой чтения не роняет весь список
        db.rollback()
        said = None
    add("dzen", "act" if said else "on" if dzen else "off", dzen and dzen.removeprefix("https://"), url=dzen,
        optional=not dzen, note=said and said[0])
    if owner:
        state, name, note = _notify(db, client_id)
        add("notify", state, name, note=note, optional=state == "off")
    return out


def reports(db: Session, ids: list) -> dict:
    """{client_id: {auto, sent_at, week_start, problem}}. auto: отчет за неделю или месяц приходит сам хотя бы
    в один чат (то же условие, что у сборки, `notify_report.enqueue`). Остальное о недельном.
    sent_at: когда бот последний раз отправил отчет, сам или по нажатию.
    problem: что с неделей не старше отправленной: failed (не ушла), unknown (ответа Telegram нет, могла дойти)."""
    auto = set(db.scalars(select(NotifyChat.client_id).where(NotifyChat.client_id.in_(ids),
                                                             *notify_report.listening())))
    rows = {cid: {} for cid in ids}
    m = NotifyReportMessage
    # Отмена человеком (CHOSEN) и все в отвязанном, остановленном или выключенном чате это не сбой. Последняя строка
    # каждого состояния на сайт: число строк не растет с числом недель.
    listens = or_(and_(*notify_report.weekly()), NotifyChat.status == "blocked")
    for cid, status, week, at in db.execute(
            select(m.client_id, m.status, m.week_start, m.send_started_at).join(NotifyChat, NotifyChat.id == m.chat_id)
            .where(m.client_id.in_(ids), m.period == "week", or_(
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
