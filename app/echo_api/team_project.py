"""Один общий проект команды. Допуск дает только просмотр отдельного краткого представления."""
from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from echo_api import access, projects
from echo_api.models import AppUser, Client, DeletionRequest, Membership, PlatformSetting, Publication, Site, now

SETTING = "team_project_id"


def configured_id(db: Session):
    return projects.parse_id(db.scalar(select(PlatformSetting.value).where(PlatformSetting.key == SETTING)))


def available(db: Session, project_id):
    """Отключенный проект и проект с действующей заявкой на удаление недоступны команде."""
    if project_id is None:
        return None
    client = db.scalar(select(Client).where(
        Client.id == project_id,
        Client.site_off_at.is_(None),
        (Client.status.is_(None) | Client.status.in_(("trial", "active"))),
        ~select(DeletionRequest.id).where(
            DeletionRequest.client_id == Client.id, DeletionRequest.status.in_(("new", "approved"))
        ).exists(),
    ))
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


def view(client: Client, url: str):
    """Белый список полей. Интеграции, данные клиента и действия сюда не входят."""
    return {"id": str(client.id), "name": client.name, "site_url": url, "slug": client.slug}


def overview(db: Session, client: Client, url: str):
    count = db.scalar(select(func.count(func.distinct(Publication.article_id))).where(
        Publication.client_id == client.id, Publication.channel == "site", Publication.status == "published"))
    return {**view(client, url), "published_articles": count or 0}


def assign(db: Session, actor: AppUser, project_id):
    """Вызывается после проверки свежего второго фактора. Право владельца проверяется под блокировкой."""
    # Единственный суперадмин сериализует изменение настройки, включая ее первое создание.
    locked_actor = db.scalar(select(AppUser).where(AppUser.id == actor.id)
                             .with_for_update().execution_options(populate_existing=True))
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
        stmt = insert(PlatformSetting).values(key=SETTING, value=str(project_id), updated_by=actor.id, updated_at=now())
        db.execute(stmt.on_conflict_do_update(index_elements=["key"], set_={
            "value": stmt.excluded.value, "updated_by": stmt.excluded.updated_by, "updated_at": stmt.excluded.updated_at}))
    access.audit(db, actor, "team_project.assign", SETTING,
                 before=str(before) if before else None, after=str(project_id) if project_id else None)
    db.commit()
    return True
