"""Страница, с которой пришла проверка, и пробная заявка: что принимаем от браузера, где видно, где не считается."""
import uuid

import pytest
from sqlalchemy import select, update
from test_admin_team import boss  # noqa: F401 - фикстура
from test_audit_alerts import real_alerts, told  # noqa: F401 - фикстуры
from test_audit_api import lead, leads_on, prober, pub  # noqa: F401 - фикстуры
from test_audit_leads import make_lead
from test_sales_audit import H

from echo_api import audit_leads, audit_source
from echo_api.models import AuditReport, Client, PlatformSetting

TEST = "+7 000 000-00-00"


def start(pub, page=None, url="example.ru"):  # noqa: F811
    r = pub.post("/public/audit", json={"url": url} if page is None else {"url": url, "page": page})
    assert r.status_code == 200, r.text
    return r.json()["key"]


def report(db):
    db.expire_all()
    return db.scalars(select(AuditReport).order_by(AuditReport.created_at.desc()).limit(1)).one()


@pytest.mark.parametrize("page", ["/", "/prodvizhenie-b2b/", "/blog/kak-pisat-2027/", "/a/b/c/"])
def test_own_page_is_saved(pub, db, page):  # noqa: F811
    start(pub, page)
    assert report(db).page == page


@pytest.mark.parametrize("page", [
    None, "", 5, True, ["/"], {"a": 1}, "blog/", "/blog", "//evil.ru/", "https://evil.ru/", "/a?utm=1", "/a/?utm=1", "/a/#x",
    "/A/", "/a_b/", "/a--b/", "/-a/", "/привет/", "/a b/", "/../", "/a/b/c/d/", "/a/\n", "/a/\x00", "/<b>/",
    "/" + "a" * 79 + "/"])
def test_anything_else_is_unknown_and_does_not_stop_the_check(pub, db, page):  # noqa: F811
    start(pub, page)
    row = report(db)
    assert row.page is None and row.status == "done"


def test_longest_path_fits_the_column(pub, db):  # noqa: F811
    page = "/" + "a" * (audit_source.PATH_MAX - 2) + "/"
    start(pub, page)
    assert report(db).page == page and len(page) == AuditReport.page.type.length


@pytest.mark.parametrize("version,shown", [("2026-12-28", None), ("2026-12-30", None), ("2026-12-31", "Продвижение B2B")])
def test_lead_keeps_the_page_only_if_the_consent_names_it(pub, db, told, boss, version, shown):  # noqa: F811
    db.add(PlatformSetting(key="audit_consent_version", value=version))
    db.commit()
    key = start(pub, "/prodvizhenie-b2b/")
    assert lead(pub, key, version=version).status_code == 200
    item = boss.get("/api/admin/audit-leads").json()["items"][0]
    assert (item["page"], item["test"]) == (shown, False)
    assert (report(db).page is None) == (shown is None)
    assert len(told) == 2 and not [m for m in told if "B2B" in m + m.rich or "Страница" in m + m.rich]  # политика ее не называет


def test_page_left_by_the_previous_release_is_not_shown(boss, db):  # noqa: F811
    rid = make_lead(db, version="2026-12-28")
    db.execute(update(AuditReport).where(AuditReport.id == rid).values(page="/oferta/"))
    db.commit()
    assert boss.get("/api/admin/audit-leads").json()["items"][0]["page"] is None


@pytest.mark.parametrize("how", ["erase", "expire"])
def test_page_and_mark_go_away_with_the_lead(boss, db, how):  # noqa: F811
    client = Client(name="К", slug="k-" + uuid.uuid4().hex[:6])
    db.add(client)
    db.commit()
    rid = make_lead(db, version="2026-12-31", client=client.id, days=1 if how == "erase" else 366)
    db.execute(update(AuditReport).where(AuditReport.id == rid).values(page="/oferta/", is_test=True))
    db.commit()
    if how == "erase":
        at = report(db).lead_at.isoformat()
        r = boss.post(f"/api/admin/audit-leads/{rid}/erase", headers=H, json={"expected_lead_at": at})
        assert r.status_code == 200 and r.json()["how"] == "wiped"
    else:
        assert audit_leads.purge_expired(db) == 1
    row = report(db)
    assert (row.contact_enc, row.page, row.is_test) == (None, None, False)


