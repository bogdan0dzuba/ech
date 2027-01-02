"""Проба контентной аналитики Метрики на счетчике Лиды (Issue #857, решение 866, echo-ctl metrika-probe).

Яндекс не вызывается: YandexApi получает поддельную функцию запроса (Metrika), которая отвечает по заранее заданным
исходам по каждой пробе. Живых вызовов нет; формы ответов контентной аналитики по справочнику Метрики, на живом
счетчике не проверены (для того и проба)."""
import json
import re
import uuid
from datetime import date
from urllib.parse import parse_qs, urlsplit

import pytest
from sqlalchemy import select

from echo_api import article_reading as ar
from echo_api import connections as conn_svc
from echo_api import metrika_probe as mp
from echo_api import yandex_oauth as y
from echo_api.models import Client, Connection, Site
from echo_api.yandex_api import ApiError, YandexApi

TODAY = date(2026, 12, 18)
FAR = 9999999999
TOKEN = "PROBE-SECRET-TOKEN-777"
COUNTER = 90123456  # номер счетчика не должен попасть в вывод
GOAL = 55443322  # номер цели тоже
URL_SENTINEL = "https://lida-ai.ru/blog/sekretnaya-statya/"
VISITORS = 987654  # значения показателей не должны попасть в вывод
# белый список знаков вывода echo-ctl metrika-probe (ASCII без «://» и «@»)
OUT_RE = re.compile(r"^[A-Za-z0-9 _=:.,()/+-]{0,300}$")
LABELS = ["m0", "m1", "g0", "v0", "v1", "v1g", "p0", "p1", "p2", "p2b", "p2c", "s1", "s2",
          "r0", "r1", "r2", "r3", "r4"]


def label_of(path, params):
    """Какая проба это запрос: по пути и составу полей."""
    if path.endswith("/goals"):
        return "g0"
    if "/management/v1/counter/" in path:
        return "m1" if params.get("field") == "publisher_options" else "m0"
    dims, metrics, filters = params["dimensions"], params["metrics"].split(","), params.get("filters")
    if dims.endswith("startURLPath"):
        if not filters:
            return "v0"
        return "v1g" if any(m.startswith("ym:s:goal") for m in metrics) else "v1"
    if dims.endswith("publisherArticleScrollDown"):
        return "s1"
    if dims.endswith("publisherArticleReadPart"):
        return "s2"
    if filters:  # запросы ночного сбора чтения
        if params["limit"] == "1":
            return "r1" if "sort" in params else "r0"
        return "r2" if "ym:s:publisherViewsFullRead" in metrics else "r3" if len(metrics) == 2 else "r4"
    return {1: "p0", 3: "p1", 4: "p2", 5: "p2b", 6: "p2c"}[len(metrics)]


class Metrika:
    """Поддельная Метрика: calls (метка, параметры); answers: метка -> (статус, тело) или исключение или функция."""

    def __init__(self, enabled=True, **answers):
        self.calls = []
        self.enabled = enabled
        self.answers = answers

    def request(self, method, url, headers, body=None):
        assert method == "GET" and body is None  # только чтение
        assert headers["Authorization"] == "OAuth " + TOKEN
        parts = urlsplit(url)
        assert parts.netloc == "api-metrika.yandex.net"
        params = {k: v[0] for k, v in parse_qs(parts.query).items()}
        label = label_of(parts.path, params)
        self.calls.append((label, params, parts.path))
        answer = self.answers.get(label)
        if callable(answer):
            answer = answer(params)
        if isinstance(answer, Exception):
            raise answer
        if answer is not None:
            return answer
        if label in ("m0", "m1"):
            return 200, self.counter(label)
        if label == "g0":
            return 200, {"goals": []}
        return 200, self.report(label, params)

    def counter(self, label):
        c = {"id": COUNTER, "name": "Секретное имя", "site": "lida-ai.ru", "time_zone_name": "Europe/Moscow",
             "time_zone_offset": 180}
        if label == "m1":
            c["publisher_options"] = {"enabled": self.enabled, "schema": "json_ld",
                                      "schema_options": ["microdata", "<b>"]}
            c["permission"] = "own"
        return {"counter": c}

    def report(self, label, params):
        names = params["metrics"].split(",")
        values = [VISITORS, 400, 100, 7000.5, 31.2, 90][:len(names)]
        if label == "p1":
            values = [VISITORS, 40, 20]
        return {"query": {"metrics": names, "dimensions": [params["dimensions"]]}, "sampled": False,
                "total_rows": 3, "total_rows_rounded": False, "totals": values,
                "data": [{"dimensions": [{"name": URL_SENTINEL}], "metrics": values}]}


