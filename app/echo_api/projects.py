"""Несколько проектов в одном аккаунте (Issue #436, решение 107, docs/PROJECTS.md).

Проект это клиент (`client`): новых таблиц и столбцов нет. Человек состоит в проектах через `membership`
(многие ко многим, роль owner или member). Здесь: выбор текущего проекта на запрос, список проектов человека,
создание проекта и переименование. Изоляция данных остается прежней: каждая таблица с `client_id` читается и
пишется по клиенту, который выбрал `current`, а `current` выбирает только из членств человека.
"""
import os
import uuid
from urllib.parse import urlsplit

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from echo_api import auth_service as svc
from echo_api import client_slug, domain_moves, hidden_projects
from echo_api.models import AppUser, AuditLog, Client, Membership, ServicePackage, Site
from echo_api.name_chars import has_format_char

HEADER = "X-Echo-Project"  # выбор проекта вкладкой: приоритетный, на каждый запрос
COOKIE = "echo_project"  # выбор по умолчанию для запросов без заголовка (переход по ссылке, перезагрузка)
COOKIE_DAYS = 365
def _owned_limit(raw):
    """Предел пилота задается при запуске. Ошибка настройки оставляет безопасный предел."""
    try:
        value = int(raw)
    except (TypeError, ValueError):
        return 10
    return value if 1 <= value <= 2_147_483_647 else 10


MAX_OWNED = _owned_limit(os.getenv("ECHO_MAX_OWNED"))  # участие в чужих проектах не ограничено
MAX_PAGE = 100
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
    """Проекты человека от старого к новому. Только независимые членства, без отдельного просмотра команды."""
    rows = db.execute(
        select(Client, Membership.role)
        .join(Membership, Membership.client_id == Client.id)
        .where(Membership.user_id == user.id)
        .order_by(Client.created_at, Client.id)
    ).all()
    return [(c, r) for c, r in rows]



def _members_query(user):
    return (select(Client, Membership.role).join(Membership, Membership.client_id == Client.id)
            .where(Membership.user_id == user.id))


def current_project(db, user, header, cookie):
    """Тот же порядок выбора, что у кабинета, с выборкой только одного членства."""
    from echo_api import team_project

    query = _members_query(user)
    if header is not None and header.strip():
        wanted = parse_id(header.strip())
        row = db.execute(query.where(Client.id == wanted)).first() if wanted else None
        row = row or team_project.role_in(db, user, wanted)
        if row is None:
            raise ProjectError("project_not_found" if db.execute(query.limit(1)).first() else "no_client")
        return row[0], row[1]
    hint = parse_id(cookie)
    row = db.execute(query.where(Client.id == hint)).first() if hint else None
    if row is None:
        row = team_project.role_in(db, user, hint)
    if row is None:
        row = db.execute(query.order_by(Client.created_at, Client.id).limit(1)).first()
    if row is None:
        raise ProjectError("no_client")
    return row[0], row[1]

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
    from echo_api import team_project, work_access

    def opened(client, role, url):
        """Проект без членства. Допуск к работам считаем только у открытого: в списке сотрудника все клиенты."""
        item = view(client, role, url, current_id)
        if client.id == current_id and work_access.enforcing():
            item.update(_promotion(db, client.id, role))
        return item

    result = _listing_items(db, memberships(db, user), current_id)
    # Общий проект остается вне членств и выбора текущего проекта, поэтому поиск по страницам (page) его не считает.
    shared = team_project.shared(db, user)
    top, rest = [], []
    if shared is not None:
        client, url = shared
        own = next((item for item in result if item["id"] == str(client.id)), None)
        if own is None:
            own = opened(client, "team_viewer", url)
        else:
            result.remove(own)
        top.append({**own, "team_shared": True})
    # Внутренние проекты стоят рядом с общим сайтом, сайты клиентов после своих (решения 1442 и 1666)
    for client, url, lead, role, owner_name in team_project.led(db, user):
        if shared is not None and client.id == shared[0].id:
            continue
        item = opened(client, "team_viewer" if role == "viewer" else role, url)
        if client.internal:
            top.append({**item, "team_shared": True, **({"owner_name": owner_name} if owner_name else {})})
        else:
            rest.append({**item, "lead": lead} if lead else item)
    items = [*top, *result, *rest]
    if user.platform_role in ("admin", "super_admin"):
        _mark(db, items, user.platform_role == "super_admin")
    return items


def _mark(db: Session, items: list[dict], owner: bool) -> None:
    """Команда отличает тестовый и внутренний проект от клиента. Клиенту эти метки не отдаются."""
    from echo_api import client_overview  # на уровне модуля был бы цикл

    archived = {str(cid) for cid in client_overview.archived_ids(db)}
    ids = [i["id"] for i in items]
    marks = {str(cid): marked for cid, *marked in db.execute(select(
        Client.id, Client.test, Client.test_tag, Client.internal, Client.hidden).where(Client.id.in_(ids)))}
    for item in items:
        # проект мог исчезнуть между запросами
        test, tag, internal, hidden = marks.get(item["id"], (False, None, False, False))
        if test:
            item["test"] = True
            if tag:
                item["test_tag"] = tag
        if item["id"] in archived:
            item["archived"] = True
        if internal:
            item["internal"] = True
        if hidden and owner:
            item["hidden"] = True


def _listing_items(db, items, current_id):
    from echo_api import work_access

    urls = site_urls(db, [c.id for c, _ in items])
    strict = work_access.enforcing()
    # Тариф, в том числе завершенный, у своих проектов без адреса: такой проект сотруднику не лишний (Issue #1206).
    # promotion не годится: без строгого режима его нет, а бесплатный тариф в нем выглядит как «setup».
    bare = [c.id for c, role in items if role == "owner" and not urls.get(c.id)]
    packaged = set(db.scalars(select(ServicePackage.client_id).where(ServicePackage.client_id.in_(bare)))
                   if bare else ())
    result = []
    for client, role in items:
        item = view(client, role, urls.get(client.id), current_id)
        if client.id in packaged:
            item["has_package"] = True
        if strict and (role == "owner" or client.id == current_id):
            item.update(_promotion(db, client.id, role))
        result.append(item)
    return result


