"""«Состояние движка» (Issue #1100): только super_admin, только счетчики, числа те же, что в `server-verify`."""
import json
import re
from datetime import timedelta

import pytest
from helpers import sign_in
from sqlalchemy import select, update

from echo_api import google_oauth as go
from echo_api import job_health, numbers_summary, publish_connection, site_health
from echo_api.admin_engine_routes import _site_state, overview
from echo_api.models import (
    AdminAccess,
    AppUser,
    Article,
    Client,
    Connection,
    JobHealth,
    Publication,
    Site,
    SiteMetric,
    TgChannel,
    now,
)
from echo_api.publishing import crosspost
from echo_api.publishing.__main__ import status as publisher_status

PATH = "/api/admin/engine"


def _seed(db):
    a = Client(name="Первый", slug="first", status="active")
    b = Client(name="Второй", slug="second", status="trial")
    db.add_all([a, b])
    db.flush()
    db.add(Site(client_id=a.id, url="https://secret-site.test", engine="unknown", metrika_counter_id=123))
    db.add(Connection(client_id=a.id, provider="yandex", provider_uid="uid", status="active"))
    db.add(Connection(client_id=b.id, provider="google", provider_uid="uid", status="needs_action"))
    for i, state in enumerate(("published", "pending", "failed", "unknown")):
        article = Article(client_id=a.id, slug="article-%d" % i, title="Статья", html="<p>Текст</p>",
                          html_sha256="a" * 64, content_sha256="b" * 64, merge_sha="c" * 40)
        db.add(article)
        db.flush()
        db.add(Publication(client_id=a.id, article_id=article.id, channel="site", idempotency_key="key-%d" % i,
                           status=state, needs_human=state == "unknown", alert_pending=state == "failed"))
    db.commit()
    job_health.ok("tariff")
    for _ in range(3):
        job_health.failed("client_mail", "TimeoutError")
    return a, b


def test_only_platform_owner_can_read(web, db, monkeypatch):
    assert web.get(PATH).status_code == 401
    monkeypatch.setenv("ECHO_SUPERADMIN_YANDEX_LOGIN", "other-owner")
    sign_in(web)
    assert web.get(PATH).status_code == 403
    user = db.scalar(select(AppUser).where(AppUser.yandex_login == "ivan"))
    user.platform_role = "admin"
    db.commit()
    response = web.get(PATH)
    assert response.status_code == 403 and response.json()["error"] == "super_admin_only"
    user.platform_role = "super_admin"
    db.commit()
    response = web.get(PATH)
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"


def test_counts_and_nothing_about_a_client(db):
    a, _ = _seed(db)
    result = overview(db)
    assert result["clients"] == {"total": 2, "deleted": 0, "failed": 0}
    assert result["connections"] == {"yandex": {"active": 1, "needs_action": 0, "revoked": 0, "none": 1},
                                     "google": {"active": 0, "needs_action": 1, "revoked": 0, "none": 1}}
    assert set(result["sources"]) == {"goals", "indexing", "google_search", "google_traffic", "speed"}
    assert result["publications"]["statuses"] == {"published": 1, "pending": 1, "failed": 1, "unknown": 1}
    assert result["publications"]["alerts_overdue"] == 0  # только что: таймер еще доставит
    assert result["attention"]["failed"] == 1 and result["attention"]["unknown_needs_human"] == 1
    assert result["jobs"]["known"] == 2
    assert result["jobs"]["failing"] == [
        {"title": "Письма клиентам", "errors": 3, "last_ok_at": None, "overdue": False}]
    text = json.dumps(result, ensure_ascii=False)
    for hidden in ("secret-site", "first", "Первый", "Статья", "uid", str(a.id), "TimeoutError"):
        assert hidden not in text, hidden


def test_numbers_match_server_verify(db, capsys):
    """Экран и запуск `server-verify` (`echo-ctl numbers`, `publisher-status`) называют одни и те же числа."""
    _seed(db)
    result = overview(db)
    lines = numbers_summary.run()
    start = next(i for i, line in enumerate(lines) if line.startswith("totals "))
    totals = {name: {k: int(v) for k, v in re.findall(r"(\w+)=(\d+)", rest)}
              for name, rest in (line.strip().split(": ", 1) for line in lines[start + 1:-1])}
    for key, group in (("goals", "metrika"), ("indexing", "webmaster"), ("speed", "pagespeed")):
        assert result["sources"][key] == totals[group], key
    # у Google «не подключено» названо своим словом, `numbers` пишет его как no_data
    for key, group in (("google_search", "gsc"), ("google_traffic", "ga4")):
        assert sum(result["sources"][key].values()) == sum(totals[group].values()), key
    assert "clients=%d" % result["clients"]["total"] in lines[0]
    assert "known=%d/%d" % (result["jobs"]["known"], result["jobs"]["total"]) in lines[-1]
    assert "failing=client_mail/3/TimeoutError" in lines[-1]
    for provider in ("yandex", "google"):
        for status in ("active", "needs_action", "revoked", "none"):
            found = sum(line.startswith("  connection %s: status=%s " % (provider, status)) for line in lines)
            assert result["connections"][provider][status] == found, (provider, status)

    capsys.readouterr()
    assert publisher_status() == 0
    printed = capsys.readouterr().out.splitlines()
    for state, n in result["publications"]["statuses"].items():
        assert "%s %d" % (state, n) in printed
    assert "restore_check %d" % result["publications"]["restore_check"] in printed
    for name, n in result["attention"].items():
        assert "attention_%s %d" % (name, n) in printed


