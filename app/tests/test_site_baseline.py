"""Исходный срез показателей сайта до первой публикации (Issue #377, решение 85, замечание A-SEO-01).

Сценарий из карточки отчета: история не теряется при замене проекции «Здоровья сайта»; без среза или записи «нет данных»
первая публикация не идет; срез после печати неизменен, наблюдения только добавляются (триггеры в базе).
"""
import uuid
from datetime import datetime, timedelta

import pytest
from helpers import ORIGIN, sign_in
from sqlalchemy import func, select, text
from sqlalchemy.exc import DBAPIError
from test_publisher import (
    T0,
    FakeChannel,
    FakeClock,
    Platform,
    Source,
    imp,
    make_client,
    new_article,
    pub,
    publisher,
)

from echo_api import site_baseline as sb
from echo_api import site_health as sh
from echo_api import yandex_oauth as y
from echo_api.models import (
    AppUser,
    PlatformAuditLog,
    Publication,
    Site,
    SiteBaseline,
    SiteBaselineItem,
    SiteMetric,
    now,
)

H = {"Origin": ORIGIN}


def admin_user(db):
    u = AppUser(id=uuid.uuid4(), yandex_uid="adm", yandex_login="adm", display_name="adm", platform_role="admin")
    db.add(u)
    db.commit()
    return u


def site_client(db, slug="srez", **site_over):
    cid = make_client(db, slug, "https://%s.ru" % slug, baseline=False)
    site = db.scalar(select(Site).where(Site.client_id == cid))
    site.metrika_counter_id, site.webmaster_host_id = 114964106, "https:%s.ru:443" % slug
    for k, v in site_over.items():
        setattr(site, k, v)
    db.commit()
    return cid


def ago(**kw):
    return now() - timedelta(**kw)


def numbers(source):
    return {"indexing": {"articles_published": 4, "articles_in_search": 2, "pages_in_search": 30},
            "search": {"impressions": 1000, "clicks": 40, "avg_position": 12.5},
            "goals": {"visits": 500, "visits_no_robots": 480, "leads": 7, "leads_set": 12345},
            "speed": {"perf_mobile": 60, "perf_desktop": 80, "lcp_ms": 2500, "cls": 0.1}}[source]


def item(db, cid, user, source, **over):
    """Наблюдение «из выгрузки» с допустимыми значениями; over переопределяет любое поле."""
    site = db.scalar(select(Site).where(Site.client_id == cid))
    origin = sb.PROJECTION_ORIGIN[source]
    args = {"source": source, "origin": origin, "status": "ok", "subject": sh.subject_of(source, site),
            "method": "export", "captured_at": ago(hours=1), "data": numbers(source)}
    if source in sb.DIMENSION_SOURCES:
        args.update(region="all", query="all", device="all")
    if sh.SOURCES[source].get("period"):
        args.update(period_from=ago(days=31), period_to=ago(days=2))
    if source == "goals":
        args["target_version"] = "114964106:v1"
    args.update(over)
    return sb.add_item(db, cid, user, **args)


def full_draft(db, cid, user, **item_over):
    sb.create(db, cid, user, control_url="https://srez.ru/kontakty")
    for source in sb.REQUIRED_SOURCES:
        item(db, cid, user, source, **item_over.get(source, {}))
    db.commit()


def code_of(excinfo):
    return excinfo.value.code


# ---------- сценарий карточки A-SEO-01 ----------

def test_history_survives_replacement_of_projection_and_gate_follows_baseline(db):
    cid = site_client(db)
    u = admin_user(db)
    aid = new_article(db, cid)
    # проекция «Здоровья сайта» держит последнее значение, как и раньше
    site = db.scalar(select(Site).where(Site.client_id == cid))
    for source in ("indexing", "search", "goals"):
        sh.record(db, cid, source, sh.subject_of(source, site), numbers(source), **(
            {"period_from": ago(days=31), "period_to": ago(days=2)} if source != "indexing" else {}))
    sh.record(db, cid, "speed", sh.subject_of("speed", site), numbers("speed"))
    # 1. срез начал человек и не запечатал: первая публикация не идет, система его не трогает (решение 1313)
    sb.create(db, cid, u, control_url="https://srez.ru/kontakty")
    db.commit()
    clock = FakeClock()
    plat = Platform()
    report = publisher(Source(site=FakeChannel(plat)), clock).run_once()
    assert report.counts["baseline_missing"] == 1 and plat.count() == 0 and pub(db, aid).status == "pending"
    # 2. срез: копия проекции и печать
    res = sb.capture_projection(db, cid, u, target_version="114964106:v1")
    assert res == {s: "added" for s in sb.REQUIRED_SOURCES}
    db.commit()
    assert sb.publish_gate(db, cid) == "baseline_unsealed"
    assert publisher(Source(site=FakeChannel(plat)), clock).run_once().counts["baseline_missing"] == 1
    sb.seal(db, cid, u)
    db.commit()
    # 3. сборщик заменил проекцию: срез остался прежним (в проекции «последнее», в срезе «до»)
    newer = {"impressions": 5000, "clicks": 90, "avg_position": 7.0}
    sh.record(db, cid, "search", sh.subject_of("search", site), newer, period_from=ago(days=30), period_to=ago(days=1))
    v = sb.view(db, cid)
    search = next(i for i in v["items"] if i["source"] == "search")
    assert search["data"]["impressions"] == 1000 and v["state"] == "sealed" and v["gate"] is None
    # 4. публикация идет, после нее печать и новый срез невозможны
    publisher(Source(site=FakeChannel(plat)), clock).run_once()
    assert pub(db, aid).status == "published"
    assert db.scalar(select(func.count()).select_from(SiteMetric)) == 4  # проекция по-прежнему одна строка на источник


