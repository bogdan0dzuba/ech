"""Проект, скрытый от остальных администраторов (Issue #1671): для них его нет ни в одном маршруте."""
import uuid
from datetime import date, timedelta

import pytest
from sqlalchemy import func, select, text
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import aliased
from starlette.requests import Request
from test_admin_ai_keys import NEEDS, staff_user
from test_audit_cabinet import SECRET_CONTACT, report
from test_finance_view import add as operation
from test_finance_view import bank_account, category, feed
from test_person_locks import act, meet
from test_projects_isolation import H, at, world  # noqa: F401
from test_service_package import plan_of

from echo_api import access, alerts, client_slug, client_stall, hidden_projects, lead_mail, team_project, tg_format
from echo_api import service_package as sp
from echo_api.finance import business
from echo_api.finance.models import ClientPayment, FinAccount, FinTransaction
from echo_api.finance.org_models import Organization, OrganizationLink
from echo_api.models import (
    AccessGrant,
    AppUser,
    AuditReport,
    BriefExport,
    Client,
    DeletionRequest,
    Membership,
    PlatformAuditLog,
    PlatformSetting,
    Publication,
    now,
)
from echo_api.sales import SalesEvent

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
                  counterparty_name=mark + " плательщик", counterparty_inn="7700000009", note="заметка", bank_ref="ref")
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
    secret = case.secret
    for value in (secret, secret.upper(), secret.replace("-", ""), secret.replace("-", "", 1), "urn:uuid:" + secret,
                  "{%s}" % secret):
        for address, name in ((url, "client_ref"), ("/api/admin/finance/transactions", "client_id"),
                              ("/api/admin/finance/transactions.csv", "client_id")):
            r = case.staff.get(address, params={name: value})
            assert (r.status_code, r.json()) == (404, {"error": "not_found"}), (address, value)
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
    hide(case, value=False)
    assert case.staff.get("/api/admin/clients").status_code == 200  # показали снова: прежний сеанс не ожил
    ended = db.scalar(select(PlatformAuditLog.detail).where(PlatformAuditLog.action == "support.end"))
    assert ended["reason"] == "project_hidden"
    assert case.staff.post("/api/support/start", json=start, headers=H).status_code == 200
    assert case.staff.get("/api/brief").status_code == 200 and case.staff.get("/api/me").json().get("support")
    db.execute(text("UPDATE client SET hidden = true WHERE id = :c"), {"c": case.secret})  # сеанс начали одновременно
    db.commit()
    assert not case.staff.get("/api/me").json().get("support")
    assert case.staff.get("/api/admin/clients").status_code == 200
    assert hide(case, value=False).status_code == 200  # такой сеанс не ждет в тени: после показа он тоже закончен
    assert not case.staff.get("/api/me").json().get("support")


def test_support_in_another_project_goes_on(case, db):
    start = {"client_id": case.shown, "reason": "проверка"}
    assert case.staff.post("/api/support/start", json=start, headers=H).status_code == 200
    assert hide(case).status_code == 200
    assert case.staff.get("/api/me").json()["support"]


def test_hiding_holds_the_client_row(case, db):
    """Пока проект скрывают, его метку, тариф или состояние никто не меняет: проверка и запись видят одно и то же."""
    def second(s):
        try:
            s.execute(text("SELECT 1 FROM client WHERE id = :c FOR NO KEY UPDATE NOWAIT"), {"c": case.secret})
        except OperationalError:
            s.rollback()
            return "занято"
        return "свободно"

    # остановка сразу после чтения карточки, до первой записи
    first, seen = meet(db, lambda: hide(case), r"FROM platform_audit_log", act(db, second))
    assert (first.status_code, seen) == (200, "занято")


