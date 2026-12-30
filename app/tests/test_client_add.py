"""Одна форма нового клиента (Issue #1671): все одной транзакцией, права частей, отказ ничего не оставляет."""
import threading
import uuid
from datetime import timedelta

import pytest
from helpers import ORIGIN
from sqlalchemy import func, select, text
from sqlalchemy.exc import IntegrityError
from test_admin_ai_keys import staff_user
from test_audit_leads import make_lead
from test_client_invites import boss, box, email_login  # noqa: F401
from test_finance_commerce import PRICE
from test_finance_receipts import bank_account, came, feed
from test_person_locks import act, meet
from test_project_handoff import project, uid

from echo_api import access, audit_service, projects, sales
from echo_api import service_package as sp
from echo_api.finance.models import ClientPayment, FinTransaction
from echo_api.models import (
    AccessGrant,
    AppUser,
    AuditLog,
    AuditReport,
    Client,
    Membership,
    PlatformAuditLog,
    ServicePackage,
    ServicePlan,
    Site,
    now,
)
from echo_api.sales import SalesEvent

URL = "/api/admin/client-add"
H = {"Origin": ORIGIN}
ALL = ("clients", "service_packages", "receipts", "leads")
MAIL = "shop@mail.ru"


@pytest.fixture(autouse=True)
def clean(db, monkeypatch):
    monkeypatch.setenv("ECHO_SALES_WORKSPACE", "on")
    yield
    db.rollback()
    db.execute(text("TRUNCATE finance.client_payment, finance.fin_transaction, finance.fin_import, "
                    "finance.fin_category, finance.fin_account CASCADE"))
    db.execute(text("DELETE FROM bank_feed"))
    db.commit()


@pytest.fixture
def hire(boss, gw, db, monkeypatch):  # noqa: F811
    def add(login, sections=ALL):
        monkeypatch.setenv("ECHO_SIGNUP", "open")
        c = staff_user(gw, db, "77" + str(len(login)) + str(ord(login[0])), login, sections=sections)
        monkeypatch.setenv("ECHO_SIGNUP", "allowlist")
        return c
    return add


@pytest.fixture
def olga(hire):
    return hire("olga")


@pytest.fixture
def plan(db):
    row = ServicePlan(title="Старт", articles_per_month=10, term_months=3, price_minor=PRICE)
    db.add(row)
    db.commit()
    return row


@pytest.fixture
def money(db, boss):  # noqa: F811
    feed(db, "echo", "tax", only=["echo"])
    return bank_account(db)


def add(who, db, lead="olga", **over):
    site = "https://www.New.example/about"
    return who.post(URL, headers=H, json={"site": site, "lead_id": str(uid(db, lead)), **over})


def deal(db, **kw):
    return make_lead(db, "new.example", "phone", "+79990000000", status="in_work", **kw)


def sale_part(who, rid):
    s = who.get(URL, params={"sale": str(rid)}).json()["sale"]
    return {"id": s["id"], "expected_lead_at": s["lead_at"], "revision": s["revision"]}


def footprint(db):
    db.expire_all()
    return tuple(db.scalar(select(func.count()).select_from(m)) for m in (
        Client, Site, Membership, ServicePackage, ClientPayment, AccessGrant, SalesEvent, PlatformAuditLog))


def test_only_site_and_lead_are_needed(olga, db):
    r = add(olga, db)
    assert r.status_code == 201, r.text
    body = r.json()
    assert (body["name"], body["login"], body["mail_status"]) == ("new.example", None, None)
    client = db.get(Client, uuid.UUID(body["id"]))
    assert (client.slug, client.referred_by, client.contact_email) == ("new", None, None)
    assert db.scalar(select(Site.url).where(Site.client_id == client.id)) == "https://www.new.example"
    assert db.scalar(select(Membership.user_id).where(Membership.client_id == client.id)) == uid(db, "olga")
    made = db.scalar(select(AuditLog).where(AuditLog.client_id == client.id, AuditLog.action == "project.create"))
    assert (made.actor_role, made.actor_user_id) == ("admin", uid(db, "olga"))
    card = olga.get(f"/api/admin/clients/{client.id}/overview").json()
    assert card["referred_by"] is None and card["owner"]["is_staff"] is True


