"""Запросы Вебмастера (#679, #1773): с числами не уходят ни у кого, маскированный список и чем называют клиента."""
from datetime import date, timedelta

import pytest
from sqlalchemy import select, text, update
from test_content_input import full, item_of, run, sha  # noqa: F401  full это фикстура

from echo_api import brief as brief_mod
from echo_api import queries_export as qe
from echo_api.models import Brief, Client, Connection, DeletionRequest, PlatformAuditLog, Site, SitePlan, WmQuery, now

OWN = "https:lida-ai.ru:443"
ROWS = [{"query": "база компаний", "shows": 120, "clicks": 3, "position": 14.26},
        {"query": "поиск клиентов", "shows": 10, "clicks": None, "position": None},
        {"query": "редкая фраза", "shows": 9, "clicks": 0, "position": 30.0}]


def put(db, cid, rows=ROWS, host=OWN, fetched=None, status="ok", error=None, yandex="active"):
    db.expire_all()
    db.scalar(select(Site).where(Site.client_id == cid)).webmaster_host_id = host
    db.execute(update(Connection).where(Connection.client_id == cid, Connection.provider == "yandex")
               .values(status=yandex))
    old = db.get(WmQuery, cid)
    if old is not None:
        db.delete(old)
        db.flush()
    db.add(WmQuery(client_id=cid, host_id=host, status=status, error=error, dropped_pii=0, rows=rows,
                   period_from=date(2026, 11, 23), period_to=date(2026, 12, 20), fetched_at=fetched or now(),
                   attempted_at=now()))
    db.commit()


@pytest.fixture
def own(full, db, monkeypatch):  # noqa: F811
    monkeypatch.setenv("ECHO_WM_QUERIES_EXPORT", "on")
    _boss, cid = full
    if db.scalar(select(Connection).where(Connection.client_id == cid, Connection.provider == "yandex")) is None:
        db.add(Connection(client_id=cid, provider="yandex", status="active"))
        db.commit()
    put(db, cid)
    return cid


def journal(db):
    db.expire_all()
    return list(db.scalars(select(PlatformAuditLog).where(PlatformAuditLog.action == qe.ACTION)
                           .order_by(PlatformAuditLog.id)))


def left(sha_of="a" * 64):
    """Файл с числами, который лежит в ech-content с прежних времен."""
    return "shop-ru\t%s\t%s\n" % (qe.NAME, sha_of)


def test_numbers_do_not_leave_for_our_sites_either(own, db):
    """Решение 1853: Лида и Echo AI тоже только через маску, даже когда передача включена."""
    files = item_of(run(db))["files"]
    assert qe.NAME not in files and journal(db) == []
    assert not {"120", "14.3", "14.26"} & set("\n".join(files.values()).split())


def lose(db, cid, monkeypatch, how):
    if how in ("revoked", "needs_action"):
        put(db, cid, yandex=how)
    elif how == "switch":
        monkeypatch.setenv("ECHO_WM_QUERIES_EXPORT", "off")
    elif how == "old_ctl":
        monkeypatch.delenv("ECHO_WM_QUERIES_EXPORT")
    elif how == "site":
        put(db, cid, host="https:shop.ru:443")
    elif how == "other_own_site":
        put(db, cid, host="https:echo-ai.tech:443", status="empty", rows=None)
    elif how == "forbidden":
        put(db, cid, status="error", error="forbidden")
    else:
        db.delete(db.get(WmQuery, cid))
        db.commit()


def block(db, cid, how):
    if how == "brief":
        db.execute(update(Brief).where(Brief.client_id == cid).values(approved_sha=None))
    elif how == "hold":
        db.execute(update(Client).where(Client.id == cid).values(status="suspended"))
    else:
        for plan in db.scalars(select(SitePlan).where(SitePlan.client_id == cid)):
            db.delete(plan)
    db.commit()


@pytest.mark.parametrize("why", [None, "brief", "hold", "pages", "switch"])
def test_old_file_with_numbers_is_emptied_once(own, db, monkeypatch, why):
    run(db)  # папка его: канал уже выдавал файлы
    if why == "switch":
        monkeypatch.setenv("ECHO_WM_QUERIES_EXPORT", "off")
    elif why:
        block(db, own, why)
    out = run(db, left())
    assert item_of(out)["files"][qe.NAME] == qe.WITHDRAWN and out["counts"]["file_queries_yandex"] == 1
    assert [r.detail["rows"] for r in journal(db)] == [0]
    again = item_of(run(db, left(sha(qe.WITHDRAWN)))) or {"files": {}}
    assert qe.NAME not in again["files"] and len(journal(db)) == 1


def test_database_failure_does_not_stop_the_channel(own, db, monkeypatch):
    monkeypatch.setattr(qe, "pending", lambda session, *_: session.execute(text("select 1/0")))
    out = run(db)
    assert "brief-public.md" in item_of(out)["files"] and out["counts"]["queries_error"] == 1


# ---------- маскированный список (#1773) ----------
SHOP = "https:www.kedr-okna.ru:443"
COMMON = ["вакуумный замер", "откосы цена", "тонировка стекла"]


