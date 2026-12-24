"""Исходный срез система снимает и печатает сама перед первой публикацией (решение 1313)."""
from datetime import date, timedelta

import pytest
from helpers import sign_in
from notify_support import HEADERS, client_of
from sqlalchemy import select, text
from test_publisher import T0, FakeChannel, FakeClock, Platform, Source, approve, imp, pub, publisher
from test_service_package import make_pkg
from test_site_baseline import admin_user, ago, numbers, site_client
from test_work_access import pay

from echo_api import client_progress, manual_routes
from echo_api import site_baseline as sb
from echo_api import site_health as sh
from echo_api.models import AuditLog, Client, Site, SiteBaseline, SiteBaselineItem, SiteMetric


def collect(db, cid, *sources, hours=7):
    """Числа источников, собранные `hours` часов назад: по умолчанию раньше, чем GRACE."""
    site = db.scalar(select(Site).where(Site.client_id == cid))
    for source in sources:
        period = {"period_from": ago(days=31), "period_to": ago(days=2)} if sh.SOURCES[source].get("period") else {}
        sh.record(db, cid, source, sh.subject_of(source, site), numbers(source), **period)
        db.execute(text("UPDATE site_metric SET fetched_at = :t, attempted_at = :t "
                        "WHERE client_id = :c AND source = :s"),
                   {"t": ago(hours=hours), "c": cid, "s": source})
    db.commit()


def run(platform, at=T0):
    return publisher(Source(site=FakeChannel(platform)), FakeClock(at)).run_once().counts


def ready(db, slug="srez", **site):
    cid = site_client(db, slug, **site)
    aid = imp(db, cid).article_id
    approve(db, cid, aid)
    return cid, aid


def items(db, cid):
    db.expire_all()
    return {i.source: (i.status, i.reason, i.data) for i in db.scalars(
        select(SiteBaselineItem).where(SiteBaselineItem.client_id == cid))}


def queue(db, cid, at=T0):
    db.expire_all()
    return client_progress.site_queue(db, db.get(Client, cid), at)[0]


def test_numbers_are_ready_first_article_goes_with_system_baseline(db):
    cid, aid = ready(db)
    collect(db, cid, *sb.REQUIRED_SOURCES)
    assert queue(db, cid) == "go"
    platform = Platform()
    run(platform)
    assert platform.count() == 1 and pub(db, aid).status == "published"
    row = sb.baseline_of(db, cid)
    assert (row.sealed_role, row.sealed_by, row.created_by, row.control_url) == ("system", None, None, "https://srez.ru")
    got = items(db, cid)
    assert set(got) == set(sb.REQUIRED_SOURCES) and got["search"][2]["impressions"] == 1000
    log = db.scalar(select(AuditLog).where(AuditLog.action == sb.SEALED))
    assert (log.actor_role, log.detail) == ("system", {"no_data": []})


def test_absent_source_is_recorded_as_no_data_not_zero(db):
    cid, _ = ready(db, metrika_counter_id=None, webmaster_host_id=None)
    collect(db, cid, "speed")
    platform = Platform()
    run(platform)
    got = items(db, cid)
    assert platform.count() == 1 and got["speed"][0] == "ok"
    assert all(got[s] == ("unavailable", "not_connected", None) for s in ("indexing", "search", "goals"))


def test_connected_source_is_awaited_then_recorded_as_not_collected(db):
    cid, _ = ready(db)
    collect(db, cid, "speed", "indexing")
    site = db.scalar(select(Site).where(Site.client_id == cid))
    sh.record_error(db, cid, "goals", sh.subject_of("goals", site), "forbidden")
    db.commit()
    platform = Platform()
    assert queue(db, cid) == "baseline_wait"
    assert run(platform)["baseline_wait"] == 1
    late = T0 + sb.WAIT
    assert run(platform, late - timedelta(minutes=1))["baseline_wait"] == 1
    assert platform.count() == 0 and sb.baseline_of(db, cid) is None
    assert db.scalar(text("SELECT count(*) FROM audit_log WHERE action = 'baseline_waiting'")) == 2  # поиск и цели
    assert queue(db, cid, late) == "go"
    run(platform, late)
    got = items(db, cid)
    assert platform.count() == 1
    assert got["search"] == ("unavailable", "not_collected", None)
    assert got["goals"] == ("unavailable", "no_access", None)