@pytest.mark.parametrize("host", ["ab--cd.ru", "xn--a.ru", "окна.рф"])
def test_client_without_a_company_is_named_by_the_site(olga, box, db, host):  # noqa: F811
    """Клиент и письмо названы буквами. Имя, которое в буквы не переводится, остается как есть: раньше форма отвечала
    ошибкой сервера."""
    r = add(olga, db, site=f"https://{host}", contact_email=MAIL, invite=True)
    assert (r.status_code, r.json().get("name"), r.json().get("mail_status")) == (201, host, "accepted"), r.text
    assert [to for to, *_ in box.sent] == [MAIL] and host in str(box.sent)


def test_everything_from_a_sale_and_a_payment(olga, hire, box, db, plan, money):  # noqa: F811
    hire("petr", sections=("clients",))
    rid, tx = deal(db), came(db, money, PRICE * 3)
    form = olga.get(URL, params={"sale": str(rid)}).json()
    assert form["sale"]["host"] == "new.example" and "9990000000" not in str(form)
    assert [p["id"] for p in form["plans"]] == [str(plan.id)] and [x["id"] for x in form["receipts"]] == [tx]
    r = add(olga, db, "petr", company=" Новая  Компания ", referred_by=str(uid(db, "olga")), contact_name="Анна",
            contact_email=" Shop@Mail.ru", contact_phone="+7 900 000-00-00", invite=True,
            plan={"plan_id": str(plan.id), "price_minor": PRICE + 100}, receipt={"id": tx, "months": 3},
            sale=sale_part(olga, rid))
    assert r.status_code == 201, r.text
    body = r.json()
    assert (body["name"], body["login"], body["mail_status"]) == ("Новая Компания", "invited", "accepted")
    assert [to for to, *_ in box.sent] == [MAIL]
    db.expire_all()
    client = db.get(Client, uuid.UUID(body["id"]))
    assert (client.contact_name, client.contact_email, client.contact_phone) == ("Анна", MAIL, "+7 900 000-00-00")
    assert (client.referred_by, db.scalar(select(Membership.user_id).where(Membership.client_id == client.id))) == (
        uid(db, "olga"), uid(db, "petr"))
    pkg = db.scalars(select(ServicePackage).where(ServicePackage.client_id == client.id)).one()
    assert (pkg.kind, pkg.price_minor, pkg.term_months, pkg.awaits_first_article) == ("paid", PRICE + 100, 3, True)
    paid = db.scalars(select(ClientPayment)).one()
    today = sp.today()
    assert (paid.client_id, str(paid.fin_transaction_id), paid.amount_minor, paid.period_from, paid.period_to) == (
        client.id, tx, PRICE * 3, today, sp.add_months(today, 3) - timedelta(days=1))
    assert db.get(FinTransaction, uuid.UUID(tx)).client_id == client.id
    assert (sales.linked_project_id(db, rid), db.get(AuditReport, rid).lead_status) == (client.id, "done")
    assert olga.get(f"/api/admin/clients/{client.id}/overview").json()["referred_by"]["id"] == str(uid(db, "olga"))
    log = str(db.execute(select(PlatformAuditLog.object_id, PlatformAuditLog.detail)).all())
    assert MAIL not in log and "900 000" not in log and "Анна" not in log
    # клиент входит в этот же кабинет
    shop, entered = email_login(box, MAIL)
    assert entered.status_code == 200 and shop.get("/api/me").json()["client"]["id"] == str(client.id)


