"""«Поступления без клиента» для менеджера (Issue #1671): чей платеж и какой период, одной транзакцией."""
import threading
import uuid
from datetime import date

import pytest
from notify_support import make_client
from sqlalchemy import select, text
from test_admin_ai_keys import staff_user
from test_client_payments import boss  # noqa: F401
from test_finance_commerce import PRICE
from test_finance_commerce import setup as contract
from test_finance_view import H, bank_account, category, feed
from test_finance_view import add as operation

from echo_api import domain_moves
from echo_api.finance import payments, receipt_routes
from echo_api.finance.models import ClientPayment, FinTransaction
from echo_api.models import BankFeed, Client, PlatformAuditLog, Site, now

pytestmark = pytest.mark.usefixtures("dated_tariffs")

URL = "/api/admin/finance/receipts"
ON = date(2026, 12, 19)


@pytest.fixture(autouse=True)
def reset(db, monkeypatch):
    monkeypatch.setattr(payments, "today", lambda: ON)
    yield
    db.rollback()
    db.execute(text("TRUNCATE finance.client_payment, finance.fin_transaction, finance.fin_import, "
                    "finance.fin_category, finance.fin_account CASCADE"))
    db.execute(text("DELETE FROM bank_feed"))
    db.commit()


@pytest.fixture
def manager(boss, db, gw):  # noqa: F811
    return staff_user(gw, db, sections=("receipts",))


@pytest.fixture
def echo(boss, db):  # noqa: F811
    feed(db, "echo", "tax", only=["echo"])
    return bank_account(db)


def came(db, account, amount=PRICE, day=(12, 18), **over):
    """Приход без клиента. Возвращает id операции."""
    operation(db, account, day, "in", amount, **{"counterparty_name": "ООО Вент", "purpose": "По счету 104", **over})
    return str(db.scalar(select(FinTransaction.id).order_by(FinTransaction.created_at.desc()).limit(1)))


def site(db, client, url):
    db.add(Site(client_id=client.id, url=url))
    db.commit()


def bind(who, tx, client, start="2026-12-01", end="2026-12-31", **over):
    return who.post(f"{URL}/{tx}/assign", headers=H,
                    json={"client_id": str(client.id), "period_from": start, "period_to": end, **over})


def undo(who, tx, payment_id):
    return who.post(f"{URL}/{tx}/undo", headers=H, json={"payment_id": str(payment_id)})


def state(db, tx):
    """(клиент операции, действующие оплаты этой операции)."""
    db.expire_all()
    row = db.get(FinTransaction, uuid.UUID(tx))
    live = db.scalars(select(ClientPayment).where(ClientPayment.fin_transaction_id == row.id,
                                                  ClientPayment.voided_at.is_(None))).all()
    return row.client_id, live


def test_queue_is_only_unassigned_income_of_the_chosen_account(manager, db, echo):
    tax = bank_account(db, "tax", "Налог")
    client, _ = make_client(db, "Вент")
    income, interest = category(db, "Оплата от клиента", "in"), category(db, "Проценты по счетам", "in")
    owner = category(db, "Взнос владельца", "in", "financing")
    transfer = category(db, "Перевод между счетами", "transfer")
    fresh, marked = came(db, echo, 100, (12, 18)), came(db, echo, 200, (12, 17), category=income)
    for cat in (interest, owner, transfer):
        came(db, echo, 300, category=cat, purpose="СКРЫТО")
    came(db, echo, 400, client=client, purpose="СКРЫТО")
    came(db, echo, 500, deleted_at=now(), purpose="СКРЫТО")
    came(db, tax, 600, purpose="СКРЫТО")
    operation(db, echo, (12, 18), "out", 700, purpose="СКРЫТО")
    r = manager.get(URL)
    assert r.status_code == 200 and "СКРЫТО" not in r.text and "7707083893" not in r.text and "СЕКРЕТ" not in r.text
    body = r.json()
    # последних привязок у менеджера нет
    assert set(body) == {"account", "today", "total", "read_at", "read_failed", "items", "clients"}
    assert (body["account"], body["total"]) == ("ECHO AI, …4821", 2)
    assert body["items"][0] == {"id": fresh, "day": "2026-12-18", "amount_minor": 100, "currency": "RUB",
                                "payer": "ООО Вент", "purpose": "По счету 104",
                                "suggestion": body["items"][0]["suggestion"]}
    assert [x["id"] for x in body["items"]] == [fresh, marked]


