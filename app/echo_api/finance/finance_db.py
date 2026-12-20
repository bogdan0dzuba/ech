"""Единственная точка доступа к схеме `finance` (docs/ADMIN.md, раздел 3). Вызывается только из маршрутов админки
с разделом «finance». Клиентские таблицы и ScopedDb эту схему не знают. Исключения: client_has_finance_records
для слияния аккаунтов (auth_service), только факт «есть запись про клиента», без сумм и содержимого; правила и два
шага исполнения удаления данных клиента (deletion_rules, client_delete, Issue #627): число строк и удаление правил
сопоставления плательщика, без сумм и содержимого. Право на работу получает только признак покрытия."""
from sqlalchemy import delete, func, select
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


# Правила удаления данных клиента для схемы finance (Issue #627, docs/DATA-DELETION.md, раздел 3, группа И):
# таблица -> (правило, группа, категория для акта). deletion_rules.DELETION_RULES берет их отсюда.
DELETION_RULES_FINANCE = {
    "finance.client_payment": ("keep_finance", "И", "оплаты клиента"),
    "finance.fin_transaction": ("keep_finance", "И", "банковские операции"),
    "finance.fin_import": ("keep_finance", "И", "загрузки выписок"),
    "finance.fin_counterparty_rule": ("delete", "И", "правила сопоставления плательщика с клиентом"),
    "finance.fin_account": ("not_client_data", "К", "счета компании"),
    "finance.fin_balance_check": ("not_client_data", "К", "сверки остатков"),
    "finance.fin_category": ("not_client_data", "К", "статьи учета"),
}
_KEPT = ("finance.client_payment", "finance.fin_transaction")
_DELETED = "finance.fin_counterparty_rule"


def client_deletion_counts(db: Session, client_id) -> dict:
    """Число строк клиента в finance для сухого прогона и акта удаления: хранимые оплаты и метки операций, удаляемые
    правила сопоставления. Только числа."""
    out = {}
    for name in _KEPT + (_DELETED,):
        table = Base.metadata.tables[name]
        out[name] = db.scalar(select(func.count()).select_from(table).where(table.c.client_id == client_id))
    return out


def delete_client_counterparty_rules(db: Session, client_id) -> int:
    """Исполнение удаления: правила сопоставления плательщика с клиентом удаляются (их название и ИНН плательщика
    больше не нужны), оплаты и операции остаются (обязательное хранение). Без commit."""
    table = Base.metadata.tables[_DELETED]
    return db.execute(delete(table).where(table.c.client_id == client_id)).rowcount


def covers_service(db: Session, pkg, through, on, *, lock=False) -> bool:
    """Покрыт ли период от начала пакета до through уже поступившими оплатами этого проекта."""
    from echo_api.finance.commerce import covered_until
    from echo_api.finance.models import ClientPayment

    query = select(ClientPayment.period_from, ClientPayment.period_to).where(
        ClientPayment.client_id == pkg.client_id, ClientPayment.voided_at.is_(None),
        ClientPayment.paid_on <= on)
    # Аннулирование платежа ждет окончания выдачи приглашения или первого входа.
    periods = db.execute(query.with_for_update(read=True) if lock else query).all()
    until = covered_until(pkg, periods)
    return until is not None and until >= through


def has_payment_history(db: Session, client_id) -> bool:
    """Даже отмена платежа не разрешает незаметно перенести договор на другой домен."""
    from echo_api.finance.models import ClientPayment

    return db.scalar(select(ClientPayment.id).where(ClientPayment.client_id == client_id).limit(1)) is not None
