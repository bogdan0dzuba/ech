"""«О компании»: служба, черновик и подтверждение через API (пакет П2, решение 935, docs/COMPANY-PROFILE.md, разделы 3,
5, 6.4, 8.3). Сайт подменен (FakeTools), извлечение П1 подменено фактами по контракту 8.1 (tools.extract)."""
import copy
import types
import uuid
from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient
from helpers import ORIGIN, count, sign_in
from sqlalchemy import select, text, update
from test_company_draft import FACTS, fact
from test_person_locks import act, meet
from test_site_plan_api import FakeTools, expire, save_site

from echo_api import brief as brief_mod
from echo_api import company_profile_service as cps
from echo_api import site_plan_service as svc
from echo_api import yandex_oauth as y
from echo_api.main import app
from echo_api.models import (
    AppUser,
    AuditLog,
    Brief,
    Client,
    CompanyProfileChange,
    CompanyProfileConfirm,
    CompanyProfileDraft,
    CompanyProfileFact,
    CompanyProfileRun,
    SitePlan,
)

H = {"Origin": ORIGIN}
MAIN = ["company", "services", "regions", "audience", "goal", "banned_words", "price_note", "experience", "facts"]


class ProfileTools(FakeTools):
    """Обход как у плана оптимизации; при profile=True еще захваты страниц, извлечение возвращает заданные факты."""

    def __init__(self):
        super().__init__()
        self.facts = copy.deepcopy(FACTS)
        self.paths = ["/", "/o-kompanii", "/uslugi", "/ceny", "/kontakty"]
        self.profile_calls, self.extract_error, self.script_site = 0, None, False
        self.dropped = {"pii": 2, "injection": 0, "long": 1, "note": "текст сайта"}

    def crawl(self, result, profile=False):
        out = super().crawl(result)
        if profile:
            self.profile_calls += 1
            out = {**out, "captures": [{"path": p} for p in self.paths]}
        return out

    def extract(self, captures, probe):
        if self.extract_error:
            raise self.extract_error
        assert [c["path"] for c in captures] == self.paths
        return {"facts": copy.deepcopy(self.facts), "script_site": self.script_site, "dropped": self.dropped}


@pytest.fixture
def tools(monkeypatch):
    monkeypatch.setenv("ECHO_SITE_AUTO_PLAN", "on")
    t = ProfileTools()
    app.dependency_overrides[svc.get_tools] = lambda: t
    app.dependency_overrides[svc.get_runner] = lambda: svc.InlineRunner()
    yield t
    app.dependency_overrides.pop(svc.get_tools, None)
    app.dependency_overrides.pop(svc.get_runner, None)


def cid_of(web):
    return web.get("/api/me").json()["client"]["id"]


@pytest.fixture
def owner(web, gw, monkeypatch, tools):
    sign_in(web)
    monkeypatch.setenv("ECHO_COMPANY_PROFILE", "clients:" + cid_of(web))
    save_site(web)
    return web


def get(web):
    r = web.get("/api/company-profile", headers=H)
    assert r.status_code == 200, r.text
    return r.json()


def items(state, field):
    return next(f for f in state["fields"] if f["id"] == field)["items"]


def patch(web, version, ops):
    return web.patch("/api/company-profile/draft", json={"version": version, "ops": ops}, headers=H)


def confirm(web, version, seen_version, seen=MAIN, ops=()):
    return web.post("/api/company-profile/confirm", json={"version": version, "seen_version": seen_version,
                                                          "seen": list(seen), "ops": list(ops)}, headers=H)


def brief_data(db):
    db.expire_all()
    row = db.scalar(select(Brief))
    return dict(row.data) if row else {}


def public_sha(web):
    return web.get("/api/brief/public", headers=H).json()["sha"]


def refresh(web, db):
    expire(db)  # лимит 10 минут между запусками не помеха тесту
    r = web.post("/api/company-profile/refresh", headers=H)
    assert r.status_code == 202, r.text
    return r


def test_site_save_runs_extraction_and_get_has_no_side_effects(owner, db, tools):
    assert tools.profile_calls == 1
    run = db.scalar(select(CompanyProfileRun))
    assert (run.status, run.trigger, run.pages_planned) == ("done", "site_saved", 5) and run.facts_count == 10
    assert count(db, CompanyProfileFact) == 10
    assert db.scalar(select(SitePlan.result))["status"] == "ok"  # план оптимизации тот же
    models = (CompanyProfileRun, CompanyProfileFact, CompanyProfileDraft, CompanyProfileChange, CompanyProfileConfirm,
              Brief)
    before = {m: count(db, m) for m in models}
    state = get(owner)
    assert state["analysis"]["status"] == "done" and state["analysis"]["facts"] == 10
    assert [i["text"] for i in items(state, "services")] == ["Монтаж приточной вентиляции", "Обслуживание вентиляции"]
    price = items(state, "price_note")[0]
    assert price["status"] == "found" and price["sensitive"] and price["sources"] == [{"page_title": "Стр"}]
    assert "key" not in price and "quotes" not in price  # цитата отдельным запросом источника
    assert state["needs_confirm"] and state["required_missing"] == [] and len(state["questions"]) == 5
    assert next(f for f in state["fields"] if f["id"] == "tone")["collapsed"]
    src = owner.get("/api/company-profile/sources?item=" + price["id"], headers=H).json()
    assert src["page_url"] == "https://shop.ru/ceny" and src["quotes"] == ["Монтаж: от 7 500 руб за точку"]
    assert {m: count(db, m) for m in before} == before  # GET ничего не пишет и не запускает
    assert len(tools.probe_calls) == 1


def test_switch_off_means_previous_crawl_and_no_run(web, gw, db, tools, monkeypatch):
    sign_in(web)
    monkeypatch.setenv("ECHO_COMPANY_PROFILE", "off")
    save_site(web)
    assert tools.profile_calls == 0 and tools.crawl_calls == 1
    assert count(db, CompanyProfileRun) == 0 and count(db, CompanyProfileDraft) == 0