def probe(api, goals=(GOAL,)):
    return mp.run_probe(YandexApi(request=api.request), TOKEN, COUNTER, list(goals), TODAY, "lida-ai.ru", pause=0)


def by(results):
    return {r.label: r for r in results}


def text(results):
    return "\n".join(mp.render("lida", results, TODAY))


def test_all_probes_succeed_in_order_with_one_field_added_at_a_time():
    api = Metrika()
    got = by(probe(api))
    assert [c[0] for c in api.calls] == LABELS
    assert all(r.ok for r in got.values())
    # состав полей растет по одному: каждая следующая проба p* содержит показатели предыдущей
    metrics = {c[0]: c[1]["metrics"].split(",") for c in api.calls if c[0].startswith("p")}
    for prev, nxt in (("p0", "p1"), ("p1", "p2"), ("p2", "p2b"), ("p2b", "p2c")):
        assert metrics[nxt][:len(metrics[prev])] == metrics[prev] and len(metrics[nxt]) == len(metrics[prev]) + (
            2 if prev == "p0" else 1)


def test_requests_are_read_only_closed_period_full_accuracy_one_row():
    api = Metrika()
    probe(api)
    stat = [c for c in api.calls if c[2] == "/stat/v1/data" and not c[0].startswith("r")]
    assert len(stat) == 10
    for _, params, _ in stat:
        assert params["ids"] == str(COUNTER) and params["accuracy"] == "full" and params["limit"] == "1"
        assert params["date1"] == "2026-09-17" and params["date2"] == "2026-12-15"  # 90 дней, последний: сегодня - 3
        assert "timezone" not in params  # часовой пояс счетчика
    counters = [c for c in api.calls if c[2] != "/stat/v1/data"]
    counter = "/management/v1/counter/%d" % COUNTER
    assert [c[2] for c in counters] == [counter, counter, counter + "/goals"]
    filters = {c[0]: c[1].get("filters") for c in stat}
    assert filters["v0"] is None and filters["v1"] == filters["v1g"] == mp.SEARCH_NO_ROBOTS
    assert "ym:s:goal%dvisits" % GOAL in api.calls[5][1]["metrics"]


def test_reading_probes_send_the_same_requests_as_the_nightly_collection():
    """r2, r3, r4 это в точности запросы article_reading: иначе проба не показала бы, что именно не принимается."""
    api = Metrika()
    probe(api)
    sent = {c[0]: c[1] for c in api.calls}
    nightly = []

    def request(method, url, headers, body=None):
        nightly.append({k: v[0] for k, v in parse_qs(urlsplit(url).query).items()})
        return 200, {"data": [], "total_rows": 0}

    week = date(2026, 12, 7)  # последняя неделя, закрытая к 18.12 с запасом в три дня
    for metrics in (ar.CORE, ar.TIME, ar.RECIRC):
        YandexApi(request=request).metrika_reading(TOKEN, COUNTER, metrics, week, date(2026, 12, 13), "lida-ai.ru")
    assert [sent["r2"], sent["r3"], sent["r4"]] == nightly
    assert "sort" not in sent["r0"] and sent["r0"]["filters"] == sent["r2"]["filters"]
    assert sent["r1"]["sort"] == sent["r2"]["sort"] and sent["r1"]["limit"] == "1"


def test_reading_probe_counts_unusual_rows():
    def rows(params):
        u = [{"dimensions": [{"name": n}], "metrics": m} for n, m in (
            (URL_SENTINEL, [5, 1, 0]), (URL_SENTINEL, [5, None, 0]), (None, [1.5, 0, 0]), ("x", [-1, 0, 0]),
            ("y", ["2", 0, 0]))]
        u.append({"dimensions": [{"name": "z"}, {"name": "лишняя"}], "metrics": [1, 0, 0]})
        return 200, {"query": {"metrics": params["metrics"].split(",")}, "sampled": False, "total_rows": 6, "data": u}

    got = probe(Metrika(r2=rows))
    assert dict(by(got)["r2"].fields) == {"http": 200, "rows": 6, "sampled": 0, "rounded": 0, "query": 1, "cols": 1,
                                          "nourl": 1, "dup": 1, "nul": 1, "frac": 1, "big": 1, "odd": 2}
    assert all(OUT_RE.fullmatch(line) for line in text(got).splitlines()) and URL_SENTINEL not in text(got)


