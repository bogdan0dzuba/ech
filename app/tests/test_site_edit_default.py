"""Старые записи WordPress и заголовки слабых записей: включено отметкой в плагине при подключении (решение 1639), кнопку
в кабинете нажимать не нужно. Кнопка и ее тексты: test_site_edit_old, test_page_improve_wp."""
import pytest
from sqlalchemy import select, update
from test_site_edit import PLAIN, SITE
from test_site_edit_old import NEW, OldSite, World

from echo_api import improve_wp as iw
from echo_api import site_edit as se
from echo_api import wp_credentials as wpc
from echo_api.models import Client, Membership, SiteEditEvent, SiteEditSetting
from echo_api.models import Site as SiteRow


@pytest.fixture
def w(db):
    return World(db, OldSite(), on=False)


def allowed(w):
    w.db.expire_all()
    sid = w.site.id
    return se.old_enabled(w.db, sid), se.old_allowed(w.db, sid), se.auto_allowed(w.db, sid)


ON, OFF = (True, True, True), (False, False, False)


def clients(w):
    return set(w.db.scalars(iw.clients()))


def test_mark_in_the_plugin_turns_it_on(w):
    assert allowed(w) == ON and clients(w) == {w.cid}
    assert iw.require_on(w.db, w.cid).id == w.site.id
    view = se.view(w.db, w.cid, w.site)["old"]
    assert (view["open"], view["enabled"], view["allowed"], view["auto"]) == (True, True, True, True)
    edit = w.act(se.approve, w.propose())
    assert edit.status == "verified" and w.post["title"]["raw"] == NEW


def test_without_the_mark_old_posts_stay_closed(w):
    wpc.save(w.db, w.cid, None, SITE, "echo-ai", PLAIN, wpc.CheckResult(None, can_reconcile=False))
    w.db.execute(update(Client).values(internal=True))
    w.db.commit()
    assert allowed(w) == OFF and clients(w) == set()


def test_switched_off_by_a_person_stays_off(w):
    w.allow(on=False)
    assert allowed(w) == OFF
    assert w.db.scalars(select(SiteEditEvent.action).where(SiteEditEvent.action == "old_off")).all() == ["old_off"]
    wpc.revoke(w.db, w.cid, w.owner)
    w.connect(username="echo-ai-2")
    assert allowed(w) == OFF
    w.allow()
    assert allowed(w) == ON


def test_lost_access_is_not_a_refusal_but_ends_earlier_agreements(w):
    edit = w.propose()
    w.db.execute(update(type(edit)).values(status="applying", approved_at=se.now(), approved_by=w.staff))
    w.db.commit()
    edit = w.fresh(edit)
    assert se._old_still_on(w.db, edit)
    wpc.revoke(w.db, w.cid, w.owner)
    assert allowed(w) == OFF and clients(w) == set()
    with pytest.raises(iw.pe.Refused) as r:
        iw.require_on(w.db, w.cid)
    assert r.value.code == "no_access"
    w.connect()
    assert allowed(w) == ON and not se._old_still_on(w.db, w.fresh(edit))
    assert w.db.scalars(select(SiteEditEvent.action).where(SiteEditEvent.action == "old_off")).all() == []


def test_owner_who_accepted_the_text_left(w):
    w.allow()
    w.db.execute(update(Membership).values(role="member"))
    w.db.commit()
    assert allowed(w) == ON


def test_only_the_site_the_mark_was_given_for(w):
    w.db.execute(update(SiteRow).values(url="https://drugoy.example"))
    w.db.commit()
    assert allowed(w) == OFF
    w.db.execute(update(SiteRow).values(url=SITE, engine="static"))
    w.db.commit()
    assert allowed(w) == OFF and w.db.scalar(select(SiteEditSetting.old_version)) in (None, se.NO_CHOICE)


def test_agreement_works_when_nobody_ever_touched_the_permission(w):
    """Так у всех, кто подключил сайт до решения 1639: строки разрешения нет."""
    edit = w.propose()
    w.db.query(SiteEditSetting).delete()
    w.db.commit()
    edit = w.act(se.approve, w.fresh(edit))
    assert (edit.status, w.post["title"]["raw"]) == ("verified", NEW)
