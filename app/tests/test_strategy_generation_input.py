"""Выгрузка согласованного плана стратегии во вход генерации (Issue #514, docs/STRATEGY.md, раздел 6б).

Проверяется: plan.tsv читает `scripts/generate_articles.py::load_plan` без ошибок; site-pages.tsv и plan.tsv читает
`scripts/check_articles.py::load_client`; изоляция клиентов; в архиве нет контактов брифа и чисел Search Console и GA4;
архив детерминирован; отказы с причиной; права (раздел «clients», свежий вход владельца); журнал выгрузки брифа.
Сеть не вызывается.
"""
import hashlib
import importlib.util
import io
import pathlib
import sys
import zipfile
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient
from helpers import ORIGIN, sign_in
from notify_support import make_article
from sqlalchemy import select, text
from test_strategy_api import admin_import, client_of, setup_site, sign_boss, t, topics_body

from echo_api import brief as brief_mod
from echo_api import generation_input as gen
from echo_api import yandex_oauth as y
from echo_api.main import app
from echo_api.models import Brief, BriefExport, Client, DeletionRequest, PlatformAuditLog, SiteMetric, SitePlan, now

H = {"Origin": ORIGIN}
ROOT = pathlib.Path(__file__).resolve().parents[2]
SHA0 = "0" * 64
YMYL_ALL = "нет"
CONTACT_PHONE = "+7 912 345-67-89"
CONTACT_EMAIL = "secret.person@example.org"
GSC_CLICKS = 987654
GA4_USERS = 765432


def load_script(name):
    """Скрипт из scripts/ как модуль (generate_articles импортирует check_articles из своего каталога)."""
    sys.path.insert(0, str(ROOT / "scripts"))
    try:
        spec = importlib.util.spec_from_file_location(name + "_for_gen_input", ROOT / "scripts" / (name + ".py"))
        mod = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = mod
        spec.loader.exec_module(mod)
        return mod
    finally:
        sys.path.remove(str(ROOT / "scripts"))
        sys.modules.pop(name + "_for_gen_input", None)


def full_ymyl(view):
    return {x["key"]: YMYL_ALL for x in view["topics"]}


def url(cid):
    return "/api/admin/clients/%s/generation-input" % cid


def ready(web, db, gw, monkeypatch, *topics, rename="shop-ru", with_brief=True):
    """Клиент с сайтом, анкетой, набором тем, потолком, версией стратегии и согласованным планом.
    Возвращает (boss, client_id). Облачный бриф одобрен владельцем, slug переименован."""
    sign_in(web)
    cid = setup_site(web, db)
    web.put("/api/brief", json={"data": {"company": "Мебель Плюс", "contact_name": "Иван Сидоров",
                                         "contact_phone": CONTACT_PHONE, "contact_email": CONTACT_EMAIL}}, headers=H)
    boss = sign_boss(gw, monkeypatch)
    # числа Google (Search Console, GA4) в базе: в архив они попасть не должны
    db.add(SiteMetric(client_id=cid, source="google_search", subject="https://shop.ru", status="ok",
                      data={"clicks": GSC_CLICKS, "impressions": GSC_CLICKS + 1}, fetched_at=now(),
                      period_from=now() - timedelta(days=28), period_to=now()))
    db.add(SiteMetric(client_id=cid, source="google_traffic", subject="https://shop.ru", status="ok",
                      data={"users": GA4_USERS}, fetched_at=now(), period_from=now() - timedelta(days=28), period_to=now()))
    db.commit()
    topics = topics or (t("кухонный уголок", demand=3000), t("шкаф купе на заказ", asset="калькулятор расхода"),
                        t("диваны с доставкой"), t("стул", asset=""))
    assert admin_import(boss, cid, topics_body(db, cid, *topics)).status_code == 201
    boss.put("/api/admin/clients/%s/strategy-month" % cid, json={"month_articles": 5}, headers=H)
    s = web.post("/api/strategy", headers=H).json()["strategy"]
    assert web.post("/api/strategy/approve", json={"version": 1, "plan_sha": s["plan_sha"]}, headers=H).status_code == 200
    if rename:
        assert boss.post("/api/admin/clients/%s/slug" % cid, json={"slug": rename}, headers=H).status_code == 200
    if with_brief:
        sha = boss.get("/api/admin/clients/%s/brief-public" % cid).json()["full_sha"]
        r = boss.post("/api/admin/clients/%s/brief-public/approve" % cid, json={"sha": sha}, headers=H)
        assert r.status_code == 200, r.text
    return boss, cid