@pytest.mark.parametrize("only", [None, ["echo", "tax"], ["gone"]])
def test_no_single_chosen_account_no_receipts(manager, db, only):
    feed(db, "echo", "tax", only=only)
    echo = bank_account(db)
    client, _ = make_client(db)
    tx = came(db, echo)
    assert (manager.get(URL).status_code, manager.get(URL).json()) == (409, {"error": "account_not_chosen"})
    assert bind(manager, tx, client).json() == {"error": "account_not_chosen"}
    assert state(db, tx) == (None, [])


def test_other_account_cannot_be_assigned_by_id(manager, db, echo):
    tax = bank_account(db, "tax", "Налог")
    client, _ = make_client(db)
    tx = came(db, tax)
    assert (bind(manager, tx, client).status_code, state(db, tx)) == (409, (None, []))


def test_assign_marks_client_period_and_category_together(manager, db, echo):
    income = category(db, "Оплата от клиента", "in")
    client, _ = contract(db)
    tx = came(db, echo)
    r = bind(manager, tx, client)
    assert (r.status_code, r.json()) == (200, {"id": tx, "client_name": client.name, "period_from": "2026-12-01",
                                               "period_to": "2026-12-31"})
    owner, (payment,) = state(db, tx)
    assert (owner, payment.client_id, payment.amount_minor, payment.currency, payment.paid_on) == (
        client.id, client.id, PRICE, "RUB", date(2026, 12, 18))
    row = db.get(FinTransaction, uuid.UUID(tx))
    assert (row.category_id, row.status) == (income.id, "categorized")
    assert manager.get(URL).json()["total"] == 0
    log = db.scalars(select(PlatformAuditLog).where(PlatformAuditLog.action == "receipt.assign")).one()
    assert (log.object_id, log.detail) == (str(payment.id), {"client_id": str(client.id), "transaction_id": tx,
                                                             "entered_before": False})
    again = bind(manager, tx, client, "2027-01-01", "2027-01-31")
    assert (again.status_code, again.json()) == (409, {"error": "receipt_not_open"})
    assert len(state(db, tx)[1]) == 1


def test_human_category_stays_and_missing_article_is_not_an_error(manager, db, echo):
    client, _ = make_client(db)
    off = category(db, "Оплата от клиента", "in")
    off.is_active = False
    db.commit()
    tx = came(db, echo)
    assert bind(manager, tx, client).status_code == 200
    row = db.get(FinTransaction, uuid.UUID(tx), populate_existing=True)
    assert (row.category_id, row.status) == (None, "new")
    off.is_active = True
    db.commit()
    sure = came(db, echo, category=off, status="confirmed")
    assert bind(manager, sure, client, "2027-01-01", "2027-01-31").status_code == 200
    assert db.get(FinTransaction, uuid.UUID(sure), populate_existing=True).status == "confirmed"


def test_crossing_period_is_refused_without_a_way_around(manager, db, echo):
    client, _ = make_client(db)
    db.add(ClientPayment(client_id=client.id, amount_minor=5, paid_on=ON, period_from=date(2026, 12, 31),
                         period_to=date(2027, 1, 30)))
    db.commit()
    tx = came(db, echo)
    r = bind(manager, tx, client)
    assert (r.status_code, r.json()) == (409, {"error": "period_overlap", "overlaps": [
        {"period_from": "2026-12-31", "period_to": "2027-01-30", "same_money": False}]})
    assert bind(manager, tx, client, allow_overlap=True).status_code == 422
    assert state(db, tx) == (None, [])
    assert bind(manager, tx, client, "2026-12-01", "2026-12-30").status_code == 200