def test_bank_rows_stay_without_the_name(case, db):
    """Операция нужна для остатка: сумма та же, а чья она, не сказано. Чужая привязка не перезаписывается."""
    url = "/api/admin/finance/transactions"
    total = case.staff.get(url).json()["sums"]
    hide(case)
    body = case.staff.get(url).json()
    row = next(x for x in body["items"] if x["id"] == case.tx)
    assert body["sums"] == total
    assert (row["amount_minor"], row["client_name"], row["client_id"]) == (700, "Скрытый проект", None)
    assert [row[k] for k in ("counterparty_name", "purpose", "counterparty_inn", "note", "bank_ref")] == [
        "Скрытый проект", "", "", "", ""]
    assert case.staff.get(url, params={"q": "mark-p3"}).json()["total"] == 0
    assert case.staff.get(url, params={"q": "mark-p2"}).json()["total"] == 1
    assert case.staff.get(url, params={"client_id": case.secret}).status_code == 404
    other = next(x for x in body["items"] if x["client_id"] == case.shown)
    assert (other["counterparty_name"], other["purpose"], other["counterparty_inn"], other["note"], other["bank_ref"]
            ) == ("MARK-P2 плательщик", "MARK-P2", "7700000009", "заметка", "ref")
    sheet = [line.split(";") for line in case.staff.get(url + ".csv").text.splitlines()[1:]]
    assert sorted(line[5:] for line in sheet) == [
        ["MARK-P2 плательщик", "7700000009", "MARK-P2", "ref", "Оплата от клиента", "MARK-P2 фирма", "new", "заметка"],
        ["Скрытый проект", "", "", "", "Оплата от клиента", "Скрытый проект", "new", ""]]
    for change in ({"client_id": None}, {"note": "x"}, {"category_id": None}):
        r = case.staff.post(url + "/label", json={"ids": [case.tx, other["id"]], **change}, headers=H)
        assert (r.status_code, r.json()) == (409, {"error": "transaction_hidden"})
    assert case.web.post(url + "/label", json={"ids": [case.tx], "note": "x"}, headers=H).status_code == 200
    assert case.staff.post(url + "/label", json={"ids": [other["id"]], "note": "y"}, headers=H).status_code == 200
    r = case.staff.post(url + "/label", json={"ids": [case.tx], "client_id": case.secret}, headers=H)
    assert (r.status_code, r.json()) == (404, {"error": "client_not_found"})
    lines = case.staff.get("/api/admin/finance/view/account").json()["lines"]
    assert sorted(x["title"] for x in lines) == ["MARK-P2 фирма", "Скрытый проект"]
    income = case.staff.get("/api/admin/finance/income").json()["currencies"][0]
    assert income["total_minor"] == 1400 and {r["client_name"] for r in income["rows"]} == {
        "MARK-P2 фирма", "Скрытый проект"}
    assert {r["client_id"] for r in income["rows"]} == {case.shown, None}
    assert business.receipts(db, now().date())["marked_minor"] == 1400
    seen = case.staff.get("/api/admin/finance/clients").text
    assert '"marked_minor":1400' in seen.replace(" ", "")


def test_search_still_finds_an_unbound_receipt(case, db):
    today = now().date()
    operation(db, db.scalar(select(FinAccount)), (today.month, today.day), "in", 5, purpose="Свободный приход")
    hide(case)
    found = case.staff.get("/api/admin/finance/transactions", params={"q": "свободный"}).json()
    assert [x["purpose"] for x in found["items"]] == ["Свободный приход"]


@pytest.mark.parametrize("hide_first", [False, True])
def test_hiding_while_support_starts_again(case, db, hide_first):
    """Сотрудник снова входит в тот же проект в момент скрытия: оба действия проходят, кабинет закрыт."""
    def start():
        return case.staff.post("/api/support/start", json={"client_id": case.secret, "reason": "проверка"}, headers=H)

    assert start().status_code == 200
    if hide_first:
        pair = meet(db, lambda: hide(case), r"^UPDATE support_session", start)
    else:
        pair = meet(db, start, r"^INSERT INTO support_session", lambda: hide(case))
    assert [r.status_code for r in pair] == [200, 200]
    assert case.staff.get("/api/me").json()["support"] is None


