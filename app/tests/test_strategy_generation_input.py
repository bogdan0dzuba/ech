"""Выгрузка согласованного плана стратегии во вход генерации (Issue #514, docs/STRATEGY.md, раздел 6б).

Проверяется: plan.tsv читает `scripts/generate_articles.py::load_plan` без ошибок; site-pages.tsv и plan.tsv читает
`scripts/check_articles.py::load_client`; изоляция клиентов; в архиве нет контактов брифа и чисел Search Console и GA4;
архив детерминирован; отказы с причиной; права (раздел «clients», выгружает владелец); журнал выгрузки брифа.
Сеть не вызывается.
"""
import hashlib
import importlib.util
import io
import pathlib
import sys
import uuid
import zipfile
from datetime import timedelta
from types import SimpleNamespace
from urllib.parse import quote

import pytest
from fastapi.testclient import TestClient
from helpers import ORIGIN, sign_in, stable_text
from notify_support import make_article
from sqlalchemy import select, text
from test_strategy_api import admin_import, client_of, setup_site, sign_boss, t, topics_body

from echo_api import brief as brief_mod
from echo_api import client_slug, strategy_next
from echo_api import generation_input as gen
from echo_api import strategy as st
from echo_api import strategy_service as svc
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
    boss.put("/api/admin/clients/%s/strategy-month" % cid, json={"month_articles": 5, "reason": "по договору"}, headers=H)
    s = web.post("/api/strategy", headers=H).json()["strategy"]
    assert web.post("/api/strategy/approve", json={"version": 1, "plan_sha": s["plan_sha"]}, headers=H).status_code == 200
    if rename == "random":
        force_random(db, cid, monkeypatch)
    elif rename:
        assert boss.post("/api/admin/clients/%s/slug" % cid, json={"slug": rename}, headers=H).status_code == 200
    if with_brief:
        sha = boss.get("/api/admin/clients/%s/brief-public" % cid).json()["full_sha"]
        r = boss.post("/api/admin/clients/%s/brief-public/approve" % cid, json={"sha": sha}, headers=H)
        assert r.status_code == 200, r.text
    return boss, cid



def force_random(db, cid, monkeypatch):
    """Случайный slug, который выгрузка не может заменить сама (из адреса не выходит имени, решение 825)."""
    monkeypatch.setattr(client_slug, "base_from_url", lambda url: None)
    db.execute(text("UPDATE client SET slug = 'c-0000abcd' WHERE id = :i"), {"i": cid})
    db.commit()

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


def test_segment_reaches_the_writer_task(web, db, gw, monkeypatch, tmp_path):
    """Отрасль темы доходит до задания автору; остальные строки плана прежние, проверка статей читает ymyl на месте."""
    boss, cid = ready(web, db, gw, monkeypatch,
                      t("кухонный уголок для гостиницы", asset="таблица размеров уголка", intent="покупка", segment="гостиницы"),
                      t("обеденный стол раздвижной", asset="таблица размеров стола"))
    cdir, files = unpack(tmp_path, export(boss, cid))
    ga = load_script("generate_articles")
    topics, notes = ga.load_plan(cdir)
    assert notes == [] and {x.query: (x.segment, x.ymyl, x.date) for x in topics} == {
        "кухонный уголок для гостиницы": ("гостиницы", "нет", None), "обеденный стол раздвижной": ("", "нет", None)}
    lines = files["content/shop-ru/plan.tsv"].decode().splitlines()
    assert sorted(len(x.split("\t")) for x in lines if not x.startswith("#")) == [8, 10]
    asked = {x.query: ga.writer_messages("бриф", x, 40, 60, 160)[1]["content"] for x in topics}
    assert "для одной отрасли" in asked["кухонный уголок для гостиницы"] and "гостиницы. Читатель" in asked["кухонный уголок для гостиницы"]
    assert "отрасл" not in asked["обеденный стол раздвижной"]


