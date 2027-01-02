"""Учет чтения статей в счетчике Метрики включаем сами (Issue #2193, counter_reading): когда пишем, когда нет, и что
остальные настройки счетчика не меняются. Метрика подменена."""
import copy
import json
import time
from collections import Counter
from datetime import date, timedelta
from types import SimpleNamespace

import pytest
from sqlalchemy import select, update
from test_article_results import published
from test_site_setup import READ, WRITE, SiteWorld, begin, make

from echo_api import article_reading as ar
from echo_api import connections, service_hold
from echo_api import counter_reading as cr
from echo_api import site_setup as ss
from echo_api import yandex_api as ya
from echo_api.collect_budget import Budget
from echo_api.database import session_factory
from echo_api.models import ArticleReadingWeek, Connection, Site, SiteSetup, SiteSetupOp, now
from echo_api.yandex_api import ApiError

NUM = 555001
LD = '<script type="application/ld+json">{"@type": "BlogPosting"}</script>'
MICRO = '<div itemscope itemtype="https://schema.org/Article"></div>'
OG = '<meta content="article" property="og:type">'


class Metrika:
    """Счетчик, который хранит настройки и принимает PUT. wipe: что запись портит; words: как Метрика пишет слова."""

    def __init__(self, on=False, schema="microdata", site="example.ru", words=("microdata", "JSON_LD", "opengraph")):
        self.counter = {"id": NUM, "name": "Кухни", "site2": {"site": site}, "permission": "own",
                        "goals": [{"id": 1}, {"id": 2}], "mirrors2": [{"site": "m.example.ru"}],
                        "publisher_options": {"enabled": on, "schema": schema, "schema_options": list(words)}}
        self.puts, self.wipe, self.errors, self.read_errors = [], (), [], []
        self.deaf, self.drop = False, ()

    def metrika_reading_settings(self, token, counter_id):
        if self.puts and self.read_errors:
            raise self.read_errors.pop(0)
        c = copy.deepcopy(self.counter)
        c["goals"].reverse()  # порядок целей в ответе ничего не значит
        self.counter["goals"].reverse()
        p = c["publisher_options"]
        return {"counter": c, "on": p.get("enabled"), "schema": p["schema"].lower(), "options": p["schema_options"]}

    def metrika_update_counter(self, token, counter_id, fields):
        self.puts.append(fields)
        if self.errors:
            raise self.errors.pop(0)
        if self.deaf:
            return
        for k, v in fields.items():
            self.counter[k] = {**self.counter[k], **v} if k == "publisher_options" else copy.deepcopy(v)
        for k in self.wipe if len(self.puts) == 1 else ():
            self.counter[k] = []
        for k in self.drop if len(self.puts) == 1 else ():
            del self.counter[k]


@pytest.fixture(autouse=True)
def write_on(monkeypatch):
    monkeypatch.setenv("ECHO_METRIKA_WRITE", "on")


def client(db, slug="kuhni", actions=(ss.READING,), **kw):
    world = SiteWorld()
    cid, uid = make(db, world, slug, **kw)
    db.execute(update(Site).where(Site.client_id == cid).values(metrika_counter_id=NUM))
    db.commit()
    if actions:
        begin(db, cid, uid, actions=list(actions))
    return cid


def site_name(db, cid):
    return ya.host_of(db.scalar(select(Site.url).where(Site.client_id == cid)))


def ensure(db, cid, api, page=LD, status=200, hosted=()):
    asked = []

    def fetch(url, limit):
        asked.append(url)
        return SimpleNamespace(status=status, text=page)

    out = cr.ensure(session_factory(), cid, api, "T", str(NUM), "https://%s/blog/a/" % site_name(db, cid),
                    frozenset(hosted), Budget(240), fetch)
    db.expire_all()
    assert bool(asked) is not bool(hosted)
    return out


def ops(db, cid):
    return db.scalars(select(SiteSetupOp).where(SiteSetupOp.client_id == cid).order_by(SiteSetupOp.created_at)).all()


def metrika(db, cid, **kw):
    return Metrika(site=site_name(db, cid), **kw)


