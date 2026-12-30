"""Подключение Дзена по шагам (Issue #1928): метатег сайта, число подписчиков и что Дзен ответил о ленте.

Клиент копирует метатег в Студии Дзена и вставляет в кабинет. На сайт его ставим мы: в блог на поддомене следующей
доставкой (`blog.export`), в WordPress сразу, через плагин Echo AI Connect. Нет доступа к сайту: кабинет дает готовое
задание. Стоит ли метатег, решает только чтение главной страницы сайта. Подтвердил ли сайт и принял ли ленту сам Дзен,
отсюда не видно: это отметки клиента, и кабинет так их и называет.

Строка привязана к имени сайта: сменили сайт или блог, прежние метатег и отметки не действуют.
"""
import os
import re
from datetime import datetime, timedelta
from urllib.parse import urlsplit

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from echo_api import crypto, dzen_feed, site_probe, wp_credentials
from echo_api.models import Client, DzenSetup, now
from echo_api.publishing.wordpress import EditError, WordPressAdapter

NAME = "zen-verification"
STATUSES = ("sent", "accepted", "rejected")
PAGE_LIMIT = 2 * 1024 * 1024
_NAME = r"""name=["']%s["']""" % NAME
_CODE = r"""content=(?:"([A-Za-z0-9_=+/.:-]{6,200})"|'([A-Za-z0-9_=+/.:-]{6,200})')"""
_TAGS = tuple(re.compile(r"<meta\s+%s\s*/?>" % pair, re.IGNORECASE | re.ASCII)
              for pair in (_NAME + r"\s+" + _CODE, _CODE + r"\s+" + _NAME))
SEEN, ABSENT, NO_DATA = "seen", "absent", "no_data"
# почему плагин не поставил метатег: его нет или он старый, нет права, сайт не ответил. Остальное решает dzen_routes
NO_PLUGIN, FORBIDDEN, FAILED = "no_plugin", "forbidden", "failed"


def parse(raw: str) -> str | None:
    """Код из строки метатега. Остальной HTML не принимаем: на сайт клиента уходит только код этого вида."""
    found = next((m for m in (tag.fullmatch(raw.strip()) for tag in _TAGS) if m), None)
    return (found[1] or found[2]) if found else None


def line(code: str) -> str:
    return '<meta name="%s" content="%s">' % (NAME, code)


def current(db: Session, client_id, host: str | None, lock: bool = False) -> DzenSetup | None:
    """Строка нынешнего сайта. host: имя, на котором лежит лента."""
    query = select(DzenSetup).where(DzenSetup.client_id == client_id)
    if lock:
        query = query.with_for_update().execution_options(populate_existing=True)
    row = db.scalar(query)
    return row if row is not None and host is not None and row.host == host else None


def host_of(db: Session, client_id) -> str | None:
    return urlsplit(dzen_feed.place(db, client_id)[0] or "").hostname


def site_of(db: Session, client_id) -> tuple[str | None, str | None]:
    """(имя сайта, кто ставит на него метатег: blog, plugin, manual). Плагин в подкаталоге главной не управляет."""
    url, managed, _ = dzen_feed.place(db, client_id)
    host = urlsplit(url or "").hostname
    if host is None:
        return None, None
    root = None if managed else dzen_feed.by_plugin(db, client_id, url)
    return host, "blog" if managed else "plugin" if root is not None and not urlsplit(root).path else "manual"


def accepted(db: Session, client: Client) -> bool:
    """Дзен берет статьи лентой: посты Telegram он больше не повторяет."""
    if client.dzen_url is None:
        return False
    row = db.scalar(select(DzenSetup).where(DzenSetup.client_id == client.id))
    return row is not None and row.feed_status == "accepted" and row.host == host_of(db, client.id)


def takes(db: Session, client: Client) -> tuple[bool, bool]:
    """Что Дзен берет с сайта: (статьи, страницы под отрасли и страницы услуг). Наш блог и файл в репозитории
    предложений в ленту не кладут, плагин отдает все записи нашего пользователя. Ленту на своем сайте собирает
    человек клиента, поэтому предложения там не обещаем."""
    fed = accepted(db, client)
    return fed, fed and dzen_feed.address(db, client.id)["plugin"] is not None


def tag_code(db: Session, client_id, host: str) -> str:
    """Код для главной блога. Пусто: метатега нет или он другого сайта."""
    row = current(db, client_id, host)
    return (row.tag_code or "") if row is not None else ""


def forget(db: Session, client_id) -> None:
    db.execute(delete(DzenSetup).where(DzenSetup.client_id == client_id))


