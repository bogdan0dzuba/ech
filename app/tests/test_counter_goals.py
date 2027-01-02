"""Цели-заявки в счетчике Метрики создаем сами (Issue #2233, counter_goals): когда пишем, когда нет, и что чужие цели
не трогаем. Прогон настоящий (`metrika_collect.collect_client`), Метрика подменена на уровне HTTP-запроса."""
from collections import Counter
from datetime import date, timedelta

import pytest
from sqlalchemy import select, update
from test_article_results import published
from test_metrika_collect import World
from test_site_setup import READ, WRITE, Gateway, SiteWorld, begin, codes, go, make

from echo_api import (
    account_limit,
    article_contribution,
    connections,
    fresh_numbers,
    lead_goals,
    metric_days,
    metrika_collect,
    service_hold,
)
from echo_api import counter_goals as cg
from echo_api import site_setup as ss
from echo_api import yandex_oauth as y
from echo_api.collect_budget import Budget
from echo_api.database import session_factory
from echo_api.models import ArticleWindow, Connection, Site, SiteMetric, SiteSetupOp, SiteTrafficDay, now
from echo_api.yandex_api import ApiError, YandexApi, host_of

NUM = 555001
FORM, CHAT, PHONE = ({"id": 1, "name": "Форма", "type": "form", "goal_source": "auto", "conditions": []},
                     {"id": 2, "name": "Чат", "type": "messenger", "conditions": []},
                     {"id": 3, "name": "Телефон", "type": "phone", "conditions": []})


class Metrika(World):
    """Счетчик, который принимает новые цели. lose: ответ потерян после записи, drop: до нее; hide: список без новых."""

    def __init__(self, token="tok-kuhni", goals=(), site="client.example", reaches=None):
        super().__init__()
        self.add(NUM, token, goals, visits=40, reaches={**dict.fromkeys(range(1, 20), 0), **(reaches or {})})
        self.site, self.posts, self.errors, self.lose, self.drop, self.hide = site, [], [], 0, 0, False

    @property
    def goals(self):
        return self.counters[NUM]["goals"]

    def request(self, method, url, headers, body=None):
        if method == "POST":
            assert url.endswith("/management/v1/counter/%d/goals" % NUM) and set(body) == {"goal"}
            self.posts.append(body["goal"])
            if self.errors:
                bad = self.errors.pop(0)
                if isinstance(bad, str):
                    raise ApiError(bad)
                return bad, {}
            if self.drop:
                self.drop -= 1
                raise ApiError("unavailable")
            new = {"id": 10 + len(self.goals), "status": "Active", "goal_source": "user", **body["goal"]}
            self.goals.append(new)
            if self.lose:
                self.lose -= 1
                raise ApiError("unavailable")
            return 200, {"goal": new}
        status, data = super().request(method, url, headers, body)
        if status == 200 and "counter" in data:
            data["counter"]["site2"]["site"] = self.site
        if self.hide and "goals" in data:
            data["goals"] = []
        return status, data


@pytest.fixture(autouse=True)
def write_on(monkeypatch):
    monkeypatch.setenv("ECHO_METRIKA_WRITE", "on")


def client(db, actions=(ss.GOALS,), world=None, **kw):
    cid, uid = make(db, world or SiteWorld(), **kw)
    db.execute(update(Site).where(Site.client_id == cid).values(metrika_counter_id=NUM))
    db.commit()
    if actions:
        begin(db, cid, uid, actions=list(actions))
    return cid


def collect(db, cid, metrika, api=None):
    notes = Counter()
    out = metrika_collect.collect_client(session_factory(), Gateway(), api or metrika.api(), cid, notes=notes)
    db.expire_all()
    return out, {k: n for k, n in notes.items() if k.startswith("goals_")}


def ops(db, cid):
    return db.scalars(select(SiteSetupOp).where(SiteSetupOp.client_id == cid).order_by(SiteSetupOp.created_at)).all()


def site(db, cid):
    return db.scalar(select(Site).where(Site.client_id == cid).execution_options(populate_existing=True))


def numbers(db, cid):
    return db.get(SiteMetric, (cid, "goals"), populate_existing=True).data