@pytest.mark.parametrize("on, schema", [(False, "json_ld"), (True, "microdata")])
def test_turns_on_reading_with_the_markup_of_the_page(db, on, schema):
    cid = client(db)
    api = metrika(db, cid, on=on, schema=schema)
    before = copy.deepcopy({k: v for k, v in api.counter.items() if k != "publisher_options"})
    assert ensure(db, cid, api) == "changed"
    assert api.puts == [{"publisher_options": {"enabled": True, "schema": "JSON_LD"}}]  # слово в написании Метрики
    assert {k: v for k, v in api.counter.items() if k != "publisher_options"} == before
    op, = ops(db, cid)
    assert (op.action, op.status, op.resource, op.error) == (ss.READING, "done", str(NUM), None)
    assert ensure(db, cid, api) == "ready" and len(api.puts) == 1


@pytest.mark.parametrize("page, kinds", [(LD, ("json_ld",)), (MICRO, ("microdata",)), (OG, ("opengraph",)),
                                         (OG + MICRO + LD, ("json_ld", "microdata", "opengraph")),
                                         ('<script type="application/ld+json">{"@type": "WebPage"}</script>', ()),
                                         ('<meta property="og:type" content="website">', ()), ("<p>", ())])
def test_markup_is_read_from_the_page(page, kinds):
    assert cr.markup(page) == kinds


def test_broken_page_does_not_slow_the_night():
    started = time.monotonic()
    assert cr.markup("<meta property=og:type " * 20000) == ()
    assert time.monotonic() - started < 5


@pytest.mark.parametrize("site2, site", [("x", 5), (None, None), ({"site": 7}, None)])
def test_odd_site_of_the_counter_is_not_ours(db, site2, site):
    cid = client(db)
    api = metrika(db, cid)
    api.counter.update(site2=site2, site=site)
    assert ensure(db, cid, api) == "other_address" and api.puts == []


def test_own_choice_that_fits_the_page_is_kept(db):
    cid = client(db)
    api = metrika(db, cid, on=True, schema="opengraph")
    assert ensure(db, cid, api, page=OG + LD) == "ready" and api.puts == []


def test_our_blog_is_json_ld_without_reading_the_page(db):
    cid = client(db)
    api = metrika(db, cid)
    assert ensure(db, cid, api, hosted=[site_name(db, cid)]) == "changed"


@pytest.mark.parametrize("page, status, want", [("<p>", 200, "no_markup"), (LD, 503, "page_unread")])
def test_unknown_markup_changes_nothing(db, page, status, want):
    cid = client(db)
    api = metrika(db, cid)
    assert ensure(db, cid, api, page=page, status=status) == want and api.puts == [] and ops(db, cid) == []


def test_foreign_counter_and_missing_field_are_not_touched(db):
    cid = client(db)
    api = Metrika(site="other.ru")
    assert ensure(db, cid, api) == "other_address"
    api = metrika(db, cid)
    api.counter["publisher_options"]["enabled"] = None
    assert ensure(db, cid, api) == "unknown" and api.puts == []


# ---- согласие и право ---------------------------------------------------------------------------------------------

def test_without_the_named_consent_nothing_is_written(db):
    cid = client(db, actions=("counter_create",))  # прежнее согласие: только создать счетчик
    api = metrika(db, cid)
    assert ensure(db, cid, api) == "no_consent"
    other = client(db, "okna", actions=())
    assert ensure(db, other, metrika(db, other)) == "no_consent"
    assert api.puts == [] and ops(db, cid) == []


def test_without_the_right_or_the_switch_nothing_is_written(db, monkeypatch):
    cid = client(db, scope=READ)
    api = metrika(db, cid)
    assert ensure(db, cid, api) == "no_grant"
    good = client(db, "okna")
    monkeypatch.setenv("ECHO_METRIKA_WRITE", "off")
    assert ensure(db, good, metrika(db, good)) == "no_grant" and api.puts == []


def test_held_client_is_not_written(db, monkeypatch):
    cid = client(db)
    monkeypatch.setattr(service_hold, "is_held", lambda *a: True)
    api = metrika(db, cid)
    assert ensure(db, cid, api) == "no_hold" and api.puts == []


def test_link_consent_counts_only_after_the_page_named_the_setting(db):
    cid = client(db)
    setup, conn = ss.setup_of(db, cid), connections.get(db, cid)
    conn.delegated_domain = setup.host
    setup.account_mark = ss._account_mark(conn)  # сотрудник подтвердил, чей аккаунт
    said = ss.SAID[ss.READING]
    for at, want in ((None, "grant"), (said - timedelta(seconds=1), "grant"), (said, None)):
        conn.write_consent_at = at
        db.commit()
        assert ss.setting_block(db, cid, str(NUM), ss.READING) == want
    setup.account_mark = None
    db.commit()
    assert ss.setting_block(db, cid, str(NUM), ss.READING) == "consent"
    assert ss.setting_block(db, cid, "777", ss.READING) == "access"


