"""Запросы Яндекс Вебмастера для автора тем (Issue #679, #1773): что из снимка можно отдать и как называют клиента.

Катя 29.12.2026: передавать только с масками, риск условий Яндекса принят (решение 1853). Прежний файл двух наших сайтов
с показами и позициями (queries-yandex.tsv, решение 1470) больше не собирается, лежащий заменяется пустым WITHDRAWN.
Наружу выходит только список masked, его выдает phrases_export после второго слоя (phrases_gate).
История git при отзыве остается, ее чистит удаление данных (docs/DATA-DELETION.md, раздел 7).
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
from echo_api.models import Client, Connection, Site, WmQuery

NAME = "queries-yandex.tsv"
ACTION = "content_input.queries"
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
    """Без переменной выключено: ее передает echo-ctl (по умолчанию off), а прежний echo-ctl выключателя не знает."""
    return os.getenv("ECHO_WM_QUERIES_EXPORT") == "on"


def sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def host_of(db: Session, client_id) -> str | None:
    """Объект Вебмастера клиента, пока Яндекс подключен и выгрузка включена, иначе None."""
    site = db.scalar(select(Site).where(Site.client_id == client_id))
    host = sh.norm_subject(site.webmaster_host_id) if site is not None and site.webmaster_host_id else None
    active = db.scalar(select(Connection.status).where(Connection.client_id == client_id,
                                                      Connection.provider == "yandex"))
    return host if enabled() and active == "active" else None


def snapshot(db: Session, client_id):
    """Свежий снимок или причина, по которой его нет. Отказ Яндекса важнее возраста: у снимка старше 7 дней fresh
    назвал бы только возраст, а это временный сбой."""
    row, why = wq.fresh(db, client_id)  # блокирует строку подключения: отзыв ждет этой записи
    error = db.scalar(select(WmQuery.error).where(WmQuery.client_id == client_id))
    return (None, error) if error in LOST else (row, why)


def withdrawal(db: Session, client_id, have: str | None) -> str | None:
    """Пустой файл взамен запросов с числами, которые передавались до решения 1853."""
    if have in (None, sha(WITHDRAWN)):
        return None
    access.audit(db, None, ACTION, client_id, sha=sha(WITHDRAWN), rows=0, host=None)
    return WITHDRAWN


pending = withdrawal  # нового содержимого у этого файла нет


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
