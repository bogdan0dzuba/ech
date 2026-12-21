"""Несколько проектов в одном аккаунте (Issue #436, решение 107, docs/PROJECTS.md).

Проект это клиент (`client`): новых таблиц и столбцов нет. Человек состоит в проектах через `membership`
(многие ко многим, роль owner или member). Здесь: выбор текущего проекта на запрос, список проектов человека,
создание проекта и переименование. Изоляция данных остается прежней: каждая таблица с `client_id` читается и
пишется по клиенту, который выбрал `current`, а `current` выбирает только из членств человека.
"""
import uuid
from urllib.parse import urlsplit

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from echo_api import auth_service as svc
from echo_api import client_slug, domain_moves
from echo_api.models import AppUser, AuditLog, Client, Membership, Site

HEADER = "X-Echo-Project"  # выбор проекта вкладкой: приоритетный, на каждый запрос
COOKIE = "echo_project"  # выбор по умолчанию для запросов без заголовка (переход по ссылке, перезагрузка)
COOKIE_DAYS = 365
MAX_OWNED = 10  # проектов, где человек владелец (решение 107); участие в чужих проектах не ограничено
MAX_NAME = 200


class ProjectError(RuntimeError):
    """Код идет в ответ {"error": код}: project_limit, project_exists, bad_name."""

    def __init__(self, code):
        super().__init__(code)
        self.code = code


def parse_id(raw) -> uuid.UUID | None:
    """Идентификатор проекта из заголовка, cookie или пути; всё, что не uuid, дает None (не ошибку разбора)."""
    if not isinstance(raw, str) or not 0 < len(raw) <= 64:
        return None
    try:
        return uuid.UUID(raw)
    except ValueError:
        return None


def memberships(db: Session, user: AppUser) -> list[tuple[Client, str]]:
    """Проекты человека от старого к новому. Единственный источник «какие проекты ему доступны»."""
    rows = db.execute(
        select(Client, Membership.role)
        .join(Membership, Membership.client_id == Client.id)
        .where(Membership.user_id == user.id)
        .order_by(Client.created_at, Client.id)
    ).all()
    return [(c, r) for c, r in rows]


def pick(items: list[tuple[Client, str]], requested: uuid.UUID | None) -> tuple[Client, str] | None:
    """requested None: самый старый проект. Иначе только проект из списка человека, чужого и несуществующего нет."""
    if requested is None:
        return items[0] if items else None
    for client, role in items:
        if client.id == requested:
            return client, role
    return None


def find(items: list[tuple[Client, str]], raw: str | None) -> tuple[Client, str] | None:
    """Проект по id из заголовка, пути или тела: непонятный id не равен «любой проект», он не находит ничего."""
    wanted = parse_id(raw)
    return None if wanted is None else pick(items, wanted)


def site_urls(db: Session, client_ids: list[uuid.UUID]) -> dict[uuid.UUID, str]:
    if not client_ids:
        return {}
    return dict(db.execute(select(Site.client_id, Site.url).where(Site.client_id.in_(client_ids))).all())


def view(client: Client, role: str, url: str | None, current_id: uuid.UUID | None = None) -> dict:
    out = {"id": str(client.id), "name": client.name, "slug": client.slug, "role": role, "site_url": url}
    if current_id is not None:
        out["current"] = client.id == current_id
    return out


def listing(db: Session, user: AppUser, current_id: uuid.UUID) -> list[dict]:
    from echo_api import work_access

    items = memberships(db, user)
    urls = site_urls(db, [c.id for c, _ in items])
    strict = work_access.enforcing()
    result = []
    for client, role in items:
        item = view(client, role, urls.get(client.id), current_id)
        if strict and role == "owner":
            item["promotion"] = work_access.project_state(db, client.id)
        elif strict and role == "member" and client.id == current_id:
            # Участнику сообщаем только об остановке. Сдача оплаченного остатка продолжается.
            if work_access.project_state(db, client.id) not in {"enabled", "finishing"}:
                item["promotion"] = "paused"
        result.append(item)
    # Общий проект остается вне членств и выбора текущего проекта.
    from echo_api import team_project
    shared = team_project.shared(db, user)
    if shared is not None:
        client, url = shared
        for item in result:
            if item["id"] == str(client.id):
                item["team_shared"] = True
                break
        else:
            item = view(client, "team_viewer", url)
            item["team_shared"] = True
            result.append(item)
            return [item, *result[:-1]]
        result.sort(key=lambda item: not item.get("team_shared", False))
    return result


