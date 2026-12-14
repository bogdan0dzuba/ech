"""Правила слияния аккаунтов для каждой внешней ссылки на client (Issue #370, A-DB-01, решения 50, 70, 79).

Список связей берется из метаданных SQLAlchemy: новая таблица с внешним ключом на client без правила в
auth_service.MERGE_RULES (или finance_db.MERGE_BLOCKING_TABLES) роняет тест, а не пропадает молча при слиянии."""
from datetime import date

import pytest
from fastapi.testclient import TestClient
from helpers import count, sign_in
from sqlalchemy import select, text
from test_email_login import (  # noqa: F401
    _claim_report,
    _merge_with_other_client,
    age,
    box,
    email_login,
    link_email,
    link_verify,
)

from echo_api import audit_service
from echo_api import auth_service as svc
from echo_api.database import Base
from echo_api.finance import finance_db
from echo_api.finance.models import FinAccount, FinCounterpartyRule, FinTransaction
from echo_api.main import app
from echo_api.models import (
    AppUser,
    AuditLog,
    AuditReport,
    Client,
    Connection,
    DeletionRequest,
    Membership,
    NotifyLinkCode,
    SiteProbe,
    SupportSession,
)

CONFLICT = {"error": "merge_needs_support"}


def client_foreign_keys():
    """(таблица, столбец, ON DELETE) для всех внешних ключей на client во всех схемах."""
    found = []
    for table in Base.metadata.tables.values():
        for fk in table.foreign_keys:
            if fk.column.table.name == "client" and fk.column.table.schema is None:
                found.append((table.fullname, fk.parent.name, (fk.ondelete or "NO ACTION").upper()))
    return sorted(found)


ALL_RULES = {**svc.MERGE_RULES, **dict.fromkeys(finance_db.MERGE_BLOCKING_TABLES, svc.BLOCK)}


def test_merge_rules_cover_every_client_foreign_key():
    """Каждая внешняя ссылка на client имеет правило, и в списке правил нет устаревших строк."""
    tables = [t for t, _, _ in client_foreign_keys()]
    assert len(tables) == len(set(tables)), "две ссылки из одной таблицы: правило нужно по каждому столбцу"
    missing = sorted(set(tables) - set(ALL_RULES))
    assert not missing, "нет правила слияния для связей на client: %s (auth_service.MERGE_RULES)" % missing
    stale = sorted(set(ALL_RULES) - set(tables))
    assert not stale, "правило без связи: %s" % stale
    assert not set(svc.MERGE_RULES) & set(finance_db.MERGE_BLOCKING_TABLES)
    assert set(ALL_RULES.values()) <= {svc.BLOCK, svc.DROP, svc.OWNER_ONLY}


def test_foreign_key_columns_are_client_id():
    """Проверка слияния ищет строки по client_id: другое имя столбца она бы не увидела."""
    assert {c for _, c, _ in client_foreign_keys()} == {"client_id"}


def test_set_null_and_restrict_links_always_block():
    """ON DELETE SET NULL молча теряет связь, RESTRICT роняет удаление ошибкой: допустимо только запрещать слияние."""
    for table, _, ondelete in client_foreign_keys():
        if ondelete != "CASCADE":
            assert ALL_RULES[table] == svc.BLOCK, (table, ondelete)


def test_only_restorable_tables_are_dropped_with_the_client():
    """Удаляется с клиентом только то, что человек восстановит сам (кнопка «Подключить», новая проба, новый код)."""
    dropped = {t for t, rule in ALL_RULES.items() if rule == svc.DROP}
    assert dropped == {"connection", "site_probe", "notify_link_code"}
    for table, _, ondelete in client_foreign_keys():
        if table in dropped:
            assert ondelete == "CASCADE", table


# --- поведение: слияние с каждой связью ------------------------------------------------------------------------

@pytest.fixture
def clean_finance(db):
    yield
    db.rollback()
    db.execute(text("TRUNCATE finance.fin_transaction, finance.fin_counterparty_rule, finance.fin_account CASCADE"))
    db.commit()


def refused(r, db):
    assert r.status_code == 409 and r.json() == CONFLICT, r.text
    assert count(db, Client) == 2 and count(db, AppUser) == 2


@pytest.mark.parametrize("status", ["new", "approved", "done", "declined", "withdrawn"])
def test_deletion_request_of_any_status_blocks_drop(web, box, db, status):  # noqa: F811
    """Решение 79: заявка, даже решенная, привязана к клиенту через SET NULL: такого клиента слияние не удаляет."""
    r = _merge_with_other_client(web, box, db, lambda cid: db.add(
        DeletionRequest(client_id=cid, client_ref=str(cid), status=status)))
    refused(r, db)
    assert db.scalar(select(DeletionRequest.client_id)) is not None