def test_reading_probe_shows_which_part_of_the_request_is_refused():
    bad = (400, {"errors": [{"error_type": "invalid_parameter"}]})
    got = by(probe(Metrika(r1=bad)))
    assert got["r0"].ok and dict(got["r1"].fields) == {"http": 400, "etype": "invalid_parameter"}
    assert all(dict(got[k].fields) == {"skipped": "need_r1"} for k in ("r2", "r3", "r4"))


def test_output_has_only_codes_no_pages_numbers_ids_or_token():
    api = Metrika()
    out = text(probe(api))
    for line in out.splitlines():
        assert OUT_RE.fullmatch(line), line
    assert "://" not in out and "@" not in out
    secrets = (URL_SENTINEL, "sekretnaya", str(VISITORS), str(COUNTER), str(GOAL), TOKEN, "Секретное", "lida-ai.ru")
    for secret in secrets:
        assert secret not in out
    assert "7000" not in out and "31.2" not in out
    assert out.splitlines()[0] == "metrika-probe: schema=1 site=lida days=90 to=2026-12-15"
    assert out.splitlines()[-1] == "done: probes=18 ok=18"
    assert ("m1: http=200 id_ok=1 tz=europe_moscow tz_min=180 pub_keys=1 pub_on=1 pub_schema=json_ld "
            "pub_options=microdata+other perm=own autogoals=-") in out
    assert "p1: http=200 rows=3 sampled=0 rounded=0 query=1 cols=1 order=1" in out


def test_200_without_requested_field_is_not_success_and_stops_dependents():
    def p2(params):  # Метрика молча отбросила последний показатель
        names = params["metrics"].split(",")[:-1]
        return 200, {"query": {"metrics": names}, "sampled": False, "total_rows": 2, "totals": [1, 2, 3],
                     "data": [{"dimensions": [{"name": "x"}], "metrics": [1, 2, 3]}]}

    got = by(probe(Metrika(p2=p2)))
    assert got["p2"].ok is False and dict(got["p2"].fields)["query"] == 0
    assert dict(got["p2b"].fields) == {"skipped": "need_p2"} and dict(got["p2c"].fields) == {"skipped": "need_p2b"}
    assert got["s1"].ok and got["s2"].ok and got["p1"].ok  # соседние группы и предыдущие пробы не затронуты


def test_200_with_unknown_shape_is_not_success():
    got = by(probe(Metrika(p0=(200, {"unexpected": True}))))
    assert dict(got["p0"].fields) == {"http": 200, "shape": 0} and got["p0"].ok is False
    assert dict(got["p1"].fields) == {"skipped": "need_p0"} and dict(got["s1"].fields) == {"skipped": "need_p0"}


def test_400_incompatible_fields_gives_code_and_skips_only_dependents():
    message = "Метрики и группировки несовместимы " + URL_SENTINEL
    body = {"errors": [{"error_type": "invalid_parameter", "message": message, "location": "metrics"}], "code": 400,
            "message": "text"}
    api = Metrika(p2=(400, body))
    got = by(probe(api))
    assert dict(got["p2"].fields) == {"http": 400, "etype": "invalid_parameter"}
    assert dict(got["p2b"].fields) == {"skipped": "need_p2"} and dict(got["p2c"].fields) == {"skipped": "need_p2b"}
    assert got["p1"].ok and got["s1"].ok
    assert [c[0] for c in api.calls].count("p2b") == 0  # зависимая проба не отправлялась
    assert URL_SENTINEL not in text(list(got.values())) and "text" not in text(list(got.values()))


def test_400_without_error_type_or_with_bad_one_gives_dash():
    for body in ({}, {"errors": [{"error_type": "Bad Type <script>"}]}, {"errors": "x"}):
        got = by(probe(Metrika(v0=(400, body))))
        assert dict(got["v0"].fields) == {"http": 400, "etype": "-"}