def test_unavailable_record_also_opens_the_gate(db):
    cid = site_client(db)
    u = admin_user(db)
    aid = new_article(db, cid)
    sb.create(db, cid, u, control_reason="single_page_site")
    for source in sb.REQUIRED_SOURCES:
        sb.add_item(db, cid, u, source=source, origin=sb.PROJECTION_ORIGIN[source], status="unavailable",
                    subject="x", captured_at=ago(minutes=1), reason="provider_no_history")
    sb.seal(db, cid, u)
    db.commit()
    v = sb.view(db, cid)
    assert v["all_unavailable"] is True and v["gate"] is None and all(i["data"] is None for i in v["items"])
    publisher(Source(site=FakeChannel(Platform())), FakeClock()).run_once()
    assert pub(db, aid).status == "published"


def test_gate_does_not_block_other_channels_and_already_changed_site(db):
    cid = site_client(db)
    u = admin_user(db)
    assert sb.publish_gate(db, cid) == "baseline_missing"
    new_article(db, cid)
    p = db.scalar(select(Publication).where(Publication.client_id == cid))
    p.status, p.attempt_id, p.attempt_started_at, p.heartbeat_at = "unknown", uuid.uuid4(), T0, T0
    db.commit()
    assert sb.publish_gate(db, cid) is None  # сайт мог измениться: останавливать повтор поздно
    with pytest.raises(sb.BaselineError) as e:
        sb.create(db, cid, u)
    assert code_of(e) == "already_changed"


def test_seal_after_first_change_is_refused(db):
    cid = site_client(db)
    u = admin_user(db)
    full_draft(db, cid, u)
    aid = new_article(db, cid)
    p = pub(db, aid)
    p.status, p.published_at = "published", now()
    db.commit()
    with pytest.raises(sb.BaselineError) as e:
        sb.seal(db, cid, u)
    assert code_of(e) == "already_changed"


# ---------- проверка наблюдений ----------

@pytest.fixture
def draft(db):
    cid = site_client(db)
    u = admin_user(db)
    sb.create(db, cid, u)
    db.commit()
    return cid, u


@pytest.mark.parametrize("over,code", [
    ({"data": {"impressions": 10, "clicks": 20, "avg_position": 3}}, "bad_numbers:inconsistent"),
    ({"data": {"impressions": -1}}, "bad_numbers:out_of_range"),
    ({"data": {"visits": 1}}, "bad_numbers:unknown_key"),
    ({"data": {"impressions": None, "clicks": None}}, "bad_numbers:no_numbers"),
    ({"period_from": None}, "period_required"),
    ({"period_from": ago(days=1), "period_to": ago(days=5)}, "bad_period"),
    ({"period_to": now() + timedelta(days=10)}, "bad_numbers:future_date"),
    ({"captured_at": datetime(2026, 1, 1)}, "bad_captured_at"),
    ({"captured_at": now() + timedelta(days=1)}, "future_date"),
    ({"region": None}, "region_required"),
    ({"query": "  "}, "query_required"),
    ({"device": "tablet"}, "device_required"),
    ({"origin": "yandex_metrika"}, "bad_origin"),
    ({"origin": "unknown"}, "bad_origin"),
    ({"method": "scrape"}, "bad_method"),
    ({"status": "maybe"}, "bad_status"),
    ({"subject": "https:other.ru:443"}, "subject_mismatch"),
    ({"subject": ""}, "bad_subject"),
    ({"reason": "site_new"}, "ok_has_reason"),
    ({"target_version": "x"}, "target_version_goals_only"),
    ({"origin": "google_search_console", "method": "projection", "subject": "sc-domain:srez.ru"}, "bad_origin"),
    ({"origin": "google_search_console", "method": "manual", "subject": "sc-domain:srez.ru"}, "bad_origin"),
    ({"origin": "google_ga4", "method": "export", "subject": "properties/1"}, "bad_origin"),
])
def test_search_item_rules(db, draft, over, code):
    cid, u = draft
    with pytest.raises(sb.BaselineError) as e:
        item(db, cid, u, "search", **over)
    assert code_of(e) == code
    assert db.scalar(select(func.count()).select_from(SiteBaselineItem)) == 0