def clean_name(text: str) -> str:
    """Название проекта: пробелы схлопываются, 1-200 знаков, без управляющих символов и одиночных суррогатов."""
    name = " ".join(text.split())
    if not name or len(name) > MAX_NAME:
        raise ProjectError("bad_name")
    try:
        name.encode("utf-8")  # одиночный суррогат дал бы 500 в psycopg
    except UnicodeEncodeError:
        raise ProjectError("bad_name") from None
    if any(ord(c) < 32 or ord(c) == 127 for c in name):
        raise ProjectError("bad_name")
    return name


def _host(url: str) -> str:
    return (urlsplit(url).hostname or "").lower().removeprefix("www.")


def site_taken(db: Session, user: AppUser, site_url: str, own_id: uuid.UUID | None = None) -> bool:
    """Тот же сайт (имя без www) уже есть в другом проекте человека. own_id: проект, который проверяем (его не считаем).

    Вызывать после блокировки строки человека (create, put_site): иначе две правки в разных проектах обходят правило.
    """
    if reserved(db, user, site_url):
        # После возврата владельца старый резерв не должен мешать настройке уже занятого им домена.
        stored = db.scalar(select(Site.url).where(Site.client_id == own_id)) if own_id else None
        if not stored or _host(stored) != _host(site_url):
            return True
    return existing_site(db, user, site_url, own_id)


def reserved(db, user, site_url, *, exclude=None) -> bool:
    stamp = domain_moves.digest(_host(site_url))
    return any(e.detail.get("host_stamp") == stamp for e in domain_moves.reservations(db, user.id, exclude=exclude))


def existing_site(db, user, site_url, own_id=None) -> bool:
    from echo_api import team_project

    mine = [c.id for c, _ in memberships(db, user) if c.id != own_id]
    shared = team_project.shared(db, user)
    if shared is not None and shared[0].id != own_id and _host(shared[1]) == _host(site_url):
        return True
    return any(_host(u) == _host(site_url) for u in site_urls(db, mine).values())


def create(db: Session, user: AppUser, name: str, site_url: str | None) -> Client:
    """Новый проект человека: он владелец. site_url уже нормализован (api_routes.normalize_site_url) или None.

    Строка человека блокируется до конца транзакции: две одновременные «Новый проект» не обходят предел. Тот же сайт
    дважды в одном аккаунте не заводится (имя без www то же), чужие аккаунты друг на друга не смотрят.
    """
    for attempt in (1, 2):
        db.execute(select(AppUser.id).where(AppUser.id == user.id).with_for_update())
        owned = db.scalar(select(func.count()).select_from(Membership).where(
            Membership.user_id == user.id, Membership.role == "owner"))
        if owned + len(domain_moves.reservations(db, user.id)) >= MAX_OWNED:
            db.rollback()
            raise ProjectError("project_limit")
        if site_url is not None:
            if site_taken(db, user, site_url):
                db.rollback()
                raise ProjectError("project_exists")
        client = Client(name=name, slug=svc._new_slug(db))
        db.add(client)
        db.flush()
        db.add(Membership(user_id=user.id, client_id=client.id, role="owner"))
        if site_url is not None:
            db.add(Site(client_id=client.id, url=site_url, engine="unknown"))
            client_slug.auto_assign(db, client.id, site_url)  # читаемый slug из адреса сайта (решение 825)
        db.add(AuditLog(client_id=client.id, actor_user_id=user.id, actor_role="client", action="project.create",
                        object_id=str(client.id), detail={}))
        try:
            db.commit()
            return client
        except IntegrityError:  # совпал случайный slug: одна повторная попытка с новым
            db.rollback()
            if attempt == 2:
                raise
    raise ProjectError("project_exists")  # недостижимо: вторая попытка возвращает или поднимает


def rename(db: Session, user: AppUser, client: Client, name: str) -> Client:
    client.name = name
    db.add(AuditLog(client_id=client.id, actor_user_id=user.id, actor_role="client", action="project.rename",
                    object_id=str(client.id), detail={}))
    db.commit()
    return client
