"""Чужие проекты, которые открыты команде: общий проект (решение 1240), внутренний сайт компании и сайты клиентов
(решение 1666). Кабинет тот же, что у клиента; клиентские сайты только на чтение."""
from datetime import timedelta
from html.parser import HTMLParser
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session, aliased, defer

from echo_api import access, hidden_projects, projects
from echo_api.models import (
    AppUser,
    Article,
    AuditLog,
    Client,
    DeletionRequest,
    Membership,
    PlatformSetting,
    Publication,
    Site,
    now,
)

SETTING = "team_project_id"


def configured_id(db: Session):
    return projects.parse_id(db.scalar(select(PlatformSetting.value).where(PlatformSetting.key == SETTING)))


def _kept():
    """Удаленный клиент и проект с действующей заявкой на удаление недоступны команде."""
    return (
        Client.status.is_distinct_from("deleted"),
        ~select(DeletionRequest.id).where(
            DeletionRequest.client_id == Client.id, DeletionRequest.status.in_(("new", "approved"))
        ).exists(),
    )


def _open():
    """Общий сайт по назначению: еще и работающий."""
    return (Client.site_off_at.is_(None), Client.status.is_(None) | Client.status.in_(("trial", "active")), *_kept())


def available(db: Session, project_id):
    if project_id is None:
        return None
    client = db.scalar(select(Client).where(Client.id == project_id, *_open()))
    if client is None:
        return None
    url = db.scalar(select(Site.url).where(Site.client_id == project_id))
    return (client, url) if url else None


def shared(db: Session, user: AppUser):
    if user.disabled_at is not None or user.platform_role not in ("admin", "super_admin"):
        return None
    # Назначение действует, пока назначивший человек сохраняет роль и владение проектом.
    row = db.execute(select(PlatformSetting.value, PlatformSetting.updated_by).join(
        AppUser, AppUser.id == PlatformSetting.updated_by
    ).where(PlatformSetting.key == SETTING, AppUser.platform_role == "super_admin",
            AppUser.disabled_at.is_(None))).first()
    if row is None:
        return None
    project_id = projects.parse_id(row.value)
    if project_id is None or db.scalar(select(Membership.role).where(
        Membership.user_id == row.updated_by, Membership.client_id == project_id
    )) != "owner":
        return None
    if user.platform_role != "super_admin" and project_id in hidden_projects.ids(db):
        return None
    return available(db, project_id)


def _is_staff(user: AppUser) -> bool:
    return user.disabled_at is None and user.platform_role in ("admin", "super_admin")


def sees_clients(db: Session, user: AppUser) -> bool:
    """Сайты клиентов видит администратор с разделом «Клиенты» (открыт всем по умолчанию), как и режим поддержки."""
    return _is_staff(user) and (user.platform_role == "super_admin" or "clients" in access.sections_of(db, user))


def led(db: Session, user: AppUser, project_id=None):
    """Проекты с адресом сайта, где человека нет: [(клиент, адрес, кто ведет, роль, владелец)] (решение 1666).

    Кто ведет None: внутренний проект компании или клиент, который ведет сайт сам. Роль member: сайт самой компании из
    обычного аккаунта, работаем в нем как участники. Роль viewer: кабинет целиком, но только на чтение.
    Владелец: имя аккаунта внутреннего проекта, только с разделом «Клиенты»; у клиентов его называет «кто ведет».
    Права считаются на каждый запрос. Без раздела «Клиенты» виден только сайт компании и тоже на чтение.
    """
    if not _is_staff(user):
        return []
    lead = aliased(AppUser)
    owner, mine = aliased(Membership), aliased(Membership)
    q = (select(Client, Site.url, lead).join(Site, Site.client_id == Client.id)
         .join(owner, (owner.client_id == Client.id) & (owner.role == "owner")).join(lead, lead.id == owner.user_id)
         .where(*_kept(), hidden_projects.outside(db, user),
                ~select(mine.user_id).where(mine.client_id == Client.id, mine.user_id == user.id).exists())
         # из нескольких владельцев ведущим назван сотрудник, первым суперадмин
         .order_by(Client.created_at, Client.id, lead.platform_role == "client", lead.platform_role.desc(),
                   lead.created_at, lead.id))
    if project_id is not None:
        q = q.where(Client.id == project_id)
    works, found, seen = sees_clients(db, user), [], set()
    for client, url, person in db.execute(q):
        if client.id in seen:
            continue
        seen.add(client.id)
        ours = client.internal and person.platform_role != "super_admin"
        if not (works or ours):
            continue
        staff = person.platform_role != "client"
        found.append((client, url, (person.display_name or "коллега") if staff and not client.internal else None,
                      "member" if works and client.internal and not staff else "viewer",
                      person.display_name or None if works and client.internal else None))
    return found