# ---- обрыв, отказ, чужие правки -----------------------------------------------------------------------------------

def test_refusal_waits_a_week_or_a_new_click(db):
    cid = client(db)
    api = metrika(db, cid)
    api.errors = [ApiError("forbidden")]
    assert ensure(db, cid, api) == "failed_forbidden"
    op, = ops(db, cid)
    assert (op.status, op.error) == ("failed", "forbidden")
    assert ensure(db, cid, api) == "waiting" and len(api.puts) == 1
    db.execute(update(SiteSetupOp).values(created_at=now() - cr.RETRY - timedelta(minutes=1)))
    db.commit()
    assert ensure(db, cid, api) == "changed"


def test_lost_answer_is_settled_by_the_next_reading(db):
    cid = client(db)
    api = metrika(db, cid)
    api.errors = [ApiError("unavailable")]  # запись не дошла
    assert ensure(db, cid, api) == "failed_unavailable" and ops(db, cid)[0].status == "unknown"
    assert ensure(db, cid, api) == "waiting"
    assert (ops(db, cid)[0].status, ops(db, cid)[0].error) == ("failed", "not_applied")
    other = client(db, "okna")
    api = metrika(db, other)
    api.read_errors = [ApiError("unavailable")]  # запись дошла, ответа перечитывания нет
    assert ensure(db, other, api) == "failed_unavailable" and ops(db, other)[0].status == "unknown"
    assert ensure(db, other, api) == "ready" and ops(db, other)[0].status == "done" and len(api.puts) == 1


def test_lost_answer_with_other_settings_changed_is_our_fault(db):
    cid = client(db)
    api = metrika(db, cid)
    api.wipe, api.read_errors = ("goals",), [ApiError("unavailable")]
    assert ensure(db, cid, api) == "failed_unavailable"
    assert ensure(db, cid, api) == cr.SIDE and ops(db, cid)[0].error == cr.SIDE


def test_person_changed_it_back_and_we_do_not_argue(db):
    cid = client(db)
    api = metrika(db, cid)
    assert ensure(db, cid, api) == "changed"
    api.counter["publisher_options"]["enabled"] = False
    assert ensure(db, cid, api) == "changed_since" and len(api.puts) == 1


def test_accepted_but_not_applied_is_a_failure(db):
    cid = client(db)
    api = metrika(db, cid)
    api.deaf = True
    assert ensure(db, cid, api) == "failed_not_applied" and ops(db, cid)[0].status == "failed"


@pytest.mark.parametrize("back", [True, False])
def test_touched_settings_are_restored_and_everyone_stops(db, back, monkeypatch):
    cid, other = client(db), client(db, "okna")
    api = metrika(db, cid)
    api.wipe = ("goals", "mirrors2")
    if not back:
        put = api.metrika_update_counter

        def once(token, number, fields):
            if api.puts:
                raise ApiError("unavailable")
            put(token, number, fields)
        api.metrika_update_counter = once
    assert ensure(db, cid, api) == cr.SIDE
    op, = ops(db, cid)
    assert (op.status, op.error, op.before["changed"], op.before["restored"]) == (
        "failed", cr.SIDE, ["goals", "mirrors2"], back)
    assert bool(api.counter["goals"]) is back and ("values" in op.before) is not back
    second = metrika(db, other)
    assert ensure(db, other, second) == "stopped" and second.puts == []
    for word in (cr.SIDE, "stopped"):
        assert ar.failed(Counter({"setting_" + word: 1}))
    assert all(not {"permission"} & set(fields) for fields in api.puts)  # право это ответ Метрики, а не настройка
    monkeypatch.setattr(cr, "SIDE_SINCE", now() + timedelta(seconds=1))  # человек разобрал и снял остановку
    assert ensure(db, other, second) == "changed"


def test_setting_gone_from_the_answer_is_a_change_too(db):
    cid = client(db)
    api = metrika(db, cid)
    api.drop = ("mirrors2",)
    assert ensure(db, cid, api) == cr.SIDE and ops(db, cid)[0].before["changed"] == ["mirrors2"]
    assert api.counter["mirrors2"] == [{"site": "m.example.ru"}]