def test_sweep_prepares_existing_site_after_profile_enabled(web, gw, db, tools, monkeypatch):
    from echo_api.database import session_factory

    sign_in(web)
    monkeypatch.setenv("ECHO_COMPANY_PROFILE", "off")
    save_site(web)
    cid = uuid.UUID(cid_of(web))
    web.put("/api/brief", json={"data": {"goal": "Заявки"}}, headers=H)
    assert svc.waiting_ids(db) == []
    monkeypatch.setenv("ECHO_COMPANY_PROFILE", "clients:" + str(cid))
    assert svc.waiting_ids(db) == [cid]
    expire(db)  # интервал между обычной диагностикой и обходом профиля
    result = svc.sweep_once(tools=tools, runner=svc.InlineRunner(), factory=session_factory())
    assert result["run"] == 1
    db.expire_all()
    assert db.scalar(select(CompanyProfileRun.status)) == "done"
    assert db.scalar(select(CompanyProfileDraft.client_id)) == cid
    assert brief_data(db) == {"goal": "Заявки"}  # анкета меняется только при подтверждении
    assert svc.waiting_ids(db) == []
    assert tools.profile_calls == 1


def test_autosave_keeps_brief_and_cloud_sha(owner, db):
    owner.put("/api/brief", json={"data": {"goal": "Заявки"}}, headers=H)
    sha = public_sha(owner)
    state = get(owner)
    svc_id = items(state, "services")[0]["id"]
    r = patch(owner, state["version"], [{"op": "set_text", "field": "services", "item_id": svc_id,
                                         "value": "Монтаж вентиляции под ключ"}])
    assert r.status_code == 200 and r.json()["version"] == state["version"] + 1
    assert brief_data(db) == {"goal": "Заявки"}
    assert public_sha(owner) == sha  # облачный бриф не читает черновик, brief_sha не меняется
    assert patch(owner, state["version"], []).json()["error"] == "version_conflict"  # вторая вкладка
    after = get(owner)
    item = next(i for i in items(after, "services") if i["id"] == svc_id)
    assert (item["text"], item["origin"]) == ("Монтаж вентиляции под ключ", "client")


def test_confirm_writes_only_seen_fields_and_shown_items(owner, db, tools):
    shown = get(owner)
    v = shown["version"]
    # пока клиент смотрит, фоновый обход приносит новую услугу: черновик растет, клиент конфликта не видит
    tools.facts.append(fact("services", "Чистка воздуховодов", path="/uslugi"))
    refresh(owner, db)
    later = get(owner)
    assert later["version"] == v + 1 and len(items(later, "services")) == 3
    new_id = next(i["id"] for i in items(later, "services") if i["text"] == "Чистка воздуховодов")
    r = confirm(owner, v, v)  # показанная версия устарела: 409 без записи, новые элементы названы
    assert r.status_code == 409 and r.json()["error"] == "version_conflict"
    assert {"field": "services", "id": new_id} in r.json()["new_items"]
    assert brief_data(db) == {}
    r = confirm(owner, v + 1, v, seen=[f for f in MAIN if f != "experience"])  # кабинет перечитал, но не показал
    assert r.status_code == 200, r.text
    body = r.json()
    data = brief_data(db)
    assert data["services"] == "- Монтаж приточной вентиляции\n- Обслуживание вентиляции"  # новое не подтверждено
    assert {"field": "services", "id": new_id} in body["new_items"]
    assert "experience" not in data and "tone" not in data  # не в seen: не пишется, называется в unseen
    assert {"experience", "tone", "services"} <= set(body["unseen"])
    assert data["price_note"] == "Монтаж: от 7 500 руб за точку" and data["company"].startswith("Монтаж вентиляции")
    assert data["audience"] == "Компании"  # предложенное системой и показанное подтверждается
    journal = db.scalar(select(CompanyProfileConfirm))
    assert journal.brief_sha_after != journal.brief_sha_before and "services" in journal.fields
    assert journal.sources["price_note"][0] == {"page_path": "/ceny", "quote": "Монтаж: от 7 500 руб за точку"}
    log = db.scalar(select(AuditLog).where(AuditLog.action == "company_profile.confirm"))
    assert "Монтаж" not in str(log.detail)  # журнал без значений
    state = get(owner)
    assert state["confirmed_at"] and state["unseen"] == body["unseen"]
    st = {i["text"]: i["status"] for i in items(state, "services")}
    assert st == {"Монтаж приточной вентиляции": "confirmed", "Обслуживание вентиляции": "confirmed",
                  "Чистка воздуховодов": "found"}


def test_needs_input_is_not_confirmed_until_resolved(owner, db, tools):
    tools.facts.append(fact("price_note", "Монтаж: от 9 000 руб за точку", path="/montazh", sensitive=True,
                            group="монтаж"))
    refresh(owner, db)
    state = get(owner)
    conflict = items(state, "price_note")[0]
    assert conflict["status"] == "needs_input" and len(conflict["conflict"]) == 2
    r = confirm(owner, state["version"], state["version"])
    assert r.json()["left"] == ["price_note"] and "price_note" not in brief_data(db)
    v = get(owner)["version"]
    r = confirm(owner, v, v, ops=[{"op": "resolve", "field": "price_note", "item_id": conflict["id"], "value": "1"}])
    assert r.status_code == 200 and brief_data(db)["price_note"] == "Монтаж: от 9 000 руб за точку"


def test_put_brief_race_gives_field_changed_and_rebase(owner, db):
    state = get(owner)
    r = owner.put("/api/brief", json={"data": {"services": "Свое из другой вкладки"}}, headers=H)
    assert r.status_code == 200
    assert db.scalar(select(CompanyProfileConfirm.fields)) == ["services"]  # прямое изменение в журнале
    r = confirm(owner, state["version"], state["version"])
    assert r.status_code == 409 and r.json() == {
        "error": "field_changed", "field": "services", "brief_value": "Свое из другой вкладки",
        "draft_value": "- Монтаж приточной вентиляции\n- Обслуживание вентиляции"}
    assert brief_data(db) == {"services": "Свое из другой вкладки"}  # ничего не записано
    r = patch(owner, state["version"], [{"op": "rebase", "field": "services", "keep": "draft"}])
    v = r.json()["version"]
    assert confirm(owner, v, v).status_code == 200
    assert brief_data(db)["services"].startswith("- Монтаж")