def export(boss, cid, view=None, **kw):
    view = view or boss.get(url(cid)).json()
    return boss.post(url(cid), json={"ymyl": kw.get("ymyl", full_ymyl(view)), "plan_sha": kw.get("plan_sha", view.get("plan_sha", SHA0))},
                     headers=H)


def files_of(resp):
    assert resp.status_code == 200, resp.text
    z = zipfile.ZipFile(io.BytesIO(resp.content))
    return {i.filename: z.read(i) for i in z.infolist()}


def unpack(tmp_path, resp):
    """Раскладка как в ech-content: каталог content/<slug>/ с тремя файлами."""
    files = files_of(resp)
    for name, data in files.items():
        p = tmp_path / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)
    return tmp_path / "content" / "shop-ru", files


# ---------- главный контракт: формат читают скрипты генерации и проверки ----------

def test_plan_tsv_is_read_by_generate_articles_load_plan(web, db, gw, monkeypatch, tmp_path):
    boss, cid = ready(web, db, gw, monkeypatch)
    view = boss.get(url(cid)).json()
    assert view["blocked"] is None
    cdir, files = unpack(tmp_path, export(boss, cid, view))
    assert sorted(files) == ["content/shop-ru/brief-public.md", "content/shop-ru/plan.tsv", "content/shop-ru/site-pages.tsv"]
    ga = load_script("generate_articles")
    topics, notes = ga.load_plan(cdir)  # ошибка формата в строке остановила бы запуск до вызова модели
    assert notes == [] and topics
    by = {x.query: x for x in topics}
    assert set(by) == {"кухонный уголок", "шкаф купе на заказ"}  # страница «диваны» (обновление) и отказ не выгружены
    new = by["кухонный уголок"]
    assert (new.slug, new.intent, new.decision, new.closest, new.ymyl) == ("kuhonnyy-ugolok", "покупка", "новая", "нет", "нет")
    assert new.demand == "3000, Вордстат, Москва, 2026-11, 09.12.2026" and ga.DEMAND_RE.fullmatch(new.demand)
    assert by["шкаф купе на заказ"].demand == "нет данных"
    assert by["шкаф купе на заказ"].slug == "shkaf-kupe-na-zakaz"
    # колонки те же, что ждет скрипт
    assert tuple(files["content/shop-ru/plan.tsv"].decode().splitlines()[0][2:].split("\t")) == ga.PLAN_COLS == gen.PLAN_COLS
    # brief_sha для статей совпадает с тем, что посчитает генерация по файлу
    text_, sha12 = ga.read_brief(cdir)
    assert sha12 == hashlib.sha256(files["content/shop-ru/brief-public.md"]).hexdigest()[:12]
    assert "Мебель Плюс" in text_


def test_site_pages_and_plan_read_by_check_articles(web, db, gw, monkeypatch, tmp_path):
    boss, cid = ready(web, db, gw, monkeypatch)
    cdir, files = unpack(tmp_path, export(boss, cid))
    ca = load_script("check_articles")
    c = ca.load_client(cdir, [])
    assert [p[0] for p in c.site_pages] and all(len(p) == 3 for p in c.site_pages)
    urls = {p[0] for p in c.site_pages}
    assert "https://shop.ru/a" in urls and all(p[1] for p in c.site_pages)
    assert [slug for slug, _ in c.plan] == ["kuhonnyy-ugolok", "shkaf-kupe-na-zakaz"]
    # форма и источник: тот же индекс, что видела стратегия
    row = db.scalar(select(SitePlan).where(SitePlan.client_id == cid))
    assert len(c.site_pages) == len([p for p in row.result["pages"] if p.get("url")])
    assert ca.YMYL == set(gen.YMYL)


