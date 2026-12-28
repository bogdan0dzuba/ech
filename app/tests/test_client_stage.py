"""Этап подключения и состояние четырех источников для админки «Клиенты» (client_stage): сценарии и согласие со
страницей «Здоровье сайта» клиента (site_health.build)."""
import threading
import uuid
from datetime import timedelta

import pytest
from sqlalchemy import event, select, text, update

from echo_api import client_overview, client_progress, client_rows, publish_connection, site_setup
from echo_api import client_stage as cs
from echo_api import fresh_numbers as fn
from echo_api import google_oauth as go
from echo_api import site_health as sh
from echo_api.models import (
    AppUser,
    Client,
    ClientBlog,
    Connection,
    Membership,
    RepoAccess,
    Site,
    SiteMetricHistory,
    SiteSetup,
    WpCredential,
    now,
)


def make(db, name="Клиент", site=True, yandex=None, google=None, **site_over):
    """Клиент с владельцем. yandex/google: статус подключения (active, needs_action, revoked) или None."""
    cid = uuid.uuid4()
    db.add(Client(id=cid, name=name, slug="c-" + cid.hex[:8]))
    user = AppUser(email=cid.hex[:8] + "@example.test", display_name="Владелец")
    db.add(user)
    db.flush()
    db.add(Membership(user_id=user.id, client_id=cid, role="owner"))
    if site:
        values = {"client_id": cid, "url": "https://%s.example.test" % cid.hex[:6], "engine": "other"}
        values.update(site_over)
        db.add(Site(**values))
    for provider, status in (("yandex", yandex), ("google", google)):
        if status:
            scopes = " ".join(go.SCOPES) if provider == "google" else ""
            db.add(Connection(client_id=cid, provider=provider, provider_uid="u", status=status, scopes=scopes,
                              reason="refresh_rejected" if status == "needs_action" else None, checked_at=now(),
                              check_result="ok"))
    db.commit()
    return cid


def rec(db, cid, source, data, **kw):
    site = db.scalar(select(Site).where(Site.client_id == cid))
    if sh.SOURCES[source].get("period") and "period_to" not in kw:
        got = kw.get("fetched_at") or now()
        kw["period_from"], kw["period_to"] = got - timedelta(days=31), got - timedelta(days=1)
    assert sh.record(db, cid, source, sh.subject_of(source, site), data, **kw)


def states(db, cid):
    return {k: v["state"] for k, v in cs.source_states(db, [cid])[cid].items()}


CHOSEN = {"url": "https://example.test", "metrika_counter_id": 114964106,
          "webmaster_host_id": "https:example.test:443", "wm_state": "VERIFIED", "wm_checked_at": now()}


def test_stages_in_order(db):
    a = make(db, site=False)
    b = make(db)
    c = make(db, yandex="active")
    d = make(db, yandex="active", **CHOSEN)
    e = make(db, yandex="active", engine="other", blog_place="path", blog_url="https://x.example.test/blog/",
             **CHOSEN)
    out = cs.stages(db, [a, b, c, d, e], publish_connection.states)
    # решение 926: этап это готовность аналитики; публикация отдельно и этап не меняет
    assert [out[x]["stage"] for x in (a, b, c, d, e)] == ["registered", "site_added", "connecting",
                                                          "analytics_connected", "analytics_connected"]
    assert out[e]["publish"] == "manual" and out[d]["publish"] == "action_required"
    # «Готов к работе» (поручение 18.12, п. 4; Issue 915) производной отметкой: аналитика и публикация вместе
    assert out[e]["ready"] is True and out[e]["status"] == "ready"
    assert out[d]["ready"] is False and out[d]["status"] == "analytics_connected"
    assert out[a]["publish"] is None  # без сайта публикацию не проверяем
    # блог подключен (раздел сайта) раньше аналитики: готовность публикации видна, этап остается «подключает аналитику»
    f = make(db, yandex="active", engine="other", blog_place="path", blog_url="https://y.example.test/blog/")
    out = cs.stages(db, [b, c, f], publish_connection.states)
    assert out[f]["stage"] == "connecting" and out[f]["publish"] == "manual"
    assert out[f]["ready"] is False and out[f]["status"] == "connecting"  # публикация без аналитики не «готов»
    assert out[b]["publish"] == "action_required" and out[c]["publish"] == "action_required"
    # сайт отключен владельцем (решение 917): «Готов к работе» снимается, этап аналитики прежний (приемка PR 926, С2)
    db.get(Client, e).site_off_at = now()
    db.flush()
    out = cs.stages(db, [e], publish_connection.states)
    assert out[e]["stage"] == "analytics_connected" and out[e]["ready"] is False
    assert out[e]["status"] == "analytics_connected"