def test_payment_entered_by_hand_is_linked_not_doubled(manager, db, echo):
    """Владелец уже внес оплату руками: те же деньги и те же даты связываются с выпиской."""
    client, _ = make_client(db)
    hand = ClientPayment(client_id=client.id, amount_minor=PRICE, paid_on=date(2026, 12, 17),
                         period_from=date(2026, 12, 1), period_to=date(2026, 12, 31), note="руками")
    db.add(hand)
    db.commit()
    tx, other = came(db, echo), came(db, echo, PRICE + 1)
    assert bind(manager, other, client).json()["overlaps"][0]["same_money"] is False
    near = bind(manager, tx, client, "2026-12-02", "2026-12-31")
    assert (near.status_code, near.json()["overlaps"][0]["same_money"]) == (409, True)
    assert bind(manager, tx, client).status_code == 200
    assert [p.id for p in state(db, tx)[1]] == [hand.id]
    assert db.query(ClientPayment).count() == 1
    log = db.scalars(select(PlatformAuditLog).where(PlatformAuditLog.action == "receipt.assign")).one()
    assert log.detail["entered_before"] is True
    second = came(db, echo)
    assert bind(manager, second, client).json()["overlaps"][0]["same_money"] is False  # уже связана


def by_hand(db, client, paid_on=date(2026, 12, 4), start=date(2026, 12, 1), end=date(2026, 12, 31), **over):
    row = ClientPayment(**{"client_id": client.id, "amount_minor": PRICE, "paid_on": paid_on, "period_from": start,
                           "period_to": end, **over})
    db.add(row)
    db.commit()
    return row


def test_suggested_period_does_not_double_a_payment_entered_by_hand(manager, db, echo):
    """Декабрь внесли руками, экран предлагает январь: пересечения нет, но деньги те же."""
    client, _ = contract(db, months=3)
    hand, tx = by_hand(db, client), came(db, echo)
    offered = manager.get(URL).json()["clients"][0]["next_from"]
    assert offered == "2027-01-01"
    r = bind(manager, tx, client, offered, "2027-01-31")
    assert (r.status_code, r.json()) == (409, {"error": "same_money_entered", "overlaps": [
        {"period_from": "2026-12-01", "period_to": "2026-12-31", "same_money": True, "payment_id": str(hand.id)}]})
    assert state(db, tx) == (None, [])
    assert bind(manager, tx, client, offered, "2027-01-31", confirm_other_payment=True).status_code == 200
    second = came(db, echo)
    assert bind(manager, second, client).status_code == 200
    assert [p.id for p in state(db, second)[1]] == [hand.id]


@pytest.mark.parametrize("over", [{"amount_minor": PRICE + 1}, {"currency": "USD"}, {"paid_on": date(2026, 12, 3)},
                                  {"voided_at": now(), "void_reason": "ошибка"}])
def test_other_money_entered_by_hand_does_not_stop(manager, db, echo, over):
    client, _ = make_client(db)
    by_hand(db, client, **over)
    assert bind(manager, came(db, echo), client, "2027-01-01", "2027-01-31").status_code == 200


def test_payment_of_a_recalled_operation_waits_for_the_new_one(manager, db, echo):
    """Банк прислал ту же операцию под другим номером: старая удалена вместе с привязкой, оплата не удваивается."""
    client, _ = make_client(db)
    old = came(db, echo)
    assert bind(manager, old, client).status_code == 200
    db.execute(text("UPDATE finance.fin_transaction SET deleted_at = now() WHERE id = :i"), {"i": old})
    db.commit()
    new = came(db, echo)
    assert bind(manager, new, client, "2027-01-01", "2027-01-31").json()["error"] == "same_money_entered"
    assert bind(manager, new, client).status_code == 200
    assert len(state(db, new)[1]) == 1 and db.query(ClientPayment).count() == 1