def change(db: Session, client_id, host: str, user_id, **values) -> DzenSetup:
    """Записать отметки. Строка прежнего сайта начинается заново. Вызывают под блокировкой проекта."""
    row = db.scalar(select(DzenSetup).where(DzenSetup.client_id == client_id).with_for_update()
                    .execution_options(populate_existing=True))
    if row is not None and row.host != host:
        db.delete(row)
        db.flush()
        row = None
    if row is None:
        row = DzenSetup(client_id=client_id, host=host)
        db.add(row)
    if "tag_code" in values and values["tag_code"] != row.tag_code:  # другой метатег: прежние проверки не о нем
        row.tag_seen_at = row.site_confirmed_at = None
    if "feed_status" in values and values["feed_status"] != row.feed_status:
        row.feed_status_at = now() if values["feed_status"] else None
        # заявка подана или начинается заново: о готовности скажем снова, а сбой считаем с этой минуты
        row.ready_at = row.feed_down_at = row.down_told_at = None
    for key, value in values.items():
        setattr(row, key, value)
    row.updated_by, row.updated_at = user_id, now()
    row.checked_at = None  # обход (dzen_sweep.py) посмотрит в ближайший проход, а не через полсуток
    return row


def mark_seen(db: Session, client_id, host: str, code: str, found: str, wrote: bool) -> bool:
    """Итог чтения сайта. False: пока сайт отвечал, метатег или сайт сменились, итог не о них. Тогда, если мы успели
    записать прежний код (wrote), отметка нового «стоит» больше не верна."""
    row = current(db, client_id, host, lock=True)
    if row is None or row.tag_code != code:
        if row is not None and wrote:
            row.tag_seen_at = None
        return False
    if found != NO_DATA and (row.tag_seen_at is not None) != (found == SEEN):  # сайт не ответил: прежний итог верен
        row.tag_seen_at = now() if found == SEEN else None
    return True


def look(host: str, code: str, fetcher=None) -> str:
    """Стоит ли метатег на главной странице сайта."""
    try:
        r = (fetcher or site_probe.Fetcher(allowed_hosts=site_probe.site_hosts(host))).get("https://%s/" % host,
                                                                                         PAGE_LIMIT)
    except site_probe.ProbeError:
        return NO_DATA
    if r.status != 200:
        return NO_DATA
    if (NAME, code) in [(name, content.strip()) for name, content in site_probe.parse_meta(r.text).metas]:
        return SEEN
    return NO_DATA if r.truncated else ABSENT


def plugin_access(db: Session, client_id, host: str):
    """Доступ к WordPress, который стоит на главной этого имени, или None: ставить метатег нечем."""
    if site_of(db, client_id) != (host, "plugin"):
        return None
    try:
        loaded = wp_credentials.load(db, client_id)
    except crypto.CryptoError:
        return None
    return loaded[0] if loaded else None


def wordpress(creds) -> WordPressAdapter:
    return WordPressAdapter(creds, marker_secret=os.urandom(32))


def install(adapter, code: str) -> str | None:
    """Поставить метатег плагином. None: плагин ответил, что поставил; иначе что мешает."""
    try:
        with adapter:
            return None if adapter.dzen_tag_write(line(code)) == line(code) else FAILED
    except EditError as e:
        return {"not_found": NO_PLUGIN, "forbidden": FORBIDDEN, "auth": FORBIDDEN}.get(e.code, FAILED)


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value else None


def view(row: DzenSetup | None) -> dict:
    row = row or DzenSetup()
    return {"tag": line(row.tag_code) if row.tag_code else None, "tag_seen_at": _iso(row.tag_seen_at),
            "site_confirmed": row.site_confirmed_at is not None, "subscribers": row.subscribers,
            "status": row.feed_status, "status_at": _iso(row.feed_status_at)}


# ---------- о чем сказать клиенту: сводка Telegram и список подключений ----------

DOWN = timedelta(days=1)  # короткий сбой сайта новостью не считаем
TAG, READY, FEED_DOWN = "dzen_tag", "dzen_ready", "dzen_down"
SAY = {
    TAG: ("Метатег Дзена стоит на сайте", "нажмите «Проверить» в Студии Дзена, потом отметьте это в «Подключениях»"),
    READY: ("Лента для Дзена готова", "подайте заявку по шагам в «Подключениях», строка «Дзен»"),
    FEED_DOWN: ("Лента для Дзена не открывается больше суток", "проверьте сайт, Дзен берет статьи оттуда"),
}


def news(db: Session, client_id, at: datetime) -> tuple[str, datetime] | None:
    """(что нужно от клиента, с какого времени). Лента в нашем блоге не открывается: это дело команды, не клиента."""
    client = db.get(Client, client_id)
    if client is None or client.dzen_url is None:
        return None
    row = db.scalar(select(DzenSetup).where(DzenSetup.client_id == client_id))
    if row is None:
        return None
    host, via = site_of(db, client_id)
    if row.host != host:
        return None
    if row.feed_status in ("sent", "accepted"):
        if via != "blog" and row.feed_down_at is not None and row.feed_down_at + DOWN <= at:
            return FEED_DOWN, row.feed_down_at + DOWN
        return None
    if row.feed_status is None and row.site_confirmed_at is None and row.tag_seen_at is not None:
        return TAG, row.tag_seen_at
    if row.feed_status is None and row.ready_at is not None and row.site_confirmed_at is not None \
            and (row.subscribers or 0) >= dzen_feed.NEED_SUBSCRIBERS:
        return READY, row.ready_at
    return None
