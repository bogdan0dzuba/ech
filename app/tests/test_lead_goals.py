"""Цели Метрики как заявки (Issue #603, B14.7, решение 138 предв.): выбор клиента, сброс при смене счетчика, показ."""
import threading
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient
from helpers import ORIGIN, sign_in
from sqlalchemy import select
from test_metrika_collect import World, collect, items, row, shown, view

from echo_api import lead_goals, numbers_summary
from echo_api import site_health as sh
from echo_api import yandex_oauth as y
from echo_api.main import app
from echo_api.models import AppUser, Connection, Membership, Site, now
from echo_api.yandex_api import ApiError, YandexApi, get_api

H = {"Origin": ORIGIN}
URL = "/api/site/lead-goals"


class CountersApi(YandexApi):
    """Подделка Метрики плюс список счетчиков клиента (его читает сверка при смене счетчика)."""

    def metrika_counters(self, token):
        return [{"id": 555, "name": "Основной", "site": "example.ru"},
                {"id": 556, "name": "Второй", "site": "example.ru"}]


@pytest.fixture
def world():
    w = World()
    w.api = lambda: CountersApi(request=w.request)
    app.dependency_overrides[get_api] = lambda: w.api()
    yield w


def setup_client(db, web, world, counter=555, goals=(1, 2, 3)):
    """Вход владельца (токен helpers.TOKEN) и сайт со счетчиком; в поддельной Метрике счетчик этого токена."""
    sign_in(web)
    cid = db.scalar(select(Connection.client_id))
    db.add(Site(client_id=cid, url="https://example.ru", engine="wordpress", metrika_counter_id=counter))
    db.commit()
    world.add(counter, "SECRET-ACCESS-TOKEN-123", goals=list(goals), visits=300, reaches={g: g for g in goals})
    return cid


def site_of(db, cid):
    db.expire_all()
    return db.scalar(select(Site).where(Site.client_id == cid))


def post_list(web, db=None):
    if db is not None:  # слот поиска у клиента один на 15 секунд: тест, которому нужен второй запрос, сдвигает его
        db.execute(Connection.__table__.update().values(last_discover_at=now() - timedelta(minutes=5)))
        db.commit()
    return web.post(URL + "/list", headers=H)


def choose(web, counter, ids):
    return web.put(URL, json={"counter_id": counter, "goal_ids": ids}, headers=H)


# ---- список целей ------------------------------------------------------------------------------------------------


def test_list_shows_goals_with_marks_and_only_reads(web, db, world):
    cid = setup_client(db, web, world)
    assert choose(web, "555", [2]).status_code == 200
    r = post_list(web, db)
    assert r.status_code == 200
    assert r.json() == {"counter_id": "555", "max": lead_goals.MAX_CHOSEN, "missing": [], "goals": [
        {"id": "1", "name": "g1", "type": "action", "chosen": False},
        {"id": "2", "name": "g2", "type": "action", "chosen": True},
        {"id": "3", "name": "g3", "type": "action", "chosen": False}]}
    assert [c[1] for c in world.calls] == ["/management/v1/counter/555/goals"]  # одно чтение, ничего не пишется
    assert world.tokens_used() == {"SECRET-ACCESS-TOKEN-123"}
    assert "SECRET-ACCESS-TOKEN-123" not in r.text and cid


def test_list_names_chosen_goals_that_vanished_from_the_counter(web, db, world):
    setup_client(db, web, world)
    assert choose(web, "555", [2, 3]).status_code == 200
    world.counters[555]["goals"] = [1, 2]  # цель 3 удалили в Метрике
    body = post_list(web, db).json()
    assert body["missing"] == ["3"] and [g["id"] for g in body["goals"] if g["chosen"]] == ["2"]


def test_list_without_counter_and_rate_limit(web, db, world):
    sign_in(web)
    assert post_list(web).json() == {"error": "counter_not_selected"}  # сайта нет совсем
    cid = db.scalar(select(Connection.client_id))
    db.add(Site(client_id=cid, url="https://example.ru", engine="wordpress"))
    db.commit()
    assert post_list(web).status_code == 409
    site_of(db, cid).metrika_counter_id = 555
    db.commit()
    world.add(555, "SECRET-ACCESS-TOKEN-123", goals=[1])
    assert post_list(web).status_code == 200
    again = post_list(web)  # второй запрос в те же 15 секунд до Яндекса не доходит
    assert again.status_code == 429 and again.headers["Retry-After"] == "15" and len(world.calls) == 1


