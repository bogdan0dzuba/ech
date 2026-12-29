"""Суточная проверка доступов к репозиторию сайта и сверка установок приложения GitHub (Issue #824, решение 895 (1))."""
import time
from datetime import date, timedelta
from types import SimpleNamespace

import pytest
from sqlalchemy import select, text
from test_github_app import INSTALL, REPO_ID, FakeApp, appenv, back, callback, fake, start  # noqa: F401 - фикстуры
from test_github_app import owner_with_site as app_owner_with_site
from test_github_app import row as app_row

from echo_api import github_app as app_gh
from echo_api import repo_access, repo_health
from echo_api.database import session_factory
from echo_api.models import AuditLog, Client

ECH, OWNER = 1488787173, 90786425


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch):
    for name in ("ECHO_GH_GUARDED_ACCOUNTS", "ECHO_GH_GUARDED_REPO_IDS", "ECHO_GH_PROTECTED_REPO_IDS"):
        monkeypatch.delenv(name, raising=False)


class Notes(list):
    def __init__(self, ok=True):
        super().__init__()
        self.ok = ok

    def __call__(self, text):
        self.append(text)
        return self.ok


def unlimit(db):
    db.execute(text("UPDATE repo_access SET last_check_at = now() - interval '1 hour'"))
    db.commit()


def connected(web, db, fake):  # noqa: F811
    app_owner_with_site(web)
    assert back(callback(web, start(web)))["connected"] == "github"
    unlimit(db)
    return db.scalar(select(Client.slug))


def recheck(fake, notes):  # noqa: F811
    gw = app_gh.get_gateway()
    checker = repo_access.Checker(transport=fake.transport(), app=gw)
    return repo_health.recheck_all(session_factory(), checker, time.monotonic() + 60, notes)


def test_daily_recheck_flags_guarded_repo_and_tells_team(web, db, fake):  # noqa: F811
    slug = connected(web, db, fake)
    notes = Notes()
    assert recheck(fake, notes) == {"ok": 1}
    assert notes == [] and app_row(db).status == "active"
    unlimit(db)
    fake.gh.owner_id = OWNER  # репозиторий перенесли в аккаунт под охраной
    assert recheck(fake, notes) == {"needs_action": 1}
    assert app_row(db).status == "needs_action" and app_row(db).reason == "repo_not_allowed"
    cid = db.scalar(select(Client.id).where(Client.slug == slug))
    assert len(notes) == 1 and "\nacme.example\n- Доступ не годится: repo_not_allowed.\n" in notes[0]
    assert "/admin/clients/%s" % cid in notes[0] and "acme-web" not in notes[0]
    assert "<h4>acme.example</h4><table" in notes[0].rich
    role = db.scalar(select(AuditLog.actor_role).where(AuditLog.action == "repo.check").order_by(AuditLog.id.desc()))
    assert role == "system"
    unlimit(db)
    assert recheck(fake, notes) == {}  # needs_action ждет клиента и не проверяется каждый день


def test_transient_failure_and_recent_check_do_not_change_status(web, db, fake):  # noqa: F811
    connected(web, db, fake)
    notes = Notes()
    fake.token_status = 502
    assert recheck(fake, notes) == {"transient": 1}
    assert app_row(db).status == "active" and notes == []
    fake.token_status = None
    # клиент только что проверял сам: тот же предел частоты, строка пропускается
    assert recheck(fake, notes) == {"recent": 1}


def test_removed_app_found_daily_and_alert_failure_counted(web, db, fake):  # noqa: F811
    connected(web, db, fake)
    fake.token_status = 404
    notes = Notes(ok=False)
    counts = recheck(fake, notes)
    assert counts == {"needs_action": 1, "alert_failed": 1} and repo_health.failed(counts)
    assert app_row(db).reason == "app_removed"


def test_held_client_is_not_checked(web, db, fake):  # noqa: F811
    connected(web, db, fake)
    db.execute(text("UPDATE client SET status = 'closed'"))
    db.commit()
    assert recheck(fake, Notes()) == {}


def test_out_of_time_counts_not_checked(web, db, fake):  # noqa: F811
    connected(web, db, fake)
    checker = repo_access.Checker(transport=fake.transport(), app=app_gh.get_gateway())
    notes = Notes()
    counts = repo_health.recheck_all(session_factory(), checker, time.monotonic() - 1, notes)
    # Issue #1023: не хватило времени, но доступ проверялся недавно: обход по кругу, не сбой и без оповещения
    assert counts == {"not_checked": 1} and not repo_health.failed(counts) and notes == []


