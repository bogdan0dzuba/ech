"""Запросы Вебмастера двух наших сайтов в канале входа (#679): кому, что, когда обновляются и забираются."""
from datetime import date, timedelta

import pytest
from sqlalchemy import select, text, update
from test_content_input import counts_of, full, item_of, manifest_of, run, sha  # noqa: F401  full это фикстура

from echo_api import brief as brief_mod
from echo_api import queries_export as qe
from echo_api.models import Brief, Client, Connection, DeletionRequest, PlatformAuditLog, Site, SitePlan, WmQuery, now
from echo_api.webmaster_queries import generation, record_error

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


def given(db, manifest=None):
    item = item_of(run(db, manifest))
    return (item or {"files": {}})["files"].get(qe.NAME)


def journal(db):
    db.expire_all()
    return list(db.scalars(select(PlatformAuditLog).where(PlatformAuditLog.action == qe.ACTION)
                           .order_by(PlatformAuditLog.id)))


def lines(text):
    return [x for x in text.split("\n") if x and not x.startswith("#")]


def test_only_frequent_queries_with_honest_gaps(own, db):
    text = given(db)
    assert lines(text) == ["база компаний\t120\t3\t14.3", "поиск клиентов\t10\tнет данных\tнет данных"]
    assert text.startswith(qe.HEAD + "\n# fetched=%s\n# period=2026-11-23..2026-12-20\n" % now().date())
    [row] = journal(db)
    assert row.detail == {"sha": sha(text), "rows": 2, "host": OWN} and "база" not in str(row.detail)


@pytest.mark.parametrize("host, ok", [
    ("https:lida-ai.ru:443", True), ("https:www.echo-ai.tech:443", True), ("http:echo-ai.tech:80", True),
    ("https:shop.ru:443", False), ("https:blog.lida-ai.ru:443", False), ("https:lida-ai.ru.shop.ru:443", False),
    ("lida-ai.ru", False), ("", False), (None, False)])
def test_only_two_sites(host, ok):
    assert qe.own_site(host) is ok


def test_other_client_gives_nothing(own, db):
    put(db, own, host="https:shop.ru:443")
    assert given(db) is None and journal(db) == []


def test_personal_and_comment_like_queries_do_not_leave(own, db):
    bad = ["иванов иван иванович", "позвонить 79123456789", "# withdrawn=1", "почта a@example.org"]
    put(db, own, rows=[{"query": q, "shows": 50, "clicks": 1, "position": 5.0} for q in [*bad, "база компаний"]])
    text = given(db)
    assert lines(text) == ["база компаний\t50\t1\t5.0"] and "withdrawn" not in text


def test_repeat_waits_a_week_then_gives_fresh_numbers(own, db):
    item = item_of(run(db))
    have = manifest_of(item)
    assert item_of(run(db, have)) is None  # то же самое
    put(db, own, rows=[{**ROWS[0], "shows": 500}])
    assert item_of(run(db, have)) is None  # другие числа, но файлу меньше недели
    db.execute(update(PlatformAuditLog).where(PlatformAuditLog.action == qe.ACTION)
               .values(created_at=now() - qe.REFRESH - timedelta(minutes=1)))
    db.commit()
    assert lines(given(db, have)) == ["база компаний\t500\t3\t14.3"]


def test_lost_push_is_repeated_without_second_journal_row(own, db):
    first = item_of(run(db))
    rest = manifest_of(first, skip=(qe.NAME,))
    assert given(db, rest) == first["files"][qe.NAME] and len(journal(db)) == 1


def test_new_queries_do_not_cancel_plan_confirmation(own, db):
    from echo_api import strategy_service as svc
    item = item_of(run(db))
    run(db, manifest_of(item))
    run(db, manifest_of(item, skip=(qe.NAME,)))
    assert svc.last_plan_transfer(db, own).action == svc.PLAN_SEEN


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


@pytest.mark.parametrize("how", [
    "revoked", "needs_action", "switch", "old_ctl", "site", "other_own_site", "forbidden", "erased"])
def test_lost_permission_empties_the_file_once(own, db, monkeypatch, how):
    have = manifest_of(item_of(run(db)))
    lose(db, own, monkeypatch, how)
    assert given(db, have) == qe.WITHDRAWN and lines(qe.WITHDRAWN) == []
    assert journal(db)[-1].detail["rows"] == 0
    have = have.replace(have.split(qe.NAME + "\t")[1].split("\n")[0], sha(qe.WITHDRAWN))
    assert item_of(run(db, have)) is None
    assert given(db) is None  # файла нет: забирать нечего
    monkeypatch.setenv("ECHO_WM_QUERIES_EXPORT", "on")
    put(db, own)
    assert len(lines(given(db, have))) == 2  # доступ вернулся: ждать неделю не нужно