def test_goals_need_target_version_and_indexing_has_no_period_or_dimensions(db, draft):
    cid, u = draft
    for over, code in (({"target_version": None}, "target_version_required"),
                       ({"target_version": "bad version!"}, "bad_target_version")):
        with pytest.raises(sb.BaselineError) as e:
            item(db, cid, u, "goals", **over)
        assert code_of(e) == code
    for over, code in (({"period_from": ago(days=3), "period_to": ago(days=2)}, "period_not_allowed"),
                       ({"region": "all"}, "bad_dimension"), ({"target_version": "v1"}, "target_version_goals_only")):
        with pytest.raises(sb.BaselineError) as e:
            item(db, cid, u, "indexing", **over)
        assert code_of(e) == code


def test_unavailable_rules(db, draft):
    cid, u = draft
    base = {"source": "goals", "origin": "yandex_metrika", "status": "unavailable", "subject": "114964106",
            "captured_at": ago(minutes=1)}
    for over, code in (({}, "bad_reason"), ({"reason": "free text"}, "bad_reason"),
                       ({"reason": "site_new", "data": {"visits": 0}}, "unavailable_has_numbers"),
                       ({"reason": "site_new", "region": "all"}, "query_required"),
                       ({"reason": "site_new", "target_version": "v1"}, "unavailable_has_numbers")):
        with pytest.raises(sb.BaselineError) as e:
            sb.add_item(db, cid, u, **{**base, **over})
        assert code_of(e) == code
    sb.add_item(db, cid, u, **{**base, "reason": "site_new"})  # без чисел, ноль не подставляется


def test_google_origins_are_closed_for_manual_entry(db, draft):
    """Issue #502: числа Google (Search Console, GA4) в неизменяемый срез вручную не пишутся; PageSpeed остается."""
    cid, u = draft
    assert not [o for o in sb.ORIGINS if o.startswith("google")]
    for source, origin, extra in (("search", "google_search_console", {"region": "RU", "query": "q", "device": "all"}),
                                  ("goals", "google_ga4", {"target_version": "ga4:v1"}),
                                  ("search", "google_search_console",
                                   {"status": "unavailable", "reason": "no_access"})):
        with pytest.raises(sb.BaselineError) as e:
            item(db, cid, u, source, origin=origin, subject="sc-domain:srez.ru", **extra)
        assert code_of(e) == "bad_origin"
    assert db.scalar(select(func.count()).select_from(SiteBaselineItem)) == 0
    assert item(db, cid, u, "speed").origin == "pagespeed"


def test_site_move_starts_a_new_baseline_and_old_one_does_not_open_the_gate(db, draft):
    """A1 и A2 приемки «сломай» PR 397: переезд на новый адрес не убивает срез и не переносит его на новый сайт."""
    cid, u = draft
    for source in sb.REQUIRED_SOURCES:
        item(db, cid, u, source)
    sb.set_control(db, cid, control_url="https://srez.ru/kontakty")
    sb.seal(db, cid, u)
    db.commit()
    assert sb.publish_gate(db, cid) is None
    db.scalar(select(Site).where(Site.client_id == cid)).url = "https://new.ru"
    db.commit()
    assert sb.publish_gate(db, cid) == "baseline_missing"  # срез старого адреса новый сайт не открывает
    v = sb.view(db, cid)
    assert v["state"] == "none" and v["other_site_baselines"] == 1
    fresh = sb.create(db, cid, u, control_reason="single_page_site")
    assert fresh.site_url == "https://new.ru" and sb.publish_gate(db, cid) == "baseline_unsealed"
    for source in sb.REQUIRED_SOURCES:
        sb.add_item(db, cid, u, source=source, origin=sb.PROJECTION_ORIGIN[source], status="unavailable",
                    subject="x", captured_at=ago(minutes=1), reason="site_new")
    sb.seal(db, cid, u)
    db.commit()
    assert sb.publish_gate(db, cid) is None
    db.scalar(select(Site).where(Site.client_id == cid)).url = "https://srez.ru"  # вернулись: прежний срез действует
    db.commit()
    assert sb.baseline_of(db, cid).id != fresh.id and sb.publish_gate(db, cid) is None


def test_draft_survives_move_and_is_not_blocking(db, draft):
    cid, u = draft
    item(db, cid, u, "speed")
    db.commit()
    db.scalar(select(Site).where(Site.client_id == cid)).url = "https://new.ru"
    db.commit()
    with pytest.raises(sb.BaselineError) as e:
        item(db, cid, u, "speed", subject="https://new.ru")
    assert code_of(e) == "not_found"  # черновик прежнего адреса не принимает наблюдений
    assert sb.create(db, cid, u).site_url == "https://new.ru"  # новый срез создается без удаления черновика


def test_correction_is_a_new_row_and_old_row_stays(db, draft):
    cid, u = draft
    first = item(db, cid, u, "speed", data={"perf_mobile": 10})
    db.commit()
    second = item(db, cid, u, "speed", data={"perf_mobile": 55})
    db.commit()
    b = sb.baseline_of(db, cid)
    eff = [i for i in sb.effective_items(db, b.id) if i.source == "speed"]
    assert [i.id for i in eff] == [second.id]
    assert db.scalar(select(func.count()).select_from(SiteBaselineItem).where(SiteBaselineItem.id == first.id)) == 1


# ---------- копия проекции ----------