def test_sites_without_contact_show_the_last_known_page(pub, db, boss, monkeypatch):  # noqa: F811
    monkeypatch.setenv("ECHO_SALES_WORKSPACE", "on")
    for page in ("/oferta/", "/blog/kak-pisat/", None):
        start(pub, page)
    start(pub, None, "no-page.ru")
    shown = {s["domain"]: s["page"] for s in boss.get("/api/admin/sales").json()["site"]["without"]}
    assert shown == {"example.ru": "страница /blog/kak-pisat/", "no-page.ru": None}


def test_ready_copy_keeps_its_own_page(pub, db):  # noqa: F811
    start(pub, "/audit-sayta/")
    start(pub, "/")  # тот же сайт сразу еще раз: результат готовый, страница своя
    start(pub)
    rows = db.scalars(select(AuditReport).order_by(AuditReport.created_at)).all()
    assert [r.page for r in rows] == ["/audit-sayta/", "/", None] and rows[1].copied_from == rows[0].id


def test_test_contact_is_marked_and_real_one_removes_the_mark(pub, db, told, leads_on, boss, monkeypatch):  # noqa: F811
    monkeypatch.setenv("ECHO_SALES_WORKSPACE", "on")
    key = start(pub)
    assert lead(pub, key, "phone", TEST).status_code == 200
    assert report(db).is_test is True
    assert "пробная заявка с сайта" in told[-1] and "Контакт: пробный номер" in told[-1]
    page = boss.get("/api/admin/sales").json()
    assert page["page"]["items"][0]["test"] is True and page["site"]["leads"] == page["site"]["runs"] == 0
    assert lead(pub, key, "phone", "+7 999 000-00-01").status_code == 200
    assert report(db).is_test is False
    assert "новая заявка с сайта" in told[-1]
    assert boss.get("/api/admin/sales").json()["site"]["leads"] == 1


@pytest.mark.parametrize("contact,marked", [(TEST, True), ("+7 999 000-00-01", False)])
def test_manual_lead_with_the_test_contact_is_marked_too(boss, db, prober, monkeypatch, contact, marked):  # noqa: F811
    monkeypatch.setenv("ECHO_SALES_WORKSPACE", "on")
    r = boss.post("/api/admin/sales", headers=H, json={"site": "manual.ru", "contact_kind": "phone", "source": "call",
                                                       "contact": contact, "asked": True})
    assert r.status_code == 201 and r.json()["test"] is marked and r.json()["page"] is None


def test_test_lead_is_not_credited_with_a_payment(boss, db, monkeypatch):  # noqa: F811
    from test_lead_credit import URL, assign, customer, link, payment

    monkeypatch.setenv("ECHO_SALES_WORKSPACE", "on")
    cid = customer(db)
    paid, rid = payment(db, cid), link(db, cid)
    shown = boss.get(URL).json()
    assert shown["total"] == 1
    version = shown["items"][0]["candidates"][0]["link_version"]
    db.execute(update(AuditReport).where(AuditReport.id == rid).values(is_test=True))
    db.commit()
    assert boss.get(URL).json()["total"] == 0
    assert assign(boss, paid, rid, expected=version).status_code == 404


def test_old_rows_are_not_test(db):
    """Прежний код строки пишет без новых колонок: значение ставит сама база."""
    from sqlalchemy import text

    db.execute(text("INSERT INTO audit_report (id, key_sha256, host, url, created_at) "
                    "VALUES (:i, :k, 'a.ru', 'https://a.ru', now())"), {"i": uuid.uuid4(), "k": uuid.uuid4().hex})
    db.commit()
    assert (report(db).is_test, report(db).page) == (False, None)


@pytest.mark.parametrize("version", [None, "", "off", "manual", "2026-12-28"])
def test_page_is_not_kept_without_a_dated_consent_that_names_it(version):
    assert audit_source.kept(version) is False
