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
    assert d == {"state": "action", "reason": "strategy_not_built", "at": None, "detail": {"topics": 2}}
    assert web.post("/api/strategy", headers=H).status_code in (200, 201)
    d = one(db, cid)["directions"]
    assert d["state"] == "done" and d["detail"]["topics"] == 2 and d["at"]
    r = admin_import(b, cid, topics_body(db, cid, t("кухонный уголок"), t("стол раскладной")))
    assert r.status_code == 201, r.text
    assert one(db, cid)["directions"]["reason"] == "strategy_stale"  # набор тем сменился после сборки