def test_capture_skips_missing_stale_and_foreign_subject(db, draft):
    cid, u = draft
    site = db.scalar(select(Site).where(Site.client_id == cid))
    sh.record(db, cid, "indexing", sh.subject_of("indexing", site), numbers("indexing"))
    sh.record(db, cid, "search", "https:old.ru:443", numbers("search"), period_from=ago(days=31), period_to=ago(days=2))
    sh.record(db, cid, "speed", sh.subject_of("speed", site), numbers("speed"), fetched_at=ago(days=40))
    sh.record(db, cid, "goals", sh.subject_of("goals", site), numbers("goals"), period_from=ago(days=31),
              period_to=ago(days=2))
    out = sb.capture_projection(db, cid, u)
    assert out == {"indexing": "added", "search": "subject_changed", "goals": "added", "speed": "stale"}
    view = sb.view(db, cid)
    goals = next(i for i in view["items"] if i["source"] == "goals")
    # версия целей по умолчанию (Issue #625): счетчик и набор целей-заявок, без ввода человеком
    assert goals["target_version"] in ("metrika-114964106-leads-12345", "metrika-114964106-visits")
    other = site_client(db, "drugoy")
    sb.create(db, other, u)
    assert sb.capture_projection(db, other, u) == {s: "no_data" for s in sb.REQUIRED_SOURCES}


def test_seal_requires_every_source_and_control(db):
    cid = site_client(db)
    u = admin_user(db)
    sb.create(db, cid, u)
    item(db, cid, u, "speed")
    with pytest.raises(sb.BaselineError) as e:
        sb.seal(db, cid, u)
    assert code_of(e) == "incomplete"
    for source in ("indexing", "search", "goals"):
        item(db, cid, u, source)
    with pytest.raises(sb.BaselineError) as e:
        sb.seal(db, cid, u)
    assert code_of(e) == "control_missing"
    sb.set_control(db, cid, control_url="https://www.srez.ru/page")  # то же сайт с www
    with pytest.raises(sb.BaselineError) as e:
        sb.set_control(db, cid, control_url="https://evil.example/page")
    assert code_of(e) == "control_other_site"
    for bad in ("javascript:alert(1)", "https://user:pw@srez.ru/", "ftp://srez.ru/", "/relative"):
        with pytest.raises(sb.BaselineError):
            sb.set_control(db, cid, control_url=bad)
    with pytest.raises(sb.BaselineError) as e:
        sb.set_control(db, cid, control_url="https://srez.ru/", control_reason="single_page_site")
    assert code_of(e) == "control_one_of"
    sb.seal(db, cid, u)
    db.commit()
    for call in (lambda: item(db, cid, u, "speed"), lambda: sb.set_control(db, cid, control_reason="single_page_site"),
                 lambda: sb.seal(db, cid, u)):
        with pytest.raises(sb.BaselineError) as e:
            call()
        assert code_of(e) == "sealed"
    with pytest.raises(sb.BaselineError) as e:
        sb.create(db, cid, u)
    assert code_of(e) == "exists"


# ---------- неизменность в базе ----------

def sealed(db):
    cid = site_client(db)
    u = admin_user(db)
    full_draft(db, cid, u)
    sb.seal(db, cid, u)
    db.commit()
    return cid, u


def blocked(db, sql, **params):
    with pytest.raises(DBAPIError) as e:
        db.execute(text(sql), params)
    db.rollback()
    return str(e.value)


def test_database_refuses_changes_to_sealed_baseline_and_items(db):
    cid, u = sealed(db)
    b = sb.baseline_of(db, cid).id
    for sql in ("UPDATE site_baseline_item SET data = '{}'::jsonb WHERE client_id = :c",
                "UPDATE site_baseline_item SET captured_at = now() WHERE client_id = :c",
                "UPDATE site_baseline_item SET client_id = client_id WHERE client_id = :c AND false OR true",
                "DELETE FROM site_baseline_item WHERE client_id = :c",
                "UPDATE site_baseline SET site_url = 'https://x.ru' WHERE client_id = :c",
                "UPDATE site_baseline SET sealed_at = now() + interval '1 day' WHERE client_id = :c",
                "UPDATE site_baseline SET control_url = 'https://srez.ru/other' WHERE client_id = :c",
                "UPDATE site_baseline SET sealed_at = NULL, sealed_role = NULL WHERE client_id = :c",
                "DELETE FROM site_baseline WHERE client_id = :c"):
        assert "site_baseline" in blocked(db, sql, c=cid), sql
    with pytest.raises(DBAPIError):  # вставка в запечатанный срез
        db.execute(text("INSERT INTO site_baseline_item (id, baseline_id, client_id, source, origin, status, reason, "
                        "subject, method, captured_at, recorded_at) SELECT gen_random_uuid(), id, client_id, 'speed', "
                        "'pagespeed', 'unavailable', 'site_new', 'x', 'manual', now(), now() FROM site_baseline"))
    db.rollback()
    assert db.scalar(select(func.count()).select_from(SiteBaselineItem)) == 4
    assert sb.baseline_of(db, cid).id == b


