"""Сбой фоновой работы виден команде (echo_api.job_health, Issue #1635, находка 2). Без сети."""
import ast
import re
import threading
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest
from notify_support import restore_hold
from sqlalchemy import select, text, update

from echo_api import (
    alerts,
    bank_income,
    blog_sweep,
    client_mail,
    client_stall,
    google_site,
    job_health,
    numbers_summary,
    page_edit,
    page_improve,
    page_merge,
    site_plan_service,
    site_setup,
    weekly_report,
)
from echo_api.database import session_factory
from echo_api.models import JobHealth
from echo_api.notify import sender

ROOT = Path(__file__).resolve().parents[2]
START = datetime(2026, 12, 28, 9, 0, tzinfo=UTC)  # 12:00 по Москве
HOUR = timedelta(hours=1)


@pytest.fixture
def team(monkeypatch):
    """Чат команды: что пришло. answer: дошло ли сообщение."""
    class Team(list):
        answer = True

        def __call__(self, message):
            self.append(message)
            return self.answer

    box = Team()
    monkeypatch.setattr(alerts, "send", box)
    monkeypatch.setattr(alerts, "resolve_chat", lambda: "-100500")
    return box


def report(at):
    return job_health.report(session_factory(), now=at)


def row(db, job):
    db.expire_all()
    return db.get(JobHealth, job)


def fail_until(job, hours, start=START, error="KeyError"):
    """Ошибка каждый час от start, последняя через hours часов."""
    for n in range(hours + 1):
        job_health.failed(job, error, start + n * HOUR)
    return start + hours * HOUR


def broken(*_a, **_kw):
    raise KeyError("пароль и текст ошибки")


# ---- прогон echo-notify ----

def test_four_failing_works_give_one_message(db, team, monkeypatch, capsys):
    """Критерий задачи: четыре работы падают подряд, код выхода 0, команда узнает одним сообщением."""
    monkeypatch.setattr(weekly_report, "safe_run", broken)
    monkeypatch.setattr(client_stall, "run", broken)
    monkeypatch.setattr(client_mail, "run", broken)
    monkeypatch.setattr(bank_income, "run", broken)
    assert sender.main() == 0 and sender.main() == 0 and team == []  # срок еще не вышел
    db.execute(update(JobHealth).where(JobHealth.failing_since.is_not(None))
               .values(failing_since=JobHealth.failing_since - timedelta(hours=3)))
    db.commit()
    capsys.readouterr()
    for _ in range(3):
        assert sender.main() == 0
    assert "jobs_failing=4" in capsys.readouterr().out
    [message] = team
    for job in ("weekly_report", "stall", "client_mail", "bank_income"):
        assert job_health.JOBS[job].title in message and job_health.JOBS[job].title in message.rich
    assert message.count("KeyError") == 4 and "пароль" not in message + message.rich
    assert "Описание бота" not in message


def test_digest_failure_keeps_the_exit_code_and_is_recorded(db, team, monkeypatch):
    monkeypatch.setattr(sender.Runner, "run_once", broken)
    assert sender.main() == 1
    assert (row(db, "digest").errors, row(db, "digest").error) == (1, "KeyError")
    assert row(db, "alert_channel") is None  # запасной канал пишется только после удачных сводок


def test_every_work_of_the_run_is_known():
    works = [work.job for work in (*sender.WORKS, sender.CHANNEL)]
    sweeps = [name for name, job in job_health.JOBS.items() if job.sweep]
    assert sorted(works + sweeps) == sorted(job_health.JOBS)


def outcome(db, monkeypatch, result, hour=12, **work):
    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return START.replace(hour=hour - 3).astimezone(tz)

    monkeypatch.setattr(sender, "datetime", Clock)
    monkeypatch.setattr(client_mail, "run", lambda factory: result)
    before = row(db, "client_mail")
    base = (before.last_ok_at, before.errors) if before else (None, 0)
    sender.perform(sender.Work("client_mail", "mail_", "письма", "echo_api.client_mail:run", **work), sender.Counter())
    after = row(db, "client_mail")
    return ("failed" if after.errors > base[1] else "ok" if after.last_ok_at != base[0] else "idle"), after.error


BAD = {"broken": ("down", "failed"), "fine": ("sent",), "idle": ("mail_off",), "hours": "HOURS"}


