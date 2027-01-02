"""Публикатор после восстановления базы (Issue #373, A-DR-01 отчета аудита Astra, решение 86).

Сценарий Т4 отчета: копия базы снята, когда статья была pending; после копии площадка приняла пост; база
восстановлена из копии. Без защиты публикатор выпускал второй пост (`posts 2 keys 1 reconciles 0`). Здесь Т4 дважды:
имитацией в той же базе (строки возвращаются к копии, опознание базы как у копии из другой базы) и настоящим
pg_dump/pg_restore в новую базу (если клиент pg_dump не старше сервера и роль может создавать базы).
Площадка поддельная (test_publisher), данные синтетические.
"""
import os
import shutil
import subprocess
import sys
import uuid
from datetime import timedelta

import pytest
from sqlalchemy import create_engine, select, text
from sqlalchemy.orm import sessionmaker
from test_publisher import (
    SECRET,
    T0,
    Alerts,
    FakeChannel,
    FakeClock,
    Platform,
    Source,
    imp,
    make_client,
    make_user,
    new_article,
    pub,
    publisher,
    sha,
    variant,
)

from echo_api.database import session_factory
from echo_api.models import AuditLog, Publication, PublisherGuard
from echo_api.publish_pace import MSK
from echo_api.publishing import __main__ as cli
from echo_api.publishing import content as c
from echo_api.publishing import publisher as pubmod
from echo_api.publishing import restore_guard as rg
from echo_api.publishing.base import fit_target
from echo_api.publishing.publisher import HOLD_REASONS, MAX_RECONCILE_ERRORS, Publisher, utcnow


def guard(db) -> PublisherGuard:
    db.expire_all()
    return db.get(PublisherGuard, 1)


def snapshot(db) -> dict:
    """«Копия базы» для имитации: строки публикаций и опознания как в pg_dump."""
    return {t: [dict(r) for r in db.execute(text("SELECT * FROM %s" % t)).mappings()]
            for t in ("publication", "publisher_guard")}


def restore(db, snap: dict, identity: str = "copy-of-another-db:1") -> None:
    """Вернуть строки к копии. identity: опознание, которое лежит в копии (база, где ее сняли). Восстановление по
    BACKUP.md идет в новую базу, поэтому оно всегда отличается от опознания текущей базы."""
    for t in ("publication", "publisher_guard"):
        db.execute(text("DELETE FROM %s" % t))
        for row in snap[t]:
            cols = ", ".join(row)
            db.execute(text("INSERT INTO %s (%s) VALUES (%s)" % (t, cols, ", ".join(":" + k for k in row))), row)
    db.execute(text("UPDATE publisher_guard SET db_identity = :i"), {"i": identity})
    db.commit()


def imported(db, at, sources=("release", "ext")) -> None:
    """Полный импорт источников, начатый в `at` (как его записывает import-release, Issue #622)."""
    for source in sources:
        rg.record_import(db, source, sha="a" * 40, commit_time=1765000000 if source == "ext" else None, missing=0,
                         rc=0, started_at=at, finished_at=at)
    db.commit()


class Counts:
    def __init__(self):
        self.counts = {}

    def add(self, name, n=1):
        self.counts[name] = self.counts.get(name, 0) + n


def site(plat, **kw):
    return Source(site=FakeChannel(plat, **kw))


# ---------- Т4 ----------

def test_t4_restored_pending_is_reconciled_not_republished(db):
    cid = make_client(db)
    plat, alerts = Platform(), Alerts()
    clock = FakeClock(T0 - timedelta(hours=1))
    publisher(site(plat), clock, alerts).run_once()  # обычный запуск до копии: время запуска попадает в копию
    aid = new_article(db, cid)
    snap = snapshot(db)  # копия: статья согласована, строка pending
    clock.advance(hours=1)
    publisher(site(plat), clock, alerts).run_once()
    assert plat.count() == 1 and pub(db, aid).status == "published"

    restore(db, snap)  # авария, восстановление копии: строка снова pending без истории попытки
    assert pub(db, aid).status == "pending" and not pub(db, aid).restore_check
    clock.advance(hours=25)
    ch = FakeChannel(plat)
    report = publisher(Source(site=ch), clock, alerts).run_once()
    p = pub(db, aid)
    assert plat.count() == 1 and plat.calls == 1, "повтор Т4 должен дать один пост"
    assert ch.reconciles == 1 and report.counts["restore_found"] == 1 and report.counts["restore_hold"] == 1
    assert p.status == "published" and p.last_reason == "restore_found" and not p.restore_check
    assert p.external_id == "1" and p.url == "https://kuhni.ru/kak-vybrat/"
    g = guard(db)
    assert g.hold_since == clock() and g.hold_reason == "db_identity_changed"
    assert g.window_from == T0 - timedelta(hours=1), "окно начинается с последнего запуска, записанного в копии"
    assert g.db_identity == rg.db_identity(db) and not g.alert_pending
    assert any("Отправка запрещена" in a for a in alerts) and any("сверка нашла пост" in a for a in alerts)

    # запрет держится до решения человека; после снятия второго поста тоже нет
    clock.advance(hours=1)
    publisher(site(plat), clock, alerts).run_once()
    assert guard(db).hold_since is not None
    imported(db, clock())  # снятие только после полного импорта обоих источников (Issue #622)
    assert rg.release(db, clock(), user_id=None, note="посты за окно сверены вручную", confirmed=True)
    db.commit()
    publisher(site(plat), clock, alerts).run_once()
    assert plat.count() == 1 and plat.calls == 1


def test_lock_lost_during_restore_reconcile_stops_further_requests(db, monkeypatch):
    """Стык PR 312 и решения 86: блокировка запуска пропала после первой сверки окна, вторая строка не сверяется."""
    cid = make_client(db, internal=True)
    plat, alerts = Platform(), Alerts()
    clock = FakeClock(T0 - timedelta(hours=1))
    publisher(site(plat), clock, alerts).run_once()
    a1 = new_article(db, cid, slug="pervaya")
    a2 = new_article(db, cid, slug="vtoraya")
    snap = snapshot(db)
    clock.advance(hours=1)
    publisher(site(plat), clock, alerts).run_once()
    assert plat.count() == 2
    restore(db, snap)
    clock.advance(hours=25)
    ch = FakeChannel(plat)
    monkeypatch.setattr(pubmod, "_run_lock_held", lambda conn: ch.reconciles == 0)  # пропала после первой сверки
    report = publisher(Source(site=ch), clock, alerts).run_once()
    assert ch.reconciles == 1 and report.counts.get("run_lock_lost") == 1
    assert plat.count() == 2 and plat.calls == 2, "второго поста нет"
    rows = sorted([pub(db, a1).restore_check, pub(db, a2).restore_check])
    assert rows == [False, True], "одна строка сверена, вторая ждет следующего запуска"


