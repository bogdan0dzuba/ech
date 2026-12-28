"""Запросы Яндекс Вебмастера для автора тем: файл queries-yandex.tsv канала входа в ech-content (Issue #679).

Катя 23.12.2026 разрешила передавать запросы двух наших сайтов автору тем с каждым набором. До этого вывод с сервера был
закрыт (решения 153 и 980). У внешних клиентов Катя 28.12.2026 разрешила передавать только маскированный список (#1773):
его собирает masked, а выдает и забирает phrases_export своим файлом. Файл этого модуля только для двух наших сайтов.

Границы здесь, а не у вызывающего:
- сайт сверяется по объекту Вебмастера (SITES), чьи запросы и собраны, а не по имени или slug клиента;
- уходят только фраза, показы, клики и средняя позиция; только фразы от MIN_SHOWS показов за период (редкая фраза может
  назвать человека) и после повторного фильтра ПДн: фильтр мог стать строже с тех пор, как снимок записан;
- доступа больше нет (Яндекс отключен или ждет переподключения, сайт сменился, ECHO_WM_QUERIES_EXPORT=off): файл
  в ech-content заменяется пустым WITHDRAWN. История git при этом остается, ее чистит удаление данных
  (docs/DATA-DELETION.md, раздел 7);
- временный сбой сбора или снимок старше 7 дней файл не трогает, но не дольше KEEP.
"""
import hashlib
import os
from datetime import timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from echo_api import access, query_mask
from echo_api import brief as brief_mod
from echo_api import site_health as sh
from echo_api import webmaster_queries as wq
from echo_api.models import Client, Connection, PlatformAuditLog, Site, WmQuery, now

NAME = "queries-yandex.tsv"
ACTION = "content_input.queries"
SITES = frozenset({"lida-ai.ru", "echo-ai.tech"})
MIN_SHOWS = 10
REFRESH = timedelta(days=7)  # снимок меняется каждый день, а коммит в ech-content нужен к набору тем, не ежедневно
HEAD = "# queries_yandex=1"
WITHDRAWN = HEAD + "\n# withdrawn=1\n"
KEEP = timedelta(days=45)  # сбор стоит дольше: файл забирается, автор тем такой и не читает (SITE_MAX_AGE)
# почта на общем сервисе названия не выдает, а слово «почта» запрещать незачем
PUBLIC_MAIL = frozenset("gmail mail yandex ya bk inbox list rambler icloud outlook hotmail".split())
# сайт у Яндекса больше не наш или снимок стерт
LOST = frozenset({"no_site", "no_host", "host_changed", "not_connected", "not_collected", "disabled", "forbidden",
                  "not_found", "token_rejected"})


def enabled() -> bool:
    """Без переменной выключено: ее передает echo-ctl (по умолчанию on), а прежний echo-ctl выключателя не знает."""
    return os.getenv("ECHO_WM_QUERIES_EXPORT") == "on"


def own_site(host_id: str | None) -> bool:
    """host_id Вебмастера: `https:lida-ai.ru:443`."""
    parts = (host_id or "").strip().lower().split(":")
    return len(parts) == 3 and parts[0] in ("http", "https") and parts[1].removeprefix("www.") in SITES


def sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _number(value, form: str) -> str:
    return "нет данных" if value is None else form % value


def _text(row) -> tuple[str, int]:
    lines = []
    for r in row.rows or []:
        query = r["query"]
        # «#» в начале строки файла это комментарий
        if r["shows"] < MIN_SHOWS or query.startswith("#") or wq.looks_personal(query):
            continue
        lines.append("%s\t%d\t%s\t%s" % (query, r["shows"], _number(r.get("clicks"), "%d"),
                                         _number(r.get("position"), "%.1f")))
    head = [HEAD, "# fetched=%s" % row.fetched_at.date().isoformat(),
            "# period=%s" % ("%s..%s" % (row.period_from, row.period_to) if row.period_from else "нет данных"),
            "# min_shows=%d" % MIN_SHOWS,
            "# запрос<TAB>показы<TAB>клики<TAB>средняя позиция"]
    return "\n".join(head + lines) + "\n", len(lines)


def last_log(db: Session, client_id):
    log = PlatformAuditLog
    return db.execute(select(log.created_at, log.detail).where(log.action == ACTION, log.object_id == str(client_id))
                      .order_by(log.created_at.desc(), log.id.desc()).limit(1)).first()


