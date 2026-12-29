"""Срок платного тарифа и оплаченный период начинаются в день выхода первой статьи на сайте."""
import uuid
from collections import Counter
from datetime import date, datetime, timedelta
from types import SimpleNamespace

import pytest
from sqlalchemy import select, text
from sqlalchemy.orm import Session
from test_admin_ai_keys import staff_user
from test_client_payments import H, add, boss, cid, clean, fixed_today, person, petr, tx  # noqa: F401
from test_month_override import _alembic, schema_at

from echo_api import metric_days, monthly_report, weekly_report, work_access
from echo_api import service_package as sp
from echo_api.database import session_factory
from echo_api.finance import commerce, costs
from echo_api.finance import payments as pay
from echo_api.finance.models import ClientPayment
from echo_api.models import (
    Article,
    ArticleVariant,
    Client,
    PlatformAuditLog,
    Publication,
    ServicePackage,
    ServicePackageEvent,
    ServicePlan,
)
from echo_api.notify import sender

ASSIGNED = date(2026, 12, 11)


@pytest.fixture(autouse=True)
def clock(db, monkeypatch):
    """Общая дата для тарифа и оплат: clock(день) переводит часы."""
    def to(day):
        monkeypatch.setattr(sp, "today", lambda: day)
        monkeypatch.setattr(pay, "today", lambda: day)

    to(ASSIGNED)
    db.execute(text("UPDATE service_plan SET active = false"))
    db.add(ServicePlan(title="Старт", articles_per_month=30, term_months=3, price_minor=100000, active=True))
    db.commit()
    return to


def plan(db):
    return db.scalar(select(ServicePlan).where(ServicePlan.active.is_(True)))


def assign(db, client_id, started=ASSIGNED, **kw):
    pkg, carried = sp.assign(db, client_id, None, plan(db).id, started, **kw)
    db.commit()
    return pkg, carried


def article(db, client_id, slug="one"):
    art = Article(client_id=client_id, slug=slug, title=slug, merge_sha="a" * 40, html="<p>x</p>", html_sha256="0" * 64,
                  content_sha256="0" * 64, status="approved")
    db.add(art)
    db.flush()
    return art


def publish(db, client_id, at, slug="one"):
    art = article(db, client_id, slug)
    db.add(Publication(client_id=client_id, article_id=art.id, channel="site", status="published",
                       idempotency_key=uuid.uuid4().hex, published_at=at))
    db.commit()


def msk(day, hour=12):
    return datetime(day.year, day.month, day.day, hour, tzinfo=sp.MSK)


def money(db, client_id, on):
    return commerce.build(db, on, [client_id])[1][client_id]


def test_payment_does_not_assign_a_plan(boss, petr, db):  # noqa: F811
    r = add(boss, cid(petr), amount_minor=300000)
    assert r.status_code == 200 and "tariff" not in r.json()
    assert db.scalar(select(ServicePackage.id)) is None


def test_term_and_payment_wait_for_the_first_article(boss, petr, db, clock):  # noqa: F811
    client = db.get(Client, uuid.UUID(cid(petr)))
    pkg, _ = assign(db, client.id)
    assert add(boss, str(client.id), amount_minor=300000).status_code == 200  # 01.12-28.02
    assert work_access._result(db, client.id, ASSIGNED, delivery=False) is None  # готовить и выпускать можно сразу
    # даже через четыре месяца без статей ни день срока, ни день оплаты не ушел
    late = date(2027, 4, 10)
    clock(late)
    db.expire_all()
    assert (pkg.started_on, sp.last_day(pkg)) == (late, date(2027, 7, 9))
    assert work_access._result(db, client.id, late, delivery=False) is None
    assert client.id in set(db.scalars(work_access.paid_projects(late)))
    row = money(db, client.id, late)
    assert (row["finance_status"], row["paid_until"], row["next_payment_on"]) == ("paid", None, None)
    assert row["awaits_first_article"] is True
    card = boss.get(f"/api/admin/finance/clients/{client.id}").json()
    assert (card["payment"]["state"], card["payment"]["period_from"]) == ("paid", "2027-04-10")
    summary = commerce.build(db, late)[0]
    assert summary["mrr_minor"] == 0 and summary["business"]["estimated_debt_minor"] is None
    assert not work_access.start_waiting(db)

    first = date(2027, 4, 12)
    publish(db, client.id, msk(first, 1))  # час ночи по Москве, по UTC еще 11 апреля
    clock(first + timedelta(days=2))  # проход опоздал: срок все равно со дня статьи
    assert work_access.start_waiting(db) == {"started": 1} and not work_access.start_waiting(db)
    db.expire_all()
    assert (pkg.awaits_first_article, pkg.started_on, sp.last_day(pkg)) == (False, first, date(2027, 7, 11))
    paid = db.scalar(select(ClientPayment))
    assert (paid.period_from, paid.period_to) == (first, date(2027, 7, 11))
    assert sp.view(db, pkg)["totals"]["published"] == 1
    assert work_access._result(db, client.id, date(2027, 7, 11), delivery=False) is None
    assert work_access._result(db, client.id, date(2027, 7, 12), delivery=False) == "ended"
    assert money(db, client.id, sp.today())["paid_until"] == "2027-07-11"
    event = db.scalar(select(ServicePackageEvent).where(ServicePackageEvent.action == "start"))
    assert event.detail["started_on"] == first.isoformat() and event.actor_id is None
    log = db.scalar(select(PlatformAuditLog).where(PlatformAuditLog.action == "package.start"))
    assert log.detail["payments"] == [{"id": str(paid.id), "was": ["2026-12-01", "2027-02-28"],
                                       "now": ["2027-04-12", "2027-07-11"]}]
    assert "300000" not in str(log.detail) and "100000" not in str(log.detail)