def older(db, **kw):
    db.execute(update(SiteSetupOp).values(created_at=now() - timedelta(**kw)))
    db.commit()


@pytest.mark.parametrize("goals", [[], [PHONE]])
def test_counter_without_lead_goals_gets_both_and_counts_them_at_once(db, goals):
    cid, m = client(db), Metrika(goals=goals, reaches={10 + len(goals): 3, 11 + len(goals): 2})
    assert collect(db, cid, m) == ("ok", {"goals_created": 2})
    assert numbers(db, cid)["leads"] == 5
    assert [g["type"] for g in m.posts] == ["form", "messenger"] and m.goals[:len(goals)] == goals
    assert [(o.status, o.resource, o.after["type"]) for o in ops(db, cid)] == [
        ("done", str(NUM), "form"), ("done", str(NUM), "messenger")]
    assert lead_goals.state(site(db, cid)) == "auto"
    assert lead_goals.chosen(site(db, cid)) == [g["id"] for g in m.goals[len(goals):]]
    assert collect(db, cid, m) == ("ok", {}) and len(m.posts) == 2


def test_no_leads_before_the_goal_existed_is_not_zero(db):
    """Окно отчета целиком или частью до создания целей: «нет данных», пока нет заявки или окно не стало полным."""
    cid, m = client(db), Metrika()
    collect(db, cid, m)
    assert len(lead_goals.chosen(site(db, cid))) == 2
    for days, leads in ((0, None), (30, None), (32, 0)):  # окно 28 дней кончается 3 дня назад
        older(db, days=days)
        collect(db, cid, m)
        assert numbers(db, cid)["leads"] == leads and numbers(db, cid)["visits"] == 40, days
        stored = set(db.scalars(select(SiteTrafficDay.leads).where(SiteTrafficDay.client_id == cid)))
        assert stored == {leads}, days


def test_goal_found_after_a_lost_answer_keeps_its_number(db):
    cid, m = client(db), Metrika()
    m.lose = 1
    collect(db, cid, m)
    collect(db, cid, m)
    assert [o.after["goal"] for o in ops(db, cid)] == [str(g["id"]) for g in m.goals]


def test_days_of_our_goal_are_counted_from_its_birth(db):
    cid, m = client(db), Metrika()
    collect(db, cid, m)
    ids = [g["id"] for g in m.goals]
    ops(db, cid)[0].created_at = now() - timedelta(days=5)  # вторую цель создали позже: считаем от нее
    db.commit()
    born = ops(db, cid)[-1].created_at.astimezone(ss.MSK).date()
    assert cg.counts_from(db, cid, str(NUM), ids) == born + timedelta(days=1)
    assert cg.counts_from(db, cid, str(NUM), [3]) == cg.counts_from(db, cid, "777", ids) == date.min


def test_too_many_goals_of_a_person_are_still_his(db):
    many = [{"id": i, "name": "f", "type": "form", "conditions": [{"type": "form", "url": str(i)}]}
            for i in range(20, 42)]
    cid, m = client(db), Metrika(goals=many)
    assert collect(db, cid, m) == ("ok", {}) and m.posts == [] and lead_goals.state(site(db, cid)) == "unclear"


def test_api_that_remembers_answers_reads_the_new_goals(db):
    """Ночной сбор помнит ответы Метрики: после создания список целей обязан прочитаться заново."""
    cid, m = client(db), Metrika()
    api = account_limit.AccountApi(account_limit.AccountLimits({cid: "a"}), request=m.request)
    api.begin(cid)
    assert collect(db, cid, m, api) == ("ok", {"goals_created": 2})
    assert len(lead_goals.chosen(site(db, cid))) == 2


@pytest.mark.parametrize("goal", [FORM, CHAT, {**FORM, "type": "contact_data_sent"}, {**FORM, "type": "call"}])
def test_counter_that_already_counts_leads_is_not_touched(db, goal):
    cid, m = client(db), Metrika(goals=[goal])
    assert collect(db, cid, m) == ("ok", {}) and m.posts == [] and ops(db, cid) == []


