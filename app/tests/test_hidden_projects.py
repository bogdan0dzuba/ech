"""Проект, скрытый от остальных администраторов (Issue #1671): для них его нет ни в одном маршруте."""
import uuid
from datetime import date, timedelta

import pytest
from sqlalchemy import select, text
from sqlalchemy.orm import aliased
from starlette.requests import Request
from test_admin_ai_keys import NEEDS, staff_user
from test_audit_cabinet import report
from test_finance_view import add as operation
from test_finance_view import bank_account, category, feed
from test_projects_isolation import H, at, world  # noqa: F401
from test_service_package import plan_of

from echo_api import access, alerts, client_stall, hidden_projects, tg_format
from echo_api import service_package as sp
from echo_api.finance.models import ClientPayment, FinTransaction
from echo_api.models import (
    AccessGrant,
    AppUser,
    BriefExport,
    Client,
    DeletionRequest,
    Membership,
    PlatformAuditLog,
    Publication,
    now,
)

GHOST = str(uuid.UUID(int=0))


@pytest.fixture(autouse=True)
def clean(db):
    yield
    db.rollback()
    db.execute(text("TRUNCATE finance.client_payment, finance.fin_transaction, finance.fin_import, "
                    "finance.fin_category, finance.fin_account CASCADE"))
    db.execute(text("DELETE FROM bank_feed"))
    db.commit()


@pytest.fixture
def case(world, db, gw):  # noqa: F811
    """P3 чужого владельца скрыт, P2 виден. Строки обоих есть везде, где их читает админка."""
    db.execute(text("UPDATE app_user SET platform_role = 'super_admin' WHERE yandex_login = 'ivan'"))
    boss = db.scalar(select(AppUser).where(AppUser.yandex_login == "ivan"))
    account, income = bank_account(db), category(db, "Оплата от клиента", "in")
    feed(db, "echo", only=["echo"])
    plan = plan_of(db, apm=30, term=1, title="Рост")
    plan.price_minor = 100
    db.execute(text("DELETE FROM deletion_request"))  # с открытой заявкой кабинет закрыт команде и без отметки
    # заявки первыми: их запись откатывает все, что еще не сохранено
    leads = {name: report(db, f"mark-{name.lower()}.example", lead=True)[0] for name in ("P2", "P3")}
    for name in ("P2", "P3"):
        cid, mark = uuid.UUID(world.ids[name]), "MARK-" + name
        leads[name].client_id, leads[name].claimed_at = cid, now()
        client = db.get(Client, cid)
        client.test = name == "P3"
        client.name, client.contact_name = mark + " фирма", mark + " контакт"
        sp.assign(db, cid, boss, plan.id, date(2026, 12, 1), kind="paid", price_minor=100, months=1)
        today = now().date()
        operation(db, account, (today.month, today.day), "in", 700, category=income, client=client, purpose=mark,
                  counterparty_name=mark + " плательщик")
        tx = db.scalar(select(FinTransaction.id).where(FinTransaction.client_id == cid))
        db.add(ClientPayment(client_id=cid, amount_minor=700, paid_on=today, period_from=today, period_to=today))
        db.add(BriefExport(client_id=cid, client_ref=str(cid), sha="0" * 64, schema_version=1, fields=[],
                           recipient="ech-content", path=f"content/{mark.lower()}/brief-public.md"))
        access.audit(db, boss, "client.test", cid, test=True)
        access.audit(db, boss, "payment.link", tx, client_id=str(cid))
        db.add(PlatformAuditLog(actor_role="system", action=client_stall.SEEN, object_id=str(cid), detail={
            "step": "site", "text": mark, "who": "team"}))
        db.add(DeletionRequest(client_id=cid, client_ref=str(cid), requested_by=boss.id, status="declined"))
        db.add(AccessGrant(kind="client_invite", identity=f"email:{mark.lower()}@mail.example", company=mark,
                           invited_client_id=cid, created_by=boss.id, expires_at=now() + timedelta(days=5)))
        for pub in db.scalars(select(Publication).where(Publication.client_id == cid)):
            pub.status, pub.needs_human, pub.last_reason = "failed", True, mark
    db.commit()
    world.secret, world.shown = world.ids["P3"], world.ids["P2"]
    world.staff = staff_user(gw, db, "5005", "olga", sections=sorted(access.GRANTABLE))
    world.tx = str(db.scalar(select(FinTransaction.id).where(FinTransaction.client_id == uuid.UUID(world.secret))))
    return world


def hide(case, project=None, value=True):
    return case.web.post(f"/api/admin/clients/{project or case.secret}/hidden", json={"hidden": value}, headers=H)


def marks(case):
    return ("mark-p3", case.secret, case.secret.replace("-", ""))


def leaks(case, body: str) -> bool:
    return any(m in body.lower() for m in marks(case))


LISTS = sorted(path for path, method in NEEDS if method == "GET" and "{" not in path)


