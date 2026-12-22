"""Шаги экрана «Стратегия» и категории ymyl тем плана (docs/CLIENT-PIPELINE.md)."""
import hashlib

from fastapi.testclient import TestClient
from helpers import sign_in
from notify_support import make_article, make_client
from sqlalchemy import select, text
from test_strategy_api import admin_import, client_of, sign_boss, t, topics_body
from test_strategy_generation_input import H, export, files_of, ready
from test_strategy_generation_input import url as gen_url

from echo_api import brief as brief_mod
from echo_api import strategy_service as svc
from echo_api import yandex_oauth as y
from echo_api.main import app
from echo_api.models import Client, PlatformAuditLog, Site, StrategyTopicYmyl


def url(cid):
    return "/api/admin/clients/%s" % cid


def view(boss, cid):
    r = boss.get(url(cid) + "/strategy-topics")
    assert r.status_code == 200, r.text
    return r.json()


def steps(v):
    return {s["key"]: s for s in v["steps"]}


def put_ymyl(boss, cid, key, value):
    return boss.put(url(cid) + "/strategy-ymyl", json={"key": key, "ymyl": value}, headers=H)


def test_new_client_starts_at_tariff_and_waits_for_brief_and_site(web, db, gw, monkeypatch):
    sign_in(web)
    cid = client_of(db)
    boss = sign_boss(gw, monkeypatch)
    v = view(boss, cid)
    assert [s["key"] for s in v["steps"]] == ["tariff", "brief", "site", "topics", "review", "plan", "ymyl"]
    s = steps(v)
    assert v["current"] == "tariff" and s["tariff"]["state"] == "current" and s["tariff"]["who"] == "admin"
    assert "Нет тарифа" in s["tariff"]["text"] and s["tariff"]["action"] == "month_override"
    assert s["brief"]["state"] == "pending" and s["brief"]["who"] == "client"
    assert s["site"]["who"] == "client" and "адрес сайта" in s["site"]["text"]
    assert s["topics"]["action"] == "topics_input"
    assert s["plan"]["done"] is False and v["plan_topics"] == []
    # одно текущее, у готового шага нет «кто действует»
    assert [x["state"] for x in v["steps"]].count("current") == 1


def test_steps_follow_the_path_and_ymyl_is_the_last_step(web, db, gw, monkeypatch):
    boss, cid = ready(web, db, gw, monkeypatch)
    v = view(boss, cid)
    s = steps(v)
    assert s["tariff"]["done"] and "Исключение из тарифа: 5" in s["tariff"]["text"]
    assert s["brief"]["done"] and s["topics"]["done"] and s["plan"]["done"] and s["plan"]["at"]
    assert v["current"] is None and s["ymyl"]["done"]
    keys = [x["key"] for x in v["plan_topics"]]
    assert len(keys) == 2 and all(x["ymyl"] == "нет" and x["ymyl_source"] == "default" and x["query"] for x in v["plan_topics"])
    for k in keys:
        r = put_ymyl(boss, cid, k, "нет")
        assert r.status_code == 200, r.text
    v = r.json()
    assert steps(v)["ymyl"]["done"] and [x["ymyl"] for x in v["plan_topics"]] == ["нет", "нет"]
    assert all(x["ymyl_source"] == "explicit" for x in v["plan_topics"])
    # тема с ymyl не «нет»: шаг назван, но не обещает генерацию без специалиста в брифе (ymyl-specialist)
    v = put_ymyl(boss, cid, keys[0], "медицина").json()
    assert steps(v)["ymyl"]["done"] and "Специалист: <роль>" in steps(v)["ymyl"]["text"]
    assert "готов" not in steps(v)["ymyl"]["text"]
    assert put_ymyl(boss, cid, keys[0], "нет").status_code == 200
    plan = svc.approved_plan(db, cid)
    # Все темы плана имеют значение, включая тему вне генерации.
    assert {t["key"]: t.get("ymyl") for t in plan["topics"] if t["key"] in keys} == {k: "нет" for k in keys}
    assert len(plan["topics"]) == 3 and all(t["ymyl"] == "нет" for t in plan["topics"])
    assert [t["ymyl_source"] for t in plan["topics"]].count("default") == 1
    # версия стратегии неизменна: ymyl лежит отдельно, а не в карточке версии
    assert "ymyl" not in str(db.execute(text("SELECT result FROM strategy WHERE client_id = :c"), {"c": cid}).scalar())