def test_goal_switched_off_by_a_person_is_not_made_again(db):
    cid, m = client(db), Metrika(goals=[{**FORM, "status": "Deleted"}])
    assert collect(db, cid, m) == ("ok", {"goals_created": 1})
    assert [g["type"] for g in m.posts] == ["messenger"]


def test_goal_removed_by_a_person_is_not_made_again(db):
    cid, m = client(db), Metrika()
    collect(db, cid, m)
    m.goals.clear()
    older(db, days=30)
    assert collect(db, cid, m) == ("ok", {}) and len(m.posts) == 2
    assert lead_goals.state(site(db, cid)) == "no_goals"


def test_new_counter_gets_its_own_goals(db):
    cid, m = client(db), Metrika()
    collect(db, cid, m)
    db.execute(update(SiteSetupOp).values(resource="777"))  # прежний счетчик
    db.commit()
    m.goals.clear()
    assert collect(db, cid, m)[1] == {"goals_created": 2}


@pytest.mark.parametrize("ids", [[3], []])
def test_choice_of_a_person_stops_us(db, ids):
    cid, m = client(db), Metrika(goals=[PHONE])
    row = site(db, cid)
    lead_goals.save(row, ids)
    db.commit()
    assert collect(db, cid, m) == ("ok", {}) and m.posts == []


def test_choice_made_during_the_run_stops_us(db):
    cid, m = client(db), Metrika(goals=[PHONE])
    lead_goals.save(site(db, cid), [3])
    db.commit()
    assert cg.ensure(session_factory(), cid, m.api(), "tok-kuhni", NUM, [], None) == ["by_human"] * 2 and m.posts == []


# ---- согласие и право ---------------------------------------------------------------------------------------------

def test_earlier_consent_does_not_cover_goals(db):
    cid, m = client(db, actions=("counter_create", ss.READING)), Metrika()
    assert collect(db, cid, m) == ("ok", {"goals_no_consent": 1}) and m.posts == [] and ops(db, cid) == []


def test_without_the_right_or_the_switch_nothing_is_written(db, monkeypatch):
    cid, m = client(db, scope=READ), Metrika()
    assert collect(db, cid, m) == ("ok", {"goals_no_grant": 1})
    db.execute(update(Connection).values(scopes=WRITE))
    db.commit()
    monkeypatch.setenv("ECHO_METRIKA_WRITE", "off")
    assert collect(db, cid, m) == ("ok", {"goals_no_grant": 1}) and m.posts == []


def test_held_client_is_not_written(db, monkeypatch):
    cid, m = client(db), Metrika()
    monkeypatch.setattr(service_hold, "is_held", lambda *a: True)
    assert cg.ensure(session_factory(), cid, m.api(), "tok-kuhni", NUM, [], None) == ["no_hold"] and m.posts == []


def test_counter_of_another_site_is_not_written(db):
    cid, m = client(db), Metrika(site="other.example")
    assert collect(db, cid, m) == ("ok", {"goals_other_address": 1}) and m.posts == []


def test_link_consent_counts_only_after_the_page_named_goals(db):
    cid = client(db)
    setup, conn = ss.setup_of(db, cid), connections.get(db, cid)
    conn.delegated_domain, setup.account_mark = setup.host, ss._account_mark(conn)
    said = ss.SAID[ss.GOALS]
    assert said > ss.SAID[ss.READING]
    for at, want in ((None, "grant"), (said - timedelta(seconds=1), "grant"), (said, None)):
        conn.write_consent_at = at
        db.commit()
        assert ss.setting_block(db, cid, str(NUM), ss.GOALS) == want


# ---- отказ и обрыв ------------------------------------------------------------------------------------------------

def test_refusal_is_repeated_in_a_week_and_numbers_are_still_collected(db):
    cid, m = client(db), Metrika()
    m.errors = [403, 403]
    assert collect(db, cid, m) == ("ok", {"goals_failed_forbidden": 1}) and len(m.posts) == 1
    assert [(o.status, o.error) for o in ops(db, cid)] == [("failed", "forbidden")]
    assert collect(db, cid, m) == ("ok", {"goals_waiting": 1, "goals_failed_forbidden": 1})
    assert collect(db, cid, m) == ("ok", {"goals_waiting": 2}) and len(m.posts) == 2
    older(db, days=8)
    assert collect(db, cid, m)[1] == {"goals_created": 2}