def test_no_list_of_the_admin_mentions_the_project(case, db, caplog):
    """Все списки админки разом. Проверка не пустая: суперадмин тот же проект в них видит."""
    before = {p for p in LISTS if leaks(case, case.staff.get(p).text)}
    assert hide(case).json() == {"hidden": True}
    assert {p for p in LISTS if leaks(case, case.staff.get(p).text)} == set()
    assert "не прочитан" not in caplog.text  # правило не должно ломать запросы: сводка строк гасит свои сбои
    owner = {p for p in LISTS if leaks(case, case.web.get(p).text)}
    assert before <= owner
    assert {"/api/admin/" + x for x in (
        "audit", "audit-leads", "clients", "client-invites", "deletion-requests", "publications/attention",
        "finance/clients", "finance/income", "finance/organizations", "finance/profitability", "finance/reconciliation",
        "finance/transactions", "finance/transactions.csv", "finance/view/account", "finance/view/profit")} <= before
    assert [p for p in before if "mark-p2" not in case.staff.get(p).text.lower()] == []
    assert hide(case, value=False).json() == {"hidden": False}
    assert {p for p in LISTS if leaks(case, case.staff.get(p).text)} == before


def test_filter_by_the_project_is_refused(case, db):
    url = "/api/admin/brief-exports"
    seen = case.staff.get(url, params={"client_ref": case.secret}).json()
    assert len(seen["items"]) == 1
    hide(case)
    for value in (case.secret, case.secret.upper(), case.secret.replace("-", "")):
        r = case.staff.get(url, params={"client_ref": value})
        assert (r.status_code, r.json()) == (404, {"error": "not_found"})
    assert len(case.web.get(url, params={"client_ref": case.secret}).json()["items"]) == 1


def test_direct_address_is_the_same_as_a_missing_client(case, db):
    assert hide(case).status_code == 200
    for (path, method), need in NEEDS.items():
        if need == ["super_admin"] or not ("{client_id}" in path or "{project_id}" in path):
            continue

        def ask(cid, path=path, method=method):
            url = path.replace("{client_id}", cid).replace("{project_id}", cid)
            for name in ("{article_id}", "{topic_id}", "{publication_id}"):
                url = url.replace(name, GHOST)
            r = case.staff.request(method, url, headers=H, json={} if method != "GET" else None)
            return r.status_code, r.text

        assert ask(case.secret) == (404, '{"error":"not_found"}'), (method, path)
        assert ask(case.secret.upper())[0] == ask(case.secret.replace("-", ""))[0] == 404, (method, path)


def test_rows_without_a_client_stay(case, db):
    """Незанятая заявка и приглашение нового клиента ничьи: правило их не трогает."""
    report(db, "nobody.example", lead=True)
    db.add(AccessGrant(kind="client_invite", identity="email:nobody@mail.example", company="Ничей",
                       expires_at=now() + timedelta(days=5)))
    db.commit()
    hide(case)
    assert "nobody.example" in case.staff.get("/api/admin/audit-leads").text
    assert "Ничей" in case.staff.get("/api/admin/client-invites").text


def test_rule_covers_an_alias_of_the_table(case, db):
    hide(case)
    secret = uuid.UUID(case.secret)
    other, row = aliased(Client), aliased(Membership)
    asked = [select(other.id).where(other.id == secret), select(row.client_id).where(row.client_id == secret)]
    assert all(db.scalars(q).all() for q in asked)
    staff = db.scalar(select(AppUser).where(AppUser.yandex_login == "olga"))
    try:
        hidden_projects.hide(db, Request({"type": "http", "path_params": {}, "query_string": b""}), staff)
        assert not any(db.scalars(q).all() for q in asked)
    finally:
        db.info.clear()


def test_another_project_is_hidden_right_after(case, db):
    """Условие собирается заново в каждом обращении: список скрытых меняется, прежний не застревает."""
    hide(case)
    db.execute(text("UPDATE client SET test = true"))
    db.commit()

    def names():
        return {c["id"] for c in case.staff.get("/api/admin/finance/clients").json()["items"]}

    assert case.shown in names() and case.secret not in names()
    assert hide(case, case.shown).status_code == 200
    assert not {case.shown, case.secret} & names()
    hide(case, value=False)
    assert case.secret in names() and case.shown not in names()


def test_cabinet_is_closed_too_but_not_for_a_member(case, db):
    def opened():
        listed = {p["id"] for p in case.staff.get("/api/projects").json()["projects"]}
        return case.secret in listed, case.staff.get("/api/brief", headers=at(case.secret)).status_code

    assert opened() == (True, 200)
    hide(case)
    assert opened() == (False, 404)
    assert case.web.get("/api/brief", headers=at(case.secret)).status_code == 200  # суперадмин
    assert case.petr.get("/api/brief", headers=at(case.secret)).status_code == 200  # сам клиент
    olga = db.scalar(select(AppUser.id).where(AppUser.yandex_login == "olga"))
    db.add(Membership(user_id=olga, client_id=uuid.UUID(case.secret), role="member"))
    db.commit()
    assert opened() == (True, 200)  # участник видит свой проект в кабинете
    assert case.staff.get(f"/api/admin/clients/{case.secret}/overview").status_code == 404  # но не в админке
    mark = next(p for p in case.staff.get("/api/projects").json()["projects"] if p["id"] == case.secret)
    assert "hidden" not in mark
    listed = case.web.get("/api/projects").json()["projects"]
    assert {p["id"] for p in listed if p.get("hidden")} == {case.secret}