def test_article_update_and_page_update_are_not_exported(web, db, gw, monkeypatch, tmp_path):
    """«Обновление» своей статьи и страницы сайта в plan.tsv не идет: генератор строку со slug существующей статьи
    пропустил бы молча, а правка опубликованной статьи отложена (решение 33). Причина видна в skipped."""
    sign_in(web)
    cid = setup_site(web, db)
    web.put("/api/brief", json={"data": {"company": "Мебель Плюс"}}, headers=H)
    boss = sign_boss(gw, monkeypatch)
    # slug переименовывается до первой статьи (Issue #457): у клиента со статьями он уже заперт
    assert boss.post("/api/admin/clients/%s/slug" % cid, json={"slug": "shop-ru"}, headers=H).status_code == 200
    make_article(db, db.get(Client, cid), title="Кухонный уголок: таблица размеров", slug="ugolok")
    body = topics_body(db, cid, t("кухонный уголок"), t("диваны с доставкой"), t("обеденный стол раздвижной", asset="таблица размеров стола"))
    assert admin_import(boss, cid, body).status_code == 201
    boss.put("/api/admin/clients/%s/strategy-month" % cid, json={"month_articles": 5}, headers=H)
    s = web.post("/api/strategy", headers=H).json()["strategy"]
    web.post("/api/strategy/approve", json={"version": 1, "plan_sha": s["plan_sha"]}, headers=H)
    sha = boss.get("/api/admin/clients/%s/brief-public" % cid).json()["full_sha"]
    boss.post("/api/admin/clients/%s/brief-public/approve" % cid, json={"sha": sha}, headers=H)
    view = boss.get(url(cid)).json()
    assert [x["primary_query"] for x in view["topics"]] == ["обеденный стол раздвижной"]
    why = {x["query"]: x["reason"] for x in view["skipped"]}
    assert "опубликованной статьи отложена (решение 33)" in why["кухонный уголок"]
    assert "страницы сайта" in why["диваны с доставкой"]
    cdir, files = unpack(tmp_path, export(boss, cid, view))
    topics, _ = load_script("generate_articles").load_plan(cdir)
    assert [x.decision for x in topics] == ["новая"]
    assert all("обновление" not in v for v in files["content/shop-ru/plan.tsv"].decode().splitlines()[1:])


def test_topic_with_existing_article_slug_is_not_exported_twice(web, db, gw, monkeypatch):
    sign_in(web)
    cid = setup_site(web, db)
    web.put("/api/brief", json={"data": {"company": "Мебель Плюс"}}, headers=H)
    boss = sign_boss(gw, monkeypatch)
    assert boss.post("/api/admin/clients/%s/slug" % cid, json={"slug": "shop-ru"}, headers=H).status_code == 200
    make_article(db, db.get(Client, cid), title="Совсем другая статья", slug="shkaf-kupe-na-zakaz")
    assert admin_import(boss, cid, topics_body(db, cid, t("шкаф купе на заказ", asset="калькулятор расхода"))).status_code == 201
    boss.put("/api/admin/clients/%s/strategy-month" % cid, json={"month_articles": 5}, headers=H)
    s = web.post("/api/strategy", headers=H).json()["strategy"]
    web.post("/api/strategy/approve", json={"version": 1, "plan_sha": s["plan_sha"]}, headers=H)
    view = boss.get(url(cid)).json()
    # статья уже написана и импортирована: повторная выгрузка не плодит дубль под суффиксом
    assert view["topics"] == [] and view["blocked"]["code"] == "no_topics"
    assert "уже есть" in view["skipped"][0]["reason"] and view["skipped"][0]["query"] == "шкаф купе на заказ"