def test_goal_that_metrika_does_not_accept_does_not_stop_the_other(db):
    cid, m = client(db), Metrika()
    m.errors = [400]
    assert collect(db, cid, m)[1] == {"goals_failed_rejected": 1, "goals_created": 1}
    assert [g["type"] for g in m.goals] == ["messenger"] and lead_goals.state(site(db, cid)) == "auto"


def test_refusal_is_forgotten_after_a_new_click(db):
    cid, m = client(db), Metrika()
    m.errors = [403]
    collect(db, cid, m)
    begin(db, cid, db.scalar(select(Connection).where(Connection.client_id == cid)).created_by, actions=[ss.GOALS])
    assert collect(db, cid, m)[1] == {"goals_created": 2}


def test_busy_metrika_is_asked_again_next_time(db):
    cid, m = client(db), Metrika()
    m.errors = ["rate_limited"]
    assert collect(db, cid, m) == ("ok", {"goals_failed_rate_limited": 1}) and len(m.posts) == 1
    assert collect(db, cid, m)[1] == {"goals_created": 2}


def test_lost_answer_about_another_counter_is_not_taken_for_done(db):
    cid, m = client(db), Metrika(goals=[FORM])
    setup = ss.setup_of(db, cid)
    db.add(SiteSetupOp(client_id=cid, site_id=setup.site_id, host=setup.host, action=ss.GOALS, status="unknown",
                       resource="777", before={}, after={"type": "form"}, actor_role="client"))
    db.commit()
    collect(db, cid, m)
    assert [(o.status, o.error) for o in ops(db, cid)] == [("failed", "not_applied")] and m.posts == []


def test_refusal_is_forgotten_after_new_access(db):
    cid, m = client(db), Metrika()
    m.errors = [403]
    collect(db, cid, m)
    user = db.scalar(select(Connection).where(Connection.client_id == cid)).created_by
    connections.save_tokens(db, cid, user, "ya-kuhni", y.Tokens("tok-kuhni", "ref", 9999999999, WRITE))
    db.expire_all()
    assert collect(db, cid, m)[1] == {"goals_created": 2}


def test_answer_lost_after_the_goal_appeared_does_not_double_it(db):
    cid, m = client(db), Metrika()
    m.lose = 1
    assert collect(db, cid, m)[1] == {"goals_failed_unavailable": 1} and ops(db, cid)[0].status == "unknown"
    assert collect(db, cid, m)[1] == {"goals_created": 1}
    assert [g["type"] for g in m.goals] == ["form", "messenger"] and {o.status for o in ops(db, cid)} == {"done"}


def test_answer_lost_before_the_goal_appeared_waits_and_then_repeats(db):
    cid, m = client(db), Metrika()
    m.drop = 1
    collect(db, cid, m)
    assert collect(db, cid, m)[1] == {"goals_waiting": 1} and len(m.posts) == 1  # список мог еще не обновиться
    older(db, minutes=20)
    collect(db, cid, m)
    assert ops(db, cid)[0].status == "failed" and ops(db, cid)[0].error == "not_applied"
    older(db, days=8)
    collect(db, cid, m)
    assert [g["type"] for g in m.goals].count("form") == 1


def test_list_that_lags_behind_does_not_make_goals_again(db):
    cid, m = client(db), Metrika()
    m.hide = True
    assert collect(db, cid, m)[1] == {"goals_created": 2}
    assert collect(db, cid, m)[1] == {} and len(m.posts) == 2
    m.hide = False
    collect(db, cid, m)
    assert len(lead_goals.chosen(site(db, cid))) == 2


@pytest.mark.parametrize("answer", [{}, {"goal": {}}, {"goal": {"id": "x"}}, []])
def test_unclear_answer_is_an_unknown_outcome(answer):
    with pytest.raises(ApiError) as e:
        YandexApi(request=lambda *a: (200, answer)).metrika_create_goal("T", 7, cg.GOALS[cg.FORM])
    assert e.value.code == "bad_response" and e.value.code not in cg.CERTAIN


# ---- карточка «Настройка сайта» -----------------------------------------------------------------------------------

