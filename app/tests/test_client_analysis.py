"""Этапы анализа бизнеса и сайта (решение 958): client_analysis, GET /api/analysis, досылка первой диагностики
сервером (site_plan_service.sweep_once), строка analysis в echo-ctl numbers. Сеть подменена: сайт и Яндекс не
вызываются."""
import itertools
from datetime import UTC, datetime, timedelta

import pytest
from helpers import sign_in
from sqlalchemy import select, text
from test_numbers_summary import add_site, new_client, summary
from test_site_plan_api import FakeTools, H, Hold, save_site

from echo_api import client_analysis as ca
from echo_api import site_plan_service as svc
from echo_api import site_probe, strategy_service, strategy_steps
from echo_api.database import session_factory
from echo_api.main import app
from echo_api.models import AiPanel, AiPanelQuestion, AiProbeAnswer, AiProbeRun, Brief, Client, Site, SitePlan, WmQuery

HOST = "https:lida-ai.ru:443"  # сайт Вебмастера из add_site (test_numbers_summary)


@pytest.fixture
def auto(monkeypatch):
    monkeypatch.setenv("ECHO_SITE_AUTO_PLAN", "on")
    t = FakeTools()
    app.dependency_overrides[svc.get_tools] = lambda: t
    app.dependency_overrides[svc.get_runner] = lambda: svc.InlineRunner()
    yield t


def by_key(body):
    return {s["key"]: s for s in body["stages"]}


def one(db, cid, auto_on=True):
    db.expire_all()
    return ca.stages(db, [cid], auto_on)[cid]


def client_id(db):
    return db.scalar(select(Client.id))


def test_without_site_every_stage_says_why_and_nothing_is_done(web, db, gw):
    sign_in(web)
    r = web.get("/api/analysis")
    assert r.status_code == 200
    body = r.json()
    assert [s["key"] for s in body["stages"]] == list(ca.KEYS)
    st = by_key(body)
    assert st["site"]["state"] == "action" and st["site"]["reason"] == "no_site"
    assert all(s["state"] != "done" for s in body["stages"])  # нет данных не «готово»
    assert all(s["state"] in ca.STATES and (s["reason"] is None or s["reason"] in ca.REASONS) for s in body["stages"])


def test_site_saved_starts_study_without_blog_and_stages_follow(web, db, gw, auto):
    sign_in(web)
    save_site(web)  # блог не подключен: анализ все равно идет (поручение 18.12, направление 2)
    st = by_key(web.get("/api/analysis").json())
    assert st["site"]["state"] == "done" and st["site"]["at"]
    assert st["tech"]["state"] == "done" and isinstance(st["tech"]["detail"].get("items"), int)
    assert st["pages"]["state"] == "done" and st["pages"]["detail"]["pages"] > 0
    assert (st["company"]["state"], st["company"]["reason"]) == ("action", "brief_empty")
    assert st["directions"]["state"] == "waiting" and st["directions"]["reason"] == "topic_set_missing"
    assert st["competitors"]["state"] == "action" and st["competitors"]["reason"] == "ai_probe_off"


def test_pages_done_exactly_when_generation_sees_pages(web, db, gw, auto):
    """Договор с ходом работы клиента: pages done тогда и только тогда, когда generation_input.site_pages не пуст."""
    from echo_api import generation_input as gen
    sign_in(web)
    save_site(web)
    cid = client_id(db)
    assert one(db, cid)["pages"]["state"] == "done" and gen.site_pages(db, cid)
    db.execute(text("UPDATE site_plan SET result = jsonb_set(result::jsonb, '{status}', '\"no_data\"')"))
    db.execute(text("DELETE FROM site_index"))
    db.commit()
    assert not gen.site_pages(db, cid) and one(db, cid)["pages"]["state"] != "done"


def test_auto_off_means_button_not_queue(web, db, gw):
    sign_in(web)
    save_site(web)  # в тестах автозапуск выключен (conftest)
    cid = client_id(db)
    assert one(db, cid, auto_on=False)["site"] == {"state": "action", "reason": "plan_queued", "at": None, "detail": {}}
    assert one(db, cid, auto_on=True)["site"]["state"] == "queued"
    assert one(db, cid)["tech"]["state"] == "waiting" and one(db, cid)["pages"]["state"] == "waiting"


def test_running_and_failed_study(web, db, gw, monkeypatch):
    monkeypatch.setenv("ECHO_SITE_AUTO_PLAN", "on")
    t = FakeTools()
    app.dependency_overrides[svc.get_tools] = lambda: t
    app.dependency_overrides[svc.get_runner] = lambda: Hold()
    sign_in(web)
    save_site(web)
    cid = client_id(db)
    assert one(db, cid)["site"]["state"] == "running" and one(db, cid)["site"]["reason"] == "plan_running"
    db.execute(text("UPDATE site_plan SET started_at = now() - interval '1 hour'"))  # оборван перезапуском службы
    db.commit()
    assert one(db, cid)["site"]["state"] == "queued"
    db.execute(text("UPDATE site_plan SET running = false, finished_at = now(), "
                    "result = CAST(:r AS jsonb)"), {"r": '{"status": "no_data", "reason": "Сайт не отвечает"}'})
    db.commit()
    s = one(db, cid)
    assert s["site"]["state"] == "failed" and s["site"]["detail"]["text"] == "Сайт не отвечает"
    assert s["tech"]["state"] == "failed" and s["pages"]["state"] == "failed"
    assert s["company"]["state"] == "action"  # сбой изучения сайта не останавливает другие этапы


def test_partial_crawl_is_partial_not_done(web, db, gw, auto):
    sign_in(web)
    save_site(web)
    db.execute(text("UPDATE site_plan SET result = jsonb_set(result::jsonb, '{crawl,partial}', 'true')"))
    db.commit()
    s = one(db, client_id(db))
    assert s["site"]["state"] == "partial" and s["site"]["reason"] == "crawl_partial"
    assert s["tech"]["state"] == "partial"


