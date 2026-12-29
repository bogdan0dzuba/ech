"""Право отняли в ту же секунду (Issues #478, #921, #1126, #1813): сайт передали другому, тариф сняли, а человек нажал
кнопку в открытой вкладке. Два запроса идут в двух соединениях PostgreSQL, порядок задан (`meet`) в обе стороны:
опоздавший получает отказ и ничего не меняет, успевший доводит дело до конца."""

import pytest
from fastapi import HTTPException
from sqlalchemy import delete, func, select, text, update
from sqlalchemy.orm import Session
from test_admin_ai_keys import staff_user
from test_articles_api import add_article, decide
from test_cabinet_integration import TODAY, calendar, register  # noqa: F401
from test_client_invites import boss, box  # noqa: F401
from test_person_locks import H, meet
from test_project_handoff import URL, give, owners, project, uid

from echo_api import (
    access_invites,
    connections,
    crypto,
    help_requests,
    owner_guard,
    projects,
    repo_access,
    site_setup,
    work_access,
)
from echo_api import yandex_oauth as y
from echo_api.email_routes import get_mailer
from echo_api.main import app
from echo_api.models import (
    Article,
    AuditLog,
    Client,
    ClientBlog,
    Connection,
    Membership,
    NotifyChat,
    RepoAccess,
    Site,
    SiteProbe,
    SiteSetup,
    SiteSetupOp,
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
FORMAT = {"generator": "astro", "dir": "src/blog", "file": "{slug}.md", "url": URL + "/blog/{slug}/",
          "fields": {"title": "title", "description": "description", "date": "pubDate"}, "date_format": "date",
          "static": {}, "body": "markdown"}
PROPOSAL = {"repo": "shop/site", "format": FORMAT, "warnings": [], "confidence": "high",
            "evidence": {"source": "contract", "url_confirmed": True, "deploy_workflows": ["deploy.yml"]}}
SETTINGS = {  # настройка работающего доступа или места статей: (метод, адрес, тело, что меняет)
    "merge": ("PUT", "/api/repo-access/auto-merge",
              {"enabled": True, "consent_version": repo_access.AUTO_MERGE_VERSION}, RepoAccess.auto_merge_at),
    "consent": ("POST", "/api/repo-access/consent",
                {"consent": True, "consent_version": repo_access.CONSENT_VERSION}, RepoAccess.consented_at),
    "format": ("POST", "/api/repo-access/format/confirm", {"proposal": repo_access.proposal_hash(PROPOSAL)},
               RepoAccess.format_confirmed_at),
    "place": ("PUT", "/api/site/blog-place", {"place": "path", "url": "/blog"}, Site.blog_place),
    "helper": ("PUT", "/api/publish-connection/handoff", {"mode": "later"}, Site.publish_handoff),
    "blog": ("PUT", "/api/blog", {"host": "blog.client.example", "description": "Новое"}, ClientBlog.description),
    "blog_off": ("DELETE", "/api/blog", None, ClientBlog.enabled),
    "pause": ("POST", "/api/publishing/pause", {"reason": "Отпуск"}, Client.publishing_paused_at),
    "search_console": ("PUT", "/api/site/google", {"gsc_site_url": ""}, Site.gsc_site_url),
    "link_blog": ("POST", "/api/access-link/blog", {"domain": "client.example", "blog": "blog.client.example"},
                  ClientBlog.host),
}
ACTS = ["off", "on", "save", *CHANNELS, *LOGINS, *LINK, *SETTINGS]
OTHERS = {  # {cid}, {chat}, {article}, {sha}: подставляет тест
    "section": ("PUT", "/api/connections/wordpress/section", {"section_id": 3}),
    "delete_data": ("POST", "/api/me/deletion-request", {"confirm": "удалить"}),
    "approve": ("POST", "/api/articles/{article}/decision", {"decision": "approve", "content_sha256": "{sha}"}),
    "mail": ("PUT", "/api/notify/mail", {"on": False}),
    "goals": ("PUT", "/api/site/lead-goals", {"counter_id": "345", "goal_ids": ["7"]}),
    "chat": ("PATCH", "/api/notify/telegram/chats/{chat}", {"paused": True}),
    "chat_off": ("DELETE", "/api/notify/telegram/chats/{chat}", None),
    "report": ("PUT", "/api/projects/{cid}/weekly-report/chats/{chat}/kinds", {"weekly": True, "monthly": False}),
    "report_off": ("DELETE", "/api/projects/{cid}/weekly-report/chats/{chat}", None),
    "rename": ("PATCH", "/api/projects/{cid}", {"name": "Чужое"}),
    "link": ("POST", "/api/access-link", {"domain": "client.example"}),
}
HANDOFF_WRITES = r"^DELETE FROM membership"  # люди и клиент уже заблокированы, владелец еще прежний


@pytest.fixture
def world(boss, gw, db, monkeypatch):  # noqa: F811
    """Сотрудник olga ведет проект с соцсетями и доступами, anna его получит. Запросы olga идут из открытой вкладки."""
    monkeypatch.setenv("ECHO_SIGNUP", "open")
    olga, _ = staff_user(gw, db), staff_user(gw, db, "4005", "anna")
    cid = project(db, uid(db, "olga"))
    token = crypto.encrypt("token", "platform", "test", "token")
    db.add(VkChannelAccess(client_id=cid, token_enc=token, group_id=7, status="active"))
    db.add(ThreadsChannelAccess(client_id=cid, token_enc=token, user_id="8", username="shop", status="active",
                                expires_at=now(), refreshed_at=now()))
    db.add(TgChannel(client_id=cid, chat_id="-1009", chat_title="Канал", status="active"))
    db.add(WpCredential(client_id=cid, site_url=URL, username="editor", app_password_enc=token, status="active",
                        sections=[{"id": 3, "name": "Новости"}]))
    db.add(RepoAccess(client_id=cid, repo="shop/site", token_enc=token, token_last4="0000",
                      consented_at=now(), status="active", format_proposal=PROPOSAL, format_proposed_at=now()))
    for login in LOGINS:
        db.add(Connection(client_id=cid, provider=login, provider_uid="", status="active", access_token_enc=token,
                          delegated_domain="client.example"))
    db.execute(update(Site).where(Site.client_id == cid).values(gsc_site_url="sc-domain:client.example"))
    # недавняя активность: запрос ждет в своем маршруте, а не на отметке активности до него (api_routes.mark_active)
    db.execute(update(Membership).where(Membership.client_id == cid).values(last_active_at=now()))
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
    if act in SETTINGS:
        method, url, body, column = SETTINGS[act]
        if act == "link_blog":  # ссылка уже выдана, сайту на Тильде предложен блог
            db.execute(update(Site).where(Site.client_id == cid).values(engine="tilda"))
            db.execute(delete(RepoAccess).where(RepoAccess.client_id == cid))  # с репозиторием блог не предлагают
            db.add(SiteProbe(client_id=cid, host="client.example", result={
                "status": "ok", "url": URL + "/", "engine": "tilda", "blog": {"status": "none"}}))
            access_invites.issue(db, cid, "client.example", uid(db, "olga"))
            db.commit()
        if act.startswith("blog"):
            db.add(ClientBlog(client_id=cid, host="blog.client.example", verify_token="t"))
            db.commit()
        return (lambda: olga.request(method, url, json=body, headers=own),
                select(column).where((Client.id if column.class_ is Client else column.class_.client_id) == cid))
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
    done, given = meet(db, press, r"^(INSERT INTO audit_log|UPDATE (site|connection|client_blog) SET)",
                       lambda: give(boss, db, world[0]))
    assert (done.status_code, given.status_code) == (204 if act == "yandex" else 200, 200), (done.text, given.text)
    assert owners(db, world[0]) == ["anna"] and db.scalar(mark) != before


def everything(db):
    """Отпечаток всех таблиц, кроме входа и отметки активности: они меняются при любом запросе."""
    db.rollback()
    names = db.scalars(text("SELECT tablename FROM pg_tables WHERE schemaname = 'public'")).all()
    return {n: db.scalar(text(f"SELECT md5(string_agg(t::text, '|' ORDER BY t::text)) FROM \"{n}\" t"))
            for n in names if n not in ("session", "membership")}


@pytest.mark.parametrize("moment", ["before", "after"])
@pytest.mark.parametrize("act", [*ACTS, *OTHERS])
def test_role_read_before_the_handoff_writes_nothing(boss, db, world, act, moment, monkeypatch):  # noqa: F811
    """Роль прочитали до передачи, а писать начали после. Без передачи та же кнопка пишет: проверка не пустая."""
    cid, olga = world
    if act in OTHERS:
        method, url, body = OTHERS[act]
        chat = NotifyChat(client_id=cid, tg_chat_id=-100, chat_type="group", kinds=[])
        db.add(chat)
        article = db.get(Article, add_article(db, db.get(Client, cid)))
        db.commit()
        put = {"{cid}": str(cid), "{chat}": str(chat.id), "{article}": str(article.id), "{sha}": article.content_sha256}
        for key, value in put.items():
            url, body = url.replace(key, value), body and {k: value if v == key else v for k, v in body.items()}

        def press():
            return olga.request(method, url, json=body, headers={**H, projects.HEADER: str(cid)})
    else:
        press, _ = button(db, world, act)
    if moment == "after":
        assert give(boss, db, cid).status_code == 200
        monkeypatch.setattr(projects, "memberships", lambda s, user: [(s.get(Client, cid), "owner")])
    before, r = everything(db), press()
    if moment == "after":
        assert (r.status_code, r.json()) == (403, {"error": "owner_only"})
    else:
        assert r.status_code < 300, r.text
    changed = {n for n, was in everything(db).items() if was != before[n]}
    assert bool(changed) == (moment == "before"), changed


def test_new_service_key_is_kept_and_the_decision_is_refused(boss, db, world):  # noqa: F811
    """Google сменил ключ в запросе прежнего владельца. Старый мог погаснуть: новый сохраняем, решение нет."""
    cid, _ = world
    google = (Connection.client_id == cid, Connection.provider == "google")

    class Google:
        def refresh(self, old):
            assert old == "old"
            return y.Tokens("new", "next", 9999999999, None)

    with Session(bind=db.get_bind(), expire_on_commit=False) as s:
        conn = s.scalar(select(Connection).where(*google))
        for field, kind in (("access_token_enc", "access"), ("refresh_token_enc", "refresh")):
            setattr(conn, field, crypto.encrypt("old", cid, "google", kind))
        conn.expires_at = now()
        s.commit()
        owner_guard.watch(s, uid(db, "olga"), cid)
        assert give(boss, db, cid).status_code == 200
        with pytest.raises(HTTPException) as refusal:
            assert connections.access(s, conn, Google())[0] == "new"
            s.execute(update(Site).where(Site.client_id == cid).values(gsc_site_url=None))
            s.commit()
    assert (refusal.value.status_code, refusal.value.detail) == (403, "owner_only")
    db.rollback()
    kept = db.scalar(select(Connection.refresh_token_enc).where(*google))
    assert crypto.decrypt(kept, cid, "google", "refresh") == "next"
    assert db.scalar(select(Site.gsc_site_url).where(Site.client_id == cid)) == "sc-domain:client.example"


def test_dead_key_mark_is_kept_and_the_decision_is_refused(boss, db, world):  # noqa: F811
    """Сервис отверг ключ в запросе прежнего владельца: отметка «нужно действие» нужна проекту, решение человека нет."""
    cid, _ = world
    google = (Connection.client_id == cid, Connection.provider == "google")
    with Session(bind=db.get_bind(), expire_on_commit=False) as s:
        conn = s.scalar(select(Connection).where(*google))
        owner_guard.watch(s, uid(db, "olga"), cid)
        assert give(boss, db, cid).status_code == 200
        with pytest.raises(HTTPException) as refusal:
            assert connections.mark_needs_action(s, conn, used=conn.access_token_enc)
            s.execute(update(Site).where(Site.client_id == cid).values(gsc_site_url=None))
            s.commit()
    assert (refusal.value.status_code, refusal.value.detail) == (403, "owner_only")
    db.rollback()
    assert db.scalar(select(Connection.status).where(*google)) == "needs_action"
    assert db.scalar(select(Site.gsc_site_url).where(Site.client_id == cid)) == "sc-domain:client.example"


def test_letter_sent_then_handoff_keeps_the_journal(boss, db, world, monkeypatch):  # noqa: F811
    """Проект передали, пока письмо в поддержку уходило: письмо уже у команды, строка журнала нужна."""
    cid, olga = world

    def send(*args, **kwargs):
        assert give(boss, db, cid).status_code == 200

    monkeypatch.setattr(help_requests.alerts, "send_async", lambda *_: None)
    monkeypatch.setitem(app.dependency_overrides, get_mailer, lambda: send)
    r = olga.post("/api/help", json={"step": "site", "note": "вопрос"}, headers={**H, projects.HEADER: str(cid)})
    assert r.status_code == 201, r.text
    assert owners(db, cid) == ["anna"] and journal(db, cid, "help.sent") == ["help.sent"]


def rename_site(s, cid):
    s.execute(update(Site).where(Site.client_id == cid).values(gsc_site_url=None))


def test_savepoint_keeps_the_owner_check_for_the_real_commit(boss, db, world):  # noqa: F811
    cid, _ = world
    with Session(bind=db.get_bind()) as s:
        owner_guard.watch(s, uid(db, "olga"), cid)
        with s.begin_nested():
            s.execute(select(Site.id).where(Site.client_id == cid))
        assert give(boss, db, cid).status_code == 200
        rename_site(s, cid)
        with pytest.raises(HTTPException) as refusal:
            s.commit()
    assert (refusal.value.status_code, refusal.value.detail) == (403, "owner_only")


def test_member_without_the_owner_role_commits_nothing(db, world):
    cid, _ = world
    anna = uid(db, "anna")
    db.add(Membership(user_id=anna, client_id=cid, role="member"))
    db.commit()
    with Session(bind=db.get_bind()) as s:
        owner_guard.watch(s, anna, cid)
        rename_site(s, cid)
        with pytest.raises(HTTPException) as refusal:
            s.commit()
    assert (refusal.value.status_code, refusal.value.detail) == (403, "owner_only")


def test_undo_of_the_site_setup_checks_the_owner_after_the_lease(boss, db, world, monkeypatch):  # noqa: F811
    """Отмена правки сайта сначала фиксирует аренду, поэтому владельца сверяет сама и аренду возвращает."""
    cid, olga = world
    site_id = db.scalar(select(Site.id).where(Site.client_id == cid))
    db.add(SiteSetup(site_id=site_id, client_id=cid, host="client.example"))
    op = SiteSetupOp(client_id=cid, site_id=site_id, host="client.example", action="install_repo", status="done",
                     actor_role="client")
    db.add(op)
    db.commit()
    lease = site_setup._take_lease

    def leased(s, site):
        token = lease(s, site)
        assert token and give(boss, db, cid).status_code == 200
        return token

    monkeypatch.setattr(site_setup, "_take_lease", leased)
    r = olga.post(f"/api/site/setup/ops/{op.id}/undo", headers={**H, projects.HEADER: str(cid)})
    assert (r.status_code, r.json()) == (403, {"error": "owner_only"})
    db.expire_all()
    assert db.get(SiteSetupOp, op.id).status == "done"
    assert db.scalar(select(SiteSetup.lease_token).where(SiteSetup.site_id == site_id)) is None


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


@pytest.mark.parametrize(("first", "second"), [
    ("approve", "approve"),
    ("approve", "request_revision"),
    ("request_revision", "approve"),
])
def test_concurrent_article_decisions(db, paid, first, second):
    """Две вкладки с одной версией. Второй запрос приходит до записи первого решения (Issue #1126)."""
    customer, cid, _, aid, sha = paid

    def send(action):
        comment = "Уточните размеры" if action == "request_revision" else None
        return decide(customer, aid, action, comment, sha=sha)

    one, two = meet(db, lambda: send(first), r"^UPDATE article SET", lambda: send(second))
    states = {"approve": "approved", "request_revision": "revision_requested"}
    assert (one.status_code, two.status_code) == (200, 200), (one.text, two.text)
    # Первый запрос перечитывает карточку после commit и уже может увидеть второе решение.
    assert one.json()["status"] in (states[first], states[second])
    assert two.json()["status"] == states[second]
    art = db.get(Article, aid, populate_existing=True)
    assert (art.status, art.content_sha256) == (states[second], sha)
    if second == "approve":
        assert art.approved_sha256 == sha and art.approved_at is not None and art.approved_by is not None
    else:
        assert art.client_comment == "Уточните размеры"
        assert art.approved_sha256 is None and art.approved_at is None and art.approved_by is None
    entries = journal(db, cid, "article_approved", "article_revision_requested")
    assert entries.count("article_approved") == 1
    assert entries.count("article_revision_requested") == int("request_revision" in (first, second))