def test_announcement_does_not_start_the_term(petr, db):  # noqa: F811
    client = db.scalar(select(Client.id))
    pkg, _ = assign(db, client)
    db.add(ArticleVariant(client_id=client, article_id=article(db, client).id, channel="tg", body="x",
                          body_sha256="0" * 64, content_sha256="0" * 64))
    db.flush()
    variant = db.scalar(select(ArticleVariant))
    db.add(Publication(client_id=client, article_id=variant.article_id, variant_id=variant.id, channel="tg",
                       status="published", idempotency_key="tg", published_at=msk(ASSIGNED)))
    db.commit()
    assert not work_access.start_waiting(db) and pkg.awaits_first_article


def test_unpaid_project_stays_unpaid(petr, db):  # noqa: F811
    client = db.scalar(select(Client.id))
    assign(db, client)
    assert work_access._result(db, client, ASSIGNED, delivery=False) == "payment_required"
    assert money(db, client, ASSIGNED)["finance_status"] == "awaiting_payment"


@pytest.mark.parametrize("kw", [{"kind": "free"}, {"kind": "trial", "ends_on": date(2026, 12, 20)},
                                {"ends_on": date(2027, 1, 31)}])
def test_only_paid_plan_without_last_day_waits(petr, db, kw):  # noqa: F811
    assert not assign(db, db.scalar(select(Client.id)), **kw)[0].awaits_first_article


def test_client_with_articles_starts_on_the_chosen_day(petr, db):  # noqa: F811
    client = db.scalar(select(Client.id))
    publish(db, client, msk(date(2026, 11, 5)))
    pkg, _ = assign(db, client)
    assert not pkg.awaits_first_article and pkg.started_on == ASSIGNED


def test_replacing_before_the_first_article_does_not_double_the_volume(petr, db, clock):  # noqa: F811
    client = db.scalar(select(Client.id))
    old, _ = assign(db, client)
    clock(date(2026, 12, 25))
    pkg, carried = assign(db, client, date(2026, 12, 20))
    assert (carried, pkg.opening_balance, pkg.awaits_first_article, old.closed_reason) == (0, 0, True, "replaced")


@pytest.mark.parametrize("replacements", [1, 2])
def test_replacing_before_the_first_article_keeps_an_elapsed_payment(boss, petr, db, clock, replacements):  # noqa: F811
    client = uuid.UUID(cid(petr))
    assign(db, client, months=1)
    assert add(boss, str(client), amount_minor=100000, period_from="2026-12-11",
               period_to="2027-01-10").status_code == 200
    day = date(2027, 1, 20)  # оплаченный по календарю месяц прошел, статей нет
    for _ in range(replacements):
        clock(day)
        pkg, _ = assign(db, client, day, months=1)
        assert (pkg.started_on, pkg.start_day) == (day, ASSIGNED)
        assert work_access._result(db, client, day, delivery=False) is None
        assert money(db, client, day)["finance_status"] == "paid"
        day += timedelta(days=30)
    publish(db, client, msk(day))
    clock(day)
    assert work_access.start_waiting(db) == Counter(started=1)
    db.expire_all()
    paid = db.scalar(select(ClientPayment))
    assert (pkg.started_on, paid.period_from) == (day, day) and paid.period_to == sp.last_day(pkg)


