"""Единственная точка доступа к схеме `finance` (docs/ADMIN.md, раздел 3). Вызывается только из маршрутов админки
с разделом «finance». Клиентские таблицы и ScopedDb эту схему не знают. Исключения: client_has_finance_records
для слияния аккаунтов (auth_service), только факт «есть запись про клиента», без сумм и содержимого; правила и два
шага исполнения удаления данных клиента (deletion_rules, client_delete, Issue #627): число строк и удаление правил
сопоставления плательщика, без сумм и содержимого. Право на работу получает только признак покрытия."""
from sqlalchemy import and_, case, delete, func, or_, select, update
from sqlalchemy.orm import Session

from echo_api.database import Base
from echo_api.db_locks import client_first
from echo_api.finance.models import FinAccount
from echo_api.models import ServicePackage

# Правило слияния аккаунтов для каждой внешней ссылки на client в схеме finance (Issue #370, A-DB-01). Все они
# запрещают удалить клиента при слиянии: оплата это учет компании (RESTRICT), метки «чей платеж» и подсказки
# плательщика при удалении клиента молча обнулились бы (SET NULL, Issue #362). Тест на метаданные требует, чтобы новая
# внешняя ссылка получила правило здесь или в auth_service.MERGE_RULES.
MERGE_BLOCKING_TABLES = frozenset(
    {"finance.client_payment", "finance.fin_transaction", "finance.fin_counterparty_rule",
     "finance.organization_link", "finance.site_cost", "finance.lead_credit"})


def accounts(db: Session) -> list[FinAccount]:
    """Счета учета без скрытых: счет банка, который владелец решил не вести (bank_sync)."""
    return list(db.scalars(select(FinAccount).where(FinAccount.hidden_at.is_(None))
                           .order_by(FinAccount.name, FinAccount.id)))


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
    "finance.site_cost": ("delete", "И", "расходы по сайту"),
    "finance.lead_credit": ("delete", "И", "история выбора заявки для платежа"),
    "finance.organization_link": ("delete", "И", "история принадлежности сайтов организациям"),
    "finance.organization": ("not_client_data", "К", "справочник внутренних меток организаций"),
    "finance.fin_account": ("not_client_data", "К", "счета компании"),
    "finance.fin_balance_check": ("not_client_data", "К", "сверки остатков"),
    "finance.fin_category": ("not_client_data", "К", "статьи учета"),
}
# что остается в finance после удаления клиента: таблица -> (колонки, что это, почему); deletion_rules.REMAINS
_TAX = "налоговый учет, 5 лет (НК РФ, ст. 23, п. 1, пп. 8)"
REMAINS_FINANCE = {
    "finance.client_payment": (("client_id", "product_label"),
                               "оплаты: сумма, даты, период, название услуги; примечания стерты", _TAX),
    "finance.fin_transaction": (
        ("bank_ref", "client_id", "counterparty_inn", "counterparty_name", "dedup_key", "party_key", "purpose"),
        "операции из выписки банка с плательщиком, ИНН и назначением платежа; заметки сотрудника стерты", _TAX),
    "finance.fin_import": (("filename", "stored_path"), "загруженные выписки банка целиком", _TAX),
}
_KEPT = ("finance.client_payment", "finance.fin_transaction")
_DELETED = tuple(k for k, rule in DELETION_RULES_FINANCE.items() if rule[0] == "delete")


def _where(name, client_id):
    table = Base.metadata.tables[name]
    if name == "finance.lead_credit":
        from echo_api.sales import reports_for_deletion

        return (table.c.client_id == client_id) | table.c.report_id.in_(reports_for_deletion(client_id))
    return table.c.client_id == client_id


def client_deletion_counts(db: Session, client_id) -> dict:
    """Число строк клиента в finance для сухого прогона и акта удаления: хранимые оплаты и метки операций, удаляемые
    правила сопоставления. Только числа."""
    out = {}
    for name in _KEPT + _DELETED:
        table = Base.metadata.tables[name]
        out[name] = db.scalar(select(func.count()).select_from(table).where(_where(name, client_id)))
    return out