@pytest.mark.parametrize("result, hour, expected", [
    ({"failed": 2}, 12, ("failed", "failed")),
    ({"down:OSError": 1}, 12, ("failed", "down")),
    ({"failed": 1, "sent": 1}, 12, ("ok", None)),
    ({"sent": 1}, 12, ("ok", None)),
    ({"failed": 0}, 12, ("ok", None)),
    ({}, 12, ("ok", None)),
    ({}, 23, ("idle", None)),  # ночью письма не идут: это не доказывает, что работа исправна
    ({"sent": 1}, 23, ("ok", None)),
    ({"mail_off": 1}, 12, ("idle", None)),
    ({"restore_hold": 1}, 12, ("idle", None)),
    ({"skipped_busy": 1}, 12, ("idle", None)),
    ("none", 12, ("ok", None)),
])
def test_counters_become_an_outcome(db, monkeypatch, result, hour, expected):
    assert outcome(db, monkeypatch, result, hour, **BAD) == expected


def test_names_of_counters_and_hours_exist_in_the_modules():
    """Счетчик переименовали, а таблица работ отстала: сбой снова стал бы невидимым."""
    for work in (*sender.WORKS, sender.CHANNEL):
        module, _, name = work.call.partition(":")
        home = __import__(module, fromlist=[name])
        assert callable(getattr(home, name))
        source = Path(home.__file__).read_text(encoding="utf-8")
        if work.job == "digest":
            source += (ROOT / "app/echo_api/notify/report.py").read_text(encoding="utf-8")
        if work.job == "tariff":
            source = (ROOT / "app/echo_api/work_access.py").read_text(encoding="utf-8")
        for key in (*work.broken, *work.fine, *work.idle):
            known = ('"' + key, key + "=", '"%s"' % key.removeprefix("rpt_"))
            assert any(x in source for x in known), (work.job, key)
        if work.hours:
            assert set(getattr(home, work.hours)) <= set(range(24))


# ---- сообщение ----

def test_message_waits_for_the_limit_and_is_not_repeated(db, team):
    at = fail_until("stall", 2)
    assert report(at) == 0 and team == []
    at = fail_until("stall", 0, at + HOUR)  # ровно три часа
    assert report(at) == 1 and len(team) == 1
    assert "Поиск застрявших клиентов: не удается с 28.12 12:00, последний удачный проход: не было" in team[0]
    assert "ошибок подряд: 4 (KeyError)" in team[0]
    for n in range(1, 30):
        job_health.failed("stall", "KeyError", at + n * HOUR)
        assert report(at + n * HOUR) == 1
    assert len(team) == 1


def test_success_ends_the_failure_and_the_next_one_is_told_again(db, team):
    at = fail_until("stall", 3)
    report(at)
    job_health.ok("stall", at + HOUR)
    healthy = row(db, "stall")
    assert (healthy.errors, healthy.failing_since, healthy.error, healthy.alerted_at) == (0, None, None, None)
    assert report(at + HOUR) == 0
    at = fail_until("stall", 3, at + 2 * HOUR, "OSError")
    assert report(at) == 1 and len(team) == 2
    assert "последний удачный проход: 28.12 16:00" in team[1] and "OSError" in team[1]


def test_idle_neither_repairs_nor_breaks(db, team):
    at = fail_until("stall", 3)
    job_health.idle("stall", at + timedelta(minutes=5))
    kept = row(db, "stall")
    assert (kept.errors, kept.failing_since, kept.last_error_at) == (4, START, at)
    assert kept.last_run_at == at + timedelta(minutes=5)
    assert report(at + timedelta(minutes=5)) == 1 and len(team) == 1
    job_health.idle("queue", at)
    assert (row(db, "queue").errors, row(db, "queue").last_ok_at) == (0, None)


def test_one_old_error_is_silent(db, team):
    """Работа упала вечером один раз, а ночью не запускается: сообщать нечего."""
    job_health.failed("client_mail", "KeyError", START)
    assert report(START + 5 * HOUR) == 0 and team == []
    job_health.failed("queue", "KeyError", START + 5 * HOUR)
    job_health.failed("client_mail", "KeyError", START + 5 * HOUR)
    assert report(START + 5 * HOUR) == 1
    assert "Письма клиентам" in team[0] and "кому напомнить" not in team[0]  # одна ошибка в соседней работе не сбой


