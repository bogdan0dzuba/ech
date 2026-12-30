"""Страницы с мест 11-30 (Issue #2054, docs/PAGE-LIFT.md): отбор, числа до ссылки, итог, стирание, кто что видит."""
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from time import sleep

import pytest
from helpers import sign_in
from sqlalchemy import delete, select, update
from test_article_results import published
from test_numbers_summary import lines_of, summary
from test_page_edit import only_the_button_decides  # noqa: F401
from test_page_link_list import agree, auto, sweep
from test_page_links import TARGET, link_env, watch
from test_publisher import make_client
from test_site_repo_publisher import SITE

from echo_api import job_health, page_edit, page_improve, page_lift, page_watch, page_watch_gate, support
from echo_api import numbers_summary as ns
from echo_api import site_health as sh
from echo_api.models import (
    ArticleSearchDay,
    Client,
    PageEdit,
    PageLift,
    PageWatch,
    PageWatchPage,
    RepoAccess,
    Site,
    now,
)

PEERS = [SITE + "/blog/sosed-%d/" % i for i in range(1, 5)]


def today():
    return now().date()


def window(e, first):
    """Окно чисел Google: 28 дней с этого дня."""
    e.db.merge(PageWatch(client_id=e.cid, enabled=True))
    e.db.commit()
    e.db.execute(update(PageWatch).where(PageWatch.client_id == e.cid).values(
        numbers_from=first, numbers_to=first + timedelta(days=27)))
    e.db.commit()


def numbers(e, url, shows, clicks, position, bucket=page_watch.INDEXED):
    e.db.merge(PageWatchPage(client_id=e.cid, url=url, bucket=bucket, inspected_at=now(), impressions=shows,
                             clicks=clicks, position=position))
    e.db.commit()


@pytest.fixture
def st(db):
    e = link_env(db)
    merge = e.gh.merge
    e.gh.merge = lambda number, at=None: merge(number, at or now().strftime("%Y-%m-%dT%H:%M:%SZ"))
    window(e, today() - timedelta(days=30))
    watch(e, "istochnik", "Письмо поставщику")
    numbers(e, SITE + "/blog/istochnik/", 500, 50, 4.0)
    numbers(e, TARGET, 300, 1, 18.0)
    for url in PEERS:
        numbers(e, url, 100, 0, 20.0)
    return e


def near(e):
    e.db.rollback()
    return [p["url"] for p in page_lift.near(e.db, e.cid, page_edit.site_of(e.db, e.cid))]


def place(e):
    """Ссылка согласована, вышла и проверена на живой странице, обход записал числа до нее."""
    edit = auto(e)
    agree(e, [edit])
    sweep(e)
    sweep(e)
    page_lift.step(e.db, e.cid)
    e.db.expire_all()
    assert e.db.get(PageEdit, edit.id).status == "verified"
    return edit.id


def lift(e, engine="google"):
    e.db.rollback()
    e.db.expire_all()
    return e.db.scalar(select(PageLift).where(PageLift.client_id == e.cid, PageLift.engine == engine))


def later(e, shows=300, clicks=5, position=9.0, peers=20.0, days=40):
    """Прошло days дней: ссылка стоит с тех пор, а в базе новое окно чисел."""
    back = timedelta(days=days)
    e.db.execute(update(PageLift).values(placed_at=PageLift.placed_at - back))
    e.db.execute(update(PageEdit).values(merged_at=PageEdit.merged_at - back, verified_at=PageEdit.verified_at - back))
    e.db.commit()
    window(e, today() - timedelta(days=30))
    numbers(e, TARGET, shows, clicks, position)
    for url in PEERS:
        numbers(e, url, 100, 0, peers)
    page_lift.step(e.db, e.cid)
    return lift(e)


# ---------- отбор ----------

def test_only_pages_just_below_the_first_page_are_taken(st):
    assert near(st) == [TARGET, *PEERS]  # больше теряет показов: раньше
    for url, shows, position in ((PEERS[0], 100, 10.0), (PEERS[1], 100, 30.1), (PEERS[2], 19, 20.0),
                                 (PEERS[3], 20, 30.0)):
        numbers(st, url, shows, 0, position)
    numbers(st, SITE + "/", 900, 0, 15.0)  # главная
    numbers(st, SITE + "/blog/bez-mesta/", 900, 0, None)
    assert near(st) == [TARGET, PEERS[3]]