@pytest.mark.parametrize("second_before_article", [True, False])
def test_second_payment_before_the_start_leaves_no_gap(boss, petr, db, clock, second_before_article):  # noqa: F811
    client = uuid.UUID(cid(petr))
    assign(db, client, months=2)

    def pay_month(start, end):
        assert add(boss, str(client), amount_minor=100000, period_from=start, period_to=end).status_code == 200

    out = date(2027, 2, 1)
    pay_month("2026-12-11", "2027-01-10")
    clock(date(2027, 1, 20))
    if second_before_article:
        pay_month("2027-01-20", "2027-02-19")
    clock(out)
    publish(db, client, msk(out))
    if not second_before_article:  # статья вышла, проход echo-notify еще не был
        pay_month("2027-02-01", "2027-02-28")
    assert work_access.start_waiting(db) == Counter(started=1)
    db.expire_all()
    rows = db.scalars(select(ClientPayment).order_by(ClientPayment.period_from)).all()
    assert [(r.period_from, r.period_to) for r in rows] == [
        (out, date(2027, 2, 28)), (date(2027, 3, 1), date(2027, 3, 31))]
    for day in (out, date(2027, 3, 1), date(2027, 3, 31)):
        assert work_access._result(db, client, day, delivery=False) is None


def test_only_a_waiting_paid_pair_keeps_the_old_boundary(petr, db, clock):  # noqa: F811
    """Граница прежнего договора переходит от ожидающего тарифа к ожидающему, пробный начинается с выбранного дня."""
    client = db.scalar(select(Client.id))
    day = ASSIGNED + timedelta(days=5)
    trial = {"kind": "trial", "ends_on": day + timedelta(days=20)}
    assign(db, client)
    clock(day)
    pkg, _ = assign(db, client, day, **trial)
    assert pkg.start_day == day  # ожидающий на пробный
    clock(day + timedelta(days=5))
    pkg, _ = assign(db, client, day + timedelta(days=5))
    assert pkg.awaits_first_article and pkg.start_day == day + timedelta(days=5)  # пробный на ожидающий


def test_replacing_with_an_agreed_later_start_keeps_that_day(petr, db, clock):  # noqa: F811
    client = db.scalar(select(Client.id))
    assign(db, client)
    later = date(2027, 1, 11)
    pkg, _ = assign(db, client, later)
    assert pkg.awaits_first_article and pkg.start_day == later


def test_agreed_later_start_is_kept(petr, db, clock):  # noqa: F811
    client = db.scalar(select(Client.id))
    later = date(2027, 1, 11)
    pkg, _ = assign(db, client, later)
    assert pkg.awaits_first_article and pkg.started_on == later  # раньше договоренного дня работа не начнется
    clock(later + timedelta(days=5))
    assert pkg.started_on == later + timedelta(days=5)


def test_reports_do_not_count_a_term_that_has_not_begun(petr, db, clock, monkeypatch):  # noqa: F811
    client = db.get(Client, db.scalar(select(Client.id)))
    pkg, _ = assign(db, client.id)
    end = date(2026, 12, 31)
    clock(end)
    assert metric_days.start_date(db, client.id) == ASSIGNED  # числа сайта видны со дня назначения
    ctx = SimpleNamespace(db=db, client_id=client.id, week=date(2026, 12, 1), end=end)
    assert monthly_report._package(ctx) is None
    assert costs._accrual(client, pkg, [], date(2026, 12, 1), end, False, {})[2] == "no_package"
    monkeypatch.setattr(weekly_report.article_review, "contribution", lambda *_: None)
    monkeypatch.setattr(weekly_report, "_articles_yandex", lambda *_: None)
    assert weekly_report.part_articles(ctx)["body"]["package"] is None


def test_waiting_term_grows_by_months_only(petr, db):  # noqa: F811
    client = db.scalar(select(Client.id))
    assign(db, client)
    with pytest.raises(sp.PackageError, match="awaits_first_article"):
        sp.extend(db, client, None, days=5)
    pkg = sp.extend(db, client, None, months=1)
    assert pkg.awaits_first_article and sp.last_day(pkg) == date(2027, 4, 10)