def host_of(db: Session, client_id) -> str | None:
    """Объект Вебмастера клиента, пока Яндекс подключен и выгрузка включена, иначе None."""
    site = db.scalar(select(Site).where(Site.client_id == client_id))
    host = sh.norm_subject(site.webmaster_host_id) if site is not None and site.webmaster_host_id else None
    active = db.scalar(select(Connection.status).where(Connection.client_id == client_id,
                                                      Connection.provider == "yandex"))
    return host if enabled() and active == "active" else None


def _ours(db: Session, client_id) -> str | None:
    """Объект Вебмастера, запросы которого разрешено передавать с числами, или None."""
    host = host_of(db, client_id)
    return host if own_site(host) else None


def snapshot(db: Session, client_id):
    """Свежий снимок или причина, по которой его нет. Отказ Яндекса важнее возраста: у снимка старше 7 дней fresh
    назвал бы только возраст, а это временный сбой."""
    row, why = wq.fresh(db, client_id)  # блокирует строку подключения: отзыв ждет этой записи
    error = db.scalar(select(WmQuery.error).where(WmQuery.client_id == client_id))
    return (None, error) if error in LOST else (row, why)


def withdrawal(db: Session, client_id, have: str | None) -> str | None:
    """Пустой файл взамен лежащего в ech-content, если передавать запросы больше нельзя. Нужен и клиенту, которого канал
    пропускает (обслуживание остановлено, бриф не одобрен): отзыв от этого не зависит.
    Временный сбой сбора файл не трогает, пока он моложе KEEP и относится к тому же сайту."""
    if have in (None, sha(WITHDRAWN)):
        return None
    _, why = snapshot(db, client_id)
    host, last = _ours(db, client_id), last_log(db, client_id)
    known = last is not None and (last.detail or {}).get("host") == host and now() - last.created_at < KEEP
    if host is not None and known and why not in LOST:
        return None
    return _give(db, client_id, last, WITHDRAWN, 0, host)


def _give(db: Session, client_id, last, text: str, count: int, host: str | None) -> str:
    """Журнал платформы пишется до выдачи и один раз на содержимое; фиксирует вызывающий."""
    if last is None or (last.detail or {}).get("sha") != sha(text):
        access.audit(db, None, ACTION, client_id, sha=sha(text), rows=count, host=host)
    return text


def pending(db: Session, client_id, have: str | None) -> str | None:
    """Текст, который нужно положить в ech-content, или None. have: sha256 файла, который там лежит."""
    row, _ = snapshot(db, client_id)
    host = _ours(db, client_id)
    if host is None or row is None:
        return withdrawal(db, client_id, have)
    text, count = _text(row)
    last = last_log(db, client_id)
    detail = (last.detail or {}) if last is not None else {}
    if have == sha(text) or (have not in (None, sha(WITHDRAWN)) and have == detail.get("sha")
                              and detail.get("host") == host and now() - last.created_at < REFRESH):
        return None
    return _give(db, client_id, last, text, count, host)


def identity(db: Session, client_id, brief: dict) -> list[str]:
    """Чем клиента называют: имя проекта, slug, домены сайта, контакт из анкеты. Наружу не идет, нужно для отсева."""
    client = db.get_one(Client, client_id)
    webmaster = db.scalar(select(Site.webmaster_host_id).where(Site.client_id == client_id)) or ""
    box, _, mail = (brief.get("contact_email") or "").partition("@")
    out = [client.name, client.slug, brief.get("contact_name") or "", box]
    for host in (brief_mod.site_domain(db, client_id) or "", *webmaster.split(":")[1:2], mail):
        out += host.lower().strip("/").removeprefix("www.").encode("idna").decode("idna").split(".")[:-1]
    return [name for name in out if name.lower() not in PUBLIC_MAIL]


def masked(db: Session, client_id) -> list[str]:
    """Общие фразы об услугах клиента из запросов Яндекса, которые можно отдать автору тем: без чисел, дат, адресов и
    названий (query_mask). Пусто, если Яндекс отключен или отказал, снимка нет или он старше 7 дней, выгрузка
    выключена, анкета не одобрена в нынешнем виде или есть заявка на удаление. Сбой сборки правил это исключение."""
    row, _ = snapshot(db, client_id)
    active = db.scalar(select(Connection.status).where(Connection.client_id == client_id,
                                                      Connection.provider == "yandex")) == "active"
    if row is None or not active or not enabled():
        return []
    brief = brief_mod.get(db, client_id)
    state = brief_mod.public_state(db, client_id, brief)
    if brief is None or not state["approved"] or not state["ready"] or state["deletion_pending"]:
        return []
    return query_mask.select(query_mask.Mask(brief.data, identity(db, client_id, brief.data)), row.rows or [])
