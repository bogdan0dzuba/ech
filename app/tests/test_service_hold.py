"""Остановка процессов клиента по заявке на удаление и статусу (Issue #627, PR 1; docs/DATA-DELETION.md, раздел 4).

Состояния: заявка new (deletion_request), new старше 10 рабочих дней (deletion_overdue), approved, статус suspended и
closed. Для каждого процесса «легкой» ступени (публикатор, правки сайта, IndexNow, генерация, импорт) проверяется, что
остановленный клиент не обрабатывается, а соседний обрабатывается; снятие причины возвращает клиента в работу; ручная
пауза публикаций и кнопка «Снять паузу» остановку не затрагивают. Реальных данных и сети нет: подмены и тестовая база.
Процессы «полной» ступени (сборщики, токены, сводки): test_service_hold_collectors.py.
"""
import uuid
from datetime import UTC, date, datetime, timedelta

import pytest
from sqlalchemy import select
from test_publisher import (
    T0,
    FakeChannel,
    FakeClock,
    Platform,
    Source,
    make_client,
    make_user,
    new_article,
    pub,
    publisher,
)

from echo_api import service_hold as sh
from echo_api.database import session_factory
from echo_api.models import Client, DeletionRequest
from echo_api.publishing import content as c
from echo_api.publishing.publisher import RunReport

LIGHT_STATES = ["request", "suspended"]
FULL_STATES = ["overdue", "approved", "closed", "site_off"]
STATES = LIGHT_STATES + FULL_STATES
REASON = {"request": "deletion_request", "suspended": "suspended", "overdue": "deletion_overdue",
          "approved": "deletion_approved", "closed": "closed", "site_off": "site_off"}


def hold(db, cid, state, at=None):
    """Привести клиента в состояние остановки; `at`: момент, относительно которого заявка свежая или старая."""
    at = at or datetime.now(UTC)
    if state in ("suspended", "closed"):
        db.get(Client, cid).status = state
    elif state == "site_off":  # сайт отключен владельцем проекта (решение 917)
        db.get(Client, cid).site_off_at = at
    else:
        status = "approved" if state == "approved" else "new"
        created = at - (timedelta(days=30) if state == "overdue" else timedelta(hours=1))
        db.add(DeletionRequest(client_id=cid, client_ref=str(cid), status=status, created_at=created))
    db.commit()


def release(db, cid):
    db.get(Client, cid).status = "active"
    db.get(Client, cid).site_off_at = None
    for row in db.scalars(select(DeletionRequest).where(DeletionRequest.client_id == cid)):
        row.status = "withdrawn"
    db.commit()


# ---------- причины и ступени ----------

def test_reasons_priority_and_levels():
    old = datetime(2026, 11, 1, tzinfo=UTC)
    now = datetime(2026, 12, 16, tzinfo=UTC)
    assert sh.reason_for(None, [], now) is None and sh.reason_for("active", [], now) is None
    assert sh.reason_for("trial", [("withdrawn", old), ("declined", old), ("done", old)], now) is None
    assert sh.reason_for("suspended", [], now) == "suspended"
    assert sh.reason_for("closed", [], now) == "closed"
    assert sh.reason_for("deleted", [], now) == "deleted"
    assert sh.reason_for("active", [("new", now)], now) == "deletion_request"
    assert sh.reason_for("active", [("new", old)], now) == "deletion_overdue"
    assert sh.reason_for("active", [("approved", old)], now) == "deletion_approved"
    # старшинство: статус и заявка вместе дают более сильную причину
    assert sh.reason_for("suspended", [("new", old)], now) == "deletion_overdue"
    assert sh.reason_for("suspended", [("new", now)], now) == "deletion_request"
    assert sh.reason_for("closed", [("new", now)], now) == "closed"
    assert sh.reason_for("deleted", [("approved", old)], now) == "deleted"
    assert sh.reason_for("closed", [("approved", old)], now) == "deletion_approved"
    # сайт отключен владельцем: полная ступень даже вместе с легкими причинами, уступает удалению и закрытию
    assert sh.reason_for("active", [], now, site_off=True) == "site_off"
    assert sh.reason_for("suspended", [("new", now)], now, site_off=True) == "site_off"
    assert sh.reason_for("active", [("new", old)], now, site_off=True) == "deletion_overdue"
    assert sh.reason_for("closed", [], now, site_off=True) == "closed"
    levels = {r: sh.level_of(r) for r in sh.REASONS}
    assert levels == {"deleted": "full", "deletion_approved": "full", "closed": "full", "deletion_overdue": "full",
                      "site_off": "full", "deletion_request": "light", "suspended": "light"}
    assert sh.level_of(None) is None