def _dump_tools():
    """pg_dump и pg_restore не старше сервера и право CREATEDB у роли тестов; иначе тест пропускается."""
    url = os.environ.get("DATABASE_URL", "").replace("postgresql+psycopg://", "postgresql://")
    if not url or not shutil.which("pg_dump") or not shutil.which("pg_restore"):
        return None
    out = subprocess.run(["pg_dump", "--version"], capture_output=True, text=True).stdout
    try:
        client_major = int(out.split()[-1].split(".")[0])
    except (IndexError, ValueError):
        return None
    return url, client_major


def test_t4_with_real_pg_dump_and_restore_into_new_database(db):
    tools = _dump_tools()
    if tools is None:
        pytest.skip("нет pg_dump/pg_restore")
    url, client_major = tools
    server_major = int(db.execute(text("SHOW server_version_num")).scalar()) // 10000
    can_create = db.execute(text("SELECT rolcreatedb OR rolsuper FROM pg_roles WHERE rolname = current_user")).scalar()
    if client_major < server_major or not can_create:
        pytest.skip("pg_dump %d старше сервера %d нет или роль не создает базы" % (client_major, server_major))

    cid = make_client(db)
    plat, alerts = Platform(), Alerts()
    clock = FakeClock(T0 - timedelta(hours=1))
    publisher(site(plat), clock, alerts).run_once()
    aid = new_article(db, cid)
    dump = "/tmp/echo-t4-%s.dump" % uuid.uuid4().hex
    name = "echo_t4_%s" % uuid.uuid4().hex[:12]
    subprocess.run(["pg_dump", "-Fc", "-f", dump, "--dbname", url], check=True)
    try:
        clock.advance(hours=1)
        publisher(site(plat), clock, alerts).run_once()
        assert plat.count() == 1
        db.execute(text("COMMIT"))
        db.connection().connection.driver_connection.autocommit = True
        db.execute(text('CREATE DATABASE "%s"' % name))
        db.connection().connection.driver_connection.autocommit = False
        base, _, _ = url.rpartition("/")
        subprocess.run(["pg_restore", "--no-owner", "--exit-on-error", "--dbname", "%s/%s" % (base, name), dump],
                       check=True)
        engine = create_engine("%s/%s" % (base.replace("postgresql://", "postgresql+psycopg://"), name))
        try:
            factory = sessionmaker(bind=engine, expire_on_commit=False)
            clock.advance(hours=25)
            ch = FakeChannel(plat)
            report = Publisher(factory, Source(site=ch), alerts, secret=SECRET, clock=clock).run_once()
            with factory() as rdb:
                p = rdb.scalar(select(Publication).where(Publication.article_id == aid))
                g = rdb.get(PublisherGuard, 1)
                assert p.status == "published" and p.last_reason == "restore_found"
                assert g.hold_reason == "db_identity_changed" and g.hold_since is not None
            assert plat.count() == 1 and plat.calls == 1 and ch.reconciles == 1, "повтор Т4 должен дать один пост"
            assert report.counts["restore_found"] == 1
        finally:
            engine.dispose()
    finally:
        os.unlink(dump)
        db.rollback()
        db.connection().connection.driver_connection.autocommit = True
        db.execute(text('DROP DATABASE IF EXISTS "%s" WITH (FORCE)' % name))
        db.connection().connection.driver_connection.autocommit = False


def test_without_guard_the_same_restore_would_post_twice(db):
    """Контроль: опознание совпало (база та же) и запрет не включен: сверки нет, это и есть разрыв A-DR-01.
    Поэтому процедура BACKUP.md для восстановления без смены базы велит включить запрет вручную (restore-hold)."""
    cid = make_client(db)
    plat = Platform()
    clock = FakeClock()
    aid = new_article(db, cid)
    snap = snapshot(db)
    publisher(site(plat), clock).run_once()
    restore(db, snap, identity=rg.db_identity(db))
    clock.advance(hours=25)
    publisher(site(plat), clock).run_once()
    assert plat.count() == 2 and pub(db, aid).status == "published"


def test_manual_hold_closes_in_place_restore(db, capsys):
    cid = make_client(db)
    plat = Platform()
    clock = FakeClock()
    aid = new_article(db, cid)
    snap = snapshot(db)
    publisher(site(plat), clock).run_once()
    restore(db, snap, identity=rg.db_identity(db))
    clock.advance(hours=25)
    assert cli.main(["restore-hold", "--since", (T0 - timedelta(minutes=5)).isoformat()]) == 0
    assert "restore_hold yes marked 1" in capsys.readouterr().out
    publisher(site(plat), clock).run_once()
    assert plat.count() == 1 and pub(db, aid).status == "published" and guard(db).hold_reason == "manual"
    assert cli.main(["status"]) == 0
    out = capsys.readouterr().out
    assert "restore_hold yes reason=manual" in out and "restore_check 0" in out


# ---------- запрет и пометки ----------

def test_identity_change_holds_marks_queue_and_sends_nothing(db):
    cid = make_client(db, internal=True)
    a1 = new_article(db, cid, slug="a1")
    a2 = new_article(db, cid, slug="a2")
    db.execute(text("UPDATE publisher_guard SET db_identity = 'x:1', last_run_at = :t"), {"t": T0 - timedelta(hours=3)})
    db.commit()
    plat, alerts = Platform(), Alerts()
    clock = FakeClock()
    rep = publisher(site(plat), clock, alerts).run_once()
    # сверка рано (окно моложе 10 минут нет: окно с T0-3ч), обе не найдены: пометка снята, но отправки нет
    assert rep.counts["restore_not_found"] == 2 and plat.calls == 0 and rep.counts["claimed"] == 0
    assert pub(db, a1).status == "pending" and not pub(db, a1).restore_check
    assert [a for a in alerts if "Отправка запрещена" in a] and len(alerts) == 1
    publisher(site(plat), clock, alerts).run_once()
    assert plat.calls == 0 and len(alerts) == 1, "оповещение о запрете один раз"
    rows = db.scalars(select(AuditLog.action).where(AuditLog.action == "publication_restore_check")).all()
    assert rows == ["publication_restore_check"]
    imported(db, clock())  # снятие только после полного импорта обоих источников (Issue #622)
    assert rg.release(db, clock(), user_id=None, note="проверено по BACKUP.md", confirmed=True)
    db.commit()
    publisher(site(plat), clock, alerts).run_once()
    assert plat.count() == 2 and pub(db, a2).status == "published"