def test_same_day_and_sum_on_another_site_of_the_owner_needs_a_yes(manager, db, echo):
    client, user = make_client(db, "Первый")
    from echo_api.models import Membership
    second, _ = make_client(db, "Второй", owner="petr")
    db.add(Membership(user_id=user.id, client_id=second.id, role="owner"))
    db.commit()
    first, twin = came(db, echo), came(db, echo)
    assert bind(manager, first, client).status_code == 200
    r = bind(manager, twin, second)
    assert (r.status_code, r.json(), state(db, twin)) == (409, {"error": "similar_project_payment"}, (None, []))
    assert bind(manager, twin, second, confirm_other_project=True).status_code == 200


@pytest.mark.parametrize("start,end", [("2026-12-31", "2026-12-01"), ("2026-12-01", "2030-12-01"), ("1.12.2026", "x")])
def test_bad_period(manager, db, echo, start, end):
    client, _ = make_client(db)
    tx = came(db, echo)
    assert (bind(manager, tx, client, start, end).status_code, state(db, tx)) == (400, (None, []))


def test_only_real_clients_can_be_chosen(manager, db, echo):
    """Тестовый, внутренний, удаленный и архивный проекты не предлагаем и по прямому запросу не принимаем."""
    good, _ = make_client(db, "Живой")
    hidden = [make_client(db, name)[0] for name in ("Тест", "Внутренний", "Удален", "Архив")]
    hidden[0].test, hidden[1].internal, hidden[2].status, hidden[3].archived_at = True, True, "deleted", now()
    db.commit()
    tx = came(db, echo)
    names = [c["name"] for c in manager.get(URL).json()["clients"]]
    assert "Живой" in names and not {"Тест", "Внутренний", "Удален", "Архив"} & set(names)
    for client in hidden:
        r = bind(manager, tx, client)
        assert (r.status_code, r.json()) == (404, {"error": "client_not_found"})
    assert state(db, tx) == (None, [])


def test_next_period_and_price(manager, boss, db, gw, echo):  # noqa: F811
    came(db, echo)
    due, _ = contract(db)
    ahead, _ = make_client(db, "Вперед")
    db.add(ClientPayment(client_id=ahead.id, amount_minor=1, paid_on=ON, period_from=ON, period_to=date(2027, 1, 18)))
    old, _ = make_client(db, "Давно")
    db.add(ClientPayment(client_id=old.id, amount_minor=1, paid_on=date(2026, 1, 1), period_from=date(2026, 1, 1),
                         period_to=date(2026, 1, 31)))
    db.add(ClientPayment(client_id=old.id, amount_minor=1, paid_on=ON, period_from=ON, period_to=date(2027, 5, 1),
                         voided_at=now(), void_reason="ошибка"))
    db.commit()
    rows = {c["id"]: c for c in manager.get(URL).json()["clients"]}
    assert [rows[str(c.id)]["next_from"] for c in (due, ahead, old)] == ["2026-12-01", "2027-01-19", "2026-12-19"]
    assert "price_minor" not in rows[str(due.id)]
    due.status = "closed"  # долг закрытого клиента начинается с того же дня
    db.commit()
    assert {c["id"]: c for c in manager.get(URL).json()["clients"]}[str(due.id)]["next_from"] == "2026-12-01"
    priced = staff_user(gw, db, "4004", "anna", sections=("receipts", "service_packages"))
    assert {c["id"]: c for c in priced.get(URL).json()["clients"]}[str(due.id)]["price_minor"] == PRICE


def test_only_the_open_contract_counts(manager, db, echo):
    """Прежний договор закрыт: первый день берем не из него. Новый ждет первой статьи: экран спросит месяцы."""
    client, pkg = contract(db)
    came(db, echo)

    def seen():
        return manager.get(URL).json()["clients"][0]

    pkg.awaits_first_article = True
    db.commit()
    assert seen()["awaits_first_article"] is True
    pkg.awaits_first_article, pkg.closed_at, pkg.closed_reason = False, now(), "ended"
    db.commit()
    assert (seen()["awaits_first_article"], seen()["next_from"]) == (False, "2026-12-19")