def test_access_unchecked_longer_than_stale_days_fails_and_tells_team(web, db, fake):  # noqa: F811
    connected(web, db, fake)
    db.execute(text("UPDATE repo_access SET checked_at = now() - interval '4 days', "
                    "created_at = now() - interval '10 days'"))
    db.commit()
    checker = repo_access.Checker(transport=fake.transport(), app=app_gh.get_gateway())
    notes = Notes()
    counts = repo_health.recheck_all(session_factory(), checker, time.monotonic() - 1, notes)
    assert counts == {"not_checked": 1, "stale": 1} and repo_health.failed(counts)
    assert len(notes) == 1 and "дольше 3 суток" in notes[0] and "RECHECK_LIMIT" in notes[0]
    db.execute(text("UPDATE repo_access SET checked_at = now() - interval '2 days'"))  # в пределах срока
    db.commit()
    assert repo_health.recheck_all(session_factory(), checker, time.monotonic() - 1, Notes()) == {"not_checked": 1}


# ---- сверка установок -------------------------------------------------------------------------------------------

def scan(f, notes, deadline=60.0):
    return repo_health.scan_installations(app_gh.Gateway(transport=f.transport()), time.monotonic() + deadline, notes)


def test_scan_clean_installations_is_silent(appenv):  # noqa: F811
    f = FakeApp()
    notes = Notes()
    assert scan(f, notes) == {"installations": 1}
    assert notes == []
    reqs = [body for _, body in f.token_requests]
    assert reqs == [{"permissions": {"metadata": "read"}}]  # ключ только на чтение состава, без содержимого


def test_scan_finds_whole_account_and_product_repos(appenv, monkeypatch):  # noqa: F811
    f = FakeApp()
    # установка владельца: «All repositories», внутри ech и репозиторий статей из разрешенного списка
    f.installs[9100] = {"account": "owner", "owner_id": OWNER, "app_id": int(f.installs[INSTALL]["app_id"]),
                        "repos": [(ECH, "owner/ech", True), (777, "owner/blog", True), (778, "owner/other", True)]}
    f.whole.add(9100)
    monkeypatch.setenv("ECHO_GH_GUARDED_REPO_IDS", "777")
    # клиент: перенесенный к нему репозиторий продукта (запрет по номеру в любом аккаунте)
    monkeypatch.setenv("ECHO_GH_PROTECTED_REPO_IDS", "4242")
    f.installs[INSTALL]["repos"].append((4242, "acme-web/content", True))
    notes = Notes()
    counts = scan(f, notes)
    assert counts == {"installations": 2, "guarded": 1, "whole_guarded": 1, "outside": 3}
    assert len(notes) == 1
    text_ = notes[0]
    assert "установка 9100: все репозитории аккаунта, репозиториев продукта или вне разрешенного списка: 2" in text_
    assert "установка %d: репозиториев продукта или вне разрешенного списка: 1" % INSTALL in text_
    assert "Only select repositories" in text_
    for name in ("ech", "acme-web", "owner/", str(ECH), "4242"):
        assert name not in text_.replace("Echo AI", "").replace("Echo-AI-clients", "")


def test_scan_selected_guarded_install_with_allowed_repo_only_is_clean(appenv, monkeypatch):  # noqa: F811
    f = FakeApp()
    f.installs[INSTALL]["owner_id"] = OWNER
    monkeypatch.setenv("ECHO_GH_GUARDED_REPO_IDS", str(REPO_ID))
    notes = Notes()
    assert scan(f, notes) == {"installations": 1, "guarded": 1}
    assert notes == []


def test_scan_suspended_removed_and_failures(appenv):  # noqa: F811
    f = FakeApp()
    f.suspended.add(INSTALL)
    notes = Notes()
    assert scan(f, notes) == {"installations": 1, "suspended": 1} and notes == []
    assert f.token_requests == []  # у приостановленной ключ не выпускаем
    f.suspended.clear()
    f.token_status = 404  # удалили между списком и чтением состава
    assert scan(f, notes) == {"installations": 1, "gone": 1} and notes == []
    f.token_status = 502
    counts = scan(f, notes)
    assert counts == {"installations": 1, "scan_failed": 1} and repo_health.failed({"app_scan_failed": 1})
    assert "состав не прочитан (network)" in notes[-1]