def test_failure_after_brief_write_rolls_back_everything(owner, db, monkeypatch):
    state = get(owner)

    def boom(*a, **kw):
        raise RuntimeError("журнал не записан")

    monkeypatch.setattr(cps, "_journal", boom)
    with pytest.raises(RuntimeError):
        confirm(owner, state["version"], state["version"])
    assert brief_data(db) == {}
    assert db.scalar(select(CompanyProfileDraft.version)) == state["version"]
    assert db.scalar(select(CompanyProfileDraft.confirmed_at)) is None and count(db, CompanyProfileConfirm) == 0


def test_too_long_is_422_with_field_and_limit(owner):
    state = get(owner)
    r = patch(owner, state["version"], [{"op": "add", "field": "price_note", "value": "1" * 2001}])
    assert (r.status_code, r.json()) == (422, {"error": "too_long", "field": "price_note", "limit": 2000})
    v = state["version"]
    ops = [{"op": "add", "field": "price_note", "value": "Позиция %d: %s" % (n, "1" * 1500)} for n in range(2)]
    r = confirm(owner, v, v, ops=ops)  # каждая строка в пределе, поле целиком нет: не обрезается молча
    assert (r.status_code, r.json()) == (422, {"error": "too_long", "field": "price_note", "limit": 2000})


def test_reconfirmed_draft_gets_only_proposals_and_decide(owner, db, tools):
    state = get(owner)
    assert confirm(owner, state["version"], state["version"]).status_code == 200
    brief_before = brief_data(db)
    tools.facts = [f for f in tools.facts if f["value"] != "Обслуживание вентиляции"] + [
        fact("services", "Чистка воздуховодов", path="/uslugi")]
    new_price = fact("price_note", "Монтаж: от 8 000 руб за точку", path="/ceny", sensitive=True, group="монтаж")
    tools.facts = [f if f["field"] != "price_note" else new_price for f in tools.facts]
    refresh(owner, db)
    assert brief_data(db) == brief_before  # повторный обход анкету не меняет
    changes = owner.get("/api/company-profile/changes", headers=H).json()["changes"]
    acts = {(c["field"], c["action"]): c for c in changes}
    assert set(acts) == {("services", "add"), ("services", "remove"), ("price_note", "replace")}
    assert acts[("price_note", "replace")]["sources"][0]["quote"] == "Монтаж: от 8 000 руб за точку"
    assert get(owner)["changes_pending"] == 3
    v = get(owner)["version"]
    r = owner.post("/api/company-profile/changes/decide", json={"version": v, "ids": [
        acts[("price_note", "replace")]["id"], acts[("services", "add")]["id"]], "accept": True}, headers=H)
    assert r.status_code == 200, r.text
    data = brief_data(db)
    assert data["price_note"] == "Монтаж: от 8 000 руб за точку"
    assert "- Чистка воздуховодов" in data["services"]
    v = r.json()["version"]
    r = owner.post("/api/company-profile/changes/decide", json={
        "version": v, "ids": [acts[("services", "remove")]["id"]], "accept": False}, headers=H)
    assert r.status_code == 200 and "Обслуживание вентиляции" in brief_data(db)["services"]
    refresh(owner, db)  # то же снова: отклоненное не повторяется, принятое уже в черновике
    assert owner.get("/api/company-profile/changes", headers=H).json()["changes"] == []
    # следующее подтверждение не видит ложного field_changed: base принятых полей обновлен
    v = get(owner)["version"]
    assert confirm(owner, v, v).status_code == 200


def test_isolation_between_clients(owner, db, gw, monkeypatch):
    state = get(owner)
    item = items(state, "price_note")[0]["id"]
    gw.info = y.YandexUser("2002", "petr", "Петр")
    petr = TestClient(app, follow_redirects=False)
    sign_in(petr, "code-2")
    monkeypatch.setenv("ECHO_COMPANY_PROFILE", "all")
    other = petr.get("/api/company-profile", headers=H).json()
    assert other["analysis"]["status"] == "not_started" and all(not f["items"] for f in other["fields"])
    assert petr.get("/api/company-profile/sources?item=" + item, headers=H).status_code == 404
    cid = db.scalar(select(CompanyProfileDraft.client_id))
    change = CompanyProfileChange(client_id=cid, field="services", action="add", new_text="x", sources=[])
    db.add(change)
    db.commit()
    r = petr.post("/api/company-profile/changes/decide", json={"version": 0, "ids": [str(change.id)], "accept": True},
                  headers=H)
    assert (r.status_code, r.json()) == (404, {"error": "change_not_found"})
    assert petr.get("/api/company-profile/changes", headers=H).json() == {"changes": []}


def test_service_hold_closes_writes(owner, db):
    state = get(owner)
    db.execute(text("UPDATE client SET site_off_at = now()"))
    db.commit()
    assert patch(owner, state["version"], []).json() == {"error": "service_hold"}
    assert confirm(owner, state["version"], state["version"]).json() == {"error": "service_hold"}
    assert owner.post("/api/company-profile/refresh", headers=H).json() == {"error": "service_hold"}
    assert get(owner)["version"] == state["version"]


def test_extraction_failure_keeps_plan(web, gw, db, tools, monkeypatch):
    sign_in(web)
    monkeypatch.setenv("ECHO_COMPANY_PROFILE", "clients:" + cid_of(web))
    tools.extract_error = RuntimeError("сбой правил")
    save_site(web)
    assert db.scalar(select(SitePlan.result))["status"] == "ok"
    run = db.scalar(select(CompanyProfileRun))
    assert (run.status, run.reason) == ("failed", "internal")
    assert get(web)["analysis"]["reason_text"]