@pytest.mark.parametrize("access", ["observe", "enforce"])  # в строгом режиме людей блокируют раньше общего отказа
@pytest.mark.parametrize("over, code, status", [
    ({"site": "10.0.0.1"}, "bad_url", 422),
    ({"site": "vk.com"}, "social_url", 422),
    ({"company": "Имя\u200b"}, "bad_name", 422),
    ({"contact_phone": "позвонить"}, "bad_phone", 422),
    ({"contact_email": "не адрес"}, "bad_email", 422),
    ({"invite": True}, "invalid_email", 422),
    ({"invite": True, "contact_email": "не адрес"}, "bad_email", 422),
    ({"invite": True, "contact_email": "boss@example.com"}, "staff_account", 409),
    ({"lead_id": str(uuid.uuid4())}, "staff_unavailable", 409),
    ({"referred_by": str(uuid.uuid4())}, "referrer_unavailable", 409),
    ({"plan": {"plan_id": str(uuid.uuid4())}}, "plan_not_found", 404),
])
def test_refusal_changes_nothing(olga, db, money, plan, box, over, code, status, access, monkeypatch):  # noqa: F811
    monkeypatch.setenv("ECHO_PAID_ACCESS", access)
    db.get(AppUser, uid(db, "olga")).email = "boss@example.com"
    db.commit()
    rid, tx = deal(db), came(db, money)
    full = {"plan": {"plan_id": str(plan.id)}, "receipt": {"id": tx, "months": 1}, "sale": sale_part(olga, rid)}
    before = footprint(db)
    r = add(olga, db, **{**full, **over})
    assert (r.status_code, r.json()) == (status, {"error": code})
    assert footprint(db) == before and box.sent == []
    assert db.get(FinTransaction, uuid.UUID(tx)).client_id is None
    assert db.get(AuditReport, rid).lead_status == "in_work"


def test_last_step_refused_takes_back_payment_and_sale(olga, db, money, plan, box, monkeypatch):  # noqa: F811
    """Приглашение последнее. Регистрация закрыта, адрес новый: ни клиента, ни оплаты, ни связи с заявкой."""
    monkeypatch.setenv("ECHO_SIGNUP", "closed")
    rid, tx = deal(db), came(db, money)
    before = footprint(db)
    r = add(olga, db, plan={"plan_id": str(plan.id)}, receipt={"id": tx, "months": 1}, sale=sale_part(olga, rid),
            invite=True, contact_email=MAIL)
    assert (r.status_code, r.json()) == (403, {"error": "signup_closed"})
    assert footprint(db) == before and olga.get(URL).json()["signup_closed"] is True


def test_parts_follow_their_sections(hire, db, plan, money):
    masha = hire("masha", sections=("clients",))
    rid, tx = deal(db), came(db, money)
    form = masha.get(URL, params={"sale": str(rid)}).json()
    assert set(form) == {"me", "signup_closed", "staff", "sale"} and form["sale"] == {"error": "section_closed"}
    for part in ({"plan": {"plan_id": str(plan.id)}}, {"receipt": {"id": tx, "months": 1}},
                 {"sale": {"id": str(rid), "expected_lead_at": "x", "revision": None}}):
        assert add(masha, db, "masha", **part).json() == {"error": "section_closed"}
    # поступления без права на тариф не предлагаем: предоплату считают по тарифу
    kira = hire("kira", sections=("clients", "receipts"))
    assert "receipts" not in kira.get(URL).json()
    assert hire("lev", sections=("leads", "receipts")).get(URL).status_code == 403


def test_payment_needs_a_paid_plan(olga, db, plan, money):
    tx = came(db, money)
    for part in ({}, {"plan": {"plan_id": str(plan.id), "kind": "free"}},
                 {"plan": {"plan_id": str(plan.id), "kind": "trial", "trial_days": 14}}):
        assert add(olga, db, receipt={"id": tx, "months": 1}, **part).json() == {"error": "receipt_needs_paid_plan"}


def test_trial_lasts_the_given_days(olga, db, plan):
    assert add(olga, db, plan={"plan_id": str(plan.id), "kind": "trial"}).json() == {"error": "trial_needs_days"}
    assert add(olga, db, plan={"plan_id": str(plan.id), "kind": "trial", "trial_days": 14}).status_code == 201
    pkg = db.scalars(select(ServicePackage)).one()
    assert (pkg.kind, pkg.price_minor, sp.last_day(pkg)) == ("trial", None, sp.today() + timedelta(days=13))


