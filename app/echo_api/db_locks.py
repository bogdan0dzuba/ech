"""Порядок блокировок строк, общий для действий владельца: человек, клиент, сайт, остальное.

Так берет их сохранение сайта (`api_routes.put_site`). Действие, которое сначала держит клиента, а потом пишет в журнал
ссылку на человека, встречается с ним лоб в лоб: PostgreSQL отменяет одно из двух, человек видит ошибку 500
(Issue #1494).
"""
from sqlalchemy import select
from sqlalchemy.orm import Session

from echo_api.models import AppUser


def person_first(db: Session, user_id) -> None:
    """Строка человека, на которую сошлется журнал, до строки клиента. KEY SHARE: ровно то, что взяла бы сама вставка,
    поэтому действия одного человека друг друга не ждут, ждет только сохранение сайта."""
    db.execute(select(AppUser.id).where(AppUser.id == user_id).with_for_update(read=True, key_share=True))