def test_sources_not_connected_and_todo(db):
    no_site = make(db, site=False)
    assert set(states(db, no_site).values()) == {"off"}
    plain = make(db)  # сайт есть, ничего не подключено
    assert states(db, plain) == {"metrika": "off", "webmaster": "off", "gsc": "off", "ga4": "off"}
    started = make(db, yandex="active")  # подключено, но счетчик и сайт не выбраны
    assert states(db, started)["metrika"] == "todo" and states(db, started)["webmaster"] == "todo"
    google = make(db, google="active", gsc_site_url="sc-domain:example.test")
    assert states(db, google)["gsc"] == "ok" and states(db, google)["ga4"] == "todo"  # «выбран», без «ждем данных»


def test_numbers_fresh_stale_and_failed(db):
    cid = make(db, yandex="active", **CHOSEN)
    assert states(db, cid)["metrika"] == "waiting"  # выбрано, чисел еще нет: не ноль и не «нет подключения»
    rec(db, cid, "goals", {"visits": 5})
    rec(db, cid, "search", {"impressions": 10, "clicks": 1, "avg_position": 3.5})
    assert states(db, cid)["metrika"] == "ok" and states(db, cid)["webmaster"] == "ok"
    sh.record_error(db, cid, "goals", "114964106", "yandex_unavailable")
    assert states(db, cid)["metrika"] == "error"  # техническая ошибка сбора: разбираемся мы (решение 946)
    # разовый сбой при свежих числах: желтый, «Нужно внимание» не ставит (приемка PR 946, Н3)
    info = cs.stages(db, [cid])[cid]
    assert info["sources"]["metrika"]["grace"] is True and client_overview.problem_of(info) is False
    lasting = make(db, yandex="active", **CHOSEN)
    rec(db, lasting, "goals", {"visits": 5}, fetched_at=now() - timedelta(days=3))
    rec(db, lasting, "search", {"impressions": 10, "clicks": 1, "avg_position": 3.5})
    sh.record_error(db, lasting, "goals", "114964106", "timeout")
    info = cs.stages(db, [lasting])[lasting]
    assert info["sources"]["metrika"]["grace"] is False and client_overview.problem_of(info) is True
    # сбор остановился после ошибки: срок от сейчас, а не от попытки (приемка PR 946, Д2 и С3)
    stopped = make(db, yandex="active", **CHOSEN)
    rec(db, stopped, "goals", {"visits": 5}, fetched_at=now() - timedelta(days=10))
    sh.record_error(db, stopped, "goals", "114964106", "yandex_unavailable",
                    started_at=now() - timedelta(days=10) + timedelta(hours=1))  # С3: одна ошибка, потом тишина
    assert cs.source_states(db, [stopped])[stopped]["metrika"]["grace"] is False
    bare = make(db, yandex="active", **CHOSEN)  # чисел не было никогда: ошибка сразу требует внимания
    sh.record_error(db, bare, "goals", "114964106", "yandex_unavailable")
    assert cs.source_states(db, [bare])[bare]["metrika"]["grace"] is False
    sh.record_error(db, cid, "goals", "114964106", "token_rejected")
    assert states(db, cid)["metrika"] == "reauth"
    sh.record_error(db, cid, "goals", "114964106", "not_found")
    assert states(db, cid)["metrika"] == "problem"  # счетчик пропал: действие клиента
    old = make(db, yandex="active", **CHOSEN)
    rec(db, old, "goals", {"visits": 5}, fetched_at=now() - timedelta(days=20))
    assert states(db, old)["metrika"] == "stale"


def fresh(db, cid, visits, ago=0):
    """Оперативные числа Метрики последних дней (решение 937): строки grain fresh по нынешнему счетчику."""
    day = fn._today() - timedelta(days=ago)  # noqa: SLF001
    db.add(SiteMetricHistory(client_id=cid, source="goals", subject="114964106", day=day, grain=fn.GRAIN,
                             origin="observed", data={"visits": visits}, fetched_at=now()))
    db.commit()