def test_period_chosen_under_another_tariff_is_not_recorded(manager, db, echo):
    """Форма открыта без тарифа, за это время его назначили: прежний период лег бы мимо первого дня."""
    client, pkg = contract(db)
    tx = came(db, echo)

    def terms():
        db.commit()
        return manager.get(URL).json()["clients"][0]["terms"]

    pkg.closed_at, pkg.closed_reason = now(), "ended"
    old = [terms()]
    pkg.closed_at = pkg.closed_reason = None
    pkg.awaits_first_article = True
    old.append(terms())
    pkg.awaits_first_article = False
    old.append(terms())
    pkg.started_on = date(2026, 12, 2)
    fresh = terms()
    assert old[0] == "none" and len({*old, fresh}) == 4
    for seen in old:
        r = bind(manager, tx, client, terms=seen)
        assert (r.status_code, r.json(), state(db, tx)) == (409, {"error": "terms_changed"}, (None, []))
    assert bind(manager, tx, client, terms=fresh).status_code == 200


def test_suggestion_by_site_then_by_payer(manager, db, echo):
    vent, _ = make_client(db, "Вент")
    sad, _ = make_client(db, "Сад")
    site(db, vent, "https://www.vent.example/")
    site(db, sad, "https://сад-и-цветы.рф")

    def hint(**over):
        tx = came(db, echo, **over)
        found = next(x for x in manager.get(URL).json()["items"] if x["id"] == tx)["suggestion"]
        db.execute(text("UPDATE finance.fin_transaction SET deleted_at = now() WHERE id = :i"), {"i": tx})
        db.commit()
        return found and (found["client_id"], found["by"])

    assert hint(purpose="Ведение VENT.example, счет 104") == (str(vent.id), "site")
    assert hint(purpose="Оплата за сад-и-цветы.рф") == (str(sad.id), "site")
    assert hint(purpose="vent.example и сад-и-цветы.рф") is None
    assert hint(purpose="Оплата за blog-vent.example") is None  # другой сайт, а не часть нашего
    assert hint(purpose="Без адреса") is None
    assert hint(purpose="vent.example и new.example") is None  # второй сайт нам незнаком
    assert hint(purpose="почта boss@vent.example, за new.example") is None
    assert hint(purpose="Почта boss@vent.example") is None
    assert hint(purpose="blog.vent.example, vent.example/services, счет на buh@mail.ru") == (str(vent.id), "site")
    came(db, echo, day=(11, 20), client=vent, counterparty_name="ООО Вент", counterparty_inn="7700000001")
    known = {"counterparty_name": "ООО Вент", "counterparty_inn": "7700000001"}
    assert hint(purpose="По договору 1.2 от 23.12.2026", **known) == (str(vent.id), "payer")
    assert hint(purpose="За новый сайт other.example", **known) is None  # платит за сайт, которого мы не знаем
    assert hint(purpose="Аванс", counterparty_name="ООО Вент", counterparty_inn="7700000002") is None  # тезка
    for purpose in ("Аванс, в т.ч.НДС 20%", "Услуги.Без НДС", "г.Москва, аванс", "гор.Москва", "Счет на ivan@mail.ru",
                    "Счет.pdf", "Счет №5.xlsx, акт.docx.", "Тариф /tarif.html"):
        assert hint(purpose=purpose, **known) == (str(vent.id), "payer")
    for purpose in ("За кафе.москва", "За счет.pdf.example", "За docs.zip-shop.example", "За кафе.docs"):
        assert hint(purpose=purpose, **known) is None  # это адреса, а не город и не файл
    assert hint(purpose="vent.example/price.html") == (str(vent.id), "site")
    assert hint(purpose="Аванс", counterparty_name="Петров Петр", counterparty_inn="7700000001") is None  # ИНН банка
    own, _ = make_client(db, "Свой")  # не помечен внутренним, а наш адрес стоит в назначении обычной оплаты
    site(db, own, "https://echo-ai.tech")
    for purpose in ("Оплата сервиса echo-ai.tech за декабрь", "Доступ к https://app.echo-ai.tech/plan",
                    "За echo-ai.tech."):
        assert hint(purpose=purpose, **known) == (str(vent.id), "payer")
        assert hint(purpose=purpose) is None
    assert hint(purpose="echo-ai.tech, сайт vent.example") == (str(vent.id), "site")
    for purpose in ("Сайт my-echo-ai.tech", "Сайт echo-ai.tech.ru", "Сайт echo-ai.tech-shop.ru"):
        assert hint(purpose=purpose, **known) is None  # чужие сайты, похожие на наш
    came(db, echo, day=(11, 21), client=sad, **known)
    assert hint(purpose="Аванс", **known) is None  # платил за двоих
    came(db, echo, day=(11, 22), client=vent, counterparty_name="Иванов Иван", counterparty_inn="")
    nameless = {"counterparty_name": "Иванов Иван", "counterparty_inn": ""}
    assert hint(purpose="Аванс", **nameless) is None  # ИНН пуст: однофамильцев много
    assert hint(purpose="Аванс за vent.example", **nameless) == (str(vent.id), "site")


