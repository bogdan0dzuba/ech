"""Раздел «Нейросети» в кабинете: замеры live по контрольным вопросам (Issue #610, решение 159 предв.).
Сеть и модели не вызываются: замеры и ответы записываются напрямую через ai_probe_store."""
from datetime import date, timedelta

from fastapi.testclient import TestClient
from helpers import ORIGIN, sign_in
from sqlalchemy import text
from test_ai_panel_api import admin_url, setup
from test_strategy_api import sign_boss

from echo_api import ai_panel_service as svc
from echo_api import ai_probe_limits as lim
from echo_api import ai_probe_store as st
from echo_api import yandex_oauth as y
from echo_api.main import app
from echo_api.models import AiProbeAnswer, AiProbeRun, PlatformSetting, now

H = {"Origin": ORIGIN}
DAY = date(2026, 12, 1)
EMPTY = {"panel_version": None, "next_planned": None, "systems": [], "questions": []}


def approve(web, db, gw, monkeypatch):
    cid = setup(web, db)
    b = sign_boss(gw, monkeypatch)
    b.post(admin_url(cid) + "/draft", headers=H)
    assert b.post(admin_url(cid) + "/draft/approve", headers=H).status_code == 200
    return cid, b


def keys(db, cid, kind="general"):
    return [q.question_key for q in svc.questions_of(db, svc.approved(db, cid).id) if q.kind == kind]


def measured(db, cid, system="alice", planned=DAY, mode="live", ok=15, mentioned=0, linked=0, status="done",
             branded=0):
    run = st.create_run(db, cid, system=system, kind="search", route="direct", planned_for=planned, mode=mode,
                        model="m-1")
    general = keys(db, cid)
    for n in range(ok):
        body = "Ответ %d про диваны. " % n + ("Советуем Ромашка. " if n < mentioned else "")
        st.record_answer(db, run, general[n], text=body, citations=["https://shop.ru/a"] if n < linked else
                         ["https://lotos.ru/b"], cost_kop=508, tokens_in=60, tokens_out=700)
    for n in range(ok, len(general)):
        st.record_failure(db, run, general[n], error="timeout", attempts=3)
    for k in keys(db, cid, "branded")[:branded]:
        st.record_answer(db, run, k, text="Ромашка делает диваны, сайт shop.ru", citations=["https://shop.ru/"])
    st.finish_run(db, run, status)
    db.commit()
    return run


def test_without_panel_the_screen_gets_an_honest_empty_answer(web, db):
    setup(web, db)
    r = web.get("/api/ai-panel/results")
    assert r.status_code == 200 and r.headers["cache-control"] == "no-store"
    assert r.json() == EMPTY
    assert web.get("/api/ai-panel/results/g01").status_code == 404


def test_fake_runs_never_reach_the_client_and_the_next_planned_date_is_shown(web, db, gw, monkeypatch):
    cid, _ = approve(web, db, gw, monkeypatch)
    measured(db, cid, mode="fake", mentioned=15, linked=15)
    today = st.moscow_day()
    for system, days in (("alice", 15), ("perplexity", 20), ("gemini", -3)):  # gemini: застрявший план прошлой даты
        st.create_run(db, cid, system=system, kind="search", route="direct", planned_for=today + timedelta(days=days),
                      mode="live")
    db.commit()
    body = web.get("/api/ai-panel/results").json()
    assert body["panel_version"] == 1 and body["systems"] == []  # поддельный и плановые замеры не показываются
    assert body["next_planned"] is None  # ни одного live-замера: расписание не работает, дату не обещаем
    assert len(body["questions"]) == 20 and all(q["answers"] == [] for q in body["questions"])
    one = web.get("/api/ai-panel/results/g01").json()
    assert one["answers"] == [] and one["text"]