def test_metrika_without_visits_is_not_a_problem(db, monkeypatch):
    """echo-ai.tech 18.12: счетчик встал сегодня, окно анализа кончается раньше, Метрика ответила «визитов нет»
    (no_rows, решение 876). Это подключено и проверено, а не сбой: не красный значок и не «Нужно внимание»."""
    cid = make(db, yandex="active", **CHOSEN)
    rec(db, cid, "search", {"impressions": 10, "clicks": 1, "avg_position": 3.5})
    sh.record_error(db, cid, "goals", "114964106", "no_rows")
    got = cs.source_states(db, [cid])[cid]["metrika"]
    assert got["state"] == "no_visits" and got["reason"] == "metrika_no_visits"
    assert got["checked"] == "data" and got["checked_at"] and got["fresh_visits"] is None
    info = cs.stages(db, [cid])[cid]
    assert info["stage"] == "analytics_connected" and client_overview.problem_of(info) is False
    assert cs.next_action(info["stage"], info["sources"]) == {"code": "check_counter", "who": "client",
                                                              "reason": "metrika_no_visits"}
    monkeypatch.setenv("ECHO_FRESH_NUMBERS", "on")
    fresh(db, cid, 3, ago=60)  # строка двухмесячной давности (сбор падал): не «визиты в последних днях» (С2)
    assert cs.source_states(db, [cid])[cid]["metrika"]["fresh_visits"] is None
    fresh(db, cid, 7)  # в последних днях визиты есть: окно анализа их еще не включило
    monkeypatch.setenv("ECHO_FRESH_NUMBERS", "off")  # выключенный сбор: на прежние строки не опираемся
    assert cs.source_states(db, [cid])[cid]["metrika"]["fresh_visits"] is None
    monkeypatch.setenv("ECHO_FRESH_NUMBERS", "on")
    info = cs.stages(db, [cid])[cid]
    assert info["sources"]["metrika"]["fresh_visits"] is True
    assert cs.next_action(info["stage"], info["sources"])["code"] == "visits_delayed"
    # числа прежнего счетчика не считаются
    db.get(Site, db.scalar(select(Site.id).where(Site.client_id == cid))).metrika_counter_id = 555
    db.commit()
    assert cs.source_states(db, [cid])[cid]["metrika"]["fresh_visits"] is None


def test_tech_error_keeps_analytics_connected_through_full_path(db):
    """Решение 946, приемка «сломай» С4: техническая ошибка сбора (за нами) не возвращает клиента в «подключает
    аналитику», не снимает «Готов к работе», а «Ход работы» (решение 950) ставит шаг данных за командой."""
    from echo_api import client_progress as cp

    cid = make(db, yandex="active", engine="other", blog_place="path", blog_url="https://x.example.test/blog/",
               **CHOSEN)
    rec(db, cid, "goals", {"visits": 5})
    rec(db, cid, "search", {"impressions": 10, "clicks": 1, "avg_position": 3.5})
    before = cs.stages(db, [cid], publish_connection.states)[cid]
    assert before["stage"] == "analytics_connected" and before["ready"] is True
    for code in ("yandex_unavailable", "timeout"):
        sh.record_error(db, cid, "goals", "114964106", code)
        info = cs.stages(db, [cid], publish_connection.states)[cid]
        assert info["sources"]["metrika"]["state"] == "error"
        assert info["stage"] == "analytics_connected" and info["ready"] is True
        steps = {s["key"]: s for s in cp.build(db, db.get(Client, cid))["steps"]}
        assert steps["yandex"]["done"] is True
        assert steps["data"]["code"] == "tech_error_metrika" and steps["data"]["who"] == "team"
    # доступ отклонен: это уже не техника, подключение снова за клиентом
    sh.record_error(db, cid, "goals", "114964106", "token_rejected")
    info = cs.stages(db, [cid], publish_connection.states)[cid]
    assert info["stage"] == "connecting" and info["ready"] is False


def test_optional_google_does_not_raise_attention(db):
    """GSC и GA4 необязательны (решение 802): их сбой виден на значке, но клиента в «Нужно внимание» не ставит."""
    cid = make(db, yandex="active", google="needs_action", gsc_site_url="sc-domain:example.test", **CHOSEN)
    rec(db, cid, "goals", {"visits": 5})
    rec(db, cid, "search", {"impressions": 10, "clicks": 1, "avg_position": 3.5})
    info = cs.stages(db, [cid])[cid]
    assert info["sources"]["gsc"]["state"] == "reauth" and client_overview.problem_of(info) is False
    assert cs.next_action(info["stage"], info["sources"])["code"] == "fix_google"


def test_needs_action_and_rights(db):
    cid = make(db, yandex="needs_action", **CHOSEN)
    assert states(db, cid)["metrika"] == "reauth" and states(db, cid)["webmaster"] == "reauth"
    other = make(db, yandex="active", **{**CHOSEN, "wm_state": "VERIFICATION_FAILED"})
    assert states(db, other)["webmaster"] == "problem"


def test_google_needs_action_and_no_rows(db):
    cid = make(db, google="needs_action", gsc_site_url="sc-domain:example.test")
    assert states(db, cid)["gsc"] == "reauth"
    # свежесть чисел Google админу не раскрывается и через «разовый сбой» (решение 110, приемка PR 946, Д1)
    fresh_g = make(db, google="active", gsc_site_url="sc-domain:example.test")
    rec(db, fresh_g, "google_search", {"impressions": 5, "clicks": 0, "ctr": 0.0, "avg_position": 4.0})
    sh.record_error(db, fresh_g, "google_search", "sc-domain:example.test", "unavailable")
    got = cs.source_states(db, [fresh_g])[fresh_g]["gsc"]
    assert got["state"] == "error" and got["grace"] is False and got["checked"] == "access"
    ok = make(db, google="active", gsc_site_url="sc-domain:example.test", ga4_property_id="12345")
    rec(db, ok, "google_search", {"impressions": 5, "clicks": 0, "ctr": 0.0, "avg_position": 4.0})
    rec(db, ok, "google_traffic", {"sessions": 3, "users": 2})
    assert states(db, ok)["gsc"] == "ok" and states(db, ok)["ga4"] == "ok"