@pytest.mark.parametrize("position, shows, taken", [
    (10.0, 100, False), (10.1, 20, True), (30.0, 20, True), (30.1, 100, False), (20.0, 19, False), (None, 100, False)])
def test_bounds(position, shows, taken):
    assert page_lift._almost({"position": position, "shows": shows}) is taken


def test_blog_on_a_subdomain_is_the_same_site():
    site = Site(url="https://www.example.ru")
    assert not page_lift._moved("https://example.ru/a/", site)
    assert not page_lift._moved("https://blog.example.ru/a/", site)
    assert page_lift._moved("https://notexample.ru/a/", site) and page_lift._moved("https://drugoy.ru/a/", site)


def test_page_with_other_work_or_our_link_waits(st):
    numbers(st, PEERS[0], 100, 0, 20.0, bucket="noindex")
    st.db.add(PageEdit(client_id=st.cid, site_id=st.site, kind="edit", url=PEERS[1], slug="sosed-2", repo="a/b",
                       path="p", before_title="a", after_title="b", before_tokens={}, after_tokens={},
                       before_blob="1", after_blob="2", mark="m", status="verified", preview_sha="",
                       merged_at=now() - timedelta(days=34), expires_at=now()))
    st.db.commit()
    assert near(st) == [TARGET, *PEERS[2:]]
    st.db.execute(update(PageEdit).values(merged_at=now() - timedelta(days=36)))
    st.db.commit()
    assert PEERS[1] in near(st)
    auto(st)  # ссылку предложили: второй раз не просим
    assert TARGET not in near(st)


def test_old_numbers_and_switched_off_check_give_nothing(st):
    window(st, today() - timedelta(days=45))
    assert near(st) == []
    window(st, today() - timedelta(days=30))
    st.db.execute(update(PageWatch).values(enabled=False))
    st.db.commit()
    assert near(st) == []


def yandex(e, pid, url, first, last, shows=5, clicks=0, position=14.0):
    subject = sh.subject_of("search", e.db.get(Site, e.site))
    for i in range((last - first).days + 1):
        e.db.merge(ArticleSearchDay(publication_id=pid, day=first + timedelta(days=i), client_id=e.cid,
                                    subject=subject, impressions=shows, clicks=clicks, position=position))
    e.db.commit()


@pytest.fixture
def article(st):
    pid = published(st.db, st.cid, "pismo", today() - timedelta(days=60), url=TARGET)
    st.db.execute(update(Site).where(Site.id == st.site).values(webmaster_host_id="https:example.ru:443"))
    st.db.commit()
    st.pid = pid
    return st


def test_yandex_counts_our_articles_with_every_day_read(article):
    st, last = article, today() - timedelta(days=page_lift.YANDEX_LAG)
    st.db.execute(update(PageWatch).values(enabled=False))
    st.db.commit()
    yandex(st, st.pid, TARGET, last - timedelta(days=26), last)
    assert near(st) == []  # одного дня нет
    yandex(st, st.pid, TARGET, last - timedelta(days=27), last)
    site = page_edit.site_of(st.db, st.cid)
    [page] = page_lift.near(st.db, st.cid, site)
    assert page["engines"] == {"yandex": {"url": TARGET, "shows": 140, "clicks": 0, "position": 14.0}}
    st.db.execute(update(ArticleSearchDay).values(subject="https:drugoy.ru:443"))
    st.db.commit()
    assert near(st) == []  # числа прежнего сайта


# ---------- числа до и после ----------

def test_link_raises_the_page(st):
    place(st)
    row = lift(st)
    assert row.result is None and row.url == TARGET
    assert (row.base["shows"], row.base["clicks"], row.base["position"]) == (300, 1, 18.0)
    assert len(row.base["peers"]) == 4
    assert {k.rsplit("/", 1)[1] for k in row.base["peers"]} == {"sosed-%d" % i for i in range(1, 5)}
    assert page_lift.view(st.db, st.cid)["items"][0]["due_at"] == (
        today() + timedelta(days=7 + 28 + page_watch.LAG_DAYS)).isoformat()
    row = later(st)
    assert (row.result, row.reason, row.after["position"]) == ("better", None, 9.0)
    got = page_lift.view(st.db, st.cid)
    assert (got["raised"], got["waiting"]) == (1, 0)
    assert got["items"][0]["before"] == {"shows": 300, "clicks": 1, "position": 18.0}


