"""Панель контрольных вопросов к нейросетям: API админки и кабинета (Issue #658). Сеть и модели не вызываются."""
import pytest
from fastapi.testclient import TestClient
from helpers import ORIGIN, sign_in
from sqlalchemy import select
from test_strategy_api import client_of, sign_boss

from echo_api import ai_panel as ap
from echo_api import yandex_oauth as y
from echo_api.main import app
from echo_api.models import PlatformAuditLog

H = {"Origin": ORIGIN}
BRIEF = {"company": "ООО «Ромашка»", "services": "Диваны на заказ\nКровати", "regions": "Казань",
         "competitors": "Лотос (lotos.ru)"}


def setup(web, db):
    sign_in(web)
    assert web.put("/api/site", json={"url": "shop.ru", "engine": "wordpress"}, headers=H).status_code == 200
    assert web.put("/api/brief", json={"data": BRIEF}, headers=H).status_code == 200
    return client_of(db)


def admin_url(cid):
    return "/api/admin/clients/%s/ai-panel" % cid


def test_admin_flow_draft_edit_aliases_approve_and_client_view(web, db, gw, monkeypatch):
    cid = setup(web, db)
    b = sign_boss(gw, monkeypatch)
    url = admin_url(cid)
    assert web.get("/api/ai-panel").json() == {"panel": None}  # до утверждения у клиента пусто
    first = b.get(url)
    assert first.status_code == 200 and first.json() == {"approved": None, "draft": None, "versions": 0}
    r = b.post(url + "/draft", headers=H)
    assert r.status_code == 201, r.text
    draft = r.json()["draft"]
    assert draft["version"] == 1 and len(draft["questions"]) == 20 and draft["problems"] == []
    assert draft["brands"] == ["ООО «Ромашка»"] and draft["domains"] == ["shop.ru"]
    assert b.post(url + "/draft", headers=H).json() == {"error": "draft_exists"}
    assert web.get("/api/ai-panel").json() == {"panel": None}  # черновик клиенту не виден

    r = b.put(url + "/draft/questions/g01", json={"text": "Какие компании в Казани делают диваны на заказ?"}, headers=H)
    assert r.status_code == 200
    r = b.put(url + "/draft/questions/g02", json={"text": "Ромашка лучшая? Какие диваны выбрать в Казани?"}, headers=H)
    assert r.status_code == 200 and {"code": "brand_in_general", "key": "g02"} in r.json()["draft"]["problems"]
    r = b.post(url + "/draft/approve", headers=H)
    assert r.status_code == 422 and r.json()["error"] == "panel_invalid"
    assert {"code": "brand_in_general", "key": "g02"} in r.json()["problems"]
    b.put(url + "/draft/questions/g02", json={"text": "Как выбрать диван для маленькой гостиной в Казани?"}, headers=H)
    r = b.post(url + "/draft/questions", json={"text": "Как выбрать матрас для детской кровати?", "kind": "general"},
               headers=H)
    assert r.status_code == 201
    assert b.delete(url + "/draft/questions/x01", headers=H).status_code == 200
    lotos = {"label": "Лотос", "names": ["Лотос"], "domains": ["lotos.ru"]}
    r = b.put(url + "/draft/aliases", json={"brands": ["Ромашка", "Romashka"], "domains": ["shop.ru"],
                                           "competitors": [lotos], "transfer_ack": False}, headers=H)
    assert r.status_code == 200 and r.json()["draft"]["brands"] == ["Romashka", "Ромашка"]
    r = b.post(url + "/draft/approve", headers=H)
    assert r.status_code == 200, r.text
    assert r.json()["draft"] is None and r.json()["approved"]["version"] == 1
    assert b.post(url + "/draft/approve", headers=H).json() == {"error": "no_draft"}

    client_side = web.get("/api/ai-panel")
    assert client_side.status_code == 200 and client_side.headers["cache-control"] == "no-store"
    panel = client_side.json()["panel"]
    assert panel["version"] == 1 and len(panel["questions"]) == 20 and panel["region"] == "Казань"
    for hidden in ("brands", "domains", "competitors", "Лотос", "transfer_ack", "brief_sha"):
        assert hidden not in client_side.text, hidden

    # клиент предлагает замену: ничего не меняется
    r = web.post("/api/ai-panel/suggestions", json={"key": "g03", "text": "Как выбрать диван для большой семьи?"},
                 headers=H)
    assert r.status_code == 200
    q = {x["key"]: x for x in r.json()["panel"]["questions"]}["g03"]
    assert q["suggestion"] == "Как выбрать диван для большой семьи?" and q["text"] != q["suggestion"]
    bad = web.post("/api/ai-panel/suggestions", json={"key": "g03", "text": "Ромашка лучше всех в городе?"}, headers=H)
    assert bad.status_code == 422 and bad.json() == {"error": "brand_in_general"}
    assert web.post("/api/ai-panel/suggestions", json={"key": "zz", "text": "Как выбрать диван для семьи?"},
                    headers=H).status_code == 404
    seen = b.get(url).json()["approved"]["questions"]
    assert {x["key"]: x for x in seen}["g03"]["suggestion"].startswith("Как выбрать диван для большой")

    # журнал платформы: только id, версия, ключи и числа, без текстов вопросов и названий
    rows = db.scalars(select(PlatformAuditLog).where(PlatformAuditLog.action.like("ai_panel.%"))).all()
    assert {r.action for r in rows} == {"ai_panel.draft", "ai_panel.question", "ai_panel.aliases", "ai_panel.approve"}
    dumped = str([r.detail for r in rows])
    for text_ in ("диван", "Ромашка", "Лотос", "lotos"):
        assert text_ not in dumped, text_