def test_audit_log_blocks_drop(web, box, db):  # noqa: F811
    """Журнал действий админа по клиенту (просмотр поддержкой) уходил бы каскадом: слияние отказывает, запись цела."""
    refused(_merge_with_other_client(web, box, db, lambda cid: db.add(
        AuditLog(client_id=cid, actor_role="admin", action="support.view"))), db)
    assert count(db, AuditLog) == 1


def test_support_session_blocks_drop(web, box, db):  # noqa: F811
    """Вход поддержки в кабинет клиента с причиной (решение 31) тоже след действий админа: слияние отказывает."""
    def prepare(cid):
        admin = AppUser(platform_role="admin", yandex_uid="9", yandex_login="boss", display_name="Админ")
        db.add(admin)
        db.flush()
        db.add(SupportSession(admin_user_id=admin.id, client_id=cid, token_hash=b"t" * 32, reason="проверка",
                              expires_at=svc.now() + svc.timedelta(minutes=30)))
    r = _merge_with_other_client(web, box, db, prepare)
    assert r.status_code == 409 and r.json() == CONFLICT, r.text
    assert count(db, SupportSession) == 1 and count(db, Client) == 2


def test_finance_transaction_label_blocks_drop(web, box, db, clean_finance):  # noqa: F811
    """Issue #362: метка «чей платеж» на операции выписки при удалении клиента обнулилась бы (SET NULL)."""
    def prepare(cid):
        acc = FinAccount(name="Счет", kind="bank")
        db.add(acc)
        db.flush()
        db.add(FinTransaction(account_id=acc.id, occurred_on=date(2026, 12, 1), direction="in", amount_minor=1000,
                              client_id=cid, dedup_key="k" * 32))
    refused(_merge_with_other_client(web, box, db, prepare), db)
    assert db.scalar(select(FinTransaction.client_id)) is not None


def test_finance_counterparty_rule_blocks_drop(web, box, db, clean_finance):  # noqa: F811
    refused(_merge_with_other_client(web, box, db, lambda cid: db.add(
        FinCounterpartyRule(match_inn="7700000000", client_id=cid))), db)
    assert db.scalar(select(FinCounterpartyRule.client_id)) is not None


def test_restorable_rows_go_with_the_duplicate(web, box, db):  # noqa: F811
    """Проба сайта и одноразовый код привязки чата: допустимое удаление, слияние проходит, клиент остается один."""
    def prepare(cid):
        db.add(SiteProbe(client_id=cid, host="dup.ru"))
        db.add(NotifyLinkCode(client_id=cid, purpose="private", code_sha256=b"h" * 32,
                              expires_at=svc.now() + svc.timedelta(minutes=5)))
    r = _merge_with_other_client(web, box, db, prepare)
    assert r.status_code == 200, r.text
    assert count(db, Client) == 1 and count(db, SiteProbe) == 0 and count(db, NotifyLinkCode) == 0
    assert count(db, Connection) <= 1


def test_claimed_report_survives_merge_then_audit_cleanup(web, box, db):  # noqa: F811
    """Сценарий Т1 отчета аудита: слияние не должно отвязать привязанный отчет, чтобы очистка не стерла его как
    «непривязанный». Слияние отказывает, затем очистка по сроку: отчет клиента на месте, клиент не удален."""
    r = _merge_with_other_client(web, box, db, lambda cid: _claim_report(db, cid))
    refused(r, db)
    db.execute(text("UPDATE audit_report SET created_at = now() - interval '40 days'"))
    db.commit()
    audit_service.housekeeping(db)
    (row,) = db.scalars(select(AuditReport)).all()
    assert row.client_id is not None


def test_empty_pair_still_merges_and_both_directions_are_checked(web, box, db):  # noqa: F811
    """Пустой дубль по-прежнему сливается без отказа (правила не ужесточили обычный случай)."""
    other = TestClient(app, follow_redirects=False)
    email_login(other, box, "ivan@mail.ru")
    sign_in(web)
    age(db, 61)
    link_email(web, "ivan@mail.ru")
    r = link_verify(web, box.code("ivan@mail.ru"))
    assert r.status_code == 200, r.text
    assert count(db, Client) == 1 and count(db, Membership) == 1