def test_google_freshness_and_no_rows_are_not_visible(db):
    """Решение 110: данные давние и «Google не вернул строк» видит только клиент; админу одно состояние."""
    stale = make(db, google="active", gsc_site_url="sc-domain:example.test", ga4_property_id="12345")
    rec(db, stale, "google_search", {"impressions": 5, "clicks": 0, "ctr": 0.0, "avg_position": 4.0},
        fetched_at=now() - timedelta(days=60))
    rec(db, stale, "google_traffic", {"sessions": 3, "users": 2}, fetched_at=now() - timedelta(days=60))
    assert states(db, stale)["gsc"] == "ok" and states(db, stale)["ga4"] == "ok"
    empty = make(db, google="active", gsc_site_url="sc-domain:example.test")
    sh.record_error(db, empty, "google_search", "sc-domain:example.test", "no_rows")
    assert states(db, empty)["gsc"] == "ok"


SCENARIOS = {
    "nothing": dict(),
    "no_site": dict(site=False),
    "yandex_only": dict(yandex="active"),
    "chosen": dict(yandex="active", **CHOSEN),
    "chosen_numbers": dict(yandex="active", numbers=True, **CHOSEN),
    "revoked": dict(yandex="revoked", **CHOSEN),
    "needs_action": dict(yandex="needs_action", **CHOSEN),
    "wm_failed": dict(yandex="active", **{**CHOSEN, "wm_state": "VERIFICATION_FAILED"}),
    "wm_checking": dict(yandex="active", **{**CHOSEN, "wm_state": "IN_PROGRESS"}),
    "google_chosen": dict(google="active", gsc_site_url="sc-domain:example.test", ga4_property_id="1"),
    "google_needs": dict(google="needs_action", gsc_site_url="sc-domain:example.test"),
    # решение 946: проверка без визитов, отклоненный доступ и техническая ошибка различаются
    "metrika_no_visits": dict(yandex="active", error="no_rows", **CHOSEN),
    "metrika_token": dict(yandex="active", error="token_rejected", **CHOSEN),
    "metrika_down": dict(yandex="active", error="yandex_unavailable", **CHOSEN),
    "metrika_gone": dict(yandex="active", error="not_found", **CHOSEN),
}


def _built(status: str, reason: str | None) -> str:
    """Состояние из ответа «Здоровья сайта» клиента в словах списка админки."""
    if status in ("ok", "stale"):
        return status
    if status == "pending":
        return "waiting"
    if reason == "metrika_no_visits":
        return "no_visits"
    if status == "error":
        if reason in ("token_rejected", "forbidden", "scope_missing"):
            return "reauth"
        return "problem" if reason == "not_found" else "error"
    if status == "action_required":
        # подключение Google помечено «нужно действие»: заново разрешить доступ (решение 946)
        return "reauth" if (reason or "").startswith("google_") else "problem"
    if status == "not_connected":
        return "off"
    if reason in ("counter_not_selected", "host_not_selected", "gsc_not_selected", "ga4_not_selected"):
        return "todo"
    if reason in ("site_missing", "google_not_connected", "google_scope_not_granted"):
        return "off"
    return "waiting"


@pytest.mark.parametrize("name", sorted(SCENARIOS))
def test_list_states_match_client_health_page(db, name):
    over = dict(SCENARIOS[name])
    numbers = over.pop("numbers", False)
    error = over.pop("error", None)
    cid = make(db, **over)
    if error:
        sh.record_error(db, cid, "goals", "114964106", error)
    if numbers:
        rec(db, cid, "goals", {"visits": 5})
        rec(db, cid, "search", {"impressions": 10, "clicks": 1, "avg_position": 3.5})
    mine = states(db, cid)
    built = {s["key"]: s for s in sh.build(db, cid)["sources"]}
    pick = lambda key: _built(built[key]["status"], built[key]["reason"])  # noqa: E731
    expect = {"metrika": pick("goals"), "gsc": pick("google_search"), "ga4": pick("google_traffic")}
    for key in ("gsc", "ga4"):  # решение 110: у Google свежесть и «нет строк» админу не видны
        if expect[key] in ("stale", "waiting"):
            expect[key] = "ok"
    rights, search = pick("webmaster"), pick("search")
    expect["webmaster"] = rights if rights != "ok" else search
    if built["connection"]["status"] == "action_required":  # клиенту «нужно действие» видно по подключению Яндекса
        expect["metrika"] = expect["webmaster"] = "reauth"
    assert mine == expect, (name, mine, expect)