def test_same_site_leads_to_the_card(olga, hire, db):
    hire("petr")
    cid = project(db, uid(db, "petr"), "https://new.example")
    before = footprint(db)
    r = add(olga, db)
    assert (r.status_code, r.json()) == (409, {"error": "client_exists", "client_id": str(cid)})
    assert footprint(db) == before


def test_hidden_project_is_not_revealed(olga, boss, db):  # noqa: F811
    """Скрытый сайт суперадмина: сотрудник заводит свою карточку и о скрытой не узнает."""
    top = db.scalar(select(AppUser.id).where(AppUser.platform_role == "super_admin"))
    cid = project(db, top, "https://new.example")
    db.get(Client, cid).hidden = True
    db.commit()
    assert add(olga, db).status_code == 201
    r = boss.post(URL, headers=H, json={"site": "new.example", "lead_id": str(top)})
    assert r.json()["error"] == "client_exists"


def test_same_site_is_named_before_the_form_is_sent(olga, boss, hire, db):  # noqa: F811
    """Подсказка видит то же, что отправка: но не скрытое и не удаленное. Без раздела «Клиенты» закрыта."""
    def ask(who, site="https://www.new.example/shop"):
        r = who.get(URL + "/exists", params={"site": site})
        assert r.status_code == 200
        return r.json()["client_id"]
    assert ask(olga) is None and ask(olga, "не адрес") is None
    cid = project(db, uid(db, "olga"), "https://new.example")
    assert ask(olga) == str(cid)
    db.get(Client, cid).hidden = True
    db.commit()
    assert ask(olga) is None and ask(boss) == str(cid)
    db.get(Client, cid).status = "deleted"
    db.commit()
    assert ask(boss) is None
    assert hire("petr", sections=("receipts",)).get(URL + "/exists", params={"site": "new.example"}).status_code == 403


def test_owner_of_a_hidden_project_cannot_lead_the_same_site_twice(olga, boss, db):  # noqa: F811
    """Известный предел решения: второй такой же сайт этому ведущему не завести, карточка и ее номер не названы."""
    top = db.scalar(select(AppUser.id).where(AppUser.platform_role == "super_admin"))
    db.get(Client, project(db, top, "https://new.example")).hidden = True
    db.commit()
    before = footprint(db)
    r = olga.post(URL, headers=H, json={"site": "new.example", "lead_id": str(top)})
    assert (r.status_code, r.json()) == (409, {"error": "project_exists"}) and footprint(db) == before


def test_hidden_projects_take_a_place_of_the_lead(olga, boss, db, monkeypatch):  # noqa: F811
    top = db.scalar(select(AppUser.id).where(AppUser.platform_role == "super_admin"))
    db.get(Client, project(db, top, "https://hidden.example")).hidden = True
    db.commit()
    owned = db.scalar(select(func.count()).select_from(Membership).where(Membership.user_id == top))
    monkeypatch.setattr(projects, "MAX_OWNED", owned)
    r = olga.post(URL, headers=H, json={"site": "new.example", "lead_id": str(top)})
    assert (r.status_code, r.json()) == (409, {"error": "project_limit"})


def test_staff_to_choose_are_those_with_clients(olga, hire, db):
    hire("petr", sections=("finance_view",))
    gone = hire("gone")
    assert gone.get(URL).status_code == 200
    db.get(AppUser, uid(db, "gone")).disabled_at = now()
    db.commit()
    names = {x["id"] for x in olga.get(URL).json()["staff"]}
    assert str(uid(db, "olga")) in names and not names & {str(uid(db, "petr")), str(uid(db, "gone"))}
    for lead in ("petr", "gone"):
        assert add(olga, db, lead).json() == {"error": "staff_unavailable"}