def test_database_gives_the_baseline_only_to_the_deletion_of_that_client(db):
    """Миграция 0164 (Issue #627): прямое удаление проходит только у транзакции, которая назвала этого клиента."""
    cid, u = sealed(db)
    ours = {"c": cid, "v": str(cid)}
    named = "SELECT set_config('echo.client_delete', :v, true)"
    for value in (str(uuid.uuid4()), ""):
        for table in ("site_baseline_item", "site_baseline"):
            db.execute(text(named), {"v": value})
            assert "site_baseline" in blocked(db, "DELETE FROM %s WHERE client_id = :c" % table, c=cid)
    db.execute(text(named), ours)
    assert "append_only" in blocked(db, "UPDATE site_baseline_item SET data = '{}'::jsonb WHERE client_id = :c", c=cid)
    db.execute(text(named), ours)
    for table in ("site_baseline_item", "site_baseline"):
        assert db.execute(text("DELETE FROM %s WHERE client_id = :c" % table), ours).rowcount > 0
    db.rollback()
    assert "append_only" in blocked(db, "DELETE FROM site_baseline_item WHERE client_id = :c", c=cid)


def test_database_keeps_draft_items_append_only_and_unique_per_client(db, draft):
    cid, u = draft
    item(db, cid, u, "speed")
    db.commit()
    assert "append_only" in blocked(db, "UPDATE site_baseline_item SET data = '{}'::jsonb")
    assert "append_only" in blocked(db, "DELETE FROM site_baseline_item")
    assert blocked(db, "INSERT INTO site_baseline (id, client_id, site_url, created_at) "
                       "SELECT gen_random_uuid(), client_id, site_url, now() FROM site_baseline")  # один на адрес
    other = site_client(db, "drugoy")
    ghost = db.scalar(select(SiteBaseline.id).where(SiteBaseline.client_id == cid))
    assert blocked(db, "INSERT INTO site_baseline_item (id, baseline_id, client_id, source, origin, status, reason, "
                       "subject, method, captured_at, recorded_at) VALUES (gen_random_uuid(), :b, :c, 'speed', "
                       "'pagespeed', 'unavailable', 'site_new', 'x', 'manual', now(), now())", b=ghost, c=other)


def test_deleting_the_author_or_the_client_still_works(db):
    cid, u = sealed(db)
    db.delete(u)
    db.commit()  # recorded_by, created_by, sealed_by обнуляются, срез цел
    b = sb.baseline_of(db, cid)
    assert b.created_by is None and b.sealed_at is not None and b.sealed_role == "admin"
    anonymous = select(func.count()).select_from(SiteBaselineItem).where(SiteBaselineItem.recorded_by.is_(None))
    assert db.scalar(anonymous) == 4
    db.execute(text("DELETE FROM client WHERE id = :c"), {"c": cid})  # удаление данных клиента (решение 79)
    db.commit()
    assert db.scalar(select(func.count()).select_from(SiteBaseline)) == 0
    assert db.scalar(select(func.count()).select_from(SiteBaselineItem)) == 0


# ---------- админ-API ----------

def boss(web, monkeypatch):
    monkeypatch.setenv("ECHO_SUPERADMIN_YANDEX_LOGIN", "ivan")
    sign_in(web)
    return web


def test_admin_api_flow(web, db, gw, monkeypatch):
    cid = site_client(db)
    url = "/api/admin/clients/%s/baseline" % cid
    assert web.get(url).status_code == 401
    b = boss(web, monkeypatch)
    r = b.get(url)
    assert r.status_code == 200 and r.json()["state"] == "none" and r.json()["gate"] == "baseline_missing"
    assert r.headers["cache-control"] == "no-store"
    assert b.post(url, json={}).status_code == 403  # без Origin изменение отвергается
    assert b.post(url, json={"x": 1}, headers=H).status_code == 422  # лишние поля не принимаются
    assert b.get("/api/admin/clients/%s/baseline" % uuid.uuid4()).status_code == 404
    assert b.get("/api/admin/clients/not-uuid/baseline").status_code == 404
    r = b.post(url, json={}, headers=H)
    assert r.status_code == 200 and r.json()["state"] == "draft"
    assert b.post(url, json={}, headers=H).json() == {"error": "exists"}
    body = {"source": "speed", "origin": "pagespeed", "status": "ok", "subject": "https://srez.ru", "method": "export",
            "captured_at": ago(hours=1).isoformat(), "data": numbers("speed")}
    r = b.post(url + "/items", json=body, headers=H)
    assert r.status_code == 200 and r.json()["items"][0]["data"]["perf_mobile"] == 60
    r = b.post(url + "/items", json={**body, "data": {"perf_mobile": 500}}, headers=H)
    assert r.status_code == 400 and r.json() == {"error": "bad_numbers:out_of_range"}
    assert b.post(url + "/items", json={**body, "captured_at": "2026-01-01T00:00:00"}, headers=H).status_code == 400
    for origin, source in (("google_search_console", "search"), ("google_ga4", "goals")):  # Issue #502: Google закрыт
        r = b.post(url + "/items", json={**body, "origin": origin, "source": source, "subject": "sc-domain:srez.ru"},
                   headers=H)
        assert r.status_code == 400 and r.json() == {"error": "bad_origin"}
    assert b.post(url + "/seal", headers=H).json() == {"error": "incomplete"}
    assert b.put(url + "/control", json={"control_reason": "no_suitable_page"}, headers=H).status_code == 200
    r = b.post(url + "/capture", json={}, headers=H)
    assert r.status_code == 200 and r.json()["result"]["indexing"] == "no_data"
    log = db.scalars(select(PlatformAuditLog.action).where(PlatformAuditLog.action.like("baseline.%"))).all()
    assert "baseline.create" in log and "baseline.item" in log and "baseline.capture" in log
    assert "baseline.seal" not in log  # отказ печати в журнал как действие не пишется
    assert db.scalar(select(func.count()).select_from(SiteBaselineItem)) == 1  # ошибочные запросы ничего не записали