def test_demand_from_webmaster_queries(db, monkeypatch):
    c = new_client(db)
    add_site(db, c)
    monkeypatch.setenv("ECHO_WM_QUERIES", "0")
    assert one(db, c.id)["demand"]["reason"] == "wm_queries_off"
    monkeypatch.delenv("ECHO_WM_QUERIES")  # решение 958: включено по умолчанию
    assert one(db, c.id)["demand"] == {"state": "action", "reason": "wm_not_connected", "at": None,
                                       "detail": {"wordstat": "manual"}}
    db.add(WmQuery(client_id=c.id, host_id="https:other.ru:443", status="ok", rows=[{"query": "x", "shows": 1}],
                   fetched_at=datetime.now(UTC)))
    db.commit()
    assert one(db, c.id)["demand"]["state"] != "done"  # снимок другого сайта Вебмастера к этому не относится
    db.execute(text("UPDATE wm_query SET host_id = :h"), {"h": HOST})
    db.commit()
    d = one(db, c.id)["demand"]
    assert d["state"] == "done" and d["detail"] == {"queries": 1, "wordstat": "manual"}
    db.execute(text("UPDATE wm_query SET status = 'empty', rows = NULL"))
    db.commit()
    assert one(db, c.id)["demand"]["state"] == "partial" and one(db, c.id)["demand"]["reason"] == "wm_empty"
    # данных нет у самого Яндекса (№1206, замечание 50): ждем, а не «не получилось»
    db.execute(text("UPDATE wm_query SET status = 'error', error = 'not_loaded'"))
    db.execute(text("UPDATE site SET webmaster_host_id = :h"), {"h": HOST})
    db.commit()
    site, row = db.scalar(select(Site)), db.scalar(select(WmQuery))
    src = {"webmaster": {"state": "waiting"}}
    assert (lambda d: (d["state"], d["reason"]))(ca._demand_stage(site, src, row)) == ("queued", "wm_not_loaded")
    row.error = "not_indexed"
    assert ca._demand_stage(site, src, row)["reason"] == "wm_not_indexed"
    row.rows = [{"query": "x", "shows": 1}]
    assert (lambda d: (d["state"], d["reason"], d["detail"]["queries"]))(ca._demand_stage(site, src, row)) == (
        "partial", "wm_not_indexed", 1)
    row.rows, row.error = None, "unavailable"
    assert ca._demand_stage(site, src, row)["state"] == "failed"
    db.rollback()


@pytest.mark.parametrize("states, want", [
    ({"metrika": "no_visits", "webmaster": "problem"}, ("partial", "sources_partial")),  # замечание 40
    ({"metrika": "error", "webmaster": "off"}, ("partial", "sources_partial")),  # сбой у нас: подключать нечего
    ({"metrika": "todo", "webmaster": "error"}, ("partial", "sources_partial")),
    ({"metrika": "error", "webmaster": "error"}, ("partial", "sources_no_numbers")),  # добавлять нечего
    ({"metrika": "ok", "webmaster": "error"}, ("partial", "sources_no_numbers")),
    ({"metrika": "ok", "webmaster": "waiting"}, ("partial", "sources_no_numbers")),
    ({"metrika": "waiting", "webmaster": "waiting"}, ("queued", "sources_waiting")),
    ({"metrika": "ok", "webmaster": "stale"}, ("done", None)),
    ({"metrika": "ok", "webmaster": "unproven"}, ("partial", "sources_partial")),
    ({"metrika": "ok", "webmaster": "off"}, ("partial", "sources_partial")),
    ({"metrika": "todo", "webmaster": "unproven"}, ("action", "sources_none")),  # права ничем не подтверждены
    ({"metrika": "no_visits", "webmaster": "waiting"}, ("queued", "sources_waiting")),
    ({"metrika": "todo", "webmaster": "problem"}, ("action", "sources_none")),
    ({"metrika": "reauth", "webmaster": "reauth"}, ("action", "sources_none")),
    ({"metrika": "off", "webmaster": "off"}, ("action", "sources_none")),
])
def test_connected_source_without_numbers_is_not_asked_to_connect(states, want):
    src = {k: {"state": "off"} for k in ("metrika", "webmaster", "gsc", "ga4")}
    for k, v in states.items():
        src[k] = {"state": "error", "unproven": True} if v == "unproven" else {"state": v}
    got = ca._sources_stage(object(), src)
    assert (got["state"], got["reason"]) == want
    assert got["detail"] == {k: v["state"] for k, v in src.items()}


def test_company_follows_brief(db):
    c = new_client(db)
    db.add(Brief(client_id=c.id, data={"company": "Котлы и отопление"}))
    db.commit()
    s = one(db, c.id)["company"]
    assert s["state"] == "action" and s["reason"] in ("brief_partial", "brief_empty")


_DAY = itertools.count(1000)  # у замеров разные даты плана (uq_ai_probe_run_plan), дата ответа своя


def _panel(db, c):
    pid = db.scalar(select(AiPanel.id).where(AiPanel.client_id == c.id))
    if pid is None:
        panel = AiPanel(client_id=c.id, site_id=db.scalar(select(Site.id).where(Site.client_id == c.id)), version=1,
                        status="approved", approved_at=datetime.now(UTC))
        db.add(panel)
        db.flush()
        pid = panel.id
        db.add(AiPanelQuestion(panel_id=pid, client_id=c.id, question_key="q1", kind="general", text="Где купить котел",
                               position=1))
        db.flush()
    return pid


def _probe(db, c, links, mode="live", days_ago=1):
    pid = _panel(db, c)
    run = AiProbeRun(client_id=c.id, panel_id=pid, system="perplexity", kind="search", route="direct",
                     planned_for=(datetime.now(UTC) - timedelta(days=days_ago + next(_DAY))).date(), status="done",
                     mode=mode)
    db.add(run)
    db.flush()
    db.add(AiProbeAnswer(run_id=run.id, question_key="q1", client_id=c.id, panel_id=pid,
                         asked_at=datetime.now(UTC) - timedelta(days=days_ago), status="ok", links=links,
                         brand_mentioned=False, domain_mentioned=False, domain_linked=False, site_linked=False))
    db.commit()


def test_competitors_from_brief_or_ai_answers(db):
    c = new_client(db)
    add_site(db, c)
    assert one(db, c.id)["competitors"]["reason"] == "ai_probe_off"
    _probe(db, c, [{"host": "client.ru", "class": "client"}])
    assert one(db, c.id)["competitors"]["reason"] == "competitors_none"
    _probe(db, c, [{"host": "rival.ru", "class": "other"}, {"host": "rival.ru", "class": "other"}])
    _probe(db, c, [{"host": "old.ru", "class": "other"}], days_ago=200)  # старше окна
    _probe(db, c, [{"host": "fake.ru", "class": "other"}], mode="fake")  # проверочные замеры не в счет
    s = one(db, c.id)["competitors"]
    assert s["state"] == "partial" and s["reason"] == "competitors_candidates" and s["detail"]["candidates"] == 1
    assert ca._candidates(db, c.id, datetime.now(UTC))[1] == [("rival.ru", 1)]
    db.add(Brief(client_id=c.id, data={"competitors": "Лотос (lotos.ru), Ромашка"}))
    db.commit()
    s = one(db, c.id)["competitors"]
    assert s["state"] == "done" and s["detail"] == {"brief": 2, "candidates": 1}


def test_competitors_given_only_as_social_pages_are_not_called_missing(db):
    """Поле просит адреса: одни ссылки на ВКонтакте без названий это заполненное поле, а не «Конкуренты не указаны»."""
    c = new_client(db)
    add_site(db, c)
    db.add(Brief(client_id=c.id, data={"competitors": "https://vk.com/lotos\nhttps://yandex.ru/maps/org/pion/1"}))
    db.commit()
    s = one(db, c.id)["competitors"]
    assert (s["state"], s["detail"]["brief"]) == ("done", 2)