def test_scan_not_configured_and_list_failure(appenv, monkeypatch):  # noqa: F811
    f = FakeApp()
    monkeypatch.delenv("ECHO_GH_APP_PRIVATE_KEY_B64")
    notes = Notes()
    assert scan(f, notes) == {"not_configured": 1} and notes == []
    assert not repo_health.failed({"app_not_configured": 1})


def test_scan_out_of_time(appenv):  # noqa: F811
    f = FakeApp()
    notes = Notes()
    day = next(date(2026, 12, d) for d in range(1, 4) if date(2026, 12, d).toordinal() % 3 == INSTALL % 3)
    counts = repo_health.scan_installations(app_gh.Gateway(transport=f.transport()), -1.0, notes, today=day)
    # Д1 приемки PR 1028: срок кончился раньше окна: сдвиг по дням его не догонит, это сбой с находкой
    assert counts == {"not_checked": 1, "scan_timeout": 1} and repo_health.failed({"app_scan_timeout": 1})
    assert len(notes) == 1 and "из установок этого дня не разобрано 1" in notes[0]
    assert not repo_health.failed({"app_not_checked": 3})  # не хватило времени на чужие корзины: не сбой


class Many:
    """Шлюз со многими установками на своих часах: `fits` штук помещаются в срок, дальше время кончилось."""

    def __init__(self, ids, fits, monkeypatch):
        self.ids, self.fits, self.read = list(ids), fits, []
        monkeypatch.setattr(repo_health, "time", SimpleNamespace(monotonic=lambda: float(len(self.read))))

    def installations(self):
        return [app_gh.Installation(i, 5000 + i, False, False) for i in self.ids]

    def installation_repos(self, iid):
        self.read.append(iid)
        return []

    def night(self, k):
        self.read.clear()
        notes = Notes()
        counts = repo_health.scan_installations(self, self.fits - 0.5, notes, today=date(2026, 12, 18) + timedelta(k))
        assert counts["installations"] == len(self.read) and counts["installations"] + counts["not_checked"] == len(
            self.ids)
        return set(self.read), counts, notes


def test_thousand_installations_fit_one_night(appenv, monkeypatch):  # noqa: F811
    """Issue #1030: предела по числу нет, все установки 1000 клиентов сверяются каждую ночь: пропущенный прогон
    догоняет следующий."""
    gw = Many(range(1, 1001), 1000, monkeypatch)
    seen, counts, notes = gw.night(0)
    assert len(seen) == 1000 and counts == {"installations": 1000} and notes == []
    # запас под 1000 клиентов: секунда с небольшим на установку, треть доступов за ночь при 2,7 секунды на доступ
    assert repo_health.SCAN_LIMIT == 1200 and repo_health.RECHECK_LIMIT == 900


def test_short_of_time_every_installation_still_in_three_days(appenv, monkeypatch):  # noqa: F811
    """С1 приемки «сломай» PR 1028: времени меньше, чем на все: первой идет корзина дня installation_id % 3, она не
    зависит от ухода и прихода соседей; остаток времени догоняет вчерашнюю корзину (пропущенный прогон)."""
    gw = Many([1, 2, 3, 4, 5], 2, monkeypatch)
    last = {}
    for k in range(9):
        if k == 3:
            gw.ids = [2, 3, 4, 5, 9]
        seen, counts, notes = gw.night(k)
        assert notes == [] and "scan_timeout" not in counts
        for iid in seen:
            assert k - last.get(iid, k) <= 3
            last[iid] = k
    assert all(last[iid] >= 6 for iid in gw.ids)
    gw = Many(range(1, 31), 20, monkeypatch)  # помещаются две корзины из трех, ночь 1 пропущена
    today = (date(2026, 12, 18) + timedelta(2)).toordinal() % 3
    assert gw.night(2)[0] == {i for i in gw.ids if i % 3 in (today, (today - 1) % 3)}  # своя корзина и ночи 1