def test_new_click_does_not_wait_for_a_week(db):
    cid = client(db)
    api = metrika(db, cid)
    api.errors = [ApiError("forbidden")]
    ensure(db, cid, api)
    assert ensure(db, cid, api) == "waiting"
    ss.setup_of(db, cid).consent_at = now()
    db.commit()
    assert ensure(db, cid, api) == "changed"


def test_unknown_write_to_the_previous_counter_is_not_this_one(db):
    cid = client(db)
    api = metrika(db, cid)
    api.errors = [ApiError("unavailable")]
    ensure(db, cid, api)
    db.execute(update(SiteSetupOp).values(resource="777"))
    db.commit()
    api.counter["publisher_options"].update(enabled=True, schema="JSON_LD")
    assert ensure(db, cid, api) == "ready"
    assert (ops(db, cid)[0].status, ops(db, cid)[0].error) == ("failed", "not_applied")


def test_restored_database_and_changed_address_forbid_writing(db, monkeypatch):
    cid = client(db)
    assert ss.setting_block(db, cid, str(NUM), ss.READING) is None
    with monkeypatch.context() as m:
        m.setattr(ss.restore_guard, "outbound_block", lambda *a: "restore_hold")
        assert ss.setting_block(db, cid, str(NUM), ss.READING) == "hold"
    db.execute(update(Site).where(Site.client_id == cid).values(url="https://drugoy.ru"))
    db.commit()
    db.expire_all()
    assert ss.setting_block(db, cid, str(NUM), ss.READING) == "consent"


def test_reading_state_of_another_project_with_the_same_counter_is_not_ours(db):
    cid, other = client(db, actions=()), client(db, "okna", actions=())
    db.add(ArticleReadingWeek(client_id=other, week_start=date(2026, 12, 21), subject=str(NUM), status="error",
                              error=ar.CONTENT_OFF, attempted_at=now()))
    db.commit()
    assert ss._reading_off(db, other, NUM) and not ss._reading_off(db, cid, NUM)


# ---- ночной сбор и карточка ----------------------------------------------------------------------------------------

class Nightly(Metrika):
    def metrika_counter_settings(self, token, counter_id):
        return {"tz": "Europe/Moscow", "publisher": self.counter["publisher_options"]["enabled"]}

    def metrika_reading(self, *a, **kw):
        raise ApiError("bad_response", detail="http_bad_request")

    def metrika_reading_on(self, *a):
        return False


def night(db, cid, api, page=LD):
    gateway = SimpleNamespace()
    db.execute(update(ArticleReadingWeek).values(attempted_at=now() - timedelta(days=2)))
    db.commit()
    out = ar.collect_client(session_factory(), cid, (gateway, api), Budget(240), date(2026, 12, 30),
                            lambda url, limit: SimpleNamespace(status=200, text=page))
    db.expire_all()
    return out, db.scalars(select(ArticleReadingWeek.error).where(ArticleReadingWeek.client_id == cid)).all()


def test_night_fixes_the_counter_and_then_waits_for_readers(db):
    cid = client(db)
    host = site_name(db, cid)
    published(db, cid, "a1", date(2026, 12, 8), url="https://%s/blog/a/" % host)
    api = Nightly(site=host)
    counts, errors = night(db, cid, api)
    assert counts["setting_changed"] == 1 and errors == [ar.CONTENT_WAIT] and not ar.failed(counts)
    counts, errors = night(db, cid, api)
    assert counts["setting_ready"] == 1 and errors == [ar.CONTENT_WAIT] and len(api.puts) == 1


def test_night_without_consent_leaves_content_off_and_the_card_offers_it(db):
    cid = client(db, actions=("webmaster_add",))
    host = site_name(db, cid)
    published(db, cid, "a1", date(2026, 12, 8), url="https://%s/blog/a/" % host)
    offered = lambda: ss.READING in [a["code"] for a in ss.view(db, cid)["offer"]["actions"]]  # noqa: E731
    assert not offered()
    counts, errors = night(db, cid, Nightly(site=host))
    assert counts["setting_no_consent"] == 1 and errors == [ar.CONTENT_OFF] and offered()