def test_common_cause_comes_in_one_message(db, team):
    at = fail_until("digest", 1)  # срок сводок час
    fail_until("stall", 1)
    assert report(at) == 1 and len(team) == 1 and "Поиск застрявших клиентов" in team[0]
    at = fail_until("stall", 1, at + HOUR)
    job_health.failed("digest", "KeyError", at)
    assert at == START + 3 * HOUR and report(at) == 2 and len(team) == 1  # о застрявших уже сказали


def test_undelivered_message_is_retried_once_an_hour(db, team, capsys):
    team.answer = False
    at = fail_until("stall", 3)
    assert report(at) == 1 and report(at + timedelta(minutes=5)) == 1 and len(team) == 1
    assert "не доставлено" in capsys.readouterr().err and row(db, "stall").alerted_at is None
    team.answer = True
    job_health.failed("stall", "KeyError", at + HOUR)
    report(at + HOUR)
    report(at + HOUR + timedelta(minutes=5))
    assert len(team) == 2 and row(db, "stall").alerted_at == at + HOUR


def test_without_a_team_chat_nothing_is_spent(db, team, monkeypatch):
    monkeypatch.setattr(alerts, "resolve_chat", lambda: "")
    at = fail_until("stall", 3)
    assert report(at) == 1 and team == [] and row(db, "stall").alert_tried_at is None


def test_work_repaired_during_the_send_keeps_no_mark(db, team, monkeypatch):
    at = fail_until("stall", 3)
    monkeypatch.setattr(alerts, "send", lambda message: job_health.ok("stall", at) or True)
    report(at)
    assert row(db, "stall").alerted_at is None  # следующий сбой не промолчит


def test_removed_job_is_ignored(db, team):
    db.execute(text("INSERT INTO job_health (job, last_run_at, errors, failing_since, last_error_at) "
                    "VALUES ('gone', :t, 9, :t, :t)"), {"t": START})
    db.commit()
    assert report(START + 3 * HOUR) == 0 and team == []
    with pytest.raises(KeyError):
        job_health.ok("gone")


def test_unavailable_database_does_not_break_the_work(monkeypatch, caplog):
    monkeypatch.setattr("echo_api.database.session_factory", broken)
    job_health.ok("stall")
    assert job_health.sweep("blog", lambda: 3) == 3
    assert "итог фоновой работы не записан (KeyError)" in caplog.text and "пароль" not in caplog.text


def test_run_survives_a_failed_report(db, monkeypatch, capsys):
    monkeypatch.setattr(job_health, "report", broken)
    assert sender.main() == 0
    assert "сообщение не собрано (KeyError)" in capsys.readouterr().err


# ---- обходы внутри API ----

def test_silent_sweep_is_a_failure(db, team):
    job_health.ok("site_setup", START)
    job_health.ok("stall", START)  # работа прогона молчит вместе с самим прогоном: сообщать некому
    assert report(START + 3 * HOUR - timedelta(minutes=1)) == 0
    assert report(START + 3 * HOUR) == 1
    assert "Настройка сайтов: не удается с 28.12 12:00" in team[0] and "зависла или не запущена" in team[0]


def test_switch_off_removes_the_row_and_start_begins_the_count(db, team):
    job_health.ok("page_edit", START)
    job_health.watch("page_edit", False)
    assert row(db, "page_edit") is None
    job_health.ok("page_merge", START)
    job_health.watch("page_merge", True)  # сервер стоял неделю: молчание считаем с запуска
    assert row(db, "page_merge").last_run_at > datetime.now(UTC) - timedelta(minutes=1)
    assert row(db, "page_merge").last_ok_at == START
    assert report(datetime.now(UTC)) == 0


def all_failed(code="OSError"):
    raise job_health.AllFailed(code)