def test_new_site_in_webmaster_is_awaited_then_recorded_as_new(db):
    cid, _ = ready(db)
    collect(db, cid, "speed", "indexing")
    site = db.scalar(select(Site).where(Site.client_id == cid))
    sh.record_error(db, cid, "search", sh.subject_of("search", site), "wm_not_loaded")
    db.commit()
    assert queue(db, cid) == "baseline_wait"
    platform = Platform()
    assert run(platform)["baseline_wait"] == 1 and sb.baseline_of(db, cid) is None  # число еще может прийти
    row = db.get(SiteMetric, (cid, "search"))
    assert sb._absence(site, "search", row) == ("site_new", True)
    row.data = {"impressions": 1}  # числа были: сайт не новый, срез неизменяемый
    assert sb._absence(site, "search", row) == ("not_collected", True)
    db.rollback()
    run(platform, T0 + sb.WAIT)
    assert items(db, cid)["search"] == ("unavailable", "site_new", None)


def test_numbers_that_arrive_during_wait_open_publication(db):
    cid, _ = ready(db)
    platform = Platform()
    assert run(platform)["baseline_wait"] == 1
    collect(db, cid, *sb.REQUIRED_SOURCES)
    run(platform, T0 + timedelta(hours=1))
    assert platform.count() == 1 and {v[0] for v in items(db, cid).values()} == {"ok"}


def test_no_numbers_at_all_is_left_to_person(db):
    cid, _ = ready(db)
    platform = Platform()
    run(platform)
    late = T0 + sb.WAIT
    assert run(platform, late)["baseline_missing"] == 1
    assert platform.count() == 0 and db.scalar(select(SiteBaseline)) is None
    assert queue(db, cid, late) == "baseline_missing"


def test_draft_started_by_person_is_not_touched(db):
    cid, _ = ready(db)
    collect(db, cid, *sb.REQUIRED_SOURCES)
    sb.create(db, cid, admin_user(db), control_url="https://srez.ru/kontakty")
    db.commit()
    platform = Platform()
    assert run(platform)["baseline_missing"] == 1
    row = sb.baseline_of(db, cid)
    assert row.sealed_at is None and row.control_url.endswith("/kontakty") and items(db, cid) == {}
    assert queue(db, cid) == "baseline_unsealed" and platform.count() == 0


def test_new_site_address_waits_again_and_projects_are_separate(db):
    cid, _ = ready(db)
    other, _ = ready(db, "sosed")
    collect(db, other, *sb.REQUIRED_SOURCES)
    platform = Platform()
    counts = run(platform)
    assert counts["baseline_wait"] == 1 and platform.count() == 1
    assert sb.baseline_of(db, cid) is None and sb.baseline_of(db, other) is not None
    site = db.scalar(select(Site).where(Site.client_id == cid))
    site.url, site.webmaster_host_id = "https://novyy.ru", "https:novyy.ru:443"
    db.commit()
    collect(db, cid, "speed")
    assert sb.auto_plan(db, cid, T0 + sb.WAIT)[0] == "wait"  # ожидание прежнего адреса новому не засчитано


def test_unapproved_article_does_not_seal(db):
    cid = site_client(db)
    imp(db, cid)
    collect(db, cid, *sb.REQUIRED_SOURCES)
    run(Platform())
    assert sb.baseline_of(db, cid) is None


def test_article_that_waits_for_client_does_not_seal(db):
    """Режим включен, но статья на чувствительную тему ждет клиента: срез до его решения не снимается."""
    cid = site_client(db)
    client = db.get(Client, cid)
    make_pkg(db, client, date(2026, 12, 1), apm=30, term=1)
    pay(db, client)
    imp(db, cid)
    log = db.scalar(select(AuditLog).where(AuditLog.action == "article_imported"))
    log.detail = {**log.detail, "ymyl": "медицина"}
    db.commit()
    collect(db, cid, *sb.REQUIRED_SOURCES)
    assert run(Platform())["service_approval_missing"] == 1
    assert sb.baseline_of(db, cid) is None


@pytest.mark.parametrize("bad", ["one", "all"])
def test_rejected_numbers_never_become_a_baseline_value(db, bad):
    """Число проекции не проходит проверку каталога: «нет данных», а если не прошло ни одно, решает человек."""
    cid, _ = ready(db)
    collect(db, cid, *sb.REQUIRED_SOURCES)
    where = "" if bad == "all" else " AND source = 'speed'"
    db.execute(text("UPDATE site_metric SET data = CAST(:d AS jsonb) WHERE client_id = :c" + where),
               {"c": cid, "d": '{"perf_mobile": 900}'})
    db.commit()
    platform = Platform()
    counts = run(platform)
    if bad == "all":
        assert counts["baseline_missing"] == 1 and db.scalar(select(SiteBaseline)) is None
    else:
        assert platform.count() == 1 and items(db, cid)["speed"] == ("unavailable", "not_collected", None)