def test_missing_guard_row_holds(db):
    cid = make_client(db)
    new_article(db, cid)
    db.execute(text("DELETE FROM publisher_guard"))
    db.commit()
    plat = Platform()
    clock = FakeClock()
    rep = publisher(site(plat), clock).run_once()
    g = guard(db)
    assert g.hold_reason == "guard_missing" and g.window_from == T0 - rg.FALLBACK_WINDOW
    assert plat.calls == 0 and rep.counts["restore_hold"] == 1


def test_restored_publishing_row_goes_unknown_and_reconciles(db):
    """Строка publishing в копии (вызов шел в момент копии): старая отметка живости, обычный разбор зависших."""
    cid = make_client(db)
    aid = new_article(db, cid)
    plat = Platform()
    clock = FakeClock()
    plat.add(pub(db, aid).idempotency_key)  # пост вышел
    db.execute(text("UPDATE publication SET status = 'publishing', attempt_id = gen_random_uuid(), "
                    "attempt_started_at = :t, heartbeat_at = :t"), {"t": T0 - timedelta(hours=2)})
    db.execute(text("UPDATE publisher_guard SET db_identity = 'x:1'"))
    db.commit()
    publisher(site(plat), clock).run_once()
    assert pub(db, aid).status == "unknown"
    clock.advance(minutes=11)
    publisher(site(plat), clock).run_once()
    assert pub(db, aid).status == "published" and plat.count() == 1 and plat.calls == 0


@pytest.mark.parametrize("case", ["no_auto", "ambiguous", "target"])
def test_unreliable_reconcile_goes_to_human_and_never_posts(db, case):
    cid = make_client(db)
    aid = new_article(db, cid)
    if case == "target":
        db.execute(text("UPDATE publication SET target = 'old.kuhni.ru'"))
    db.execute(text("UPDATE publisher_guard SET db_identity = 'x:1', last_run_at = :t"), {"t": T0 - timedelta(hours=1)})
    db.commit()
    plat = Platform()
    if case == "ambiguous":
        plat.similar = True
    ch = FakeChannel(plat, auto=(case != "no_auto"))
    clock = FakeClock()
    rep = publisher(Source(site=ch), clock).run_once()
    p = pub(db, aid)
    assert p.status == "unknown" and p.needs_human and p.maybe_posted and not p.restore_check
    assert p.last_reason.startswith("restore_window") and rep.counts["restore_needs_human"] == 1
    assert ch.reconciles == (1 if case == "ambiguous" else 0)
    imported(db, clock())  # снятие только после полного импорта обоих источников (Issue #622)
    assert rg.release(db, clock(), user_id=None, note="проверено по BACKUP.md", confirmed=True)
    db.commit()
    clock.advance(hours=2)
    publisher(Source(site=ch), clock).run_once()
    assert plat.calls == 0 and pub(db, aid).status == "unknown", "без решения человека не публикуется"
    uid = make_user(db)
    assert c.resolve_unknown(db, cid, p.id, "failed", user_id=uid, role="admin", now=clock())


def test_reconcile_errors_back_off_then_human(db):
    cid = make_client(db)
    aid = new_article(db, cid)
    db.execute(text("UPDATE publisher_guard SET db_identity = 'x:1', last_run_at = :t"), {"t": T0 - timedelta(hours=1)})
    db.commit()
    plat = Platform()
    plat.reconcile_error = True
    clock = FakeClock()
    for _ in range(MAX_RECONCILE_ERRORS - 1):
        publisher(site(plat), clock).run_once()
        p = pub(db, aid)
        assert p.status == "pending" and p.restore_check and p.last_reason.startswith("restore_reconcile")
        clock.advance(minutes=31)
    publisher(site(plat), clock).run_once()
    p = pub(db, aid)
    assert p.status == "unknown" and p.needs_human and "reconcile_failing" in p.last_reason and plat.calls == 0


def test_long_target_is_compared_in_stored_form(db):
    """Стык PR 393 (fit_target) и решения 86: длинная площадка хранится хешем, сверка окна сравнивает тот же вид."""
    long_target = "wordpress:client.example/" + "b" * 300
    cid = make_client(db)
    aid = new_article(db, cid)
    db.execute(text("UPDATE publication SET target = :t WHERE article_id = :a"),
               {"t": fit_target(long_target), "a": aid})
    db.execute(text("UPDATE publisher_guard SET db_identity = 'x:1', last_run_at = :t"), {"t": T0 - timedelta(hours=1)})
    db.commit()
    plat = Platform()
    ch = FakeChannel(plat, target=long_target)
    publisher(Source(site=ch), FakeClock()).run_once()
    p = pub(db, aid)
    assert ch.reconciles == 1 and plat.calls == 0
    assert p.status == "pending" and not p.restore_check and not p.needs_human


def test_too_early_reconcile_waits(db):
    cid = make_client(db)
    aid = new_article(db, cid)
    clock = FakeClock()
    rg.hold(db, clock(), window_from=clock() - timedelta(minutes=2))
    db.commit()
    plat = Platform()
    rep = publisher(site(plat), clock).run_once()
    p = pub(db, aid)
    assert rep.counts["restore_reconcile_too_early"] == 1 and p.restore_check
    assert p.reconcile_after == clock() + timedelta(minutes=9)
    clock.advance(minutes=9)
    publisher(site(plat), clock).run_once()
    assert not pub(db, aid).restore_check and plat.calls == 0