def test_next_action_order():
    src = lambda **k: {key: {"state": k.get(key, "ok"), "reason": None} for key in cs.SOURCE_KEYS}  # noqa: E731
    assert cs.next_action("registered", src())["code"] == "add_site"
    assert cs.next_action("site_added", src(metrika="off", webmaster="off"))["code"] == "connect_yandex"
    assert cs.next_action("connecting", src(metrika="problem"))["code"] == "fix_metrika"
    assert cs.next_action("connecting", src(webmaster="reauth"))["code"] == "reconnect_webmaster"
    assert cs.next_action("analytics_connected", src(metrika="error")) == {"code": "tech_error_metrika", "who": "team",
                                                                            "reason": None}
    assert cs.next_action("analytics_connected", src(ga4="error"))["code"] == "tech_error_google"
    # данных нет у самого Яндекса (№1206, замечание 50): ждем с причиной, но счетчик без визитов важнее
    late = src(webmaster="waiting")
    late["webmaster"]["reason"] = "wm_not_loaded"
    assert cs.next_action("analytics_connected", late) == {"code": "wait_first_data", "who": "team",
                                                           "reason": "wm_not_loaded"}
    assert client_progress._data("analytics_connected", late)["text"].startswith("Яндекс еще собирает данные")
    late["metrika"]["state"] = "no_visits"
    assert cs.next_action("analytics_connected", late)["code"] == "check_counter"
    late["metrika"]["state"] = "waiting"
    assert cs.next_action("analytics_connected", late) == {"code": "wait_first_data", "who": "team"}
    assert cs.next_action("analytics_connected", src(ga4="todo"))["code"] == "none"  # GA4 не выбран: не шаг
    assert cs.next_action("connecting", src(metrika="todo"))["code"] == "pick_counter"
    assert cs.next_action("connecting", src(webmaster="todo"))["code"] == "pick_host"
    assert cs.next_action("analytics_connected", src(metrika="waiting"))["code"] == "wait_first_data"
    assert cs.next_action("analytics_connected", src())["who"] == "none"
    assert cs.next_action("analytics_connected", src(gsc="problem"))["code"] == "fix_google"


def test_next_publish_separate():
    """Решение 926: публикация своим действием; ждущий блог не прячет ожидание первых чисел и сбой Google."""
    assert cs.next_publish(False, None) == {"code": "add_site", "who": "client"}
    assert cs.next_publish(True, None) == {"code": "publish_unknown", "who": "team"}
    assert cs.next_publish(True, {"state": "team_pending"}) == {"code": "publish_team_pending", "who": "team",
                                                                "reason": None}
    fix = cs.next_publish(True, {"state": "action_required", "fix": "connect_blog"})
    assert fix == {"code": "publish_action_required", "who": "client", "reason": "connect_blog"}
    assert cs.next_publish(True, {"state": "connected"})["who"] == "none"
    assert cs.next_publish(True, {"state": "manual"})["who"] == "none"


def _variants(db):
    """По клиенту на каждый способ публикации и на его поломку, и клиент без сайта."""
    ids = {"no_site": make(db, site=False), "none": make(db), "manual": make(db, blog_place="path",
           blog_url="https://x.example.test/blog/"), "tilda": make(db, engine="tilda", tilda_project_id="7",
                                                                         tilda_feed_url="https://x.example.test/tilda/"),
           "engine": make(db)}
    for key, status, host in (("wp", "active", None), ("wp_broken", "needs_action", None),
                              ("wp_moved", "active", "https://old.example.test")):
        ids[key] = make(db, engine="wordpress")
        url = host or db.scalar(select(Site.url).where(Site.client_id == ids[key]))
        db.add(WpCredential(client_id=ids[key], site_url=url, username="echo", app_password_enc=b"x", status=status,
                            reason="credentials" if status == "needs_action" else None))
    db.add(WpCredential(client_id=ids["engine"], site_url="https://e.example.test", username="echo",
                        app_password_enc=b"x", status="active"))
    for key, status in (("repo", "active"), ("repo_broken", "needs_action")):
        ids[key] = make(db, engine="static")
        db.add(RepoAccess(client_id=ids[key], repo="owner/" + key, token_enc=b"x", token_last4="0000",
                          consented_at=now(), status=status))
    for key, verified in (("blog", now()), ("blog_dns", None)):
        ids[key] = make(db, blog_place="subdomain")
        site_host = db.scalar(select(Site.url).where(Site.client_id == ids[key])).removeprefix("https://")
        db.add(ClientBlog(client_id=ids[key], host="blog." + site_host, enabled=True,
                          verify_token=key, verified_at=verified))
    db.commit()
    return ids