def test_service_reaches_the_writer_task(web, db, gw, monkeypatch, tmp_path):
    """Страница услуги доходит до автора своим заданием, а не заданием статьи или отрасли."""
    boss, cid = ready(web, db, gw, monkeypatch,
                      t("кухонный уголок на заказ", asset="цены и сроки из брифа", intent="покупка", service="Кухонные уголки"),
                      t("обеденный стол раздвижной", asset="таблица размеров стола"))
    cdir, files = unpack(tmp_path, export(boss, cid))
    ga = load_script("generate_articles")
    topics, notes = ga.load_plan(cdir)
    assert notes == [] and {x.query: (x.service, x.segment, x.date) for x in topics} == {
        "кухонный уголок на заказ": ("Кухонные уголки", "", None), "обеденный стол раздвижной": ("", "", None)}
    lines = files["content/shop-ru/plan.tsv"].decode().splitlines()
    assert sorted(len(x.split("\t")) for x in lines if not x.startswith("#")) == [8, 11]
    asked = {x.query: ga.writer_messages("бриф", x, 40, 60, 160)[1]["content"] for x in topics}
    page, article = asked["кухонный уголок на заказ"], asked["обеденный стол раздвижной"]
    assert "Кухонные уголки. Читатель уже решил" in page and page.endswith("Напиши страницу.") and "отрасл" not in page
    assert "страница услуги" not in article and article.endswith("Напиши статью.")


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
    boss.put("/api/admin/clients/%s/strategy-month" % cid, json={"month_articles": 5, "reason": "по договору"}, headers=H)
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
    boss.put("/api/admin/clients/%s/strategy-month" % cid, json={"month_articles": 5, "reason": "по договору"}, headers=H)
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
    blob = stable_text(b"\n".join(files.values()).decode("utf-8"))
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
    view = boss.get(url(cid)).json()
    r = boss.post(url(cid), json={"ymyl": {view["topics"][0]["key"]: "здоровье"}, "plan_sha": view["plan_sha"]}, headers=H)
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

def test_ymyl_defaults_per_topic_and_validates_explicit_values(web, db, gw, monkeypatch):
    boss, cid = ready(web, db, gw, monkeypatch)
    view = boss.get(url(cid)).json()
    keys = [x["key"] for x in view["topics"]]
    P = view["plan_sha"]

    def post(ymyl):
        return boss.post(url(cid), json={"ymyl": ymyl, "plan_sha": P}, headers=H)

    def values(response):
        plan = files_of(response)["content/shop-ru/plan.tsv"].decode().splitlines()
        return [x.split("\t")[7] for x in plan[1:]]

    assert len(keys) == 2
    assert values(boss.post(url(cid), json={"plan_sha": P}, headers=H)) == ["нет", "нет"]
    assert values(post({})) == ["нет", "нет"]
    assert values(post({keys[0]: "финансы"})) == ["финансы", "нет"]
    r = post({keys[0]: "нет", keys[1]: "здоровье"})
    assert (r.status_code, r.json()["error"], r.json()["index"]) == (422, "ymyl_bad", 1)
    for bad in ("нет\t", "нет\nх", " нет", "НЕТ", "финансы\tнет"):
        assert post({k: bad for k in keys}).json()["error"] == "ymyl_bad", bad
    for bad in ({k: 1 for k in keys}, [["a", "b"]]):
        assert post(bad).status_code == 422
    assert values(post({keys[0]: "нет", keys[1]: "финансы", "zzz": "нет", "../x": "право"})) == ["нет", "финансы"]
    assert boss.post(url(cid), json={"ymyl": "нет", "plan_sha": P}, headers=H).status_code == 422
    assert boss.post(url(cid), json={"other": 1, "plan_sha": P}, headers=H).status_code == 422
    assert boss.post(url(cid), json={"ymyl": {}}, headers=H).status_code == 422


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
    boss, cid = ready(web, db, gw, monkeypatch, rename="random")
    v = boss.get(url(cid)).json()
    assert v["blocked"]["code"] == "slug_random" and v["slug"].startswith("c-")
    out = refusal(boss, cid, "slug_random", view=False)
    assert "переименуйте" in out["message"]
    assert db.scalar(select(text("count(*)")).select_from(BriefExport)) == 0


def test_refusal_own_public_client(web, db, gw, monkeypatch):
    boss, cid = ready(web, db, gw, monkeypatch, rename=None)
    monkeypatch.setattr(brief_mod, "PUBLIC_REPO_CLIENTS", frozenset({"echo-ai", "c-" + "0" * 8}))
    monkeypatch.setattr(client_slug, "PUBLIC_REPO_CLIENTS", frozenset({"echo-ai", "c-" + "0" * 8}))
    db.execute(text("UPDATE client SET slug = 'c-00000000' WHERE id = :i"), {"i": cid})
    db.commit()
    assert boss.get(url(cid)).json()["blocked"]["code"] == "public_client"
    refusal(boss, cid, "public_client", view=False)


def test_refusal_no_topics_when_everything_is_page_update(web, db, gw, monkeypatch):
    boss, cid = ready(web, db, gw, monkeypatch, t("диваны с доставкой"))
    v = boss.get(url(cid)).json()
    assert v["blocked"]["code"] == "no_topics" and [x["query"] for x in v["skipped"]] == ["диваны с доставкой"]
    out = refusal(boss, cid, "no_topics", view=False)
    assert out["skipped"][0]["query"] == "диваны с доставкой"


