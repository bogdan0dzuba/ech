"""Чужие проекты, которые видит команда: общий проект (решение 1240), внутренние и те, что ведут администраторы
(решение 1442). Только просмотр показателей и статей."""
from html.parser import HTMLParser
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session, aliased, defer

from echo_api import access, projects
from echo_api.models import (
    AppUser,
    Article,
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


def _open():
    """Отключенный проект и проект с действующей заявкой на удаление недоступны команде."""
    return (
        Client.site_off_at.is_(None),
        (Client.status.is_(None) | Client.status.in_(("trial", "active"))),
        ~select(DeletionRequest.id).where(
            DeletionRequest.client_id == Client.id, DeletionRequest.status.in_(("new", "approved"))
        ).exists(),
    )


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
    return available(db, project_id)


def _is_staff(user: AppUser) -> bool:
    return user.disabled_at is None and user.platform_role in ("admin", "super_admin")


def sees_clients(db: Session, user: AppUser) -> bool:
    """Сайты клиентов видит администратор с разделом «Клиенты» (открыт всем по умолчанию), как и режим поддержки."""
    return _is_staff(user) and (user.platform_role == "super_admin" or "clients" in access.sections_of(db, user))


def led(db: Session, user: AppUser, project_id=None):
    """Проекты коллег без членства человека: [(клиент, адрес, кто ведет)]. Кто ведет None: внутренний проект компании.

    Права считаются на каждый запрос: проект ведет владелец с ролью admin (отключенный тоже: его клиентов кто-то должен
    видеть). Внутренний проект виден, если его владелец не суперадмин. Свои проекты суперадмин открывает команде сам,
    назначением общего сайта.
    """
    if not _is_staff(user):
        return []
    lead, boss = aliased(AppUser), aliased(AppUser)
    owner, mine, other = aliased(Membership), aliased(Membership), aliased(Membership)
    q = (select(Client, Site.url, lead).join(Site, Site.client_id == Client.id)
         .join(owner, (owner.client_id == Client.id) & (owner.role == "owner")).join(lead, lead.id == owner.user_id)
         .where(*_open(),
                ~select(mine.user_id).where(mine.client_id == Client.id, mine.user_id == user.id).exists(),
                ~select(other.user_id).join(boss, boss.id == other.user_id).where(
                    other.client_id == Client.id, other.role == "owner",
                    boss.platform_role == "super_admin").exists())
         .order_by(Client.created_at, Client.id, lead.created_at, lead.id))
    if sees_clients(db, user):
        q = q.where(Client.internal.is_(True) | (lead.platform_role == "admin"))
    else:
        q = q.where(Client.internal.is_(True))
    if project_id is not None:
        q = q.where(Client.id == project_id)
    found: dict[UUID, tuple[Client, str, str | None]] = {}
    for client, url, person in db.execute(q):
        found.setdefault(client.id, (client, url, None if client.internal else person.display_name or "коллега"))
    return list(found.values())


def visible(db: Session, user: AppUser, project_id):
    """(клиент, адрес), если этот проект открыт человеку на просмотр: общий сайт или проект коллеги."""
    found = shared(db, user)
    if found is not None and found[0].id == project_id:
        return found
    return next(((client, url) for client, url, _ in led(db, user, project_id)), None)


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
        if role != "owner" or available(db, project_id) is None:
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