OLD, NEW = (date(2026, 6, 1), date(2026, 8, 31)), (date(2026, 12, 11), date(2027, 3, 10))


def pay_for(db, client_id, *periods):
    for start, end in periods:
        db.add(ClientPayment(client_id=client_id, amount_minor=100, currency="RUB", paid_on=start, period_from=start,
                             period_to=end))
    db.commit()


def test_past_contract_payment_is_neither_moved_nor_counted(petr, db, clock):  # noqa: F811
    client = db.scalar(select(Client.id))
    pay_for(db, client, OLD)
    assign(db, client)
    assert work_access._result(db, client, ASSIGNED, delivery=False) == "payment_required"
    pay_for(db, client, NEW)
    assert work_access._result(db, client, ASSIGNED, delivery=False) is None
    first = date(2027, 1, 5)
    publish(db, client, msk(first))
    clock(first)
    assert work_access.start_waiting(db) == {"started": 1}
    got = db.execute(select(ClientPayment.period_from, ClientPayment.period_to).order_by(ClientPayment.period_from))
    assert [tuple(r) for r in got] == [OLD, (first, date(2027, 4, 4))]
    log = db.scalar(select(PlatformAuditLog).where(PlatformAuditLog.action == "package.start"))
    assert len(log.detail["payments"]) == 1  # прежняя оплата в журнал переноса не попадает


def test_one_failed_client_does_not_stop_the_others(petr, db, monkeypatch):  # noqa: F811
    one = db.scalar(select(Client.id))
    two = Client(name="Второй", slug="second")
    db.add(two)
    db.commit()
    for client in (one, two.id):
        assign(db, client)
        publish(db, client, msk(ASSIGNED))
    real = work_access.start_payments

    def broken(session, client_id, *args):
        if client_id == one:
            raise RuntimeError
        return real(session, client_id, *args)

    monkeypatch.setattr(work_access, "start_payments", broken)
    assert work_access.start_waiting(db) == {"error": 1, "started": 1}
    waits = select(ServicePackage.client_id).where(ServicePackage.awaits_first_article.is_(True))
    assert db.scalars(waits).all() == [one]


@pytest.mark.parametrize("change", ["replace", "extend", "end"])
def test_change_after_the_article_starts_the_term_first(petr, db, clock, change):  # noqa: F811
    """Статья вышла, прохода echo-notify еще не было: изменение тарифа не теряет ни статью, ни перенос оплаты."""
    client = db.scalar(select(Client.id))
    old, _ = assign(db, client)
    pay_for(db, client, NEW)
    first = date(2027, 1, 5)
    publish(db, client, msk(first))
    clock(first + timedelta(days=1))
    if change == "replace":
        pkg, carried = assign(db, client, first + timedelta(days=1))
        assert (pkg.awaits_first_article, carried) == (False, 89)  # объем срока без вышедшей статьи
    elif change == "extend":
        assert sp.last_day(sp.extend(db, client, None, days=5)) == date(2027, 4, 9)
    else:
        sp.end(db, client)
    db.commit()
    assert (old.awaits_first_article, old.started_on) == (False, first)
    assert db.scalar(select(ClientPayment.period_from)) == first


def test_closed_before_the_first_article_never_started(petr, db, clock):  # noqa: F811
    client = db.scalar(select(Client.id))
    pkg, _ = assign(db, client)
    sp.end(db, client)
    db.commit()
    clock(ASSIGNED + timedelta(days=9))
    assert pkg.started_on == ASSIGNED
    assert commerce.changed_contracts(db, [client], sp.today()) == set()