def test_short_asset_topic_is_skipped_not_exported(web, db, gw, monkeypatch, tmp_path):
    """Актив короче 10 знаков генерация отвергает целым запуском: тема не выгружается, причина видна."""
    boss, cid = ready(web, db, gw, monkeypatch, t("кухонный уголок", asset="таблица"), t("шкаф купе на заказ", asset="калькулятор расхода"))
    v = boss.get(url(cid)).json()
    assert [x["primary_query"] for x in v["topics"]] == ["шкаф купе на заказ"]
    assert "актив" in v["skipped"][0]["reason"]
    cdir, _ = unpack(tmp_path, export(boss, cid, v))
    assert load_script("generate_articles").load_plan(cdir)[1] == []


def test_forbidden_characters_never_reach_plan(web, db, gw, monkeypatch, tmp_path):
    """Кавычка и угловые скобки в тексте темы остановили бы весь запуск генерации: в строке их нет."""
    boss, cid = ready(web, db, gw, monkeypatch,
                      t('кухня "эконом" <новая>', asset='таблица <размеров> "Эконом" и "Комфорт"', demand=10))
    v = boss.get(url(cid)).json()
    cdir, _ = unpack(tmp_path, export(boss, cid, v))
    topics, notes = load_script("generate_articles").load_plan(cdir)
    assert len(topics) == 1 and notes == [] and '"' not in topics[0].asset


# ---------- права и изоляция ----------

def test_rights_and_foreign_client(web, db, gw, monkeypatch):
    boss, cid = ready(web, db, gw, monkeypatch)
    # клиент (не админ)
    assert web.get(url(cid)).status_code in (401, 403)
    assert web.post(url(cid), json={"ymyl": {}, "plan_sha": SHA0}, headers=H).status_code in (401, 403)
    # админ без раздела «clients»: 403 и на просмотр, и на выгрузку
    gw.info = y.YandexUser("5005", "olga", "Ольга")
    staff = TestClient(app, follow_redirects=False)
    sign_in(staff, "code-4")
    db.execute(text("UPDATE app_user SET platform_role = 'admin' WHERE yandex_uid = '5005'"))
    db.commit()
    for r in (staff.get(url(cid)), staff.post(url(cid), json={"ymyl": {}, "plan_sha": SHA0}, headers=H)):
        assert r.status_code == 403, r.text
    # админ с разделом «clients», но не владелец: смотреть можно, выгружать (бриф за пределы России) нет
    db.execute(text("INSERT INTO admin_access (user_id, section, granted_at) SELECT id, 'clients', now() FROM app_user "
                    "WHERE yandex_uid = '5005'"))
    db.commit()
    assert staff.get(url(cid)).status_code == 200
    r = staff.post(url(cid), json={"ymyl": {}, "plan_sha": SHA0}, headers=H)
    assert (r.status_code, r.json()) == (403, {"error": "super_admin_only"})
    assert db.scalar(select(text("count(*)")).select_from(BriefExport)) == 0
    # несуществующий и чужой клиент
    assert boss.get(url("not-a-uuid")).status_code == 404
    assert boss.get(url("00000000-0000-0000-0000-000000000001")).json() == {"error": "not_found"}
    assert boss.post(url("00000000-0000-0000-0000-000000000001"), json={"ymyl": {}, "plan_sha": SHA0}, headers=H).status_code == 404


def test_isolation_between_clients(web, db, gw, monkeypatch):
    """Выгрузка клиента A содержит только его темы, страницы и бриф; клиент B со своим планом не примешивается."""
    boss, cid = ready(web, db, gw, monkeypatch)
    gw.info = y.YandexUser("3003", "petr", "Петр")
    petr = TestClient(app, follow_redirects=False)
    sign_in(petr, "code-3")
    petr.put("/api/site", json={"url": "petr.ru", "engine": "wordpress"}, headers=H)
    petr.put("/api/brief", json={"data": {"company": "Чужая Компания", "services": "Чужие услуги", "regions": "Омск"}},
             headers=H)
    pid = client_of(db, "petr")
    plan_row = db.scalar(select(SitePlan).where(SitePlan.client_id == cid))
    db.add(SitePlan(client_id=pid, host="petr.ru", site_url="https://petr.ru", started_at=now(), finished_at=now(),
                    running=False, result={**plan_row.result, "pages": [{"url": "https://petr.ru/x", "title": "Чужая страница",
                                                                         "h1": "Чужая"}]}))
    db.commit()
    blob = b"\n".join(files_of(export(boss, cid)).values()).decode()
    assert "Чужая" not in blob and "petr.ru" not in blob and "Омск" not in blob
    # у Петра плана нет: его выгрузка не получает чужих тем
    v = boss.get(url(pid)).json()
    assert v["topics"] == [] and v["blocked"]["code"] in ("no_site", "not_approved")
    assert "кухонный" not in str(v)