def test_cost_paid_from_the_bank_account(case, db):
    """Списание связано с проектом только расходом: клиента в самой операции нет, а назначение называет сайт."""
    url, today = "/api/admin/finance/transactions", now().date()
    operation(db, db.scalar(select(FinAccount)), (today.month, today.day), "out", 555, purpose="Домен mark-p3.example",
              category=category(db, "Домены"))
    tx = str(db.scalar(select(FinTransaction.id).where(FinTransaction.amount_minor == 555)))
    cost = {"fin_transaction_id": tx, "kind": "acquisition", "occurred_on": today.isoformat(), "amount_minor": 555}

    def spend(who, project, key):
        return who.post("/api/admin/finance/costs", json=cost | {"client_id": project, "operation_key": key}, headers=H)

    def profit(who):
        return who.get("/api/admin/finance/profitability").json()

    added = spend(case.web, case.secret, "domain-1").json()["id"]
    hide(case)
    row = next(x for x in case.staff.get(url).json()["items"] if x["id"] == tx)
    assert (row["counterparty_name"], row["client_name"], row["purpose"], row["amount_minor"]) == (
        "Скрытый проект", "Скрытый проект", "", 555)
    assert case.staff.get(url, params={"q": "mark-p3"}).json()["total"] == 0
    assert "mark-p3" not in case.staff.get(url + ".csv").text.lower()
    assert "ООО Хостер" not in case.staff.get("/api/admin/finance/view/account").text
    assert tx not in str(profit(case.staff))
    r = case.staff.post(url + "/label", json={"ids": [tx], "client_id": case.shown}, headers=H)
    assert (r.status_code, r.json()) == (409, {"error": "transaction_hidden"})
    r = spend(case.staff, case.shown, "domain-2")
    assert (r.status_code, r.json()) == (409, {"error": "cost_mismatch"})
    assert [x["state"] for x in profit(case.web)["entries"] if x["id"] == added] == ["matched"]
    # расход отменен: операция снова ни с чьим проектом не связана
    assert case.web.post(f"/api/admin/finance/costs/{added}/void", headers=H).status_code == 200
    assert case.staff.get(url, params={"q": "mark-p3"}).json()["total"] == 1
    assert [t["id"] for t in profit(case.staff)["transactions"]] == [tx]


def test_team_chat_does_not_name_the_project(case, db, monkeypatch):
    client = db.get(Client, uuid.UUID(case.secret))
    client.slug = "secret-shop"
    db.commit()
    hide(case)
    sent = []
    monkeypatch.setattr(alerts, "send_to", lambda chat, text, *a: sent.append(text) or True)
    alerts.send("Сбой: secret-shop, https://mark-p3.example/a и mark-p2, not-secret-shop")
    alerts.send(tg_format.Alert("secret-shop стоит", "<b>MARK-P3 фирма</b>", ("Открыть", "/admin")))
    alerts.send("https://secret-shop.com/a и secret-shop.")  # чужой адрес, похожий на имя папки
    assert sent[0] == "Сбой: скрытый проект, https://скрытый проект/a и mark-p2, not-secret-shop"
    assert (str(sent[1]), sent[1].rich, sent[1].button) == (
        "скрытый проект стоит", "<b>скрытый проект</b>", ("Открыть", "/admin"))
    assert sent[2] == "https://secret-shop.com/a и скрытый проект."
    client.name = 'ООО "Рога & Копыта"'
    db.commit()
    alerts.send(tg_format.Alert("стоит", tg_format.table(["Клиент"], [[client.name]]), ("Открыть", "/admin")))
    assert "Копыта" not in sent.pop().rich
    client.name = "Echo AI"
    client.slug = db.get(Client, uuid.UUID(case.shown)).name  # так же зовут видимого клиента
    db.commit()
    alerts.send("Echo AI: сбой, MARK-P2 фирма, mark-p3.example")
    assert sent[3] == "Echo AI: сбой, MARK-P2 фирма, скрытый проект"
    # очередь для команды проект не считает, даже если он не тестовый
    db.execute(text("UPDATE client SET test = false"))
    db.commit()
    client_stall.scan(db, now())
    assert case.secret not in {obj for obj, _ in client_stall.open_stalls(db)}