def test_generation_export_takes_named_ymyl_and_choice_in_export_is_stronger(web, db, gw, monkeypatch):
    boss, cid = ready(web, db, gw, monkeypatch)
    keys = [x["key"] for x in view(boss, cid)["plan_topics"]]
    assert put_ymyl(boss, cid, keys[0], "финансы").status_code == 200
    g = boss.get(gen_url(cid)).json()
    assert [x["ymyl"] for x in g["topics"]] == ["финансы", "нет"]
    assert [x["ymyl_source"] for x in g["topics"]] == ["explicit", "default"]
    from test_content_input import item_of, run
    automatic = item_of(run(db))["files"]["plan.tsv"].splitlines()
    assert [x.split("\t")[7] for x in automatic if not x.startswith("#")] == ["финансы", "нет"]
    r = export(boss, cid, g, ymyl={})  # у второй темы значения нет нигде
    plan = files_of(r)["content/shop-ru/plan.tsv"].decode().splitlines()
    assert [x.split("\t")[7] for x in plan[1:]] == ["финансы", "нет"]
    assert put_ymyl(boss, cid, keys[1], "право").status_code == 200
    plan = files_of(export(boss, cid, g, ymyl={}))["content/shop-ru/plan.tsv"].decode().splitlines()
    assert [x.split("\t")[7] for x in plan[1:]] == ["финансы", "право"]
    plan = files_of(export(boss, cid, g, ymyl={keys[0]: "нет"}))["content/shop-ru/plan.tsv"].decode().splitlines()
    assert [x.split("\t")[7] for x in plan[1:]] == ["нет", "право"]


def test_ymyl_refusals_and_clearing(web, db, gw, monkeypatch):
    boss, cid = ready(web, db, gw, monkeypatch)
    key = view(boss, cid)["plan_topics"][0]["key"]
    for bad in ("здоровье", "НЕТ", " нет", ""):
        r = put_ymyl(boss, cid, key, bad)
        assert (r.status_code, r.json()["error"]) == (422, "bad_ymyl"), bad
    assert put_ymyl(boss, cid, "нет такой темы", "нет").json()["error"] == "topic_not_found"
    assert put_ymyl(boss, cid, "x" * 201, "нет").status_code == 404
    assert boss.put(url(cid) + "/strategy-ymyl", json={"key": key}, headers=H).status_code == 422
    assert boss.put(url(cid) + "/strategy-ymyl", json={"key": key, "ymyl": "нет", "x": 1}, headers=H).status_code == 422
    assert put_ymyl(boss, cid, key, "медицина").status_code == 200
    assert put_ymyl(boss, cid, key, "право").status_code == 200  # повтор заменяет
    assert db.scalars(select(StrategyTopicYmyl.ymyl).where(StrategyTopicYmyl.client_id == cid)).all() == ["право"]
    assert put_ymyl(boss, cid, key, None).status_code == 200
    assert put_ymyl(boss, cid, key, None).status_code == 200  # снять снятое не ошибка
    assert db.scalars(select(StrategyTopicYmyl).where(StrategyTopicYmyl.client_id == cid)).all() == []
    rows = db.scalars(select(PlatformAuditLog).where(PlatformAuditLog.action == "strategy.topic_ymyl")
                      .order_by(PlatformAuditLog.id)).all()
    ref = hashlib.sha256(key.encode()).hexdigest()[:16]
    assert [(r.detail["ymyl"], r.detail["key"]) for r in rows] == [("медицина", ref), ("право", ref), (None, ref),
                                                                    (None, ref)]
    assert all(key not in str(r.detail) for r in rows)  # слова запроса в журнал не идут


def test_ymyl_only_for_approved_plan_and_own_client(web, db, gw, monkeypatch):
    boss, cid = ready(web, db, gw, monkeypatch)
    key = view(boss, cid)["plan_topics"][0]["key"]
    gw.info = y.YandexUser("3003", "petr", "Петр")
    petr = TestClient(app, follow_redirects=False)
    sign_in(petr, "code-3")
    petr.put("/api/site", json={"url": "petr.ru", "engine": "wordpress"}, headers=H)
    cid2 = client_of(db, "petr")
    r = put_ymyl(boss, cid2, key, "нет")
    assert (r.status_code, r.json()["error"]) == (409, "not_approved")
    assert put_ymyl(boss, "00000000-0000-0000-0000-000000000000", key, "нет").status_code == 404
    assert db.scalars(select(StrategyTopicYmyl).where(StrategyTopicYmyl.client_id == cid2)).all() == []