def test_one_broken_stage_does_not_hide_others(db, monkeypatch):
    c = new_client(db)
    add_site(db, c)

    def boom(*a):
        raise RuntimeError("секрет в тексте")
    monkeypatch.setattr(ca, "_demand_stage", boom)
    s = one(db, c.id)
    assert s["demand"] == {"state": "failed", "reason": None, "at": None, "detail": {"error": "RuntimeError"}}
    assert s["site"]["state"] == "queued"


def test_stages_are_isolated_between_clients(db):
    a, b = new_client(db), new_client(db, name="Другой")
    add_site(db, a)
    db.add(Brief(client_id=b.id, data={"competitors": "Лотос"}))
    db.commit()
    both = ca.stages(db, [a.id, b.id])
    assert both[a.id]["competitors"]["detail"]["brief"] == 0 and both[b.id]["competitors"]["detail"]["brief"] == 1
    assert both[b.id]["site"]["reason"] == "no_site" and both[a.id]["site"]["reason"] == "plan_queued"


# ---- досылка первой диагностики сервером ---------------------------------------------------------------------------


def test_sweep_starts_study_for_client_who_left(web, db, gw):
    sign_in(web)
    save_site(web)  # автозапуск при сохранении не прошел (в тестах выключен): клиент ушел из кабинета
    cid = client_id(db)
    assert svc.waiting_ids(db) == [cid]
    t = FakeTools()
    seen = svc.sweep_once(tools=t, runner=svc.InlineRunner(), factory=session_factory())
    assert seen["run"] == 1 and t.probe_calls == ["https://shop.ru"]
    assert svc.waiting_ids(db) == [] and one(db, cid)["site"]["state"] == "done"
    again = svc.sweep_once(tools=t, runner=svc.InlineRunner(), factory=session_factory())
    assert not any(again.values()) and len(t.probe_calls) == 1  # тот же адрес повторно не проверяется


def test_sweep_skips_stopped_clients_and_stops_when_busy(web, db, gw):
    sign_in(web)
    save_site(web)
    cid = client_id(db)
    db.execute(text("UPDATE client SET site_off_at = now() WHERE id = :c"), {"c": cid})
    db.commit()
    assert svc.waiting_ids(db) == []  # сайт отключен владельцем: работа по нему стоит (service_hold FULL)
    db.execute(text("UPDATE client SET site_off_at = NULL"))
    db.commit()
    held = 0
    while svc.try_acquire():
        held += 1
    try:
        t = FakeTools()
        seen = svc.sweep_once(tools=t, runner=svc.InlineRunner(), factory=session_factory())
        assert seen["busy"] == 1 and seen["run"] == 0 and t.probe_calls == []
    finally:
        for _ in range(held):
            svc.release()
    assert db.scalar(select(SitePlan).where(SitePlan.client_id == cid)) is None


def test_sweeper_thread_follows_switches(monkeypatch):
    class S:
        site_auto_plan = False
    assert svc.start_sweeper(S()) is False
    S.site_auto_plan = True
    monkeypatch.setenv("ECHO_SITE_PLAN_SWEEP", "off")
    assert svc.sweep_enabled(S()) is False
    monkeypatch.delenv("ECHO_SITE_PLAN_SWEEP")
    assert svc.sweep_enabled(S()) is True


# ---- echo-ctl numbers ----------------------------------------------------------------------------------------------


def test_numbers_line_has_only_codes(db):
    c = new_client(db)
    add_site(db, c)
    db.add(Brief(client_id=c.id, data={"competitors": "Лотос (lotos.ru)"}))
    db.commit()
    out = summary(db)
    line = [ln for ln in out.splitlines() if ln.startswith("  analysis: ")]
    assert len(line) == 1
    pairs = dict(p.split("=") for p in line[0].split(": ", 1)[1].split())
    assert list(pairs) == list(ca.KEYS)
    assert pairs["site"] == "action/plan_queued" and pairs["competitors"] == "done/-"  # автозапуск в тестах выключен
    assert "lotos" not in out and "Лотос" not in out
    assert line[0].isascii()


def test_directions_follow_topic_set_and_strategy(web, db, gw, monkeypatch):
    from test_strategy_api import admin_import, setup_site, sign_boss, t, topics_body
    sign_in(web)
    cid = setup_site(web, db)
    assert one(db, cid)["directions"]["reason"] == "topic_set_missing"
    b = sign_boss(gw, monkeypatch)
    r = admin_import(b, cid, topics_body(db, cid, t("кухонный уголок"), t("шкаф купе на заказ", asset="калькулятор")))
    assert r.status_code == 201, r.text
    d = one(db, cid)["directions"]
    assert d == {"state": "action", "reason": "strategy_not_built", "at": None, "detail": {"topics": 2, "auto": True}}
    assert web.post("/api/strategy", headers=H).status_code in (200, 201)
    d = one(db, cid)["directions"]
    assert d["state"] == "done" and d["detail"]["topics"] == 2 and d["at"]
    r = admin_import(b, cid, topics_body(db, cid, t("кухонный уголок"), t("стол раскладной")))
    assert r.status_code == 201, r.text
    assert one(db, cid)["directions"]["reason"] == "strategy_stale"  # набор тем сменился после сборки


def test_support_mode_reads_stages_without_google_numbers(web, db, gw, monkeypatch):
    """Решение 958 и 110: поддержка читает этапы (иначе на Главной ошибка), чисел Google в ответе нет."""
    from test_support_mode import go, setup_two
    admin, _petr, cid = setup_two(web, gw, monkeypatch)
    assert admin.post("/api/support/start", json=go(cid), headers=H).status_code == 200
    r = admin.get("/api/analysis")
    assert r.status_code == 200, r.text
    src = {s["key"]: s for s in r.json()["stages"]}["sources"]
    assert set(src["detail"]) <= {"metrika", "webmaster", "gsc", "ga4"}
    assert all(v in ("ok", "stale", "waiting", "todo", "problem", "off") for v in src["detail"].values())


# ---- правки приемки «сломай» (У1-У5) ------------------------------------------------------------------------------


def _sites(db, n):
    out = []
    for i in range(n):
        c = new_client(db, name="Клиент %d" % i)
        add_site(db, c, url="https://shop%d.ru" % i, webmaster_host_id=None)
        out.append(c)
    return out


def test_orphan_run_after_restart_is_picked_by_sweep(web, db, gw, monkeypatch):
    """У1: служба перезапустилась во время проверки: строка running без результата. Этап «в очереди» и правда: досылка
    и /auto его подбирают, а не оставляют вечно."""
    monkeypatch.setenv("ECHO_SITE_AUTO_PLAN", "on")
    app.dependency_overrides[svc.get_tools] = lambda: FakeTools()
    app.dependency_overrides[svc.get_runner] = lambda: Hold()
    sign_in(web)
    save_site(web)
    cid = client_id(db)
    assert svc.waiting_ids(db) == []  # идет: не ждет
    db.execute(text("UPDATE site_plan SET started_at = now() - interval '1 hour'"))
    db.commit()
    assert one(db, cid)["site"]["state"] == "queued" and svc.waiting_ids(db) == [cid]
    assert web.get("/api/site/plan").json()["waiting"] is True  # кабинет тоже попросит запуск
    t = FakeTools()
    seen = svc.sweep_once(tools=t, runner=svc.InlineRunner(), factory=session_factory())
    assert seen["run"] == 1 and t.probe_calls == ["https://shop.ru"] and one(db, cid)["site"]["state"] == "done"


