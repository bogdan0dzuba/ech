"""Право отняли в ту же секунду (Issues #478, #921, #1126, #1813): сайт передали другому, тариф сняли, а человек нажал
кнопку в открытой вкладке. Два запроса идут в двух соединениях PostgreSQL, порядок задан (`meet`) в обе стороны:
опоздавший получает отказ и ничего не меняет, успевший доводит дело до конца."""

import pytest
from sqlalchemy import func, select, update
from test_admin_ai_keys import staff_user
from test_articles_api import add_article, decide
from test_cabinet_integration import TODAY, calendar, register  # noqa: F401
from test_client_invites import boss, box  # noqa: F401
from test_person_locks import H, meet
from test_project_handoff import URL, give, owners, project, uid

from echo_api import crypto, projects, work_access
from echo_api.models import (
    AuditLog,
    Client,
    Connection,
    RepoAccess,
    Site,
    TgChannel,
    ThreadsChannelAccess,
    VkChannelAccess,
    WpCredential,
    now,
)

CHANNELS = {"vk": (VkChannelAccess, "/api/connections/vk"),
            "threads": (ThreadsChannelAccess, "/api/connections/threads"),
            "telegram": (TgChannel, "/api/connections/telegram"),
            "wordpress": (WpCredential, "/api/connections/wordpress"),
            "repo": (RepoAccess, "/api/repo-access")}
LOGINS = ["yandex", "google"]  # доступ клиента по ссылке: при передаче остается у проекта
LINK = {"forget": "/api/access-link", "unlink": "/api/access-link/revoke"}  # новая ссылка вместо потерянного Яндекса
ACTS = ["off", "on", "save", *CHANNELS, *LOGINS, *LINK]
HANDOFF_WRITES = r"^DELETE FROM membership"  # люди и клиент уже заблокированы, владелец еще прежний


@pytest.fixture
def world(boss, gw, db, monkeypatch):  # noqa: F811
    """Сотрудник olga ведет проект с соцсетями и доступами, anna его получит. Запросы olga идут из ее открытой вкладки."""
    monkeypatch.setenv("ECHO_SIGNUP", "open")
    olga, _ = staff_user(gw, db), staff_user(gw, db, "4005", "anna")
    cid = project(db, uid(db, "olga"))
    token = crypto.encrypt("token", "platform", "test", "token")
    db.add(VkChannelAccess(client_id=cid, token_enc=token, group_id=7, status="active"))
    db.add(ThreadsChannelAccess(client_id=cid, token_enc=token, user_id="8", username="shop", status="active",
                                expires_at=now(), refreshed_at=now()))
    db.add(TgChannel(client_id=cid, chat_id="-1009", chat_title="Канал", status="active"))
    db.add(WpCredential(client_id=cid, site_url=URL, username="editor", app_password_enc=token, status="active"))
    db.add(RepoAccess(client_id=cid, repo="shop/site", token_enc=token, token_last4="0000",
                      consented_at=now(), status="active"))
    for login in LOGINS:
        db.add(Connection(client_id=cid, provider=login, provider_uid="", status="active", access_token_enc=token,
                          delegated_domain="client.example"))
    db.commit()
    return cid, olga


def button(db, world, act):
    """(нажатие, как прочитать его след в базе)."""
    cid, olga = world
    own = {**H, projects.HEADER: str(cid)}
    if act in CHANNELS:
        model, url = CHANNELS[act]
        return lambda: olga.delete(url, headers=own), select(model.status).where(model.client_id == cid)
    if act in LOGINS:
        return (lambda: olga.delete("/api/connections/" + act, headers=own),
                select(Connection.status).where(Connection.client_id == cid, Connection.provider == act))
    if act in LINK:
        db.execute(update(Connection).where(Connection.client_id == cid, Connection.provider == "yandex")
                   .values(status="needs_action"))
        db.commit()
        body = {"domain": URL.removeprefix("https://"), **({"forget": True} if act == "forget" else {})}
        return lambda: olga.post(LINK[act], json=body, headers=own), {
            "forget": select(Connection.status).where(Connection.client_id == cid, Connection.provider == "yandex"),
            "unlink": select(func.count()).select_from(AuditLog).where(
                AuditLog.client_id == cid, AuditLog.action == "access.revoke")}[act]
    if act == "save":
        body = {"url": URL, "engine": "tilda"}
        return lambda: olga.put("/api/site", json=body, headers=own), select(Site.engine).where(Site.client_id == cid)
    if act == "on":
        db.execute(update(Client).where(Client.id == cid).values(site_off_at=now()))
        db.commit()
    return lambda: olga.post("/api/site/" + act, headers=own), select(Client.site_off_at).where(Client.id == cid)