def test_numbers_are_kept_once_and_only_before_the_link(st):
    edit = place(st)
    numbers(st, TARGET, 999, 9, 12.0)
    page_lift.step(st.db, st.cid)
    assert lift(st).base["shows"] == 300
    st.db.delete(lift(st))
    st.db.commit()
    window(st, today() - timedelta(days=27))  # окно кончается днем ссылки: числа уже не «до»
    page_lift.step(st.db, st.cid)
    assert lift(st) is None
    window(st, today() - timedelta(days=30))
    late = now() - timedelta(days=3)
    window(st, today() - timedelta(days=31))
    st.db.execute(update(PageEdit).where(PageEdit.id == edit).values(verified_at=late, merged_at=late))
    st.db.commit()
    page_lift.step(st.db, st.cid)
    assert lift(st) is None  # обход опоздал


def test_stale_numbers_and_days_after_the_merge_are_not_before(st):
    edit = place(st)
    st.db.delete(lift(st))
    st.db.commit()
    window(st, today() - timedelta(days=100))  # Google давно молчит
    page_lift.step(st.db, st.cid)
    assert lift(st) is None
    window(st, today() - timedelta(days=30))  # живую страницу проверили через десять дней после слияния
    st.db.execute(update(PageEdit).where(PageEdit.id == edit).values(merged_at=now() - timedelta(days=10)))
    st.db.commit()
    page_lift.step(st.db, st.cid)
    assert lift(st) is None


def test_step_waits_for_the_client_before_page_watch(st, db):
    """Смена сайта и удаление держат клиента и ждут page_watch: обход берет их в том же порядке."""
    place(st)
    st.db.delete(lift(st))
    st.db.commit()
    with st.deps.factory()() as site, ThreadPoolExecutor(1) as pool:
        site.execute(select(Client.id).where(Client.id == st.cid).with_for_update())

        def run():
            with st.deps.factory()() as own:
                page_lift.step(own, st.cid)
        going = pool.submit(run)
        sleep(0.7)
        try:
            assert not going.done()
            site.execute(select(PageWatch.client_id).where(PageWatch.client_id == st.cid).with_for_update(nowait=True))
        finally:
            site.rollback()
        going.result(20)
    assert lift(st) is not None


def edited(e, url, merged, links=None):
    e.db.add(PageEdit(client_id=e.cid, site_id=e.site, kind="edit", url=url, slug=url[-9:-1], repo="a/b", path=url,
                      before_title="a", after_title="b", before_tokens={}, after_tokens={}, before_blob="1",
                      after_blob="2", mark=url[-9:-1], status="verified", preview_sha="", merged_at=merged,
                      expires_at=now(), links=links))
    e.db.commit()


def test_pages_we_changed_do_not_serve_for_comparison(st):
    edited(st, PEERS[0], now() - timedelta(days=5))
    place(st)
    assert sorted(k[-1] for k in lift(st).base["peers"]) == ["2", "3", "4"]
    st.db.execute(update(PageLift).values(placed_at=PageLift.placed_at - timedelta(days=40)))
    st.db.commit()
    edited(st, PEERS[1], now() - timedelta(days=20))  # после ссылки меняли и ее
    row = later(st, days=0)
    assert sorted(k[-1] for k in row.after["peers"]) == ["3", "4"] and row.reason == "no_control"


def test_page_from_the_first_ten_is_not_ours(st):
    numbers(st, TARGET, 300, 1, 7.0)
    place(st)
    assert lift(st) is None


@pytest.mark.parametrize("days, first, done", [(35, 30, False), (36, 30, False), (37, 30, True)])
def test_window_starts_a_week_after_the_link(st, days, first, done):
    place(st)
    assert (later(st, days=days).result is not None) is done


def base(position=18.0, clicks=1, peers=(20.0, 20.0, 20.0)):
    return {"shows": 300, "clicks": clicks, "position": position, "peers": {str(i): p for i, p in enumerate(peers)}}