def test_403_on_counter_skips_everything_403_on_one_report_skips_only_its_chain():
    deny = (403, {"errors": [{"error_type": "access_denied"}]})
    got = by(probe(Metrika(m0=deny)))
    assert dict(got["m0"].fields) == {"http": 403, "etype": "access_denied"}
    assert all(dict(got[k].fields) == {"skipped": "need_m0"} for k in ("v0", "p0"))
    assert dict(got["m1"].fields)["http"] == 200
    got = by(probe(Metrika(p0=deny)))
    assert got["v1g"].ok and dict(got["p1"].fields) == {"skipped": "need_p0"}


def test_429_halts_the_run_and_marks_rest_with_reason():
    api = Metrika(p1=ApiError("rate_limited", 30))
    got = probe(api)
    assert [c[0] for c in api.calls][-1] == "p1"  # после 429 запросов нет
    by_label = by(got)
    assert dict(by_label["p1"].fields) == {"http": 429}
    assert all(dict(by_label[k].fields) == {"skipped": "rate_limited"} for k in ("p2", "p2b", "p2c", "s1", "s2"))
    assert len(got) == len(LABELS)


def test_401_halts_with_token_rejected():
    got = by(probe(Metrika(m0=(401, {}))))
    assert all(dict(got[k].fields) == {"skipped": "token_rejected"} for k in LABELS[1:])


@pytest.mark.parametrize("error,http", [(ApiError("unavailable", detail="http_503"), 503),
                                        (ApiError("unavailable", detail="http_500"), 500),
                                        (ApiError("unavailable"), 0)])
def test_5xx_and_no_answer_are_recorded_and_not_success(error, http):
    got = by(probe(Metrika(p0=error)))
    assert dict(got["p0"].fields)["http"] == http and got["p0"].ok is False
    assert dict(got["p1"].fields) == {"skipped": "need_p0"} and got["v1g"].ok


def test_sampled_report_is_not_success():
    def sampled(params):
        names = params["metrics"].split(",")
        return 200, {"query": {"metrics": names}, "sampled": True, "total_rows": 5, "totals": [1] * len(names),
                     "data": [{"dimensions": [{"name": "x"}], "metrics": [1] * len(names)}]}

    got = by(probe(Metrika(p0=sampled)))
    assert dict(got["p0"].fields)["sampled"] == 1 and got["p0"].ok is False
    assert dict(got["p1"].fields) == {"skipped": "need_p0"}


def test_empty_report_is_rows_zero_success_not_a_claim_about_data():
    def empty(params):
        names = params["metrics"].split(",")
        return 200, {"query": {"metrics": names}, "sampled": False, "total_rows": 0, "totals": [None] * len(names),
                     "data": []}

    got = by(probe(Metrika(p0=empty)))
    assert dict(got["p0"].fields) == {"http": 200, "rows": 0, "sampled": 0, "rounded": 0, "query": 1, "cols": "-"}
    assert got["p0"].ok


def test_order_check_flags_read_above_scroll_and_unknown_totals():
    bad = by(probe(Metrika(p1=lambda p: (200, {"query": {"metrics": p["metrics"].split(",")}, "sampled": False,
                                               "total_rows": 1, "totals": [100, 20, 30],
                                               "data": [{"dimensions": [{"name": "x"}], "metrics": [100, 20, 30]}]}))))
    assert dict(bad["p1"].fields)["order"] == 0
    row = [{"dimensions": [{"name": "x"}], "metrics": [100, None, 30]}]
    none = by(probe(Metrika(p1=lambda p: (200, {"query": {"metrics": p["metrics"].split(",")}, "sampled": False,
                                               "total_rows": 1, "totals": [100, None, 30], "data": row}))))
    assert dict(none["p1"].fields)["order"] == "-"


def test_content_analytics_off_skips_content_probes_but_not_visits():
    api = Metrika(enabled=False)
    got = by(probe(api))
    assert dict(got["m1"].fields)["pub_on"] == 0
    for k in ("p0", "p1", "p2", "p2b", "p2c", "s1", "s2", "r0", "r2"):
        assert dict(got[k].fields) == {"skipped": "content_off"}
    assert all(got[k].ok for k in ("m0", "m1", "v0", "v1", "v1g"))
    assert not any(c[0].startswith(("p", "s", "r")) for c in api.calls)


def test_publisher_flag_unknown_is_not_off():
    api = Metrika()
    api.counter = lambda label: {"counter": {"id": COUNTER, "time_zone_name": "Europe/Moscow"}}
    got = by(probe(api))
    assert dict(got["m0"].fields)["pub_on"] == "-" and dict(got["m0"].fields)["pub_keys"] == 0
    assert got["p0"].ok