def test_who_may_hide_and_what(case, db, monkeypatch):
    r = case.staff.post(f"/api/admin/clients/{case.shown}/hidden", json={"hidden": True}, headers=H)
    assert (r.status_code, r.json()) == (403, {"error": "super_admin_only"})
    assert hide(case, case.shown).json() == {"error": "client_pays"}  # платящего клиента некому было бы вести
    db.execute(text("UPDATE client SET internal = true WHERE id = :c"), {"c": case.secret})
    db.commit()
    assert hide(case).json() == {"error": "client_shared"}
    db.execute(text("UPDATE client SET internal = false WHERE id = :c"), {"c": case.secret})
    db.commit()
    with monkeypatch.context() as ours:
        ours.setattr(team_project, "configured_id", lambda db: uuid.UUID(case.secret))
        assert hide(case).json() == {"error": "client_shared"}
    assert hide(case, GHOST).status_code == 404
    assert hide(case, value="да").status_code == 422
    assert [hide(case).status_code, hide(case).status_code] == [200, 200]
    log = db.scalars(select(PlatformAuditLog).where(PlatformAuditLog.action == "client.hidden")).all()
    assert [(x.object_id, x.detail) for x in log] == [(case.secret, {"hidden": True})]
    rows = {x["id"]: x.get("hidden") for x in case.web.get("/api/admin/clients").json()["items"]}
    assert (rows[case.secret], rows[case.shown]) == (True, None)
    r = case.web.post(f"/api/admin/clients/{case.secret}/internal", json={"internal": True}, headers=H)
    assert (r.status_code, r.json()["error"]) == (409, "internal_hidden")
    db.execute(text("UPDATE client SET status = 'deleted' WHERE id = :c"), {"c": case.secret})
    db.commit()
    assert hide(case).json() == {"error": "client_deleted"}
    assert hide(case, value=False).json() == {"hidden": False}  # снять отметку можно и у удаленного


def test_common_site_of_the_team(case, db):
    """Общий сайт команды скрыть нельзя, но отметка могла появиться раньше назначения."""
    olga, ivan = (db.scalar(select(AppUser).where(AppUser.yandex_login == n)) for n in ("olga", "ivan"))
    secret = uuid.UUID(case.secret)
    assert hide(case).status_code == 200
    db.add(Membership(user_id=ivan.id, client_id=secret, role="owner"))
    db.add(PlatformSetting(key=team_project.SETTING, value=case.secret, updated_by=ivan.id))
    db.commit()
    assert team_project.shared(db, olga) is None
    assert team_project.shared(db, ivan) is not None
    db.execute(text("DELETE FROM platform_setting WHERE key = :k"), {"k": team_project.SETTING})
    db.commit()
    assert team_project.assign(db, ivan, secret) is False
    db.rollback()
    hide(case, value=False)
    assert team_project.assign(db, ivan, secret) is True
    db.rollback()


def test_organization_of_hidden_projects_only(case, db):
    groups = {name: Organization(label=name, label_key=name.casefold()) for name in ("Тайная", "Общая", "Пустая")}
    db.add_all(groups.values())
    db.flush()
    at = now() - timedelta(days=3)
    db.add_all([
        OrganizationLink(client_id=uuid.UUID(case.secret), organization_id=groups["Тайная"].id, started_at=at,
                         ended_at=at + timedelta(days=1)),
        OrganizationLink(client_id=uuid.UUID(case.secret), organization_id=groups["Общая"].id,
                         started_at=at + timedelta(days=1)),
        OrganizationLink(client_id=uuid.UUID(case.shown), organization_id=groups["Общая"].id, started_at=at)])
    db.commit()
    url, group = "/api/admin/finance/organizations", str(groups["Тайная"].id)

    def seen(web):
        return {o["label"] for o in web.get(url).json()["organizations"]}

    try:
        assert seen(case.staff) == {"Тайная", "Общая", "Пустая"}
        hide(case)
        assert (seen(case.staff), seen(case.web)) == ({"Общая", "Пустая"}, {"Тайная", "Общая", "Пустая"})
        r = case.staff.put(f"{url}/{group}", json={"label": "Другая", "expected_version": None}, headers=H)
        assert (r.status_code, r.json()) == (404, {"error": "organization_not_found"})
        link = next(p["link_id"] for p in case.staff.get(url).json()["projects"] if p["id"] == case.shown)
        r = case.staff.put(f"{url}/projects/{case.shown}", headers=H, json={
            "organization_id": group, "expected_link_id": link, "confirmed": True})
        assert (r.status_code, r.json()) == (404, {"error": "organization_not_found"})
    finally:
        db.rollback()
        db.execute(text("TRUNCATE finance.organization CASCADE"))
        db.commit()


