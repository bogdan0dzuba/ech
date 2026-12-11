"""Единственная точка доступа к схеме `finance` (docs/ADMIN.md, раздел 3). Вызывается только из маршрутов админки
с разделом «finance». Клиентские таблицы и ScopedDb эту схему не знают."""
from sqlalchemy import select
from sqlalchemy.orm import Session

from echo_api.finance.models import FinAccount


def accounts(db: Session) -> list[FinAccount]:
    return list(db.scalars(select(FinAccount).order_by(FinAccount.name, FinAccount.id)))
