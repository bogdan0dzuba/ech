"""Читаемый slug клиента: переименование суперадмином, пока к slug ничего не привязано (Issue #457).

Новый клиент получает случайный slug `c-xxxxxxxx` (auth_service._new_slug). По slug привязаны каталог содержимого
`content/<slug>/` в репозитории статей, импорт, выгрузка блога и путь файла облачного брифа. Поэтому переименовать
можно только клиента, у которого еще нет статей, блога на поддомене и выгрузок облачного брифа (случай «Лида до
первой статьи»). Смена после первой статьи это отдельная задача с переносом папок и переадресацией. Формат и
зарезервированные имена здесь, права, свежий вход и журнал в маршруте.
"""
import re

from sqlalchemy import select
from sqlalchemy.orm import Session

from echo_api.brief import PUBLIC_REPO_CLIENTS
from echo_api.models import Article, BriefExport, Client, ClientBlog, PlatformAuditLog

SLUG_RE = re.compile(r"[a-z0-9](?:[a-z0-9-]{1,30})[a-z0-9]")  # 3-32 знака; проверять только fullmatch
RANDOM_RE = re.compile(r"c-[0-9a-f]{8}")  # форма случайных slug: вручную такое имя не занять
RESERVED = frozenset({"admin", "api", "app", "www", "echo", "content", "clients"})


class SlugError(Exception):
    def __init__(self, code: str, status: int = 400):
        super().__init__(code)
        self.code, self.status = code, status


def check_format(slug: str) -> None:
    """Формат нового slug. Вызывается до обращения к базе. fullmatch, а не match: `$` пропустил бы перевод строки."""
    if not isinstance(slug, str) or SLUG_RE.fullmatch(slug) is None:
        raise SlugError("invalid_slug")
    # публичные клиенты (их папка лежит в открытом репозитории ech): имя другого клиента увело бы туда его бриф и статьи
    if slug in RESERVED or slug in PUBLIC_REPO_CLIENTS:
        raise SlugError("slug_reserved", 409)
    if RANDOM_RE.fullmatch(slug):
        raise SlugError("slug_reserved", 409)


def blocker(db: Session, client: Client) -> str | None:
    """Код причины, по которой slug клиента менять нельзя, или None. Порядок проверок задает код ответа."""
    if client.slug in PUBLIC_REPO_CLIENTS:
        # папка клиента лежит в публичном репозитории ech (решение 83): правило любого такого клиента, а не «нашего»;
        # уходит вместе с переносом его содержимого в ech-content (решение 99, Issue #440)
        return "slug_public_repo"
    if db.scalar(select(Article.id).where(Article.client_id == client.id).limit(1)) is not None:
        return "slug_has_articles"
    if db.scalar(select(ClientBlog.id).where(ClientBlog.client_id == client.id).limit(1)) is not None:
        return "slug_has_blog"
    # путь файла выгрузки брифа содержит slug: смена не переносит файл у получателя
    if db.scalar(select(BriefExport.id).where(BriefExport.client_ref == str(client.id)).limit(1)) is not None:
        return "slug_has_brief_export"
    return None


def _was_used_by_other(db: Session, client_id, slug: str) -> bool:
    """Имя раньше носил другой клиент (журнал `client.slug`, поле old). Его файлы, еще не принятые в базу, могли
    остаться в `content/<имя>/`: новый владелец имени получил бы их публикацию. Свое прежнее имя вернуть можно."""
    rows = db.scalars(select(PlatformAuditLog.object_id).where(
        PlatformAuditLog.action == "client.slug", PlatformAuditLog.detail["old"].as_string() == slug))
    return any(r != str(client_id) for r in rows)


def blocked_ids(db: Session, ids: list) -> dict:
    """Для страницы списка клиентов: {id: код причины}. Те же правила, что blocker, тремя запросами на страницу."""
    out: dict = {}
    if not ids:
        return out
    for code, query in (
        ("slug_has_articles", select(Article.client_id).where(Article.client_id.in_(ids))),
        ("slug_has_blog", select(ClientBlog.client_id).where(ClientBlog.client_id.in_(ids))),
        ("slug_has_brief_export", select(BriefExport.client_id).where(BriefExport.client_id.in_(ids))),
    ):
        for cid in set(db.scalars(query)):
            out.setdefault(cid, code)
    return out


def rename(db: Session, client_id, new_slug: str) -> tuple[str, str]:
    """Сменить slug. Возвращает (старый, новый). Строка клиента блокируется до проверки привязок: параллельная вставка
    статьи берет блокировку на эту строку (внешний ключ), поэтому после ожидания проверка уже видит ее. Коммит делает
    вызывающий (вместе с журналом)."""
    check_format(new_slug)
    # populate_existing: после ожидания блокировки объект в сессии мог устареть (второе переименование того же клиента)
    client = db.scalar(select(Client).where(Client.id == client_id).with_for_update()
                       .execution_options(populate_existing=True))
    if client is None:
        raise SlugError("not_found", 404)
    if client.slug == new_slug:
        raise SlugError("slug_unchanged", 409)
    code = blocker(db, client)
    if code is not None:
        raise SlugError(code, 409)
    if db.scalar(select(Client.id).where(Client.slug == new_slug)) is not None:
        raise SlugError("slug_taken", 409)
    if _was_used_by_other(db, client.id, new_slug):
        raise SlugError("slug_was_used", 409)
    old, client.slug = client.slug, new_slug
    db.flush()  # уникальный индекс: гонку двух переименований ловит маршрут (IntegrityError, ответ slug_taken)
    return old, new_slug