def test_waiting_is_the_same_number_without_the_queue(manager, boss, db, gw, echo):  # noqa: F811
    def seen(who=manager):
        db.commit()
        return who.get(f"{URL}/waiting").json()

    assert seen() == {"total": 0, "read_failed": False}
    came(db, echo)
    came(db, bank_account(db, "tax", "Налог"))
    assert seen() == {"total": 1, "read_failed": False}
    echo.bank_error = "unavailable"
    assert seen() == {"total": 1, "read_failed": True}
    assert seen(staff_user(gw, db, "4004", "anna", sections=("clients",))) == {"error": "section_closed"}
    db.get(BankFeed, "bank").only = ["echo", "tax"]
    db.commit()
    assert manager.get(f"{URL}/waiting").json() == {"error": "account_not_chosen"}


def test_social_page_is_not_a_site_of_the_client(manager, db, echo):
    client, _ = make_client(db, "Группа")
    site(db, client, "https://vk.com/club1")
    came(db, echo, purpose="Продвижение vk.com/other")
    assert manager.get(URL).json()["items"][0]["suggestion"] is None


def test_new_project_of_a_domain_move(manager, db, echo):
    """Проект еще не выдан: первый день берем из его договора. Отмененный выбрать нельзя."""
    client, _ = contract(db)
    db.add(PlatformAuditLog(actor_role="super_admin", action=domain_moves.PREPARE, object_id=str(client.id), detail={}))
    db.commit()
    tx = came(db, echo)
    assert manager.get(URL).json()["clients"][0]["next_from"] == "2026-12-01"
    db.add(PlatformAuditLog(actor_role="super_admin", action=domain_moves.CANCEL, object_id=str(client.id), detail={}))
    db.commit()
    assert (manager.get(URL).json()["clients"], bind(manager, tx, client).status_code) == ([], 404)


def test_unread_statement_is_not_an_empty_queue(manager, db, echo):
    def seen():
        db.commit()
        body = manager.get(URL).json()
        return body["total"], body["read_at"] is None, body["read_failed"]

    assert seen() == (0, True, False)
    echo.bank_read_at, echo.bank_error = now(), "unavailable"
    assert seen() == (0, False, True)
    echo.bank_error = None
    assert seen() == (0, False, False)
    db.get(BankFeed, "bank").ledger_error = "tls"
    assert seen() == (0, False, True)