@pytest.mark.parametrize("failure,status,code", [
    ((401, {}), 503, "yandex_unavailable"), ((404, {}), 503, "yandex_unavailable"),
    (ApiError("unavailable"), 503, "yandex_unavailable"), (ApiError("rate_limited", 30), 429, "yandex_rate_limited"),
])
def test_list_yandex_failures_are_plain_errors_without_tokens(web, db, world, failure, status, code):
    setup_client(db, web, world)
    world.fail[(555, "goals")] = failure
    r = post_list(web)
    assert r.status_code == status and r.json() == {"error": code} and "SECRET" not in r.text


# ---- выбор целей -------------------------------------------------------------------------------------------------


def test_choose_saves_for_current_counter_and_me_shows_it(web, db, world):
    cid = setup_client(db, web, world)
    r = choose(web, "555", [3, "1", 3])
    assert r.status_code == 200 and r.json()["lead_goal_ids"] == ["1", "3"]  # без повторов, по возрастанию
    site = site_of(db, cid)
    assert site.lead_goal_ids == [1, 3] and site.lead_goals_counter == 555
    assert web.get("/api/me").json()["site"]["lead_goal_ids"] == ["1", "3"]
    assert choose(web, 555, []).json()["lead_goal_ids"] == []  # пустой список снимает выбор
    site = site_of(db, cid)
    assert site.lead_goal_ids is None and site.lead_goals_counter is None
    assert world.calls == []  # выбор Яндекс не вызывает


@pytest.mark.parametrize("ids", [[0], [-1], [10**18], ["abc"], ["1.5"], ["١٢"], [True], [None], [[1]], [1.5],
                                 list(range(1, lead_goals.MAX_CHOSEN + 2))])
def test_choose_rejects_bad_goal_lists_and_keeps_previous_choice(web, db, world, ids):
    cid = setup_client(db, web, world)
    assert choose(web, "555", [1]).status_code == 200
    assert choose(web, "555", ids).status_code == 422
    assert site_of(db, cid).lead_goal_ids == [1]


def test_choose_needs_the_same_counter_and_a_selected_one(web, db, world):
    cid = setup_client(db, web, world)
    assert choose(web, "999", [1]).json() == {"error": "site_changed"}  # счетчик в окне другой: не наш выбор
    assert site_of(db, cid).lead_goal_ids is None
    site_of(db, cid).metrika_counter_id = None
    db.commit()
    assert choose(web, "555", [1]).json() == {"error": "counter_not_selected"}
    assert web.put(URL, json={"goal_ids": [1]}, headers=H).status_code == 422  # счетчик обязателен


def test_choose_needs_origin_and_login(web, db, world):
    cid = setup_client(db, web, world)
    assert web.put(URL, json={"counter_id": "555", "goal_ids": [1]}).status_code == 403
    assert site_of(db, cid).lead_goal_ids is None
    anon = TestClient(app, follow_redirects=False)
    assert anon.put(URL, json={"counter_id": "555", "goal_ids": [1]}, headers=H).status_code == 401
    assert anon.post(URL + "/list", headers=H).status_code == 401


def test_only_owner_chooses_and_lists(web, db, gw, world):
    cid = setup_client(db, web, world)
    assert choose(web, "555", [1]).status_code == 200
    user = AppUser(yandex_uid="2002", yandex_login="petr", display_name="Петр")
    db.add(user)
    db.flush()
    db.add(Membership(user_id=user.id, client_id=cid, role="member"))
    db.commit()
    gw.info = y.YandexUser("2002", "petr", "Петр")
    member = TestClient(app, follow_redirects=False)
    sign_in(member)
    assert member.get("/api/me").json()["membership_role"] == "member"
    assert member.get("/api/me").json()["site"]["lead_goal_ids"] == ["1"]  # выбор видит
    for call in (member.put(URL, json={"counter_id": "555", "goal_ids": []}, headers=H),
                 member.post(URL + "/list", headers=H)):
        assert call.status_code == 403 and call.json() == {"error": "owner_only"}
    assert site_of(db, cid).lead_goal_ids == [1] and world.calls == []