def test_goal_probe_needs_a_chosen_goal_and_never_prints_its_number():
    got = by(probe(Metrika(), goals=()))
    assert dict(got["v1g"].fields) == {"skipped": "no_goal"} and got["v1"].ok
    api = Metrika()
    out = text(probe(api, goals=(GOAL, 11)))
    assert str(GOAL) not in out and "ym:s:goal11visits" in api.calls[5][1]["metrics"]  # первая по номеру


def test_deadline_stops_the_run():
    ticks = iter(range(0, 10_000, 100))
    got = mp.run_probe(YandexApi(request=Metrika().request), TOKEN, COUNTER, [GOAL], TODAY, "lida-ai.ru", pause=0,
                       clock=lambda: next(ticks))
    reasons = {dict(r.fields).get("skipped") for r in got}
    assert "deadline" in reasons and len(got) == len(LABELS)


def test_period_is_closed_and_ninety_days():
    assert mp.period(TODAY) == (date(2026, 9, 17), date(2026, 12, 15))


# ---- запуск: выбор сайта, токен, отказы до обращения к Метрике ----------------------------------------------------


def make_site(db, url="https://lida-ai.ru", counter=COUNTER, expires=FAR, token=TOKEN, picked=None, connect=True):
    c = Client(name="Лида", slug="lida-" + uuid.uuid4().hex[:6])
    db.add(c)
    db.flush()
    db.add(Site(client_id=c.id, url=url, engine="static", metrika_counter_id=counter, lead_goal_ids=picked,
                lead_goals_counter=counter if picked else None))
    if connect:
        conn_svc.save_tokens(db, c.id, None, "uid-1", y.Tokens(token, "REFRESH-X", expires, None))
    db.commit()
    return c.id


def test_load_target_reads_token_counter_and_goals_without_writing(db):
    cid = make_site(db, picked=[GOAL])
    before = db.scalar(select(Connection.access_token_enc).where(Connection.client_id == cid))
    assert mp.load_target(db, "lida") == (TOKEN, COUNTER, [GOAL], False)
    db.rollback()
    assert db.scalar(select(Connection.access_token_enc).where(Connection.client_id == cid)) == before


def test_load_target_of_our_site_skips_the_disconnected_project(db):
    make_site(db, url="https://echo-ai.tech", connect=False, counter=777)
    make_site(db, url="https://echo-ai.tech")
    assert mp.load_target(db, "echo")[1] == COUNTER


def test_load_target_matches_site_by_host_and_ignores_other_clients(db):
    make_site(db, url="https://example.ru", token="OTHER", counter=777)
    cid = make_site(db, url="https://www.lida-ai.ru/")
    assert mp.load_target(db, "lida")[1] == COUNTER
    assert db.scalar(select(Client.id).where(Client.id == cid)) == cid


@pytest.mark.parametrize("kind,code", [
    ("none", "no_site_or_counter"), ("nocounter", "no_site_or_counter"), ("two", "many_sites"),
    ("noconn", "not_connected"), ("expiring", "token_expiring"), ("needs", "needs_action"),
])
def test_load_target_refusals_before_any_metrika_call(db, kind, code):
    if kind == "nocounter":
        make_site(db, counter=None)
    elif kind == "two":
        make_site(db)
        make_site(db)
    elif kind == "noconn":
        make_site(db, connect=False)
    elif kind == "expiring":
        make_site(db, expires=1)
    elif kind == "needs":
        cid = make_site(db)
        conn = db.scalar(select(Connection).where(Connection.client_id == cid))
        conn.status = "needs_action"
        db.commit()
    with pytest.raises(mp.Refused) as e:
        mp.load_target(db, "lida")
    assert e.value.code == code


def test_load_target_refuses_other_labels_and_unreadable_token(db, monkeypatch):
    make_site(db)
    with pytest.raises(mp.Refused) as e:
        mp.load_target(db, "echo-ai")
    assert e.value.code == "site_not_allowed"
    monkeypatch.setenv("TOKEN_ENC_KEY", "B" * 43)  # другой ключ: токен не читается
    with pytest.raises(mp.Refused) as e:
        mp.load_target(db, "lida")
    assert e.value.code == "unreadable"
    monkeypatch.delenv("TOKEN_ENC_KEY")
    with pytest.raises(mp.Refused) as e:
        mp.load_target(db, "lida")
    assert e.value.code == "key_unavailable"


