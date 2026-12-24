"""Оплата, приглашение и действующий срок одного сайта внутри компании. Письма остаются в тестовом ящике."""
from datetime import date, timedelta
from uuid import UUID

import pytest
from helpers import ORIGIN
from notify_support import make_client
from test_articles_api import actions, add_article, decide
from test_client_invites import boss, box, email_login, invite, plan  # noqa: F401
from test_client_payments import add
from test_finance_org import URL, change, create
from test_projects import me, new
from test_service_package import plan_of, publish

from echo_api import service_package as sp
from echo_api import work_access
from echo_api.finance import commerce, payments
from echo_api.models import Client

pytestmark = pytest.mark.usefixtures("dated_tariffs")

H = {"Origin": ORIGIN}
TODAY = date(2026, 12, 11)
PRICE = 125_000
DAY = timedelta(days=1)


@pytest.fixture
def calendar(monkeypatch):
    """Дату меняем сразу для договора и платежа. Срок входа и проверки сотрудника не перематываем."""
    monkeypatch.setenv("ECHO_PAID_ACCESS", "enforce")

    def set_day(day):
        monkeypatch.setattr(sp, "today", lambda: day)
        monkeypatch.setattr(payments, "today", lambda: day)

    set_day(TODAY)
    return set_day


def register(db, admin, mailbox, start):
    tariff = plan(db)
    prepared = admin.post("/api/admin/client-invites/prepare", headers=H, json={
        "email": "shop@mail.ru", "company": "Маяк", "plan_id": str(tariff.id),
        "price_minor": PRICE, "months": 1, "start_on": start.isoformat()})
    assert prepared.status_code == 201, prepared.text
    pid = prepared.json()["id"]
    project = db.get(Client, UUID(pid))
    org = create(admin, "Маяк")
    assert change(admin, project, org).status_code == 200
    assert invite(admin, prepared_client_id=pid).json() == {"error": "payment_required"}
    assert not mailbox.sent
    receipt = pay(admin, project, start, sp.add_months(start, 1) - DAY)
    invitation = invite(admin, prepared_client_id=pid)
    assert invitation.status_code == 201, invitation.text
    customer, login = email_login(mailbox, "shop@mail.ru")
    assert login.status_code == 200 and login.json()["created"]
    assert me(customer)["client"]["id"] == pid
    return customer, project, org, receipt


def pay(admin, project, start, end, *, confirm_other_project=False):
    response = add(admin, project.id, amount_minor=PRICE, paid_on=payments.today().isoformat(),
                   period_from=start.isoformat(), period_to=end.isoformat(),
                   confirm_other_project=confirm_other_project)
    assert response.status_code == 200, response.text
    return response.json()["id"]


def void(admin, receipt):
    response = admin.post(f"/api/admin/finance/payments/{receipt}/void", json={"reason": "Ошибка ввода"}, headers=H)
    assert response.status_code == 200, response.text


def check_totals(db, admin, *, sites, active, covered, receipts):
    """Число сайтов, сумма договоров, фактические отметки и покрытие сверяются независимо."""
    summary, _ = commerce.build(db)
    business = summary["business"]
    assert (summary["paying"], summary["mrr_minor"]) == (active, active * PRICE)
    assert (business["marked_count"], business["marked_minor"]) == (receipts, receipts * PRICE if receipts else None)
    assert (business["covered_today"], business["paid_organizations"],
            business["covered_without_organization"]) == (covered, int(covered > 0), 0)
    [company] = admin.get(URL).json()["organizations"]
    assert (company["sites"], company["covered_today"]) == (sites, covered)
    assert company["mrr_minor"] == (active * PRICE if active else None)


def promotions(customer):
    return {p["id"]: p["promotion"] for p in me(customer)["projects"]}