def test_choice_of_another_client_is_not_visible_or_used(web, db, world):
    cid = setup_client(db, web, world)
    from test_metrika_collect import make_client

    other = make_client(db, 7, "TOKEN-O", 556, picked=[1, 2])
    assert choose(web, "555", [3]).status_code == 200
    assert site_of(db, other).lead_goal_ids == [1, 2] and site_of(db, cid).lead_goal_ids == [3]
    assert lead_goals.chosen(site_of(db, other)) == [1, 2] and lead_goals.chosen(site_of(db, cid)) == [3]


# ---- смена счетчика сбрасывает выбор -----------------------------------------------------------------------------


def put_site(web, counter, url="https://example.ru"):
    return web.put("/api/site", json={"url": url, "engine": "wordpress", "metrika_counter_id": counter}, headers=H)


def test_same_counter_keeps_the_choice_other_or_removed_counter_resets_it(web, db, gw, world):
    cid = setup_client(db, web, world)
    world.add(556, "SECRET-ACCESS-TOKEN-123", goals=[1, 2, 3])
    assert choose(web, "555", [1, 2]).status_code == 200
    assert put_site(web, "555").json()["lead_goal_ids"] == ["1", "2"]  # тот же счетчик: выбор остался
    assert put_site(web, 555, url="https://example.ru/").json()["lead_goal_ids"] == ["1", "2"]  # правка сайта без смены
    r = put_site(web, "556")  # другой счетчик того же сайта: цели прежнего счетчика к нему не относятся
    assert r.status_code == 200 and r.json()["metrika_counter_id"] == "556" and r.json()["lead_goal_ids"] == []
    site = site_of(db, cid)
    assert (site.lead_goal_ids, site.lead_goals_counter) == (None, None)
    assert lead_goals.chosen(site) == []


def test_removed_counter_resets_choice_and_it_does_not_come_back(web, db, gw, world):
    cid = setup_client(db, web, world)
    assert choose(web, "555", [1, 2]).status_code == 200
    assert put_site(web, None).json()["lead_goal_ids"] == []  # счетчик снят: выбор сброшен
    site = site_of(db, cid)
    assert (site.lead_goal_ids, site.lead_goals_counter) == (None, None)
    assert put_site(web, "555").json()["lead_goal_ids"] == []  # тот же номер вернули: прежний выбор не воскресает
    assert lead_goals.chosen(site_of(db, cid)) == []


def test_choice_of_old_counter_is_not_applied_to_a_new_one_even_if_the_flag_is_stale(db):
    """Глубокая защита: даже если колонки остались от прежнего счетчика, чужой выбор не применяется."""
    site = Site(url="https://a.ru", metrika_counter_id=222, lead_goal_ids=[1, 2], lead_goals_counter=111)
    assert lead_goals.chosen(site) == []
    site.lead_goals_counter = 222
    assert lead_goals.chosen(site) == [1, 2]
    for junk in ("1,2", {"a": 1}, [True], [0], [1, "x"], 5):
        site.lead_goal_ids = junk
        assert lead_goals.chosen(site) == []  # непонятное содержимое = «не выбраны», а не сбой и не часть списка
    site.metrika_counter_id = None
    site.lead_goal_ids = [1]
    assert lead_goals.chosen(site) == []


# ---- показ: число заявок только по тому же набору целей ----------------------------------------------------------


def test_leads_from_other_goal_set_are_not_shown_until_next_collect(db, gw, web, world):
    cid = setup_client(db, web, world)
    assert choose(web, "555", [1, 2]).status_code == 200
    assert collect(gw, world, cid) == "ok"
    assert items(view(db, cid)) == shown(300, 3)  # 1 + 2
    assert choose(web, "555", [3]).status_code == 200  # выбор сменили после сбора
    src = view(db, cid)
    lead = next(i for i in src["items"] if i["key"] == "leads")
    assert lead["value"] is None and lead["text"] == sh.LEADS_NO_DATA  # число прежнего набора не показывается
    assert collect(gw, world, cid) == "ok"
    assert items(view(db, cid)) == shown(300, 3)  # цель 3 дает 3: уже новый набор