def test_wait_of_another_project_with_same_address_does_not_count(db):
    cid, _ = ready(db)
    run(Platform())
    twin, _ = ready(db, "dvoynik", url="https://srez.ru", webmaster_host_id="https:srez.ru:443")
    assert sb.auto_plan(db, cid, T0 + sb.WAIT)[0] == "manual"  # срок вышел, чисел нет
    assert sb.auto_plan(db, twin, T0 + sb.WAIT)[0] == "wait"


def test_source_connected_later_gets_its_own_wait(db):
    """Ожидание прежних источников новому не засчитывается: первая статья стояла на паузе (1313-С1)."""
    cid, _ = ready(db, metrika_counter_id=None, webmaster_host_id=None)
    platform = Platform()
    assert run(platform)["baseline_wait"] == 1  # ждем скорость
    collect(db, cid, "speed")
    site = db.scalar(select(Site).where(Site.client_id == cid))
    site.metrika_counter_id, site.webmaster_host_id = 77, "https:srez.ru:443"
    db.commit()
    later = T0 + timedelta(days=10)
    assert queue(db, cid, later) == "baseline_wait"
    assert run(platform, later)["baseline_wait"] == 1
    assert run(platform, later + sb.WAIT - timedelta(minutes=1))["baseline_wait"] == 1
    collect(db, cid, *sb.REQUIRED_SOURCES)
    run(platform, later + sb.WAIT - timedelta(minutes=1))
    assert platform.count() == 1 and {v[0] for v in items(db, cid).values()} == {"ok"}


def test_collectors_revived_after_failure_are_given_time(db):
    """Чисел не было дольше срока, затем сбор ожил и пишет источники по очереди (1313-С1)."""
    cid, _ = ready(db)
    platform = Platform()
    run(platform)
    late = T0 + timedelta(days=3)
    assert run(platform, late)["baseline_missing"] == 1
    collect(db, cid, "goals", hours=0)
    assert run(platform, late)["baseline_wait"] == 1
    collect(db, cid, "goals", hours=0)
    assert sb.auto_plan(db, cid, late + sb.GRACE - timedelta(minutes=1))[0] == "wait"
    assert sb.auto_plan(db, cid, late + sb.GRACE)[0] == "seal"  # новый сбор того же источника срок не продлевает
    collect(db, cid, "speed", "indexing", "search", hours=0)
    run(platform, late)
    assert platform.count() == 1 and {v[0] for v in items(db, cid).values()} == {"ok"}


@pytest.mark.parametrize("case", ["stalled", "every_other_day"])
def test_daily_collection_does_not_prolong_wait_forever(db, case):
    """Сбор каждый день пишет строку, непригодную для среза: статья не ждет его без конца (1313-С4)."""
    cid, _ = ready(db)
    platform = Platform()
    collect(db, cid, *sb.REQUIRED_SOURCES)
    if case == "stalled":
        db.execute(text("UPDATE site_metric SET period_to = :d WHERE source = 'indexing'"), {"d": ago(days=60)})
    else:
        db.execute(text("UPDATE site_metric SET status = 'error', error = 'timeout' WHERE source = 'indexing'"))
        db.commit()
        assert run(platform)["baseline_wait"] == 1  # вчера число было, сегодня сбой
        collect(db, cid, "indexing")
        db.execute(text("UPDATE site_metric SET status = 'error', error = 'timeout' WHERE source = 'indexing'"))
    db.commit()
    run(platform, T0 + (timedelta(0) if case == "stalled" else sb.WAIT))
    reason = "history_stalled" if case == "stalled" else "not_collected"
    assert platform.count() == 1 and items(db, cid)["indexing"] == ("unavailable", reason, None)


def test_number_that_went_stale_is_awaited_again(db):
    cid, _ = ready(db)
    platform = Platform()
    collect(db, cid, "speed", "indexing", "search")
    run(platform, T0 - timedelta(days=60))  # ждем цели
    collect(db, cid, "goals")
    db.execute(text("UPDATE site_metric SET fetched_at = :t, attempted_at = :t WHERE source = 'goals'"),
               {"t": T0 - timedelta(days=40)})
    db.commit()
    assert run(platform)["baseline_wait"] == 1
    assert sb.auto_plan(db, cid, T0 + sb.WAIT)[0] == "seal"


