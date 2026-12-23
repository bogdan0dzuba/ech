"""Порядок и режим блокировок строк: человек, клиент, сайт, остальное.

Почти каждое действие держит клиента, а в конце пишет в журнал ссылку на человека: внешний ключ берет строку человека
FOR KEY SHARE. Сохранение сайта (`api_routes.put_site`) берет их наоборот. Поэтому человека держим
`with_for_update(key_share=True)` (FOR NO KEY UPDATE): две правки одного человека идут по очереди, а запись в журнал его
не ждет. С обычным FOR UPDATE они встречались лоб в лоб: PostgreSQL отменял одно из двух, человек видел ошибку 500
(Issue #1494, #1496). Кто раньше полагался на то, что ссылка на человека ждет, берет человека так же.

FOR UPDATE остается там, где человека могут удалить (`client_delete`, `auth_service.link_identity`: они берут после него
и клиента, поэтому встретиться с журналом могут, см. app/tests/lock_order_known.txt), и там, где меняют или проверяют
вход, пароль, второй фактор и роль: клиента после человека эти действия не берут.
"""
from sqlalchemy import select
from sqlalchemy.orm import Session

from echo_api.models import AppUser


def person_first(db: Session, user_id) -> None:
    """Строка человека, на которую сошлется журнал, до строки клиента. KEY SHARE: ровно то, что взяла бы сама вставка.
    Ждет только держателей FOR UPDATE (выше), сохранение сайта не ждет."""
    db.execute(select(AppUser.id).where(AppUser.id == user_id).with_for_update(read=True, key_share=True))
