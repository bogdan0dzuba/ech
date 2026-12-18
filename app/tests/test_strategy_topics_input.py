"""Вход треда набора тем (Issue #516, решение 130; docs/CONTENT-GENERATION.md, раздел 2б; docs/STRATEGY.md, раздел 6г).

Проверяется: выгрузка работает до плана и до набора тем; в архиве ровно облачный бриф и список своих страниц, которые
читает `scripts/check_articles.py::load_client`; brief_sha, посчитанный по файлу, принимает загрузка набора тем;
скрипт `scripts/check_topic_set.py` проверяет набор тем тем же правилом, что сервер; журнал выгрузки брифа; отказы с
причиной; права (раздел «clients» на просмотр, свежий вход владельца на выгрузку); изоляция клиентов; в архиве нет
контактов, чисел Google и запросов. Сеть не вызывается.
"""
import hashlib
import importlib.util
import io
import json
import pathlib
import subprocess
import sys
import uuid
import zipfile
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient
from helpers import ORIGIN, sign_in, stable_text
from sqlalchemy import select, text
from test_strategy_api import admin_import, client_of, setup_site, sign_boss

from echo_api import brief as brief_mod
from echo_api import client_slug
from echo_api import generation_input as gen
from echo_api import strategy_service as svc
from echo_api import topics_input as tin
from echo_api import yandex_oauth as y
from echo_api.main import app
from echo_api.models import Brief, BriefExport, Client, DeletionRequest, PlatformAuditLog, SiteMetric, SitePlan, now

H = {"Origin": ORIGIN}
ROOT = pathlib.Path(__file__).resolve().parents[2]
SHA0 = "0" * 64
CONTACT_PHONE = "+7 912 345-67-89"
CONTACT_EMAIL = "secret.person@example.org"
GSC_CLICKS = 987654
GA4_USERS = 765432
NAMES = ["content/shop-ru/brief-public.md", "content/shop-ru/site-pages.tsv"]


def url(cid):
    return "/api/admin/clients/%s/topics-input" % cid


def ready(web, db, gw, monkeypatch, rename="shop-ru", approve=True):
    """Клиент с сайтом, анкетой и планом оптимизации, без набора тем и без стратегии. Облачный бриф одобрен."""
    sign_in(web)
    cid = setup_site(web, db)
    web.put("/api/brief", json={"data": {"company": "Мебель Плюс", "contact_name": "Иван Сидоров",
                                         "contact_phone": CONTACT_PHONE, "contact_email": CONTACT_EMAIL}}, headers=H)
    boss = sign_boss(gw, monkeypatch)
    db.add(SiteMetric(client_id=cid, source="google_search", subject="https://shop.ru", status="ok",
                      data={"clicks": GSC_CLICKS, "impressions": GSC_CLICKS + 1}, fetched_at=now(),
                      period_from=now() - timedelta(days=28), period_to=now()))
    db.add(SiteMetric(client_id=cid, source="google_traffic", subject="https://shop.ru", status="ok",
                      data={"users": GA4_USERS}, fetched_at=now(), period_from=now() - timedelta(days=28), period_to=now()))
    db.commit()
    if rename == "random":
        force_random(db, cid, monkeypatch)
    elif rename:
        assert boss.post("/api/admin/clients/%s/slug" % cid, json={"slug": rename}, headers=H).status_code == 200
    if approve:
        sha = boss.get("/api/admin/clients/%s/brief-public" % cid).json()["full_sha"]
        assert boss.post("/api/admin/clients/%s/brief-public/approve" % cid, json={"sha": sha}, headers=H).status_code == 200
    return boss, cid



def force_random(db, cid, monkeypatch):
    """Случайный slug, который выгрузка не может заменить сама (из адреса не выходит имени, решение 825)."""
    monkeypatch.setattr(client_slug, "base_from_url", lambda url: None)
    db.execute(text("UPDATE client SET slug = 'c-0000abcd' WHERE id = :i"), {"i": cid})
    db.commit()

def export(boss, cid, view=None, sha=None):
    view = view or boss.get(url(cid)).json()
    return boss.post(url(cid), json={"brief_sha": sha or view["brief"]["full_sha"]}, headers=H)


def files_of(resp):
    assert resp.status_code == 200, resp.text
    assert resp.headers["content-type"] == "application/zip" and resp.headers["cache-control"] == "no-store"
    z = zipfile.ZipFile(io.BytesIO(resp.content))
    return {i.filename: z.read(i) for i in z.infolist()}