def test_live_run_shows_shares_flags_texts_and_sources_without_money_or_settings(web, db, gw, monkeypatch):
    cid, _ = approve(web, db, gw, monkeypatch)
    measured(db, cid, ok=14, mentioned=6, linked=3, branded=2)  # 15-й вопрос без ответа
    r = web.get("/api/ai-panel/results")
    body = r.json()
    (sysrow,) = body["systems"]
    assert (sysrow["system"], sysrow["kind"], sysrow["model"]) == ("alice", "search", "m-1")
    assert "route" not in sysrow and "direct" not in r.text  # маршрут доступа это наша настройка
    last = sysrow["history"][0]
    assert last["conclusion"] is True and last["mention_share"] == 0.43 and last["link_share"] == 0.21  # из 14 полных
    assert last["planned_for"] == "2026-12-01" and last["branded"] == {"total": 5, "answered": 2, "linked": 2}
    by_key = {q["key"]: q for q in body["questions"]}
    g = keys(db, cid)
    assert by_key[g[0]]["answers"] == [{"system": "alice", "kind": "search", "status": "ok", "mentioned": True,
                                        "linked": True}]
    assert by_key[g[10]]["answers"][0]["mentioned"] is False
    for hidden in ("cost", "kop", "tokens", "attempt", "lotos", "Лотос", "competitor", "brands"):
        assert hidden not in r.text, hidden
    one = web.get("/api/ai-panel/results/" + g[0])
    assert one.status_code == 200 and one.headers["cache-control"] == "no-store"
    (ans,) = one.json()["answers"]
    assert ans["text"].startswith("Ответ 0") and ans["sources"] == ["https://shop.ru/a"] and ans["purged"] is False
    assert ans["mentioned"] is True and ans["model"] == "m-1"
    for hidden in ("cost", "tokens", "competitor"):
        assert hidden not in one.text, hidden
    # вопрос без ответа: «нет ответа», без признаков и источников (это не «не упомянут»)
    (none,) = web.get("/api/ai-panel/results/" + g[14]).json()["answers"]
    assert none == {**none, "status": "no_answer", "mentioned": None, "linked": None, "text": None, "sources": []}
    assert web.get("/api/ai-panel/results/zz").status_code == 404


def test_small_sample_and_limit_give_no_share(web, db, gw, monkeypatch):
    cid, _ = approve(web, db, gw, monkeypatch)
    measured(db, cid, system="alice", ok=11, mentioned=11)  # 11 из 15: меньше 75%
    measured(db, cid, system="perplexity", ok=3, status="limit")
    rows = {s["system"]: s["history"][0] for s in web.get("/api/ai-panel/results").json()["systems"]}
    assert rows["alice"]["conclusion"] is False and rows["alice"]["mention_share"] is None
    assert rows["alice"]["note"] == "small_sample"
    assert rows["perplexity"]["note"] == "limit" and rows["perplexity"]["status"] == "limit"


def test_history_is_newest_first_and_marks_a_new_panel_version(web, db, gw, monkeypatch):
    cid, b = approve(web, db, gw, monkeypatch)
    measured(db, cid, planned=DAY, ok=15, mentioned=3)
    b.post(admin_url(cid) + "/draft", headers=H)
    b.put(admin_url(cid) + "/draft/questions/g01", json={"text": "Как выбрать диван: на что смотреть сначала?"},
          headers=H)
    assert b.post(admin_url(cid) + "/draft/approve", headers=H).status_code == 200
    body = web.get("/api/ai-panel/results").json()
    # последний замер был по прежней версии: его ответы к вопросам новой версии не привязываются
    assert body["panel_version"] == 2 and all(q["answers"] == [] for q in body["questions"])
    assert body["systems"][0]["history"][0]["panel_version"] == 1
    measured(db, cid, planned=DAY + timedelta(days=15), ok=15, mentioned=9)
    hist = web.get("/api/ai-panel/results").json()["systems"][0]["history"]
    assert [(h["panel_version"], h["series_break"], h["mention_share"]) for h in hist] == [(2, True, 0.6),
                                                                                        (1, False, 0.2)]