def test_admin_api_needs_open_section(web, db, gw, monkeypatch):
    from fastapi.testclient import TestClient

    from echo_api.main import app

    cid = site_client(db)
    b = boss(web, monkeypatch)
    gw.info = y.YandexUser("3003", "olga", "Ольга")
    olga = TestClient(app, follow_redirects=False)
    sign_in(olga, "code-2")
    url = "/api/admin/clients/%s/baseline" % cid
    assert olga.get(url).json() == {"error": "admin_only"}
    b.post("/api/admin/admins", json={"login": "olga"}, headers=H)
    sign_in(olga)  # выдача роли закрыла прежний сеанс
    assert olga.get(url).status_code == 200
    uid = db.scalar(select(AppUser.id).where(AppUser.yandex_login == "olga"))
    b.put("/api/admin/admins/%s/sections" % uid, json={"sections": []}, headers=H)
    assert olga.get(url).json() == {"error": "section_closed"}
    assert olga.post(url, json={}, headers=H).json() == {"error": "section_closed"}


def test_client_cannot_reach_baseline(web, db, gw):
    cid = site_client(db)
    sign_in(web)
    assert web.get("/api/admin/clients/%s/baseline" % cid).json() == {"error": "admin_only"}
    assert web.post("/api/admin/clients/%s/baseline" % cid, json={}, headers=H).status_code in (401, 403)


def test_gate_is_per_client(db):
    a = site_client(db, "aaa")
    b = site_client(db, "bbb")
    u = admin_user(db)
    sb.create(db, a, u, control_reason="single_page_site")
    assert sb.publish_gate(db, b) == "baseline_missing" and sb.publish_gate(db, a) == "baseline_unsealed"
    assert sb.view(db, b)["state"] == "none"


@pytest.mark.parametrize("source", ["search", "goals"])
def test_status_change_replaces_previous_record_both_ways(db, draft, source):
    """Замечание приемки PR 397: у показов и целей «нет данных» и число одного ключа заменяют друг друга."""
    cid, u = draft
    b = sb.baseline_of(db, cid)
    origin = sb.PROJECTION_ORIGIN[source]
    subject = sh.subject_of(source, db.scalar(select(Site).where(Site.client_id == cid)))

    def unavailable():
        return sb.add_item(db, cid, u, source=source, origin=origin, status="unavailable", subject=subject,
                           captured_at=ago(minutes=1), reason="site_new")

    def mine():
        return [i for i in sb.effective_items(db, b.id) if i.source == source]

    first = unavailable()
    assert [(i.id, i.region, i.query, i.device) for i in mine()] == [(first.id, "all", "all", "all")]
    number = item(db, cid, u, source)  # число после «нет данных»
    assert [i.id for i in mine()] == [number.id]
    back = unavailable()  # ошибочное число заменено на «нет данных»
    assert [i.id for i in mine()] == [back.id]
    assert db.scalar(select(func.count()).select_from(SiteBaselineItem).where(SiteBaselineItem.source == source)) == 3


def test_database_refuses_manual_author_erasure_but_allows_user_deletion(db):
    """A3 приемки: обнулить автора вручную нельзя, только удалением человека (каскад SET NULL изнутри триггера)."""
    cid, u = sealed(db)
    for sql in ("UPDATE site_baseline_item SET recorded_by = NULL", "UPDATE site_baseline SET created_by = NULL",
                "UPDATE site_baseline SET sealed_by = NULL"):
        assert "site_baseline" in blocked(db, sql), sql


def test_database_blocks_insert_racing_with_seal(db):
    """A4 приемки: вставка, начатая до печати, не должна лечь в уже запечатанный срез (FOR SHARE против печати)."""
    from echo_api.database import session_factory

    cid = site_client(db)
    u = admin_user(db)
    full_draft(db, cid, u)
    b = sb.baseline_of(db, cid).id
    insert = text("INSERT INTO site_baseline_item (id, baseline_id, client_id, source, origin, status, reason, "
                  "subject, method, captured_at, recorded_at) VALUES (gen_random_uuid(), :b, :c, 'speed', 'pagespeed', "
                  "'unavailable', 'site_new', 'x', 'manual', now(), now())")
    with session_factory()() as writer, session_factory()() as sealer:
        writer.execute(insert, {"b": b, "c": cid})  # вставка началась, срез держится FOR SHARE до конца транзакции
        sealer.execute(text("SET lock_timeout = '300ms'"))
        with pytest.raises(DBAPIError):  # печать ждет вставку и не проходит мимо нее
            sealer.execute(text("UPDATE site_baseline SET sealed_at = now(), sealed_role = 'admin' WHERE id = :b"),
                           {"b": b})
        sealer.rollback()
        writer.rollback()