@pytest.mark.parametrize("was, now_, result", [
    (base(), base(16.0), ("better", None)),
    (base(), base(16.1), ("same", None)),
    (base(), base(16.0, peers=(18.0, 18.0, 18.0)), ("same", "with_others")),  # поднялись все страницы сайта
    (base(), base(16.0, peers=(18.0,)), ("better", "no_control")),
    (base(clicks=5), base(9.0, clicks=4), ("same", "clicks")),  # место выше, а кликов меньше
    (base(), base(9.0, clicks=5, peers=(11.0, 11.0, 11.0)), ("same", "with_others")),
    (base(), base(20.0, peers=(22.0, 22.0, 22.0)), ("same", "with_others")),
    (base(), base(20.0, peers=(28.0, 28.0, 28.0)), ("same", "with_others")),  # опустилась, но меньше похожих
    (base(clicks=5), base(16.1, clicks=0), ("same", None)),
    (base(), base(20.0, clicks=1), ("worse", None)),
    (base(), base(20.0, clicks=2), ("same", "clicks")),
    (base(), base(18.0, peers=(25.0, 25.0, 25.0)), ("same", None)),  # сама страница не поднялась
    (base(), base(18.0, clicks=0, peers=(15.0, 15.0, 15.0)), ("same", None)),
    (base(), {**base(9.0), "shows": 19}, ("unknown", "few_shows")),
    (base(), base(None), ("unknown", "few_shows")),
])
def test_verdict(was, now_, result):
    assert page_lift.judge(was, now_) == result


def test_removed_link_and_second_change_give_no_verdict(st):
    edit = place(st)
    st.db.execute(update(PageEdit).values(status="rolled_back"))
    st.db.commit()
    row = later(st)
    assert (row.result, row.reason) == ("unknown", "link_gone")
    edited(st, TARGET, now() - timedelta(days=50))  # до ссылки: сравнению не мешает
    st.db.execute(update(PageEdit).values(status="replaced"))
    st.db.execute(update(PageLift).values(result=None, reason=None, ended_at=None))
    st.db.commit()
    page_lift.step(st.db, st.cid)
    assert lift(st).result == "better"
    st.db.execute(update(PageLift).values(result=None, reason=None, ended_at=None))
    edited(st, TARGET, now())
    st.db.commit()
    page_lift.step(st.db, st.cid)
    assert (lift(st).result, lift(st).reason) == ("unknown", "changed_too") and st.db.get(PageEdit, edit)


def test_another_site_of_the_project_ends_the_watch(st):
    place(st)
    assert page_lift.view(st.db, st.cid)["waiting"] == 1
    st.db.execute(update(Site).where(Site.id == st.site).values(url="https://drugoy.ru"))
    st.db.commit()
    assert page_lift.view(st.db, st.cid)["items"] == []
    row = later(st)
    assert (row.result, row.reason) == ("unknown", "link_gone")


def test_silent_google_is_not_a_verdict(st):
    place(st)
    st.db.execute(update(PageWatch).values(enabled=False))
    st.db.commit()
    back = timedelta(days=89)
    st.db.execute(update(PageLift).values(placed_at=PageLift.placed_at - back))
    st.db.commit()
    page_lift.step(st.db, st.cid)
    assert lift(st).result is None
    st.db.execute(update(PageLift).values(placed_at=PageLift.placed_at - timedelta(days=2)))
    st.db.commit()
    page_lift.step(st.db, st.cid)
    assert (lift(st).result, lift(st).reason) == ("unknown", "no_numbers")


def test_yandex_is_compared_by_its_own_days(article):
    st = article
    last = today() - timedelta(days=page_lift.YANDEX_LAG)
    yandex(st, st.pid, TARGET, last - timedelta(days=27), last)
    place(st)
    assert lift(st, "yandex").base["position"] == 14.0 and lift(st) is not None
    st.db.execute(update(PageLift).values(placed_at=PageLift.placed_at - timedelta(days=40)))
    st.db.execute(update(PageEdit).values(merged_at=PageEdit.merged_at - timedelta(days=40)))
    st.db.commit()
    first = today() - timedelta(days=33)
    yandex(st, st.pid, TARGET, first, first + timedelta(days=27), position=8.0, clicks=1)
    page_lift.step(st.db, st.cid)
    assert lift(st, "yandex").result is None  # свежий день окна Яндекс еще дополняет
    st.db.execute(update(PageLift).values(placed_at=PageLift.placed_at - timedelta(days=1)))
    st.db.commit()
    yandex(st, st.pid, TARGET, first - timedelta(days=1), first + timedelta(days=26), position=8.0, clicks=1)
    page_lift.step(st.db, st.cid)
    assert (lift(st, "yandex").result, lift(st, "yandex").reason) == ("better", "no_control")
    st.db.execute(update(PageLift).where(PageLift.engine == "google").values(result=None, ended_at=None))
    st.db.commit()
    got = page_lift.view(st.db, st.cid)
    assert (got["raised"], got["waiting"]) == (1, 0)  # страница одна, хоть поисковиков и два