def test_overfull_bucket_alerts_and_rest_is_not_the_same(appenv, monkeypatch):  # noqa: F811
    """Issue #1030, п. 2: корзина дня не помещается: сбой и оповещение команде, а не одни и те же первые каждый раз."""
    gw = Many(range(3, 91, 3), 10, monkeypatch)  # все 30 установок в одной корзине
    mine = [k for k in range(60) if (date(2026, 12, 18) + timedelta(k)).toordinal() % 3 == 0]
    seen = set()
    for k in mine:
        got, counts, notes = gw.night(k)
        assert counts == {"installations": 10, "not_checked": 20, "scan_timeout": 1}
        assert repo_health.failed({"app_scan_timeout": 1})
        assert len(notes) == 1 and "из установок этого дня не разобрано 20" in notes[0]
        assert "Шаг команде" in notes[0] and "Configure" not in notes[0]  # С2: шаг у команды, не у владельца
        seen |= got
    assert seen == set(gw.ids)


def test_run_prefixes_scan_counters(web, db, fake):  # noqa: F811
    connected(web, db, fake)
    counts = repo_health.run(session_factory(), repo_access.Checker(transport=fake.transport(),
                                                                    app=app_gh.get_gateway()),
                             app_gh.get_gateway(), Notes())
    assert counts == {"ok": 1, "app_installations": 1}
    assert not repo_health.failed(counts)


def test_reach_check_runs_daily_within_the_common_deadline(web, db, fake, monkeypatch):  # noqa: F811
    from collections import Counter

    from echo_api import repo_reach

    seen, at, gw = [], time.monotonic(), app_gh.get_gateway()

    def run_all(deadline, deps, notify):
        seen.append(round(deadline - at, -1))
        assert deps.gateway() is gw
        return Counter(bad=1, alert_failed=1)

    monkeypatch.setattr(repo_reach, "run_all", run_all)
    checker = repo_access.Checker(transport=fake.transport(), app=gw)
    for until in (None, at + 50, at + 9000):
        counts = repo_health.run(session_factory(), checker, gw, Notes(), reach_until=until)
        assert (counts["reach_bad"], counts["reach_alert_failed"]) == (1, 1) and repo_health.failed(counts)
    assert seen == [repo_health.REACH_LIMIT, 50, repo_health.REACH_LIMIT]
    assert not repo_health.failed({"ok": 1, "reach_bad": 1, "reach_later": 1})  # отказ и сбой сети прогон не роняют
    monkeypatch.setattr(repo_reach, "run_all", lambda *a: 1 / 0)
    assert repo_health.run(session_factory(), checker, gw, Notes())["reach_error"] == 1


def test_deletion_revoke_of_app_access_says_client_must_remove_app(web, db, fake):  # noqa: F811
    """Удаление данных: у доступа через приложение отзывать нечего, итог erased_client_must_revoke, а не
    not_confirmed (Issue #824, п. 4); у нас привязка стерта."""
    from echo_api import deletion_revoke

    class NoRepo:
        def revoke(self, token):
            raise AssertionError("у приложения отзывать нечего")

    connected(web, db, fake)
    cid = db.scalar(select(Client.id))
    gw = deletion_revoke.Gateways(repo=NoRepo())
    assert deletion_revoke._repo(db, cid, gw) == "erased_client_must_revoke"  # noqa: SLF001
    assert app_row(db).status == "revoked" and app_row(db).installation_id is None
    assert deletion_revoke._repo(db, cid, gw) == "none"  # noqa: SLF001


def test_token_health_main_runs_repo_health_and_reports_failure(monkeypatch, capsys):
    from collections import Counter

    from echo_api import token_health

    for mod in ("index_gate", "article_contribution", "article_reading", "fresh_numbers", "article_results",
                "post_results", "google_metrics", "metrika_collect", "webmaster_collect", "metric_days",
                "search_problems", "page_check"):
        monkeypatch.setattr("echo_api.%s.run" % mod, lambda *a, **k: Counter())
    monkeypatch.setattr("echo_api.threads_access.daily", lambda *a, **k: Counter())  # профили Threads (#1133)
    monkeypatch.setattr(token_health, "run", lambda *a, **k: Counter(ok=1))
    monkeypatch.setattr("echo_api.database.session_factory", lambda: None)
    until = []
    monkeypatch.setattr("echo_api.repo_health.run",
                        lambda *a, reach_until: until.append(reach_until) or Counter(ok=2, app_installations=1))
    assert token_health.main() == 0
    assert 0 < until[0] - time.monotonic() <= token_health.METRICS_DEADLINE
    assert "итог сверки репозиториев: app_installations=1, ok=2" in capsys.readouterr().out
    monkeypatch.setattr("echo_api.repo_health.run", lambda *a, **k: Counter(app_scan_failed=1))
    assert token_health.main() == 1
    monkeypatch.setattr("echo_api.repo_health.run", lambda *a, **k: 1 / 0)
    assert token_health.main() == 1