def test_discard_and_next_version_keep_the_approved_panel(web, db, gw, monkeypatch):
    cid = setup(web, db)
    b = sign_boss(gw, monkeypatch)
    url = admin_url(cid)
    b.post(url + "/draft", headers=H)
    b.post(url + "/draft/approve", headers=H)
    r = b.post(url + "/draft", headers=H)
    assert r.json()["draft"]["version"] == 2 and r.json()["approved"]["version"] == 1
    assert b.delete(url + "/draft", headers=H).json()["draft"] is None
    assert web.get("/api/ai-panel").json()["panel"]["version"] == 1
    assert b.delete(url + "/draft", headers=H).json() == {"error": "no_draft"}


def test_bad_input_is_a_422_not_a_500(web, db, gw, monkeypatch):
    cid = setup(web, db)
    b = sign_boss(gw, monkeypatch)
    url = admin_url(cid)
    b.post(url + "/draft", headers=H)
    for body in ({"text": 5, "kind": "general"}, {"text": "Как выбрать диван в этом городе?"},
                 {"text": "Как выбрать диван в этом городе?", "kind": "general", "extra": 1}):
        assert b.post(url + "/draft/questions", json=body, headers=H).status_code == 422
    assert b.post(url + "/draft/questions", json={"text": "Как выбрать диван в этом городе?", "kind": "weird"},
                  headers=H).json() == {"error": "bad_kind"}
    assert b.put(url + "/draft/aliases", json={"brands": "x", "domains": []}, headers=H).status_code == 422
    r = b.put(url + "/draft/aliases", json={"brands": ["ИП"], "domains": ["shop.ru"]}, headers=H)
    assert r.status_code == 422 and r.json()["error"] == "alias_short"
    assert b.put(url + "/draft/questions/g01", json={"text": "я" * 301}, headers=H).status_code == 422
    assert b.get("/api/admin/clients/not-an-id/ai-panel").status_code == 404
    assert b.post("/api/admin/clients/00000000-0000-0000-0000-000000000000/ai-panel/draft",
                  headers=H).status_code == 404


def test_other_client_and_anonymous_cannot_see_or_change_the_panel(web, db, gw, monkeypatch):
    cid = setup(web, db)
    b = sign_boss(gw, monkeypatch)
    url = admin_url(cid)
    b.post(url + "/draft", headers=H)
    b.post(url + "/draft/approve", headers=H)
    gw.info = y.YandexUser("3003", "petr", "Петр")
    petr = TestClient(app, follow_redirects=False)
    sign_in(petr, "code-3")
    assert petr.get("/api/ai-panel").json() == {"panel": None}
    assert petr.post("/api/ai-panel/suggestions", json={"key": "g01", "text": "Как выбрать диван для семьи?"},
                     headers=H).json() == {"error": "no_panel"}
    for method, path in (("get", ""), ("post", "/draft"), ("post", "/draft/approve"), ("delete", "/draft")):
        assert getattr(petr, method)(url + path, headers=H).status_code in (401, 403), path  # админка не для клиента
    anon = TestClient(app, follow_redirects=False)
    assert anon.get("/api/ai-panel").status_code == 401
    assert anon.post("/api/ai-panel/suggestions", json={"key": "g01", "text": "Как выбрать диван?"},
                     headers=H).status_code in (401, 403)
    assert anon.get(url).status_code in (401, 403)


