"""Сайт не открывается у Google, а у нас открывается (Issue #2064): подозрение на экране «Где появиться»."""
from datetime import timedelta

import pytest
from sqlalchemy import select
from test_ai_panel import make_client

from echo_api import foreign_access as fa
from echo_api import pagespeed_collect as ps
from echo_api import site_health as sh
from echo_api.models import PageCheck, Site, SiteSpeedRun, now

SITE = "https://zub.ru"


def day(ago):
    return (now() - timedelta(days=ago)).astimezone(sh.MSK).date()


def tries(db, cid, *rows, url=SITE + "/", devices=ps.STRATEGIES):
    """[(сколько дней назад, код ошибки или None: открылась)]."""
    for ago, error in rows:
        for device in devices:
            db.add(SiteSpeedRun(client_id=cid, url=url, strategy=device, day=day(ago), error=error,
                                fetched_at=now() - timedelta(days=ago), status="error" if error else "ok"))
    db.commit()


def ours(db, cid, ago, trouble=None, checked=20, home=None, subject="zub.ru", silent=0):
    """Суточная проверка страниц ago дней назад; home: код, с которым главная лежит среди плохих страниц; silent:
    сколько дней она с тех пор не отвечает."""
    at = now() - timedelta(days=ago)
    known = at - timedelta(days=silent)
    bad = [{"url": "https://www.zub.ru/", "code": home, "at": at.isoformat(), "known": known.isoformat(), "sure": True}]
    db.add(PageCheck(client_id=cid, subject=subject, run_at=at, trouble=trouble, checked=checked,
                     bad=bad if home else []))
    db.commit()


def closed(*days):
    return [(d, ps.UNREACHABLE) for d in days]


@pytest.fixture
def cid(db):
    return make_client(db, "zub", SITE, {})


def test_three_days_closed_to_google_and_open_to_us(db, cid):
    tries(db, cid, (12, None), *closed(5, 3, 1))
    ours(db, cid, 2)
    assert fa.view(db, cid) == {"since": day(5).isoformat(), "last": day(1).isoformat(), "days": 3,
                                "opened_on": day(2).isoformat()}


@pytest.mark.parametrize("rows", [
    closed(2, 1),  # два дня это еще сбой
    [*closed(5, 4, 3), (1, None)],  # уже открылась
    [*closed(6, 5), (4, None), *closed(3, 1)],  # между отказами открывалась
    closed(12, 11, 10),  # сбор давно стоит
    closed(60, 50, 1),  # за месяц один отказ: сбор стоял
    [(3, "timeout"), (2, "bad_response"), (1, "unavailable")],  # сбой у Google или медленная страница
    [],
])
def test_no_suspicion(db, cid, rows):
    tries(db, cid, *rows)
    ours(db, cid, 0)
    assert fa.view(db, cid) is None


def test_long_closed_site_keeps_its_first_day(db, cid):
    """Отказы старше месяца не выпадают: иначе «с ...» каждый день сдвигалось бы."""
    tries(db, cid, *closed(90), (80, None), *closed(*range(45, 0, -1)))
    got = fa.view(db, cid)
    assert (got["since"], got["days"]) == (day(45).isoformat(), 45)


def test_other_failures_between_do_not_hide_it(db, cid):
    tries(db, cid, *closed(5, 3, 1), (4, "timeout"), (2, "unavailable"))
    assert fa.view(db, cid)["days"] == 3


def test_both_devices_of_one_day_are_one_day(db, cid):
    tries(db, cid, *closed(2, 1))
    assert fa.view(db, cid) is None


def test_one_device_failing_is_about_the_page(db, cid):
    tries(db, cid, (4, None), devices=["desktop"])  # удачный замер с компьютера неделю не повторяется
    tries(db, cid, *closed(4, 3, 2, 1), devices=["mobile"])
    assert fa.view(db, cid) is None


def test_only_home_and_only_this_client(db, cid):
    tries(db, cid, *closed(3, 2, 1), url=SITE + "/ceny")
    other = make_client(db, "other", SITE, {})
    tries(db, other, *closed(3, 2, 1))
    assert fa.view(db, cid) is None and fa.view(db, other)["days"] == 3


def test_each_client_is_judged_by_its_own_site(db, cid):
    other = make_client(db, "other", "https://mebel.ru", {})
    tries(db, other, *closed(3, 2, 1), url="https://mebel.ru/")
    tries(db, cid, *closed(3, 2, 1, 0))
    assert fa.view(db, cid)["days"] == 4 and fa.view(db, other)["days"] == 3


@pytest.mark.parametrize("kwargs", [
    {"trouble": "unreachable", "checked": 0},  # сайт молчит
    {"home": "blocked"},  # главная с ошибкой сервера
    {"home": "not_found"},
])
def test_site_down_for_everyone_is_not_about_abroad(db, cid, kwargs):
    tries(db, cid, *closed(3, 2, 1))
    ours(db, cid, 1, **kwargs)
    assert fa.view(db, cid) is None


@pytest.mark.parametrize("kwargs", [{"trouble": "sitemap"}, {"home": "noindex"}])
def test_other_troubles_still_mean_we_opened_it(db, cid, kwargs):
    tries(db, cid, *closed(3, 2, 1))
    ours(db, cid, 3, **kwargs)
    assert fa.view(db, cid)["opened_on"] == day(3).isoformat()


def test_another_page_of_ours_being_broken_is_not_the_home_page(db, cid):
    tries(db, cid, *closed(3, 2, 1))
    ours(db, cid, 1, home="not_found")
    row = db.get(PageCheck, cid)
    row.bad = [{**row.bad[0], "url": SITE + "/ceny"}]
    db.commit()
    assert fa.view(db, cid)["opened_on"] == day(1).isoformat()


@pytest.mark.parametrize("kwargs", [
    {"ago": 9, "trouble": "unreachable"},  # до отказов
    {"ago": 1, "subject": "old.ru"},  # прежний адрес сайта
    {"ago": 1, "checked": 0},  # сайт отказал нашему роботу
    {"ago": 1, "home": "noindex", "silent": 2},  # прежний noindex помним, а сама главная два дня отвечает ошибкой
])
def test_our_visit_that_proves_nothing(db, cid, kwargs):
    tries(db, cid, *closed(3, 2, 1))
    ours(db, cid, **kwargs)
    assert fa.view(db, cid)["opened_on"] is None


def test_client_without_site(db, cid):
    tries(db, cid, *closed(3, 2, 1))
    db.delete(db.scalar(select(Site).where(Site.client_id == cid)))
    db.commit()
    assert fa.view(db, cid) is None