# ---------- функции без базы ----------

def test_translit_and_fields():
    assert gen.translit("Кухонный уголок: таблица размеров") == "kuhonnyy-ugolok-tablitsa-razmerov"
    assert gen.translit("Щётка ёлки, 2 шт.") == "schetka-elki-2-sht"
    assert gen.translit("!!!") == ""
    assert gen.translit("київ доставка") == ""  # украинские буквы: slug не собирается из обрывков
    assert gen.translit("iPhone 15 чехол") == "iphone-15-chehol"
    word = "а" * 59 + " " + "б" * 10  # граница слова ровно на 60-м знаке: слово не теряется
    assert gen.translit(word) == "a" * 59
    long = gen.translit("очень длинный запрос " * 10)
    assert len(long) <= 60 and not long.endswith("-") and gen.SLUG_RE.fullmatch(long)
    assert gen.field('а\tб"в<г>\n') == "а б в г"
    assert gen.demand_text(None) == "нет данных"
    d = {"count": 1200, "month": "2026-11", "region": "Москва, МО", "checked_at": "2026-12-09"}
    assert gen.demand_text(d) == "1200, Вордстат, Москва; МО, 2026-11, 09.12.2026"
    assert gen.demand_text({**d, "region": None}) == "1200, Вордстат, все регионы, 2026-11, 09.12.2026"
    ga = load_script("generate_articles")
    assert ga.DEMAND_RE.fullmatch(gen.demand_text(d)) and ga.DEMAND_RE.fullmatch(gen.demand_text({**d, "region": ""}))


def test_plan_slug_clash_inside_plan_gets_suffix():
    class Db:  # у клиента статей нет
        def execute(self, *_):
            return []

        def get(self, *_):  # и анкеты нет
            return None

    cards = [{"key": "k%d" % i, "query": q, "intent": "покупка", "asset": "таблица размеров", "decision": "new",
              "nearest": None, "demand": None} for i, q in enumerate(("шкаф купе", "Шкаф-купе!"))]
    rows, skipped = gen.rows_of(Db(), "cid", cards)
    assert [r["slug"] for r in rows] == ["shkaf-kupe", "shkaf-kupe-2"] and skipped == []
    cards[0]["decision"] = "check"
    rows, skipped = gen.rows_of(Db(), "cid", cards[:1])
    assert rows == [] and skipped[0]["reason"].startswith("Нужна проверка")


def test_script_constants_match():
    ga = load_script("generate_articles")
    assert ga.PLAN_COLS == gen.PLAN_COLS and ga.SLUG_RE.pattern.strip("^$") == gen.SLUG_RE.pattern
    assert ga.MAX_SLUG == gen.MAX_SLUG
    assert gen.ASSET_MIN == 10 and any("len(t.asset) < 10" in line for line in
                                       (ROOT / "scripts" / "generate_articles.py").read_text(encoding="utf-8").splitlines())


@pytest.mark.parametrize("code", sorted(gen.MESSAGES))
def test_every_message_is_russian_without_yo(code):
    msg = gen.MESSAGES[code]
    assert msg and not msg.isascii() and "ё" not in msg.lower()


# ---------- замечания приемок PR 521 (круг 1) ----------

def journal(db):
    db.expire_all()
    return db.scalar(select(text("count(*)")).select_from(BriefExport))


def plan_lines(resp):
    return files_of(resp)["content/shop-ru/plan.tsv"].decode().splitlines()


class FakeDb:
    def __init__(self, taken=()):
        self.taken = taken

    def execute(self, *_):
        return [(s,) for s in self.taken]

    def get(self, *_):  # анкеты нет
        return None


def card(i, q, decision="new", nearest=None, asset="таблица размеров", demand=None):
    return {"key": "k%d" % i, "query": q, "intent": "покупка", "asset": asset, "decision": decision,
            "nearest": nearest, "demand": demand}