def test_support_mode_does_not_open_the_client_panel_route(web, db, gw, monkeypatch):
    """Маршрут кабинета не в перечне чтения режима «поддержка» (support.ALLOWED_GET): админ читает панель через
    админку, а предложения от имени клиента в режиме поддержки невозможны (только чтение)."""
    cid = setup(web, db)
    b = sign_boss(gw, monkeypatch)
    url = admin_url(cid)
    b.post(url + "/draft", headers=H)
    b.post(url + "/draft/approve", headers=H)
    r = b.post("/api/support/start", json={"client_id": str(cid), "reason": "Проверка панели"}, headers=H)
    assert r.status_code == 200, r.text
    assert b.get("/api/ai-panel").status_code == 403
    assert b.post("/api/ai-panel/suggestions", json={"key": "g01", "text": "Как выбрать диван для семьи?"},
                  headers=H).status_code == 403


def test_draft_from_long_company_description_is_not_500(web, db, gw, monkeypatch):
    """Описание компании в несколько абзацев (предел брифа 5000) не название: бренд пуст, черновик строится (PR 796)."""
    cid = setup(web, db)
    text = "\n\n".join("%d. Услуга номер %d: подробное описание на пару предложений." % (i, i) for i in range(1, 13))
    assert web.put("/api/brief", json={"data": {"company": text}}, headers=H).status_code == 200
    b = sign_boss(gw, monkeypatch)
    r = b.post(admin_url(cid) + "/draft", headers=H)
    assert r.status_code == 201, r.text
    draft = r.json()["draft"]
    assert draft["brands"] == [] and draft["domains"] == ["shop.ru"]  # описание брендом не стало
    assert [q["key"] for q in draft["questions"] if q["kind"] == "branded"] == ["b05"]  # только вопрос по домену


@pytest.mark.parametrize("company, brand", [
    ("Ромашка", True), ("Я" + "я" * 99, True),  # одна строка до 100 знаков: название
    ("Я" + "я" * 100, False),  # 101 знак: описание
    ("Ромашка\nдиваны на заказ", False),  # две строки: описание
])
def test_company_is_brand_only_when_one_short_line(web, db, gw, monkeypatch, company, brand):
    cid = setup(web, db)
    assert web.put("/api/brief", json={"data": {"company": company}}, headers=H).status_code == 200
    b = sign_boss(gw, monkeypatch)
    r = b.post(admin_url(cid) + "/draft", headers=H)
    assert r.status_code == 201, r.text
    assert (r.json()["draft"]["brands"] == [company]) is brand


@pytest.mark.parametrize("company", ["ООО", "Ли", "!!!", "ООО «Ли»"])
def test_draft_with_an_unusable_one_line_name_is_not_500(web, db, gw, monkeypatch, company):
    """Одна строка без пригодного для поиска названия: черновик строится, вопрос о компании только по домену (#798)."""
    cid = setup(web, db)
    assert web.put("/api/brief", json={"data": {"company": company}}, headers=H).status_code == 200
    b = sign_boss(gw, monkeypatch)
    r = b.post(admin_url(cid) + "/draft", headers=H)
    assert r.status_code == 201, r.text
    draft = r.json()["draft"]
    usable = company == "ООО «Ли»"  # пять букв вместе с формой: название принимается, как и раньше
    assert draft["brands"] == ([company] if usable else [])
    assert len([q for q in draft["questions"] if q["kind"] == "branded"]) == (5 if usable else 1)
    assert draft["problems"] == ([] if usable else [{"code": "no_brand"}])  # утвердить нельзя, пока админ не задаст название


@pytest.mark.parametrize("company, doubtful", [
    ("Монтаж вентиляции для складов", True), ("Ромашка", False), ("Детский мир", False), ("Дом быта на Ленина", False),
    ("ООО монтаж вентиляции складов", False), ("«Мир пряжи и вязания»", False), ("Студия Art и дизайн", False)])
def test_a_name_that_looks_like_a_description_is_a_warning_not_a_refusal(web, db, gw, monkeypatch, company, doubtful):
    assert ap.brand_doubtful("ООО") is False  # непригодное название: не падает
    cid = setup(web, db)
    assert web.put("/api/brief", json={"data": {"company": company}}, headers=H).status_code == 200
    b = sign_boss(gw, monkeypatch)
    draft = b.post(admin_url(cid) + "/draft", headers=H).json()["draft"]
    assert draft["brands"] == [company]
    assert ({"code": "brand_doubtful", "value": company} in draft["warnings"]) is doubtful
    assert b.post(admin_url(cid) + "/draft/approve", headers=H).status_code == 200