def test_taken_payment_and_changed_sale(olga, db, plan, money):
    rid, tx = deal(db), came(db, money)
    part = sale_part(olga, rid)
    assert add(olga, db, sale={**part, "expected_lead_at": "2020-01-01T00:00:00+00:00"}).json() == {
        "error": "lead_changed"}
    assert add(olga, db, sale=part).status_code == 201
    assert olga.get(URL, params={"sale": str(rid)}).json()["sale"] == {"error": "already_linked"}
    pay = {"plan": {"plan_id": str(plan.id)}, "receipt": {"id": tx, "months": 1}}
    assert add(olga, db, site="one.example", **pay).status_code == 201
    before = footprint(db)
    assert add(olga, db, site="two.example", **pay).json() == {"error": "receipt_not_open"}
    assert footprint(db) == before


def test_same_money_on_another_site_of_the_lead_asks(olga, db, plan, money):
    a, b = came(db, money), came(db, money)
    base = {"plan": {"plan_id": str(plan.id)}}
    assert add(olga, db, site="one.example", receipt={"id": a, "months": 1}, **base).status_code == 201
    again = {"id": b, "months": 1}
    assert add(olga, db, site="two.example", receipt=again, **base).json() == {"error": "similar_project_payment"}
    again["confirm_other_project"] = True
    assert add(olga, db, site="two.example", receipt=again, **base).status_code == 201


def test_existing_account_gets_the_site_at_once(olga, box, db):  # noqa: F811
    assert add(olga, db, invite=True, contact_email=MAIL).status_code == 201
    email_login(box, MAIL)
    box.sent.clear()
    r = add(olga, db, site="second.example", invite=True, contact_email=MAIL)
    assert (r.status_code, r.json()["login"], r.json()["mail_status"], box.sent) == (201, "opened", None, [])


def test_money_needs_fresh_login(olga, db, plan, monkeypatch):
    monkeypatch.setattr("echo_api.finance.client_add_routes.fresh_until", lambda s: None)
    assert add(olga, db, plan={"plan_id": str(plan.id)}).json() == {"error": "reauth_required"}
    assert add(olga, db).status_code == 201


def test_unpaid_site_needs_payment_when_enforced(olga, db, plan, money, monkeypatch):
    monkeypatch.setenv("ECHO_PAID_ACCESS", "enforce")
    tx = came(db, money)
    assert add(olga, db).json() == {"error": "paid_project_required"}
    assert add(olga, db, plan={"plan_id": str(plan.id)}, receipt={"id": tx, "months": 1}).status_code == 201


def test_two_staff_add_one_site_at_once(olga, hire, db):
    petr = hire("petr")
    ids = {"olga": uid(db, "olga"), "petr": uid(db, "petr")}
    db.rollback()
    out, gate = [], threading.Barrier(2)

    def go(c, name):
        gate.wait()
        out.append(c.post(URL, headers=H, json={"site": "new.example", "lead_id": str(ids[name])}).status_code)

    threads = [threading.Thread(target=go, args=x) for x in ((olga, "olga"), (petr, "petr"))]
    for t in threads:
        t.start()
    for t in threads:
        t.join(30)
    assert sorted(out) == [201, 409]
    assert db.scalar(select(func.count()).select_from(Site).where(Site.url == "https://new.example")) == 1


def test_referrer_is_changed_in_the_card(olga, hire, db):
    hire("petr")
    cid = add(olga, db).json()["id"]

    def put(**body):
        return olga.put(f"/api/admin/clients/{cid}/contacts", headers=H, json=body)

    r = put(referred_by=str(uid(db, "petr")))
    assert r.status_code == 200 and r.json()["changed"] and r.json()["referred_by"]["id"] == str(uid(db, "petr"))
    assert put(name="Анна").json()["referred_by"]["id"] == str(uid(db, "petr"))  # не передали: не меняется
    assert put(referred_by=str(uuid.uuid4())).json() == {"error": "referrer_unavailable"}
    access.set_sections(db, db.get(AppUser, uid(db, "petr")), [], None)
    db.commit()
    assert put(referred_by=str(uid(db, "petr")), phone="+7 900 000 00 00").status_code == 200  # прежнее имя не мешает
    assert put(referred_by=None).json()["referred_by"] is None