def visible(db: Session, user: AppUser, project_id):
    """(клиент, адрес), если этот проект открыт человеку без членства."""
    found = shared(db, user)
    if found is not None and found[0].id == project_id:
        return found
    return next(((client, url) for client, url, *_ in led(db, user, project_id)), None)


def role_in(db: Session, user: AppUser, project_id):
    """(клиент, роль) сотрудника в проекте, где он не состоит, или None. Роли: см. led. Числа Google роли viewer скрыты:
    политика обещает их одному ведущему сотруднику."""
    if project_id is None or not _is_staff(user):
        return None
    found = next(((client, role) for client, _url, _lead, role, _owner in led(db, user, project_id)), None)
    if found is None:
        common = shared(db, user)
        found = (common[0], "viewer") if common is not None and common[0].id == project_id else None
    return found


VIEW_EVERY = timedelta(hours=24)


def note_view(db: Session, user: AppUser, client: Client) -> None:
    """Просмотр данных клиента сотрудником (кабинет или карточка в админке) виден в журнале клиента: одна запись на
    человека в сутки."""
    at = now()
    noted = select(AuditLog.id).where(
        AuditLog.client_id == client.id, AuditLog.actor_user_id == user.id, AuditLog.action == "support.view",
        AuditLog.created_at > at - VIEW_EVERY).limit(1)
    if db.scalar(noted) is not None:
        return
    # экран шлет несколько запросов сразу: пишет один из них
    if db.scalar(select(func.pg_try_advisory_xact_lock(func.hashtextextended(f"team-view:{user.id}:{client.id}", 0)))) \
            and db.scalar(noted) is None:
        db.add(AuditLog(client_id=client.id, actor_user_id=user.id, actor_role="admin", action="support.view",
                        object_id=str(client.id), detail={"team": True}, created_at=at))
    db.commit()


# Маршруты админки с данными одного клиента: его id стоит в пути. Финансы сюда не входят: это учет компании.
CLIENT_DATA = ("/api/admin/clients/{client_id}/", "/api/admin/publications/{client_id}/")


def note_admin(db: Session, user: AppUser, route: str, raw_id) -> None:
    """Сотрудник открыл данные клиента в админке (Issue #629, A1-01): след тот же, что у кабинета. Вызывают проверки
    прав админки, поэтому новый маршрут получает его сам. Свой проект и внутренний проект компании не просмотр."""
    if not route.startswith(CLIENT_DATA):
        return
    cid = hidden_projects.number(raw_id)  # та же запись номера, что понимает маршрут: иначе скобки обходили бы след
    if cid is None:
        return
    client = db.scalar(select(Client).where(
        Client.id == cid, Client.internal.is_(False), Client.status.is_distinct_from("deleted"),
        ~select(Membership.user_id).where(Membership.client_id == cid, Membership.user_id == user.id).exists()))
    if client is not None:
        note_view(db, user, client)


def view(client: Client, url: str):
    """Белый список полей. Интеграции, данные клиента и действия сюда не входят."""
    return {"id": str(client.id), "name": client.name, "site_url": url, "slug": client.slug}