def test_unavailable_site_and_script_site(web, gw, db, tools, monkeypatch):
    sign_in(web)
    monkeypatch.setenv("ECHO_COMPANY_PROFILE", "clients:" + cid_of(web))
    tools.result = {**tools.result, "status": "no_data"}
    save_site(web)
    state = get(web)
    assert state["analysis"]["status"] == "unavailable"
    assert state["analysis"]["reason_text"] == "Не смогли прочитать страницы сайта"
    assert {f["empty_text"] for f in state["fields"]} == {"Сайт не прочитан"}
    # «Не нашли на сайте» только после чтения сайта (Issue #1778, п. 5)
    run = db.scalar(select(CompanyProfileRun))
    for status, words in (("running", "Ищем на сайте"), ("skipped", "Пока не заполнено"),
                          ("partial", "Не нашли на сайте"), ("done", "Не нашли на сайте")):
        run.status, run.started_at = status, datetime.now(UTC)
        db.commit()
        assert {f["empty_text"] for f in get(web)["fields"] if not f["items"]} == {words}, status


def test_answered_question_is_not_called_missing(web, gw, db, tools, monkeypatch):
    """Проход 29.12: цель выбрали в «Нескольких вопросах», а у ее поля стояло «Не нашли на сайте»."""
    sign_in(web)
    monkeypatch.setenv("ECHO_COMPANY_PROFILE", "clients:" + cid_of(web))
    save_site(web)
    words = lambda s: {f["id"]: f["empty_text"] for f in s["fields"]}  # noqa: E731
    before = get(web)
    assert words(before)["goal"] == words(before)["banned_words"] == "Не нашли на сайте"
    assert patch(web, before["version"], [{"op": "choose", "field": "q_goal", "value": "leads"}]).status_code == 200
    after = words(get(web))
    assert after["goal"] == "Ответ дан ниже, в блоке «Несколько вопросов»"
    assert after["banned_words"] == "Не нашли на сайте"


def test_existing_client_start_then_exists(web, gw, db, tools, monkeypatch):
    sign_in(web)
    save_site(web)  # сайт сохранен до включения: запуска извлечения нет
    monkeypatch.setenv("ECHO_COMPANY_PROFILE", "clients:" + cid_of(web))
    web.put("/api/brief", json={"data": {"services": "Монтаж приточной вентиляции и обслуживание"}}, headers=H)
    assert get(web)["analysis"]["status"] == "not_started"
    expire(db)
    r = web.post("/api/company-profile/start", headers=H)
    assert (r.status_code, r.json()) == (202, {"status": "run"})
    assert db.scalar(select(CompanyProfileRun.trigger)) == "start"
    state = get(web)
    svc_items = items(state, "services")
    assert [(i["origin"], i["status"]) for i in svc_items] == [("brief", "confirmed")]  # анкета не переписана
    texts = {c["new_text"] for c in web.get("/api/company-profile/changes", headers=H).json()["changes"]}
    assert "Обслуживание вентиляции" in texts and "Монтаж приточной вентиляции" not in texts  # уже есть текстом
    assert items(state, "regions")  # пустые поля анкеты заполнены найденным
    assert web.post("/api/company-profile/start", headers=H).json() == {"status": "exists"}


def test_keeps_three_runs_per_host(owner, db):
    for _ in range(4):
        refresh(owner, db)
    assert count(db, CompanyProfileRun) == 3
    assert count(db, CompanyProfileFact) == 30
    assert db.scalar(select(AuditLog.detail).where(AuditLog.action == "company_profile.refresh")) == {"status": "run"}


def test_new_host_builds_new_draft_and_keeps_brief(owner, db, tools):
    state = get(owner)
    v = state["version"]
    assert confirm(owner, v, v).status_code == 200
    data = brief_data(db)
    expire(db)
    tools.result = {**tools.result, "url": "https://new.example.ru", "final_url": "https://new.example.ru/"}
    tools.facts = [fact("services", "Новая услуга", path="/")]
    tools.paths = ["/"]
    save_site(owner, "new.example.ru")
    assert brief_data(db) == data  # подтвержденная анкета остается
    state = get(owner)
    assert state["confirmed_at"] is None
    assert [(i["origin"], i["status"]) for i in items(state, "services")] == [("brief", "confirmed")]


def test_admin_sees_runs_and_facts(web, gw, db, tools, monkeypatch):
    monkeypatch.setenv("ECHO_SUPERADMIN_YANDEX_LOGIN", "ivan")
    sign_in(web)
    gw.info = y.YandexUser("4004", "petr", "Петр")
    petr = TestClient(app, follow_redirects=False)
    sign_in(petr, "code-3")
    cid = cid_of(petr)
    monkeypatch.setenv("ECHO_COMPANY_PROFILE", "clients:" + cid)
    save_site(petr)
    r = web.get("/api/admin/clients/%s/company-profile" % cid, headers=H)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["enabled"] and body["admin"]["runs"][0]["status"] == "done"
    assert len(body["admin"]["facts"]) == 10 and "brief_public" in body["admin"]
    assert body["admin"]["dropped"] == {"pii": 2, "injection": 0, "long": 1}  # только известные причины и числа
    db.execute(update(CompanyProfileRun).values(dropped=None))  # запуск до миграции 0175: не считали
    db.commit()
    body = web.get("/api/admin/clients/%s/company-profile" % cid, headers=H).json()
    assert "dropped" not in body["admin"]
    assert web.get("/api/admin/clients/%s/company-profile" % uuid.uuid4(), headers=H).status_code == 404
    assert petr.get("/api/admin/clients/%s/company-profile" % cid, headers=H).status_code in (401, 403)


def test_no_extractor_reruns_once_extractor_is_deployed(web, gw, db, tools, monkeypatch):
    """Р3 приемки: клиент, включенный до выката П1, получает изучение сайта после выката без кнопки «Обновить»."""
    sign_in(web)
    monkeypatch.setenv("ECHO_COMPANY_PROFILE", "clients:" + cid_of(web))
    tools.extract_error = ImportError("нет П1")
    save_site(web)
    run = db.scalar(select(CompanyProfileRun))
    assert (run.status, run.reason) == ("skipped", "no_extractor")
    site = cps.site_of(db, run.client_id)
    monkeypatch.setattr(cps, "extractor_ready", lambda: False)
    assert not cps.needs_run(db, run.client_id, site)
    monkeypatch.setattr(cps, "extractor_ready", lambda: True)
    assert cps.needs_run(db, run.client_id, site)