def test_main_refuses_without_touching_database_or_metrika(capsys):
    class Boom:
        def request(self, *a, **k):
            raise AssertionError("к Метрике обращаться нельзя")

    assert mp.main(["echo-ai"], api=Boom(), engine=object(), today=TODAY) == 3
    assert capsys.readouterr().out.strip() == "metrika-probe: refused reason=site_not_allowed"
    assert mp.main([], api=Boom(), engine=object()) == 2
    assert mp.main(["Lida; rm -rf"], api=Boom(), engine=object()) == 2


def test_main_runs_probes_and_prints_whitelisted_lines(db, capsys):
    from echo_api.database import get_engine

    make_site(db, picked=[GOAL])
    assert mp.main(["lida"], api=YandexApi(request=Metrika().request), engine=get_engine(), today=TODAY) == 0
    out = capsys.readouterr().out
    assert all(OUT_RE.fullmatch(line) for line in out.splitlines())
    assert out.splitlines()[-1] == "done: probes=18 ok=18" and "\na0: write_scope=0\n" in out
    assert str(COUNTER) not in out and TOKEN not in out and str(GOAL) not in out


def test_main_database_is_read_only(db, monkeypatch):
    """Сессия базы пробы в режиме READ ONLY: запись невозможна и после пробы режим соединения снят."""
    from sqlalchemy import text

    from echo_api.database import get_engine

    make_site(db)
    seen = []
    real = mp.load_target

    def spy(session, label):
        seen.append(session.execute(text("SHOW default_transaction_read_only")).scalar())
        with pytest.raises(Exception, match="read-only"):
            session.execute(text("UPDATE site SET url = 'https://x.ru'"))
        session.rollback()
        return real(session, label)

    monkeypatch.setattr(mp, "load_target", spy)
    engine = get_engine()
    assert mp.main(["lida"], api=YandexApi(request=Metrika().request), engine=engine, today=TODAY) == 0
    assert seen == ["on"]
    with get_engine().connect() as c:
        assert c.execute(text("SHOW default_transaction_read_only")).scalar() == "off"


def test_the_output_is_stable_json_serializable_codes(db):
    got = probe(Metrika())
    json.dumps([(r.label, r.ok, r.fields) for r in got])


def test_scroll_and_read_slices_are_independent_of_each_other():
    bad = (400, {"errors": [{"error_type": "invalid_parameter"}]})
    got = by(probe(Metrika(s1=bad)))
    assert dict(got["s1"].fields) == {"http": 400, "etype": "invalid_parameter"} and got["s2"].ok
    got = by(probe(Metrika(s2=bad)))
    assert got["s1"].ok and dict(got["s2"].fields)["http"] == 400
    got = by(probe(Metrika(p0=bad)))  # без p0 не идут оба
    assert dict(got["s1"].fields) == dict(got["s2"].fields) == {"skipped": "need_p0"}


@pytest.mark.parametrize("how", ["deleted", "closed", "approved"])
def test_load_target_refuses_fully_held_client_like_the_collector(db, how):
    from echo_api.models import DeletionRequest, now

    cid = make_site(db)
    if how == "approved":
        db.add(DeletionRequest(client_id=cid, client_ref=str(cid), status="approved", created_at=now()))
    else:
        db.get(Client, cid).status = how
    db.commit()
    with pytest.raises(mp.Refused) as e:
        mp.load_target(db, "lida")
    assert e.value.code == "service_hold"


def test_main_does_not_call_metrika_for_held_client(db, capsys):
    from echo_api.database import get_engine

    class Boom:
        def request(self, *a, **k):
            raise AssertionError("к Метрике обращаться нельзя")

    cid = make_site(db)
    db.get(Client, cid).status = "deleted"
    db.commit()
    assert mp.main(["lida"], api=Boom(), engine=get_engine(), today=TODAY) == 3
    assert capsys.readouterr().out.strip() == "metrika-probe: refused reason=service_hold"


@pytest.mark.parametrize("url", ["https://notlida-ai.ru", "https://lida-ai.ru.example.com",
                                 "https://example.com/lida-ai.ru"])