def test_release_keeps_unchecked_rows_out_of_claims(db):
    """Снятие запрета не снимает пометки: строка без итога сверки не захватывается, сначала сверка, потом отправка."""
    cid = make_client(db)
    aid = new_article(db, cid)
    clock = FakeClock()
    rg.hold(db, clock(), window_from=clock() - timedelta(hours=1))
    imported(db, clock())  # снятие только после полного импорта обоих источников (Issue #622)
    assert rg.release(db, clock(), user_id=None, note="проверено по BACKUP.md", confirmed=True)
    db.commit()
    assert pub(db, aid).restore_check
    plat = Platform()
    ch = FakeChannel(plat)
    pb = publisher(Source(site=ch), clock)
    rep = Counts()
    assert pb.claim(cid, {"site": ch}, rep) is None and ch.reconciles == 0
    pb.run_once()
    assert ch.reconciles == 1 and plat.count() == 1 and pub(db, aid).status == "published"


def test_failed_rows_marked_and_checked_after_human_retry(db):
    cid = make_client(db)
    aid = new_article(db, cid)
    db.execute(text("UPDATE publication SET status = 'failed', last_reason = 'Rejected: 401'"))
    db.commit()
    plat = Platform()
    plat.add(pub(db, aid).idempotency_key)  # после копии человек повторил, пост вышел; база это потеряла
    clock = FakeClock()
    rg.hold(db, clock(), window_from=clock() - timedelta(hours=3))
    db.commit()
    assert pub(db, aid).restore_check
    uid = make_user(db)
    assert c.retry_failed(db, cid, pub(db, aid).id, user_id=uid, role="admin", now=clock())
    db.commit()
    imported(db, clock())  # снятие только после полного импорта обоих источников (Issue #622)
    assert rg.release(db, clock(), user_id=uid, note="проверено по BACKUP.md", confirmed=True)
    db.commit()
    publisher(site(plat), clock).run_once()
    assert plat.count() == 1 and plat.calls == 0 and pub(db, aid).status == "published"


def test_import_during_hold_marks_new_rows(db):
    cid = make_client(db)
    r = imp(db, cid, slug="a1", variants=[variant("vk")])
    clock = FakeClock()
    rg.hold(db, clock(), window_from=clock() - timedelta(hours=1))
    db.commit()
    # vk ручной: ждет итога по сайту (test_restore_manual_rows.py)
    assert pub(db, r.article_id).restore_check and pub(db, r.article_id, "vk").restore_check
    r2 = imp(db, cid, slug="a2", variants=[variant("tg")])
    assert pub(db, r2.article_id).restore_check and pub(db, r2.article_id, "tg").restore_check
    imported(db, clock())  # снятие только после полного импорта обоих источников (Issue #622)
    assert rg.release(db, clock(), user_id=None, note="проверено по BACKUP.md", confirmed=True)
    db.commit()
    # после снятия помечаются только строки статей, которые могли выйти до аварии: дата не позже снятия или ее нет
    later = clock() + timedelta(seconds=1)
    for slug, date, marked in (("a3", later, False), ("a4", clock(), True), ("a5", None, True)):
        r = c.import_article(db, cid, c.ImportedArticle(
            slug=slug, title="Заголовок %s" % slug, html="<p>x</p>", content_sha256=sha(slug), merge_sha="b" * 40,
            variants=(variant("tg", body="Анонс %s {{article_url}}" % slug),), publish_after=date), now=clock())
        db.commit()
        assert pub(db, r.article_id).restore_check is marked, slug
        assert pub(db, r.article_id, "tg").restore_check is marked, slug


def test_hold_blocks_claim_inside_transaction(db):
    cid = make_client(db)
    new_article(db, cid)
    plat = Platform()
    ch = FakeChannel(plat)
    clock = FakeClock()
    pb = publisher(Source(site=ch), clock)
    rg.hold(db, clock(), window_from=clock() - timedelta(hours=1))
    db.execute(text("UPDATE publication SET restore_check = false"))  # даже без пометки строк
    db.commit()

    rep = Counts()
    assert pb.claim(cid, {"site": ch}, rep) is None and rep.counts == {"restore_hold_claim": 1}


def test_release_rules(db):
    clock = FakeClock()
    with pytest.raises(rg.GuardError):
        rg.release(db, clock(), user_id=None, note="проверено по BACKUP.md", confirmed=False)
    with pytest.raises(rg.GuardError):
        rg.release(db, clock(), user_id=None, note="ок", confirmed=True)
    assert not rg.release(db, clock(), user_id=None, note="проверено по BACKUP.md", confirmed=True)  # запрета нет
    with pytest.raises(rg.GuardError):
        rg.hold(db, clock(), window_from=clock() + timedelta(minutes=1))
    with pytest.raises(rg.GuardError):
        rg.hold(db, clock(), window_from=clock().replace(tzinfo=None))
    db.rollback()
    rg.hold(db, clock(), window_from=clock() - timedelta(hours=2))
    rg.hold(db, clock() + timedelta(minutes=5), window_from=clock() - timedelta(hours=5))
    rg.hold(db, clock() + timedelta(minutes=6), window_from=clock() - timedelta(hours=1))
    g = guard(db)
    assert g.window_from == clock() - timedelta(hours=5), "окно только расширяется"
    assert g.hold_since == clock() + timedelta(minutes=6), "начало запрета переносится на новое включение (С3)"
    assert cli.main(["restore-hold", "--since", "вчера"]) == 2


# ---------- админка ----------