def test_empty_pass_does_not_hide_a_failing_project(db):
    """Проект, на котором обход спотыкается, повторяется раз в час, а между повторами проходы пустые."""
    for empty in (0, {"run": 0}, None):
        with pytest.raises(job_health.AllFailed):
            job_health.sweep("blog", all_failed)
        job_health.sweep("blog", lambda empty=empty: empty)
        assert row(db, "blog").errors > 0 and row(db, "blog").last_ok_at is None
    assert row(db, "blog").errors == 3
    job_health.sweep("blog", lambda: {"run": 0, "busy": 1})
    assert row(db, "blog").errors == 0
    with pytest.raises(KeyError):
        job_health.sweep("blog", broken)  # сорвался сам обход: пустой проход доказывает, что это прошло
    job_health.sweep("blog", lambda: 0)
    assert row(db, "blog").errors == 0


def test_sweep_writes_both_outcomes(db):
    job_health.sweep("blog", lambda: 1)
    assert row(db, "blog").last_ok_at is not None
    with pytest.raises(job_health.AllFailed):
        job_health.sweep("blog", all_failed)
    failed = row(db, "blog")
    assert (failed.errors, failed.error) == (1, "all:OSError")
    assert "не получается ни у одного проекта, ошибок подряд: 1 (OSError)" == job_health._reason(failed, "late")
    failed.error = "all:"
    assert "не получается ни у одного проекта, ошибок подряд: 1" == job_health._reason(failed, "late")


class Stop(BaseException):
    """Прервать вечный цикл обхода после одного прохода."""


SWEEPS = [(site_plan_service, ("site_plan",)), (site_setup, ("site_setup", "google_site")), (blog_sweep, ("blog",)),
          (page_edit, ("page_edit",)), (page_improve, ("page_improve",)), (page_merge, ("page_merge",))]


@pytest.mark.parametrize("module, jobs", SWEEPS, ids=[jobs[0] for _, jobs in SWEEPS])
@pytest.mark.parametrize("works", [True, False])
def test_each_sweep_leaves_its_outcome(db, monkeypatch, module, jobs, works):
    naps = []

    def nap(_seconds):
        naps.append(1)
        if len(naps) == 2:
            raise Stop

    def sweep(*_a, **_kw):
        if not works:
            raise KeyError("x")
        return {} if module is site_plan_service else 0

    monkeypatch.setattr(module.time, "sleep", nap)
    monkeypatch.setattr(module, "sweep_once", sweep)
    monkeypatch.setattr(google_site, "sweep_once", sweep)
    loop = getattr(module, "_sweep_loop", None) or module._loop
    with pytest.raises(Stop):
        loop(1, 1)
    for job in jobs:
        assert (row(db, job).last_ok_at is not None, row(db, job).errors) == (works, int(not works))


def any_site(*_a):
    return SimpleNamespace(where=lambda *_b: text("SELECT 1"))


def several(module, monkeypatch, outcomes):
    """Проход модуля по проектам, у которых заданные исходы: True получилось, False исключение."""
    left = iter(outcomes)
    ids = list(range(len(outcomes)))

    def one(*_a, **_kw):
        if not next(left):
            raise OSError("x")
        return {"ran": True}

    if module is blog_sweep:
        monkeypatch.setattr(blog_sweep, "due", lambda db, now: ids)
        monkeypatch.setattr(blog_sweep.blog, "get", lambda db, cid: SimpleNamespace(enabled=True))
        monkeypatch.setattr(blog_sweep, "select", any_site)
        monkeypatch.setattr(blog_sweep, "Site", SimpleNamespace(client_id=0))
        monkeypatch.setattr(blog_sweep.publish_connection, "check_blog", one)
        return blog_sweep.sweep_once(resolver=object())
    if module is page_improve:
        monkeypatch.setattr(page_improve, "_clients", lambda db: ids)
        monkeypatch.setattr(page_improve, "one_site", one)
        return page_improve.sweep_once(SimpleNamespace(factory=session_factory))
    if module is site_plan_service:
        monkeypatch.setattr(site_plan_service, "waiting_ids", lambda db, limit: ids)
        monkeypatch.setattr(site_plan_service, "select", any_site)
        monkeypatch.setattr(site_plan_service, "Site", SimpleNamespace(client_id=0))
        monkeypatch.setattr(site_plan_service, "waiting", lambda *_a: True)
        monkeypatch.setattr(site_plan_service, "try_acquire", lambda: True)
        monkeypatch.setattr(site_plan_service, "start", lambda *_a, **_kw: one() and SimpleNamespace(kind="run"))
        return site_plan_service.sweep_once(object(), object())
    monkeypatch.setattr(page_edit, "due", lambda db: ids)
    monkeypatch.setattr(page_edit, "advance", lambda *_a: "done" if next(left) else "error")
    return page_edit.sweep_once(SimpleNamespace(factory=session_factory))


