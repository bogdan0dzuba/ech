"""Правку страниц согласует сотрудник Echo AI (docs/PAGE-EDIT.md, раздел 4а): разрешение владельца, права, журнал."""
import uuid

import pytest
from fake_github import REPO, TOKEN, FakeGitHub
from fastapi.testclient import TestClient
from helpers import sign_in
from sqlalchemy import delete, select, update
from test_page_edit import (
    FILE,
    FORMAT,
    PATH,
    SEEN,
    SITE,
    TITLE,
    URL,
    Deps,
    H,
    again,
    approve,
    fresh,
    make_env,
    only_the_button_decides,  # noqa: F401 - фикстура для всех тестов файла
    propose,
    slot,
)
from test_page_link_list import agree, listed, states, sweep
from test_page_link_list import st as links  # noqa: F401

from echo_api import page_edit as pe
from echo_api import page_watch, repo_access, support
from echo_api import yandex_oauth as y
from echo_api.main import app
from echo_api.models import AdminAccess, AppUser, AuditLog, Membership, PageEdit, PageEditSetting, PlatformAuditLog
from echo_api.publishing.github_repo import blob_sha

OLD = "2026-12-22.2"  # прежний текст: каждую правку согласует владелец


@pytest.fixture
def st(db):
    return make_env(db)


def accepted(e, version):
    """Разрешение, принятое с этим текстом."""
    e.db.execute(update(PageEditSetting).values(version=version))
    e.db.commit()


def allow(e, user_id=None):
    pe.set_permission(e.db, client_id=e.cid, user_id=user_id or e.uid, on=True, version=pe.PERMISSION_VERSION, **SEEN)


def person(e, uid, role=None):
    user = AppUser(yandex_uid=uid, yandex_login="u" + uid, display_name="Человек")
    e.db.add(user)
    e.db.flush()
    if role:
        e.db.add(Membership(user_id=user.id, client_id=e.cid, role=role))
    e.db.commit()
    return user.id


# ---------- версия разрешения ----------

def test_previous_consent_still_works_for_the_owner_only(st):
    accepted(st, OLD)
    v = pe.view(st.db, st.cid)
    assert (v["enabled"], v["staff"], v["renew"]) == (True, False, False)
    edit = propose(st)
    with pytest.raises(pe.Refused) as r:
        pe.approve(st.db, client_id=st.cid, user_id=st.uid, edit_id=edit.id, sha=edit.preview_sha, deps=st.deps,
                   runner=st.runner, staff=True)
    assert r.value.code == "staff_not_allowed" and fresh(st, edit).status == "proposed" and st.gh.writes() == []
    approve(st, edit)
    assert fresh(st, edit).status == "verified"


def test_consent_to_staff_edits_still_works_and_allows_nothing_new(st):
    accepted(st, "2026-12-23.1")
    v = pe.view(st.db, st.cid)
    assert (v["enabled"], v["staff"], v["auto"], v["renew"]) == (True, True, False, False)
    edit = propose(st)
    pe.approve(st.db, client_id=st.cid, user_id=st.uid, edit_id=edit.id, sha=edit.preview_sha, deps=st.deps,
               runner=st.runner, staff=True)
    assert fresh(st, edit).status == "verified"
    before = st.db.scalar(select(PageEditSetting.changed_at))
    allow(st)
    assert pe.view(st.db, st.cid)["auto"] is True and st.db.scalar(select(PageEditSetting.changed_at)) == before


def test_new_consent_does_not_stop_what_was_agreed_before(st):
    accepted(st, OLD)
    edit = propose(st)
    st.gh.mergeable_state = "blocked"
    approve(st, edit)
    allow(st)
    assert pe.view(st.db, st.cid)["staff"] is True
    st.gh.mergeable_state = "clean"
    assert again(st, edit).status == "verified"
    journal = st.db.scalars(select(AuditLog).where(AuditLog.action == "page_edit.permission")
                            .order_by(AuditLog.id)).all()
    assert [j.detail["version"] for j in journal] == [pe.PERMISSION_VERSION] * 2


def test_queue_of_links_survives_the_new_consent(links, monkeypatch):  # noqa: F811
    monkeypatch.setattr(pe, "MAX_ACTIVE", 1)
    accepted(links, OLD)
    agree(links, listed(links, 3))
    assert states(links).get("queued") == 2
    allow(links)
    for _ in range(3):
        sweep(links)
    assert states(links) == {"verified": 3}