def delete_client_links(db: Session, client_id) -> dict:
    """Числа удаленных связей. Выписки, платежи, общие расходы и справочник меток не затрагиваются."""
    return {name: db.execute(delete(Base.metadata.tables[name]).where(_where(name, client_id))
                             .execution_options(synchronize_session=False)).rowcount for name in _DELETED}


def erase_client_text(db: Session, client_id) -> dict:
    """Стереть слова сотрудников о клиенте в хранимых деньгах: для учета нужны сумма, даты и основание (Issue #627)."""
    payment, operation = (Base.metadata.tables[name] for name in _KEPT)
    void = case((payment.c.voided_at.is_not(None), "стерто при удалении данных клиента"))
    conn = db.connection()
    return {table.fullname: conn.execute(update(table).where(table.c.client_id == client_id).values(values)).rowcount
            for table, values in ((payment, {"note": "", "void_reason": void}), (operation, {"note": ""}))}


def covers_service(db: Session, pkg, through, on, *, lock=False) -> bool:
    """Покрыт ли период от начала пакета до through уже поступившими оплатами этого проекта."""
    from echo_api.finance.commerce import covered_until
    from echo_api.finance.models import ClientPayment
    from echo_api.finance.payments import counted_from

    if lock:  # клиент раньше оплат: начало срока тарифа держит его и ждет их, а вызвавшая работа потом пишет журнал
        client_first(db, pkg.client_id)
    query = select(ClientPayment.period_from, ClientPayment.period_to).where(
        ClientPayment.client_id == pkg.client_id, ClientPayment.voided_at.is_(None),
        ClientPayment.paid_on <= on)
    # Аннулирование платежа ждет окончания выдачи приглашения или первого входа.
    rows = db.execute(query.with_for_update(read=True) if lock else query)
    periods = [(start, end) for start, end in rows]
    if pkg.awaits_first_article:  # срок начнет первая статья, до нее оплаченные дни не идут
        periods = counted_from(pkg.started_on, periods, pkg.start_day)
    until = covered_until(pkg, periods)
    return until is not None and until >= through


def paid_on_day(on):
    """Проекты с поступившей оплатой за этот день: грубый отбор запросом. Непрерывность от начала пакета проверяет
    covers_service. У тарифа, который ждет первой статьи, оплаченные дни еще не идут: подходит любая оплата."""
    from echo_api.finance.models import ClientPayment

    waiting = select(ServicePackage.client_id).where(ServicePackage.closed_at.is_(None),
                                                     ServicePackage.awaits_first_article.is_(True))
    return select(ClientPayment.client_id).where(
        ClientPayment.voided_at.is_(None), ClientPayment.paid_on <= on,
        or_(and_(ClientPayment.period_from <= on, ClientPayment.period_to >= on), ClientPayment.client_id.in_(waiting)))


def start_payments(db: Session, client_id, day, since) -> list[dict]:
    """Срок тарифа начался в день day: перенести периоды действующих оплат, чтобы первый оплаченный день совпал с
    ним. Оплаты прежнего договора (закончились до дня since) остаются. Возвращает прежние и новые периоды для журнала,
    без сумм."""
    from echo_api.finance.models import ClientPayment
    from echo_api.finance.payments import counted_from

    rows = list(db.scalars(select(ClientPayment).where(
        ClientPayment.client_id == client_id, ClientPayment.voided_at.is_(None), ClientPayment.period_to >= since)
        .order_by(ClientPayment.period_from, ClientPayment.id).with_for_update()))
    moved = []
    periods = counted_from(day, [(r.period_from, r.period_to) for r in rows], since)
    for row, (start, end) in zip(rows, periods, strict=True):
        moved.append({"id": str(row.id), "was": [row.period_from.isoformat(), row.period_to.isoformat()],
                      "now": [start.isoformat(), end.isoformat()]})
        row.period_from, row.period_to = start, end
    db.flush()
    return moved


def has_payment_history(db: Session, client_id) -> bool:
    """Даже отмена платежа не разрешает незаметно перенести договор на другой домен."""
    from echo_api.finance.models import ClientPayment

    return db.scalar(select(ClientPayment.id).where(ClientPayment.client_id == client_id).limit(1)) is not None