@pytest.mark.parametrize("module", [blog_sweep, page_improve, site_plan_service, page_edit])
def test_pass_fails_only_when_no_project_worked(db, monkeypatch, module):
    for fine in ((), (True, False), (False, True)):
        several(module, monkeypatch, fine)
    with pytest.raises(job_health.AllFailed):
        several(module, monkeypatch, (False, False))


def test_merge_pass_fails_only_when_no_site_worked(db, monkeypatch):
    deps = SimpleNamespace(factory=session_factory)
    monkeypatch.setattr(page_merge, "_due", lambda: text("true"))
    monkeypatch.setattr(page_merge, "_form", lambda db, site_id: site_id)
    bad, good = uuid.uuid4(), uuid.uuid4()
    results = {bad: "error", good: "verified"}
    monkeypatch.setattr(page_merge, "advance", lambda batch_id, deps: results[batch_id])
    assert (page_merge.work(bad, deps), page_merge.work(good, deps)) == (False, True)
    monkeypatch.setattr(page_merge, "_form", lambda db, site_id: None)
    assert page_merge.work(bad, deps)  # делать нечего: не сбой
    monkeypatch.setattr(page_merge, "_form", broken)
    assert not page_merge.work(bad, deps)
    sites = SimpleNamespace(union=lambda *_a: text("SELECT 1 UNION SELECT 2 ORDER BY 1"))
    monkeypatch.setattr(page_merge, "select", lambda *_a: SimpleNamespace(where=lambda *_a: sites))
    monkeypatch.setattr(page_merge, "work", lambda site_id, deps: site_id == 2)
    assert page_merge.sweep_once(deps) == 2
    monkeypatch.setattr(page_merge, "work", lambda site_id, deps: False)
    with pytest.raises(job_health.AllFailed):
        page_merge.sweep_once(deps)


def test_google_part_goes_on_when_the_setup_part_fails(db, monkeypatch):
    calls, naps = [], iter([0])
    monkeypatch.setattr(site_setup.time, "sleep", lambda s: next(naps))
    monkeypatch.setattr(site_setup, "sweep_once", broken)
    monkeypatch.setattr(google_site, "sweep_once", lambda: calls.append(1))
    with pytest.raises(StopIteration):
        site_setup._sweep_loop(1, 1)
    assert calls == [1] and row(db, "site_setup").errors == 1 and row(db, "google_site").errors == 0


@pytest.mark.parametrize("module, jobs, switch", [
    (site_setup, ("site_setup", "google_site"), "ECHO_SITE_SETUP_SWEEP"),
    (page_edit, ("page_edit",), "ECHO_PAGE_EDIT_SWEEP"),
    (page_merge, ("page_merge",), "ECHO_PAGE_EDIT_SWEEP"), (page_improve, ("page_improve",), "ECHO_PAGE_IMPROVE")])
def test_start_follows_the_switch(db, monkeypatch, module, jobs, switch):
    class Thread:
        def __init__(self, *_a, **_kw):
            pass

        def start(self):
            pass

        def is_alive(self):
            return False

    monkeypatch.setattr(threading, "Thread", Thread)
    monkeypatch.setattr(module, "_sweeper", None)
    monkeypatch.setenv(switch, "on")
    assert module.start_sweeper() and all(row(db, job) is not None for job in jobs)
    monkeypatch.setenv(switch, "off")
    assert not module.start_sweeper() and all(row(db, job) is None for job in jobs)


# ---- строка для проверки на сервере ----

def test_numbers_line_shows_the_state(db):
    assert numbers_summary.run()[-1] == "jobs: known=0/%d succeeded=0 failing=- silent=-" % len(job_health.JOBS)
    job_health.ok("stall")
    job_health.failed("blog", "all:OSError")
    job_health.ok("site_plan", datetime.now(UTC) - 4 * HOUR)
    assert numbers_summary.run()[-1] == (
        "jobs: known=3/%d succeeded=2 failing=blog/1/all:OSError silent=site_plan" % len(job_health.JOBS))