def test_period_without_visits_is_not_awaited(db):
    """Метрика ответила, что визитов нет: ждать нечего, причина своя (1313-С3)."""
    cid, _ = ready(db)
    collect(db, cid, "speed", "indexing", "search")
    site = db.scalar(select(Site).where(Site.client_id == cid))
    sh.record_error(db, cid, "goals", sh.subject_of("goals", site), "no_rows")
    db.commit()
    assert queue(db, cid) == "go"
    platform = Platform()
    run(platform)
    assert platform.count() == 1 and items(db, cid)["goals"] == ("unavailable", "no_rows", None)


@pytest.mark.parametrize("broken", ["target", "html"])
def test_article_stopped_by_other_checks_does_not_seal(db, broken):
    """Срез печатается навсегда, поэтому последним: статья уже прошла остальные проверки (1313-С2)."""
    cid, aid = ready(db)
    collect(db, cid, *sb.REQUIRED_SOURCES)
    db.execute(text("UPDATE publication SET target = 'https://drugoy.ru'" if broken == "target" else
                    "UPDATE article SET html = html || ' '"))
    db.commit()
    platform = Platform()
    assert run(platform)["failed_before_call"] == 1
    assert platform.count() == 0 and pub(db, aid).status == "failed" and sb.baseline_of(db, cid) is None


@pytest.fixture
def by_hand(web, gw, db, monkeypatch):
    """Владелец проекта в кабинете, статья согласована, площадка не подключена."""
    sign_in(web)
    cid = client_of(db, "ivan").id
    db.add(Site(client_id=cid, url="https://srez.ru", metrika_counter_id=77, webmaster_host_id="https:srez.ru:443"))
    db.commit()
    aid = imp(db, cid).article_id
    approve(db, cid, aid)
    clock = {"now": T0}
    monkeypatch.setattr(manual_routes, "now", lambda: clock["now"])

    def state():
        row = next(r for r in web.get("/api/articles/%s/manual" % aid).json()["rows"] if r["channel"] == "site")
        return row["can_take"], row["reason"]

    return cid, clock, state, lambda: web.post("/api/articles/%s/manual/site/take" % aid, headers=HEADERS)


def test_manual_button_takes_baseline(by_hand, db):
    """Кнопка доступна, когда срез можно снять, и снимает его (1313-Д1)."""
    cid, _, state, take = by_hand
    collect(db, cid, *sb.REQUIRED_SOURCES)
    assert state() == (True, None) and sb.baseline_of(db, cid) is None  # просмотр ничего не пишет
    assert take().json() == {"taken": True}
    db.expire_all()
    assert sb.baseline_of(db, cid).sealed_role == "system"


def test_manual_button_starts_wait_and_explains_it(by_hand, db):
    cid, clock, state, take = by_hand
    collect(db, cid, "speed")
    assert state() == (True, None)
    r = take()
    assert (r.status_code, r.json()["error"]) == (409, "baseline_wait")
    assert state() == (False, "baseline_wait") and take().json()["error"] == "baseline_wait"
    db.expire_all()
    assert sb.baseline_of(db, cid) is None
    clock["now"] = T0 + sb.WAIT
    assert state() == (True, None) and take().status_code == 200
    db.expire_all()
    assert items(db, cid)["goals"][1] == "not_collected"


def test_manual_button_is_left_to_person_without_numbers(by_hand, db):
    cid, clock, state, take = by_hand
    assert take().json()["error"] == "baseline_wait"
    clock["now"] = T0 + sb.WAIT
    assert state() == (False, "baseline_missing") and take().json()["error"] == "baseline_missing"
    sb.create(db, cid, admin_user(db), control_url="https://srez.ru/")
    db.commit()
    assert state() == (False, "baseline_unsealed") and take().json()["error"] == "baseline_unsealed"


def test_another_counter_is_awaited_anew(db):
    """Ожидание прежнего счетчика новому не засчитывается."""
    cid, _ = ready(db)
    collect(db, cid, "speed", "indexing", "search")
    run(Platform())
    assert sb.auto_plan(db, cid, T0 + sb.WAIT)[0] == "seal"
    db.scalar(select(Site).where(Site.client_id == cid)).metrika_counter_id = 99
    db.commit()
    assert sb.auto_plan(db, cid, T0 + sb.WAIT)[0] == "wait"