def test_form_offers_only_what_can_be_chosen(hire, db, plan, money):
    db.add(ServicePlan(title="Архивный", articles_per_month=1, term_months=1, price_minor=PRICE, active=False))
    db.commit()
    came(db, money)
    nina = hire("nina", sections=("clients", "service_packages"))
    form = nina.get(URL).json()
    assert [p["id"] for p in form["plans"]] == [str(plan.id)] and "receipts" not in form


def test_price_comes_from_the_plan_and_the_chosen_payment_is_taken(olga, db, plan, money):
    other, tx = came(db, money, PRICE), came(db, money, PRICE * 2)
    r = add(olga, db, plan={"plan_id": str(plan.id)}, receipt={"id": tx, "months": 2}, referred_by=str(uid(db, "olga")))
    assert r.status_code == 201, r.text
    assert db.scalars(select(ServicePackage)).one().price_minor == PRICE
    assert str(db.scalars(select(ClientPayment)).one().fin_transaction_id) == tx
    assert db.get(FinTransaction, uuid.UUID(other)).client_id is None
    log = db.scalar(select(PlatformAuditLog.detail).where(PlatformAuditLog.action == "client.add"))
    assert log["referred_by"] == log["lead_id"] == str(uid(db, "olga")) and log["receipt"] and not log["sale"]


@pytest.mark.parametrize("state, status", [("cancelled", 201), ("pending", 409)])
def test_card_left_after_a_cancelled_move_does_not_hold_the_site(olga, hire, db, monkeypatch, state, status):
    hire("petr")
    cid = project(db, uid(db, "petr"), "https://new.example")
    monkeypatch.setattr("echo_api.domain_moves.unissued_ids", lambda _db: {cid: state})
    assert add(olga, db).status_code == status


def test_deleted_client_does_not_hold_the_site(olga, hire, db):
    hire("petr")
    db.get(Client, project(db, uid(db, "petr"), "https://new.example")).status = "deleted"
    db.commit()
    assert add(olga, db).status_code == 201


def test_work_starts_only_without_the_strict_mode(olga, db, plan, money, monkeypatch):
    seen = []
    monkeypatch.setattr("echo_api.site_plan_service.after_save", lambda _db, cid, *_: seen.append(str(cid)))
    first = add(olga, db).json()["id"]
    assert seen == [first]
    monkeypatch.setenv("ECHO_PAID_ACCESS", "enforce")
    r = add(olga, db, site="two.example", plan={"plan_id": str(plan.id)},
            receipt={"id": came(db, money), "months": 1})
    assert r.status_code == 201 and seen == [first]


def test_sale_of_a_person_who_came_alone_is_not_offered(olga, db):
    rid = deal(db)
    db.get(AuditReport, rid).client_id = project(db, uid(db, "olga"), "https://other.example")
    db.commit()
    assert olga.get(URL, params={"sale": str(rid)}).json()["sale"] == {"error": "already_client"}


def test_invited_person_takes_the_report_meanwhile(olga, box, db):  # noqa: F811
    """Форма держит заявку и зовет человека, а он забирает этот отчет: раньше база отменяла одного из двоих."""
    assert add(olga, db, invite=True, contact_email=MAIL).status_code == 201
    shop, _ = email_login(box, MAIL)
    own = uuid.UUID(shop.post("/api/projects", headers=H, json={"name": "Свой", "site": "own.example"}).json()["id"])
    rid, person = deal(db), db.scalar(select(AppUser.id).where(AppUser.email == MAIL))
    db.rollback()
    body = {"site": "second.example", "lead_id": str(uid(db, "olga")), "invite": True, "contact_email": MAIL,
            "sale": sale_part(olga, rid)}

    def claim(s):  # порядок строк audit_service.claim
        audit_service.person_first(s, person)
        row = s.scalar(select(AuditReport).where(AuditReport.id == rid).with_for_update())
        s.scalar(select(Client.id).where(Client.id == own).with_for_update())
        return row.lead_status

    form, seen = meet(db, lambda: olga.post(URL, headers=H, json=body), r"^INSERT INTO sales_event", act(db, claim))
    assert (form.status_code, form.json().get("login"), seen) == (201, "opened", "done"), form.text