def test_orphan_retries_stop_after_limit_and_button_still_runs(web, db, gw, monkeypatch):
    """Хвост приемки 958: обход, который роняет службу, повторяется сам не больше INTERRUPT_RETRIES раз подряд; потом
    этап «не удалось» с отдельной причиной, досылка и /auto его не берут, кнопка владельца по-прежнему запускает."""
    monkeypatch.setenv("ECHO_SITE_AUTO_PLAN", "on")
    app.dependency_overrides[svc.get_tools] = lambda: FakeTools()
    app.dependency_overrides[svc.get_runner] = lambda: Hold()
    sign_in(web)
    save_site(web)
    cid = client_id(db)

    def crash():  # запуск, взятый Hold, так и не закончился: служба упала во время обхода
        db.execute(text("UPDATE site_plan SET started_at = now() - interval '1 hour'"))
        db.commit()

    crash()
    for tries in range(1, svc.INTERRUPT_RETRIES + 1):
        assert svc.waiting_ids(db) == [cid] and one(db, cid)["site"]["state"] == "queued"
        assert web.get("/api/site/plan").json()["waiting"] is True  # кабинет тоже попросит повтор, пока он остался
        seen = svc.sweep_once(tools=FakeTools(), runner=Hold(), factory=session_factory())
        assert seen["run"] == 1
        db.expire_all()
        assert svc.interrupted(db.scalar(select(SitePlan.result).where(SitePlan.client_id == cid))) == tries
        assert one(db, cid)["site"]["state"] == "running"  # пока идет повтор, метка не превращает его в сбой
        assert strategy_service._plan_row(db, cid, db.scalar(select(Site).where(Site.client_id == cid)))["reason"] == \
            "plan_missing"  # метка обрывов для стратегии не план
        crash()
    assert svc.waiting_ids(db) == []
    site = one(db, cid)["site"]
    assert (site["state"], site["reason"]) == ("failed", "plan_interrupted")
    assert site["detail"]["tries"] == svc.INTERRUPT_RETRIES
    view = web.get("/api/site/plan").json()
    assert view["waiting"] is False and view["running"] is False and "прервалась" in view["plan"]["reason"]
    assert web.post("/api/site/plan/auto", headers=H).json()["waiting"] is False
    again = svc.sweep_once(tools=FakeTools(), runner=Hold(), factory=session_factory())
    assert not any(again.values())
    t = FakeTools()
    app.dependency_overrides[svc.get_tools] = lambda: t
    app.dependency_overrides[svc.get_runner] = lambda: svc.InlineRunner()
    assert web.post("/api/site/plan", headers=H).status_code == 202 and t.probe_calls == ["https://shop.ru"]
    db.expire_all()
    result = db.scalar(select(SitePlan.result).where(SitePlan.client_id == cid))
    assert result["status"] == "ok" and "interrupted" not in result and one(db, cid)["site"]["state"] == "done"


def test_interrupt_mark_does_not_follow_new_address(web, db, gw, monkeypatch):
    """Метка обрывов прежнего адреса не тратит повторы нового и не выдается за его результат."""
    monkeypatch.setenv("ECHO_SITE_AUTO_PLAN", "on")
    app.dependency_overrides[svc.get_tools] = lambda: FakeTools()
    app.dependency_overrides[svc.get_runner] = lambda: Hold()
    sign_in(web)
    save_site(web)
    cid = client_id(db)
    db.execute(text("UPDATE site_plan SET started_at = now() - interval '1 hour'"))
    db.commit()
    assert svc.sweep_once(tools=FakeTools(), runner=Hold(), factory=session_factory())["run"] == 1
    db.execute(text("UPDATE site_plan SET started_at = now() - interval '1 hour'"))
    db.commit()
    save_site(web, url="other.ru")  # автозапуск нового адреса (Hold: не закончится)
    db.expire_all()
    row = db.scalar(select(SitePlan).where(SitePlan.client_id == cid))
    assert row.site_url == "https://other.ru" and row.result is None
    assert db.scalar(text("SELECT result IS NULL FROM site_plan"))  # SQL NULL, а не JSON null
    db.execute(text("UPDATE site_plan SET started_at = now() - interval '1 hour'"))  # новый адрес тоже оборвался
    db.commit()
    assert svc.waiting_ids(db) == [cid] and one(db, cid)["site"]["state"] == "queued"
    t = FakeTools()
    assert svc.sweep_once(tools=t, runner=svc.InlineRunner(), factory=session_factory())["run"] == 1
    assert t.probe_calls == ["https://other.ru"] and one(db, cid)["site"]["state"] == "done"
    assert svc.retry_left(None) and not svc.retry_left({"interrupted": svc.INTERRUPT_RETRIES})
    assert not svc.retry_left({"status": "ok"}) and svc.interrupted({"interrupted": True}) == 0


def test_json_null_result_counts_as_empty(web, db, gw, monkeypatch):
    """Строка с JSON null в result (так писал сброс метки до правки) оборванной считается, как SQL NULL."""
    monkeypatch.setenv("ECHO_SITE_AUTO_PLAN", "on")
    app.dependency_overrides[svc.get_tools] = lambda: FakeTools()
    app.dependency_overrides[svc.get_runner] = lambda: Hold()
    sign_in(web)
    save_site(web)
    cid = client_id(db)
    db.execute(text("UPDATE site_plan SET result = 'null'::jsonb, started_at = now() - interval '1 hour'"))
    db.commit()
    assert svc.waiting_ids(db) == [cid] and web.get("/api/site/plan").json()["waiting"] is True