def test_admin_routes(db, web, gw, monkeypatch):
    from helpers import ORIGIN, sign_in

    from echo_api.admin_routes import guarded
    from echo_api.main import app
    from echo_api.models import PlatformAuditLog

    assert not [p for p in guarded(app) if "/publisher" in p]
    monkeypatch.setenv("ECHO_SUPERADMIN_YANDEX_LOGIN", "ivan")
    sign_in(web)
    h = {"Origin": ORIGIN}
    r = web.get("/api/admin/publisher/guard", headers=h)
    assert r.status_code == 200 and r.json()["held"] is False
    assert r.json()["missing_imports"] == [], "запрета нет: импорт для снятия не нужен"
    r = web.post("/api/admin/publisher/guard/release", json={"note": "проверено по BACKUP.md", "confirmed": True},
                 headers=h)
    assert r.status_code == 409
    for bad in ("2126-12-01T00:00:00+00:00", "2026-12-01T00:00:00"):  # в будущем и без пояса: код отказа читает экран
        r = web.post("/api/admin/publisher/guard/hold", json={"window_from": bad}, headers=h)
        assert r.status_code == 400 and r.json()["code"] == "bad_window"
    assert web.get("/api/admin/publisher/guard", headers=h).json()["held"] is False, "отказ запрета не включает"
    r = web.post("/api/admin/publisher/guard/hold", json={"window_from": "2026-12-01T00:00:00+00:00"}, headers=h)
    assert r.status_code == 200 and r.json()["held"] is True and r.json()["hold_reason"] == "manual"
    assert r.json()["missing_imports"] == ["release", "ext"] and r.json()["imports"] == {"release": None, "ext": None}
    r = web.post("/api/admin/publisher/guard/release", json={"note": "проверено", "confirmed": False}, headers=h)
    assert r.status_code == 400 and r.json()["code"] == "not_confirmed"
    r = web.post("/api/admin/publisher/guard/release", json={"note": "\u200b проверка \u200b", "confirmed": True},
                 headers=h)
    assert r.status_code == 400 and r.json()["code"] == "note_short"
    # без импорта после включения запрета снять нельзя (Issue #622); без ech-content только явно и если его импортов нет
    r = web.post("/api/admin/publisher/guard/release", json={"note": "посты за окно проверены", "confirmed": True},
                 headers=h)
    assert r.status_code == 400 and "импорт" in r.json()["detail"] and r.json()["code"] == "import_needed"
    hold_since = guard(db).hold_since
    imported(db, hold_since, ("release",))
    r = web.get("/api/admin/publisher/guard", headers=h)
    assert r.json()["missing_imports"] == ["ext"] and r.json()["imports"]["release"]["sha"] == "a" * 40
    r = web.post("/api/admin/publisher/guard/release", json={"note": "посты за окно проверены", "confirmed": True,
                                                            "without_ext": "yes"}, headers=h)
    assert r.status_code == 422, "without_ext только логическое"
    r = web.post("/api/admin/publisher/guard/release", json={"note": "посты за окно проверены", "confirmed": True,
                                                            "without_ext": True}, headers=h)
    assert r.status_code == 200 and r.json()["held"] is False and r.json()["release_note"] == "посты за окно проверены"
    db.expire_all()
    acts = db.scalars(select(PlatformAuditLog.action).order_by(PlatformAuditLog.id)).all()
    assert "publisher_hold" in acts and "publisher_release" in acts
    detail = db.scalar(select(PlatformAuditLog.detail).where(PlatformAuditLog.action == "publisher_release"))
    assert detail["without_ext"] is True, "снятие без ech-content видно в журнале"
    # давняя сессия: изменения доступны (решение 1312)
    db.execute(text("UPDATE user_session SET created_at = now() - interval '2 hours'"))
    db.commit()
    r = web.post("/api/admin/publisher/guard/hold", json={"window_from": "2026-12-01T00:00:00+00:00"}, headers=h)
    assert r.status_code == 200


# ---------- находки приемки «сломай» PR 399 ----------

def test_a2_import_started_before_hold_is_marked_after_commit(db):
    """Импорт прочитал «запрета нет» и держит FOR SHARE: включение запрета ждет его коммита и помечает его строку."""

    from echo_api.database import session_factory

    cid = make_client(db)
    clock = FakeClock()
    s1 = session_factory()()
    item = c.ImportedArticle(slug="lost", title="Как выбрать кухню: таблица размеров", html="<p>x</p>",
                             content_sha256="b" * 64, merge_sha="a" * 40, variants=())
    try:
        r = c.import_article(s1, cid, item, now=clock())  # не закоммичен
        _hold_waits_for(s1, clock)
    finally:
        s1.rollback()  # после коммита ничего не делает; при падении не держит блокировки до очистки таблиц
        s1.close()
    assert pub(db, r.article_id).restore_check


def _hold_waits_for(s1, clock):
    import threading

    from echo_api.database import session_factory

    done = {}

    def hold():
        with session_factory()() as s2, s2.begin():
            done["marked"] = rg.hold(s2, clock(), window_from=clock() - timedelta(hours=3))

    t = threading.Thread(target=hold)
    t.start()
    t.join(1.0)
    waited = t.is_alive()
    s1.commit()
    t.join(10)
    assert waited, "запрет ждет коммита импорта"
    assert not t.is_alive() and done["marked"] == 1


def test_a5_release_note_must_have_visible_chars(db):
    clock = FakeClock()
    rg.hold(db, clock(), window_from=clock() - timedelta(hours=1))
    with pytest.raises(rg.GuardError):
        rg.release(db, clock(), user_id=None, note="​" * 12, confirmed=True)
    with pytest.raises(rg.GuardError):
        rg.release(db, clock(), user_id=None, note="ок ​⁠﻿        ", confirmed=True)
    imported(db, clock())  # снятие только после полного импорта обоих источников (Issue #622)
    assert rg.release(db, clock(), user_id=None, note="посты сверены", confirmed=True)


def test_a4_downgrade_refused_while_hold_or_marks(db):
    """Откат 0033 при запрете или пометках отказывает: иначе защита молча пропадала бы (A4)."""
    import pathlib

    app_dir = pathlib.Path(__file__).resolve().parents[1]
    clock = FakeClock()
    rg.hold(db, clock(), window_from=clock() - timedelta(hours=1))
    db.commit()
    alembic = [os.path.join(os.path.dirname(sys.executable), "alembic")]
    if not os.path.exists(alembic[0]):
        alembic = [sys.executable, "-m", "alembic"]
    head = db.execute(text("SELECT version_num FROM alembic_version")).scalar()  # 0033 или более поздняя голова
    try:
        r = subprocess.run([*alembic, "downgrade", "0032"], cwd=app_dir, capture_output=True, text=True)
        assert r.returncode != 0 and "0033" in (r.stderr + r.stdout)
        assert db.execute(text("SELECT version_num FROM alembic_version")).scalar() == head  # откат целиком отменен
        assert guard(db).hold_since is not None
    finally:
        subprocess.run([*alembic, "upgrade", "head"], cwd=app_dir, capture_output=True, text=True)


