"""Итог за две недели (Issue #861, #862): края периода, прочитанные страницы, шаги по итогу проверки ссылок."""
import uuid
from datetime import UTC, date, datetime, timedelta

import pytest
from sqlalchemy import select
from test_google_metrics import genv, ggw  # noqa: F401  (фикстуры)
from test_page_watch import cid  # noqa: F401
from test_publisher import make_client

from echo_api import learning_cycle as lc
from echo_api import page_watch as pw
from echo_api.models import PageWatch, PageWatchDay, Site, Strategy

AT = datetime(2026, 12, 23, 9, tzinfo=UTC)
START, END = date(2026, 12, 7), date(2026, 12, 20)
DAY = timedelta(days=1)


def day(db, client_id, at, checked=100, indexed=20, total=100, **buckets):
    db.add(PageWatchDay(client_id=client_id, day=at, total=total, checked=checked, indexed=indexed,
                        buckets={"indexed": indexed, **buckets}))
    db.commit()


def cycle(db, client_id, trial=None):
    return lc.view(db, db.get(PageWatch, client_id), trial, AT)


def trial(result=None, control=0, running=None, can_start=False):
    last = result and {"result": result, "control": {"read": control, "pages": 20}, "link": {"read": 5, "pages": 20}}
    return {"running": running, "last": last, "can_start": can_start}


@pytest.fixture
def on(db, cid):  # noqa: F811
    db.merge(PageWatch(client_id=cid, enabled=True, hold_new=False, min_share=60, gate_state="closed",
                       gate_reason="low", gate_at=AT))
    db.commit()
    return cid


@pytest.mark.parametrize("today, start", [
    (date(2026, 12, 21), START), (date(2027, 1, 3), START), (date(2027, 1, 4), date(2026, 12, 21))])
def test_period_is_the_last_finished_two_weeks_from_monday(today, start):
    assert lc.period(today) == (start, start + 13 * DAY)


def test_read_pages_are_compared_at_the_edges(db, on):
    day(db, on, START - DAY, noindex=2, crawled_not_indexed=3, not_crawled=70, blocked=3, other=2)
    day(db, on, END - 2 * DAY, indexed=22, crawled_not_indexed=6, not_crawled=72)
    day(db, on, END + DAY, indexed=90)  # уже следующий период
    got = cycle(db, on)
    assert (got["from"], got["to"]) == (START.isoformat(), END.isoformat())
    assert (got["before"]["read"], got["after"]["read"], got["after"]["indexed"]) == (25, 28, 22)
    assert (got["links"], got["pace"]) == (None, 3)


@pytest.mark.parametrize("before, after", [
    ({"at": START - 4 * DAY}, {}), ({"at": START}, {}),
    ({"checked": 79}, {}), ({}, {"checked": 79}), ({}, {"at": END - 3 * DAY})])
def test_missing_or_partial_edge_is_no_data(db, on, before, after):
    day(db, on, **{"at": START - DAY, **before})
    day(db, on, **{"at": END, "indexed": 30, **after})
    got = cycle(db, on)
    assert (got["before"], got["after"], got["pace"]) == (None, None, None)


@pytest.mark.parametrize("block, links, pace", [
    (None, None, 4), (trial(), None, 4), (trial(can_start=True), "links_start", 0),
    (trial("helped", running={}), "links_wait", 0), (trial("helped"), "links_on", 4),
    (trial("worse"), "links_stop", 4), (trial("not_proven", control=9), "links_unproven", 4),
    (trial("not_proven", control=10), "google_back", 4), (trial("no_data", can_start=True), "links_again", 0),
    (trial("no_data"), None, 4)])
def test_next_step_follows_the_trial(db, on, block, links, pace):
    day(db, on, START - DAY)
    day(db, on, END, indexed=30)
    got = cycle(db, on, block)
    assert (got["links"], got["pace"]) == (links, pace)


def test_pace_is_not_negative_and_silent_when_google_reads_enough(db, on):
    day(db, on, START - DAY, indexed=40)
    day(db, on, END, indexed=30)
    fall, back = cycle(db, on)["pace"], cycle(db, on, trial("not_proven", control=20))["pace"]
    assert (fall, back) == (0, 1)  # Google вернулся: осторожно открываем
    assert type(fall) is type(back) is int  # false и true кабинет числом не считает
    row = db.get(PageWatch, on)
    for state, reason, hold in (("open", None, False), ("closed", "unchecked", False), ("closed", "low", True)):
        row.gate_state, row.gate_reason, row.hold_new = state, reason, hold
        db.commit()
        assert cycle(db, on)["pace"] is None


@pytest.mark.parametrize("total, checked, read, pace", [
    (100, 100, 30, 0), (100, 100, 32, 2), (125, 105, 30, 0), (100, 80, 10, 0)])
def test_late_answers_are_not_growth(db, on, total, checked, read, pace):
    """В начале проверили 80 адресов из 100: остальные 20 могли быть прочитаны и раньше, даже если карта выросла."""
    day(db, on, START - DAY, checked=80, indexed=10)
    day(db, on, END, total=total, checked=checked, indexed=read)
    got = cycle(db, on)
    assert (got["before"]["checked"], got["pace"]) == (80, pace)


def test_smaller_map_gives_no_pace(db, on):
    """Убрали из карты 30 закрытых страниц: «прочитано» упало, хотя Google прочитал 10 новых."""
    day(db, on, START - DAY, indexed=20, noindex=30, not_crawled=50)
    day(db, on, END, total=70, checked=70, indexed=30, not_crawled=40)
    got = cycle(db, on, trial("not_proven", control=20))
    assert (got["before"]["read"], got["after"]["read"], got["after"]["total"], got["pace"]) == (50, 30, 70, None)


def test_topics_come_from_the_last_strategy_of_this_client_and_site(db, on):
    other = make_client(db, "cycle-other")
    day(db, other, START - DAY)
    day(db, other, END)
    site = db.scalar(select(Site).where(Site.client_id == on))

    def strategy(version, url=site.url, **result):
        db.add(Strategy(id=uuid.uuid4(), client_id=on, site_id=site.id, site_url=url, version=version,
                        veto_sha="a" * 64, inputs=[], result=result, plan_sha="b" * 64, built_at=AT))
        db.commit()
    assert cycle(db, on)["topics"] is None
    strategy(1)  # версия до обратной связи
    assert cycle(db, on)["topics"] == {"at": AT.isoformat(), "raised": 0, "lowered": 0}
    strategy(2, article_feedback={"groups": {"leads": 1, "visits": 2, "silent": 3}},
             page_feedback={"groups": {"leads": 1, "visits": 1}})
    strategy(3, url="https://former.example", article_feedback={"groups": {"silent": 9}})
    got = cycle(db, on)
    assert (got["topics"]["raised"], got["topics"]["lowered"]) == (5, 3)
    assert got["before"] is None  # дни чужого клиента не наши
    db.merge(PageWatch(client_id=other, enabled=True, hold_new=False, min_share=60))
    db.commit()
    assert cycle(db, other)["topics"] is None


def test_cabinet_gives_the_block_only_while_the_watch_is_on(db, on):
    assert set(pw.view(db, on)["cycle"]) == {"from", "to", "before", "after", "topics", "links", "pace"}
    db.get(PageWatch, on).enabled = False
    db.commit()
    assert pw.view(db, on)["cycle"] is None