def test_consent_after_a_dead_version_starts_anew(st):
    """Согласие шло по недействующему тексту: новое разрешение его не оживляет, дата сдвигается."""
    edit = propose(st)
    st.gh.mergeable_state = "blocked"
    approve(st, edit)
    before = st.db.scalar(select(PageEditSetting.changed_at))
    accepted(st, "2026-12-22.1")
    allow(st)
    assert st.db.scalar(select(PageEditSetting.changed_at)) > before
    st.gh.mergeable_state = "clean"
    assert again(st, edit).status == "open"


def test_unknown_version_allows_nobody(st):
    accepted(st, "2026-12-22.1")
    v = pe.view(st.db, st.cid)
    assert (v["enabled"], v["staff"], v["renew"]) == (False, False, True)


def test_new_owner_of_the_project_allows_anew(st):
    """Разрешил прежний владелец (например, наш сотрудник), проект передали клиенту: за него согласие не дано."""
    client = person(st, "88", "owner")
    st.db.execute(delete(Membership).where(Membership.user_id == st.uid))
    st.db.commit()
    v = pe.view(st.db, st.cid)
    assert (v["enabled"], v["staff"]) == (True, False)
    allow(st, client)
    assert pe.view(st.db, st.cid)["staff"] is True
    st.db.execute(update(Membership).values(role="member"))
    st.db.commit()
    assert pe.view(st.db, st.cid)["staff"] is False


def roles(e, user_id):
    e.db.rollback()
    return [tuple(x) for x in e.db.execute(select(AuditLog.action, AuditLog.actor_role).where(
        AuditLog.actor_user_id == user_id).order_by(AuditLog.id))]


def test_staff_agrees_to_a_list_only_with_the_new_consent(links):  # noqa: F811
    staff = person(links, "99")
    edits = listed(links, 2)
    items = [(str(x.id), x.preview_sha) for x in edits]
    kw = {"client_id": links.cid, "user_id": staff, "items": items, "deps": links.deps, "runner": links.runner}
    accepted(links, OLD)
    with pytest.raises(pe.Refused) as r:
        pe.approve_links(links.db, staff=True, **kw)
    assert r.value.code == "staff_not_allowed" and states(links) == {"proposed": 2}
    allow(links)
    pe.approve_links(links.db, staff=True, **kw)
    assert states(links) == {"verified": 2}
    assert roles(links, staff) == [("page_edit.approved", "admin")] * 2


def test_consent_taken_back_while_staff_was_reading(st):
    staff, head = person(st, "99"), st.deps.head

    def off(url):
        pe.set_permission(st.db, client_id=st.cid, user_id=st.uid, on=False, version=None)
        allow(st)
        accepted(st, OLD)
        return head(url)
    st.deps.head = off
    slot(st.db)
    with pytest.raises(pe.Refused) as r:
        pe.propose(st.db, client_id=st.cid, user_id=staff, url=URL, title=TITLE, description=None,
                   file_sha=blob_sha(FILE), deps=st.deps, staff=True)
    assert r.value.code == "staff_not_allowed" and pe.view(st.db, st.cid)["edits"] == []


def test_queue_journal_names_the_staff_member(st, monkeypatch):
    seen = []
    monkeypatch.setattr(page_watch, "decide", lambda *a, role="client": seen.append((a[-1], role)))
    staff = person(st, "99")
    st.db.add(Membership(user_id=staff, client_id=st.cid, role="member"))  # роль берется из согласия, а не из членства
    st.db.commit()
    for user, flag in ((staff, True), (st.uid, False)):
        edit = propose(st, title="%s %s" % (TITLE, flag))
        pe.approve(st.db, client_id=st.cid, user_id=user, edit_id=edit.id, sha=edit.preview_sha, deps=st.deps,
                   runner=st.runner, staff=flag)
    assert seen == [(staff, "admin"), (st.uid, "client")]


# ---------- маршруты ----------