def unpack(tmp_path, resp):
    for name, data in files_of(resp).items():
        p = tmp_path / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)
    return tmp_path / "content" / "shop-ru"


def journal(db):
    db.expire_all()
    return db.scalar(select(text("count(*)")).select_from(BriefExport))


def actions(db):
    db.expire_all()
    return [a for (a,) in db.execute(select(PlatformAuditLog.action).where(PlatformAuditLog.action.in_(
        ("brief.export", "strategy.topics_input_export", "strategy.generation_export"))).order_by(PlatformAuditLog.id))]


def load_script(name):
    sys.path.insert(0, str(ROOT / "scripts"))
    try:
        spec = importlib.util.spec_from_file_location(name + "_for_topics_input", ROOT / "scripts" / (name + ".py"))
        mod = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = mod
        spec.loader.exec_module(mod)
        return mod
    finally:
        sys.path.remove(str(ROOT / "scripts"))
        sys.modules.pop(name + "_for_topics_input", None)


def model_set(brief_sha, *queries):
    return {"source": "model", "generator": "тред Claude, Sonnet 5.5 high", "brief_sha": brief_sha,
            "topics": [{"cluster": "Мебель", "query": q, "intent": "покупка", "asset": "таблица размеров и цен по брифу",
                        "reason": "услуга из брифа"} for q in queries]}


def run_check(*args):
    """Скрипт проверки набора тем как его запускает тред: отдельный процесс, без переменных окружения Python."""
    return subprocess.run([sys.executable, "-E", "-s", str(ROOT / "scripts" / "check_topic_set.py"), *map(str, args)],
                          capture_output=True, text=True, timeout=120)


# ---------- главный контракт: вход до плана, набор тем по нему загружается ----------

def test_export_before_any_plan_and_set_made_from_it_is_accepted(web, db, gw, monkeypatch, tmp_path):
    boss, cid = ready(web, db, gw, monkeypatch)
    assert svc.approved_plan(db, cid)["status"] != "ok"  # плана нет: выгрузка для генерации отказала бы
    assert boss.get("/api/admin/clients/%s/generation-input" % cid).json()["blocked"]["code"] == "not_approved"
    view = boss.get(url(cid)).json()
    assert view["blocked"] is None and view["slug"] == "shop-ru" and view["pages"] > 0
    assert view["brief"] == {"ready": True, "approved": True, "full_sha": svc.cloud_brief_sha(db, cid),
                             "deletion_pending": False}
    cdir = unpack(tmp_path, export(boss, cid, view))
    assert sorted(p.relative_to(tmp_path).as_posix() for p in cdir.iterdir()) == NAMES
    brief = (cdir / "brief-public.md").read_bytes()
    assert brief.decode() == boss.get("/api/admin/clients/%s/brief-public" % cid).json()["text"]
    sha = hashlib.sha256(brief).hexdigest()
    assert sha == view["brief"]["full_sha"]
    # тред по файлу считает brief_sha, скрипт проверяет набор, админ загружает: сервер принимает
    body = model_set(sha, "кухонный уголок", "шкаф купе на заказ")
    (tmp_path / "set.json").write_text(json.dumps(body, ensure_ascii=False), encoding="utf-8")
    r = run_check("--set", tmp_path / "set.json", "--input", cdir)
    assert r.returncode == 0, r.stdout + r.stderr
    assert admin_import(boss, cid, body).status_code == 201
    s = web.post("/api/strategy", headers=H).json()["strategy"]
    assert {x["query"] for x in s["result"]["topics"]} == {"кухонный уголок", "шкаф купе на заказ"}


def test_site_pages_are_read_by_check_articles_and_match_generation_list(web, db, gw, monkeypatch, tmp_path):
    boss, cid = ready(web, db, gw, monkeypatch)
    cdir = unpack(tmp_path, export(boss, cid))
    c = load_script("check_articles").load_client(cdir, [])
    assert c.site_pages and all(len(p) == 3 for p in c.site_pages)
    assert [p[0] for p in c.site_pages] == [p[0] for p in gen.site_pages(db, cid)]
    row = db.scalar(select(SitePlan).where(SitePlan.client_id == cid))
    assert len(c.site_pages) == len([p for p in row.result["pages"] if p.get("url")])