@pytest.fixture
def outside(own, db):
    """Внешний клиент с одобренной анкетой; в снимке общие фразы и фразы с его данными."""
    db.expire_all()
    row = db.get(Brief, own)
    row.data = {**row.data, "services": "откосы, тонировка стекла, вакуумный замер, кедр"}
    db.get(Client, own).name = "Кедр"
    db.flush()
    row.approved_sha = brief_mod.public_state(db, own, row)["full_sha"]
    db.commit()
    theirs = ["кедр откосы", "откосы иван петров", "откосы kedr", "откосы 89171234567", "откосы казань"]
    put(db, own, host=SHOP, rows=[{"query": q, "shows": 5000, "clicks": 77, "position": 23.4} for q in COMMON + theirs])
    return own


def test_masked_list_has_only_common_phrases(outside, db):
    assert qe.masked(db, outside) == COMMON


@pytest.mark.parametrize("how", ["revoked", "needs_action", "switch", "old_ctl", "site", "forbidden", "erased", "stale",
                                 "not_approved", "changed", "found_personal", "deletion"])
def test_masked_list_is_empty_without_permission(outside, db, monkeypatch, how):
    assert qe.masked(db, outside)
    brief, snap = db.get(Brief, outside), db.get(WmQuery, outside)
    link = db.scalar(select(Connection).where(Connection.client_id == outside, Connection.provider == "yandex"))
    if how in ("revoked", "needs_action"):
        link.status = how
        google = db.scalar(select(Connection).where(Connection.client_id == outside, Connection.provider == "google"))
        if google is None:
            db.add(Connection(client_id=outside, provider="google", provider_uid="g", status="active"))
        db.execute(update(Connection).where(Connection.provider == "google").values(status="active"))
    elif how in ("switch", "old_ctl"):
        monkeypatch.setenv("ECHO_WM_QUERIES_EXPORT", "off")
        if how == "old_ctl":
            monkeypatch.delenv("ECHO_WM_QUERIES_EXPORT")
    elif how == "forbidden":
        snap.status, snap.error = "error", "forbidden"
    elif how == "erased":
        db.delete(snap)
    elif how == "site":
        db.scalar(select(Site).where(Site.client_id == outside)).webmaster_host_id = "https:drugoi.ru:443"
    elif how == "stale":
        snap.fetched_at = now() - timedelta(days=8)
    elif how == "not_approved":
        brief.approved_sha = None
    elif how == "changed":
        brief.data = {**brief.data, "topic": "окна"}
    elif how == "found_personal":
        brief.data = {**brief.data, "topic": "перевод на карту 4276 1234 5678 9014"}
        brief.approved_sha = brief_mod.public_state(db, outside, brief)["full_sha"]
    elif how == "deletion":
        db.add(DeletionRequest(client_id=outside, client_ref=str(outside), status="new"))
    db.commit()
    assert qe.masked(db, outside) == []


@pytest.mark.parametrize("host", [
    "https:откосы.рф:443", "https:shop.otkosy.ru:443", "https:xn--j1ahbmc1d.xn--p1ai:443"])
def test_site_name_is_the_client_name_too(outside, db, host):
    put(db, outside, host=host, rows=[{"query": q, "shows": 50, "clicks": 1, "position": 23.4}
                                      for q in [*COMMON, "замер", "стекла"]])
    assert "откосы цена" not in qe.masked(db, outside)


@pytest.mark.parametrize("where", ["contact_name", "contact_email", "mail_domain", "url", "slug"])
def test_everything_the_client_is_called_by_is_a_name(outside, db, where):
    brief = db.get(Brief, outside)
    if where == "url":
        db.scalar(select(Site).where(Site.client_id == outside)).url = "https://otkosy.example"
    elif where == "slug":
        db.get(Client, outside).slug = "otkosy"
    elif where == "contact_name":
        brief.data = {**brief.data, where: "Откос"}
    else:
        mail = "otkosy@mail.ru" if where == "contact_email" else "info@otkosy.example"
        brief.data = {**brief.data, "contact_email": mail}
    db.flush()
    brief.approved_sha = brief_mod.public_state(db, outside, brief)["full_sha"]
    db.commit()
    rows = [{"query": q, "shows": 50, "clicks": 1, "position": 23.4} for q in [*COMMON, "замер", "стекла"]]
    put(db, outside, host=SHOP, rows=rows)
    assert qe.masked(db, outside) == ["вакуумный замер", "замер", "стекла", "тонировка стекла"]


def test_other_client_does_not_change_the_list(outside, db):
    other = Client(name="Чужой", slug="chuzhoi")
    db.add(other)
    db.flush()
    db.add(Site(client_id=other.id, url="https://otkosy.example", webmaster_host_id="https:otkosy.example:443"))
    db.add(Connection(client_id=other.id, provider="yandex", provider_uid="y", status="revoked"))
    db.flush()
    put(db, outside, host=SHOP, rows=[{"query": q, "shows": 50, "clicks": 1, "position": 23.4} for q in COMMON])
    assert qe.masked(db, outside) == COMMON and qe.masked(db, other.id) == []
    assert qe.identity(db, other.id, {}) == ["Чужой", "chuzhoi", "", "", "otkosy", "otkosy"]


def test_client_without_site_and_contacts(db):
    bare = Client(name="Пустой", slug="pustoi")
    db.add(bare)
    db.flush()
    assert qe.identity(db, bare.id, {}) == ["Пустой", "pustoi", "", ""]


def test_common_mail_service_is_not_a_name(outside, db):
    brief = db.get(Brief, outside)
    brief.data = {**brief.data, "contact_email": "info@inbox.ru"}
    db.commit()
    assert not {"mail", "inbox"} & set(qe.identity(db, outside, brief.data))