def test_collect_during_choice_change_cannot_leave_old_leads_visible(db, gw, web, world):
    """Сбор начался со старым выбором, выбор сменили до записи: записанное число несет отпечаток старого набора."""
    cid = setup_client(db, web, world)
    assert choose(web, "555", [1]).status_code == 200
    changed = threading.Event()
    real = world.request

    def request(method, url, headers, body=None):
        if url.endswith("/goals") and not changed.is_set():  # посреди сбора владелец меняет цели
            changed.set()
            site = site_of(db, cid)
            lead_goals.save(site, [2])
            db.commit()
        return real(method, url, headers, body)

    world.request = request
    assert collect(gw, world, cid) == "ok"
    assert changed.is_set() and site_of(db, cid).lead_goal_ids == [2]
    lead = next(i for i in view(db, cid)["items"] if i["key"] == "leads")
    assert lead["value"] is None and lead["text"] == sh.LEADS_NO_DATA  # число по цели 1 не выдано за заявки цели 2


def test_not_chosen_text_and_legacy_goal_reaches_row(db, web, world):
    """Строка старого вида (сумма всех целей, до решения 138) читается без ошибки, но суммой не показывается."""
    cid = setup_client(db, web, world)
    site = site_of(db, cid)
    got = now()
    db.execute(sh.SiteMetric.__table__.insert().values(
        client_id=cid, source="goals", subject="555", status="ok", data={"visits": 480, "goal_reaches": 9},
        period_from=got - timedelta(days=31), period_to=got - timedelta(days=4), fetched_at=got, attempted_at=got))
    db.commit()
    assert site.metrika_counter_id == 555
    src = view(db, cid)
    assert src["status"] == "ok" and items(src) == {"visits_no_robots": None, "visits": 480, "leads": None}
    lead = next(i for i in src["items"] if i["key"] == "leads")
    assert lead["text"] == sh.LEADS_NOT_CHOSEN
    assert all(i["key"] not in ("goal_reaches", "leads_set") for i in src["items"])


def test_row_with_only_hidden_numbers_is_no_data_not_numbers(db, web, world):
    cid = setup_client(db, web, world)
    assert choose(web, "555", [1]).status_code == 200
    site = site_of(db, cid)
    got = now()
    sh.record(db, cid, "goals", "555", {"leads": 4, "leads_set": lead_goals.fingerprint([2])},
              period_from=got - timedelta(days=31), period_to=got - timedelta(days=4))
    src = view(db, cid)
    assert src["status"] == "no_data" and src["reason"] == "no_numbers" and site.metrika_counter_id == 555


def test_fingerprint_depends_on_the_set_only():
    assert lead_goals.fingerprint([3, 1]) == lead_goals.fingerprint([1, 3]) == lead_goals.fingerprint([1, 3, 3])
    assert lead_goals.fingerprint([1, 3]) != lead_goals.fingerprint([1, 2]) != lead_goals.fingerprint([1])
    assert lead_goals.fingerprint([]) is None and lead_goals.fingerprint(["x"]) is None
    assert 0 <= lead_goals.fingerprint([5]) < 2**32
    # отпечаток не короче 32 бит: триста разных наборов не сливаются (однобайтовый дал бы столкновения)
    assert len({lead_goals.fingerprint([i]) for i in range(1, 301)}) == 300


# ---- сводка чисел без значений -----------------------------------------------------------------------------------


def test_numbers_summary_prints_only_flags_for_robots_and_leads(db, gw, web, world):
    cid = setup_client(db, web, world)
    world.counters[555]["human"] = 250
    assert choose(web, "555", [1]).status_code == 200
    assert collect(gw, world, cid) == "ok"
    text = "\n".join(numbers_summary.run())
    line = next(ln for ln in text.splitlines() if "metrika/goals" in ln)
    assert "robots=differ" in line and "leads=ok" in line
    assert "300" not in line and "250" not in line  # значений нет (решение 110)
    assert choose(web, "555", []).status_code == 200
    line = next(ln for ln in "\n".join(numbers_summary.run()).splitlines() if "metrika/goals" in ln)
    assert "leads=not_chosen" in line
    world.counters[555]["human"] = 300
    assert collect(gw, world, cid) == "ok"
    line = next(ln for ln in "\n".join(numbers_summary.run()).splitlines() if "metrika/goals" in ln)
    assert "robots=same" in line and "leads=not_chosen" in line


def test_me_does_not_show_choice_made_for_another_counter(web, db, world):
    cid = setup_client(db, web, world)
    assert choose(web, "555", [1, 2]).status_code == 200
    site = site_of(db, cid)
    site.lead_goals_counter = 444  # колонки остались от прежнего счетчика (ручная правка, откат релиза)
    db.commit()
    assert web.get("/api/me").json()["site"]["lead_goal_ids"] == []


