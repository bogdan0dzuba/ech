"""Правка вышедших страниц включается вместе с подключением репозитория у всех (решения 1638 и 1639): кнопку
«Разрешить» нажимать не нужно, выключатель и возврат остаются. Кнопка и ее тексты: test_page_edit, test_page_improve."""
from __future__ import annotations

from types import SimpleNamespace

import pytest
from sqlalchemy import select, update
from test_page_edit import SEEN, H, approve, fresh, make_env, propose, refused, slot
from test_page_edit import cabinet as cabinet
from test_page_improve import answer, rows, step
from test_page_improve import st as weak_st  # noqa: F401 - фикстура: подключено, страница слабая
from test_publisher import make_client
from test_site_repo_publisher import FORMAT

from echo_api import page_edit as pe
from echo_api import page_improve as pi
from echo_api import page_merge as pm
from echo_api import repo_access, repo_reach
from echo_api.models import AuditLog, Membership, PageEditSetting, RepoAccess, Site

EARLIER = "2026-12-24.1"


@pytest.fixture
def weak(weak_st):  # noqa: F811 - фикстура test_page_improve под своим именем
    return weak_st


@pytest.fixture
def st(db):
    return make_env(db, on=False)


def connected_with(e, version):
    row = e.db.scalar(select(AuditLog).where(AuditLog.client_id == e.cid, AuditLog.action == "repo.connect")
                      .order_by(AuditLog.id.desc()).limit(1))
    row.detail = {**row.detail, "consent_version": version}
    e.db.commit()


def allowed(e):
    return pe.enabled(e.db, e.site), pe.staff_allowed(e.db, e.site), pe.auto_allowed(e.db, e.site)


def reconnect(e):
    repo_access.connect(e.db, repo_access.Checker(transport=e.gh.transport()), e.cid, e.uid, SEEN["repo"],
                        "github_pat_" + "B2" * 20, consent=True, limit=False,
                        consent_version=repo_access.CONSENT_VERSION)


@pytest.mark.parametrize("version", [repo_access.CONSENT_VERSION, repo_access.APP_CONSENT_VERSION,
                                     repo_access.LINK_CONSENT_VERSION, EARLIER, "2026-12-16.5", None])
def test_connection_turns_the_edits_on(st, version):
    connected_with(st, version)
    assert allowed(st) == (True, True, True) and st.db.get(PageEditSetting, st.site) is None
    assert repo_reach._texts_allowed(st.db, st.cid)
    v = pe.view(st.db, st.cid)
    assert (v["enabled"], v["staff"], v["auto"], v["renew"]) == (True, True, True, False)
    edit = propose(st)
    approve(st, edit)
    assert fresh(st, edit).status == "verified"


@pytest.mark.parametrize("method,version", [("token", EARLIER), ("app", "2026-12-24.2"), ("app", "2026-12-24.link1")])
def test_earlier_consent_to_the_connection_stays_valid(method, version):
    """Подтверждать новый текст прежних клиентов не просим."""
    assert repo_access.consent_valid(SimpleNamespace(method=method), version)


def test_switched_off_by_a_person_stays_off(st):
    edit = propose(st)
    pe.set_permission(st.db, client_id=st.cid, user_id=st.uid, on=False, version=None)
    assert allowed(st) == (False, False, False) and fresh(st, edit).status == "rejected"
    repo_access.revoke(st.db, st.cid, st.uid)
    st.db.commit()
    slot(st.db)
    reconnect(st)
    assert allowed(st) == (False, False, False)
    repo_access.set_format(st.db, st.cid, FORMAT, None, html_checked=True)
    pe.set_permission(st.db, client_id=st.cid, user_id=st.uid, on=True, version=pe.PERMISSION_VERSION, **SEEN)
    assert allowed(st) == (True, True, True)


@pytest.mark.parametrize("by_button", [False, True])
def test_lost_access_is_not_a_refusal_but_ends_earlier_agreements(st, by_button):
    if by_button:
        pe.set_permission(st.db, client_id=st.cid, user_id=st.uid, on=True, version=pe.PERMISSION_VERSION, **SEEN)
    st.gh.mergeable_state = "blocked"
    edit = propose(st)
    approve(st, edit)
    assert fresh(st, edit).status == "open" and pe._still_allowed(st.db, edit)
    repo_access.revoke(st.db, st.cid, st.uid)
    st.db.commit()
    assert allowed(st) == (False, False, False)
    slot(st.db)
    reconnect(st)
    assert allowed(st) == (True, True, True) and fresh(st, edit).status == "failed"
    pe.sweep_once(st.deps)
    assert st.gh.merges == []


def test_merge_agreement_is_not_a_choice_about_edits(st):
    pm.set_permission(st.db, client_id=st.cid, user_id=st.uid, on=True, version=pm.PERMISSION_VERSION, **SEEN)
    assert allowed(st) == (True, True, True)


@pytest.mark.parametrize("fn,version", [(pm.set_permission, pm.PERMISSION_VERSION),
                                        (pe.set_permission, pe.PERMISSION_VERSION)])
def test_first_yes_does_not_stop_what_was_agreed_before(st, fn, version):
    """Правка согласована, строки разрешения еще нет: первое нажатие любой кнопки ее не обрывает."""
    edit = approve(st, propose(st))
    assert st.db.get(PageEditSetting, edit.site_id) is None
    fn(st.db, client_id=st.cid, user_id=st.uid, on=True, version=version, **SEEN)
    assert pe._still_allowed(st.db, fresh(st, edit)) and allowed(st) == (True, True, True)


def test_first_no_stops_what_was_agreed_before(st):
    edit = approve(st, propose(st))
    pe.set_permission(st.db, client_id=st.cid, user_id=st.uid, on=False, version=None)
    assert not pe._still_allowed(st.db, fresh(st, edit)) and allowed(st) == (False, False, False)
    pe.set_permission(st.db, client_id=st.cid, user_id=st.uid, on=True, version=pe.PERMISSION_VERSION, **SEEN)
    assert not pe._still_allowed(st.db, fresh(st, edit)) and allowed(st) == (True, True, True)


def test_button_of_a_previous_owner_does_not_matter(st):
    pe.set_permission(st.db, client_id=st.cid, user_id=st.uid, on=True, version=pe.PERMISSION_VERSION, **SEEN)
    st.db.execute(update(Membership).values(role="member"))
    st.db.commit()
    assert allowed(st) == (True, True, True)


def test_site_without_a_repository_is_not_turned_on(db):
    cid = make_client(db, slug="kuhni", site="https://client.example")
    site = db.scalar(select(Site.id).where(Site.client_id == cid))
    assert db.scalar(select(RepoAccess.client_id)) is None
    assert not pe.enabled(db, site) and not pe.auto_allowed(db, site)


def test_weak_page_is_improved_without_the_button(weak):
    st = weak
    st.db.query(PageEditSetting).delete()
    st.db.commit()
    assert st.cid in pi._clients(st.db)
    step(st)
    answer(st)
    step(st)
    step(st)
    assert rows(st)[0].status == "watching" and len(st.gh.merges) == 1


def test_cabinet_offers_only_to_switch_off(cabinet, db):
    web, gh, cid = cabinet
    base = "/api/site/page-edit"
    v = web.get(base).json()
    assert (v["enabled"], v["auto"], v["renew"]) == (True, True, False)
    assert web.put(base + "/permission", json={"enabled": False}, headers=H).json()["enabled"] is False
    refused("permission_off", pe.read_page, db, client_id=cid, url="https://x.example/blog/a/", deps=pe.get_deps())