def test_pii_in_topic_query_or_asset_is_not_exported(web, db, gw, monkeypatch):
    """Приемка «сломай» Б1: запрос и актив темы вводит человек; телефон, почта и ФИО не уходят в plan.tsv за пределы России."""
    boss, cid = ready(web, db, gw, monkeypatch,
                      t("кухонный уголок", asset="таблица размеров, менеджер Иван Сидоров +7 912 345-67-89"),
                      t("шкаф купе secret.person@example.org", asset="калькулятор расхода"),
                      t("обеденный стол раздвижной", asset="таблица размеров стола"))
    v = boss.get(url(cid)).json()
    assert [x["primary_query"] for x in v["topics"]] == ["обеденный стол раздвижной"]
    assert len(v["skipped"]) == 2 and all("ПДн" in x["reason"] for x in v["skipped"])
    blob = "\n".join(plan_lines(export(boss, cid, v)))
    for leaked in ("912", "secret.person", "Сидоров"):
        assert leaked not in blob
    dirty = {**card(0, "кухни для гостиницы"), "segment": "гостиницы ivan@example.org"}
    assert gen.rows_of(FakeDb(), "cid", [dirty])[0] == []
    for service, kind in (("Кухни ivan@example.org", "email"), ("Кухни Иван Сидоров", "имя человека")):
        rows, skipped = gen.rows_of(FakeDb(), "cid", [{**card(0, "кухни на заказ"), "service": service}])
        assert rows == [] and kind in skipped[0]["reason"]
    # такая тема не занимает и места в плане: иначе цикл ждал бы статьи, которой не будет
    topics = SimpleNamespace(topics=[{"query": "кухни на заказ", "asset": "цены и сроки", "intent": "покупка", "service": "Кухни ivan@example.org"},
                                     {"query": "шкафы", "asset": "цены и сроки"}])
    assert strategy_next.writable(FakeDb(), "cid", topics) == {st.topic_key("шкафы")}
    # «ё» в карточке остановила бы статью на проверке, а карточку автор не правит
    row = gen.rows_of(FakeDb(), "cid", [{**card(0, "кухни на заказ"), "service": "Расчёт \"кухни\"\tЁлка"}])[0][0]
    assert row["service"] == "Расчет кухни Елка"
    # обычные запросы с именем, цифрами и маркой находок не дают
    rows, skipped = gen.rows_of(FakeDb(), "cid", [card(0, "iPhone 15 чехол"), card(1, "ГОСТ 12345-67 сталь"),
                                                  card(2, "Петр Первый биография")])
    assert len(rows) == 3 and skipped == []
    # имя с фамилией строчными, как в запросе поиска
    rows, skipped = gen.rows_of(FakeDb(), "cid", [card(0, "стоматолог анна смирнова отзывы")])
    assert rows == [] and "имя человека" in skipped[0]["reason"]


@pytest.mark.parametrize("path,left", [
    ("врачи/анна-петрова", False), (quote("врачи/смирнов-иван"), False), ("contact/+7-903-123-45-67", False),
    ("a/ivan@example.org", False), ("uslugi/implanty", True), ("product/1234567890", True)])
def test_address_with_a_person_is_not_the_closest_page(path, left):
    """Тема, которую человек сделал «новой» при похожей странице: адрес этой страницы уходит автору в plan.tsv."""
    page = "https://klinika.example/" + path
    near = {"url": page, "slug": None, "title": "Врач", "kind": "page"}
    [row] = gen.rows_of(FakeDb(), "cid", [card(1, "имплантация зубов", nearest=near)])[0]
    assert row["closest"] == (page if left else "нет")
    [row] = gen.rows_of(FakeDb(), "cid", [card(1, "имплантация зубов", nearest={**near, "slug": "vrach"})])[0]
    assert row["closest"] == (page if left else "vrach")
    # slug бывает последней частью того же адреса
    [row] = gen.rows_of(FakeDb(), "cid", [card(1, "имплантация зубов", nearest={**near, "slug": path})])[0]
    assert row["closest"] == (page if left else "нет")
    [row] = gen.rows_of(FakeDb(), "cid", [card(1, "имплантация зубов", nearest={**near, "url": None, "slug": path})])[0]
    assert row["closest"] == (path if left else "нет")


def test_client_name_in_the_address_keeps_the_closest_page():
    """Имя-марка из названия компании публичное: такая страница остается ближайшей."""
    class WithBrief(FakeDb):
        def get(self, *_):
            return SimpleNamespace(data={"company": "Кухни Мария"})

    page = "https://kuhni.example/кухни-мария"
    topic = card(1, "кухни на заказ", nearest={"url": page, "slug": None, "title": "О нас", "kind": "page"})
    assert gen.rows_of(FakeDb(), "cid", [topic])[0][0]["closest"] == "нет"
    assert gen.rows_of(WithBrief(), "cid", [topic])[0][0]["closest"] == page


def test_suffix_slug_does_not_hit_existing_article():
    """Приемка «сломай» Б2: суффиксный slug не совпадает со статьей клиента (генерация пропустила бы тему молча)."""
    rows, _ = gen.rows_of(FakeDb(["mer-goroda-2"]), "cid", [card(0, "мэр города"), card(1, "мер города")])
    assert [r["slug"] for r in rows] == ["mer-goroda", "mer-goroda-3"]
    rows, _ = gen.rows_of(FakeDb(), "cid", [card(0, "шкаф купе"), card(1, "шкаф-купе!"), card(2, "шкаф купе 2")])
    assert len({r["slug"] for r in rows}) == 3


