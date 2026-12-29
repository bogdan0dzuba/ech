"""Отключение сайта владельцем проекта в кабинете (решение 917, просьба владельца 18.12.2026).

Обратимая пауза всей работы по клиенту: `client.site_off_at` дает причину остановки `service_hold.SITE_OFF` полной
ступени, ее читают все фоновые процессы (публикатор, генерация и импорт статей, правки сайта, IndexNow, сборщики
Метрики, Вебмастера и Google, результаты статей, проверка токенов, сводки, замеры нейросетей). Решение владельца
(карточка 18.12): доступы к сервисам не отзываются, данные, статьи и история чисел сохраняются; включение одной
кнопкой. Удаление данных это отдельная заявка (решение 79, docs/DATA-DELETION.md), отключение ее не подает и не
заменяет. Отключает и включает только владелец проекта (`api_routes.owner`, под блокировкой проверяется еще раз:
проект могли передать); редактор, наблюдатель и режим «поддержка» не могут. Каждое изменение пишется в журнал клиента
(`audit_log`: site.off, site.on).
"""
from sqlalchemy import select
from sqlalchemy.orm import Session

from echo_api import auth_service
from echo_api.models import AuditLog, Client, Site, now
from echo_api.publishing import crosspost


class SiteOffError(RuntimeError):
    """Код идет в ответ {"error": код}: no_site (сайта в проекте нет), already_off, not_off, owner_only (проект
    передали другому человеку)."""

    def __init__(self, code: str, status: int = 409):
        super().__init__(code)
        self.code, self.status = code, status


def view(client: Client) -> dict | None:
    """Для ответа кабинету: None, пока сайт работает; иначе когда отключен."""
    if client.site_off_at is None:
        return None
    return {"at": client.site_off_at.isoformat()}


def _locked(db: Session, client_id, user_id) -> Client:
    # человек, замок публикации, клиент (db_locks). Под этим замком публикатор и импорт берут работу: начатый захват
    # закончится раньше ответа, а после ответа «отключен» нового уже не будет
    crosspost.lock_change(db, [client_id], user_id)
    # строка клиента под FOR UPDATE: два нажатия подряд не дают двух записей журнала
    client = db.scalar(select(Client).where(Client.id == client_id).with_for_update().execution_options(
        populate_existing=True))
    if not auth_service.lock_owner(db, user_id, client_id):  # проект передали, пока запрос ждал блокировку
        db.rollback()
        raise SiteOffError("owner_only", 403)
    return client


def turn_off(db: Session, client_id, user_id) -> Client:
    """Отключить: работа по клиенту останавливается со следующего захвата работы каждым процессом. Commit внутри."""
    client = _locked(db, client_id, user_id)
    if db.scalar(select(Site.id).where(Site.client_id == client_id)) is None:
        db.rollback()
        raise SiteOffError("no_site")
    if client.site_off_at is not None:
        db.rollback()
        raise SiteOffError("already_off")
    client.site_off_at, client.site_off_by = now(), user_id
    db.add(AuditLog(client_id=client_id, actor_user_id=user_id, actor_role="client", action="site.off",
                    object_id="", detail={}))
    db.commit()
    return client


def turn_on(db: Session, client_id, user_id) -> Client:
    """Включить: снимается только эта причина остановки; заявка на удаление и статус аккаунта действуют как раньше."""
    client = _locked(db, client_id, user_id)
    if client.site_off_at is None:
        db.rollback()
        raise SiteOffError("not_off")
    off_since = client.site_off_at
    client.site_off_at = client.site_off_by = None
    db.add(AuditLog(client_id=client_id, actor_user_id=user_id, actor_role="client", action="site.on",
                    object_id="", detail={"off_since": off_since.isoformat()}))
    db.commit()
    return client