def test_migration_0109_forgets_only_idle_time_of_this_database(db):
    """Миграция стирает время последнего запуска старше часа только без запрета и только в опознанной базе: в копии с
    чужим опознанием по нему ставится начало окна (приемка PR 1259)."""
    import importlib.util
    import pathlib

    path = pathlib.Path(__file__).resolve().parents[1] / "migrations" / "versions" / "0109_content_import_mark.py"
    spec = importlib.util.spec_from_file_location("m0109", path)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    assert m.IDENTITY_SQL == rg.IDENTITY_SQL
    ident = rg.db_identity(db)
    for minutes, hold, identity, erased in (
            (61, False, ident, True), (59, False, ident, False), (-600, False, ident, False),
            (6000, True, ident, False), (6000, False, "copy-of-another-db:1", False)):
        db.execute(text("UPDATE publisher_guard SET db_identity = :i, last_run_at = now() - make_interval(mins => :m), "
                        "hold_since = CASE WHEN :h THEN now() END"), {"i": identity, "m": minutes, "h": hold})
        db.execute(text(m.FORGET_IDLE_SQL))
        db.commit()
        assert (guard(db).last_run_at is None) is erased, (minutes, hold, identity)


# ---------- Issue #622: повторный импорт до снятия запрета (A5-02), разрыв по времени (A5-03) ----------

def _lose_article_with_copy(db, cid, plat, clock, alerts):
    """Копия снята до импорта статьи; статья импортирована, вышла; база восстановлена из копии (статьи в ней нет)."""
    publisher(site(plat), clock, alerts).run_once()  # обычный запуск до копии: его время в копии
    last = guard(db).last_run_at
    aid = new_article(db, cid)
    clock.advance(hours=1)
    publisher(site(plat), clock, alerts).run_once()
    assert plat.count() == 1 and pub(db, aid).status == "published"
    db.execute(text("DELETE FROM publication"))
    db.execute(text("DELETE FROM article"))
    db.execute(text("UPDATE publisher_guard SET db_identity = 'copy-of-another-db:1', last_run_at = :t"), {"t": last})
    db.commit()
    clock.advance(hours=25)
    plat.similar = True  # как WordPress: пост со slug статьи есть, ключ другой (новый id статьи после импорта)


def test_a5_02_release_refused_until_reimport_and_no_second_post(db):
    """Опыт аудита A5-02: статья, потерянная вместе с окном копии, снова импортируется. До Issue #622 снятие запрета
    ничего не требовало, и импорт после снятия давал строку без пометки: второй пост. Теперь снятие отказывает, пока
    после включения запрета не было полного импорта обоих источников; импорт во время запрета помечает строку, сверка
    отдает ее человеку, второго поста нет."""
    cid = make_client(db)
    plat, alerts = Platform(), Alerts()
    clock = FakeClock(T0 - timedelta(hours=1))
    _lose_article_with_copy(db, cid, plat, clock, alerts)
    publisher(site(plat), clock, alerts).run_once()
    hold_since = guard(db).hold_since
    assert hold_since == clock() and guard(db).hold_reason == "db_identity_changed"

    with pytest.raises(rg.GuardError, match="статьи релиза.*ech-content"):
        rg.release(db, clock(), user_id=None, note="посты за окно сверены вручную", confirmed=True)
    db.rollback()
    for source in ("release", "ext"):  # импорт, начатый до включения запрета и законченный после, не засчитывается
        rg.record_import(db, source, sha="a" * 40, commit_time=1765000000 if source == "ext" else None, missing=0,
                         rc=0, started_at=hold_since - timedelta(seconds=1),
                         finished_at=hold_since + timedelta(minutes=1))
    db.commit()
    with pytest.raises(rg.GuardError, match="импорт"):
        rg.release(db, clock(), user_id=None, note="посты за окно сверены вручную", confirmed=True)
    db.rollback()

    clock.advance(minutes=5)
    aid = new_article(db, cid)  # повторный импорт той же статьи во время запрета: новый id и новый ключ
    assert pub(db, aid).restore_check, "строка, созданная импортом во время запрета, помечена на сверку"
    imported(db, clock())
    clock.advance(minutes=5)
    publisher(site(plat), clock, alerts).run_once()
    p = pub(db, aid)
    assert p.status == "unknown" and p.needs_human and plat.count() == 1, "занятый slug: решает человек"
    assert rg.release(db, clock(), user_id=None, note="посты за окно сверены вручную", confirmed=True)
    db.commit()
    clock.advance(minutes=5)
    publisher(site(plat), clock, alerts).run_once()
    assert plat.count() == 1 and plat.calls == 1, "второго поста нет"


def test_a5_02_without_import_requirement_release_then_import_posts_twice(db):
    """Контроль: то же, если запрет снят до импорта (так было до Issue #622; здесь снятие обходом в обход release)."""
    cid = make_client(db)
    plat, alerts = Platform(), Alerts()
    clock = FakeClock(T0 - timedelta(hours=1))
    _lose_article_with_copy(db, cid, plat, clock, alerts)
    publisher(site(plat), clock, alerts).run_once()
    db.execute(text("UPDATE publisher_guard SET hold_since = NULL"))
    db.commit()
    aid = new_article(db, cid)
    assert not pub(db, aid).restore_check
    clock.advance(minutes=5)
    publisher(site(plat), clock, alerts).run_once()
    assert plat.count() == 2, "без требования импорта до снятия выходит второй пост"


def test_release_import_rules(db):
    clock = FakeClock(T0)
    rg.hold(db, clock(), window_from=clock() - timedelta(hours=2))
    db.commit()
    hold_since = guard(db).hold_since
    assert rg.missing_imports(db, hold_since, hold_since) == ["release", "ext"]
    imported(db, hold_since, ("release",))
    assert rg.missing_imports(db, hold_since, hold_since) == ["ext"]
    assert rg.missing_imports(db, hold_since, hold_since, without_ext=True) == []
    # ech-content без импорта можно пропустить, только если его импортов в базе нет вовсе
    imported(db, hold_since - timedelta(days=3), ("ext",))
    assert rg.missing_imports(db, hold_since, hold_since, without_ext=True) == ["ext"]
    with pytest.raises(rg.GuardError, match="в базе есть"):
        rg.release(db, clock(), user_id=None, note="проверено по BACKUP.md", confirmed=True, without_ext=True)
    db.rollback()
    imported(db, hold_since, ("ext",))
    assert rg.release(db, clock(), user_id=None, note="проверено по BACKUP.md", confirmed=True)
    db.commit()
    for bad in ({"source": "other", "rc": 0}, {"source": "ext", "rc": 1}):
        with pytest.raises(ValueError):
            rg.record_import(db, bad["source"], sha="a" * 40, commit_time=1, missing=0, rc=bad["rc"],
                             started_at=clock(), finished_at=clock())