def journal(db, cid, *actions):
    return list(db.scalars(select(AuditLog.action).where(AuditLog.client_id == cid, AuditLog.action.in_(actions))))


@pytest.mark.parametrize("act", ACTS)
def test_previous_owner_changes_nothing_after_the_handoff(boss, db, world, act):  # noqa: F811
    press, mark = button(db, world, act)
    before = db.scalar(mark)
    given, late = meet(db, lambda: give(boss, db, world[0]), HANDOFF_WRITES, press)
    assert given.status_code == 200, given.text
    assert (late.status_code, late.json()) == (403, {"error": "owner_only"})
    assert owners(db, world[0]) == ["anna"] and db.scalar(mark) == before
    assert not journal(db, world[0], "site.off", "site.on", "vk.disconnect", "threads.disconnect", "tg.disconnect",
                       "wordpress.disconnect", "repo.disconnect", "access.issue", "access.revoke")


@pytest.mark.parametrize("act", ACTS)
def test_owner_who_was_first_finishes_and_the_handoff_follows(boss, db, world, act):  # noqa: F811
    press, mark = button(db, world, act)
    before = db.scalar(mark)
    done, given = meet(db, press, r"^(INSERT INTO audit_log|UPDATE site SET|UPDATE connection SET)",
                       lambda: give(boss, db, world[0]))
    assert (done.status_code, given.status_code) == (204 if act == "yandex" else 200, 200), (done.text, given.text)
    assert owners(db, world[0]) == ["anna"] and db.scalar(mark) != before


@pytest.mark.parametrize("act", ["off", "on"])
def test_second_press_in_the_same_moment_changes_nothing(db, world, act):
    press, mark = button(db, world, act)
    first, second = meet(db, press, r"^INSERT INTO audit_log", press)
    assert first.status_code == 200
    assert (second.status_code, second.json()) == (409, {"error": "already_off" if act == "off" else "not_off"})
    assert journal(db, world[0], "site.off", "site.on") == ["site." + act]


# ---- согласование статьи и потеря права на работу (Issue #1126, первый раздел) ----


LOSSES = {
    "package": ("/api/admin/clients/%s/package/end", None),
    "suspend": ("/api/admin/finance/clients/%s/status", {"status": "suspended"}),
}


def loss(db, admin, customer, cid, receipt, how):
    if how == "void":
        return lambda: admin.post(f"/api/admin/finance/payments/{receipt}/void", json={"reason": "Ошибка"}, headers=H)
    if how == "site_off":
        return lambda: customer.post("/api/site/off", headers=H)
    url, body = LOSSES[how]
    return lambda: admin.post(url % cid, json=body, headers=H)


@pytest.fixture
def paid(boss, box, db, calendar):  # noqa: F811
    """Оплаченный проект клиента со статьей на согласовании."""
    customer, shop, _, receipt = register(db, boss, box, TODAY)
    db.add(Site(client_id=shop.id, url="https://shop.example"))
    aid = add_article(db, shop)
    sha = customer.get(f"/api/articles/{aid}").json()["content_sha256"]
    return customer, shop.id, receipt, aid, sha


WRITES = {"package": r"^UPDATE service_package", "suspend": r"^UPDATE client SET", "void": r"^UPDATE .*client_payment",
          "site_off": r"^UPDATE client SET"}


@pytest.mark.parametrize("how", WRITES)
def test_article_is_not_approved_when_the_right_to_work_was_lost_first(boss, db, paid, how):  # noqa: F811
    customer, cid, receipt, aid, sha = paid
    lost, late = meet(db, loss(db, boss, customer, cid, receipt, how), WRITES[how],
                      lambda: decide(customer, aid, "approve", sha=sha))
    assert lost.status_code == 200, lost.text
    assert (late.status_code, late.json()) == (409, {"error": "work_unavailable"})
    assert customer.get(f"/api/articles/{aid}").json()["status"] == "in_review"


@pytest.mark.parametrize("how", WRITES)
def test_article_approved_first_stays_approved(boss, db, paid, how):  # noqa: F811
    """Согласование держит строку клиента и оплаты до конца: снятие тарифа ждет его и проходит следом."""
    customer, cid, receipt, aid, sha = paid
    done, lost = meet(db, lambda: decide(customer, aid, "approve", sha=sha), r"^UPDATE article SET",
                      loss(db, boss, customer, cid, receipt, how))
    assert (done.status_code, lost.status_code) == (200, 200), (done.text, lost.text)
    assert customer.get(f"/api/articles/{aid}").json()["status"] == "approved"
    assert journal(db, cid, "article_approved") == ["article_approved"]
    assert not work_access.allows(db, cid, "approve")