def test_more_visits_without_robots_than_all_visits_is_dropped_by_collector_and_refused_by_record(db, gw, web, world):
    cid = setup_client(db, web, world)
    world.counters[555]["human"] = 400  # без роботов больше, чем всех (300): ответ противоречив
    assert collect(gw, world, cid) == "ok"
    assert row(db, cid).data["visits_no_robots"] is None and row(db, cid).data["visits"] == 300
    got = now()
    with pytest.raises(sh.MetricError):
        sh.record(db, cid, "goals", "555", {"visits": 10, "visits_no_robots": 11},
                  period_from=got - timedelta(days=31), period_to=got - timedelta(days=4))


def test_baseline_capture_of_goals_has_no_legacy_key_and_no_hidden_leads(db, web, world):
    cid = setup_client(db, web, world)
    site = site_of(db, cid)
    got = now()
    db.execute(sh.SiteMetric.__table__.insert().values(
        client_id=cid, source="goals", subject="555", status="ok", data={"visits": 480, "goal_reaches": 9},
        period_from=got - timedelta(days=31), period_to=got - timedelta(days=4), fetched_at=got, attempted_at=got))
    db.commit()
    # строка старого вида: сумма всех целей в срез не идет, ошибки нет
    assert sh.goals_for_capture(site, {"visits": 480, "goal_reaches": 9}) == {"visits": 480, "leads": None}
    # заявки по тому же набору целей: идут вместе с отпечатком набора
    lead_goals.save(site, [1, 2])
    fp = lead_goals.fingerprint([1, 2])
    data = {"visits": 5, "visits_no_robots": 4, "leads": 3, "leads_set": fp}
    assert sh.goals_for_capture(site, data) == data
    # число посчитано по другому набору: кабинет его скрывает, срез не копирует
    other = dict(data, leads_set=fp + 1)
    assert sh.goals_for_capture(site, other) == {"visits": 5, "visits_no_robots": 4, "leads": None}
    lead_goals.save(site, [])
    assert sh.goals_for_capture(site, data) == {"visits": 5, "visits_no_robots": 4, "leads": None}


def test_choose_locks_the_site_row_before_writing(web, db, world):
    from sqlalchemy import event

    from echo_api.database import session_factory

    setup_client(db, web, world)
    seen = []

    def spy(conn, cursor, statement, *a):
        seen.append(statement)

    engine = session_factory().kw["bind"]
    event.listen(engine, "before_cursor_execute", spy)
    try:
        assert choose(web, "555", [1]).status_code == 200
    finally:
        event.remove(engine, "before_cursor_execute", spy)
    locks = [i for i, st in enumerate(seen) if "FROM site " in st and "FOR UPDATE" in st]
    writes = [i for i, st in enumerate(seen) if st.lstrip().upper().startswith("UPDATE SITE ")]
    assert locks and writes and locks[0] < writes[0]  # строка сайта заблокирована до записи выбора


@pytest.mark.parametrize("bad", [-1, 12.5, 10**13])
def test_robot_free_number_out_of_bounds_is_dropped_and_the_rest_is_written(db, gw, web, world, bad):
    cid = setup_client(db, web, world, goals=(1,))
    assert choose(web, "555", [1]).status_code == 200
    world.counters[555]["human"] = bad
    assert collect(gw, world, cid) == "ok"  # плохое число без роботов не губит визиты и заявки прогона
    data = row(db, cid).data
    assert data["visits_no_robots"] is None and data["visits"] == 300 and data["leads"] == 1


@pytest.mark.parametrize("junk", [[1, 2], "abc", 5])
def test_non_dict_data_of_a_goals_row_is_unreadable_not_a_crash(db, web, world, junk):
    cid = setup_client(db, web, world)
    got = now()
    db.execute(sh.SiteMetric.__table__.insert().values(
        client_id=cid, source="goals", subject="555", status="ok", data=junk,
        period_from=got - timedelta(days=31), period_to=got - timedelta(days=4), fetched_at=got, attempted_at=got))
    db.commit()
    assert view(db, cid)["status"] == "error" and view(db, cid)["reason"] == "data_unreadable"
    assert web.get("/api/site/health").status_code == 200
    assert sh.goals_for_capture(site_of(db, cid), junk) == junk  # срез откажет кодом в add_item, а не упадет
    line = next(ln for ln in "\n".join(numbers_summary.run()).splitlines() if "metrika/goals" in ln)
    assert "robots=-" in line  # сводка не падает на одном источнике