@pytest.fixture
def team(web, db, gw, monkeypatch):
    """(сотрудник, клиент-владелец, адрес раздела, GitHub, id клиента)."""
    gh = FakeGitHub()
    gh.foreign_file(PATH, FILE)
    deps = Deps(gh)
    app.dependency_overrides[pe.get_deps] = lambda: deps
    app.dependency_overrides[pe.get_runner] = lambda: pe.InlineRunner()
    sign_in(web)
    gw.info = y.YandexUser("4004", "petr", "Петр")
    petr = TestClient(app, follow_redirects=False)
    sign_in(petr, "code-3")
    db.execute(update(AppUser).where(AppUser.yandex_login == "ivan").values(platform_role="admin"))
    ivan = db.scalar(select(AppUser).where(AppUser.yandex_login == "ivan"))
    db.add(AdminAccess(user_id=ivan.id, section="clients"))
    db.commit()
    assert petr.put("/api/site", json={"url": SITE, "engine": "static"}, headers=H).status_code == 200
    cid = uuid.UUID(petr.get("/api/me").json()["client"]["id"])
    repo_access.connect(db, repo_access.Checker(transport=gh.transport()), cid, None, REPO, TOKEN, consent=True,
                        limit=False, consent_version=repo_access.CONSENT_VERSION)
    repo_access.set_format(db, cid, FORMAT, None, html_checked=True)
    slot(db)
    yield web, petr, "/api/admin/clients/%s/page-edit" % cid, gh, cid
    app.dependency_overrides.pop(pe.get_deps, None)
    app.dependency_overrides.pop(pe.get_runner, None)


def turn(petr, on=True):
    r = petr.put("/api/site/page-edit/permission", headers=H,
                 json={"enabled": on, "version": pe.PERMISSION_VERSION if on else None, **SEEN})
    assert r.status_code == 200
    return r.json()


def offer(staff, base, db):
    slot(db)
    page = staff.post(base + "/read", json={"url": URL}, headers=H).json()
    slot(db)
    v = staff.post(base + "/proposals", json={"url": URL, "title": TITLE, "file_sha": page["file_sha"]}, headers=H)
    assert v.status_code == 200, v.text
    return v.json()["edits"][0]


SOME = str(uuid.uuid4())
CALLS = (("GET", "", None), ("POST", "/read", {"url": URL}),
         ("POST", "/proposals", {"url": URL, "title": "Новый", "file_sha": "0"}), ("POST", "/links", {"url": URL}),
         ("POST", "/links/proposals",
          {"url": URL, "source": URL, "file_sha": "0", "mode": "wrap", "at": 0, "text": "x"}),
         ("POST", "/links/auto", {"url": URL}),
         ("POST", "/links/approve", {"items": [{"id": SOME, "preview_sha": ""}]}),
         ("POST", "/%s/approve" % SOME, {"preview_sha": ""}), ("POST", "/%s/reject" % SOME, None),
         ("POST", "/%s/rollback" % SOME, None), ("POST", "/%s/check" % SOME, None),
         ("GET", "/near", None))


def test_staff_edits_the_page_after_one_consent_of_the_client(team, db):
    staff, petr, base, gh, cid = team
    turn(petr)
    edit = offer(staff, base, db)
    assert gh.writes() == []
    r = staff.post(base + "/%s/approve" % edit["id"], json={"preview_sha": edit["preview_sha"]}, headers=H)
    assert r.json()["edits"][0]["status"] == "verified" and r.headers["Cache-Control"] == "no-store"
    assert [e["status"] for e in petr.get("/api/site/page-edit").json()["edits"]] == ["verified"]
    assert "с разрешения владельца" in gh.prs[1]["body"] and "согласовал" not in gh.prs[1]["body"]
    v = staff.post(base + "/%s/rollback" % edit["id"], headers=H).json()
    assert [e["status"] for e in v["edits"]] == ["verified", "rolled_back"]
    assert gh.branches["main"]["files"][PATH] == FILE
    db.expire_all()
    ivan = db.scalar(select(AppUser.id).where(AppUser.yandex_login == "ivan"))
    mine = db.execute(select(AuditLog.action, AuditLog.actor_role).where(
        AuditLog.client_id == cid, AuditLog.actor_user_id == ivan).order_by(AuditLog.id)).all()
    want = ["page_edit.proposed", "page_edit.approved", "page_edit.rollback"]
    assert [tuple(x) for x in mine] == [(a, "admin") for a in ["support.view", *want]]  # первым след просмотра
    plat = db.scalars(select(PlatformAuditLog).where(PlatformAuditLog.action.like("page_edit.%"))
                      .order_by(PlatformAuditLog.id)).all()
    assert [p.action for p in plat] == want and all(p.detail["client"] == str(cid) for p in plat)
    assert TITLE not in str([p.detail for p in plat]) and URL not in str([p.detail for p in plat])