def test_undo_always_returns_to_the_queue(manager, boss, db, echo):  # noqa: F811
    """Приход со статьей «Прочие поступления» связали в «Оплатах»: без снятия статьи он пропал бы из очереди."""
    client, _ = make_client(db)
    other, paid = category(db, "Прочие поступления", "in"), category(db, "Оплата от клиента", "in")
    foreign = came(db, bank_account(db, "tax", "Налог"), client=client)
    for tx, cat, left in ((came(db, echo, client=client, category=other), other, None),
                          (came(db, echo, client=client, category=paid), paid, paid.id)):
        by_hand(db, client, fin_transaction_id=uuid.UUID(tx))
        assert undo(boss, tx, state(db, tx)[1][0].id).status_code == 200
        row = db.get(FinTransaction, uuid.UUID(tx), populate_existing=True)
        assert (row.category_id, tx in {x["id"] for x in manager.get(URL).json()["items"]}) == (left, True)
    by_hand(db, client, fin_transaction_id=uuid.UUID(foreign))  # счет другой: здесь не показан и не отменяется
    assert boss.get(URL).json()["recent"] == []
    recalled = came(db, echo, client=client, deleted_at=now())
    by_hand(db, client, fin_transaction_id=uuid.UUID(recalled))
    for tx in (foreign, recalled):
        assert undo(boss, tx, state(db, tx)[1][0].id).json() == {"error": "receipt_not_linked"}


def test_undo_returns_the_receipt_and_only_the_owner_may(manager, boss, db, gw, echo):  # noqa: F811
    client, _ = make_client(db)
    tx = came(db, echo)
    assert bind(manager, tx, client).status_code == 200
    paid = state(db, tx)[1][0].id
    finance = staff_user(gw, db, "4004", "anna", sections=("finance", "receipts"))
    for who in (manager, finance):
        for r in (undo(who, tx, paid), who.get(f"{URL}/linked")):
            assert (r.status_code, r.json()) == (403, {"error": "super_admin_only"})
    recent = boss.get(URL).json()["recent"]
    assert recent == [{"id": tx, "payment_id": str(paid), "day": "2026-12-18", "amount_minor": PRICE,
                       "currency": "RUB", "client_name": client.name, "period_from": "2026-12-01",
                       "period_to": "2026-12-31"}]
    assert undo(boss, tx, paid).status_code == 200
    assert state(db, tx) == (None, [])
    voided = db.scalars(select(ClientPayment)).one()
    assert (voided.void_reason, voided.voided_by is None) == ("Отменена привязка поступления", False)
    assert [x["id"] for x in manager.get(URL).json()["items"]] == [tx] and boss.get(URL).json()["recent"] == []
    r = undo(boss, tx, paid)
    assert (r.status_code, r.json()) == (409, {"error": "receipt_not_linked"})
    assert bind(manager, tx, client).status_code == 200


def test_undo_from_an_old_tab_leaves_the_new_link(manager, boss, db, echo):  # noqa: F811
    first, _ = make_client(db, "Вент")
    second, _ = make_client(db, "Сад")
    tx = came(db, echo)
    bind(manager, tx, first)
    old = state(db, tx)[1][0].id
    assert undo(boss, tx, old).status_code == 200 and bind(manager, tx, second).status_code == 200
    r = undo(boss, tx, old)
    assert (r.status_code, r.json()) == (409, {"error": "receipt_not_linked"})
    owner, live = state(db, tx)
    assert (owner, [p.client_id for p in live]) == (second.id, [second.id])
    assert boss.post(f"{URL}/{tx}/undo", headers=H, json={}).status_code in (400, 422)  # какую привязку, не сказано