def test_previous_address_result_is_not_taken_for_new_after_crash(web, db, gw, monkeypatch):
    """Issue #983: адрес A проверен, адрес сменили на B, проверка B оборвалась. Итог A не выдается за итог B: этап
    «в очереди», стратегия видит план другого адреса, экран называет итог устаревшим, досылка проверяет B."""
    monkeypatch.setenv("ECHO_SITE_AUTO_PLAN", "on")
    app.dependency_overrides[svc.get_tools] = lambda: FakeTools()
    app.dependency_overrides[svc.get_runner] = lambda: svc.InlineRunner()
    sign_in(web)
    save_site(web)  # адрес A проверен сразу
    cid = client_id(db)
    assert one(db, cid)["site"]["state"] == "done"
    app.dependency_overrides[svc.get_runner] = lambda: Hold()
    db.execute(text("UPDATE site_plan SET finished_at = now() - interval '1 hour'"))  # интервал клиента прошел
    db.commit()
    save_site(web, url="other.ru")  # запуск B взят и не закончится: служба упала
    db.execute(text("UPDATE site_plan SET started_at = now() - interval '1 hour'"))
    db.commit()
    db.expire_all()
    row = db.scalar(select(SitePlan).where(SitePlan.client_id == cid))
    assert row.site_url == "https://other.ru" and row.result["site_url"] == "https://shop.ru"  # итог A еще лежит
    site = db.scalar(select(Site).where(Site.client_id == cid))
    assert one(db, cid)["site"]["state"] == "queued" and one(db, cid)["pages"]["state"] != "done"
    assert strategy_service._plan_row(db, cid, site)["reason"] == "plan_other_site"
    view = web.get("/api/site/plan").json()
    assert view["outdated"] is True and view["waiting"] is True and view["running"] is False
    assert svc.waiting_ids(db) == [cid]
    t = FakeTools()
    assert svc.sweep_once(tools=t, runner=svc.InlineRunner(), factory=session_factory())["run"] == 1
    assert t.probe_calls == ["https://other.ru"] and one(db, cid)["site"]["state"] == "done"
    assert strategy_service._plan_row(db, cid, site)["reason"] is None
    assert svc.own_result({"site_url": None}, "x") and svc.own_result({"site_url": "a"}, "b") is None


def test_new_address_crashes_are_counted_over_previous_result(web, db, gw, monkeypatch):
    """Issue #983 вместе с решением 969: обрывы проверки нового адреса считаются и тогда, когда в строке лежит итог
    прежнего адреса; после предела досылка не повторяет."""
    monkeypatch.setenv("ECHO_SITE_AUTO_PLAN", "on")
    app.dependency_overrides[svc.get_tools] = lambda: FakeTools()
    app.dependency_overrides[svc.get_runner] = lambda: svc.InlineRunner()
    sign_in(web)
    save_site(web)
    cid = client_id(db)
    app.dependency_overrides[svc.get_runner] = lambda: Hold()
    db.execute(text("UPDATE site_plan SET finished_at = now() - interval '1 hour'"))
    db.commit()
    save_site(web, url="other.ru")
    for _ in range(svc.INTERRUPT_RETRIES):
        db.execute(text("UPDATE site_plan SET started_at = now() - interval '1 hour'"))
        db.commit()
        assert svc.sweep_once(tools=FakeTools(), runner=Hold(), factory=session_factory())["run"] == 1
    db.execute(text("UPDATE site_plan SET started_at = now() - interval '1 hour'"))
    db.commit()
    assert svc.waiting_ids(db) == [] and one(db, cid)["site"]["reason"] == "plan_interrupted"


def test_stopped_client_is_off_not_queued(db):
    """У2: остановленного клиента досылка не берет, поэтому и этап не обещает «запустится сама»."""
    c = new_client(db)
    add_site(db, c)
    db.execute(text("UPDATE client SET site_off_at = now() WHERE id = :c"), {"c": c.id})
    db.commit()
    s = one(db, c.id)
    assert (s["site"]["state"], s["site"]["reason"]) == ("off", "service_held")
    assert s["tech"]["state"] == "off" and s["pages"]["state"] == "off"
    assert svc.waiting_ids(db) == []


def test_sql_error_in_one_stage_spares_the_rest_and_other_clients(db, monkeypatch):
    """У3: настоящая ошибка SQL в одном этапе откатывает только его точку сохранения."""
    a, b = new_client(db), new_client(db, name="Второй")
    add_site(db, a)
    db.add(Brief(client_id=a.id, data={"competitors": "Лотос"}))
    db.commit()

    def broken(db_, cid, row):
        db_.execute(text("SELECT 1/0"))
    monkeypatch.setattr(ca, "_company_stage", broken)
    s = ca.stages(db, [a.id, b.id])
    assert s[a.id]["company"]["state"] == "failed" and s[a.id]["company"]["detail"]["error"] == "DataError"
    assert s[a.id]["competitors"]["state"] == "done" and s[a.id]["directions"]["reason"] == "topic_set_missing"
    assert s[b.id]["site"]["reason"] == "no_site"
    out = summary(db)
    assert "summary failed" not in out and out.count("  analysis: ") == 2
    assert "company=failed/-" in out


def test_candidates_are_isolated_between_clients(db):
    """У5 (M3): ответы нейросетей другого клиента в кандидаты не попадают."""
    a, b = new_client(db), new_client(db, name="Второй")
    add_site(db, a)
    add_site(db, b, url="https://other.ru")
    _probe(db, b, [{"host": "rival-b.ru", "class": "other"}])
    assert ca._candidates(db, a.id, datetime.now(UTC)) == (False, [])
    assert one(db, a.id)["competitors"]["reason"] == "ai_probe_off"
    assert ca._candidates(db, b.id, datetime.now(UTC))[1] == [("rival-b.ru", 1)]


def test_plan_of_previous_address_is_not_done_for_new_site(web, db, gw, auto):
    """У5 (M10): план прежнего адреса не считается изучением нового сайта."""
    sign_in(web)
    save_site(web)
    cid = client_id(db)
    db.execute(text("UPDATE site SET url = 'https://new-shop.ru'"))
    db.commit()
    s = one(db, cid)
    assert s["site"]["state"] == "queued" and s["tech"]["state"] == "waiting"


def test_index_reading_makes_pages_partial(web, db, gw, auto):
    sign_in(web)
    save_site(web)
    cid = client_id(db)
    db.execute(text("UPDATE site_index SET running = true"))
    db.commit()
    p = one(db, cid)["pages"]
    assert (p["state"], p["reason"]) == ("partial", "index_reading") and p["detail"]["pages"] > 0


def test_error_with_kept_snapshot_is_partial(db):
    c = new_client(db)
    add_site(db, c)
    db.add(WmQuery(client_id=c.id, host_id=HOST, status="error", error="rate_limited",
                   rows=[{"query": "x", "shows": 1}], fetched_at=datetime.now(UTC)))
    db.commit()
    d = one(db, c.id)["demand"]
    assert (d["state"], d["reason"], d["detail"]["queries"]) == ("partial", "wm_error", 1)


def test_sweep_stops_on_busy_and_rechecks_and_caps_runs(db, monkeypatch):
    """У5 (M6, M7): занятый процесс кончает проход (одна попытка, а не по каждому); клиент, которого успели запустить,
    повторно не берется; больше SWEEP_RUNS запусков за проход нет."""
    clients = _sites(db, 3)
    held = 0
    while svc.try_acquire():
        held += 1
    try:
        seen = svc.sweep_once(tools=FakeTools(), runner=svc.InlineRunner(), factory=session_factory())
        assert seen["busy"] == 1 and seen["run"] == 0
    finally:
        for _ in range(held):
            svc.release()
    t = FakeTools()
    seen = svc.sweep_once(tools=t, runner=svc.InlineRunner(), factory=session_factory())
    assert seen["run"] == svc.SWEEP_RUNS == 2 and len(t.probe_calls) == 2
    done = [c.id for c in clients if db.scalar(select(SitePlan).where(SitePlan.client_id == c.id))]
    monkeypatch.setattr(svc, "waiting_ids", lambda db_, limit=20: done)  # список устарел, пока шел проход
    t2 = FakeTools()
    assert not any(svc.sweep_once(tools=t2, runner=svc.InlineRunner(), factory=session_factory()).values())
    assert t2.probe_calls == []