def test_no_site_index_gives_comment_only_file(web, db, gw, monkeypatch, tmp_path):
    boss, cid = ready(web, db, gw, monkeypatch)
    db.execute(text("DELETE FROM site_plan WHERE client_id = :c"), {"c": cid})
    db.commit()
    view = boss.get(url(cid)).json()
    assert view["blocked"] is None and view["pages"] == 0
    cdir = unpack(tmp_path, export(boss, cid, view))
    assert (cdir / "site-pages.tsv").read_text(encoding="utf-8").startswith("# нет списка страниц")
    assert load_script("check_articles").load_client(cdir, []).site_pages == []


# ---------- ПДн, числа Google, журнал ----------

def test_archive_has_no_contacts_google_numbers_or_queries(web, db, gw, monkeypatch):
    boss, cid = ready(web, db, gw, monkeypatch)
    files = files_of(export(boss, cid))
    assert sorted(files) == NAMES  # ни plan.tsv, ни файла запросов: только бриф и страницы
    blob = stable_text(b"\n".join(files.values()).decode("utf-8"))
    for secret in (CONTACT_PHONE, "912", CONTACT_EMAIL, "secret.person", "Иван Сидоров", "Сидоров",
                   str(GSC_CLICKS), str(GA4_USERS), str(GSC_CLICKS + 1), "clicks", "impressions"):
        assert secret not in blob, secret
    assert "Мебель Плюс" in blob


def test_export_writes_brief_journal_and_platform_log(web, db, gw, monkeypatch):
    boss, cid = ready(web, db, gw, monkeypatch)
    assert journal(db) == 0
    files = files_of(export(boss, cid))
    rows = db.scalars(select(BriefExport).where(BriefExport.client_ref == str(cid))).all()
    assert len(rows) == 1
    e = rows[0]
    assert e.recipient == "ech-content" and e.path == "content/shop-ru/brief-public.md"
    assert e.sha == hashlib.sha256(files["content/shop-ru/brief-public.md"]).hexdigest()
    assert e.exported_by is not None and e.approved_by is not None and e.copy_deleted_at is None
    assert actions(db) == ["brief.export", "strategy.topics_input_export"]
    d = db.scalar(select(PlatformAuditLog.detail).where(PlatformAuditLog.action == "strategy.topics_input_export"))
    assert d["pages"] > 0 and "Мебель" not in json.dumps(d, ensure_ascii=False)
    # копия видна в журнале выгрузки брифа: ее отмечают удаленной, как любую копию (решение 87)
    items = boss.get("/api/admin/clients/%s/brief-exports" % cid).json()["items"]
    assert len(items) == 1 and items[0]["recipient"] == "ech-content"
    # «передан в генерацию» у клиента считается только по strategy.generation_export: эта выгрузка его не пишет
    assert "strategy.generation_export" not in actions(db)


def test_preview_does_not_write_journal(web, db, gw, monkeypatch):
    boss, cid = ready(web, db, gw, monkeypatch)
    for _ in range(2):
        assert boss.get(url(cid)).status_code == 200
    assert journal(db) == 0 and actions(db) == []


def test_archive_is_deterministic(web, db, gw, monkeypatch):
    boss, cid = ready(web, db, gw, monkeypatch)
    a, b = export(boss, cid), export(boss, cid)
    assert a.content == b.content and journal(db) == 2


# ---------- отказы ----------

def refusal(boss, cid, code, status=409, sha=SHA0):
    r = boss.post(url(cid), json={"brief_sha": sha}, headers=H)
    assert (r.status_code, r.json()["error"]) == (status, code), r.text
    assert r.json()["message"] and not r.json()["message"].isascii()
    return r.json()


def test_refusal_brief_not_approved(web, db, gw, monkeypatch):
    boss, cid = ready(web, db, gw, monkeypatch, approve=False)
    v = boss.get(url(cid)).json()
    assert v["blocked"]["code"] == "not_approved_brief" and v["brief"]["approved"] is False
    refusal(boss, cid, "not_approved_brief", sha=v["brief"]["full_sha"])
    assert journal(db) == 0