def test_rate_limited_start_says_when_last_check_ended(owner, db):
    r = owner.post("/api/company-profile/refresh", headers=H)
    assert r.status_code == 429 and r.json()["error"] == "rate_limited"
    assert r.json()["last_run_at"].startswith(str(db.scalar(select(SitePlan.finished_at)).date()))


def test_two_first_writes_give_conflict_not_500(owner, db, monkeypatch):
    """Р4 приемки: вторая первая запись черновика (две вкладки, version 0) получает 409, а не 500."""
    assert count(db, CompanyProfileDraft) == 1  # черновик уже записан фоновым изучением сайта
    monkeypatch.setattr(cps, "_lock_draft", lambda _db, _cid: None)  # строку не увидели: вкладки начали вместе
    r = patch(owner, 0, [{"op": "add", "field": "facts", "value": "y"}])
    assert (r.status_code, r.json()) == (409, {"error": "version_conflict"})


def changes(web):
    return web.get("/api/company-profile/changes", headers=H).json()["changes"]


def decide(web, ids, accept=True):
    r = web.post("/api/company-profile/changes/decide", json={"version": get(web)["version"], "ids": ids,
                                                              "accept": accept}, headers=H)
    assert r.status_code == 200, r.text
    return r


def confirm_all(web):
    s = get(web)
    assert confirm(web, s["version"], s["version"]).status_code == 200


def test_accepted_change_keeps_confirmed_text_and_skips_unconfirmed_edits(owner, db, tools):
    """С1 и С2 приемки: принятое предложение меняет только свое значение в анкете; подтвержденная позиция, которую
    клиент с тех пор правил, остается в анкете прежней, а его неподтвержденные правки и ответы туда не уходят."""
    confirm_all(owner)
    s = get(owner)
    obs = next(i for i in items(s, "services") if i["text"] == "Обслуживание вентиляции")
    aud = [i["id"] for i in items(s, "audience")]
    assert patch(owner, s["version"], [
        {"op": "set_text", "field": "services", "item_id": obs["id"], "value": "Обслуживание и кондиционеры"},
        {"op": "choose", "field": "q_audience", "value": ",".join(["government", *aud])},
        {"op": "choose", "field": "q_services", "value": obs["id"]}]).status_code == 200
    tools.facts += [fact("services", "Чистка воздуховодов", path="/uslugi"),
                    fact("audience", "Склады", ["для складов"], status="suggested", path="/")]
    refresh(owner, db)
    before = brief_data(db)
    decide(owner, [c["id"] for c in changes(owner) if c["action"] == "add" and c["field"] in ("services", "audience")])
    after = brief_data(db)
    assert after["services"] == before["services"] + "\n- Чистка воздуховодов"
    assert after["audience"] == before["audience"] + ", Склады" and "Госзаказчик" not in after["audience"]
    state = get(owner)
    assert "Обслуживание и кондиционеры" in [i["text"] for i in items(state, "services")]  # правка ждет кнопки
    assert state["needs_confirm"]


def test_legacy_brief_survives_accepted_add(web, gw, db, tools, monkeypatch):
    """С1 приемки, прежняя анкета (как у Лиды): правка в черновике и одно принятое «добавить» не стирают текст поля."""
    sign_in(web)
    save_site(web)
    monkeypatch.setenv("ECHO_COMPANY_PROFILE", "clients:" + cid_of(web))
    web.put("/api/brief", json={"data": {"services": "Монтаж приточной вентиляции и обслуживание",
                                         "company": "Продаем вентиляторы оптом"}}, headers=H)
    expire(db)
    assert web.post("/api/company-profile/start", headers=H).status_code == 202
    s = get(web)
    b = items(s, "services")[0]
    assert patch(web, s["version"], [{"op": "set_text", "field": "services", "item_id": b["id"],
                                      "value": "Монтаж, обслуживание и ремонт"}]).status_code == 200
    add = next(c for c in changes(web) if c["field"] == "services" and c["action"] == "add")
    comp = [c for c in changes(web) if c["field"] == "company"]
    assert [c["action"] for c in comp] == ["replace"]  # С4: одиночное поле заменяется, а не склеивается
    decide(web, [add["id"], comp[0]["id"]])
    data = brief_data(db)
    assert data["services"] == "Монтаж приточной вентиляции и обслуживание\n- " + add["new_text"]
    assert data["company"] == comp[0]["new_text"]


def test_accept_of_vanished_value_is_stale(owner, db, tools):
    confirm_all(owner)
    tools.facts = [f for f in tools.facts if f["value"] != "Челябинск"] + [fact("regions", "Пермь", path="/kontakty")]
    refresh(owner, db)
    rm = next(c for c in changes(owner) if c["action"] == "remove" and c["old_text"] == "Челябинск")
    data = brief_data(db)
    owner.put("/api/brief", json={"data": {**data, "regions": "Екатеринбург"}}, headers=H)
    s = get(owner)
    assert patch(owner, s["version"], [{"op": "rebase", "field": "regions", "keep": "brief"}]).status_code == 200
    r = owner.post("/api/company-profile/changes/decide", json={"version": get(owner)["version"], "ids": [rm["id"]],
                                                                "accept": True}, headers=H)
    assert (r.status_code, r.json()["error"]) == (409, "change_stale")


def test_pending_change_is_superseded_when_next_run_disagrees(owner, db, tools):
    confirm_all(owner)
    tools.facts.append(fact("regions", "Пермь", path="/kontakty"))
    refresh(owner, db)
    perm = next(c for c in changes(owner) if c["new_text"] == "Пермь")
    tools.facts.pop()
    refresh(owner, db)
    db.expire_all()
    assert db.get(CompanyProfileChange, uuid.UUID(perm["id"])).status == "superseded"