def test_no_data_with_dimensions_replaces_the_same_numbers_and_google_subjects_are_separate(db, draft, monkeypatch):
    """A6 и A7 приемки: число по региону заменяется «нет данных» с теми же измерениями; ресурсы Google разные."""
    cid, u = draft
    b = sb.baseline_of(db, cid).id
    dims = {"region": "Москва", "query": "кухни на заказ", "device": "mobile"}
    number = item(db, cid, u, "search", **dims)
    nothing = sb.add_item(db, cid, u, source="search", origin="yandex_webmaster", status="unavailable",
                          subject=number.subject, captured_at=ago(minutes=1), reason="provider_no_history", **dims)
    assert [i.id for i in sb.effective_items(db, b) if i.source == "search"] == [nothing.id]
    # строки Google, записанные до решения 502, остаются в срезе: читаются и различаются по объекту (запись закрыта)
    monkeypatch.setitem(sb.ORIGINS, "google_search_console", {"title": "GSC", "sources": ("search",)})
    a = item(db, cid, u, "search", origin="google_search_console", subject="sc-domain:srez.ru")
    p = item(db, cid, u, "search", origin="google_search_console", subject="https://srez.ru/")
    ids = {i.id for i in sb.effective_items(db, b) if i.origin == "google_search_console"}
    assert ids == {a.id, p.id}


# ---------- экран среза в админке (Issue #625) ----------

def test_default_target_version_follows_counter_and_lead_set(db):
    site = Site(url="https://a.ru", metrika_counter_id=7)
    assert sb.default_target_version(site, {"leads": 3, "leads_set": 99}) == "metrika-7-leads-99"
    assert sb.default_target_version(site, {"leads": None}) == "metrika-7-visits"
    assert sb.default_target_version(site, {"leads_set": True}) == "metrika-7-visits"  # bool не отпечаток
    assert sb.default_target_version(site, None) == "metrika-7-visits"
    assert sb.TARGET_VERSION.fullmatch("metrika-%d-leads-%d" % (2**63 - 1, 2**32))  # длина и символы проходят
    site.metrika_counter_id = None
    assert sb.default_target_version(site, {"leads_set": 99}) is None


def test_capture_keeps_explicit_target_version(db, draft):
    cid, u = draft
    site = db.scalar(select(Site).where(Site.client_id == cid))
    sh.record(db, cid, "goals", sh.subject_of("goals", site), numbers("goals"), period_from=ago(days=31),
              period_to=ago(days=2))
    assert sb.capture_projection(db, cid, u, "ruchnaya:v2")["goals"] == "added"
    assert [i["target_version"] for i in sb.view(db, cid)["items"]] == ["ruchnaya:v2"]


def test_view_hints_and_waiting(db):
    u = admin_user(db)
    cid = site_client(db, metrika_counter_id=None)
    v = sb.view(db, cid)
    assert v["site_url_now"] == "https://srez.ru" and v["waiting"] == 0
    goals = dict(v["hints"]["goals"])
    assert goals.pop("metrics")["visits"]  # подписи чисел из каталога «Здоровья сайта»
    assert goals == {"title": "Цели и визиты", "origin": "yandex_metrika", "origin_title": "Яндекс Метрика",
                     "subject": None, "record_subject": "https://srez.ru", "suggest": "not_connected"}
    assert v["hints"]["indexing"]["suggest"] is None and v["hints"]["indexing"]["subject"] == "https:srez.ru:443"
    assert set(v["reasons"]) == set(sb.REASONS) and set(v["control_reasons"]) == set(sb.CONTROL_REASONS)
    new_article(db, cid)
    imp(db, cid, "vtoraya")  # не согласована: не ждет
    assert sb.view(db, cid)["waiting"] == 1
    assert sb.list_states(db, [cid])[cid] == {"state": "none", "waiting": 1}
    sb.create(db, cid, u, control_reason="no_suitable_page")
    for source in sb.REQUIRED_SOURCES:
        item(db, cid, u, source, status="unavailable", reason="not_connected", data=None, region=None, query=None,
             device=None, target_version=None, period_from=None, period_to=None, subject="https://srez.ru")
    db.commit()
    assert sb.list_states(db, [cid])[cid] == {"state": "draft", "waiting": 1}
    sb.seal(db, cid, u)
    db.commit()
    assert sb.view(db, cid)["waiting"] == 0  # срез больше не мешает: ждать нечего
    assert sb.list_states(db, [cid])[cid] == {"state": "sealed", "waiting": 0}