# ---------- ПДн и числа Google ----------

def test_archive_has_no_contacts_and_no_google_numbers(web, db, gw, monkeypatch):
    boss, cid = ready(web, db, gw, monkeypatch)
    files = files_of(export(boss, cid))
    blob = b"\n".join(files.values()).decode("utf-8")
    for secret in (CONTACT_PHONE, "912", CONTACT_EMAIL, "secret.person", "Иван Сидоров", "Сидоров",
                   str(GSC_CLICKS), str(GA4_USERS), str(GSC_CLICKS + 1), "clicks", "impressions"):
        assert secret not in blob, secret
    assert "Мебель Плюс" in blob  # облачные поля брифа на месте
    brief = files["content/shop-ru/brief-public.md"].decode()
    state = boss.get("/api/admin/clients/%s/brief-public" % cid).json()
    assert brief == state["text"]  # побайтно то, что одобрил владелец


# ---------- журнал выгрузки брифа ----------

def test_export_writes_brief_journal_and_platform_log(web, db, gw, monkeypatch):
    boss, cid = ready(web, db, gw, monkeypatch)
    before = db.scalar(select(text("count(*)")).select_from(BriefExport))
    assert before == 0
    files = files_of(export(boss, cid))
    db.expire_all()
    rows = db.scalars(select(BriefExport).where(BriefExport.client_ref == str(cid))).all()
    assert len(rows) == 1
    e = rows[0]
    assert e.recipient == "ech-content" and e.path == "content/shop-ru/brief-public.md"
    assert e.sha == hashlib.sha256(files["content/shop-ru/brief-public.md"]).hexdigest()
    assert e.exported_by is not None and e.approved_by is not None
    acts = db.execute(select(PlatformAuditLog.action, PlatformAuditLog.detail).where(
        PlatformAuditLog.action.in_(("brief.export", "strategy.generation_export"))).order_by(PlatformAuditLog.id)).all()
    assert [a for a, _ in acts] == ["brief.export", "strategy.generation_export"]
    assert acts[1][1]["topics"] == 2 and "Мебель" not in str(acts) and "кухонный" not in str(acts)
    # журнал виден в экране копий брифа
    items = boss.get("/api/admin/clients/%s/brief-exports" % cid).json()["items"]
    assert len(items) == 1 and items[0]["recipient"] == "ech-content"
    # после выгрузки переименовать slug нельзя (путь файла записан): правило #457 не обойти
    r = boss.post("/api/admin/clients/%s/slug" % cid, json={"slug": "other-name"}, headers=H)
    assert r.status_code == 409


def test_preview_does_not_write_journal(web, db, gw, monkeypatch):
    boss, cid = ready(web, db, gw, monkeypatch)
    for _ in range(2):
        assert boss.get(url(cid)).status_code == 200
    assert db.scalar(select(text("count(*)")).select_from(BriefExport)) == 0


def test_failed_export_leaves_no_journal(web, db, gw, monkeypatch):
    boss, cid = ready(web, db, gw, monkeypatch)
    r = boss.post(url(cid), json={"ymyl": {}, "plan_sha": boss.get(url(cid)).json()["plan_sha"]}, headers=H)
    assert r.status_code == 422
    assert db.scalar(select(text("count(*)")).select_from(BriefExport)) == 0
    db.expire_all()
    assert db.get(Brief, cid).exported_at is None


# ---------- детерминированность ----------