def test_publish_states_of_a_list_are_the_same_as_one_by_one(db):
    ids = _variants(db)
    many = publish_connection.states(db, ids.values())
    assert many == {cid: publish_connection.status(db, cid)["state"] for cid in ids.values()}
    assert len(set(many.values())) >= 4, many  # варианты разные: сравнение не пустое


def test_publish_states_do_not_ask_per_client(db):
    """500 клиентов: список открывался 5 секунд, на каждого уходило по 10 запросов."""
    ids, seen, me = list(_variants(db).values()), [], threading.get_ident()

    def asked(n):
        seen.clear()
        db.expire_all()
        publish_connection.states(db, ids[:n])
        return len(seen)

    def note(*a):
        # событие общее на движок: запрос фонового потока, оставшегося от соседнего теста, не считается
        if threading.get_ident() == me:
            seen.append(a[2])
    event.listen(db.bind, "before_cursor_execute", note)
    try:
        assert asked(2) == asked(len(ids)) == 5, seen  # при повторе видно сам лишний запрос
    finally:
        event.remove(db.bind, "before_cursor_execute", note)


def test_one_broken_client_does_not_hide_the_others(db, monkeypatch):
    ids = _variants(db)
    real = publish_connection.site_target

    def target(session, cid):
        if cid == ids["wp"]:
            session.execute(text("SELECT 1 / 0"))  # сбой запроса: без отката упали бы и все следующие
        return real(session, cid)
    expected = publish_connection.states(db, ids.values())
    monkeypatch.setattr(publish_connection, "site_target", target)
    assert publish_connection.states(db, ids.values()) == {**expected, ids["wp"]: None}
    assert db.scalar(select(1)) == 1  # список дальше читает той же сессией
    assert "echo_client_rows" not in db.info  # прочитанное заранее не переживает список


def test_client_outside_the_list_is_still_read(db):
    known, outside = make(db), make(db)
    with client_rows.reading(db, [known], Site):
        assert client_rows.one(db, Site, outside).client_id == outside
        assert client_rows.one(db, WpCredential, known) is None  # таблица не прочитана заранее: обычный запрос


def _sources(metrika="todo", webmaster="todo", reason=None, **rest):
    rows = {"metrika": metrika, "webmaster": webmaster, "gsc": "off", "ga4": "off", **rest}
    return {k: {"state": v, "reason": reason if k == "webmaster" else None} for k, v in rows.items()}


@pytest.mark.parametrize(("needs", "sources", "want"), [
    # пустой аккаунт клиента: ждут подтверждения аккаунта, а не выбора счетчика, которого нет (Issue #1206)
    (["check_account"], {},
     {"code": "site_setup", "who": "team", "reason": "check_account", "urgent": True, "by_link": False}),
    (["install_plugin"], {},
     {"code": "site_setup", "who": "client", "reason": "install_plugin", "urgent": True, "by_link": False}),
    (["counter_unknown", "write_consent"], {},
     {"code": "site_setup", "who": "client", "reason": "write_consent", "urgent": True, "by_link": True}),
    ([], {}, {"code": "setup_running", "who": "team"}),
    (["counter_unknown"], {}, {"code": "setup_running", "who": "team"}),
    (["connect_yandex"], {}, {"code": "setup_running", "who": "team"}),  # доступ уже дали, отметка устарела
    # токен отвергнут, подключение еще числится рабочим: «делать ничего не нужно» неправда
    (["reconnect_yandex"], {}, {"code": "reconnect_metrika", "who": "client", "reason": None}),
    (["choose_counter"], {}, {"code": "pick_counter", "who": "client"}),
    (["choose_counter"], {"metrika": "ok", "webmaster": "ok"}, None),
    (["install_code"], {"metrika": "no_visits", "webmaster": "ok"},
     {"code": "site_setup", "who": "client", "reason": "install_code", "urgent": False, "by_link": False}),
    # на сайте визитов нет: это важнее прежнего счетчика в блоге
    (["blog_old_counter"], {"metrika": "no_visits", "webmaster": "ok"},
     {"code": "check_counter", "who": "client", "reason": None}),
    (["blog_old_counter"], {"metrika": "ok", "webmaster": "ok"},
     {"code": "site_setup", "who": "team", "reason": "blog_old_counter", "urgent": False, "by_link": False}),
    (["install_plugin"], {"metrika": "ok", "webmaster": "problem", "reason": "verification_needed"},
     {"code": "site_setup", "who": "client", "reason": "install_plugin", "urgent": True, "by_link": False}),
    (["install_code"], {"metrika": "reauth"}, {"code": "reconnect_metrika", "who": "client", "reason": None}),
    (["install_code"], {"metrika": "ok", "webmaster": "problem", "reason": "host_mismatch"},
     {"code": "fix_webmaster", "who": "client", "reason": "host_mismatch"}),
])
def test_running_setup_names_the_step(needs, sources, want):
    got = cs.next_action("connecting", _sources(**sources), {"needs": [{"code": c} for c in needs]})
    assert got == want if want else got["code"] == "none"