def test_processes_by_level():
    light = sh.processes("deletion_request")
    assert light["level"] == "light"
    assert light["stopped"] == ["publisher", "site_edit", "indexnow", "generation", "import"]
    assert light["running"] == ["metrika", "webmaster", "google", "article_results", "token_health", "notify",
                                "reports"]
    full = sh.processes("deletion_approved")
    assert full["level"] == "full" and full["running"] == [] and len(full["stopped"]) == 12
    none = sh.processes(None)
    assert none["stopped"] == [] and len(none["running"]) == 12 and none["level"] is None


@pytest.mark.parametrize("created,today,overdue_day", [
    # поданная в понедельник 7.12: 10 рабочих дней кончаются в понедельник 21.12, просрочка с вторника 22.12
    (datetime(2026, 12, 7, 10, 0, tzinfo=UTC), date(2026, 12, 22), True),
    (datetime(2026, 12, 7, 10, 0, tzinfo=UTC), date(2026, 12, 21), False),
    # поданная в субботу 5.12: отсчет с понедельника, 10-й рабочий день пятница 18.12, просрочка с субботы 19.12
    (datetime(2026, 12, 5, 10, 0, tzinfo=UTC), date(2026, 12, 18), False),
    (datetime(2026, 12, 5, 10, 0, tzinfo=UTC), date(2026, 12, 19), True),
])
def test_overdue_starts_on_the_eleventh_working_day(created, today, overdue_day):
    moment = datetime(today.year, today.month, today.day, 12, 0, tzinfo=UTC)
    assert (sh.reason_for("active", [("new", created)], moment) == "deletion_overdue") is overdue_day


def test_overdue_boundary_matches_due_on_for_every_day_of_two_weeks():
    """Граница для SQL (overdue_cutoff) и расчет по заявке (due_on) дают один ответ для каждого дня."""
    start = datetime(2026, 12, 1, 0, 0, tzinfo=UTC)
    for day in range(40):
        today = (start + timedelta(days=day)).date()
        cutoff = sh.overdue_cutoff(today)
        for back in range(0, 30):
            created = start + timedelta(days=day - back, hours=13)
            assert (created < cutoff) is (sh.due_on(created) < today), (today, created)


def test_eleventh_working_day_in_the_database_matches_function(db):
    cid = make_client(db)
    created = datetime(2026, 12, 7, 10, 0, tzinfo=UTC)  # понедельник
    db.add(DeletionRequest(client_id=cid, client_ref=str(cid), status="new", created_at=created))
    db.commit()
    for moment, reason in [(datetime(2026, 12, 21, 23, 59, tzinfo=UTC), "deletion_request"),
                           (datetime(2026, 12, 22, 0, 0, tzinfo=UTC), "deletion_overdue")]:
        assert sh.service_hold(db, cid, moment) == reason
        # SQL-условие (массовые выборки) даст тот же ответ, что функция
        full = db.scalar(select(Client.id).where(Client.id == cid, sh.hold_clause(sh.FULL, moment)))
        assert (full == cid) is (reason == "deletion_overdue")
        assert db.scalar(select(Client.id).where(Client.id == cid, sh.hold_clause(sh.LIGHT, moment))) == cid


@pytest.mark.parametrize("state", STATES)
def test_sql_clause_selects_only_the_held_client_and_matches_the_function(db, state):
    a, b = make_client(db, "a", "https://a.ru"), make_client(db, "b", "https://b.ru")
    hold(db, a, state)
    level = sh.level_of(REASON[state])
    assert sh.service_hold(db, a) == REASON[state] and sh.service_hold(db, b) is None
    light = set(db.scalars(select(Client.id).where(sh.hold_clause(sh.LIGHT))))
    full = set(db.scalars(select(Client.id).where(sh.hold_clause(sh.FULL))))
    assert light == {a}
    assert full == ({a} if level == "full" else set())
    assert set(db.scalars(select(Client.id).where(sh.not_held(Client.id, sh.LIGHT)))) == {b}
    assert sh.is_held(db, a, sh.LIGHT) and sh.is_held(db, a, sh.FULL) is (level == "full")
    assert not sh.is_held(db, b, sh.LIGHT) and not sh.is_held(db, uuid.uuid4(), sh.LIGHT)
    assert sh.held_in(session_factory(), a, sh.LIGHT) is True


def test_withdrawn_declined_and_done_requests_do_not_hold(db):
    cid = make_client(db)
    for status in ("withdrawn", "declined", "done"):
        db.add(DeletionRequest(client_id=cid, client_ref=str(cid), status=status,
                               created_at=datetime.now(UTC) - timedelta(days=60),
                               executed_at=datetime.now(UTC) if status == "done" else None))
    db.commit()
    assert sh.service_hold(db, cid) is None
    assert not set(db.scalars(select(Client.id).where(sh.hold_clause(sh.LIGHT))))