def test_needs_run_window_and_begin_run_agree(owner, db, tools):
    """С5 приемки и окно повтора: неудача после свежего done ждет 6 часов, затем запуск действительно создается."""
    cid = db.scalar(select(CompanyProfileRun.client_id))
    site = cps.site_of(db, cid)
    assert cps.begin_run(db, cid, site, "site_saved") is None  # свежий done переиспользуется
    tools.result = {**tools.result, "status": "no_data"}
    refresh(owner, db)
    assert not cps.needs_run(db, cid, site)  # неудача свежая: ждем
    db.execute(text("UPDATE company_profile_run SET started_at = started_at - interval '7 hours', "
                    "finished_at = finished_at - interval '7 hours'"))
    db.commit()
    assert cps.needs_run(db, cid, site)
    tools.result = {**tools.result, "status": "ok"}
    expire(db)
    n = count(db, CompanyProfileRun)
    assert owner.post("/api/company-profile/start", headers=H).json() == {"status": "run"}
    assert count(db, CompanyProfileRun) == min(n + 1, 3) and get(owner)["analysis"]["status"] == "done"


def test_run_is_closed_when_plan_thread_crashes(web, gw, db, tools, monkeypatch):
    sign_in(web)
    monkeypatch.setenv("ECHO_COMPANY_PROFILE", "clients:" + cid_of(web))

    def broken(*_a, **_k):
        raise RuntimeError("база")

    monkeypatch.setattr(svc, "store", broken)
    save_site(web)
    db.expire_all()
    run = db.scalar(select(CompanyProfileRun))
    assert (run.status, run.reason) == ("failed", "internal")


def test_background_merge_meets_first_client_write(owner, db, tools, monkeypatch):
    """С7 приемки: фоновое наложение и первая запись клиента одновременно: факты ложатся на строку клиента."""
    real, calls = cps._lock_draft, []

    def late(d, cid):
        calls.append(1)
        return None if len(calls) == 1 else real(d, cid)

    monkeypatch.setattr(cps, "_lock_draft", late)
    tools.facts.append(fact("regions", "Пермь", path="/kontakty"))
    refresh(owner, db)
    db.expire_all()
    assert db.scalar(select(CompanyProfileRun.status).order_by(CompanyProfileRun.started_at.desc())) == "done"
    assert "Пермь" in [i["text"] for i in items(get(owner), "regions")]


def test_put_brief_locks_draft_before_brief(owner, db, monkeypatch):
    from echo_api import brief as brief_mod

    order = []
    lock, locked = cps.lock_for_brief, brief_mod.locked
    monkeypatch.setattr(cps, "lock_for_brief", lambda *a: order.append("draft") or lock(*a))
    monkeypatch.setattr(brief_mod, "locked", lambda *a, **k: order.append("brief") or locked(*a, **k))
    assert owner.put("/api/brief", json={"data": {"company": "Описание"}}, headers=H).status_code == 200
    assert order[:2] == ["draft", "brief"]


def test_writer_refuses_support_even_past_support_restrict(monkeypatch):
    from fastapi import HTTPException

    from echo_api import company_profile_routes as routes
    from echo_api.config import get_settings

    monkeypatch.setenv("ECHO_COMPANY_PROFILE", "all")
    cur = types.SimpleNamespace(client=types.SimpleNamespace(id=uuid.uuid4()), support=object(), role="owner")
    with pytest.raises(HTTPException) as e:
        routes.writer(cur, get_settings())
    assert e.value.status_code == 403


def test_accepted_replace_of_unseen_single_field_sticks(owner, db, tools):
    """Н1 приемки: стиль из свернутого «Дополнительно» не подтверждали; принятая замена пишется в анкету и в черновик,
    следующее подтверждение с раскрытым блоком ее не откатывает."""
    confirm_all(owner)  # MAIN без tone
    tools.facts = [f if f["field"] != "tone" else fact("tone", "Дружелюбно и просто", ["Мы рядом"],
                                                       status="suggested", path="/") for f in tools.facts]
    refresh(owner, db)
    ch = [c for c in changes(owner) if c["field"] == "tone"]
    assert [c["action"] for c in ch] == ["replace"]
    decide(owner, [ch[0]["id"]])
    assert brief_data(db)["tone"] == "Дружелюбно и просто"
    s = get(owner)
    assert [(i["text"], i["status"]) for i in items(s, "tone")] == [("Дружелюбно и просто", "confirmed")]
    assert confirm(owner, s["version"], s["version"], seen=MAIN + ["tone"]).status_code == 200
    assert brief_data(db)["tone"] == "Дружелюбно и просто"


def test_accepted_replace_of_price_with_conflict(owner, db, tools):
    """Н2 приемки: цена с противоречием не подтверждалась (в анкете ее нет); замена принимается, плашка уходит."""
    tools.facts.append(fact("price_note", "Монтаж: от 9 000 руб за точку", path="/montazh", sensitive=True,
                            group="монтаж"))
    refresh(owner, db)
    s = get(owner)
    assert confirm(owner, s["version"], s["version"]).json()["left"] == ["price_note"]
    tools.facts = [f for f in tools.facts if f["field"] != "price_note"] + [
        fact("price_note", "Монтаж: от 9 500 руб за точку", path="/ceny", sensitive=True, group="монтаж")]
    refresh(owner, db)
    ch = [c for c in changes(owner) if c["field"] == "price_note"]
    assert [c["action"] for c in ch] == ["replace"]
    decide(owner, [ch[0]["id"]])
    assert brief_data(db)["price_note"] == "Монтаж: от 9 500 руб за точку"
    assert not changes(owner) and get(owner)["changes_pending"] == 0
    assert [(i["text"], i["conflict"]) for i in items(get(owner), "price_note")] == [
        ("Монтаж: от 9 500 руб за точку", None)]