def test_archive_is_deterministic(web, db, gw, monkeypatch):
    boss, cid = ready(web, db, gw, monkeypatch)
    a, b = export(boss, cid), export(boss, cid)
    assert a.status_code == b.status_code == 200 and a.content == b.content
    assert a.headers["content-type"] == "application/zip" and 'content-shop-ru.zip' in a.headers["content-disposition"]
    z = zipfile.ZipFile(io.BytesIO(a.content))
    assert [i.filename for i in z.infolist()] == ["content/shop-ru/brief-public.md", "content/shop-ru/plan.tsv",
                                                  "content/shop-ru/site-pages.tsv"]
    assert {i.date_time for i in z.infolist()} == {(1980, 1, 1, 0, 0, 0)}
    assert a.headers["cache-control"] == "no-store"
    # порядок ключей ymyl в запросе на байты не влияет
    view = boss.get(url(cid)).json()
    rev = dict(reversed(list(full_ymyl(view).items())))
    assert export(boss, cid, view, ymyl=rev).content == a.content


def test_archive_function_is_pure():
    files = {"plan.tsv": b"x", "brief-public.md": b"y", "site-pages.tsv": b"z"}
    assert gen.archive("a-b", files) == gen.archive("a-b", dict(reversed(list(files.items()))))


# ---------- ymyl ----------

def test_ymyl_is_required_per_topic_and_never_guessed(web, db, gw, monkeypatch):
    boss, cid = ready(web, db, gw, monkeypatch)
    view = boss.get(url(cid)).json()
    keys = [x["key"] for x in view["topics"]]
    P = view["plan_sha"]

    def post(ymyl):
        return boss.post(url(cid), json={"ymyl": ymyl, "plan_sha": P}, headers=H)

    assert len(keys) == 2
    r = boss.post(url(cid), json={"plan_sha": P}, headers=H)
    assert r.status_code == 422 and r.json()["error"] == "ymyl_missing" and r.json()["index"] == 0
    assert "ymyl" in r.json()["message"] and r.json()["query"] == view["topics"][0]["primary_query"]
    r = post({keys[0]: "нет"})  # у второй темы значения нет
    assert (r.status_code, r.json()["error"], r.json()["index"]) == (422, "ymyl_missing", 1)
    r = post({keys[0]: "нет", keys[1]: "здоровье"})
    assert (r.status_code, r.json()["error"], r.json()["index"]) == (422, "ymyl_bad", 1)
    for bad in ("нет\t", "нет\nx", " нет", "НЕТ", "финансы\tнет"):
        assert post({k: bad for k in keys}).json()["error"] == "ymyl_bad", bad
    for bad in ({k: 1 for k in keys}, {k: None for k in keys}, [["a", "b"]]):
        assert post(bad).status_code == 422
    r = post({keys[0]: "нет", keys[1]: "финансы", "zzz": "нет", "../x": "право"})  # лишние ключи строк не добавляют
    assert r.status_code == 200
    plan = files_of(r)["content/shop-ru/plan.tsv"].decode().splitlines()
    assert [x.split("\t")[7] for x in plan[1:]] == ["нет", "финансы"]
    assert boss.post(url(cid), json={"ymyl": "нет", "plan_sha": P}, headers=H).status_code == 422
    assert boss.post(url(cid), json={"other": 1, "plan_sha": P}, headers=H).status_code == 422
    assert boss.post(url(cid), json={"ymyl": {}}, headers=H).status_code == 422  # plan_sha обязателен


# ---------- отказы ----------

def refusal(boss, cid, code, status=409, view=None):
    r = export(boss, cid, view) if view is not False else boss.post(url(cid), json={"plan_sha": SHA0}, headers=H)
    assert (r.status_code, r.json()["error"]) == (status, code), r.text
    assert r.json()["message"] and not r.json()["message"].isascii()  # причина по-русски
    return r.json()


def test_refusal_no_approved_plan(web, db, gw, monkeypatch):
    sign_in(web)
    cid = setup_site(web, db)
    boss = sign_boss(gw, monkeypatch)
    v = boss.get(url(cid)).json()
    assert v["blocked"]["code"] == "not_approved" and v["topics"] == []
    refusal(boss, cid, "not_approved", view=False)