def test_without_the_consent_staff_changes_nothing(team, db):
    staff, petr, base, gh, cid = team
    gh.calls.clear()
    assert staff.get(base).json()["staff"] is False
    assert staff.get(base + "/near").json() == {"pages": [], "total": 0}  # список отобран по числам Google
    for method, path, body in CALLS[1:6]:
        assert staff.request(method, base + path, json=body, headers=H).json() == {"error": "permission_off"}, path
    turn(petr)
    db.execute(update(PageEditSetting).values(version=OLD))
    db.commit()
    for method, path, body in CALLS[1:6]:
        assert staff.request(method, base + path, json=body, headers=H).json() == {"error": "staff_not_allowed"}, path
    assert gh.calls == []


def test_client_takes_the_consent_back(team, db):
    staff, petr, base, gh, cid = team
    turn(petr)
    first = offer(staff, base, db)
    staff.post(base + "/%s/approve" % first["id"], json={"preview_sha": first["preview_sha"]}, headers=H)
    n = len(gh.writes())
    turn(petr, on=False)
    r = staff.post(base + "/%s/rollback" % first["id"], headers=H)
    assert (r.status_code, r.json()) == (409, {"error": "staff_not_allowed"}) and len(gh.writes()) == n
    # владелец возвращает прежнее и без разрешения
    assert petr.post("/api/site/page-edit/%s/rollback" % first["id"], headers=H).status_code == 200
    assert gh.branches["main"]["files"][PATH] == FILE


def test_staff_rejects_and_agrees_to_links_as_staff(team, db):
    staff, petr, base, gh, cid = team
    turn(petr)
    edit = offer(staff, base, db)
    v = staff.post(base + "/%s/reject" % edit["id"], headers=H).json()
    assert v["edits"][0]["status"] == "rejected"
    db.expire_all()
    last = db.scalars(select(AuditLog).where(AuditLog.client_id == cid).order_by(AuditLog.id.desc())).first()
    assert (last.action, last.actor_role) == ("page_edit.rejected", "admin")
    # список: сервер проверяет право сотрудника, а не владельца
    edit = offer(staff, base, db)
    link = {"url": URL, "title": "", "mode": "line", "text": "x", "before": "", "after": "", "ops": []}
    db.execute(update(PageEdit).where(PageEdit.id == uuid.UUID(edit["id"])).values(links=[link]))
    db.execute(update(PageEditSetting).values(version=OLD))
    db.commit()
    items = [{"id": edit["id"], "preview_sha": edit["preview_sha"]}]
    r = staff.post(base + "/links/approve", json={"items": items}, headers=H)
    assert r.json() == {"error": "staff_not_allowed"}


def test_staff_cannot_give_the_consent(team, db):
    staff, petr, base, gh, cid = team
    r = staff.put(base + "/permission", json={"enabled": True, "version": pe.PERMISSION_VERSION, **SEEN}, headers=H)
    assert r.status_code in (404, 405) and petr.get("/api/site/page-edit").json()["enabled"] is False


def test_only_staff_with_the_clients_section(team, db):
    staff, petr, base, gh, cid = team
    turn(petr)
    gh.calls.clear()
    for method, path, body in CALLS:
        assert petr.request(method, base + path, json=body, headers=H).status_code == 403, path
        if method != "GET":
            assert staff.request(method, base + path, json=body).status_code == 403, path  # без Origin
        gone = base.replace(str(cid), SOME) + path
        assert staff.request(method, gone, json=body, headers=H).status_code == 404, path
    db.execute(delete(AdminAccess))
    db.commit()
    for method, path, body in CALLS:
        assert staff.request(method, base + path, json=body, headers=H).status_code == 403, path
    assert gh.calls == []


def test_support_mode_does_not_open_these_routes(team, db):
    staff, petr, base, gh, cid = team
    turn(petr)
    r = staff.post("/api/support/start", json={"client_id": str(cid), "reason": "проверка"}, headers=H)
    assert r.status_code == 200, r.text
    assert staff.get(base).status_code == 403
    assert staff.post("/api/site/page-edit/read", json={"url": URL}, headers=H).status_code == 403
    assert not any("page-edit/" in p for p in support.ALLOWED_GET)


def test_edit_of_another_client_is_not_found(team, db):
    staff, petr, base, gh, cid = team
    turn(petr)
    edit = offer(staff, base, db)
    own = uuid.UUID(staff.get("/api/me").json()["client"]["id"])
    other = base.replace(str(cid), str(own))
    for path, body in (("approve", {"preview_sha": edit["preview_sha"]}), ("reject", None), ("rollback", None),
                       ("check", None)):
        assert staff.post(other + "/%s/%s" % (edit["id"], path), json=body, headers=H).status_code == 404
    assert staff.get(other).json()["edits"] == []