def test_load_target_does_not_take_lookalike_domains(db, url):
    make_site(db, url=url)
    with pytest.raises(mp.Refused) as e:
        mp.load_target(db, "lida")
    assert e.value.code == "no_site_or_counter"


@pytest.mark.parametrize("bad_id", [float("inf"), float("nan"), "x", None, 10**400])
def test_garbage_counter_id_is_a_failed_probe_not_a_crash(bad_id):
    api = Metrika()
    api.counter = lambda label: {"counter": {"id": bad_id, "time_zone_name": "Europe/Moscow"}}
    got = by(probe(api))
    assert dict(got["m0"].fields)["id_ok"] == 0 and got["m0"].ok is False
    assert dict(got["v0"].fields) == {"skipped": "need_m0"}


def test_rounded_row_count_flag_is_reported():
    def rounded(params):
        names = params["metrics"].split(",")
        return 200, {"query": {"metrics": names}, "sampled": False, "total_rows": 100000, "total_rows_rounded": True,
                     "totals": [1] * len(names), "data": [{"dimensions": [{"name": "x"}], "metrics": [1] * len(names)}]}

    got = by(probe(Metrika(p0=rounded)))
    assert dict(got["p0"].fields)["rounded"] == 1 and got["p0"].ok


def test_goals_probe_shows_kinds_without_names_values_and_numbers():
    goal = {"id": GOAL, "name": "Секретная заявка", "goal_source": "auto", "status": "Active", "Плохое": 1}
    goals = [{**goal, "type": "messenger", "conditions": [{"type": "messenger", "url": "all_messengers"}]},
             {**goal, "type": "form", "conditions": [{"type": "form_id", "url": "secret-form"},
                                                       {"type": "x", "url": ""}]},
             {**goal, "type": "form", "conditions": [{"type": "form_id", "url": "other-form"}, {"type": "x"}]},
             {**goal, "type": "url\nBAD", "goal_source": "user", "status": None, "conditions": None}]
    out = text(probe(Metrika(g0=(200, {"goals": goals}))))
    assert all(OUT_RE.fullmatch(line) for line in out.splitlines())
    assert not any(s in out for s in ("Секрет", "secret", "other-form", str(GOAL), "BAD", "Плохое"))
    lines = [line for line in out.splitlines() if line.startswith("g0")]
    assert lines == [
        "g0: http=200 goals=4 cond_keys=type+url keys=conditions+goal_source+id+name+status+type",
        "g0.1: type=form source=auto state=active cond=form_id=set+x=empty",
        "g0.2: type=messenger source=auto state=active cond=messenger=all_messengers",
        "g0.3: type=other source=user state=other cond=none"]


@pytest.mark.parametrize("answer,line", [
    ((403, {"errors": [{"error_type": "access_denied"}]}), "g0: http=403 etype=access_denied"),
    ((200, {}), "g0: http=200 shape=0"), ((200, {"goals": [5]}), "g0: http=200 shape=0")])
def test_goals_probe_failure_does_not_stop_the_rest(answer, line):
    got = probe(Metrika(g0=answer))
    assert line in text(got).splitlines() and not by(got)["g0"].ok and by(got)["r4"].ok


def test_goals_probe_output_stays_within_the_server_limit():
    many = [{"type": "a" * 24, "goal_source": "s" * 24, "status": "a" * 24, **{"k%d_%s" % (i, "x" * 30): 1},
             "conditions": [{"type": chr(97 + n) * 24, "url": "all_" + "m" * 20, "c%d_%s" % (i, "y" * 30): 1}
                            for n in range(9)]} for i in range(40)]
    many += [{"type": "t" + chr(97 + i)} for i in range(25)]
    lines = text(probe(Metrika(g0=(200, {"goals": many})))).splitlines()
    assert all(OUT_RE.fullmatch(line) for line in lines)
    assert sum(line.startswith("g0.") for line in lines) == mp.GOAL_KINDS


@pytest.mark.parametrize("value,shown", [(True, "true"), (False, "false"), (1, "1"), (0, "0"), ("да", "other"),
                                         (None, "other")])
def test_counter_shows_how_the_autogoals_flag_is_written(value, shown):
    counter = {**Metrika().counter("m0")["counter"], "autogoals_enabled": value}
    assert dict(by(probe(Metrika(m0=(200, {"counter": counter}))))["m0"].fields)["autogoals"] == shown