def test_client_cannot_use_ymyl_route(web, db):
    sign_in(web)
    cid = client_of(db)
    r = web.put(url(cid) + "/strategy-ymyl", json={"key": "k", "ymyl": "нет"}, headers=H)
    assert r.status_code in (401, 403)


# ---------- приемка «сломай» PR #833: С1-С3 ----------

def test_written_topics_finish_the_step_and_filtered_topics_ask_for_new_set(web, db, gw, monkeypatch):
    """С1: статьи по всем темам плана уже есть: шаг готов с этой причиной, а не «клиент действует»; темы, отсеянные из-за
    короткого актива, ведут к новому набору тем (действует админ)."""
    boss, cid = ready(web, db, gw, monkeypatch)
    g = boss.get(gen_url(cid)).json()
    for x in g["topics"]:
        make_article(db, db.get(Client, cid), title="Статья " + x["slug"], slug=x["slug"])
    v = view(boss, cid)
    s = steps(v)["ymyl"]
    assert s["done"] and "уже есть" in s["text"] and v["plan_topics"] == []
    # следующий план система собрала бы сама, но тем для него в наборе не осталось (решение 1287)
    assert v["current"] == "review" and steps(v)["review"]["code"] == "no_new_topics"


def test_short_asset_only_plan_points_to_topic_set(web, db, gw, monkeypatch):
    boss, cid = ready(web, db, gw, monkeypatch, t("кухонный уголок", asset="таблица"))
    s = steps(view(boss, cid))["ymyl"]
    assert (s["done"], s["who"], s["action"]) == (False, "admin", "topics_input") and "набор тем" in s["text"]


def test_sensitive_ymyl_survives_changed_brief(web, db, gw, monkeypatch):
    """Явная чувствительная категория сохраняется при смене брифа."""
    boss, cid = ready(web, db, gw, monkeypatch)
    keys = [x["key"] for x in view(boss, cid)["plan_topics"]]
    for k in keys:
        assert put_ymyl(boss, cid, k, "медицина").status_code == 200
    web.put("/api/brief", json={"data": {"services": "Диваны, кровати и шкафы", "company": "Мебель Плюс"}}, headers=H)
    sha = boss.get("/api/admin/clients/%s/brief-public" % cid).json()["full_sha"]
    assert boss.post("/api/admin/clients/%s/brief-public/approve" % cid, json={"sha": sha}, headers=H).status_code == 200
    topics = (t("кухонный уголок", demand=3000), t("шкаф купе на заказ", asset="калькулятор расхода"),
              t("диваны с доставкой"))
    assert admin_import(boss, cid, topics_body(db, cid, *topics)).status_code == 201
    s = web.post("/api/strategy", headers=H).json()["strategy"]
    r = web.post("/api/strategy/approve", json={"version": s["version"], "plan_sha": s["plan_sha"]}, headers=H)
    assert r.status_code == 200, r.text
    v = view(boss, cid)
    assert v["current"] is None and steps(v)["ymyl"]["done"]
    assert all(x["ymyl"] == "медицина" and x["ymyl_source"] == "explicit"
               for x in v["plan_topics"] if x["key"] in keys)
    plan = svc.approved_plan(db, cid)
    assert all(x["ymyl"] == "медицина" for x in plan["topics"] if x["key"] in keys)
    g = boss.get(gen_url(cid)).json()
    plan = files_of(export(boss, cid, g, ymyl={}))["content/shop-ru/plan.tsv"].decode().splitlines()
    assert [x.split("\t")[7] for x in plan[1:]] == ["медицина", "медицина"]
    from test_content_input import item_of, run
    automatic = item_of(run(db))["files"]["plan.tsv"].splitlines()
    assert [x.split("\t")[7] for x in automatic if "\t" in x][1:] == ["медицина", "медицина"]


def test_named_ymyl_of_another_client_and_site_is_not_used(web, db, gw, monkeypatch):
    """Изоляция: у другого клиента те же ключи тем с явной категорией, у первого остается значение по умолчанию."""
    boss, cid = ready(web, db, gw, monkeypatch)
    keys = [x["key"] for x in view(boss, cid)["plan_topics"]]
    other, _owner = make_client(db, name="Чужой", owner="petr")
    site = Site(client_id=other.id, url="https://other.example", engine="wordpress")
    db.add(site)
    db.flush()
    for k in keys:
        db.add(StrategyTopicYmyl(client_id=other.id, site_id=site.id, topic_key=k, ymyl="медицина", brief_sha="0" * 64))
    db.commit()
    assert {(x["ymyl"], x["ymyl_source"]) for x in view(boss, cid)["plan_topics"]} == {("нет", "default")}
    assert {(x["ymyl"], x["ymyl_source"]) for x in boss.get(gen_url(cid)).json()["topics"]} == {("нет", "default")}
    assert put_ymyl(boss, cid, keys[0], "право").status_code == 200
    assert put_ymyl(boss, cid, keys[0], None).status_code == 200
    rows = db.scalars(select(StrategyTopicYmyl).where(StrategyTopicYmyl.client_id == other.id)).all()
    assert sorted(r.topic_key for r in rows) == sorted(keys) and {r.ymyl for r in rows} == {"медицина"}