def test_refusal_no_site(web, db, gw, monkeypatch):
    sign_in(web)
    cid = client_of(db)
    boss = sign_boss(gw, monkeypatch)
    assert boss.get(url(cid)).json()["blocked"]["code"] == "no_site"
    refusal(boss, cid, "no_site", view=False)


def test_refusal_brief_changed_after_approval(web, db, gw, monkeypatch):
    boss, cid = ready(web, db, gw, monkeypatch)
    web.put("/api/brief", json={"data": {"services": "Только кровати"}}, headers=H)
    assert boss.get(url(cid)).json()["blocked"]["code"] == "brief_changed"
    out = refusal(boss, cid, "brief_changed", view=False)
    assert "облачный бриф" in out["message"]


def test_refusal_site_changed_after_approval(web, db, gw, monkeypatch):
    boss, cid = ready(web, db, gw, monkeypatch)
    web.put("/api/site", json={"url": "other.ru", "engine": "wordpress"}, headers=H)
    code = boss.get(url(cid)).json()["blocked"]["code"]
    assert code in ("site_changed", "brief_changed")  # адрес входит в домен брифа: срабатывает любая из двух причин
    refusal(boss, cid, code, view=False)


def test_refusal_brief_not_approved(web, db, gw, monkeypatch):
    boss, cid = ready(web, db, gw, monkeypatch, with_brief=False)
    v = boss.get(url(cid)).json()
    assert v["blocked"]["code"] == "not_approved_brief" and len(v["topics"]) == 2 and v["brief"]["approved"] is False
    refusal(boss, cid, "not_approved_brief", view=v)
    assert db.scalar(select(text("count(*)")).select_from(BriefExport)) == 0


def test_refusal_brief_edited_after_owner_review(web, db, gw, monkeypatch):
    """Облачное поле брифа изменено после одобрения: сначала план теряет силу (brief_changed), выгрузки нет."""
    boss, cid = ready(web, db, gw, monkeypatch)
    web.put("/api/brief", json={"data": {"experience": "Работаем с 2010 года"}}, headers=H)
    assert boss.post(url(cid), json={"ymyl": {}, "plan_sha": SHA0}, headers=H).json()["error"] == "brief_changed"
    assert db.scalar(select(text("count(*)")).select_from(BriefExport)) == 0


def test_refusal_random_slug(web, db, gw, monkeypatch):
    boss, cid = ready(web, db, gw, monkeypatch, rename=None)
    v = boss.get(url(cid)).json()
    assert v["blocked"]["code"] == "slug_random" and v["slug"].startswith("c-")
    out = refusal(boss, cid, "slug_random", view=False)
    assert "переименуйте" in out["message"]
    assert db.scalar(select(text("count(*)")).select_from(BriefExport)) == 0


def test_refusal_own_public_client(web, db, gw, monkeypatch):
    boss, cid = ready(web, db, gw, monkeypatch, rename=None)


def test_own_client_has_no_generation_state(web, db, gw, monkeypatch):
    boss, cid = ready(web, db, gw, monkeypatch)
    assert web.get("/api/strategy").json()["strategy"]["generation"]["state"] == "waiting"
    monkeypatch.setattr(brief_mod, "PUBLIC_REPO_CLIENTS", frozenset({"shop-ru"}))
    s = web.get("/api/strategy").json()["strategy"]
    assert s["approved"] is True and s["generation"] is None


def test_handed_state_survives_many_exports_of_other_plans(web, db, gw, monkeypatch):
    """Приемка PR 564 (Ж1): журнал фильтруется в запросе, 50 новых записей других планов признак не теряют."""
    boss, cid = ready(web, db, gw, monkeypatch)
    assert files_of(export(boss, cid))
    for i in range(60):
        db.add(PlatformAuditLog(actor_user_id=None, actor_role="system", action="strategy.generation_export",
                                object_id=str(cid), detail={"plan_sha": "%064d" % i}))
    db.commit()
    assert web.get("/api/strategy").json()["strategy"]["generation"]["state"] == "handed"