@pytest.mark.parametrize("error,age_days,state", [("forbidden", 0, "error"), ("no_rows", 0, "ok"), (None, 0, "ok"),
                                                  (None, 5, "stale")])
def test_google_collect_state_without_numbers(db, error, age_days, state):
    """Числа Google скрыты (решение 110), а сбой и остановка сбора видны, даже когда прежние числа есть."""
    a, _ = _seed(db)
    site = db.scalar(select(Site).where(Site.client_id == a.id))
    site.gsc_site_url = "sc-domain:secret-site.test"
    db.add(Connection(client_id=a.id, provider="google", provider_uid="g", status="active", scopes=go.GSC_SCOPE))
    seen = now() - timedelta(days=age_days)
    db.add(SiteMetric(client_id=a.id, source="google_search", subject=site_health.subject_of("google_search", site),
                      status="error" if error else "ok", error=error, data={"clicks": 7654321},
                      period_from=seen - timedelta(days=30), period_to=seen - timedelta(days=3), fetched_at=seen,
                      attempted_at=seen))
    db.commit()
    result = overview(db)
    assert result["sources"]["google_search"] == {state: 1, "no_data": 1}  # у второго клиента нет сайта
    assert result["sources"]["google_traffic"] == {"not_connected": 1, "no_data": 1}
    assert "7654321" not in json.dumps(result)


def test_deleted_project_is_counted_apart(db):
    _seed(db)
    gone = Client(name="Удален", slug="gone", status="deleted")
    db.add(gone)
    db.flush()
    db.add(Connection(client_id=gone.id, provider="yandex", provider_uid="uid", status="active"))
    db.commit()
    result = overview(db)
    assert result["clients"] == {"total": 2, "deleted": 1, "failed": 0}
    assert result["connections"]["yandex"] == {"active": 1, "needs_action": 0, "revoked": 0, "none": 1}
    assert sum(result["sources"]["goals"].values()) == 2


def test_announcements_count_only_when_switched_on(db):
    a, _ = _seed(db)
    db.add(TgChannel(client_id=a.id, status="active", chat_id="-1001", chat_title="Канал", created_at=now(),
                     updated_at=now()))
    db.commit()
    assert overview(db)["channels"] == {"tg": 0, "vk": 0, "threads": 0}  # канал есть, анонсы выключены
    crosspost.grant(db, a.id, "tg", "-1001", user_id=None, now=now())
    db.commit()
    assert overview(db)["channels"] == {"tg": 1, "vk": 0, "threads": 0}


def test_broken_client_does_not_break_the_screen(db, monkeypatch):
    a, b = _seed(db)
    from echo_api import publish_connection

    real = publish_connection.status
    def status(session, client_id, *args):
        if client_id == a.id:
            raise RuntimeError("секретный текст")
        return real(session, client_id, *args)

    monkeypatch.setattr(publish_connection, "status", status)
    result = overview(db)
    assert result["clients"]["failed"] == 1
    assert sum(result["site"].values()) == 1 and sum(result["sources"]["speed"].values()) == 1
    assert "секретный" not in json.dumps(result, ensure_ascii=False)


def test_job_failing_past_its_limit_is_overdue_even_without_fresh_errors(db):
    for hours in (13, 12, 8):
        job_health.failed("client_mail", "TimeoutError", now() - timedelta(hours=hours))
    assert [j["overdue"] for j in overview(db)["jobs"]["failing"]] == [True]


def test_two_old_errors_are_not_overdue(db):
    for hours in (13, 8):
        job_health.failed("client_mail", "TimeoutError", now() - timedelta(hours=hours))
    assert [j["overdue"] for j in overview(db)["jobs"]["failing"]] == [False]


def test_job_the_team_was_told_about_is_overdue(db):
    job_health.failed("client_mail", "TimeoutError")
    db.get(JobHealth, "client_mail").alerted_at = now()
    db.commit()
    assert [j["overdue"] for j in overview(db)["jobs"]["failing"]] == [True]


def test_last_notify_run_ignores_api_sweeps(db):
    assert overview(db)["jobs"]["last_run_at"] is None
    old = now() - timedelta(days=2)
    job_health.ok("tariff", old)
    job_health.watch("page_edit", True)
    assert overview(db)["jobs"]["last_run_at"].startswith(old.strftime("%Y-%m-%dT%H:%M"))