def _code_of(sources, **setup):
    return cs.next_action("connecting", sources, {"needs": [], **setup})["code"]


def test_setup_does_not_hide_lost_webmaster_rights():
    """Права были подтверждены и пропали: настройка их заново не проверяет, шаг называет Вебмастер."""
    sources = _sources(metrika="ok", webmaster="problem", reason="verification_needed")
    assert _code_of(sources, verified=True) == "fix_webmaster"
    assert _code_of(sources, verified=False) == "setup_running"


def test_expired_setup_asks_to_continue():
    setup = {"needs": [{"code": "check_account"}], "expired": True}
    got = cs.next_action("connecting", _sources(), setup)
    assert (got["code"], got["who"], got["reason"], got["urgent"]) == ("site_setup", "team", "expired", True)
    assert cs.next_action("connecting", _sources(metrika="ok", webmaster="ok"), setup)["code"] == "none"


def test_without_setup_the_former_step_stays():
    assert cs.next_action("connecting", _sources()) == {"code": "pick_counter", "who": "client"}


def test_stage_carries_only_the_running_setup_of_this_address(db):
    cid = make(db, yandex="active")
    site = db.scalar(select(Site).where(Site.client_id == cid))
    user = db.scalar(select(Membership.user_id).where(Membership.client_id == cid))
    setup = lambda: cs.stages(db, [cid], publish_connection.states)[cid]["setup"]  # noqa: E731
    assert setup() is None
    site_setup.start(db, cid, user_id=user, actions=["counter_create"], version=site_setup.CONSENT_VERSION)
    db.execute(update(SiteSetup).values(needs=[{"code": "check_account"}]))
    db.commit()
    assert [n["code"] for n in setup()["needs"]] == ["check_account"]
    assert (setup()["expired"], setup()["verified"]) == (False, False)
    db.execute(update(SiteSetup).values(status="expired"))
    site.wm_state = "VERIFIED"
    db.commit()
    assert (setup()["expired"], setup()["verified"]) == (True, True)
    db.execute(update(SiteSetup).values(status="done"))
    db.commit()
    assert setup() is None
    db.execute(update(SiteSetup).values(status="active"))
    site.url = "https://moved.example.test"
    db.commit()
    assert setup() is None  # настраивали прежний адрес


def test_first_rights_check_error_is_not_connected(db):
    """Issue #965: первая проверка прав вернула непонятное (INTERNAL_ERROR), прав еще не было: не «аналитика
    подключена» и не «Готов к работе», хотя это техническая ошибка и разбираемся мы."""
    cid = make(db, yandex="active", engine="other", blog_place="path", blog_url="https://x.example.test/blog/",
               **{**CHOSEN, "wm_state": "INTERNAL_ERROR"})
    rec(db, cid, "goals", {"visits": 5})
    info = cs.stages(db, [cid], publish_connection.states)[cid]
    wm_source = info["sources"]["webmaster"]
    assert (wm_source["state"], wm_source["reason"], wm_source["checked"]) == ("error", "yandex_error", "access")
    assert info["stage"] == "connecting" and info["ready"] is False
    assert cs.next_action(info["stage"], info["sources"])["code"] == "tech_error_webmaster"


def test_night_errors_keep_connected_analytics(db):
    """Issue #965: уже подключенное не снимается ни ночным сбоем сбора, ни непонятным ответом повторной проверки прав,
    пока есть числа этого сайта. Числа прежнего сайта прав на новый не доказывают."""
    cid = make(db, yandex="active", **CHOSEN)
    rec(db, cid, "goals", {"visits": 5})
    rec(db, cid, "search", {"impressions": 10, "clicks": 1, "avg_position": 3.5})
    sh.record_error(db, cid, "search", sh.norm_subject(CHOSEN["webmaster_host_id"]), "yandex_unavailable")
    assert cs.stages(db, [cid])[cid]["stage"] == "analytics_connected"
    db.execute(update(Site).where(Site.client_id == cid).values(wm_state="INTERNAL_ERROR"))
    db.commit()
    info = cs.stages(db, [cid])[cid]
    assert info["sources"]["webmaster"]["reason"] == "yandex_error" and info["stage"] == "analytics_connected"
    db.execute(update(Site).where(Site.client_id == cid).values(webmaster_host_id="https:new.example.test:443",
                                                                 url="https://new.example.test"))
    db.commit()
    assert cs.stages(db, [cid])[cid]["stage"] == "connecting"


def _wm_chosen(db, wm_state):
    cid = make(db, yandex="active", **{**CHOSEN, "wm_state": wm_state, "wm_checked_at": None})
    rec(db, cid, "goals", {"visits": 5})
    return cid