def test_refusal_after_a_long_failure_empties_the_file(own, db):
    have = manifest_of(item_of(run(db)))
    put(db, own, fetched=now() - timedelta(days=9), status="error", error="timeout")
    assert given(db, have) is None  # временный сбой
    put(db, own, fetched=now() - timedelta(days=9), status="error", error="forbidden")
    assert given(db, have) == qe.WITHDRAWN


def test_other_own_site_does_not_wait_a_week(own, db):
    have = manifest_of(item_of(run(db)))
    rows = [{"query": "другой сайт", "shows": 50, "clicks": 1, "position": 12.0}]
    put(db, own, host="https:echo-ai.tech:443", rows=rows)
    assert lines(given(db, have)) == ["другой сайт\t50\t1\t12.0"]


def block(db, cid, how):
    if how == "brief":
        db.execute(update(Brief).where(Brief.client_id == cid).values(approved_sha=None))
    elif how == "hold":
        db.execute(update(Client).where(Client.id == cid).values(status="suspended"))
    else:
        for plan in db.scalars(select(SitePlan).where(SitePlan.client_id == cid)):
            db.delete(plan)
    db.commit()


@pytest.mark.parametrize("how", ["switch", "forbidden", "not_found", "token_rejected", "erased"])
@pytest.mark.parametrize("why", ["brief", "hold", "pages"])
def test_withdrawal_reaches_a_client_the_channel_skips(own, db, monkeypatch, why, how):
    have = manifest_of(item_of(run(db)))
    block(db, own, why)
    assert item_of(run(db, have)) is None  # разрешение в силе: файл остается, нового не уходит
    if how == "switch":
        monkeypatch.setenv("ECHO_WM_QUERIES_EXPORT", "off")
    elif how == "erased":
        lose(db, own, monkeypatch, how)
    else:
        assert record_error(db, own, OWN, how, now(), issued=generation(db, own))
        db.commit()
    out = run(db, have)
    assert item_of(out)["files"] == {qe.NAME: qe.WITHDRAWN} and out["counts"]["file_queries_yandex"] == 1


def test_file_is_not_kept_forever_without_fresh_numbers(own, db):
    have = manifest_of(item_of(run(db)))
    put(db, own, fetched=now() - timedelta(days=50))
    assert item_of(run(db, have)) is None
    db.execute(update(PlatformAuditLog).where(PlatformAuditLog.action == qe.ACTION).values(created_at=now() - qe.KEEP))
    db.commit()
    assert given(db, have) == qe.WITHDRAWN


def test_failure_does_not_stop_the_channel(own, db):
    put(db, own, rows=[{"query": "без показов"}])
    out = run(db)
    assert "brief-public.md" in item_of(out)["files"] and out["counts"]["queries_error"] == 1 and journal(db) == []


def test_database_failure_does_not_stop_the_channel(own, db, monkeypatch):
    monkeypatch.setattr(qe, "pending", lambda session, *_: session.execute(text("select 1/0")))
    out = run(db)
    assert "brief-public.md" in item_of(out)["files"] and out["counts"]["queries_error"] == 1


def test_withdrawal_is_given_once_per_run(own, db):
    have = manifest_of(item_of(run(db)))
    put(db, own, yandex="needs_action")
    assert [set(i["files"]) for i in run(db, have)["items"]] == [{qe.NAME}]


@pytest.mark.parametrize("state", [{"fetched": now() - timedelta(days=8)}, {"status": "empty", "rows": None}])
def test_temporary_gap_keeps_the_file(own, db, state):
    have = manifest_of(item_of(run(db)))
    put(db, own, **state)
    assert item_of(run(db, have)) is None and len(journal(db)) == 1
    assert given(db) is None


def test_public_log_has_only_counter(own, db):
    assert counts_of(run(db))["file_queries_yandex"] == 1


# ---------- внешний клиент: маскированный список (#1773) ----------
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


def test_masked_list_is_not_sent_yet(outside, db):
    out = run(db)
    assert qe.NAME not in item_of(out)["files"] and "откос" not in str({
        k: v for k, v in item_of(out)["files"].items() if k != "brief-public.md"})
    assert journal(db) == []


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
    assert qe._identity(db, other.id, {}) == ["Чужой", "chuzhoi", "", "", "otkosy", "otkosy"]


def test_client_without_site_and_contacts(db):
    bare = Client(name="Пустой", slug="pustoi")
    db.add(bare)
    db.flush()
    assert qe._identity(db, bare.id, {}) == ["Пустой", "pustoi", "", ""]


def test_common_mail_service_is_not_a_name(outside, db):
    brief = db.get(Brief, outside)
    brief.data = {**brief.data, "contact_email": "info@inbox.ru"}
    db.commit()
    assert not {"mail", "inbox"} & set(qe._identity(db, outside, brief.data))
