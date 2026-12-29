"""Проект передали другому сотруднику, пока запрос прежнего владельца ждал (Issue #1910).

Роль читается один раз, до маршрута (`api_routes.current`), а запрос потом ждет блокировку, иногда ту самую, что держит
передача. Поэтому владение сверяется еще раз перед первой фиксацией изменений запроса: владельца уже нет, 403
owner_only, и в базе не записано ничего. Одно место на все маршруты, где решение человека пишет первая фиксация.

Чтение без блокировки: в это время передача может держать членство и ждать наших строк. Дальше первой фиксации правило
не идет: за ней бывает запись итога того, что уже сделано снаружи (правка сайта, отзыв ключа), терять ее нельзя.
Поэтому маршрут, который до решения фиксирует что-то свое (счетчик попыток, аренду) и ждет, сверяет владельца сам:
`auth_service.lock_owner`. Служебная запись, которую терять нельзя, фиксируется через `commit_anyway`."""
from fastapi import HTTPException
from sqlalchemy import event, select
from sqlalchemy.orm import Session

from echo_api.models import Membership

KEY = "owner_guard"


def watch(db: Session, user_id, client_id) -> None:
    db.info[KEY] = (user_id, client_id)


def commit_anyway(db: Session) -> None:
    """Фиксация не решения человека, а того, что уже случилось снаружи (новый ключ сервиса, ушедшее письмо): нужна при
    любом владельце. Сверка остается следующей фиксации."""
    seen = db.info.pop(KEY, None)
    try:
        db.commit()
    finally:
        if seen is not None:
            db.info[KEY] = seen


@event.listens_for(Session, "before_commit")
def _check(db: Session) -> None:
    if KEY not in db.info or db.in_nested_transaction():
        return
    user_id, client_id = db.info[KEY]
    if db.scalar(select(Membership.user_id).where(Membership.user_id == user_id, Membership.client_id == client_id,
                                                  Membership.role == "owner")) is None:
        # отметка остается: если отказ перехватят, следующая попытка тоже ничего не зафиксирует
        raise HTTPException(403, "owner_only")
    del db.info[KEY]