def test_support_session_ends_with_hiding(case, db):
    start = {"client_id": case.secret, "reason": "проверка"}
    assert case.staff.post("/api/support/start", json=start, headers=H).status_code == 200
    assert case.staff.get("/api/admin/clients").json() == {"error": "support_mode"}
    hide(case)
    assert case.staff.get("/api/admin/clients").status_code == 200  # режима больше нет
    r = case.staff.post("/api/support/start", json=start, headers=H)
    assert (r.status_code, r.json()) == (404, {"error": "not_found"})


def test_bank_rows_stay_without_the_name(case, db):
    """Операция нужна для остатка: сумма та же, а чья она, не сказано. Чужая привязка не перезаписывается."""
    url = "/api/admin/finance/transactions"
    total = case.staff.get(url).json()["sums"]
    hide(case)
    body = case.staff.get(url).json()
    row = next(x for x in body["items"] if x["id"] == case.tx)
    assert body["sums"] == total
    assert (row["amount_minor"], row["client_name"], row["client_id"]) == (700, "Скрытый проект", None)
    assert (row["counterparty_name"], row["purpose"], row["counterparty_inn"], row["note"]) == (
        "Скрытый проект", "", "", "")
    assert case.staff.get(url, params={"q": "mark-p3"}).json()["total"] == 0
    assert case.staff.get(url, params={"q": "mark-p2"}).json()["total"] == 1
    assert case.staff.get(url, params={"client_id": case.secret}).status_code == 404
    r = case.staff.post(url + "/label", json={"ids": [case.tx], "client_id": None}, headers=H)
    assert (r.status_code, r.json()) == (409, {"error": "client_already_set"})
    r = case.staff.post(url + "/label", json={"ids": [case.tx], "client_id": case.secret}, headers=H)
    assert (r.status_code, r.json()) == (404, {"error": "client_not_found"})
    lines = case.staff.get("/api/admin/finance/view/account").json()["lines"]
    assert sorted(x["title"] for x in lines) == ["MARK-P2 фирма", "Скрытый проект"]
    income = case.staff.get("/api/admin/finance/income").json()["currencies"][0]
    assert income["total_minor"] == 1400 and {r["client_name"] for r in income["rows"]} == {
        "MARK-P2 фирма", "Скрытый проект"}


def test_team_chat_does_not_name_the_project(case, db, monkeypatch):
    client = db.get(Client, uuid.UUID(case.secret))
    client.slug = "secret-shop"
    db.commit()
    hide(case)
    sent = []
    monkeypatch.setattr(alerts, "send_to", lambda chat, text, *a: sent.append(text) or True)
    alerts.send("Сбой: secret-shop, https://mark-p3.example/a и mark-p2, not-secret-shop")
    alerts.send(tg_format.Alert("secret-shop стоит", "<b>MARK-P3 фирма</b>", ("Открыть", "/admin")))
    assert sent[0] == "Сбой: скрытый проект, https://скрытый проект/a и mark-p2, not-secret-shop"
    assert (str(sent[1]), sent[1].rich, sent[1].button) == (
        "скрытый проект стоит", "<b>скрытый проект</b>", ("Открыть", "/admin"))
    # очередь для команды проект не считает, даже если он не тестовый
    db.execute(text("UPDATE client SET test = false"))
    db.commit()
    client_stall.scan(db, now())
    assert case.secret not in {obj for obj, _ in client_stall.open_stalls(db)}


def test_who_may_hide_and_what(case, db):
    r = case.staff.post(f"/api/admin/clients/{case.shown}/hidden", json={"hidden": True}, headers=H)
    assert (r.status_code, r.json()) == (403, {"error": "super_admin_only"})
    assert hide(case, case.shown).json() == {"error": "client_pays"}  # платящего клиента некому было бы вести
    db.execute(text("UPDATE client SET internal = true WHERE id = :c"), {"c": case.secret})
    db.commit()
    assert hide(case).json() == {"error": "client_shared"}
    assert hide(case, GHOST).status_code == 404
    assert hide(case, value="да").status_code == 422
    db.execute(text("UPDATE client SET internal = false WHERE id = :c"), {"c": case.secret})
    db.commit()
    assert [hide(case).status_code, hide(case).status_code] == [200, 200]
    log = db.scalars(select(PlatformAuditLog).where(PlatformAuditLog.action == "client.hidden")).all()
    assert [(x.object_id, x.detail) for x in log] == [(case.secret, {"hidden": True})]
    rows = {x["id"]: x.get("hidden") for x in case.web.get("/api/admin/clients").json()["items"]}
    assert (rows[case.secret], rows[case.shown]) == (True, None)
