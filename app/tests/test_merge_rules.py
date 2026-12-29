"""Правила слияния аккаунтов для каждой внешней ссылки на client (Issue #370, A-DB-01, решения 50, 70, 79).

Список связей берется из метаданных SQLAlchemy: новая таблица с внешним ключом на client без правила в
auth_service.MERGE_RULES (или finance_db.MERGE_BLOCKING_TABLES) роняет тест, а не пропадает молча при слиянии."""
from datetime import UTC, date, datetime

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
    CompanyProfileChange,
    CompanyProfileConfirm,
    CompanyProfileDraft,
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
    """С клиентом удаляется лишь то, что человек восстановит сам: кнопка «Подключить», проба, код, план; снимок
    запросов Вебмастера и причины поиска соберет сборщик (Issue #679, #355)."""
    dropped = {t for t, rule in ALL_RULES.items() if rule == svc.DROP}
    assert dropped == {"connection", "site_probe", "site_plan", "site_index", "site_index_page", "notify_link_code",
                       "wm_query", "search_split", "wm_snapshot", "search_problem", "page_check", "company_profile_run",
                       "company_profile_fact"}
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
        DeletionRequest(client_id=cid, client_ref=str(cid), status=status,
                        executed_at=datetime.now(UTC) if status == "done" else None)))
    refused(r, db)
    assert db.scalar(select(DeletionRequest.client_id)) is not None


@pytest.mark.parametrize("make", [
    lambda cid: CompanyProfileDraft(client_id=cid, host="dup.ru"),
    lambda cid: CompanyProfileChange(client_id=cid, field="services", action="add", new_text="Услуга"),
    lambda cid: CompanyProfileConfirm(client_id=cid, fields=["services"]),
], ids=["draft", "change", "confirm"])
def test_company_profile_input_and_decisions_block_drop(web, box, db, make):  # noqa: F811
    """«О компании» (решение 935): черновик, решение по предложению и журнал подтверждений это ввод клиента, слияние
    их не стирает каскадом, а отказывает (запуски и факты восстановит новый обход, они в DROP)."""
    model = None

    def prepare(cid):
        nonlocal model
        model = make(cid)
        db.add(model)
    refused(_merge_with_other_client(web, box, db, prepare), db)
    assert db.scalar(select(type(model).client_id)) is not None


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
    """Проба сайта и одноразовый код привязки чата (вставлен без журнала): допустимое удаление, слияние проходит.
    Через API выдача кода пишет audit_log и слияние блокирует (test_issued_telegram_code_blocks_drop)."""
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


def test_new_finance_table_in_rule_is_really_checked(web, box, db, monkeypatch, clean_finance):  # noqa: F811
    """Приемка PR 394, B1: таблица, вписанная в MERGE_BLOCKING_TABLES, проверяется на самом деле, а не только
    числится в правиле: иначе слияние молча обнулило бы SET NULL-связь."""
    from sqlalchemy import Column, ForeignKey, Integer, Table
    from sqlalchemy.dialects.postgresql import UUID

    probe = Table("zz_merge_probe", Base.metadata, Column("id", Integer, primary_key=True),
                  Column("client_id", UUID(as_uuid=True), ForeignKey("client.id", ondelete="SET NULL")),
                  schema="finance")
    probe.create(db.get_bind())
    try:
        rules = finance_db.MERGE_BLOCKING_TABLES | {"finance.zz_merge_probe"}
        monkeypatch.setattr(finance_db, "MERGE_BLOCKING_TABLES", rules)
        r = _merge_with_other_client(web, box, db, lambda cid: db.execute(probe.insert().values(id=1, client_id=cid)))
        refused(r, db)
        assert db.execute(select(probe.c.client_id)).scalar() is not None
    finally:
        db.rollback()
        probe.drop(db.get_bind())
        Base.metadata.remove(probe)


def test_merge_check_locks_the_client_against_concurrent_writes(web, box, db):  # noqa: F811
    """Приемка PR 394, B3: _droppable берет блокировку клиента (FOR UPDATE): параллельная заявка на удаление
    ждет конца слияния, а не вставляется в клиента, которого слияние сейчас удалит."""
    from sqlalchemy.exc import OperationalError

    from echo_api.database import session_factory

    for mail in ("a@mail.ru", "b@mail.ru"):
        email_login(TestClient(app, follow_redirects=False), box, mail)
    victim = db.scalar(select(Membership.client_id).join(AppUser, AppUser.id == Membership.user_id)
                       .where(AppUser.email == "a@mail.ru"))
    owner_id = db.scalar(select(AppUser.id).where(AppUser.email == "a@mail.ru"))
    s1, s2 = session_factory()(), session_factory()()
    try:
        assert svc._droppable(s1, s1.get(AppUser, owner_id)) is True  # блокировка клиента взята и держится
        s2.execute(text("SET lock_timeout = '700ms'"))
        with pytest.raises(OperationalError):
            s2.add(DeletionRequest(client_id=victim, client_ref=str(victim), status="new"))
            s2.flush()
    finally:
        s1.rollback()
        s2.rollback()
        s1.close()
        s2.close()


def test_issued_telegram_code_blocks_drop(web, box, db):  # noqa: F811
    """Приемка PR 394, B2: настоящая выдача кода привязки Telegram пишет audit_log, поэтому клиент с кодом слиянием
    не удаляется (так и записано в CABINET.md и решении 50)."""
    from echo_api.notify import link

    def prepare(cid):
        owner = db.scalar(select(AppUser).join(Membership, Membership.user_id == AppUser.id)
                          .where(Membership.client_id == cid))
        link.issue(db, cid, owner, "private", "echo_bot")
    r = _merge_with_other_client(web, box, db, prepare)
    refused(r, db)