def test_hold_and_public_client_are_not_ready_for_generation(web, db, gw, monkeypatch):
    """С3: шаги не пишут «готово», когда выгрузка откажет: приостановка обслуживания и клиент Echo AI."""
    boss, cid = ready(web, db, gw, monkeypatch)
    for k in [x["key"] for x in view(boss, cid)["plan_topics"]]:
        assert put_ymyl(boss, cid, k, "нет").status_code == 200
    assert view(boss, cid)["current"] is None
    db.execute(text("UPDATE client SET status = 'suspended' WHERE id = :c"), {"c": cid})
    db.commit()
    s = steps(view(boss, cid))["ymyl"]
    assert (s["done"], s["who"]) == (False, "admin") and "остановлено" in s["text"]
    db.execute(text("UPDATE client SET status = 'active' WHERE id = :c"), {"c": cid})
    db.commit()
    monkeypatch.setattr(brief_mod, "PUBLIC_REPO_CLIENTS", frozenset({"shop-ru"}))
    s = steps(view(boss, cid))["ymyl"]
    assert s["done"] is False and "Echo AI" in s["text"]


def test_partly_filtered_plan_is_not_silently_ready(web, db, gw, monkeypatch):
    """С4: часть тем плана отсеяна (короткий актив): шаг не готов, действует админ, нужен исправленный набор тем."""
    boss, cid = ready(web, db, gw, monkeypatch, t("кухонный уголок", demand=3000), t("шкаф купе на заказ", asset="таблица"))
    v = view(boss, cid)
    assert [x["query"] for x in v["plan_topics"]] == ["кухонный уголок"]
    s = steps(v)["ymyl"]
    assert not s["done"] and "Отсеяно 1 из 2" in s["text"]
    v = put_ymyl(boss, cid, v["plan_topics"][0]["key"], "нет").json()
    s = steps(v)["ymyl"]
    assert (s["done"], s["who"], s["action"]) == (False, "admin", "topics_input") and v["current"] == "ymyl"
    assert "Отсеяно 1 из 2 новых тем плана" in s["text"] and "набор тем" in s["text"]
    assert "К передаче автору готова только часть плана. Тем готово к передаче: 1." in s["text"]


def test_partial_plan_denominator_excludes_updates_and_written(web, db, gw, monkeypatch):
    boss, cid = ready(web, db, gw, monkeypatch, t("кухонный уголок", demand=3000),
                      t("шкаф купе на заказ", asset="таблица"), t("диваны с доставкой"),
                      t("столы деревянные на заказ", asset="калькулятор расхода"))
    rows = boss.get(gen_url(cid)).json()["topics"]
    assert len(rows) == 2
    make_article(db, db.get(Client, cid), title="Статья", slug=rows[0]["slug"])
    v = view(boss, cid)
    assert len(v["plan_topics"]) == 1
    s = steps(v)["ymyl"]
    assert "Тем готово к передаче: 1. Отсеяно 1 из 2 новых тем плана" in s["text"]
    assert not s["done"] and s["action"] == "topics_input" and s["code"] == "topics_dropped"


def test_topics_over_paid_rest_are_named(web, db, gw, monkeypatch):
    from echo_api import service_package, work_access

    boss, cid = ready(web, db, gw, monkeypatch)
    assert "оплаченного остатка" not in steps(view(boss, cid))["ymyl"]["text"]
    monkeypatch.setattr(work_access, "enforcing", lambda *a, **k: True)
    monkeypatch.setattr(work_access, "allows", lambda *a, **k: True)
    monkeypatch.setattr(service_package, "after_term_slots", lambda *a, **k: 1)
    v = view(boss, cid)
    s = steps(v)["ymyl"]
    assert s["done"] and len(v["plan_topics"]) == 1
    assert "Тем сверх оплаченного остатка, в передачу не входят: 1." in s["text"]