def test_refusal_brief_changed_after_preview(web, db, gw, monkeypatch):
    """Бриф изменен после просмотра (и заново одобрен): sha просмотра другой, выгрузки нет."""
    boss, cid = ready(web, db, gw, monkeypatch)
    v = boss.get(url(cid)).json()
    web.put("/api/brief", json={"data": {"experience": "Работаем с 2010 года"}}, headers=H)
    sha = boss.get("/api/admin/clients/%s/brief-public" % cid).json()["full_sha"]
    assert boss.post("/api/admin/clients/%s/brief-public/approve" % cid, json={"sha": sha}, headers=H).status_code == 200
    out = refusal(boss, cid, "brief_stale", sha=v["brief"]["full_sha"])
    assert "просмотр" in out["message"]
    assert journal(db) == 0
    assert export(boss, cid).status_code == 200  # с новым просмотром выгружается


def test_refusal_brief_edited_without_new_approval(web, db, gw, monkeypatch):
    boss, cid = ready(web, db, gw, monkeypatch)
    web.put("/api/brief", json={"data": {"experience": "Работаем с 2010 года"}}, headers=H)
    v = boss.get(url(cid)).json()
    assert v["blocked"]["code"] == "not_approved_brief"
    refusal(boss, cid, "not_approved_brief", sha=v["brief"]["full_sha"])
    assert journal(db) == 0


def test_refusal_random_slug(web, db, gw, monkeypatch):
    boss, cid = ready(web, db, gw, monkeypatch, rename="random")
    v = boss.get(url(cid)).json()
    assert v["blocked"]["code"] == "slug_random" and v["slug"].startswith("c-")
    assert "переименуйте" in refusal(boss, cid, "slug_random", sha=v["brief"]["full_sha"])["message"]
    assert journal(db) == 0


def test_refusal_own_public_client(web, db, gw, monkeypatch):
    boss, cid = ready(web, db, gw, monkeypatch, rename=None)
    monkeypatch.setattr(brief_mod, "PUBLIC_REPO_CLIENTS", frozenset({"echo-ai", "c-" + "0" * 8}))
    monkeypatch.setattr(client_slug, "PUBLIC_REPO_CLIENTS", frozenset({"echo-ai", "c-" + "0" * 8}))
    db.execute(text("UPDATE client SET slug = 'c-00000000' WHERE id = :i"), {"i": cid})
    db.commit()
    assert boss.get(url(cid)).json()["blocked"]["code"] == "public_client"
    refusal(boss, cid, "public_client")
    assert journal(db) == 0


def test_refusal_no_site(web, db, gw, monkeypatch):
    boss, cid = ready(web, db, gw, monkeypatch)
    db.execute(text("DELETE FROM site_plan WHERE client_id = :c"), {"c": cid})
    db.execute(text("DELETE FROM site WHERE client_id = :c"), {"c": cid})
    db.commit()
    assert boss.get(url(cid)).json()["blocked"]["code"] == "no_site"
    refusal(boss, cid, "no_site")


def test_refusal_no_brief(web, db, gw, monkeypatch):
    boss, cid = ready(web, db, gw, monkeypatch, approve=False)
    db.execute(text("DELETE FROM brief WHERE client_id = :c"), {"c": cid})
    db.commit()
    v = boss.get(url(cid)).json()
    assert v["blocked"]["code"] == "no_brief"
    refusal(boss, cid, "no_brief", sha=v["brief"]["full_sha"])
    assert journal(db) == 0


@pytest.mark.parametrize("kind", ["deletion_pending", "pii_found"])
def test_brief_refusals_leave_no_journal(web, db, gw, monkeypatch, kind):
    boss, cid = ready(web, db, gw, monkeypatch)
    v = boss.get(url(cid)).json()
    if kind == "deletion_pending":
        db.add(DeletionRequest(client_id=cid, client_ref=str(cid), status="new"))
    else:  # облачное поле с телефоном в обход API
        row = db.get(Brief, cid)
        row.data = {**row.data, "experience": "Звоните +7 912 345-67-89"}
    db.commit()
    r = export(boss, cid, v)
    assert r.status_code == 409, r.text
    if kind == "deletion_pending":
        assert r.json()["error"] == "deletion_pending"
        assert boss.get(url(cid)).json()["blocked"]["code"] == "deletion_pending"
    else:  # текст брифа другой: sha просмотра не совпал раньше, чем дошло до находок
        assert r.json()["error"] in ("brief_stale", "pii_found")
        assert boss.get(url(cid)).json()["blocked"]["code"] == "pii_found"
    assert journal(db) == 0 and actions(db) == []