@pytest.mark.parametrize("at", [START, START + 30 * HOUR])
def test_numbers_line_always_fits_the_server_filter(db, at):
    """ops/echo-ctl отвергает всю сводку из-за одной длинной строки или чужого знака."""
    for job in job_health.JOBS:
        job_health.failed(job, "all:" + "X" * 60, START)
    line = job_health.summary(db, at)
    assert len(line) <= 300 and re.fullmatch(r"[A-Za-z0-9 _=:.,()/+-]+", line)
    assert all(job in line for job in job_health.JOBS)


# ---- выключатели ----

# Чего в перечне echo-ctl нет намеренно. Причины: комментарий у PUBLIC_SWITCHES.
OWN_CHECK = {"ECHO_PAID_ACCESS", "ECHO_SALES_WORKSPACE", "ECHO_SIGNUP", "ECHO_SIGNUP_ALLOWLIST", "ECHO_COMPANY_PROFILE",
             "ECHO_GH_PROTECTED_REPO_IDS"}  # set-public ставит их со своей проверкой
OWNER_ONLY = {"ECHO_BLOG_IP", "ECHO_DNS_RESOLVERS", "ECHO_CONSENT_VERSION", "ECHO_GH_GUARDED_ACCOUNTS",
              "ECHO_GH_GUARDED_REPO_IDS", "ECHO_YANDEX_EMAIL", "ECHO_TILDA_SERVER", "ECHO_SUPERADMIN_YANDEX_LOGIN"}
NOT_SWITCHES = {  # адреса, пути, секреты и сведения о выпуске: задает установка сервера или сам запуск команды
    "ECHO_AGE_BIN", "ECHO_AI_BOTS_LISTEN", "ECHO_AI_BOTS_RELEASE", "ECHO_AI_BOTS_STATE", "ECHO_ALERT_CHANNEL",
    "ECHO_API_ORIGIN", "ECHO_APP_ORIGIN", "ECHO_AUDIT_CONSENT_VERSION", "ECHO_AUDIT_ORIGINS", "ECHO_COOKIE_SECURE",
    "ECHO_DELETION_ACTS_DIR", "ECHO_DELETION_AGE_RECIPIENT", "ECHO_DELETION_PLANS_DIR", "ECHO_FINANCE_DIR",
    "ECHO_GH_APP_CLIENT_ID", "ECHO_GH_APP_CLIENT_SECRET", "ECHO_GH_APP_ID", "ECHO_GH_APP_PRIVATE_KEY_B64",
    "ECHO_GH_APP_SLUG", "ECHO_IMPORT_COMMIT_TIME", "ECHO_IMPORT_SOURCE", "ECHO_MARKER_SECRET", "ECHO_MERGE_SHA",
    "ECHO_PORT", "ECHO_VERSION"}


def test_every_switch_in_the_code_can_be_set_on_the_server():
    """Новая настройка ECHO_*: либо в PUBLIC_SWITCHES, либо здесь с причиной. Имя, прочитанное через константу, тоже
    видно: проверка в ops/test-echo-ctl-set-public.sh его пропускает."""
    ctl = (ROOT / "ops/echo-ctl").read_text(encoding="utf-8")
    block = re.search(r"^PUBLIC_SWITCHES='([^']+)'", ctl, re.M).group(1)
    allowed = {line.split()[0] for line in block.splitlines()}
    used = set()
    for path in (ROOT / "app/echo_api").rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            value = node.value if isinstance(node, ast.Constant) else None
            if isinstance(value, str) and re.fullmatch(r"ECHO_[A-Z0-9_]+", value):
                used.add(value)
    assert used - allowed - OWN_CHECK - OWNER_ONLY - NOT_SWITCHES == set()
    assert (allowed | OWN_CHECK | OWNER_ONLY | NOT_SWITCHES) - used == set()  # перечисленного в коде уже нет


def test_hold_after_restore_is_not_a_failure(db, team):
    restore_hold(db)
    assert sender.main() == 0
    held = row(db, "client_mail")
    assert (held.last_ok_at, held.errors) == (None, 0) and team == []
    assert db.scalars(select(JobHealth.job).where(JobHealth.errors > 0)).all() == []
