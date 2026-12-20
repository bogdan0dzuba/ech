"""Пробы приемки «сломай» PR 1086 (временный файл, не коммитится)."""
import hashlib

from helpers import ORIGIN
from notify_support import make_article
from sqlalchemy import select
from test_strategy_api import admin_import, setup_site, sign_boss, t, topics_body
from test_strategy_generation_input import ready, url as gurl

from echo_api import generation_input as gen
from echo_api import strategy_service as svc
from echo_api.models import Client, Article

H = {"Origin": ORIGIN}


def q_of(view):
    by = {c["key"]: c["query"] for c in view["result"]["topics"]}
    return [by[k] for k in view["result"]["month_plan"]["topics"]]


def rebuild(web):
    r = web.post("/api/strategy", headers=H)
    assert r.status_code == 201, r.text
    return r.json()["strategy"]


def approve(web, s):
    r = web.post("/api/strategy/approve", json={"version": s["version"], "plan_sha": s["plan_sha"]}, headers=H)
    assert r.status_code == 200, r.text


def preview_rows(boss, cid):
    r = boss.get(gurl(cid))
    return r.status_code, (r.json() if r.headers.get("content-type", "").startswith("application/json") else r.text)



TOPICS = (t("кухонный уголок", demand=3000), t("шкаф купе на заказ", asset="калькулятор расхода"),
          t("диваны с доставкой"), t("стул", asset=""), t("кровать с подъемным механизмом", asset="таблица размеров"))


def setup(web, db, gw, monkeypatch, cap):
    boss, cid = ready(web, db, gw, monkeypatch, *TOPICS)
    boss.put("/api/admin/clients/%s/strategy-month" % cid, json={"month_articles": cap, "reason": "проба"}, headers=H)
    return boss, cid


def written(db, cid, query):
    client = db.get(Client, cid)
    return make_article(db, client, title=query[0].upper() + query[1:], status="approved", approved=True, slug=gen.translit(query))


def rows(db, cid):
    plan = svc.approved_plan(db, cid)
    r, sk = gen.rows_of(db, cid, plan["topics"]) if plan["status"] == "ok" else ([], [plan])
    return [x["primary_query"] for x in r], [(x["query"], x["kind"]) for x in sk if "query" in x]


def test_two_months_cap1(web, db, gw, monkeypatch):
    boss, cid = setup(web, db, gw, monkeypatch, 1)
    s1 = rebuild(web); approve(web, s1)
    print("M1 plan", q_of(s1), "rows", rows(db, cid))
    written(db, cid, "кухонный уголок")
    s2 = rebuild(web)
    print("M2 cards", [(c["query"], c["decision"]) for c in s2["result"]["topics"]])
    print("M2 plan", q_of(s2)); approve(web, s2)
    print("M2 rows", rows(db, cid))
    written(db, cid, "кровать с подъемным механизмом")
    s3 = rebuild(web)
    print("M3 plan", q_of(s3)); approve(web, s3); print("M3 rows", rows(db, cid))
    written(db, cid, "шкаф купе на заказ")
    s4 = rebuild(web)
    print("M4 plan(no new)", q_of(s4), s4["result"]["month_plan"]["status"]); approve(web, s4)
    r = boss.get(gurl(cid)); print("M4 preview", r.status_code, str(r.json())[:300])


def test_cap3_and_reserve(web, db, gw, monkeypatch):
    boss, cid = setup(web, db, gw, monkeypatch, 3)
    s1 = rebuild(web)
    print("cap3 plan", q_of(s1))
    written(db, cid, "кухонный уголок")
    s2 = rebuild(web)
    print("cap3 M2 plan", q_of(s2), "reserve", s2["plan"]["reserve"], "swap", s2["plan"]["swap"] if "plan" in s2 else None)


def test_reject_swap_restore(web, db, gw, monkeypatch):
    boss, cid = setup(web, db, gw, monkeypatch, 1)
    written(db, cid, "кухонный уголок")
    s = rebuild(web)
    by = {c["query"]: c["key"] for c in s["result"]["topics"]}
    print("plan", q_of(s))
    v = web.get("/api/strategy").json()
    print("reserve order", [ {c["key"]:c["query"] for c in s["result"]["topics"]}[k] for k in v["strategy"]["plan"]["reserve"]])
    # замена на обновление (диваны)
    out = s["result"]["month_plan"]["topics"][0]
    r = web.post("/api/strategy/topics/swap", json={"key": out, "with_key": by["диваны с доставкой"]}, headers=H)
    print("swap->update", r.status_code, r.text[:100])
    s2 = rebuild(web); print("after swap plan", q_of(s2), [(c["query"], c.get("pinned")) for c in s2["result"]["topics"] if c.get("pinned")])
    approve(web, s2); print("rows after swap approve", rows(db, cid))