@pytest.mark.parametrize("state", ["suspended", "closed"])
def test_refusal_service_hold(web, db, gw, monkeypatch, state):
    boss, cid = ready(web, db, gw, monkeypatch)
    v = boss.get(url(cid)).json()
    db.execute(text("UPDATE client SET status = :s WHERE id = :i"), {"s": state, "i": cid})
    db.commit()
    assert boss.get(url(cid)).json()["blocked"]["code"] == "service_hold"
    out = refusal(boss, cid, "service_hold", sha=v["brief"]["full_sha"])
    assert out["hold"] == state
    assert journal(db) == 0


def test_body_requires_brief_sha(web, db, gw, monkeypatch):
    boss, cid = ready(web, db, gw, monkeypatch)
    assert boss.post(url(cid), json={}, headers=H).status_code == 422
    assert boss.post(url(cid), json={"brief_sha": "x", "extra": 1}, headers=H).status_code == 422
    assert journal(db) == 0


# ---------- права, свежий вход, изоляция ----------

def test_rights_and_foreign_client(web, db, gw, monkeypatch):
    boss, cid = ready(web, db, gw, monkeypatch)
    assert web.get(url(cid)).status_code in (401, 403)
    assert web.post(url(cid), json={"brief_sha": SHA0}, headers=H).status_code in (401, 403)
    gw.info = y.YandexUser("5005", "olga", "Ольга")
    staff = TestClient(app, follow_redirects=False)
    sign_in(staff, "code-4")
    db.execute(text("UPDATE app_user SET platform_role = 'admin' WHERE yandex_uid = '5005'"))
    db.commit()
    for r in (staff.get(url(cid)), staff.post(url(cid), json={"brief_sha": SHA0}, headers=H)):
        assert r.status_code == 403, r.text
    db.execute(text("INSERT INTO admin_access (user_id, section, granted_at) SELECT id, 'clients', now() FROM app_user "
                    "WHERE yandex_uid = '5005'"))
    db.commit()
    v = staff.get(url(cid))
    assert v.status_code == 200
    r = staff.post(url(cid), json={"brief_sha": v.json()["brief"]["full_sha"]}, headers=H)
    assert (r.status_code, r.json()) == (403, {"error": "super_admin_only"})
    assert journal(db) == 0
    assert boss.get(url("not-a-uuid")).status_code == 404
    missing = "00000000-0000-0000-0000-000000000001"
    assert boss.get(url(missing)).json() == {"error": "not_found"}
    assert boss.post(url(missing), json={"brief_sha": SHA0}, headers=H).status_code == 404


def test_stale_login_is_refused_without_journal(web, db, gw, monkeypatch):
    boss, cid = ready(web, db, gw, monkeypatch)
    db.execute(text("UPDATE user_session SET created_at = now() - make_interval(mins => 11), mfa_at = NULL "
                    "WHERE user_id = (SELECT id FROM app_user WHERE yandex_uid = '9009')"))
    db.commit()
    view = boss.get(url(cid))
    assert view.status_code == 200
    r = export(boss, cid, view.json())
    assert (r.status_code, r.json()) == (403, {"error": "reauth_required"})
    assert journal(db) == 0


def test_isolation_between_clients(web, db, gw, monkeypatch):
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
    # бриф Петра не одобрен: его выгрузки нет, чужое в просмотр не попадает
    v = boss.get(url(pid)).json()
    assert v["blocked"]["code"] in ("slug_random", "not_approved_brief") and "shop" not in json.dumps(v)


def test_crash_after_journal_flush_leaves_nothing(web, db, gw, monkeypatch):
    boss, cid = ready(web, db, gw, monkeypatch)
    v = boss.get(url(cid)).json()

    def boom(*_a, **_k):
        raise RuntimeError("boom")

    monkeypatch.setattr(gen, "site_pages_tsv", boom)
    c = TestClient(app, follow_redirects=False, raise_server_exceptions=False)
    c.cookies = boss.cookies
    assert c.post(url(cid), json={"brief_sha": v["brief"]["full_sha"]}, headers=H).status_code == 500
    assert journal(db) == 0 and actions(db) == []
    db.expire_all()
    assert db.get(Brief, cid).exported_at is None


def test_check_script_asset_minimum_matches_generation():
    assert load_script("check_topic_set").ASSET_MIN == gen.ASSET_MIN


def test_every_message_is_russian_without_yo():
    for code, msg in tin.MESSAGES.items():
        assert msg and not msg.isascii() and "ё" not in msg.lower(), code
    assert tin.TopicsInputError("no_site").message == tin.MESSAGES["no_site"]
    assert tin.TopicsInputError("unknown_code").message == "unknown_code"