def test_start_sweeper_once_and_lifespan_starts_it(monkeypatch):
    """У5 (M4, M5): второй вызов поток не множит; служба при запуске зовет досылку со своими настройками."""
    import threading

    from fastapi.testclient import TestClient
    stop = threading.Event()
    monkeypatch.setattr(svc, "_sweep_loop", lambda interval, first: stop.wait(5))
    monkeypatch.setattr(svc, "_sweeper", None)

    class S:
        site_auto_plan = True
    try:
        assert svc.start_sweeper(S()) is True and svc.start_sweeper(S()) is False
        assert svc._sweeper.name == "site-plan-sweep" and svc._sweeper.daemon
    finally:
        stop.set()
        svc._sweeper.join(2)
    calls = []
    monkeypatch.setattr(svc, "start_sweeper", lambda settings: calls.append(settings.site_auto_plan) or False)
    with TestClient(app):
        pass
    assert len(calls) == 1  # служба при запуске один раз просит досылку; включена ли она, решает start_sweeper


def test_sweep_loop_waits_before_first_pass(monkeypatch):
    """У5 (M11): первый проход не сразу после запуска службы."""
    sleeps, passes = [], []

    def fake_sleep(sec):
        sleeps.append(sec)
        if len(sleeps) >= 2:
            raise SystemExit
    monkeypatch.setattr(svc.time, "sleep", fake_sleep)
    monkeypatch.setattr(svc, "sweep_once", lambda: passes.append(len(sleeps)) or {})
    with pytest.raises(SystemExit):
        svc._sweep_loop(300, 60)
    assert sleeps == [60, 300] and passes == [1]


def test_numbers_line_codes_only_even_for_unknown_reason(db, monkeypatch):
    """У5 (M8): причина не из закрытого списка в строку не попадает как есть."""
    c = new_client(db)
    add_site(db, c)
    monkeypatch.setattr(ca, "stages", lambda db_, ids, auto: {
        ids[0]: {k: {"state": "done", "reason": "Секрет lida-ai.ru" if k == "site" else None} for k in ca.KEYS}})
    line = [ln for ln in summary(db).splitlines() if ln.startswith("  analysis: ")][0]
    assert "site=done/other" in line and line.isascii()


def test_unpaid_site_not_run_manually_automatically_or_after_logout(web, db, gw, monkeypatch):
    sign_in(web)
    save_site(web)
    monkeypatch.setenv("ECHO_PAID_ACCESS", "enforce")
    monkeypatch.setenv("ECHO_SITE_AUTO_PLAN", "on")
    tools = FakeTools()
    app.dependency_overrides[svc.get_tools] = lambda: tools
    app.dependency_overrides[svc.get_runner] = lambda: svc.InlineRunner()
    assert web.post("/api/site/plan", headers=H).status_code == 403
    assert web.post("/api/site/plan/auto", headers=H).json()["waiting"] is False
    assert svc.waiting_ids(db) == []
    assert not any(svc.sweep_once(tools=tools, runner=svc.InlineRunner(), factory=session_factory()).values())
    assert tools.probe_calls == []
    assert db.scalar(select(SitePlan.client_id)) is None
    # Теперь работа разрешена. Пауза между постановкой и стартом снова закрывает обход.
    client = db.get(Client, client_id(db))
    client.internal = True
    db.commit()
    assert svc.waiting_ids(db) == [client.id]
    tasks = []

    class Queue:
        def submit(self, job):
            tasks.append(job)

    assert svc.sweep_once(tools=tools, runner=Queue(), factory=session_factory())["run"] == 1
    client.internal = False
    db.commit()
    tasks.pop()()
    assert tools.probe_calls == []
    assert db.scalar(select(SitePlan.client_id)) is None


# ---- повтор проверки, закончившейся «нет данных» (решение 1518) ---------------------------------------------------


CLOSED = {"status": "unavailable", "reason_code": "timeout", "reason": "Сайт не ответил вовремя"}


def fail_first(web, db, monkeypatch, url="shop.ru"):
    """Сайт сохранен, первая проверка его не открыла."""
    monkeypatch.setenv("ECHO_SITE_AUTO_PLAN", "on")
    t = FakeTools(result=CLOSED)
    app.dependency_overrides[svc.get_tools] = lambda: t
    app.dependency_overrides[svc.get_runner] = lambda: svc.InlineRunner()
    sign_in(web)
    save_site(web, url=url)
    assert len(t.probe_calls) == 1
    return client_id(db), t


def age(db, minutes):
    db.execute(text("UPDATE site_plan SET started_at = now() - make_interval(mins => :m),"
                    " finished_at = now() - make_interval(mins => :m)"), {"m": minutes})
    db.commit()


def sweep(t, runner=None):
    return svc.sweep_once(tools=t, runner=runner or svc.InlineRunner(), factory=session_factory())["run"]


def result_of(db, cid):
    db.expire_all()
    return db.scalar(select(SitePlan.result).where(SitePlan.client_id == cid))


def test_failed_first_check_is_repeated_with_growing_pauses_then_stops(web, db, gw, monkeypatch):
    assert list(svc.RETRY_HOURS) == sorted(svc.RETRY_HOURS) and svc.RETRY_HOURS[0] * 3600 > svc.STALE_SECONDS
    cid, t = fail_first(web, db, monkeypatch)
    for n, hours in enumerate(svc.RETRY_HOURS):
        age(db, hours * 60 - 2)
        assert svc.waiting_ids(db) == [] and sweep(t) == 0, n  # рано
        view = web.get("/api/site/plan").json()
        assert timedelta(0) < datetime.fromisoformat(view["retry_at"]) - datetime.now(UTC) < timedelta(minutes=3)
        assert view["waiting"] is False and "retries" not in view["plan"]
        assert one(db, cid)["site"]["detail"]["retry_at"]
        age(db, hours * 60 + 2)
        assert svc.waiting_ids(db) == [cid] and sweep(t) == 1, n
        assert result_of(db, cid)["retries"] == n + 1 and len(t.probe_calls) == n + 2
    age(db, 60 * 24 * 30)
    assert svc.waiting_ids(db) == [] and sweep(t) == 0  # попытки кончились, остается кнопка
    assert web.get("/api/site/plan").json()["retry_at"] is None
    site = one(db, cid)["site"]
    assert (site["state"], site["reason"], site["detail"]) == ("failed", "plan_failed", {"text": CLOSED["reason"]})
    t.result = FakeTools().result
    assert web.post("/api/site/plan", headers=H).status_code == 202
    assert result_of(db, cid)["status"] == "ok" and one(db, cid)["site"]["state"] == "done"