def test_old_saved_version_not_recomputed(web, db, gw, monkeypatch):
    import importlib.util, sys
    new_build = svc.st.build
    spec = importlib.util.spec_from_file_location("echo_api.strategy_old", "/tmp/strategy_old_src.py")
    old = importlib.util.module_from_spec(spec); sys.modules[spec.name] = old; spec.loader.exec_module(old)
    boss, cid = setup(web, db, gw, monkeypatch, 1)
    written(db, cid, "кухонный уголок")
    monkeypatch.setattr(svc.st, "build", old.build)
    sv1 = rebuild(web)
    print("OLD build plan", q_of(sv1))
    monkeypatch.setattr(svc.st, "build", new_build)
    v = web.get("/api/strategy").json()
    print("stale after switch", v["stale"], "plan", q_of(v["strategy"]))
    approve(web, v["strategy"])
    print("approved old-built plan rows", rows(db, cid))
    sv2 = rebuild(web)
    print("new build after approve:", sv2["version"], q_of(sv2), "plan_sha equal?", sv2["plan_sha"] == sv1["plan_sha"])


def test_reject_restore_pin_chain(web, db, gw, monkeypatch):
    boss, cid = setup(web, db, gw, monkeypatch, 2)
    written(db, cid, "кухонный уголок")
    s = rebuild(web)
    by = {c["query"]: c["key"] for c in s["result"]["topics"]}
    print("cap2 plan", q_of(s))
    # клиент отклоняет новую тему из плана
    r = web.post("/api/strategy/topics/reject", json={"key": by["кровать с подъемным механизмом"], "reason": "нет"}, headers=H)
    s = rebuild(web); print("after reject plan", q_of(s))
    r = web.post("/api/strategy/topics/restore", json={"key": by["кровать с подъемным механизмом"]}, headers=H)
    s = rebuild(web); print("after restore plan", q_of(s))
    # замена новой на обновление и возврат
    plan = s["result"]["month_plan"]["topics"]
    r = web.post("/api/strategy/topics/swap", json={"key": plan[0], "with_key": by["диваны с доставкой"]}, headers=H)
    s = rebuild(web); print("swap new->update plan", q_of(s))
    r = web.post("/api/strategy/topics/restore", json={"key": plan[0]}, headers=H)
    s = rebuild(web); print("restore replaced plan", q_of(s))
    # закрепленное обновление отклоняют
    r = web.post("/api/strategy/topics/swap", json={"key": plan[0], "with_key": by["диваны с доставкой"]}, headers=H)
    s = rebuild(web)
    r = web.post("/api/strategy/topics/reject", json={"key": by["диваны с доставкой"], "reason": "x"}, headers=H)
    s = rebuild(web); print("pinned update rejected plan", q_of(s))


def test_partial_and_no_pages(web, db, gw, monkeypatch):
    from echo_api import strategy as st
    boss, cid = setup(web, db, gw, monkeypatch, 3)
    s = rebuild(web)
    print("page status", s["result"]["pages"]["status"], [(c["query"], c["decision"]) for c in s["result"]["topics"]])
    orig = svc.st._own_pages
    def wrapped(plan_row, articles, page_index, status="partial"):
        pages, st_, n, why = orig(plan_row, articles, page_index)
        return pages, status, n, "список страниц неполный"
    for status in ("partial", "none"):
        monkeypatch.setattr(svc.st, "_own_pages", lambda a, b, c, status=status: wrapped(a, b, c, status))
        s = rebuild(web)
        print(status, "plan", q_of(s), s["result"]["month_plan"]["status"], [(c["query"], c["decision"]) for c in s["result"]["topics"]][:5])


def test_new_unapproved_keeps_approved_plan(web, db, gw, monkeypatch):
    boss, cid = setup(web, db, gw, monkeypatch, 1)
    s1 = rebuild(web); approve(web, s1)
    written(db, cid, "кухонный уголок")
    s2 = rebuild(web)
    p = svc.approved_plan(db, cid)
    print("approved still v", p["version"], [c["query"] for c in p["topics"]], "new unapproved v", s2["version"], q_of(s2))
    print("rows from approved v1 now:", rows(db, cid))