def test_purged_text_is_said_not_hidden(web, db, gw, monkeypatch):
    cid, _ = approve(web, db, gw, monkeypatch)
    run = measured(db, cid, ok=15, mentioned=1)
    k = keys(db, cid)[0]
    a = db.get(AiProbeAnswer, (run.id, k))
    a.text, a.text_purged_at = None, now()
    db.commit()
    (ans,) = web.get("/api/ai-panel/results/" + k).json()["answers"]
    assert ans["text"] is None and ans["purged"] is True and ans["mentioned"] is True


def test_other_client_anonymous_and_support_mode_do_not_see_results(web, db, gw, monkeypatch):
    cid, b = approve(web, db, gw, monkeypatch)
    measured(db, cid, ok=15, mentioned=15)
    gw.info = y.YandexUser("3003", "petr", "Петр")
    petr = TestClient(app, follow_redirects=False)
    sign_in(petr, "code-3")
    assert petr.get("/api/ai-panel/results").json() == EMPTY
    assert petr.get("/api/ai-panel/results/g01").status_code == 404
    anon = TestClient(app, follow_redirects=False)
    assert anon.get("/api/ai-panel/results").status_code == 401
    assert anon.get("/api/ai-panel/results/g01").status_code == 401
    r = b.post("/api/support/start", json={"client_id": str(cid), "reason": "Проверка нейросетей"}, headers=H)
    assert r.status_code == 200, r.text
    assert b.get("/api/ai-panel/results").status_code == 403
    assert b.get("/api/ai-panel/results/g01").status_code == 403


def test_same_date_runs_of_two_panel_versions_pick_the_current_one_whatever_the_row_order(web, db, gw, monkeypatch):
    """Приемка PR 713, С1: после переутверждения панели планировщик создает замеры новой версии на те же даты.
    Последним считается замер новой версии, даже если он создан и закрыт раньше и строки лежат в другом порядке."""
    cid, b = approve(web, db, gw, monkeypatch)
    old = measured(db, cid, planned=DAY, ok=15, mentioned=3)
    b.post(admin_url(cid) + "/draft", headers=H)
    assert b.post(admin_url(cid) + "/draft/approve", headers=H).status_code == 200
    new = measured(db, cid, planned=DAY, ok=15, mentioned=9)
    # новый замер «раньше» по времени, старый переписан (строка переезжает в конец таблицы)
    db.execute(text("UPDATE ai_probe_run SET created_at = created_at - interval '1 day', "
                    "finished_at = finished_at - interval '1 day' WHERE id = :id"), {"id": new.id})
    db.execute(text("UPDATE ai_probe_run SET model = 'm-2', planned_for = planned_for WHERE id = :id"), {"id": old.id})
    db.commit()
    body = web.get("/api/ai-panel/results").json()
    hist = body["systems"][0]["history"]
    assert [(h["panel_version"], h["mention_share"]) for h in hist] == [(2, 0.6), (1, 0.2)]
    assert hist[0]["series_break"] is True
    assert sum(1 for q in body["questions"] if q["answers"]) == 15
    (ans,) = web.get("/api/ai-panel/results/" + keys(db, cid)[0]).json()["answers"]
    assert db.get(AiProbeRun, new.id).planned_for.isoformat() == ans["planned_for"] and ans["mentioned"] is True


def test_next_planned_ignores_plans_of_a_replaced_panel(web, db, gw, monkeypatch):
    cid, b = approve(web, db, gw, monkeypatch)
    st.create_run(db, cid, system="alice", kind="search", route="direct",
                  planned_for=st.moscow_day() + timedelta(days=5), mode="live")
    db.commit()
    b.post(admin_url(cid) + "/draft", headers=H)
    assert b.post(admin_url(cid) + "/draft/approve", headers=H).status_code == 200
    assert web.get("/api/ai-panel/results").json()["next_planned"] is None