def test_article_approval_from_open_tab_rechecks_access(boss, box, db, calendar, monkeypatch):  # noqa: F811
    customer, project, _, receipt = register(db, boss, box, TODAY)
    aid = add_article(db, project)
    url = f"/api/articles/{aid}"
    seen = customer.get(url).json()["content_sha256"]
    status = f"/api/admin/finance/clients/{project.id}/status"
    assert boss.post(status, headers=H, json={"status": "suspended"}).status_code == 200
    assert decide(customer, UUID(int=0), "approve", sha=seen).status_code == 404
    assert decide(customer, aid, "approve", sha="0" * 64).json() == {"error": "stale_version"}
    blocked = decide(customer, aid, "approve", sha=seen)
    assert (blocked.status_code, blocked.json()) == (409, {"error": "work_unavailable"})
    assert customer.get(url).json()["status"] == "in_review"
    assert "article_approved" not in actions(db, project)

    assert boss.post(status, headers=H, json={"status": "active"}).status_code == 200
    calendar(sp.last_day(sp.open_package(db, project.id)) + DAY)
    assert promotions(customer) == {str(project.id): "finishing"}
    from sqlalchemy import select
    from sqlalchemy.exc import OperationalError

    from echo_api.finance.models import ClientPayment
    from echo_api.publishing import content

    engine, project_id = db.get_bind(), project.id
    approve = content.approve_article
    checked = []

    def check_locks(*args, **kwargs):
        # После проверки допуска и до записи решения пауза и отмена оплаты должны ждать.
        with engine.connect() as other:
            for model, row_id in ((Client, project_id), (ClientPayment, UUID(receipt))):
                with pytest.raises(OperationalError) as exc:
                    other.execute(select(model.id).where(model.id == row_id).with_for_update(nowait=True))
                assert exc.value.orig.sqlstate == "55P03"
                other.rollback()
                checked.append(model)
        return approve(*args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(content, "approve_article", check_locks)
        assert decide(customer, aid, "approve", sha=seen).json()["status"] == "approved"
    assert checked == [Client, ClientPayment]
    void(boss, receipt)
    # Повтор без новой записи и отзыв согласования доступны после потери допуска.
    assert decide(customer, aid, "approve", sha=seen).json()["status"] == "approved"
    assert actions(db, project).count("article_approved") == 1
    revision = decide(customer, aid, "request_revision", "Уточнить пример", sha=seen)
    assert revision.json()["status"] == "revision_requested"
    assert decide(customer, aid, "approve", sha=seen).json() == {"error": "work_unavailable"}
    assert decide(customer, aid, "reject", "Выбрали другую тему", sha=seen).json()["status"] == "rejected"


def test_prepayment_opens_the_prepared_site_but_work_begins_on_the_start_date(boss, box, db, calendar):  # noqa: F811
    start = TODAY + 3 * DAY
    customer, first, _, _ = register(db, boss, box, start)
    check_totals(db, boss, sites=1, active=0, covered=0, receipts=1)
    assert promotions(customer) == {str(first.id): "scheduled"}
    assert not work_access.allows(db, first.id, "generate")
    attempt = customer.post("/api/projects", headers=H, json={"name": "Второй"})
    assert (attempt.status_code, attempt.json()) == (403, {"error": "paid_project_required"})
    assert customer.get(URL).status_code == 403

    calendar(start)
    check_totals(db, boss, sites=1, active=1, covered=1, receipts=1)
    assert promotions(customer) == {str(first.id): "enabled"}
    assert work_access.allows(db, first.id, "generate")
    assert work_access.paid_access(db, first.id)


def test_voided_prepayment_does_not_activate_at_start_or_remove_membership(boss, box, db, calendar):  # noqa: F811
    start = TODAY + DAY
    customer, project, _, receipt = register(db, boss, box, start)
    void(boss, receipt)
    check_totals(db, boss, sites=1, active=0, covered=0, receipts=0)
    assert not work_access.invitation_access(db, project.id)
    db.rollback()  # проверка держит клиента и оплаты до конца транзакции, ввод оплаты ниже ждал бы ее
    assert me(customer)["client"]["id"] == str(project.id)
    assert promotions(customer) == {str(project.id): "awaiting_payment"}
    # Оплата со второго дня не восстанавливает обещание старта.
    pay(boss, project, start + DAY, sp.add_months(start, 1) - DAY)
    assert promotions(customer) == {str(project.id): "awaiting_payment"}

    calendar(start)
    check_totals(db, boss, sites=1, active=1, covered=0, receipts=1)
    assert promotions(customer) == {str(project.id): "awaiting_payment"}
    assert not work_access.allows(db, project.id, "generate")
    pay(boss, project, start, start)
    check_totals(db, boss, sites=1, active=1, covered=1, receipts=2)
    assert promotions(customer) == {str(project.id): "enabled"}
    assert work_access.allows(db, project.id, "generate")


def test_two_sites_share_reporting_but_not_payments_or_admission(boss, box, db, calendar):  # noqa: F811
    customer, first, org, receipt = register(db, boss, box, TODAY)
    project = new(customer, name="Второй", site_url="second.example")
    second = db.get(Client, UUID(project["id"]))
    assert promotions(customer) == {str(first.id): "enabled", str(second.id): "setup"}
    check_totals(db, boss, sites=1, active=1, covered=1, receipts=1)
    assert change(boss, second, org).status_code == 200
    tariff = sp.open_package(db, first.id).plan_id
    package, _ = sp.assign(db, second.id, None, tariff, TODAY, months=1, price_minor=PRICE)
    db.commit()
    check_totals(db, boss, sites=2, active=2, covered=1, receipts=1)
    assert not work_access.allows(db, second.id, "import")
    assert promotions(customer)[str(second.id)] == "awaiting_payment"

    duplicate = add(boss, second.id, amount_minor=PRICE, paid_on=TODAY.isoformat(),
                    period_from=TODAY.isoformat(), period_to=sp.last_day(package).isoformat())
    assert duplicate.status_code == 409 and duplicate.json() == {"error": "similar_project_payment"}
    assert not work_access.allows(db, second.id, "import")
    other_receipt = pay(boss, second, TODAY, sp.last_day(package), confirm_other_project=True)
    check_totals(db, boss, sites=2, active=2, covered=2, receipts=2)
    assert all(work_access.allows(db, site.id, "import") for site in (first, second))
    void(boss, receipt)
    check_totals(db, boss, sites=2, active=2, covered=1, receipts=1)
    assert promotions(customer) == {str(first.id): "awaiting_payment", str(second.id): "enabled"}
    assert not work_access.allows(db, first.id, "import")
    assert work_access.allows(db, second.id, "import")
    void(boss, other_receipt)
    check_totals(db, boss, sites=2, active=2, covered=0, receipts=0)
    assert promotions(customer) == {str(first.id): "awaiting_payment", str(second.id): "awaiting_payment"}
    assert customer.post("/api/projects", headers=H, json={"name": "Третий"}).json() == {
        "error": "paid_project_required"}
    locked = customer.put("/api/site", json={"url": "another.example"}, headers={**H, "X-Echo-Project": project["id"]})
    assert (locked.status_code, locked.json()) == (409, {"error": "site_domain_locked"})


def test_payment_beyond_individual_end_only_allows_finishing_the_balance(boss, db, calendar):  # noqa: F811
    project, _ = make_client(db)
    tariff = plan_of(db, apm=1, term=3)
    start, end = TODAY.replace(day=1), TODAY
    package, _ = sp.assign(db, project.id, None, tariff.id, start, ends_on=end, price_minor=PRICE)
    db.commit()
    assert sp.last_day(package) == end
    assert change(boss, project, create(boss, "Сосна")).status_code == 200
    pay(boss, project, start, end.replace(day=31))
    check_totals(db, boss, sites=1, active=1, covered=1, receipts=1)
    fields = commerce.build(db, client_ids=[project.id])[1][project.id]
    assert (fields["paid_until"], fields["paid_beyond_term_until"]) == ("2026-12-11", "2026-12-31")
    assert work_access.allows(db, project.id, "probe")

    calendar(end + DAY)
    check_totals(db, boss, sites=1, active=0, covered=0, receipts=1)
    assert not work_access.invitation_access(db, project.id)
    assert not work_access.allows(db, project.id, "probe")
    assert work_access.project_state(db, project.id) == "finishing"
    assert work_access.allows(db, project.id, "publish")
    publish(db, project, end + DAY)  # запись тестовой публикации в базе, без отправки
    assert work_access.project_state(db, project.id) == "completed"
    assert not work_access.allows(db, project.id, "publish")
    check_totals(db, boss, sites=1, active=0, covered=0, receipts=1)


def test_invited_owner_keeps_history_and_finishes_after_pause(boss, box, db, calendar):  # noqa: F811
    start = TODAY + DAY
    customer, project, _, _ = register(db, boss, box, start)
    pid = str(project.id)
    assert promotions(customer) == {pid: "scheduled"}
    calendar(start)
    assert promotions(customer) == {pid: "enabled"}
    assert work_access.allows(db, project.id, "publish")
    package = sp.open_package(db, project.id)
    publish(db, project, start)  # Только тестовые записи, без обращений к площадкам.
    assert sp.remaining_of(db, package) == 3

    status = f"/api/admin/finance/clients/{pid}/status"
    assert boss.post(status, headers=H, json={"status": "suspended"}).status_code == 200
    db.expire_all()
    assert promotions(customer) == {pid: "paused"}
    assert not work_access.allows(db, project.id, "publish")
    after = sp.last_day(package) + DAY
    calendar(after)
    assert promotions(customer) == {pid: "paused"}
    assert not work_access.allows(db, project.id, "generate")

    assert boss.post(status, headers=H, json={"status": "active"}).status_code == 200
    db.expire_all()
    assert promotions(customer) == {pid: "finishing"}
    assert not work_access.allows(db, project.id, "probe")
    for remaining in (3, 2, 1):
        assert sp.after_term_slots(db, project.id, after) == remaining
        assert work_access.allows(db, project.id, "publish")
        publish(db, project, after)
    assert promotions(customer) == {pid: "completed"}
    assert sp.after_term_slots(db, project.id, after) == 0
    assert not work_access.allows(db, project.id, "publish")