def test_sources_of_one_object_wait_separately(db):
    """У индексации и поиска один объект Вебмастера, но срок у каждого свой."""
    cid, _ = ready(db)
    collect(db, cid, "speed", "indexing", "goals")
    run(Platform())  # ждем поиск
    db.execute(text("DELETE FROM site_metric WHERE source = 'indexing'"))
    db.commit()
    assert sb.auto_plan(db, cid, T0 + sb.WAIT)[0] == "wait"


@pytest.mark.parametrize("change", ["attempted_at = now() - interval '40 days'", "subject = '55'"])
def test_old_or_foreign_empty_period_is_still_awaited(db, change):
    cid, _ = ready(db)
    collect(db, cid, "speed", "indexing", "search")
    site = db.scalar(select(Site).where(Site.client_id == cid))
    sh.record_error(db, cid, "goals", sh.subject_of("goals", site), "no_rows")
    db.execute(text("UPDATE site_metric SET %s WHERE source = 'goals'" % change))
    db.commit()
    assert queue(db, cid) == "baseline_wait"


def test_number_of_another_object_does_not_restart_wait(db):
    cid, _ = ready(db)
    collect(db, cid, "speed", "indexing", "search")
    run(Platform(), T0 - timedelta(days=60))  # ждем цели
    collect(db, cid, "goals")
    db.execute(text("UPDATE site_metric SET subject = '55', fetched_at = :t WHERE source = 'goals'"),
               {"t": T0 - timedelta(days=40)})
    db.commit()
    assert sb.auto_plan(db, cid, T0)[0] == "seal"


def test_manual_button_checks_article_before_baseline(by_hand, db):
    """Срез печатается последним: статья, которую вручную не выпустить, его не трогает и ожидания не начинает."""
    cid, _, state, take = by_hand
    db.execute(text("UPDATE article SET html = html || ' '"))
    db.commit()
    assert take().json()["error"] == "text_changed" and state() == (False, "text_changed")
    assert db.scalar(text("SELECT count(*) FROM audit_log WHERE action LIKE 'baseline_%'")) == 0


def test_manual_button_is_offered_once_while_numbers_arrive(by_hand, db):
    """Числа приходят по очереди: кнопка не зовет нажать снова, пока срез не готов (1313-С5)."""
    cid, clock, state, take = by_hand
    collect(db, cid, "speed")
    assert take().json()["error"] == "baseline_wait"
    clock["now"] = T0 + timedelta(hours=20)
    collect(db, cid, "goals")
    assert state() == (False, "baseline_wait")
    collect(db, cid, "indexing", "search")
    assert state() == (True, None) and take().json() == {"taken": True}


@pytest.mark.parametrize("first", [("indexing", "search", "goals"), ()])
def test_manual_button_works_soon_after_daily_collection(by_hand, db, first):
    """Скорость не собирается, остальное собирают раз в сутки, клиент нажимает через час после сбора (1313-Д9)."""
    cid, clock, state, take = by_hand
    collect(db, cid, *first, hours=1)
    assert take().json()["error"] == "baseline_wait"
    codes = []
    for day in range(1, 5):
        clock["now"] = T0 + timedelta(days=day)
        collect(db, cid, "indexing", "search", "goals", hours=1)
        if state()[0]:
            codes.append((day, take().status_code))
        if sb.baseline_of(db, cid) is not None:
            break
    # числа уже были при первом нажатии: на второй день; пришли позже: одно нажатие дает им 6 часов
    assert codes == ([(2, 200)] if first else [(2, 409), (3, 200)])


def test_publisher_is_not_held_by_frequent_collection(db):
    cid, _ = ready(db)
    platform = Platform()
    for hour in range(0, 27):  # скорость не приходит, остальное собирают каждый час
        collect(db, cid, "indexing", "search", "goals", hours=0)
        run(platform, T0 + timedelta(hours=hour))
        assert platform.count() == (1 if hour >= 26 else 0)


def test_manual_button_counts_numbers_collected_long_ago_at_once(by_hand, db):
    """Число пришло, пока клиент не нажимал: 6 часов отсчитываются от сбора, второе нажатие не нужно."""
    cid, clock, state, take = by_hand
    assert take().json()["error"] == "baseline_wait"
    clock["now"] = T0 + timedelta(days=2)
    collect(db, cid, "goals", hours=7)
    assert state() == (True, None) and take().json() == {"taken": True}
