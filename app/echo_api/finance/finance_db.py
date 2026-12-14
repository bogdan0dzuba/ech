"""Единственная точка доступа к схеме `finance` (docs/ADMIN.md, раздел 3). Вызывается только из маршрутов админки
с разделом «finance». Клиентские таблицы и ScopedDb эту схему не знают. Исключение одно: client_has_payments для
слияния аккаунтов (auth_service), только факт «есть оплата», без сумм и записей."""
from sqlalchemy import select
from sqlalchemy.orm import Session

from echo_api.finance.models import ClientPayment, FinAccount


def accounts(db: Session) -> list[FinAccount]:
    return list(db.scalars(select(FinAccount).order_by(FinAccount.name, FinAccount.id)))


def client_has_payments(db: Session, client_id) -> bool:
    """Есть ли у клиента записи оплат (в том числе аннулированные): такой клиент не пустой и при слиянии аккаунтов
    не удаляется (Issue #93). Возвращает только факт, наружу не уходит ничего, кроме общего отказа слияния."""
    return db.scalar(select(ClientPayment.id).where(ClientPayment.client_id == client_id).limit(1)) is not None