def test_yandex_before_ends_with_the_merge(article):
    st = article
    edit = place(st)
    st.db.execute(update(PageEdit).where(PageEdit.id == edit).values(merged_at=now() - timedelta(days=12)))
    st.db.commit()
    last = today() - timedelta(days=13)
    yandex(st, st.pid, TARGET, last - timedelta(days=27), last + timedelta(days=6))
    st.db.delete(lift(st))
    st.db.commit()
    page_lift.step(st.db, st.cid)
    assert lift(st) is None and lift(st, "yandex").base["to"] == last.isoformat()


def test_waiting_link_is_watched_without_the_repository(st):
    place(st)
    st.db.execute(delete(RepoAccess).where(RepoAccess.client_id == st.cid))
    st.db.commit()
    assert st.cid in page_improve._clients(st.db)
    st.db.execute(update(PageLift).values(result="same", ended_at=now()))
    st.db.commit()
    assert st.cid not in page_improve._clients(st.db)


def test_sweep_keeps_the_numbers(st, monkeypatch):
    edit = auto(st)
    agree(st, [edit])
    sweep(st)
    sweep(st)
    page_improve.sweep_once(st.deps, st.runner)
    assert lift(st) is not None

    def broken(db, client_id):
        raise RuntimeError
    monkeypatch.setattr(page_lift, "step", broken)
    with pytest.raises(job_health.AllFailed):
        page_improve.sweep_once(st.deps, st.runner)


# ---------- стирание и кто видит ----------

def test_disconnected_google_erases_its_rows_only(article):
    st = article
    last = today() - timedelta(days=page_lift.YANDEX_LAG)
    yandex(st, st.pid, TARGET, last - timedelta(days=27), last)
    place(st)
    other = make_client(st.db, slug="page-lift-other")
    page_watch_gate.forget(st.db, other)
    st.db.commit()
    assert lift(st) is not None

    def rows():
        return int(lines_of(summary(st.db), "google data:")[0].split("rows=")[1].split()[0])
    before = rows()
    kept = lift(st)
    gone = {c.name: getattr(kept, c.name) for c in PageLift.__table__.columns}
    st.db.delete(kept)
    st.db.commit()
    assert rows() == before - 1  # строка Google без подключения видна в сводке сервера как остаток
    st.db.add(PageLift(**gone))
    st.db.commit()
    page_watch_gate.forget(st.db, st.cid)
    st.db.commit()
    assert lift(st) is None and lift(st, "yandex") is not None


def test_client_sees_numbers_and_support_sees_nothing(st, web):
    st.user.yandex_uid = "1001"
    st.db.commit()
    sign_in(web)
    got = web.get("/api/site/page-lift")
    assert got.status_code == 200 and got.json()["pages"][0]["url"] == TARGET and got.json()["total"] == 5
    assert not any("/api/site/page-lift".startswith(p) for p in support.VIEWER_GET)


def test_staff_sees_only_addresses(st):
    place(st)
    got = page_lift.view(st.db, st.cid, staff=True)
    assert got.keys() == {"pages", "total"} and set(got["pages"][0]) == {"url", "title"}
    page_edit.set_permission(st.db, client_id=st.cid, user_id=st.uid, on=False, version=None)
    st.db.commit()
    assert page_lift.view(st.db, st.cid, staff=True) == {"pages": [], "total": 0}  # клиент запретил: и список не отдаем
    assert page_lift.view(st.db, st.cid)["total"] > 0


def test_no_repository_no_offer(st, db):
    other = make_client(db, slug="page-lift-other")
    assert page_lift.view(db, other)["pages"] == []
    st.db.execute(update(PageWatchPage).where(PageWatchPage.url == TARGET).values(url="https://chuzhoy.ru/a/"))
    st.db.commit()
    assert len(page_lift.view(db, st.cid)["pages"]) == 4


def test_server_summary_names_no_addresses(st, db):
    place(st)
    client = db.get(Client, st.cid)
    client.internal = False
    assert ns._page_lift(db, client) is None
    other = db.get(Client, make_client(db, slug="page-lift-other"))
    other.internal = True
    assert ns._page_lift(db, other) == "yandex=no google=no reach=no results=no"
    client.internal = True
    line = ns._page_lift(db, client)
    assert line == "yandex=no google=yes reach=yes results=waiting:1-9"