def test_counter_with_numbers_is_not_checked(db):
    cid = client(db)
    host = site_name(db, cid)
    published(db, cid, "a1", date(2026, 12, 8), url="https://%s/blog/a/" % host)
    db.add(ArticleReadingWeek(client_id=cid, week_start=date(2026, 12, 7), subject=str(NUM), status="ok", rows_total=3,
                              articles=1, pages_fp="x", attempted_at=now(), fetched_at=now()))
    db.commit()
    api = Nightly(site=host)
    counts, _ = night(db, cid, api)
    assert not [k for k in counts if k.startswith("setting_")] and api.puts == []


@pytest.mark.parametrize("old, new", [(ar.CONTENT_OFF, ar.CONTENT_WAIT), (ar.CONTENT_WAIT, ar.CONTENT_OFF)])
def test_last_check_explains_why_there_are_no_numbers(old, new):
    items = [{"state": "error", "error": e, "markup": "external", "week_start": "2026-12-14", "tz": None}
             for e in (old, new)]
    assert ar._body(items, {}, [1, 2], None)["reason"] == new


def test_new_counter_consent_covers_reading(db):
    cid = client(db, actions=())
    db.execute(update(Site).where(Site.client_id == cid).values(metrika_counter_id=None))
    db.commit()
    codes = [a["code"] for a in ss.view(db, cid)["offer"]["actions"]]
    assert codes[:3] == ["counter_create", ss.READING, ss.GOALS]


def test_setup_asks_for_the_right_only_when_reading_is_off(db):
    world = SiteWorld()
    cid, uid = make(db, world, scope=READ)
    db.execute(update(Site).where(Site.client_id == cid).values(metrika_counter_id=NUM))
    db.commit()
    begin(db, cid, uid, actions=["webmaster_add"])
    db.add(ArticleReadingWeek(client_id=cid, week_start=date(2026, 12, 21), subject=str(NUM), status="error",
                              error=ar.CONTENT_OFF, attempted_at=now()))
    db.commit()
    ss.run(cid, world)
    db.expire_all()
    assert "grant_counter_reading" not in [n["code"] for n in ss.setup_of(db, cid).needs]  # об этом не просили
    db.query(ArticleReadingWeek).delete()
    db.commit()
    begin(db, cid, uid, actions=[ss.READING])
    asks = lambda: "grant_counter_reading" in [n["code"] for n in ss.setup_of(db, cid).needs]  # noqa: E731
    ss.run(cid, world)
    db.expire_all()
    assert not asks()
    db.add(ArticleReadingWeek(client_id=cid, week_start=date(2026, 12, 21), subject=str(NUM), status="error",
                              error=ar.CONTENT_OFF, attempted_at=now()))
    db.execute(update(SiteSetup).values(next_at=now()))
    db.commit()
    ss.run(cid, world)
    db.expire_all()
    assert asks()
    db.execute(update(Connection).values(scopes=WRITE))
    db.execute(update(SiteSetup).values(next_at=now()))
    db.commit()
    ss.run(cid, world)
    db.expire_all()
    assert not asks()


# ---- вызовы Метрики ------------------------------------------------------------------------------------------------

def api_with(answers):
    seen = []

    def opener(method, url, headers, body=None):
        seen.append((method, url, body))
        return answers.pop(0)
    return ya.YandexApi(request=opener), seen


def test_settings_and_update_requests():
    body = {"counter": {"id": NUM, "publisher_options": {"enabled": True, "schema": "JSON_LD",
                                                         "schema_options": ["JSON_LD", 5]}}}
    api, seen = api_with([(200, body), (200, {}), (403, {}), (400, {}), (200, {"counter": {"id": 1}})])
    got = api.metrika_reading_settings("T", NUM)
    assert (got["on"], got["schema"], got["options"]) == (True, "json_ld", ["JSON_LD"])
    api.metrika_update_counter("T", NUM, {"name": "x"})
    assert seen[1][:2] == ("PUT", "https://api-metrika.yandex.net/management/v1/counter/%d" % NUM)
    assert json.loads(json.dumps(seen[1][2])) == {"counter": {"name": "x"}}
    for code in ("forbidden", "rejected"):
        with pytest.raises(ApiError) as e:
            api.metrika_update_counter("T", NUM, {"name": "x"})
        assert e.value.code == code
    with pytest.raises(ApiError) as e:
        api.metrika_reading_settings("T", NUM)
    assert e.value.code == "bad_response"