def test_date_shown_is_when_the_run_finished_and_next_date_only_while_the_schedule_runs(web, db, gw, monkeypatch):
    """Приемка PR 713, Н1 и Н2: замер, созданный задним числом на 01.12 и выполненный сегодня, показывается сегодняшней
    датой; следующая дата только пока замер включен и срок не прошел."""
    cid, _ = approve(web, db, gw, monkeypatch)
    run = measured(db, cid, planned=DAY, ok=15, mentioned=3)
    today = st.moscow_day()
    body = web.get("/api/ai-panel/results").json()
    h = body["systems"][0]["history"][0]
    assert h["planned_for"] == "2026-12-01" and h["measured_on"] == st.moscow_day(run.finished_at).isoformat()
    assert body["next_planned"] is None  # замер выключен
    run.planned_for = today
    db.add(PlatformSetting(key=lim.LIVE_KEY, value="on"))
    db.add(PlatformSetting(key=lim.SYSTEMS_KEY, value="alice"))
    db.commit()
    assert web.get("/api/ai-panel/results").json()["next_planned"] is None  # сервер еще в режиме off
    monkeypatch.setenv(lim.MODE_ENV, "live")
    assert web.get("/api/ai-panel/results").json()["next_planned"] == (today + timedelta(days=31)).isoformat()
    (ans,) = web.get("/api/ai-panel/results/" + keys(db, cid)[0]).json()["answers"]
    assert ans["measured_on"] == h["measured_on"]
    # срок прошел, а замера нет: дату не обещаем
    run.planned_for = today - timedelta(days=32)
    db.commit()
    assert web.get("/api/ai-panel/results").json()["next_planned"] is None


def test_a_run_that_never_started_is_not_a_measurement_for_the_client(web, db, gw, monkeypatch):
    """Имя модели неизвестно или список моделей недоступен: замер закрыт без вопросов и прежний не заслоняет."""
    cid, _ = approve(web, db, gw, monkeypatch)
    never = st.create_run(db, cid, system="alice", kind="search", route="direct", planned_for=DAY, mode="live")
    st.fail_planned_run(db, never)
    db.commit()
    assert web.get("/api/ai-panel/results").json()["systems"] == []
    measured(db, cid, planned=DAY + timedelta(days=1), mentioned=5)
    again = st.create_run(db, cid, system="alice", kind="search", route="direct", planned_for=DAY + timedelta(days=15),
                          mode="live")
    st.fail_planned_run(db, again)
    db.commit()
    body = web.get("/api/ai-panel/results").json()
    assert [h["status"] for h in body["systems"][0]["history"]] == ["done"]
    assert all(q["answers"][0]["status"] == "ok" for q in body["questions"] if q["kind"] == "general")


def test_without_full_answers_the_latest_run_is_shown(web, db, gw, monkeypatch):
    cid, _ = approve(web, db, gw, monkeypatch)
    for n in (0, 15):
        run = measured(db, cid, planned=DAY + timedelta(days=n), ok=0, status="limit")
        assert web.get("/api/ai-panel/results/g01").json()["answers"][0]["planned_for"] == run.planned_for.isoformat()


def test_a_run_without_full_answers_does_not_hide_the_previous_answers(web, db, gw, monkeypatch):
    cid, _ = approve(web, db, gw, monkeypatch)
    measured(db, cid, mentioned=5)
    measured(db, cid, planned=DAY + timedelta(days=15), ok=0, status="limit")
    body = web.get("/api/ai-panel/results").json()
    assert [h["status"] for h in body["systems"][0]["history"]] == ["limit", "done"]  # что замер прерван, видно
    first = next(q for q in body["questions"] if q["key"] == "g01")
    assert first["answers"][0]["mentioned"] is True
    assert web.get("/api/ai-panel/results/g01").json()["answers"][0]["planned_for"] == DAY.isoformat()
    measured(db, cid, planned=DAY + timedelta(days=17), ok=3, mentioned=0, status="failed")  # оборванный тоже
    assert web.get("/api/ai-panel/results/g01").json()["answers"][0]["planned_for"] == DAY.isoformat()
    measured(db, cid, planned=DAY + timedelta(days=20), ok=15, mentioned=0)  # новый полный замер прежний заменяет
    body = web.get("/api/ai-panel/results").json()
    assert next(q for q in body["questions"] if q["key"] == "g01")["answers"][0]["mentioned"] is False