def _step_text(db, cid, key="yandex"):
    return {s["key"]: s for s in client_progress.build(db, db.get(Client, cid))["steps"]}[key]


def test_rights_never_read_are_not_connected(db):
    """Issue #1447: права на выбранный сайт ни разу не прочитаны и чисел по нему нет: не «аналитика подключена»."""
    cid = _wm_chosen(db, None)
    info = cs.stages(db, [cid])[cid]
    assert info["sources"]["webmaster"]["reason"] == "not_checked_yet" and info["stage"] == "connecting"
    assert cs.next_action(info["stage"], info["sources"]) == {"code": "wait_first_data", "who": "team"}
    step = _step_text(db, cid)
    assert step["code"] == "wait_first_data" and "еще не подтверждены" in step["text"]
    rec(db, cid, "search", {"impressions": 10, "clicks": 1, "avg_position": 3.5})  # числа есть: права были
    assert cs.stages(db, [cid])[cid]["stage"] == "analytics_connected"


def test_unclear_rights_step_names_the_team(db):
    """Issue #1450: причина технической ошибки проверки прав не теряется в ходе работы."""
    cid = _wm_chosen(db, "INTERNAL_ERROR")
    step = _step_text(db, cid)
    assert step["code"] == "tech_error_webmaster.yandex_error" and step["who"] == "team"
    assert "клиенту делать ничего не нужно" in step["text"]


@pytest.mark.parametrize("wm_state", [None, "INTERNAL_ERROR"])
def test_numbers_of_former_access_do_not_prove_rights(db, wm_state):
    """Issue #1450: переподключение другим аккаунтом и тот же сайт: прежние числа прав нового не подтверждают."""
    cid = _wm_chosen(db, wm_state)
    rec(db, cid, "search", {"impressions": 10}, fetched_at=now() - timedelta(days=2))
    assert cs.stages(db, [cid])[cid]["stage"] == "analytics_connected"
    db.execute(update(Connection).where(Connection.client_id == cid).values(attempt_at=now() - timedelta(days=1)))
    db.commit()
    assert cs.stages(db, [cid])[cid]["stage"] == "connecting"
    rec(db, cid, "search", {"impressions": 11})  # новый доступ прочитал числа
    assert cs.stages(db, [cid])[cid]["stage"] == "analytics_connected"


@pytest.mark.parametrize("code", ["forbidden", "not_found"])
def test_refused_rights_are_not_restored_by_unclear_check(db, code):
    """Issue #1450: сбор получил отказ по сайту, а повторная проверка прав ответила непонятно: не «Готов к работе»."""
    cid = _wm_chosen(db, "INTERNAL_ERROR")
    rec(db, cid, "search", {"impressions": 10})
    assert cs.stages(db, [cid])[cid]["stage"] == "analytics_connected"
    sh.record_error(db, cid, "search", sh.norm_subject(CHOSEN["webmaster_host_id"]), code)
    info = cs.stages(db, [cid])[cid]  # отказ новее проверки прав: действовать клиенту
    assert info["stage"] == "connecting" and info["sources"]["webmaster"]["state"] == "problem"
    assert cs.next_action(info["stage"], info["sources"])["who"] == "client"
    db.execute(update(Site).where(Site.client_id == cid).values(wm_checked_at=now() + timedelta(minutes=1)))
    db.commit()  # повторная проверка после отказа ответила непонятно: отказ не забыт
    info = cs.stages(db, [cid])[cid]
    assert info["stage"] == "connecting" and info["sources"]["webmaster"]["reason"] == "yandex_error"


@pytest.mark.parametrize("wm_state", [None, "IN_PROGRESS", "INTERNAL_ERROR"])
def test_refusal_of_former_access_does_not_blame_the_client(db, wm_state):
    cid = _wm_chosen(db, wm_state)
    sh.record_error(db, cid, "search", sh.norm_subject(CHOSEN["webmaster_host_id"]), "forbidden")
    assert cs.stages(db, [cid])[cid]["sources"]["webmaster"]["reason"] == "verification_needed"
    db.execute(update(Connection).where(Connection.client_id == cid).values(attempt_at=now() + timedelta(minutes=1)))
    db.commit()
    info = cs.stages(db, [cid])[cid]
    assert info["sources"]["webmaster"]["state"] != "problem" and info["stage"] == "connecting"


def test_running_verification_is_not_connected(db):
    cid = _wm_chosen(db, "IN_PROGRESS")
    info = cs.stages(db, [cid])[cid]
    assert info["sources"]["webmaster"]["reason"] == "verification_running" and info["stage"] == "connecting"
    rec(db, cid, "search", {"impressions": 10})
    assert cs.stages(db, [cid])[cid]["stage"] == "analytics_connected"