def test_a5_03_run_gap_holds_like_restore(db, capsys):
    """Откат снимка VPS или восстановление поверх той же базы: опознание прежнее, но последний запуск давний. Запрет
    включается сам (run_gap), окно от последнего запуска, очередь помечается, отправки нет. Обычный ход (запуск не реже
    часа) запрета не дает; разрыв меряется и по умолчанию Publisher (без run_gap в аргументах)."""
    cid = make_client(db)
    plat, alerts = Platform(), Alerts()
    clock = FakeClock(T0)

    def run():
        return Publisher(session_factory(), site(plat), alerts, secret=SECRET, clock=clock).run_once()

    run()
    clock.advance(minutes=60)
    run()
    assert guard(db).hold_since is None, "ровно час: еще обычный ход"
    last = guard(db).last_run_at
    aid = new_article(db, cid)
    clock.advance(minutes=61)
    report = run()
    g = guard(db)
    assert report.counts.get("restore_hold") == 1 and plat.calls == 0
    assert g.hold_reason == "run_gap" and g.hold_since == clock() and g.window_from == last
    # строку пометили и сразу сверили (только чтение площадки): поста нет, пометка снята, отправки при запрете нет
    assert report.counts.get("restore_not_found") == 1 and pub(db, aid).last_reason == "restore_not_found"
    assert pub(db, aid).status == "pending"
    assert cli.main(["status"]) == 0
    out = capsys.readouterr().out
    assert "restore_hold yes reason=run_gap" in out and "restore_missing_imports release,ext" in out
    held = next(a for a in alerts if "Отправка запрещена" in a)
    assert "простой" in held and "письма клиентам" in held and "Состояние движка" in held
    assert held.button[1] == "/admin/engine", "кнопка ведет на экран, где запрет снимают (Issue #2126)"
    assert "<table" in held.rich and last.astimezone(MSK).strftime("%d.%m.%Y %H:%M МСК") in held
    assert set(HOLD_REASONS) == set(rg.REASONS), "у каждой причины свои слова"


def test_a5_03_last_run_in_future_holds_with_fallback_window(db):
    clock = FakeClock(T0)
    plat, alerts = Platform(), Alerts()
    publisher(site(plat), clock, alerts, run_gap=rg.RUN_GAP).run_once()
    db.execute(text("UPDATE publisher_guard SET last_run_at = :t"), {"t": clock() + rg.CLOCK_SKEW})
    db.commit()
    publisher(site(plat), clock, alerts, run_gap=rg.RUN_GAP).run_once()
    assert guard(db).hold_since is None, "в пределах расхождения часов"
    future = clock() + rg.CLOCK_SKEW + timedelta(seconds=1)
    db.execute(text("UPDATE publisher_guard SET last_run_at = :t"), {"t": future})
    db.commit()
    publisher(site(plat), clock, alerts, run_gap=rg.RUN_GAP).run_once()
    g = guard(db)
    assert g.hold_reason == "run_gap" and g.window_from == clock() - rg.FALLBACK_WINDOW


def test_release_records_this_db_so_manual_hold_does_not_repeat(db):
    """Приемка «сломай» PR 697, С1: база восстановлена в новую (чужое опознание), таймер выключен, запрет включен
    вручную, импорт сделан, запрет снят. Выгрузка блогов после снятия открыта, первый запуск публикатора второго
    запрета не включает; разрыв считается от снятия."""
    from echo_api import blog as b

    clock = FakeClock(T0)
    plat, alerts = Platform(), Alerts()
    db.execute(text("UPDATE publisher_guard SET db_identity = 'copy-of-another-db:1', last_run_at = :t"),
               {"t": T0 - timedelta(days=2)})
    db.commit()
    assert rg.publish_block(db) == "db_identity_changed"
    rg.hold(db, clock(), window_from=clock() - timedelta(hours=30))
    db.commit()
    clock.advance(minutes=30)
    imported(db, clock())
    assert rg.release(db, clock(), user_id=None, note="проверено по BACKUP.md", confirmed=True)
    db.commit()
    g = guard(db)
    assert g.db_identity == rg.db_identity(db) and g.last_run_at == clock()
    assert rg.publish_block(db) is None and b.export_all(db) == {"schema": 2, "items": []}
    clock.advance(minutes=40)
    report = publisher(site(plat), clock, alerts, run_gap=rg.RUN_GAP).run_once()
    assert "restore_hold" not in report.counts and guard(db).hold_since is None, "второго запрета нет"


# ---------- приемка «сломай» PR 697, С3: копия, снятая во время действующего запрета ----------

COPY_TABLES = ("article", "article_variant", "publication", "publisher_guard", "content_import_mark",
               "restore_unaccepted")


def _copy(db) -> dict:
    return {t: [dict(r) for r in db.execute(text("SELECT * FROM %s" % t)).mappings()] for t in COPY_TABLES}


def _restore_copy(db, snap: dict, identity: str = "copy-of-another-db:1") -> None:
    """Восстановление копии: строки как в копии; опознание чужое (новая база) или прежнее (откат снимка диска)."""
    for t in reversed(COPY_TABLES):
        db.execute(text("DELETE FROM %s" % t))
    for t in COPY_TABLES:
        for row in snap[t]:
            cols = ", ".join(row)
            db.execute(text("INSERT INTO %s (%s) VALUES (%s)" % (t, cols, ", ".join(":" + k for k in row))), row)
    db.execute(text("UPDATE publisher_guard SET db_identity = :i"), {"i": identity})
    db.commit()


def _copy_taken_during_hold(db, same_identity: bool = False):
    """Запрет, импорт после него, копия (в ней запрет и отметки импорта), снятие; статья после копии вышла;
    база потеряна и восстановлена из этой копии."""
    cid = make_client(db)
    plat, alerts = Platform(), Alerts()
    clock = FakeClock(T0 - timedelta(hours=3))
    run = lambda: publisher(site(plat), clock, alerts, run_gap=rg.RUN_GAP).run_once()  # noqa: E731
    run()
    rg.hold(db, clock(), window_from=clock() - timedelta(hours=1))
    db.commit()
    clock.advance(minutes=10)
    imported(db, clock())
    snap = _copy(db)
    clock.advance(minutes=10)
    assert rg.release(db, clock(), user_id=None, note="проверено по BACKUP.md", confirmed=True)
    db.commit()
    aid = new_article(db, cid, slug="posle-kopii")
    clock.advance(minutes=5)
    run()
    assert pub(db, aid).status == "published" and plat.count() == 1
    _restore_copy(db, snap, rg.db_identity(db)) if same_identity else _restore_copy(db, snap)
    clock.advance(hours=2)
    plat.similar = True  # WordPress: пост со slug статьи есть, ключ другой
    return cid, plat, clock, run