def test_address_of_a_colleague_who_works_with_the_sale(olga, hire, db):
    """Почта сотрудника: отказ. Он в эту секунду закрывает ту же заявку, и его работа не обрывается."""
    petr = hire("petr")
    db.get(AppUser, uid(db, "petr")).email = "petr@example.com"
    db.commit()
    rid = deal(db)
    part = sale_part(olga, rid)
    body = {"site": "new.example", "lead_id": str(uid(db, "olga")), "invite": True, "contact_email": "petr@example.com",
            "sale": part}
    done, form = meet(db, lambda: petr.post(f"/api/admin/audit-leads/{rid}/status", headers=H, json={
        "status": "done", "expected_lead_at": part["expected_lead_at"]}),
        r"^(INSERT INTO (platform_audit_log|sales_event)|UPDATE audit_report)",
        lambda: olga.post(URL, headers=H, json=body))
    assert (done.status_code, form.status_code, form.json()) == (200, 409, {"error": "stale_sale"}), done.text


@pytest.mark.parametrize("who", ["form", "login"])
def test_two_accounts_of_the_invited_person(olga, db, who):
    """Вход по почте и через Яндекс: два аккаунта одного человека. Все берут их по номерам, а не по дате: занят
    первый, значит, второй еще свободен, и двое не держат по одному."""
    low, high = sorted((uuid.uuid4(), uuid.uuid4()))
    mail = "ivan.shop@yandex.ru"
    old = {"display_name": "Иван", "platform_role": "client"}
    db.add(AppUser(id=low, email=mail, created_at=now(), **old))
    db.add(AppUser(id=high, yandex_uid="9009", yandex_login="ivan-shop", created_at=now() - timedelta(days=9), **old))
    db.commit()
    cid = add(olga, db, site="other.example").json()["id"]
    form = {"site": "new.example", "lead_id": str(uid(db, "olga")), "invite": True, "contact_email": mail}
    url, body = (URL, form) if who == "form" else (f"/api/admin/clients/{cid}/login", {"email": mail})

    def hold(s):
        s.scalar(select(AppUser.id).where(AppUser.id == low).with_for_update())
        s.execute(text("SELECT 1 /* держим */"))
        return s.scalar(select(AppUser.id).where(AppUser.id == high).with_for_update(skip_locked=True))

    free, r = meet(db, act(db, hold), "держим", lambda: olga.post(url, headers=H, json=body))
    assert free == high and r.status_code in (200, 201), r.text
    seats = db.scalars(select(Membership.user_id).where(Membership.role == "member")).all()
    assert seats == [low]  # место получает аккаунт с этим самым адресом
    # адрес записан иначе, чем у обоих: место получает тот, что заведен раньше
    third = {**form, "site": "third.example", "contact_email": "ivan-shop@yandex.ru"}
    cid = uuid.UUID(olga.post(URL, headers=H, json=third).json()["id"])
    assert db.scalar(select(Membership.user_id).where(Membership.client_id == cid, Membership.role == "member")) == high


def test_payment_is_linked_elsewhere_meanwhile(olga, db, plan, money):
    """Тот же платеж в эту секунду отдают другому клиенту: форма ждет и отказывает целиком."""
    tx = came(db, money)
    other = project(db, uid(db, "olga"), "https://other.example")
    before = footprint(db)
    pay = {"site": "new.example", "lead_id": str(uid(db, "olga")), "plan": {"plan_id": str(plan.id)},
           "receipt": {"id": tx, "months": 1}}

    def give(s):
        s.get(FinTransaction, uuid.UUID(tx), with_for_update=True).client_id = other
        s.flush()
        return s.scalar(text("SELECT 1 /* отдали */"))

    _, form = meet(db, act(db, give), r"отдали", lambda: olga.post(URL, headers=H, json=pay))
    assert (form.status_code, form.json()) == (409, {"error": "receipt_not_open"})
    assert footprint(db) == before