def test_lead_linked_to_the_project(case, db, monkeypatch):
    """Заявку с последней связью сотрудник не видит и перепривязать не может; прежняя связь заявку не прячет."""
    monkeypatch.setenv("ECHO_SALES_WORKSPACE", "on")
    leads = [report(db, f"{name}.example", lead=True)[0].id for name in ("now", "before", "free")]
    secret, shown = uuid.UUID(case.secret), uuid.UUID(case.shown)
    for lead, clients in zip(leads, ([shown, secret], [secret, shown], []), strict=True):
        for cid in clients:
            db.add(SalesEvent(report_id=lead, kind="link", client_id=cid, linked_at=now()))
            db.flush()
    db.commit()
    hide(case)
    body = case.staff.get("/api/admin/audit-leads").text
    assert [f"{n}.example" in body for n in ("now", "before", "free")] == [False, True, True]
    assert case.staff.get(f"/api/admin/audit-leads/{leads[0]}").status_code == 404
    assert "now.example" in case.web.get("/api/admin/audit-leads").text


def test_consent_withdrawal_reaches_the_hidden_lead(case, db):
    hide(case)
    before = db.scalar(select(func.count()).select_from(AuditReport).where(AuditReport.contact_enc.is_not(None)))
    assert before == 2
    r = case.staff.post("/api/admin/audit-leads/erase-by-contact", headers=H,
                        json={"kind": "phone", "value": SECRET_CONTACT})
    assert (r.status_code, r.json()["erased"]) == (200, 2)
    db.expire_all()
    assert not db.scalar(select(func.count()).select_from(AuditReport).where(AuditReport.contact_enc.is_not(None)))


def test_mail_refusal_reaches_the_hidden_lead_without_naming_it(case, db):
    """Отказ от писем действует и на заявку скрытого проекта, а журнал ее номера сотруднику не выдает."""
    leads = db.scalars(select(AuditReport.id).where(AuditReport.contact_enc.is_not(None))).all()
    for rid in leads:
        lead_mail.attach(db, db.get(AuditReport, rid), "mark-p3@mail.example", True)
    db.commit()
    hide(case)
    r = case.staff.post("/api/admin/audit-leads/stop-mail", headers=H, json={"email": "mark-p3@mail.example"})
    assert (r.status_code, r.json()) == (200, {"stopped": len(leads), "unreadable": 0}) and leads
    entry = db.scalars(select(PlatformAuditLog).where(PlatformAuditLog.action.like("audit_mail.%"))).one()
    assert entry.object_id == "" and not any(str(rid) in str(entry.detail) for rid in leads)


def test_used_invite_of_a_hidden_client_is_replaced(case, db):
    grant = db.scalar(select(AccessGrant).where(AccessGrant.invited_client_id == uuid.UUID(case.secret)))
    grant.used_at = now()
    db.commit()
    hide(case)
    r = case.staff.post("/api/admin/client-invites", json={"email": "mark-p3@mail.example"}, headers=H)
    assert r.status_code in (200, 201), r.text


def test_invite_used_by_an_existing_person(case, db):
    """Номера проекта в таком приглашении нет: узнаем по владельцу. Есть у него и видимый проект, строка остается."""
    grant = db.scalar(select(AccessGrant).where(AccessGrant.invited_client_id == uuid.UUID(case.secret)))
    owner = db.scalar(select(Membership.user_id).where(
        Membership.client_id == uuid.UUID(case.secret), Membership.role == "owner"))
    grant.invited_client_id, grant.used_at, grant.used_by = None, now(), owner
    db.commit()
    url = "/api/admin/client-invites"
    assert "mark-p3" in case.staff.get(url).text.lower()
    hide(case)
    left = case.staff.get(url).text.lower()
    assert "mark-p3" not in left and "mark-p2" in left
    assert "mark-p3" in case.web.get(url).text.lower()
    db.add(Membership(client_id=uuid.UUID(case.shown), user_id=owner, role="owner"))
    db.commit()
    assert "MARK-P3" in case.staff.get(url).text


def test_folder_name_of_the_hidden_project_is_taken(case, db):
    slug = db.get(Client, uuid.UUID(case.secret)).slug = "secret-shop"
    db.commit()
    db.info[hidden_projects.KEY] = frozenset({uuid.UUID(case.secret)})
    db.info[hidden_projects.KEY + "_criteria"] = hidden_projects._criteria(db.info[hidden_projects.KEY])
    try:
        assert not client_slug._free(db, uuid.UUID(case.shown), slug)
    finally:
        del db.info[hidden_projects.KEY], db.info[hidden_projects.KEY + "_criteria"]