def test_suffix_slug_through_api(web, db, gw, monkeypatch):
    sign_in(web)
    cid = setup_site(web, db)
    web.put("/api/brief", json={"data": {"company": "Мебель Плюс"}}, headers=H)
    boss = sign_boss(gw, monkeypatch)
    assert boss.post("/api/admin/clients/%s/slug" % cid, json={"slug": "shop-ru"}, headers=H).status_code == 200
    make_article(db, db.get(Client, cid), title="Старая статья про мэров", slug="mer-goroda-2")
    body = topics_body(db, cid, t("мэр города", asset="таблица мэров по годам"), t("мер города", asset="таблица мер длины"))
    assert admin_import(boss, cid, body).status_code == 201
    boss.put("/api/admin/clients/%s/strategy-month" % cid, json={"month_articles": 5, "reason": "по договору"}, headers=H)
    s = web.post("/api/strategy", headers=H).json()["strategy"]
    web.post("/api/strategy/approve", json={"version": 1, "plan_sha": s["plan_sha"]}, headers=H)
    slugs = [x["slug"] for x in boss.get(url(cid)).json()["topics"]]
    assert "mer-goroda-2" not in slugs and len(slugs) == len(set(slugs))


def test_plan_sha_binds_post_to_viewed_plan(web, db, gw, monkeypatch):
    boss, cid = ready(web, db, gw, monkeypatch)
    v = boss.get(url(cid)).json()
    r = export(boss, cid, v, plan_sha="1" * 64)
    assert (r.status_code, r.json()["error"]) == (409, "stale") and "изменился" in r.json()["message"]
    assert journal(db) == 0
    assert export(boss, cid, v).status_code == 200


@pytest.mark.parametrize("kind", ["deletion_pending", "pii_found"])
def test_brief_refusals_through_route_leave_no_journal(web, db, gw, monkeypatch, kind):
    boss, cid = ready(web, db, gw, monkeypatch)
    v = boss.get(url(cid)).json()
    if kind == "deletion_pending":
        db.add(DeletionRequest(client_id=cid, client_ref=str(cid), status="new"))
    else:  # облачное поле с телефоном в обход API: хеш просмотра уже другой, план теряет силу или бриф не проходит ПДн
        row = db.get(Brief, cid)
        row.data = {**row.data, "experience": "Звоните +7 912 345-67-89"}
    db.commit()
    r = export(boss, cid, v)
    assert r.status_code == 409 and r.json()["error"] in (kind, "brief_changed", "brief_stale"), r.json()
    if kind == "deletion_pending":
        assert r.json()["error"] == "deletion_pending" and boss.get(url(cid)).json()["blocked"]["code"] == "deletion_pending"
    assert journal(db) == 0


def test_veto_after_approval_is_excluded_from_export(web, db, gw, monkeypatch):
    boss, cid = ready(web, db, gw, monkeypatch)
    v = boss.get(url(cid)).json()
    gone = v["topics"][0]
    assert web.post("/api/strategy/topics/reject", json={"key": gone["key"], "reason": "не надо"}, headers=H).status_code == 200
    lines = plan_lines(export(boss, cid, v))  # ymyl и plan_sha от старого просмотра: план тот же, лишний ключ не мешает
    assert all(not ln.startswith(gone["slug"] + "\t") for ln in lines[1:]) and len(lines) == 2
    for x in boss.get(url(cid)).json()["topics"]:
        web.post("/api/strategy/topics/reject", json={"key": x["key"]}, headers=H)
    before = journal(db)
    r = boss.post(url(cid), json={"ymyl": {}, "plan_sha": v["plan_sha"]}, headers=H)
    assert r.json()["error"] == "no_topics" and journal(db) == before


def test_brief_changed_between_plan_check_and_lock(web, db, gw, monkeypatch):
    """Гонка: план проверен с одним брифом, к блокировке бриф другой: отказ, журнал откатан."""
    boss, cid = ready(web, db, gw, monkeypatch)
    v = boss.get(url(cid)).json()
    real = gen.svc.approved_plan
    monkeypatch.setattr(gen.svc, "approved_plan", lambda d, c: {**real(d, c), "brief_sha": "0" * 64})
    r = export(boss, cid, v)
    assert (r.status_code, r.json()["error"]) == (409, "brief_changed")
    assert journal(db) == 0
    db.expire_all()
    assert db.get(Brief, cid).exported_at is None
    assert db.scalar(select(text("count(*)")).select_from(PlatformAuditLog).where(
        PlatformAuditLog.action == "brief.export")) == 0