def test_card_offers_goals_and_asks_for_the_right_only_when_they_are_missing(db):
    world = SiteWorld()
    cid = client(db, actions=("webmaster_add",), world=world, scope=READ)
    offered = lambda: ss.GOALS in [a["code"] for a in ss.view(db, cid)["offer"]["actions"]]  # noqa: E731
    assert not offered()
    m = Metrika()
    collect(db, cid, m)
    assert offered()
    user = db.scalar(select(Connection).where(Connection.client_id == cid)).created_by
    begin(db, cid, user, actions=[ss.READING])
    go(db, cid, world)
    assert "grant_counter_goals" not in codes(db, cid)  # об этом не просили
    setup = ss.setup_of(db, cid)
    was, setup.needs = setup.needs, [{"code": ss.OTHER_ADDRESS}]
    db.commit()
    assert not offered()  # счетчик чужой: целей в нем не заводим
    ss.setup_of(db, cid).needs = was
    db.commit()
    begin(db, cid, user, actions=[ss.GOALS])
    go(db, cid, world)
    assert "grant_counter_goals" in codes(db, cid)
    db.execute(update(Connection).values(scopes=WRITE))
    db.commit()
    go(db, cid, world)
    assert "grant_counter_goals" not in codes(db, cid)
    collect(db, cid, m)
    assert len(m.goals) == 2 and not offered()
    m.goals.clear()  # удалил человек: больше не предлагаем и права не просим
    collect(db, cid, m)
    assert lead_goals.state(site(db, cid)) == "no_goals" and not offered()


def test_card_offers_goals_before_the_counter_was_looked_at(db):
    cid = client(db, actions=())
    assert ss.GOALS in [a["code"] for a in ss.view(db, cid)["offer"]["actions"]]


def test_site_host_is_the_host_of_the_setup(db):
    cid = client(db)
    assert cg._host(session_factory(), cid) == host_of(site(db, cid).url)


# ---- ноль до создания цели в других числах ------------------------------------------------------------------------

def our_goal(db, days_ago):
    """Клиент, у которого цель 10 создали мы days_ago дней назад и взяли в заявки."""
    cid = client(db)
    setup, row = ss.setup_of(db, cid), site(db, cid)
    db.add(SiteSetupOp(client_id=cid, site_id=setup.site_id, host=setup.host, action=ss.GOALS, status="done",
                       resource=str(NUM), before={}, after={"type": "form", "goal": "10"}, actor_role="client",
                       created_at=now() - timedelta(days=days_ago)))
    lead_goals.refresh_auto(row, [{"id": 10, "name": "", "type": "form", "status": "", "source": "user",
                                   "targets": []}])
    db.commit()
    return cid


def test_last_days_take_zero_only_after_the_goal_was_born(db, monkeypatch):
    cid, seen = our_goal(db, 2), {}
    monkeypatch.setattr(metric_days, "_fetch", lambda *a, **kw: seen.update(kw) or {})
    fresh_numbers.collect_client(session_factory(), cid, (None, None), None, Budget(60))
    assert seen["zeros_from"] == (now() - timedelta(days=2)).astimezone(ss.MSK).date() + timedelta(days=1)


@pytest.mark.parametrize("days_ago, leads, kept", [(2, 0, None), (2, 1, 1), (200, 0, 0)])
def test_articles_take_zero_only_after_the_goal_was_born(db, monkeypatch, days_ago, leads, kept):
    cid = our_goal(db, days_ago)
    published(db, cid, "a1", date(2026, 6, 1), url="https://client.example/blog/a/")
    got = {"site": {"visits": 9, "leads": leads}, "rest": {"visits": 0, "leads": 0}, "pages": {}, "leads": True,
           "leads_set": lead_goals.fingerprint([10]), "notes": []}
    monkeypatch.setattr(article_contribution, "_fetch", lambda *a: got)
    article_contribution.collect_client(session_factory(), cid, (None, None), None, Budget(60))
    row = db.scalar(select(ArticleWindow).where(ArticleWindow.client_id == cid, ArticleWindow.period == "28"))
    assert (row.site_visits, row.site_leads) == (9, kept)