def test_export_function_refuses_without_route(db, web, gw, monkeypatch):
    """Функция модуля держит отказы сама, не только маршрут: случайный slug не выгружается и без HTTP."""
    boss, cid = ready(web, db, gw, monkeypatch, rename="random")
    client = db.get(Client, uuid.UUID(str(cid)))
    with pytest.raises(tin.TopicsInputError) as e:
        tin.export(db, client, None, svc.cloud_brief_sha(db, cid))
    assert e.value.code == "slug_random"
    db.rollback()
    assert journal(db) == 0


def test_export_assigns_readable_slug_itself(web, db, gw, monkeypatch):
    """Решение 825: случайный slug не отказ, выгрузка сама назначает имя из адреса сайта; архив и журнал под ним."""
    boss, cid = ready(web, db, gw, monkeypatch, rename=None)
    db.execute(text("UPDATE client SET slug = 'c-0000abcd' WHERE id = :i"), {"i": cid})
    db.commit()
    v = boss.get(url(cid)).json()
    assert v["blocked"] is None and v["slug"] == "c-0000abcd" and v["slug_auto"] == "shop"
    # отказ после назначения откатывает и имя
    refusal(boss, cid, "brief_stale")
    db.expire_all()
    assert db.get(Client, uuid.UUID(str(cid))).slug == "c-0000abcd" and journal(db) == 0
    files = files_of(export(boss, cid, v))
    assert set(files) == {"content/shop/brief-public.md", "content/shop/site-pages.tsv"}
    db.expire_all()
    assert db.get(Client, uuid.UUID(str(cid))).slug == "shop"
    assert db.scalar(select(BriefExport.path)) == "content/shop/brief-public.md"
    logs = [r.detail for r in db.scalars(select(PlatformAuditLog).where(PlatformAuditLog.action == "client.slug"))]
    assert {"old": "c-0000abcd", "new": "shop", "source": "auto"} in logs
    # после выгрузки брифа имя закреплено: повторный просмотр без slug_auto
    assert boss.get(url(cid)).json()["slug_auto"] is None


def test_bound_random_slug_exports_under_it(web, db, gw, monkeypatch):
    """Решение 825: случайный slug с привязкой (бриф уже выгружался под ним) не отказ: папка клиента остается им."""
    boss, cid = ready(web, db, gw, monkeypatch, rename=None)
    db.execute(text("UPDATE client SET slug = 'c-0000abcd' WHERE id = :i"), {"i": cid})
    db.add(BriefExport(client_id=uuid.UUID(str(cid)), client_ref=str(cid), sha="0" * 64, schema_version=1, fields=[],
                       recipient="ech-content", path="content/c-0000abcd/brief-public.md"))
    db.commit()
    v = boss.get(url(cid)).json()
    assert v["blocked"] is None and v["slug_auto"] is None and v["slug"] == "c-0000abcd"
    assert set(files_of(export(boss, cid, v))) == {"content/c-0000abcd/brief-public.md",
                                                   "content/c-0000abcd/site-pages.tsv"}
    db.expire_all()
    assert db.get(Client, uuid.UUID(str(cid))).slug == "c-0000abcd"


def test_brief_public_export_assigns_readable_slug(web, db, gw, monkeypatch):
    """Решение 825: отдельная выгрузка облачного брифа тоже закрепляет путь и поэтому сначала назначает имя."""
    boss, cid = ready(web, db, gw, monkeypatch, rename=None)
    db.execute(text("UPDATE client SET slug = 'c-0000abcd' WHERE id = :i"), {"i": cid})
    db.commit()
    sha = boss.get("/api/admin/clients/%s/brief-public" % cid).json()["full_sha"]
    r = boss.post("/api/admin/clients/%s/brief-public/export" % cid, json={"sha": "0" * 64, "recipient": "ech-content"},
                  headers=H)
    assert r.status_code >= 400
    db.expire_all()
    assert db.get(Client, uuid.UUID(str(cid))).slug == "c-0000abcd"  # отказ откатил назначение
    r = boss.post("/api/admin/clients/%s/brief-public/export" % cid, json={"sha": sha, "recipient": "ech-content"},
                  headers=H)
    assert r.status_code == 200, r.text
    db.expire_all()
    assert db.get(Client, uuid.UUID(str(cid))).slug == "shop"
    assert db.scalar(select(BriefExport.path)) == "content/shop/brief-public.md"