def test_button_does_not_spend_retries(web, db, gw, monkeypatch):
    """Человек чинит сайт и проверяет его кнопкой: сколько бы он ни нажимал, автоповтор остается (№1206)."""
    monkeypatch.setenv("ECHO_COMPANY_PROFILE", "all")
    cid, t = fail_first(web, db, monkeypatch)
    age(db, 61)
    assert sweep(t) == 1 and result_of(db, cid)["retries"] == 1
    age(db, 20)
    checked = len(t.probe_calls)
    assert web.post("/api/company-profile/refresh", headers=H).status_code == 202  # «Обновить с сайта» тоже нажатие
    assert len(t.probe_calls) == checked + 1 and result_of(db, cid)["retries"] == 1
    for _ in range(len(svc.RETRY_HOURS) + 1):
        age(db, 20)
        assert web.post("/api/site/plan", headers=H).status_code == 202
    assert result_of(db, cid)["retries"] == 1 and web.get("/api/site/plan").json()["retry_at"]
    age(db, svc.RETRY_HOURS[1] * 60 + 2)
    assert web.post("/api/site/plan/auto", headers=H).status_code == 200  # это ставит сервер, а не человек
    assert result_of(db, cid)["retries"] == 2


def test_count_survives_a_result_that_did_not_save(web, db, gw, monkeypatch):
    """Итог не лег в базу: вместо него пишется «нет данных», счет повторов в нем прежний (failed_keeping_baseline)."""
    cid, t = fail_first(web, db, monkeypatch)
    real, broken = svc.store, []

    def store(db_, client_id_, slot, plan):
        if not broken:
            broken.append(1)
            raise RuntimeError("база")
        return real(db_, client_id_, slot, plan)
    monkeypatch.setattr(svc, "store", store)
    age(db, 61)
    assert sweep(t) == 1 and broken
    r = result_of(db, cid)
    assert "не удалось сохранить" in r["reason"] and r["retries"] == 1


def test_foreign_result_is_not_a_failed_check_of_this_address(web, db, gw, monkeypatch):
    """В строке нового адреса лежит неудача прежнего: повтором новый запуск не считается, «О компании» не ждет."""
    monkeypatch.setenv("ECHO_COMPANY_PROFILE", "all")
    cid, t = fail_first(web, db, monkeypatch)
    db.execute(text("UPDATE site_plan SET result = result || '{\"site_url\": \"https://old.ru\", \"retries\": 3}'"))
    db.execute(text("DELETE FROM company_profile_run"))
    db.commit()
    age(db, 61)
    site = db.scalar(select(Site).where(Site.client_id == cid))
    db.refresh(site)
    assert svc._profile_due(db, cid, site)
    assert sweep(t, Hold()) == 1
    assert result_of(db, cid)["retries"] == 3  # счет прежнего адреса не тронут
    db.execute(text("UPDATE site_plan SET result = result || '{\"site_url\": \"https://shop.ru\"}'"))
    db.commit()
    db.expire_all()
    assert not svc._profile_due(db, cid, site)  # итог свой: извлечение ждет расписания проверки


def test_success_and_new_address_start_the_count_again(web, db, gw, monkeypatch):
    cid, t = fail_first(web, db, monkeypatch)
    age(db, 61)
    assert sweep(t) == 1 and result_of(db, cid)["retries"] == 1
    save_site(web, url="other.ru")  # рано по интервалу клиента: проверку нового адреса поставит досылка
    age(db, 20)
    assert svc.waiting_ids(db) == [cid] and sweep(t) == 1
    assert t.probe_calls[-1] == "https://other.ru" and "retries" not in result_of(db, cid)
    age(db, 61)
    t.result = FakeTools().result
    assert sweep(t) == 1
    r = result_of(db, cid)
    assert r["status"] == "ok" and "retries" not in r and one(db, cid)["site"]["state"] == "done"
    age(db, 60 * 48)
    assert svc.waiting_ids(db) == [] and web.get("/api/site/plan").json()["retry_at"] is None


def test_retry_that_kills_the_service_spends_attempts_too(web, db, gw, monkeypatch):
    cid, t = fail_first(web, db, monkeypatch)
    for n, hours in enumerate(svc.RETRY_HOURS):
        age(db, hours * 60 + 2)
        assert sweep(t, Hold()) == 1, n  # взят и не закончился
        assert result_of(db, cid)["retries"] == n + 1
        view = web.get("/api/site/plan").json()
        assert view["running"] is True and view["retry_at"] is None
    age(db, 60 * 24 * 30)
    assert svc.waiting_ids(db) == []
    assert len(t.probe_calls) == 1


def test_retry_respects_hold_switches_and_lets_new_clients_first(web, db, gw, monkeypatch):
    cid, _ = fail_first(web, db, monkeypatch)
    age(db, 60 * 24 * 9)
    fresh = new_client(db, name="Новый")
    add_site(db, fresh)
    orphan = new_client(db, name="Оборванный")
    o = add_site(db, orphan, url="https://orphan.ru")
    db.add(SitePlan(client_id=orphan.id, host="orphan.ru", site_url=o.url, running=True,
                    result=svc.site_plan.failed("https://old.ru", "сайт не ответил"),  # итог прежнего адреса: не повтор
                    started_at=datetime.now(UTC) - timedelta(minutes=90)))
    moved = new_client(db, name="Сменил адрес")
    add_site(db, moved, url="https://moved.ru")
    db.add(SitePlan(client_id=moved.id, host="old.ru", site_url="https://old.ru", running=False,
                    result=svc.site_plan.failed("https://old.ru", "сайт не ответил"),
                    started_at=datetime.now(UTC) - timedelta(hours=2)))
    db.commit()
    assert svc.waiting_ids(db) == [fresh.id, moved.id, orphan.id, cid]  # лежащий сайт последним, хотя ждет дольше всех
    monkeypatch.setenv("ECHO_SITE_PLAN_SWEEP", "off")  # досылка выключена: повтора не обещаем
    assert web.get("/api/site/plan").json()["retry_at"] is None and "retry_at" not in one(db, cid)["site"]["detail"]
    monkeypatch.delenv("ECHO_SITE_PLAN_SWEEP")
    assert web.get("/api/site/plan").json()["retry_at"]
    monkeypatch.setenv("ECHO_SITE_AUTO_PLAN", "off")
    assert web.get("/api/site/plan").json()["retry_at"] is None
    assert "retry_at" not in one(db, cid, auto_on=False)["site"]["detail"]
    monkeypatch.delenv("ECHO_SITE_AUTO_PLAN")
    assert web.get("/api/site/plan").json()["retry_at"]
    db.execute(text("UPDATE client SET site_off_at = now() WHERE id = :c"), {"c": cid})
    db.commit()
    assert cid not in svc.waiting_ids(db) and "retry_at" not in one(db, cid)["site"]["detail"]
    assert svc.view(db, cid)["retry_at"] is None  # остановленного досылка не берет: нигде не обещаем
    assert "больше не повторит" in strategy_steps._site_failed(db, cid)["text"]