def test_decide_refuses_when_brief_field_changed_elsewhere(owner, db, tools):
    """Н5 приемки: поле анкеты изменили прежней формой после построения черновика: decide отвечает field_changed."""
    confirm_all(owner)
    tools.facts.append(fact("regions", "Пермь", path="/kontakty"))
    refresh(owner, db)
    perm = next(c for c in changes(owner) if c["new_text"] == "Пермь")
    owner.put("/api/brief", json={"data": {**brief_data(db), "regions": "Тула"}}, headers=H)
    r = owner.post("/api/company-profile/changes/decide", json={"version": get(owner)["version"], "ids": [perm["id"]],
                                                                "accept": True}, headers=H)
    assert (r.status_code, r.json()["error"], r.json()["field"]) == (409, "field_changed", "regions")
    assert brief_data(db)["regions"] == "Тула"


def test_accept_over_unconfirmed_client_edit_of_confirmed_values(owner, db, tools):
    """Круг 4 приемки: клиент поправил подтвержденные описание и цену без подтверждения, сайт изменил их, клиент
    принял замены. В анкете принятые значения без прежних, черновик держит их же, подтверждение ничего не откатывает."""
    confirm_all(owner)
    s = get(owner)
    comp, price = items(s, "company")[0]["id"], items(s, "price_note")[0]["id"]
    assert patch(owner, s["version"], [
        {"op": "set_text", "field": "company", "item_id": comp, "value": "Моя правка описания"},
        {"op": "set_text", "field": "price_note", "item_id": price, "value": "Монтаж: от 7 000 руб за точку"},
    ]).status_code == 200
    tools.facts = [f for f in tools.facts if f["field"] not in ("company", "price_note")] + [
        fact("company", "Проектируем и монтируем вентиляцию под ключ", path="/o-kompanii"),
        fact("price_note", "Монтаж: от 9 500 руб за точку", path="/ceny", sensitive=True, group="монтаж")]
    refresh(owner, db)
    ch = [c for c in changes(owner) if c["field"] in ("company", "price_note")]
    assert sorted(c["action"] for c in ch) == ["replace", "replace"]
    decide(owner, [c["id"] for c in ch])
    data = brief_data(db)
    assert data["company"] == "Проектируем и монтируем вентиляцию под ключ"
    assert data["price_note"] == "Монтаж: от 9 500 руб за точку"
    s = get(owner)
    assert confirm(owner, s["version"], s["version"]).status_code == 200
    assert brief_data(db) == data


def _price_card(owner, db, tools, value="Монтаж: от 9 500 руб за точку"):
    tools.facts = [f for f in tools.facts if f["field"] != "price_note"] + [
        fact("price_note", value, path="/ceny", sensitive=True, group="монтаж")]
    refresh(owner, db)
    ch = [c for c in changes(owner) if c["field"] == "price_note"]
    assert [c["action"] for c in ch] == ["replace"]
    return ch[0]


def test_card_outdated_by_later_confirm_goes_away(owner, db, tools):
    """Р3 приемки: карточка «заменить 7 500 на 9 500» ждет, клиент сам подтверждает 7 000: карточка уходит, ее
    принятие ничего не меняет."""
    confirm_all(owner)
    card = _price_card(owner, db, tools)
    assert card["old_text"] == "Монтаж: от 7 500 руб за точку"
    s = get(owner)
    pid = items(s, "price_note")[0]["id"]
    v = patch(owner, s["version"], [{"op": "set_text", "field": "price_note", "item_id": pid,
                                     "value": "Монтаж: от 7 000 руб за точку"}]).json()["version"]
    assert [c["id"] for c in changes(owner)] == [card["id"]]  # правка без подтверждения: основание в анкете то же
    assert confirm(owner, v, v).status_code == 200
    assert changes(owner) == [] and get(owner)["changes_pending"] == 0
    r = owner.post("/api/company-profile/changes/decide", json={"version": get(owner)["version"], "ids": [card["id"]],
                                                                "accept": True}, headers=H)
    assert r.status_code == 404 and brief_data(db)["price_note"] == "Монтаж: от 7 000 руб за точку"


def test_stale_card_is_409_and_leaves(owner, db, tools, monkeypatch):
    """Устаревшая карточка, которую не успели убрать (основание сменилось в той же транзакции): 409 change_stale,
    анкета не меняется, карточка уходит, плашка не висит."""
    confirm_all(owner)
    card = _price_card(owner, db, tools)
    monkeypatch.setattr(cps, "_supersede_outdated", lambda *a: None)  # будто карточку не убрали при подтверждении
    s = get(owner)
    pid = items(s, "price_note")[0]["id"]
    v = patch(owner, s["version"], [{"op": "set_text", "field": "price_note", "item_id": pid,
                                     "value": "Монтаж: от 7 000 руб за точку"}]).json()["version"]
    assert confirm(owner, v, v).status_code == 200
    before = brief_data(db)
    r = owner.post("/api/company-profile/changes/decide", json={"version": get(owner)["version"], "ids": [card["id"]],
                                                                "accept": True}, headers=H)
    assert (r.status_code, r.json()) == (409, {"error": "change_stale", "id": card["id"]})
    assert brief_data(db) == before and changes(owner) == []


def test_other_tab_brief_edit_then_keep_draft_then_accept(owner, db, tools):
    """Р2 приемки, несколько вкладок: в другой вкладке анкету поправили (PUT /api/brief), здесь выбрали «оставить
    черновик», потом приняли новую цену с сайта. В анкете одна цена позиции, строка другой вкладки цела, подтверждение
    ничего не откатывает."""
    confirm_all(owner)
    cur = brief_data(db)["price_note"]
    assert owner.put("/api/brief", json={"data": {"price_note": cur + "\nВыезд замерщика бесплатно"}},
                     headers=H).status_code == 200
    s = get(owner)
    r = confirm(owner, s["version"], s["version"])
    assert (r.status_code, r.json()["error"]) == (409, "field_changed")
    assert patch(owner, s["version"], [{"op": "rebase", "field": "price_note", "keep": "draft"}]).status_code == 200
    card = _price_card(owner, db, tools)
    decide(owner, [card["id"]])
    assert brief_data(db)["price_note"] == "Монтаж: от 9 500 руб за точку\nВыезд замерщика бесплатно"
    s = get(owner)
    assert confirm(owner, s["version"], s["version"]).status_code == 200
    assert "7 500" not in brief_data(db)["price_note"]