@pytest.mark.parametrize("start, periods, want", [
    (date(2027, 3, 1), [(date(2027, 2, 1), date(2027, 4, 30))], [(date(2027, 3, 1), date(2027, 5, 31))]),
    (date(2027, 2, 1), [(date(2027, 3, 1), date(2027, 5, 31))], [(date(2027, 2, 1), date(2027, 4, 30))]),
    # две оплаты подряд остаются подряд, промежуток до первой статьи не разрыв, порядок ввода не важен
    (date(2027, 3, 1), [(date(2027, 1, 10), date(2027, 2, 9)), (date(2027, 2, 10), date(2027, 3, 9))],
     [(date(2027, 3, 1), date(2027, 3, 31)), (date(2027, 4, 1), date(2027, 4, 30))]),
    (date(2027, 3, 1), [(date(2027, 1, 10), date(2027, 1, 14)), (date(2027, 1, 20), date(2027, 1, 24))],
     [(date(2027, 3, 1), date(2027, 3, 5)), (date(2027, 3, 6), date(2027, 3, 10))]),
    (date(2027, 2, 1), [(date(2027, 1, 20), date(2027, 2, 19)), (date(2026, 12, 11), date(2027, 1, 10))],
     [(date(2027, 3, 1), date(2027, 3, 31)), (date(2027, 2, 1), date(2027, 2, 28))]),
    # частичное пересечение сохраняется: один отрезок, а не два подряд
    (date(2027, 3, 1), [(date(2027, 1, 10), date(2027, 1, 20)), (date(2027, 1, 15), date(2027, 1, 25)),
                        (date(2027, 1, 26), date(2027, 1, 30))],
     [(date(2027, 3, 1), date(2027, 3, 11)), (date(2027, 3, 6), date(2027, 3, 16)),
      (date(2027, 3, 17), date(2027, 3, 21))]),
    # две части оплаты одного месяца остаются одним месяцем
    (date(2027, 3, 1), [(date(2027, 1, 10), date(2027, 2, 9)), (date(2027, 1, 10), date(2027, 2, 9))],
     [(date(2027, 3, 1), date(2027, 3, 31)), (date(2027, 3, 1), date(2027, 3, 31))]),
    # в феврале последние дни января сливаются: период остается не короче дня
    (date(2027, 2, 1), [(date(2027, 1, 1), date(2027, 1, 30)), (date(2027, 1, 31), date(2027, 1, 31))],
     [(date(2027, 2, 1), date(2027, 2, 28)), (date(2027, 3, 1), date(2027, 3, 1))]),
    # «1 + 1 = 2»: месяцы из двух оплат откладываем от одного дня, хотя вторая посчитана от конца первой
    (date(2027, 2, 1), [(date(2027, 1, 31), date(2027, 2, 27)), (date(2027, 2, 28), date(2027, 3, 27))],
     [(date(2027, 2, 1), date(2027, 2, 28)), (date(2027, 3, 1), date(2027, 3, 31))]),
    (date(2027, 1, 31), [(date(2027, 1, 31), date(2027, 2, 27)), (date(2027, 2, 28), date(2027, 3, 27))],
     [(date(2027, 1, 31), date(2027, 2, 27)), (date(2027, 2, 28), date(2027, 3, 30))]),
    (date(2027, 2, 1), [(date(2027, 1, 31), date(2027, 2, 27)), (date(2027, 2, 28), date(2027, 3, 30))],
     [(date(2027, 2, 1), date(2027, 2, 28)), (date(2027, 3, 1), date(2027, 3, 31))]),
    (date(2027, 2, 1), [(date(2027, 1, 1), date(2027, 1, 15)), (date(2027, 1, 16), date(2027, 2, 15)),
                        (date(2027, 2, 16), date(2027, 2, 28))],
     [(date(2027, 2, 1), date(2027, 2, 15)), (date(2027, 2, 16), date(2027, 3, 15)),
      (date(2027, 3, 16), date(2027, 3, 31))]),
    # месяц двумя частями остается одним месяцем
    (date(2027, 2, 1), [(date(2027, 1, 1), date(2027, 1, 15)), (date(2027, 1, 16), date(2027, 1, 31))],
     [(date(2027, 2, 1), date(2027, 2, 15)), (date(2027, 2, 16), date(2027, 2, 28))]),
    (date(2027, 3, 1), [OLD], [OLD]),
    (date(2027, 3, 1), [OLD, NEW], [OLD, (date(2027, 3, 1), date(2027, 5, 31))]),
    (date(2027, 3, 1), [], []),
])
def test_counted_from(start, periods, want):
    assert pay.counted_from(start, periods, date(2026, 12, 11)) == want


def test_months_add_up_from_any_day():
    """Две и три оплаты по месяцу дают столько же, сколько одна общая, с какого бы дня ни считать."""
    since, step = date(2026, 12, 11), timedelta(days=1)
    for first in (date(2027, 1, 28) + step * i for i in range(35)):
        for start in (date(2027, 1, 28) + step * i for i in range(35)):
            for months in (2, 3):
                parts, day = [], first
                for _ in range(months):
                    parts.append((day, pay.add_months(day, 1) - step))
                    day = parts[-1][1] + step
                moved = pay.counted_from(start, parts, since)
                assert moved[-1][1] == pay.add_months(start, months) - step, (first, start, months)
                assert all(b[0] == a[1] + step for a, b in zip(moved, moved[1:], strict=False))