def test_stale_skips_rows_tried_this_run(web, db, fake, monkeypatch):  # noqa: F811
    """Д3 приемки PR 1028: reconnect_needed, busy, error времени проверки не ставят; такая строка, пробованная в этом
    прогоне, в stale не идет (причина не в нехватке времени), непробованная идет."""
    import types

    connected(web, db, fake)
    clone(db, 1)
    old(db)
    real = time.monotonic

    def broken(*a, **k):
        monkeypatch.setattr(repo_health, "time", types.SimpleNamespace(monotonic=lambda: real() + 10 ** 6))
        raise RuntimeError("сбой")

    monkeypatch.setattr(repo_access, "recheck", broken)
    notes = Notes()
    counts = repo_health.recheck_all(session_factory(), None, real() + 60, notes)
    assert counts == {"error": 1, "not_checked": 1, "stale": 1}
    assert len(notes) == 1 and "1 доступов" in notes[0]


def clone(db, n):
    """Еще n клиентов с копией доступа первого (свой номер репозитория: он уникален)."""
    import uuid

    from echo_api.models import RepoAccess

    cols = [c.name for c in RepoAccess.__table__.columns if c.name not in ("id", "client_id")]
    first = db.scalar(text("SELECT client_id FROM repo_access LIMIT 1"))
    for k in range(1, n + 1):
        other = Client(name="Другой %d" % k, slug="drugoy-%d" % k)
        db.add(other)
        db.flush()
        sel = ", ".join("repository_id + %d" % k if c == "repository_id" else c for c in cols)
        db.execute(text("INSERT INTO repo_access (id, client_id, %s) SELECT :id, :cid, %s FROM repo_access "
                        "WHERE client_id = :first" % (", ".join(cols), sel)),
                   {"id": uuid.uuid4(), "cid": other.id, "first": first})
    db.commit()


def old(db, where="TRUE"):
    db.execute(text("UPDATE repo_access SET checked_at = now() - interval '4 days', "
                    "created_at = now() - interval '10 days' WHERE " + where))
    db.commit()


def nothing_tried(notes):
    return repo_health.recheck_all(session_factory(), None, time.monotonic() - 1, notes)


def test_stale_counts_every_old_row_and_never_checked_by_creation(web, db, fake):  # noqa: F811
    """Мутации «сломай» PR 1028: сумма, coalesce(checked_at, created_at), alert_failed."""
    connected(web, db, fake)
    clone(db, 2)
    old(db)
    db.execute(text("UPDATE repo_access SET checked_at = NULL WHERE client_id IN "
                    "(SELECT id FROM client WHERE slug = 'drugoy-1')"))  # не проверялся ни разу, создан давно
    db.commit()
    notes = Notes(ok=False)
    counts = nothing_tried(notes)
    assert counts == {"not_checked": 3, "stale": 3, "alert_failed": 1}
    db.execute(text("UPDATE repo_access SET created_at = now() - interval '1 day' WHERE checked_at IS NULL"))
    db.commit()  # создан вчера и еще не проверялся: не давний
    assert nothing_tried(Notes()) == {"not_checked": 3, "stale": 2}


def test_stale_ignores_held_clients_and_needs_action(web, db, fake):  # noqa: F811
    """Обязательные тесты «сломай» PR 1028 (мутации 3 и 4): остановленный клиент и доступ в needs_action не
    проверяются по кругу и не дают stale, иначе каждый прогон с нехваткой времени был бы красным."""
    connected(web, db, fake)
    clone(db, 2)
    old(db)
    db.execute(text("UPDATE client SET status = 'closed' WHERE slug = 'drugoy-1'"))
    db.execute(text("UPDATE repo_access SET status = 'needs_action', reason = 'token_invalid' WHERE client_id IN "
                    "(SELECT id FROM client WHERE slug = 'drugoy-2')"))
    db.commit()
    counts = nothing_tried(Notes())
    assert counts == {"not_checked": 1, "stale": 1}