def test_alert_undelivered_for_an_hour_is_counted(db):
    _seed(db)
    db.execute(update(Publication).where(Publication.alert_pending.is_(True))
               .values(alert_since=now() - timedelta(hours=2)))
    db.commit()
    assert overview(db)["publications"]["alerts_overdue"] == 1


def test_format_the_client_confirms_is_the_clients_move():
    state = {"state": "team_pending", "reason": "format_pending", "format_wait": "confirm"}
    assert _site_state(state) == "action_required"
    assert _site_state({**state, "format_wait": "study"}) == "team_pending"
    assert _site_state({"state": "action_required", "reason": "no_site"}) == "no_site"


def test_broken_announcement_channel_is_counted(db):
    a, _ = _seed(db)
    db.add(TgChannel(client_id=a.id, status="needs_action", chat_id="-1001", chat_title="Канал", created_at=now(),
                     updated_at=now()))
    db.commit()
    assert overview(db)["channels_broken"] == 1


def test_silent_sweep_is_listed_once(db):
    job_health.watch("page_edit", True)
    row = db.get(JobHealth, "page_edit")
    row.last_run_at = now() - timedelta(hours=5)
    db.commit()
    jobs = overview(db)["jobs"]
    assert [j["title"] for j in jobs["silent"]] == ["Правка страниц"] and jobs["failing"] == []


def test_client_list_filters_by_the_reason_of_a_row(web, db, monkeypatch):
    """Строка «Требует человека» открывает «Клиентов» с теми же проектами, из которых сложено ее число."""
    a, b = _seed(db)
    # у первого: сломанный канал и сбой сбора Google; удаленный проект с теми же поломками в отбор не входит
    gone = Client(name="Удален", slug="gone", status="deleted")
    db.add(gone)
    db.flush()
    for client, chat in ((a, "-1001"), (gone, "-1002")):
        db.add(TgChannel(client_id=client.id, status="needs_action", chat_id=chat, chat_title="Канал",
                         created_at=now(), updated_at=now()))
    db.add(Connection(client_id=gone.id, provider="yandex", provider_uid="gone", status="needs_action"))
    site = db.scalar(select(Site).where(Site.client_id == a.id))
    site.gsc_site_url = "sc-domain:secret-site.test"
    db.add(Connection(client_id=a.id, provider="google", provider_uid="g", status="active", scopes=go.GSC_SCOPE))
    db.add(SiteMetric(client_id=a.id, source="google_search", subject=site_health.subject_of("google_search", site),
                      status="error", error="forbidden", data={}, period_from=now(), period_to=now(),
                      fetched_at=now(), attempted_at=now()))
    db.commit()
    real = publish_connection.status
    sites = {a.id: {"state": "error", "reason": "x"}, b.id: {"state": "team_pending", "reason": "x"}}
    monkeypatch.setattr(publish_connection, "status",
                        lambda session, cid, *args: sites.get(cid) or real(session, cid, *args))
    sign_in(web)
    user = db.scalar(select(AppUser).where(AppUser.yandex_login == "ivan"))
    user.platform_role = "super_admin"
    db.commit()

    def names(reason):
        data = web.get("/api/admin/clients", params={"reason": reason}).json()
        assert data["matched"] == data["counts"]["views"]["all"] == len(data["items"])
        return [row["name"] for row in data["items"]]

    assert names("google") == ["Второй"]
    assert names("yandex") == []  # единственное «переподключить Яндекс» у удаленного
    assert names("channels") == ["Первый"]
    assert names("google_search") == ["Первый"]
    assert names("site_error") == ["Первый"]
    assert names("site_pending") == ["Второй"]
    result = overview(db)
    for key in ("goals", "indexing", "google_search", "google_traffic", "speed"):
        assert len(names(key)) == result["sources"][key].get("error", 0) + result["sources"][key].get("stale", 0), key
    assert len(names("site_error")) == result["site"].get("error", 0)
    assert len(names("site_pending")) == result["site"].get("team_pending", 0)
    # устаревшие числа тоже поломка, а сбой расчета одного проекта не роняет отбор
    db.execute(update(SiteMetric).values(status="ok", error=None, fetched_at=now() - timedelta(days=5),
                                         attempted_at=now() - timedelta(days=5)))
    db.commit()
    assert names("google_search") == ["Первый"]

    def broken(session, cid, *args):
        if cid == b.id:
            raise RuntimeError("сбой")
        return sites[cid]

    monkeypatch.setattr(publish_connection, "status", broken)
    assert names("site_error") == ["Первый"]
    assert web.get("/api/admin/clients", params={"reason": "other"}).status_code == 422
    user.platform_role = "admin"
    db.add(AdminAccess(user_id=user.id, section="clients"))
    db.commit()
    assert web.get("/api/admin/clients").status_code == 200
    response = web.get("/api/admin/clients", params={"reason": "google"})
    assert response.status_code == 403 and response.json()["error"] == "super_admin_only"