def test_narrow_role_assigns_without_a_date(petr, db, gw):  # noqa: F811
    """Тариф назначает сотрудник с разделом «Тарифы и автопубликация», без «Финансов»."""
    client = db.scalar(select(Client.id))
    helper = staff_user(gw, db, sections=("service_packages",))
    url = f"/api/admin/clients/{client}/service-package"
    assert helper.get(url).json()["starts_with_article"] is True
    body = {"plan_id": str(plan(db).id), "started_on": ASSIGNED.isoformat(), "expected_package_id": None}
    got = helper.put(url, json=body, headers=H).json()["package"]
    assert got["awaits_first_article"] is True
    again = dict(body, started_on="2026-12-10", expected_package_id=got["id"])
    r = helper.put(url, json=again, headers=H)
    assert (r.status_code, r.json()) == (409, {"error": "package_unchanged"})
    publish(db, client, msk(ASSIGNED))
    assert helper.get(url).json()["starts_with_article"] is False


def test_notify_pass_starts_the_term(petr, db, monkeypatch, capsys):  # noqa: F811
    client = db.scalar(select(Client.id))
    assign(db, client)
    publish(db, client, msk(ASSIGNED))
    monkeypatch.setattr(sender.Runner, "run_once", lambda self: Counter())
    sender.main()
    assert "tariff_started=1" in capsys.readouterr().out
    with session_factory()() as fresh:
        assert fresh.scalar(select(ServicePackage.awaits_first_article)) is False


def test_migration_marks_only_paid_tariffs_without_articles():
    with schema_at("0115") as (url, eng):
        with eng.begin() as c:
            for name, kind, ends, closed in (("waits", "paid", None, False), ("article", "paid", None, False),
                                             ("free", "free", None, False), ("dated", "paid", "2027-01-15", False),
                                             ("closed", "paid", None, True)):
                c.execute(text(
                    "WITH c AS (INSERT INTO client (id, name, slug, created_at) VALUES (gen_random_uuid(), :n, :n, "
                    "now()) RETURNING id) INSERT INTO service_package (id, client_id, plan_title, articles_per_month, "
                    "term_months, started_on, kind, ends_on, created_at, closed_at, closed_reason) SELECT "
                    "gen_random_uuid(), id, :n, 30, 3, '2026-12-01', :k, CAST(:e AS date), now(), "
                    "CASE WHEN :c THEN now() END, CASE WHEN :c THEN 'ended' END FROM c"),
                    {"n": name, "k": kind, "e": ends, "c": closed})
        with Session(eng) as s:
            client = s.scalar(select(Client.id).where(Client.slug == "article"))
            # статья и публикация SQL, а не моделью: у модели есть столбцы более поздних миграций
            art = s.scalar(text(
                "INSERT INTO article (id, client_id, slug, title, html, html_sha256, content_sha256, brief_sha, "
                "status, merge_sha, source, created_at, updated_at) VALUES (gen_random_uuid(), :c, 'one', 'one', "
                "'<p>x</p>', :h, :h, '', 'approved', :m, 'import', now(), now()) RETURNING id"),
                {"c": client, "h": "0" * 64, "m": "0" * 40})
            s.execute(text(
                "INSERT INTO publication (id, client_id, article_id, channel, mode, status, idempotency_key, "
                "last_reason, published_at, attempts, auto_retries_from_unknown, page_checks, reconcile_first, "
                "maybe_posted, needs_human, alert_pending, reconcile_errors, created_at, updated_at) VALUES "
                "(gen_random_uuid(), :c, :a, 'site', 'auto', 'published', :k, '', :p, 0, 0, 0, false, false, false, "
                "false, 0, now(), now())"),
                {"c": client, "a": art, "k": uuid.uuid4().hex, "p": msk(ASSIGNED)})
            s.commit()
        r = _alembic(url, "upgrade", "0116")
        assert r.returncode == 0, r.stderr[-800:]
        with eng.connect() as c:
            waits = c.execute(text("SELECT plan_title, started_on FROM service_package WHERE awaits_first_article"))
            assert [tuple(w) for w in waits] == [("waits", date(2026, 12, 1))]
        r = _alembic(url, "downgrade", "0115")
        assert r.returncode == 0, r.stderr[-800:]