class _PlainText(HTMLParser):
    """Текст статьи без разметки, скриптов и скрытых служебных комментариев."""
    blocks = {"p", "div", "br", "li", "h1", "h2", "h3", "h4", "h5", "h6", "blockquote", "tr", "td", "th"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts = []
        self.hidden = 0

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style"):
            self.hidden += 1
        elif not self.hidden and tag in self.blocks:
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if tag in ("script", "style") and self.hidden:
            self.hidden -= 1
        elif not self.hidden and tag in self.blocks:
            self.parts.append("\n")

    def handle_data(self, data):
        if not self.hidden:
            self.parts.append(data)


def plain_text(html: str) -> str:
    parser = _PlainText()
    parser.feed(html or "")
    parser.close()
    return "\n".join(line.strip() for line in "".join(parser.parts).splitlines() if line.strip())


def article_rows(db: Session, client_id, article_id=None):
    """Выборка ограничена проектом, даже если идентификатор статьи известен. Порядок и строка сайта как в кабинете."""
    q = select(Article, Publication).options(defer(Article.html), defer(Article.body_md)).outerjoin(Publication, (
        (Publication.article_id == Article.id) & (Publication.client_id == Article.client_id)
        & (Publication.channel == "site")
    )).where(Article.client_id == client_id)
    if article_id is not None:
        q = q.where(Article.id == article_id)
    return db.execute(q.order_by(Article.updated_at.desc(), Article.id)).all()


def article_places(db: Session, client_id, article_id=None):
    """Где статья уже вышла: {статья: [площадка, ссылка, дата]}. Только вышедшие строки, как в «Опубликованы»."""
    q = select(Publication.article_id, Publication.channel, Publication.url, Publication.published_at).where(
        Publication.client_id == client_id, Publication.status == "published")
    if article_id is not None:
        q = q.where(Publication.article_id == article_id)
    found: dict[UUID, list[dict]] = {}
    for art, channel, url, at in db.execute(q.order_by(Publication.published_at.nulls_last(), Publication.id)):
        found.setdefault(art, []).append(
            {"channel": channel, "url": url, "published_at": at.isoformat() if at else None})
    return found


def article_view(row, places):
    """Статус и дата из той же функции, что у списка статей кабинета: команда видит то же, что владелец."""
    from echo_api.articles_routes import _summary

    summary = _summary(*row)
    return {**{key: summary[key] for key in ("id", "title", "status", "publish_at")},
            "places": places.get(row[0].id, [])}


def overview(db: Session, client: Client, url: str):
    from echo_api.team_metrics import team_metrics

    places = article_places(db, client.id)
    articles = [article_view(row, places) for row in article_rows(db, client.id)]
    return {**view(client, url), "articles": articles, "metrics": team_metrics(db, client.id),
            "published_articles": sum(a["status"] == "published" for a in articles)}


def article_detail(db: Session, client_id, article_id):
    rows = article_rows(db, client_id, article_id)
    if not rows:
        return None
    html = db.scalar(select(Article.html).where(Article.client_id == client_id, Article.id == article_id))
    if html is None:
        return None
    return {**article_view(rows[0], article_places(db, client_id, article_id)), "text": plain_text(html)}


def assign(db: Session, actor: AppUser, project_id):
    """Вызывается после проверки свежего второго фактора. Право владельца проверяется под блокировкой."""
    # Единственный суперадмин сериализует изменение настройки, включая ее первое создание.
    locked_actor = db.scalar(select(AppUser).where(AppUser.id == actor.id)
                             .with_for_update(key_share=True).execution_options(populate_existing=True))
    if locked_actor is None or locked_actor.disabled_at is not None or locked_actor.platform_role != "super_admin":
        return False
    if project_id is not None:
        db.execute(select(Client.id).where(Client.id == project_id).with_for_update())
        role = db.scalar(select(Membership.role).where(
            Membership.client_id == project_id, Membership.user_id == actor.id).with_for_update())
        if role != "owner" or available(db, project_id) is None or project_id in hidden_projects.ids(db):
            return False
    before = configured_id(db)
    if project_id is None:
        from sqlalchemy import delete
        db.execute(delete(PlatformSetting).where(PlatformSetting.key == SETTING))
    else:
        stmt = insert(PlatformSetting).values(
            key=SETTING, value=str(project_id), updated_by=actor.id, updated_at=now())
        db.execute(stmt.on_conflict_do_update(index_elements=["key"], set_={
            "value": stmt.excluded.value, "updated_by": stmt.excluded.updated_by,
            "updated_at": stmt.excluded.updated_at}))
    access.audit(db, actor, "team_project.assign", SETTING,
                 before=str(before) if before else None, after=str(project_id) if project_id else None)
    db.commit()
    return True