def _reimport_then_release(db, cid, plat, clock, run):
    clock.advance(minutes=5)
    aid = new_article(db, cid, slug="posle-kopii")  # доставка импортирует статью заново: новый id и ключ
    assert pub(db, aid).restore_check, "строка помечена: импорт идет во время нового запрета"
    imported(db, clock())
    clock.advance(minutes=5)
    run()
    assert pub(db, aid).status == "unknown" and pub(db, aid).needs_human
    assert rg.release(db, clock(), user_id=None, note="проверено по BACKUP.md", confirmed=True)
    db.commit()
    clock.advance(minutes=5)
    run()
    assert plat.count() == 1 and plat.calls == 1, "второго поста нет"


def test_c3_copy_during_hold_release_before_first_run_is_refused(db):
    """Таймер выключен (как сейчас на сервере): человек снимает запрет из копии раньше первого запуска публикатора.
    Снятие отказывает (база не опознана); ручной restore-hold переносит начало запрета и требует нового импорта."""
    cid, plat, clock, run = _copy_taken_during_hold(db)
    with pytest.raises(rg.GuardError, match="восстановлена или перенесена") as refused:
        rg.release(db, clock(), user_id=None, note="проверено по BACKUP.md", confirmed=True)
    assert refused.value.code == "base_changed"
    db.rollback()
    assert rg.publish_block(db) == "restore_hold"
    rg.hold(db, clock(), window_from=clock() - timedelta(hours=30))
    db.commit()
    g = guard(db)
    assert g.hold_since == clock() and g.db_identity == rg.db_identity(db)
    assert rg.missing_imports(db, g.hold_since, clock()) == ["release", "ext"], "импорт из копии не засчитан"
    with pytest.raises(rg.GuardError, match="импорт"):
        rg.release(db, clock(), user_id=None, note="проверено по BACKUP.md", confirmed=True)
    db.rollback()
    _reimport_then_release(db, cid, plat, clock, run)


def test_c3_copy_during_hold_publisher_runs_first(db):
    """Публикатор запустился первым: чужое опознание переносит начало запрета, импорт из копии не засчитан."""
    cid, plat, clock, run = _copy_taken_during_hold(db)
    run()
    g = guard(db)
    assert g.hold_since == clock() and g.hold_reason == "db_identity_changed"
    assert rg.missing_imports(db, g.hold_since, clock()) == ["release", "ext"]
    _reimport_then_release(db, cid, plat, clock, run)


@pytest.mark.parametrize("publisher_first,manual_hold", [(False, False), (True, False), (False, True)])
def test_c4_same_identity_copy_during_hold_needs_fresh_import(db, publisher_first, manual_hold):
    """Откат снимка диска, снятого во время запрета после импорта: опознание прежнее, запрет и отметки импорта из
    снимка. Снятие (до запуска публикатора, после него, после ручного запрета) без нового импорта отказывает: отметка
    старше часа (С4). После нового импорта статья, импортированная заново, второго поста не дает."""
    cid, plat, clock, run = _copy_taken_during_hold(db, same_identity=True)
    if publisher_first:
        run()
    if manual_hold:
        rg.hold(db, clock(), window_from=clock() - timedelta(hours=30))
        db.commit()
    with pytest.raises(rg.GuardError, match="импорт"):
        rg.release(db, clock(), user_id=None, note="проверено по BACKUP.md", confirmed=True)
    db.rollback()
    assert rg.publish_block(db) == "restore_hold"
    if not (publisher_first or manual_hold):
        # порядок BACKUP.md: сначала запрет в этой базе, затем импорт; иначе первый запуск публикатора увидит разрыв
        # (последний запуск из снимка) и перенесет начало запрета за импорт
        rg.hold(db, clock(), window_from=clock() - timedelta(hours=30))
        db.commit()
    _reimport_then_release(db, cid, plat, clock, run)


def test_status_line_of_hold_is_ascii_for_public_log(db, capsys):
    """publisher-status в echo-ctl отвергает весь вывод, если строка не из белого списка знаков (журнал Actions
    публичный): состояние под запретом должно читаться и до импорта, и после него."""
    import re

    rg.hold(db, utcnow(), window_from=utcnow() - timedelta(hours=1))
    db.commit()
    for want in ("release,ext", "none"):
        assert cli.main(["status"]) == 0
        lines = capsys.readouterr().out.replace("нет данных", "-").splitlines()
        assert "restore_missing_imports %s" % want in lines
        assert [x for x in lines if not re.fullmatch(r"[A-Za-z0-9 _=:.,+-]{0,300}", x)] == []
        imported(db, utcnow())


def test_import_older_than_an_hour_is_not_counted(db):
    """Импорт после включения запрета, но больше часа назад, для снятия не засчитывается (IMPORT_FRESH)."""
    t = T0
    rg.hold(db, t, window_from=t - timedelta(hours=1))
    db.commit()
    imported(db, t + timedelta(minutes=1))
    assert rg.missing_imports(db, t, t + timedelta(minutes=61)) == []
    assert rg.missing_imports(db, t, t + timedelta(minutes=62)) == ["release", "ext"]
    with pytest.raises(rg.GuardError, match="часа назад.*сначала restore-hold, даже если запрет уже действует"):
        rg.release(db, t + timedelta(hours=2), user_id=None, note="проверено по BACKUP.md", confirmed=True)


def test_import_from_the_future_is_not_counted(db):
    """Отметка импорта с временем позже текущего больше чем на CLOCK_SKEW не засчитывается (Ж2)."""
    t = T0
    rg.hold(db, t, window_from=t - timedelta(hours=1))
    db.commit()
    imported(db, t + timedelta(minutes=4))
    assert rg.missing_imports(db, t, t) == []
    imported(db, t + timedelta(minutes=6))
    assert rg.missing_imports(db, t, t) == ["release", "ext"]