def test_crash_after_journal_flush_leaves_nothing(web, db, gw, monkeypatch):
    boss, cid = ready(web, db, gw, monkeypatch)
    v = boss.get(url(cid)).json()

    def boom(*_a, **_k):
        raise RuntimeError("boom")

    monkeypatch.setattr(gen, "site_pages_tsv", boom)
    c = TestClient(app, follow_redirects=False, raise_server_exceptions=False)
    c.cookies = boss.cookies
    assert c.post(url(cid), json={"ymyl": full_ymyl(v), "plan_sha": v["plan_sha"]}, headers=H).status_code == 500
    assert journal(db) == 0


def test_site_pages_of_other_address_and_broken_urls(web, db, gw, monkeypatch, tmp_path):
    boss, cid = ready(web, db, gw, monkeypatch)
    row = db.scalar(select(SitePlan).where(SitePlan.client_id == cid))
    good = list(row.result["pages"])
    row.result = {**row.result, "pages": good + [
        {"url": "https://shop.ru/x", "title": "Заголовок\tхвост \"кавычка\"", "h1": "H1\x85NEL"},
        {"url": "https://shop.ru/y\tz", "title": "t", "h1": "h"}, {"url": "https://shop.ru/ y", "title": "t", "h1": "h"},
        {"url": 5, "title": "t"}, "мусор"]}
    db.commit()
    cdir, _ = unpack(tmp_path, export(boss, cid))
    c = load_script("check_articles").load_client(cdir, [])
    assert all(len(p) == 3 for p in c.site_pages)
    urls = {p[0] for p in c.site_pages}
    assert "https://shop.ru/x" in urls and not any("y" == u[-1] and "shop.ru/y" in u for u in urls)
    assert len(c.site_pages) == len(good) + 1
    # план оптимизации другого адреса в выгрузку не идет
    row = db.scalar(select(SitePlan).where(SitePlan.client_id == cid))
    row.site_url = "https://other.ru"
    db.commit()
    sp = files_of(export(boss, cid))["content/shop-ru/site-pages.tsv"].decode()
    assert sp.startswith("# нет списка") and "shop.ru" not in sp


def test_skipped_count_in_platform_journal(web, db, gw, monkeypatch):
    boss, cid = ready(web, db, gw, monkeypatch)
    assert export(boss, cid).status_code == 200
    d = db.scalar(select(PlatformAuditLog.detail).where(PlatformAuditLog.action == "strategy.generation_export"))
    assert d["topics"] == 2 and d["skipped"] == 1


def gen_state(web):
    return web.get("/api/strategy").json()["strategy"]["generation"]


def test_client_sees_plan_waiting_then_handed_to_generation(web, db, gw, monkeypatch):
    """Issue #548: «ждет» до выгрузки архива и «передан» с датой после; журнал платформы клиенту не раскрывается."""
    boss, cid = ready(web, db, gw, monkeypatch)
    assert gen_state(web) == {"state": "waiting", "handed_at": None}
    assert files_of(export(boss, cid))
    g = gen_state(web)
    row = db.scalars(select(PlatformAuditLog).where(PlatformAuditLog.action == "strategy.generation_export")).one()
    assert g["state"] == "handed" and g["handed_at"].startswith(row.created_at.strftime("%Y-%m-%dT%H:%M"))
    assert "plan_sha" not in str(web.get("/api/strategy").json()["strategy"]["generation"])
    # новая версия без согласования: состояния нет
    web.post("/api/strategy", headers=H)
    assert gen_state(web) is None


def test_unapproved_plan_has_no_generation_state(web, db, gw, monkeypatch):
    sign_in(web)
    cid = setup_site(web, db)
    boss = sign_boss(gw, monkeypatch)
    assert admin_import(boss, cid, topics_body(db, cid, t("кухонный уголок", demand=3000))).status_code == 201
    assert web.post("/api/strategy", headers=H).json()["strategy"]["generation"] is None


def test_generation_state_hidden_after_brief_changed(web, db, gw, monkeypatch):
    boss, cid = ready(web, db, gw, monkeypatch)
    assert gen_state(web)["state"] == "waiting"
    web.put("/api/brief", json={"data": {"services": "Только кровати"}}, headers=H)
    d = web.get("/api/strategy").json()
    assert "brief_changed" in d["stale"] and d["strategy"]["generation"] is None
    assert boss.get(url(cid)).json()["blocked"]["code"] == "brief_changed"


def test_generation_state_hidden_when_all_topics_vetoed(web, db, gw, monkeypatch):
    boss, cid = ready(web, db, gw, monkeypatch)
    for tp in svc.approved_plan(db, cid)["topics"]:
        web.post("/api/strategy/topics/reject", json={"key": tp["key"]}, headers=H)
    db.expire_all()
    assert boss.get(url(cid)).json()["blocked"]["code"] == "no_topics"
    assert gen_state(web) is None


