"""Сайт не открывается у Google, а у нас открывается (Issue #2064): подозрение на экране «Где появиться»."""
from datetime import timedelta

import pytest
from sqlalchemy import select
from test_ai_panel import make_client

from echo_api import foreign_access as fa
from echo_api import pagespeed_collect as ps
from echo_api import site_health as sh
from echo_api.models import Site, SitePlan, SiteSpeedRun, now

SITE = "https://zub.ru"


def day(ago):
    return (now() - timedelta(days=ago)).astimezone(sh.MSK).date()


def tries(db, cid, *rows, url=SITE + "/"):
    """[(сколько дней назад, код ошибки или None: открылась)], замер с телефона."""
    for ago, error in rows:
        db.add(SiteSpeedRun(client_id=cid, url=url, strategy="mobile", day=day(ago), error=error,
                            fetched_at=now() - timedelta(days=ago), status="error" if error else "ok"))
    db.commit()


def plan(db, cid, ago, status="ok", url=SITE):
    db.add(SitePlan(client_id=cid, host="zub.ru", site_url=url, finished_at=now() - timedelta(days=ago),
                    result={"status": status}))
    db.commit()


def closed(*days):
    return [(d, ps.UNREACHABLE) for d in days]


@pytest.fixture
def cid(db):
    return make_client(db, "zub", SITE, {})


def test_three_days_closed_to_google_and_open_to_us(db, cid):
    tries(db, cid, (12, None), *closed(5, 3, 1))
    plan(db, cid, 2)
    assert fa.view(db, cid) == {"since": day(5).isoformat(), "last": day(1).isoformat(), "days": 3,
                                "opened_on": day(2).isoformat()}


@pytest.mark.parametrize("rows", [
    closed(2, 1),  # два дня это еще сбой
    [*closed(5, 4, 3), (1, None)],  # уже открылась
    [*closed(6, 5), (4, None), *closed(3, 1)],  # между отказами открывалась
    closed(12, 11, 10),  # сбор давно стоит
    closed(60, 50, 1),  # прежние отказы за окном
    [(3, "timeout"), (2, "bad_response"), (1, "unavailable")],  # сбой у Google или медленная страница
    [],
])
def test_no_suspicion(db, cid, rows):
    tries(db, cid, *rows)
    plan(db, cid, 0)
    assert fa.view(db, cid) is None


def test_other_failures_between_do_not_hide_it(db, cid):
    tries(db, cid, *closed(5, 3, 1), (4, "timeout"), (2, "unavailable"))
    assert fa.view(db, cid)["days"] == 3


def test_both_devices_of_one_day_are_one_day(db, cid):
    tries(db, cid, *closed(2, 1))
    db.add(SiteSpeedRun(client_id=cid, url=SITE + "/", strategy="desktop", day=day(1), error=ps.UNREACHABLE,
                        fetched_at=now() - timedelta(days=1), status="error"))
    db.commit()
    assert fa.view(db, cid) is None


def test_only_home_and_only_this_client(db, cid):
    tries(db, cid, *closed(3, 2, 1), url=SITE + "/ceny")
    other = make_client(db, "other", SITE, {})
    tries(db, other, *closed(3, 2, 1))
    assert fa.view(db, cid) is None and fa.view(db, other)["days"] == 3


def test_site_down_for_everyone_is_not_about_abroad(db, cid):
    tries(db, cid, *closed(3, 2, 1))
    plan(db, cid, 1, status="no_data")
    assert fa.view(db, cid) is None


@pytest.mark.parametrize("kwargs", [{"ago": 9}, {"ago": 1, "url": "https://old.ru"}])
def test_our_old_visit_or_another_address_proves_nothing(db, cid, kwargs):
    tries(db, cid, *closed(3, 2, 1))
    plan(db, cid, **kwargs)
    assert fa.view(db, cid)["opened_on"] is None


def test_client_without_site(db, cid):
    tries(db, cid, *closed(3, 2, 1))
    db.delete(db.scalar(select(Site).where(Site.client_id == cid)))
    db.commit()
    assert fa.view(db, cid) is None