def _promotion(db, client_id, role) -> dict:
    """Допуск к работам в строгом режиме. Участнику сообщаем только об остановке: сдача оплаченного остатка
    продолжается. Сотрудник в чужом кабинете видит то же, что владелец."""
    from echo_api import work_access

    state = work_access.project_state(db, client_id)
    if role == "member":
        return {} if state in {"enabled", "finishing"} else {"promotion": "paused"}
    return {"promotion": state}



def page(db, user, current_id, query="", limit=50, offset=0):
    """Поиск только среди членств человека. Стабильный порядок сохраняет страницы при равных названиях."""
    if not 1 <= limit <= MAX_PAGE or offset < 0:
        raise ValueError("bad_page")
    stmt = _members_query(user)
    term = query.replace("\x00", "").strip()  # PostgreSQL не принимает NUL в строке: без очистки ?q=%00 дает 500
    if term:
        stmt = stmt.where(
            Client.name.icontains(term, autoescape=True) | Client.slug.icontains(term, autoescape=True)
            | select(Site.client_id).where(
                Site.client_id == Client.id, Site.url.icontains(term, autoescape=True)).exists()
        )
    total = db.scalar(select(func.count()).select_from(stmt.subquery()))
    rows = db.execute(stmt.order_by(Client.created_at, Client.id).limit(limit).offset(offset)).all()
    return {"projects": _listing_items(db, [(r[0], r[1]) for r in rows], current_id),
            "total": total, "limit": limit, "offset": offset,
            "next_offset": offset + limit if offset + limit < total else None}

def clean_name(text: str) -> str:
    """Название проекта: пробелы схлопываются, 1-200 знаков, без управляющих символов и одиночных суррогатов."""
    name = " ".join(text.split())
    if not name or len(name) > MAX_NAME or has_format_char(name):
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
    С own_id и после блокировки строки сайта: по ней решается, меняется ли адрес.
    """
    # Адрес своего проекта не меняется: настройке не мешают ни дубль, заведенный до этого правила (Issue #478),
    # ни старый резерв перехода, ни общий сайт команды. Второго такого сайта запрос не заводит.
    stored = db.scalar(select(Site.url).where(Site.client_id == own_id)) if own_id else None
    if stored and _host(stored) == _host(site_url):
        return False
    return (reserved(db, user, site_url) or team_site(db, user, site_url)
            or existing_site(db, user, site_url, own_id))


def reserved(db, user, site_url, *, exclude=None) -> bool:
    stamp = domain_moves.digest(_host(site_url))
    return any(e.detail.get("host_stamp") == stamp for e in domain_moves.reservations(db, user.id, exclude=exclude))


def team_site(db, user, site_url) -> bool:
    """Адрес занят общим сайтом команды: его открывают из списка, а не заводят второй раз (решение 1240)."""
    from echo_api import team_project

    shared = team_project.shared(db, user)
    return shared is not None and _host(shared[1]) == _host(site_url)


def existing_site(db, user, site_url, own_id=None) -> bool:
    """Скрытый проект (решение 1687) адрес тоже занимает: иначе сотрудник завел бы владельцу вторую карточку."""
    mine = db.execute(select(Site.client_id, Site.url).join(Membership, Membership.client_id == Site.client_id)
                      .where(Membership.user_id == user.id), execution_options=hidden_projects.SEE)
    return any(cid != own_id and _host(url) == _host(site_url) for cid, url in mine)


def add(db: Session, user: AppUser, name: str, site_url: str | None, by: AppUser | None = None) -> Client:
    """Новый проект человека без commit: он владелец. site_url уже нормализован (api_routes.normalize_site_url) или
    None. by: сотрудник, который завел проект другому.

    Строка человека блокируется до конца транзакции: две одновременные «Новый проект» не обходят предел. Тот же сайт
    дважды в одном аккаунте не заводится (имя без www то же), чужие аккаунты друг на друга не смотрят.
    """
    db.execute(select(AppUser.id).where(AppUser.id == user.id).with_for_update(key_share=True))
    # скрытые проекты (решение 1687) занимают место ведущего, хотя сотрудник, который заводит клиента, их не видит
    owned = db.scalar(select(func.count()).select_from(Membership).where(
        Membership.user_id == user.id, Membership.role == "owner"), execution_options=hidden_projects.SEE)
    if owned + len(domain_moves.reservations(db, user.id)) >= MAX_OWNED:
        db.rollback()
        raise ProjectError("project_limit")
    if site_url is not None and site_taken(db, user, site_url):
        db.rollback()
        raise ProjectError("project_exists")
    client = Client(name=name, slug=svc._new_slug(db))
    db.add(client)
    db.flush()
    db.add(Membership(user_id=user.id, client_id=client.id, role="owner"))
    if site_url is not None:
        db.add(Site(client_id=client.id, url=site_url, engine="unknown"))
        client_slug.auto_assign(db, client.id, site_url)  # читаемый slug из адреса сайта (решение 825)
    db.add(AuditLog(client_id=client.id, actor_user_id=(by or user).id, actor_role="admin" if by else "client",
                    action="project.create", object_id=str(client.id), detail={}))
    return client


def create(db: Session, user: AppUser, name: str, site_url: str | None) -> Client:
    """Новый проект человека, который он завел сам."""
    for attempt in (1, 2):
        client = add(db, user, name, site_url)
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