def test_people_are_locked_before_payments_when_enforced(olga, db, plan, money, monkeypatch):
    """Строгий режим читает оплаты под замком. Люди раньше них, как во всех действиях с клиентами."""
    monkeypatch.setenv("ECHO_PAID_ACCESS", "enforce")
    seen = []
    from echo_api.finance import client_add_routes as routes
    lock, paid = routes._lock_people, routes.paid_access
    monkeypatch.setattr(routes, "_lock_people", lambda *a: seen.append("люди") or lock(*a))
    monkeypatch.setattr(routes, "paid_access", lambda *a: seen.append("оплата") or paid(*a))
    project(db, uid(db, "olga"), "https://other.example")
    assert add(olga, db).json() == {"error": "paid_project_required"}
    assert seen[0] == "люди" and "оплата" in seen


def test_member_of_a_paid_project_is_not_its_owner(olga, hire, db, monkeypatch):
    hire("petr")
    cid = project(db, uid(db, "petr"), "https://paid.example")
    db.add(Membership(user_id=uid(db, "olga"), client_id=cid, role="member"))
    db.commit()
    monkeypatch.setenv("ECHO_PAID_ACCESS", "enforce")
    monkeypatch.setattr("echo_api.finance.client_add_routes.paid_access", lambda _db, c: c == cid)
    assert add(olga, db).json() == {"error": "paid_project_required"}


def test_categories_are_locked_before_the_payment(olga, db, plan, money, monkeypatch):
    """Тот же порядок, что у «Поступлений»: иначе разметка по правилам и форма ждали бы друг друга."""
    from echo_api.finance import client_add_routes as routes
    seen, take = [], routes.receipts.take
    monkeypatch.setattr(routes.categories, "lock", lambda _db: seen.append("статьи"))
    monkeypatch.setattr(routes.receipts, "take", lambda *a: seen.append("платеж") or take(*a))
    pay = {"plan": {"plan_id": str(plan.id)}, "receipt": {"id": came(db, money), "months": 1}}
    assert add(olga, db, **pay).status_code == 201 and seen == ["статьи", "платеж"]


def test_changed_at_the_same_time_is_a_refusal(olga, db, monkeypatch):
    def fail(*_a, **_k):
        raise IntegrityError("INSERT", {}, Exception("client_slug_key"))
    before = footprint(db)
    monkeypatch.setattr("echo_api.finance.client_add_routes._add", fail)
    r = add(olga, db)
    assert (r.status_code, r.json()) == (409, {"error": "try_again"}) and footprint(db) == before


def test_sale_history_ends_with_the_client(olga, db):
    rid = deal(db)
    assert add(olga, db, sale=sale_part(olga, rid)).status_code == 201
    kinds = db.scalars(select(SalesEvent.kind).where(SalesEvent.report_id == rid).order_by(SalesEvent.id)).all()
    assert kinds[-2:] == ["link", "finish"]


@pytest.mark.parametrize("change", [{"price_minor": PRICE * 2}, {"price_minor": None}, {"articles_per_month": 2},
                                    {"term_months": 1}])
def test_tariff_changed_while_the_form_was_open(olga, db, plan, money, change):
    """Финальная проверка Codex 27.12: в форме стояла прежняя цена, а записались новые условия с прежней оплатой."""
    tx = came(db, money)
    seen = {"articles_per_month": 10, "term_months": 3, "price_minor": PRICE}
    for key, value in change.items():
        setattr(plan, key, value)
    db.commit()
    before = footprint(db)
    body = {"plan": {"plan_id": str(plan.id), "seen": seen}, "receipt": {"id": tx, "months": 1}}
    r = add(olga, db, **body)
    assert (r.status_code, r.json()) == (409, {"error": "plan_changed"})
    assert footprint(db) == before and db.get(FinTransaction, uuid.UUID(tx)).client_id is None
    body["plan"]["seen"] = seen | change
    assert add(olga, db, **body).status_code == 201
    pkg = db.scalars(select(ServicePackage)).one()
    assert {k: getattr(pkg, k) for k in seen} == seen | change