def test_list_states_no_site_changed_and_moved(db):
    u = admin_user(db)
    a = site_client(db, "aaa")
    b = site_client(db, "bbb")
    pub(db, new_article(db, b)).status = "published"
    db.commit()
    c = site_client(db, "ccc")
    db.delete(db.scalar(select(Site).where(Site.client_id == c)))
    db.commit()
    sb.create(db, a, u, control_reason="single_page_site")
    for source in sb.REQUIRED_SOURCES:
        item(db, a, u, source)
    sb.seal(db, a, u)
    db.commit()
    assert sb.list_states(db, [a, b, c]) == {a: {"state": "sealed", "waiting": 0},
                                              b: {"state": "late", "waiting": 0},
                                              c: {"state": "no_site", "waiting": 0}}
    site = db.scalar(select(Site).where(Site.client_id == a))
    site.url = "https://novyi.ru"  # переезд: срез прежнего адреса текущий не открывает
    db.commit()
    assert sb.list_states(db, [a])[a]["state"] == "none"
    assert sb.list_states(db, []) == {}


def test_admin_clients_list_carries_baseline_state(web, db, gw, monkeypatch):
    cid = site_client(db)
    new_article(db, cid)
    b = boss(web, monkeypatch)
    rows = {r["id"]: r for r in b.get("/api/admin/clients").json()["items"]}
    assert rows[str(cid)]["baseline"] == {"state": "none", "waiting": 1}


def test_admin_screen_flow_start_capture_no_data_seal(web, db, gw, monkeypatch):
    """Путь экрана: начать срез, взять числа, записать «нет данных» по остальным, контрольная страница, печать;
    после этого стоп первой статьи снят (повторный E2E, Issue #625)."""
    cid = site_client(db)
    site = db.scalar(select(Site).where(Site.client_id == cid))
    sh.record(db, cid, "indexing", sh.subject_of("indexing", site), numbers("indexing"))
    db.commit()
    new_article(db, cid)
    b = boss(web, monkeypatch)
    url = "/api/admin/clients/%s/baseline" % cid
    v = b.post(url, json={}, headers=H).json()
    assert v["state"] == "draft" and v["gate"] == "baseline_unsealed" and v["waiting"] == 1
    v = b.post(url + "/capture", json={}, headers=H).json()
    assert v["result"] == {"indexing": "added", "search": "no_data", "goals": "no_data", "speed": "no_data"}
    for source in v["missing"]:
        h = v["hints"][source]
        v = b.post(url + "/items", json={"source": source, "origin": h["origin"], "status": "unavailable",
                                         "reason": "provider_no_history", "subject": h["record_subject"],
                                         "captured_at": now().isoformat()}, headers=H).json()
    assert v["missing"] == [] and not v["all_unavailable"]
    v = b.put(url + "/control", json={"control_url": "https://srez.ru/kontakty"}, headers=H).json()
    v = b.post(url + "/seal", headers=H).json()
    assert v["state"] == "sealed" and v["gate"] is None and v["waiting"] == 0


def test_list_states_sealed_stays_sealed_after_first_article_and_draft_turns_late(db):
    """Приемка PR 702, С1: печать проверяется раньше изменения сайта; черновик после изменения сайта это «поздно»."""
    u = admin_user(db)
    a = site_client(db, "aaa")
    sb.create(db, a, u, control_reason="single_page_site")
    for source in sb.REQUIRED_SOURCES:
        item(db, a, u, source)
    sb.seal(db, a, u)
    b = site_client(db, "bbb")
    sb.create(db, b, u, control_reason="single_page_site")
    db.commit()
    for cid in (a, b):
        pub(db, new_article(db, cid)).status = "published"
    db.commit()
    assert sb.list_states(db, [a, b]) == {a: {"state": "sealed", "waiting": 0}, b: {"state": "late", "waiting": 0}}
    assert sb.view(db, a)["state"] == "sealed" and sb.publish_gate(db, b) is None


def test_waiting_counts_only_what_the_publisher_would_take_now(db):
    """Приемка PR 702, С2 и С3: клиент без сайта тоже ждет среза; пауза, будущая дата, отсрочка и сверка после
    восстановления не «ждут среза»."""
    from echo_api.models import Article, Client

    cid = site_client(db)
    for n, slug in enumerate(("a1", "a2", "a3", "a4", "a5")):
        new_article(db, cid, slug=slug, body="b%d" % n)
    db.commit()
    assert sb.list_states(db, [cid])[cid]["waiting"] == 5
    rows = db.scalars(select(Publication).where(Publication.client_id == cid, Publication.channel == "site")
                      .order_by(Publication.id)).all()
    rows[0].not_before = now() + timedelta(hours=1)
    rows[1].restore_check = True
    db.get(Article, rows[2].article_id).publish_after = now() + timedelta(days=2)
    db.commit()
    assert sb.list_states(db, [cid])[cid]["waiting"] == 2
    assert sb.view(db, cid)["waiting"] == 2
    client = db.get(Client, cid)
    client.publishing_paused_at, client.publishing_paused_reason = now(), "x"
    db.commit()
    assert sb.list_states(db, [cid])[cid]["waiting"] == 0
    client.publishing_paused_at = None
    db.delete(db.scalar(select(Site).where(Site.client_id == cid)))
    db.commit()
    assert sb.publish_gate(db, cid) == "baseline_missing"  # без сайта стоп тоже стоит
    assert sb.list_states(db, [cid])[cid] == {"state": "no_site", "waiting": 2}
    assert sb.view(db, cid)["waiting"] == 2