def test_two_tabs_accept_and_confirm_race_is_version_conflict(owner, db, tools):
    """Две вкладки на одной версии: одна принимает карточку, вторая подтверждает старое: 409 version_conflict, анкета
    с принятым значением."""
    confirm_all(owner)
    card = _price_card(owner, db, tools)
    v = get(owner)["version"]
    assert owner.post("/api/company-profile/changes/decide", json={"version": v, "ids": [card["id"]], "accept": True},
                      headers=H).status_code == 200
    r = confirm(owner, v, v)
    assert (r.status_code, r.json()["error"]) == (409, "version_conflict")
    assert brief_data(db)["price_note"] == "Монтаж: от 9 500 руб за точку"


def test_edit_of_unconfirmed_target_retires_its_card(owner, db, tools):
    """Карточка про неподтвержденный стиль построена на его тексте; клиент сам поправил стиль: карточка уходит."""
    confirm_all(owner)  # без tone
    tools.facts = [f if f["field"] != "tone" else fact("tone", "Дружелюбно и просто", ["Мы рядом"],
                                                       status="suggested", path="/") for f in tools.facts]
    refresh(owner, db)
    card = next(c for c in changes(owner) if c["field"] == "tone")
    s = get(owner)
    assert patch(owner, s["version"], [{"op": "set_text", "field": "tone", "item_id": card["item_id"],
                                        "value": "Строго и коротко"}]).status_code == 200
    assert changes(owner) == []


def test_accepting_one_card_retires_other_card_on_same_value(owner, db, tools):
    confirm_all(owner)
    card = _price_card(owner, db, tools)
    other = CompanyProfileChange(client_id=uuid.UUID(cid_of(owner)), field="price_note", action="replace",
                                 item_id=card["item_id"], old_text=card["old_text"],
                                 new_text="Монтаж: от 9 900 руб за точку", sources=[], status="pending")
    db.add(other)
    db.commit()
    decide(owner, [card["id"]])
    db.expire_all()
    assert db.get(CompanyProfileChange, other.id).status == "superseded"
    assert changes(owner) == []


def test_owner_approval_supplies_topics_without_admin_and_rejects_changed_version(owner, db):
    """Сайт -> черновик -> проверенная анкета -> разрешение -> штатная выдача для подбора тем."""
    from echo_api import content_input
    from echo_api.models import BriefExport

    def delivery():
        db.expire_all()
        return content_input.build(db, {})["items"]

    view = get(owner)
    assert view["needs_confirm"] and not delivery()
    assert confirm(owner, view["version"], view["version"]).status_code == 200
    public = owner.get("/api/brief/public").json()
    assert public["ready"] and not public["approved"] and not delivery()
    assert count(db, BriefExport) == 0
    r = owner.post("/api/brief/public/approve", json={"sha": public["full_sha"]}, headers=H)
    assert r.status_code == 200 and r.json()["approved"]
    [item] = delivery()
    assert set(item["files"]) == {"brief-public.md", "site-pages.tsv"}
    assert item["files"]["brief-public.md"] == public["text"]
    assert "shop.ru" in item["files"]["site-pages.tsv"]
    exported = db.scalar(select(BriefExport))
    assert exported.recipient == "ech-content" and exported.approved_by == db.scalar(select(Brief.approved_by))
    assert owner.put("/api/brief", json={"data": {"goal": "Новые заказы"}}, headers=H).status_code == 200
    assert not owner.get("/api/brief/public").json()["approved"]
    assert not delivery() and count(db, BriefExport) == 1


def test_site_not_opened_reason_does_not_repeat_the_screen_words():
    """Экран сам ставит вокруг причины «Сайт не открылся: ...» и «Ответьте на вопросы» (web/src/companyForm.ts)."""
    from echo_api import company_profile_service as service

    text = service.REASON_TEXT["probe_failed"]
    assert "не открылся" not in text and "Ответьте" not in text


@pytest.mark.parametrize("way", ["brief", "confirm"])
def test_saving_the_profile_and_the_export_do_not_deadlock(owner, db, tools, way):
    """Выгрузка для статей и тем держит клиента (имя папки) и ждет анкету, а сохранение ее держит (#1514)."""
    cid = uuid.UUID(cid_of(owner))
    db.add(Brief(client_id=cid, data={}))  # строка анкеты уже есть: вставка сама взяла бы клиента раньше
    db.commit()
    state = get(owner)
    save = {"brief": lambda: owner.put("/api/brief", json={"data": {"services": "Монтаж"}}, headers=H),
            "confirm": lambda: confirm(owner, state["version"], state["version"])}[way]

    def export(s):  # порядок строк generation_input.export
        s.scalar(select(Client.id).where(Client.id == cid).with_for_update())
        return brief_mod.locked(s, cid) is not None

    saved, ready = meet(db, save, r"^(INSERT INTO|UPDATE brief SET)", act(db, export))
    assert (saved.status_code, ready) == (200, True), saved.text


def test_confirming_the_profile_and_joining_the_accounts(owner, db, tools):
    """Подтверждение держит клиента и пишет журнал со ссылкой на человека, а в другой вкладке он привязывает вход."""
    cid = uuid.UUID(cid_of(owner))
    state = get(owner)

    def join(s):  # порядок строк auth_service.link_identity
        s.scalar(select(AppUser.id).with_for_update())
        return s.scalar(select(Client.id).where(Client.id == cid).with_for_update())

    saved, joined = meet(db, lambda: confirm(owner, state["version"], state["version"]),
                         r"FROM company_profile_draft .*FOR UPDATE$", act(db, join))
    assert (saved.status_code, joined) == (200, cid), saved.text


def test_dropped_keeps_only_known_reasons_and_counts():
    assert cps._counts({"pii": 1, "long": "3", "injection": -1, "note": 5}) == {"pii": 1}
    assert cps._counts(None) is None
    assert cps._counts(["pii"]) is None