def test_linked_starts_with_the_last_link(manager, boss, db, echo):  # noqa: F811
    """Приход старый, а привязали его последним: он сверху, даже если запись об оплате внесли раньше всех."""
    client, _ = make_client(db, "Вент")
    by_hand(db, client, paid_on=date(2026, 12, 1), start=date(2026, 12, 1), end=date(2026, 12, 31))
    late = came(db, echo, day=(12, 1))
    many = [came(db, echo, 100 + i, (12, 18)) for i in range(receipt_routes.RECENT)]
    other, _ = make_client(db, "Сад")
    for i, tx in enumerate(many):
        assert bind(manager, tx, other, f"2027-01-{i + 1:02}", f"2027-01-{i + 1:02}").status_code == 200
    assert "recent_more" not in manager.get(URL).json() and boss.get(URL).json()["recent_more"] is False
    assert bind(manager, late, client).status_code == 200
    body = boss.get(URL).json()
    assert [x["id"] for x in body["recent"]] == [late, *reversed(many[1:])] and body["recent_more"] is True
    full = boss.get(f"{URL}/linked?limit=100").json()
    assert [x["id"] for x in full["items"]] == [late, *reversed(many)] and full["more"] is False


def test_link_goes_to_the_named_payment_or_nowhere(manager, db, echo):
    """«Это та же оплата»: запись успели аннулировать, новой вместо нее не появляется."""
    client, _ = make_client(db)
    by_hand(db, client)
    tx = came(db, echo, day=(12, 4))
    r = bind(manager, tx, client, "2027-01-01", "2027-01-31")
    named = r.json()["overlaps"][0]
    assert (r.json()["error"], named["same_money"]) == ("same_money_entered", True)
    dates = {"start": named["period_from"], "end": named["period_to"], "payment_id": named["payment_id"]}
    wrong = bind(manager, tx, client, "2027-01-01", "2027-01-31", payment_id=named["payment_id"])  # дата другая
    assert (wrong.status_code, wrong.json()) == (409, {"error": "payment_changed"})
    db.query(ClientPayment).update({"voided_at": now(), "void_reason": "ошибка"})
    db.commit()
    r = bind(manager, tx, client, **dates)
    assert (r.status_code, r.json(), state(db, tx)) == (409, {"error": "payment_changed"}, (None, []))
    db.query(ClientPayment).update({"voided_at": None, "void_reason": None})
    db.commit()
    assert bind(manager, tx, client, **dates).status_code == 200
    assert [str(p.id) for p in state(db, tx)[1]] == [named["payment_id"]] and db.query(ClientPayment).count() == 1


def test_named_payment_is_linked_not_its_twin(manager, db, echo):
    """Один месяц оплатили двумя равными частями и обе внесли руками: связываем с той, которую выбрали."""
    client, _ = make_client(db)
    pair = [by_hand(db, client), by_hand(db, client)]
    for hand in sorted(pair, key=lambda p: p.id, reverse=True):
        tx = came(db, echo, day=(12, 4))
        assert bind(manager, tx, client, payment_id=str(hand.id)).status_code == 200
        assert [p.id for p in state(db, tx)[1]] == [hand.id]


def test_old_login_must_be_confirmed(manager, db, echo, monkeypatch):
    client, _ = make_client(db)
    tx = came(db, echo)
    monkeypatch.setattr(receipt_routes, "fresh_until", lambda session: None)
    r = bind(manager, tx, client)
    assert (r.status_code, r.json(), state(db, tx)) == (403, {"error": "reauth_required"}, (None, []))


def test_two_managers_at_once(manager, db, gw, echo):
    """Один платеж разом привязали двум клиентам: побеждает один, второй получает отказ."""
    clients = [make_client(db, f"Клиент {i}")[0] for i in range(2)]
    other = staff_user(gw, db, "4004", "anna", sections=("receipts",))
    tx = came(db, echo)
    codes = []
    threads = [threading.Thread(target=lambda w=w, c=c: codes.append(bind(w, tx, c).status_code))
               for w, c in zip((manager, other), clients, strict=True)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(20)
    assert sorted(codes) == [200, 409]
    owner, live = state(db, tx)
    assert [p.client_id for p in live] == [owner] and db.query(ClientPayment).count() == 1
    assert db.query(Client).count() >= 2