def test_company_profile_does_not_spend_site_retries(web, db, gw, monkeypatch):
    """Извлечение «О компании» повторяется раз в 6 часов: при неоткрывшемся сайте оно ждет расписания проверки сайта."""
    monkeypatch.setenv("ECHO_COMPANY_PROFILE", "all")
    cid, t = fail_first(web, db, monkeypatch)
    ran = []
    for hour in range(1, 131):
        for table in ("site_plan", "company_profile_run"):
            db.execute(text("UPDATE %s SET started_at = started_at - interval '1 hour', "
                            "finished_at = finished_at - interval '1 hour'" % table))
        db.commit()
        if sweep(t):
            ran.append(hour)
    assert ran == [1, 4, 16, 40, 64, 88, 112] and result_of(db, cid)["retries"] == len(svc.RETRY_HOURS)
    site = db.scalar(select(Site).where(Site.client_id == cid))
    assert svc.company_profile_service.needs_run(db, cid, site) and not svc.waiting(db, cid, site)
    assert svc.waiting_ids(db) == []
    db.execute(text("UPDATE site_plan SET result = result || '{\"status\": \"ok\"}'"))
    db.commit()
    db.expire_all()
    assert svc.waiting(db, cid, site) and cid in svc.waiting_ids(db)  # сайт открывается: свой повтор извлечения прежний


def test_team_step_names_the_reason_and_who_acts(web, db, gw, monkeypatch):
    from echo_api import client_progress
    cid, t = fail_first(web, db, monkeypatch)

    def step():
        db.expire_all()
        return next(s for s in client_progress.build(db, db.get(Client, cid))["steps"] if s["key"] == "site_study")
    s = step()
    assert (s["who"], s["code"]) == ("team", "plan_failed")
    assert "сайт не ответил вовремя. Сервер повторит проверку сам, ближайшая попытка" in s["text"]
    at = datetime.fromisoformat(web.get("/api/site/plan").json()["retry_at"])
    assert (at + timedelta(hours=3)).strftime("%d.%m в %H:%M МСК") in s["text"]
    assert "shop.ru" not in s["text"]  # текст уходит в Telegram команды
    age(db, 70)
    assert "в ближайшие минуты" in step()["text"]
    db.execute(text("UPDATE site_plan SET result = result || jsonb_build_object('retries', :n)"),
               {"n": len(svc.RETRY_HOURS)})
    db.commit()
    assert "больше не повторит" in step()["text"]
    assert "владелец проекта может запустить проверку заново" in step()["text"]
    db.execute(text("UPDATE site_plan SET running = true, started_at = now()"))
    db.commit()
    assert "Сейчас идет новая проверка" in step()["text"] and "больше не повторит" not in step()["text"]
    db.execute(text("UPDATE site_plan SET started_at = now() - interval '70 minutes'"))
    db.commit()
    assert "больше не повторит" in step()["text"]  # последняя попытка оборвалась: она уже не идет
    db.execute(text("UPDATE site_plan SET running = false, started_at = now() - interval '70 minutes'"))
    db.commit()
    db.execute(text("UPDATE site_plan SET result = result - 'retries'"))
    db.commit()
    with monkeypatch.context() as m:  # без оплаты сервер на сайт не ходит: повтора не обещаем
        m.setattr(svc.work_access, "enforcing", lambda: True)
        m.setattr(svc.work_access, "allows", lambda *a, **k: False)
        s = client_progress.strategy_steps._site_failed(db, cid)
        assert "больше не повторит" in s["text"]
        assert "retry_at" not in one(db, cid)["site"]["detail"]
        assert web.get("/api/site/plan").json()["retry_at"] is None
    assert "в ближайшие минуты" in step()["text"] and one(db, cid)["site"]["detail"]["retry_at"]
    monkeypatch.setenv("ECHO_SITE_AUTO_PLAN", "off")
    assert "больше не повторит" in step()["text"]
    db.execute(text("UPDATE site_plan SET running = true, result = result || '{\"interrupted\": 2}'"))
    db.commit()
    assert (step()["who"], step()["code"]) == ("team", "plan_interrupted")
    monkeypatch.setenv("ECHO_SITE_AUTO_PLAN", "on")
    assert web.get("/api/site/plan").json()["retry_at"] is None  # у обрывов свой предел
    db.execute(text("UPDATE site_plan SET started_at = now()"))
    db.commit()
    assert step()["code"] == "no_pages"  # последняя попытка еще идет: обрывом не называем
    db.execute(text("UPDATE site_plan SET running = false,"
                    " result = (result - 'interrupted') || '{\"status\": \"ok\"}'"))
    db.commit()
    assert (step()["who"], step()["code"]) == ("system", "no_pages")  # проверка прошла, список дочитывается
    db.execute(text("UPDATE site_plan SET result = result || '{\"status\": \"no_data\"}', site_url = 'https://old.ru'"))
    db.commit()
    assert (step()["who"], step()["code"]) == ("system", "no_pages")  # итог прежнего адреса причиной не служит


@pytest.mark.parametrize("why, who, code", [
    (site_probe.DNS_MISSING, "client", "plan_failed_address"),
    ("Сайт не ответил вовремя", "team", "plan_failed")])
def test_address_that_does_not_exist_is_not_held_by_the_team(web, db, gw, monkeypatch, why, who, code):
    """Клиент 8 на сервере (site=dns): верный адрес знает только клиент; проект ведет сотрудник."""
    from echo_api import client_progress, stall_words
    cid, _ = fail_first(web, db, monkeypatch)
    db.execute(text("UPDATE site_plan SET result = jsonb_set(result, '{reason}', to_jsonb(cast(:why as text)))"),
               {"why": why})
    db.commit()
    monkeypatch.setattr(client_progress, "_staff_runs", lambda *a: True)
    monkeypatch.setattr(strategy_steps.profile_svc, "draft_state", lambda *a: {"state": "unread"})
    db.expire_all()
    steps = {s["key"]: s for s in client_progress.build(db, db.get(Client, cid))["steps"]}
    step = steps["site_study"]
    assert (step["who"], step["code"]) == (who, code)
    words = stall_words.todo("site_study", step["who"], step["code"])
    assert (words == "Проверить адрес сайта") is (who == "client")
    assert ("проверить адрес" in step["text"]) is (who == "client")
    company = steps["company"]  # сведения о компании с этого сайта тоже не собрать: не команде их писать
    assert (company["who"], company["code"]) == (
        (who, "draft_unread_address") if who == "client" else ("team", "draft_unread"))
    words = stall_words.todo("company", company["who"], company["code"])
    assert (words == "Проверить адрес сайта") is (who == "client")
