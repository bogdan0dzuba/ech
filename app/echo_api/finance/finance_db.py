"""Единственная точка доступа к схеме `finance` (docs/ADMIN.md, раздел 3). Вызывается только из маршрутов админки
с разделом «finance». Клиентские таблицы и ScopedDb эту схему не знают. Исключение одно: client_has_finance_records
для слияния аккаунтов (auth_service), только факт «есть запись про клиента», без сумм и содержимого."""
from sqlalchemy import select
from sqlalchemy.orm import Session

from echo_api.database import Base
from echo_api.finance.models import FinAccount

# Правило слияния аккаунтов для каждой внешней ссылки на client в схеме finance (Issue #370, A-DB-01). Все три
# запрещают удалить клиента при слиянии: оплата это учет компании (RESTRICT), метки «чей платеж» и подсказки
# плательщика при удалении клиента молча обнулились бы (SET NULL, Issue #362). Тест на метаданные требует, чтобы новая
# внешняя ссылка получила правило здесь или в auth_service.MERGE_RULES.
MERGE_BLOCKING_TABLES = frozenset(
    {"finance.client_payment", "finance.fin_transaction", "finance.fin_counterparty_rule"})


def accounts(db: Session) -> list[FinAccount]:
    return list(db.scalars(select(FinAccount).order_by(FinAccount.name, FinAccount.id)))


def client_has_finance_records(db: Session, client_id) -> bool:
    """Есть ли про клиента запись в finance: оплата (в том числе аннулированная), метка на операции выписки или
    подсказка плательщика. Такой клиент не пустой и при слиянии аккаунтов не удаляется (Issue #93, #362, #370).
    Таблицы берутся из того же MERGE_BLOCKING_TABLES, что и тест на внешние ключи: правило и проверка не расходятся
    (приемка PR 394, B1). Возвращает только факт."""
    for name in sorted(MERGE_BLOCKING_TABLES):
        table = Base.metadata.tables[name]
        if db.scalar(select(table.c.client_id).where(table.c.client_id == client_id).limit(1)) is not None:
            return True
    return False