# ---------- публикатор ----------

@pytest.mark.parametrize("state", STATES)
def test_publisher_does_not_take_held_client_but_takes_neighbor(db, state):
    a, b = make_client(db, "a", "https://a.ru"), make_client(db, "b", "https://b.ru")
    aa, bb = new_article(db, a), new_article(db, b)
    hold(db, a, state, T0)
    plat = Platform()
    publisher(Source(site=FakeChannel(plat)), FakeClock()).run_once()
    assert pub(db, aa).status == "pending" and pub(db, bb).status == "published" and plat.calls == 1


@pytest.mark.parametrize("state", STATES)
def test_claim_refuses_held_client_even_if_selected_before(db, state):
    """Остановка наступила после выбора клиента: захват строки сам читает service_hold."""
    cid = make_client(db)
    aid = new_article(db, cid)
    hold(db, cid, state, T0)
    plat = Platform()
    p = publisher(Source(site=FakeChannel(plat)), FakeClock())
    report = RunReport()
    assert p.claim(cid, {"site": FakeChannel(plat)}, report) is None
    assert report.counts["service_hold"] == 1 and report.counts["paused"] == 0
    assert pub(db, aid).status == "pending" and plat.calls == 0


@pytest.mark.parametrize("state", STATES)
def test_removing_the_reason_returns_client_to_work(db, state):
    cid = make_client(db)
    aid = new_article(db, cid)
    hold(db, cid, state, T0)
    plat, clock = Platform(), FakeClock()
    publisher(Source(site=FakeChannel(plat)), clock).run_once()
    assert plat.calls == 0
    release(db, cid)
    publisher(Source(site=FakeChannel(plat)), clock).run_once()
    assert pub(db, aid).status == "published" and plat.calls == 1


@pytest.mark.parametrize("state", STATES)
def test_admin_resume_button_does_not_lift_service_hold(db, state):
    """Ручная пауза и остановка независимы: «Снять паузу» админа (clear_pause) публикацию не возобновляет."""
    cid = make_client(db)
    admin = make_user(db)
    aid = new_article(db, cid)
    hold(db, cid, state, T0)
    assert c.set_pause(db, cid, user_id=admin, role="admin", reason="проверка", now=T0)
    db.commit()
    assert c.clear_pause(db, cid, user_id=admin, role="admin", now=T0)
    db.commit()
    client = db.get(Client, cid, populate_existing=True)
    assert client.publishing_paused_at is None  # ручной выключатель снят...
    plat = Platform()
    publisher(Source(site=FakeChannel(plat)), FakeClock()).run_once()
    assert plat.calls == 0 and pub(db, aid).status == "pending"  # ...а остановка держит


def test_hold_does_not_write_into_manual_pause_columns(db):
    cid = make_client(db)
    new_article(db, cid)
    hold(db, cid, "approved", T0)
    publisher(Source(site=FakeChannel(Platform())), FakeClock()).run_once()
    client = db.get(Client, cid, populate_existing=True)
    assert (client.publishing_paused_at, client.publishing_paused_reason, client.publishing_paused_by,
            client.publishing_paused_role) == (None, None, None, None)


def test_service_hold_uses_the_publisher_clock_for_overdue(db):
    """Просрочка считается по часам запуска (FakeClock), а не сервера: заявка трехдневной давности не просрочена."""
    cid = make_client(db)
    aid = new_article(db, cid)
    db.add(DeletionRequest(client_id=cid, client_ref=str(cid), status="new", created_at=T0 - timedelta(days=3)))
    db.commit()
    p = publisher(Source(site=FakeChannel(Platform())), FakeClock())
    report = RunReport()
    assert p.claim(cid, {"site": FakeChannel(Platform())}, report) is None and report.counts["service_hold"] == 1
    assert sh.service_hold(db, cid, T0) == "deletion_request"
    assert sh.service_hold(db, cid, T0 + timedelta(days=20)) == "deletion_overdue"
    assert pub(db, aid).status == "pending"


def test_unknown_reconcile_still_runs_for_held_client(db):
    """Остановка закрывает захват новой работы; сверка начатой публикации (unknown) не отменяется: это проверка,
    а не новая публикация."""
    cid = make_client(db)
    aid = new_article(db, cid)
    plat, clock = Platform(script=["timeout_after_accept"]), FakeClock()
    publisher(Source(site=FakeChannel(plat)), clock).run_once()
    assert pub(db, aid).status == "unknown"
    hold(db, cid, "approved", T0)
    clock.advance(minutes=30)
    publisher(Source(site=FakeChannel(plat)), clock).run_once()
    assert pub(db, aid).status == "published" and plat.count() == 1  # сверка нашла пост; второй публикации нет