def test_generation_state_hidden_on_deletion_request(web, db, gw, monkeypatch):
    boss, cid = ready(web, db, gw, monkeypatch)
    db.add(DeletionRequest(client_id=cid, client_ref=str(cid), status="new"))
    db.commit()
    assert gen_state(web) is None


def test_own_client_has_no_generation_state(web, db, gw, monkeypatch):
    boss, cid = ready(web, db, gw, monkeypatch)
    assert gen_state(web)["state"] == "waiting"
    monkeypatch.setattr(brief_mod, "PUBLIC_REPO_CLIENTS", frozenset({"shop-ru"}))
    s = web.get("/api/strategy").json()["strategy"]
    assert s["approved"] is True and s["generation"] is None


def test_foreign_client_export_with_same_plan_sha_is_not_counted(web, db, gw, monkeypatch):
    boss, cid = ready(web, db, gw, monkeypatch)
    sha = web.get("/api/strategy").json()["strategy"]["plan_sha"]
    other = uuid.uuid4()
    db.add(PlatformAuditLog(actor_user_id=None, actor_role="system", action="strategy.generation_export",
                            object_id=str(other), detail={"plan_sha": sha}))
    db.commit()
    assert gen_state(web)["state"] == "waiting"


def test_handed_state_follows_the_latest_export_not_an_older_one_with_same_hash(web, db, gw, monkeypatch):
    """Приемка PR 564 (С2): v1 выгружен, v2 (другой потолок) выгружен, потолок вернули, v3 с хешем v1 не выгружался."""
    boss, cid = ready(web, db, gw, monkeypatch)
    month = "/api/admin/clients/%s/strategy-month" % cid
    sha1 = web.get("/api/strategy").json()["strategy"]["plan_sha"]
    assert files_of(export(boss, cid)) and gen_state(web)["state"] == "handed"
    boss.put(month, json={"month_articles": 1, "reason": "по договору"}, headers=H)
    s2 = web.post("/api/strategy", headers=H).json()["strategy"]
    assert s2["plan_sha"] != sha1
    assert web.post("/api/strategy/approve", json={"version": s2["version"], "plan_sha": s2["plan_sha"]}, headers=H).status_code == 200
    assert gen_state(web)["state"] == "waiting"
    assert files_of(export(boss, cid)) and gen_state(web)["state"] == "handed"
    boss.put(month, json={"month_articles": 5, "reason": "по договору"}, headers=H)
    s3 = web.post("/api/strategy", headers=H).json()["strategy"]
    assert s3["plan_sha"] == sha1 and s3["version"] == 3
    assert web.post("/api/strategy/approve", json={"version": 3, "plan_sha": sha1}, headers=H).status_code == 200
    assert gen_state(web) == {"state": "waiting", "handed_at": None}


def test_random_slug_keeps_waiting_but_not_when_all_topics_vetoed(web, db, gw, monkeypatch):
    """Приемка PR 564 (С3): у клиента с папкой c-xxxxxxxx передача ждет переименования (состояние «ждет»), но не при пустом плане."""
    boss, cid = ready(web, db, gw, monkeypatch, rename="random", with_brief=False)
    assert gen_state(web) == {"state": "waiting", "handed_at": None}
    assert boss.get(url(cid)).json()["blocked"]["code"] == "slug_random"
    for tp in svc.approved_plan(db, cid)["topics"]:
        web.post("/api/strategy/topics/reject", json={"key": tp["key"]}, headers=H)
    db.expire_all()
    assert boss.get(url(cid)).json()["blocked"]["code"] == "no_topics"
    assert gen_state(web) is None


def test_export_assigns_readable_slug_itself(web, db, gw, monkeypatch):
    """Решение 825: случайный slug не отказ, выгрузка для генерации сама назначает имя из адреса сайта."""
    boss, cid = ready(web, db, gw, monkeypatch, rename=None)
    db.execute(text("UPDATE client SET slug = 'c-0000abcd' WHERE id = :i"), {"i": cid})
    db.commit()
    v = boss.get(url(cid)).json()
    assert v["blocked"] is None and v["slug"] == "c-0000abcd" and v["slug_auto"] == "shop"
    files = files_of(export(boss, cid, v))
    assert set(files) == {"content/shop/brief-public.md", "content/shop/plan.tsv", "content/shop/site-pages.tsv"}
    db.expire_all()
    assert db.get(Client, uuid.UUID(str(cid))).slug == "shop"
    assert boss.get(url(cid)).json()["slug_auto"] is None  # имя закреплено выгрузкой
