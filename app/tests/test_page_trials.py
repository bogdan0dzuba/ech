"""Проверка ссылок с контрольной группой (Issue #861): жребий, сроки, итог, запрет ссылок на контрольные страницы,
кабинет и стирание. Google и сайт клиента подменены."""
import random
import uuid
from datetime import timedelta

import pytest
from sqlalchemy import delete, func, select, update
from test_google_metrics import genv, ggw  # noqa: F401  (фикстуры)
from test_page_links import SOURCE, TARGET, find, propose, st, watch  # noqa: F401
from test_page_links import refused as refuses
from test_page_watch import NOT_TAKEN, SITE, UNKNOWN, Api, H, cid, go, site_of  # noqa: F401
from test_publisher import make_client

from echo_api import page_edit as pe
from echo_api import page_trials as pt
from echo_api import page_watch as pw
from echo_api.models import (
    AuditLog,
    Membership,
    PageEdit,
    PageEditSetting,
    PageTask,
    PageTrial,
    PageWatch,
    PageWatchPage,
    RepoAccess,
    Site,
    now,
)

START = now()
DAY = timedelta(days=1)


def pages(db, cid, n, prefix="/blog/p", bucket="not_crawled", coverage="URL is unknown to Google"):  # noqa: F811
    for i in range(n):
        db.add(PageWatchPage(client_id=cid, url="%s%s%02d/" % (SITE, prefix, i), bucket=bucket, coverage=coverage,
                             inspected_at=START))
    db.commit()


def queue(db, cid):  # noqa: F811
    site = db.scalar(select(Site).where(Site.client_id == cid))
    return pw._undecided(pw.queue(db, cid, site), "links", {})


def link(db, cid, target, status="verified", url=SITE + "/blog/x/", **over):  # noqa: F811
    site_id = db.scalar(select(Site.id).where(Site.client_id == cid))
    mark = uuid.uuid4().hex
    db.add(PageEdit(client_id=cid, site_id=site_id, kind="edit", url=url, slug="x", repo="a/b",
                    path=mark, before_title="", after_title="", before_tokens={}, after_tokens={},
                    links=[{"url": target}], before_blob="0" * 40, after_blob="1" * 40, preview_sha="2" * 64, mark=mark,
                    status=status, **{"expires_at": now() + DAY, **over}))


def trial_of(db):
    db.expire_all()
    return db.scalar(select(PageTrial))


def arm(trial, name):
    return [p["url"] for p in trial.pages if p["arm"] == name]


def begun(db, cid, n=40):  # noqa: F811
    pages(db, cid, n)
    assert pt.begin(db, cid, queue(db, cid), None, START) is None
    db.commit()
    return trial_of(db)


def step(db, cid, at):  # noqa: F811
    pt.step(db, db.get(PageWatch, cid), at)
    db.commit()
    return trial_of(db)


def answer(db, urls, at, bucket="indexed"):
    db.execute(update(PageWatchPage).where(PageWatchPage.url.in_(urls)).values(bucket=bucket, inspected_at=at))
    db.commit()


def watched(db, cid, linked=20):  # noqa: F811
    """Ссылки поставлены, наблюдение закончилось: (проверка, день итога)."""
    trial = begun(db, cid)
    for url in arm(trial, "link")[:linked]:
        link(db, cid, url)
    db.commit()
    trial = step(db, cid, START + 14 * DAY)
    assert trial.check_from == START + 28 * DAY
    return trial, trial.check_from + DAY


# ---------- расчет ----------

@pytest.mark.parametrize("a, b, n, p", [
    (5, 0, 10, 0.0325), (4, 0, 10, 0.0867), (6, 0, 20, 0.0202), (5, 0, 20, 0.0471), (7, 1, 20, 0.0436), (3, 3, 10, 1.0),
    (0, 0, 10, 1.0), (10, 10, 10, 1.0), (0, 5, 10, 0.0325)])
def test_fisher(a, b, n, p):
    assert pt.fisher(a, b, n) == pytest.approx(p, abs=0.0005)


def test_random_choice_rarely_proves_what_is_not_there():
    """Ссылки ничего не дают, страницы читаются с одной вероятностью: «помогло» выходит не чаще порога."""
    rng, wrong = random.Random(861), 0
    for _ in range(2000):
        a, b = (sum(rng.random() < 0.3 for _ in range(20)) for _ in range(2))
        wrong += pt.fisher(a, b, 20) < pt.ALPHA
    assert wrong / 2000 <= pt.ALPHA


def test_pairs_are_alike_and_the_lot_decides():
    urls = [("u%02d" % i, ("a", "blog")) for i in range(15)] + [("v%02d" % i, ("b", "blog")) for i in range(9)]
    got = pt.split(urls, random.Random(1))
    marks = dict(urls)
    pairs = {}
    for p in got:
        pairs.setdefault(p["pair"], {})[p["arm"]] = p["url"]
    assert len(pairs) == 11 and len({p["url"] for p in got}) == 22
    assert all(set(p) == {"link", "control"} and marks[p["link"]] == marks[p["control"]] for p in pairs.values())
    assert pt.split(urls, random.Random(2)) != got
    assert len(pt.split([("w%02d" % i, ()) for i in range(90)], random.Random(1))) == 2 * pt.PAIRS_MAX


# ---------- отбор ----------

def test_only_untouched_unread_pages_are_taken(db, cid):  # noqa: F811
    pages(db, cid, 26)
    urls = sorted(r["url"] for r in queue(db, cid))
    link(db, cid, urls[0], "proposed")
    link(db, cid, urls[1].rstrip("/"))
    link(db, cid, urls[2], "rejected")
    link(db, cid, urls[6], "stale")  # запроса не было
    link(db, cid, urls[7], "stale", pr_number=5)  # открытый запрос владелец может слить сам
    link(db, cid, urls[8], "proposed", expires_at=now() - DAY)
    link(db, cid, SITE + "/blog/other/", "open", url=urls[9])  # правка самой страницы еще идет
    db.execute(update(PageWatchPage).where(PageWatchPage.url == urls[4]).values(inspected_at=START - 8 * DAY))
    db.execute(update(PageWatchPage).where(PageWatchPage.url == urls[5]).values(bucket="indexed"))
    db.commit()
    got = {u for u, _ in pt.candidates(db, cid, queue(db, cid), START)}
    assert got == set(urls) - {urls[0], urls[1], urls[4], urls[5], urls[7], urls[9]}


def test_few_pages_are_not_split(db, cid):  # noqa: F811
    pages(db, cid, 23)
    pages(db, cid, 1, prefix="/uslugi/p")  # пары из разных разделов не бывает
    assert pt.begin(db, cid, queue(db, cid), None, START) == "few_pages" and trial_of(db) is None
    pages(db, cid, 1, prefix="/blog/z")
    assert pt.begin(db, cid, queue(db, cid), None, START) is None
    assert pt.begin(db, cid, queue(db, cid), None, START) == "trial_running"


# ---------- сроки и итог ----------

def test_watching_starts_when_all_links_are_seen(db, cid):  # noqa: F811
    trial = begun(db, cid)
    urls = arm(trial, "link")
    for url in urls[:19]:
        link(db, cid, url)
    link(db, cid, urls[19], "merged")
    db.commit()
    assert step(db, cid, START + 3 * DAY).check_from is None
    db.execute(update(PageEdit).values(status="verified"))
    db.commit()
    assert step(db, cid, START + 4 * DAY).check_from == START + 18 * DAY
    assert step(db, cid, START + 17 * DAY).status == "running"


@pytest.mark.parametrize("linked, status, reason", [(16, "running", None), (15, "done", "few_links")])
def test_too_few_links_is_no_result(db, cid, linked, status, reason):  # noqa: F811
    trial = begun(db, cid)
    for url in arm(trial, "link")[:linked]:
        link(db, cid, url)
    db.commit()
    assert step(db, cid, START + 14 * DAY - timedelta(seconds=1)).status == "running"
    trial = step(db, cid, START + 14 * DAY)
    assert (trial.status, trial.reason) == (status, reason)
    assert trial.result == ("no_data" if reason else None)


@pytest.mark.parametrize("link_read, control_read, result", [
    (6, 0, "helped"), (7, 1, "helped"), (6, 1, "not_proven"), (4, 0, "not_proven"), (20, 20, "not_proven"),
    (0, 0, "not_proven"), (0, 6, "worse")])
def test_result(db, cid, link_read, control_read, result):  # noqa: F811
    trial, at = watched(db, cid)
    answer(db, [p["url"] for p in trial.pages], at, "not_crawled")
    answer(db, arm(trial, "link")[:link_read] + arm(trial, "control")[:control_read], at, "crawled_not_indexed")
    trial = step(db, cid, at)
    assert (trial.status, trial.result, trial.finished_at) == ("done", result, at)
    assert pt.counts(trial) == ({"read": link_read, "pages": 20}, {"read": control_read, "pages": 20})


def test_page_left_without_a_link_stays_in_its_group(db, cid):  # noqa: F811
    trial, at = watched(db, cid, linked=16)
    answer(db, [p["url"] for p in trial.pages], at, "not_crawled")
    answer(db, arm(trial, "link")[:5], at)
    trial = step(db, cid, at)
    assert pt.counts(trial)[0] == {"read": 5, "pages": 20} and trial.result == "helped"


def test_old_and_unclear_answers_are_waited_for_and_not_counted(db, cid):  # noqa: F811
    trial, at = watched(db, cid)
    first = trial.pages[:4]  # две пары
    answer(db, [p["url"] for p in trial.pages], at, "indexed")
    answer(db, [first[0]["url"]], trial.check_from - DAY)  # ответ до конца наблюдения
    answer(db, [first[2]["url"]], at, "other")
    assert step(db, cid, at).status == "running"
    db.execute(update(PageWatchPage).values(tried_at=at + 5 * DAY))
    db.commit()
    trial = step(db, cid, trial.check_from + 7 * DAY)
    assert (trial.status, trial.result) == ("done", "not_proven")
    assert pt.counts(trial) == ({"read": 18, "pages": 18}, {"read": 18, "pages": 18})


@pytest.mark.parametrize("bucket, result", [("blocked", "not_proven"), ("redirect", "helped")])
def test_page_google_could_not_open_is_not_read(db, cid, bucket, result):  # noqa: F811
    trial, at = watched(db, cid)
    answer(db, [p["url"] for p in trial.pages], at, "not_crawled")
    answer(db, arm(trial, "link")[:6], at, bucket)
    assert step(db, cid, at).result == result


def test_broken_pass_does_not_close_the_trial(db, cid):  # noqa: F811
    """Google был отключен дольше срока: итог ждет прохода, который дошел до страниц проверки."""
    trial, _ = watched(db, cid)
    late = trial.check_from + 30 * DAY
    assert step(db, cid, late).status == "running"
    db.execute(update(PageWatchPage).values(tried_at=late - 3 * DAY))
    db.commit()
    assert step(db, cid, late).status == "running"
    db.execute(update(PageWatchPage).values(tried_at=late - DAY))
    db.commit()
    assert step(db, cid, late).reason == "few_answers"


def test_pages_of_the_trial_are_asked_first(cid, db, ggw, monkeypatch):  # noqa: F811
    urls = ["/blog/p%02d/" % i for i in range(30)]
    go(cid, ggw, Api(default=UNKNOWN), site_of(*urls))
    db.add(PageTrial(client_id=cid, kind="links", status="running", started_at=START, apply_until=START + DAY,
                     pages=[{"url": SITE + p, "arm": "link", "pair": 0, "read": None} for p in urls[-3:]]))
    db.execute(update(PageWatchPage).values(inspected_at=START - DAY, tried_at=START - DAY))
    db.commit()
    monkeypatch.setattr(pw, "DAILY_LIMIT", 3)
    api = Api(default=UNKNOWN)
    go(cid, ggw, api, site_of(*urls))
    assert sorted(api.asked) == [SITE + p for p in urls[-3:]]


def test_google_silence_is_no_data_not_failure(db, cid):  # noqa: F811
    trial, at = watched(db, cid)
    answer(db, arm(trial, "link"), at)
    db.execute(delete(PageWatchPage).where(PageWatchPage.url.in_(arm(trial, "control")[:11])))
    answer(db, arm(trial, "control")[11:], at)
    db.execute(update(PageWatchPage).values(tried_at=at + 5 * DAY))
    db.commit()
    trial = step(db, cid, trial.check_from + 7 * DAY)
    assert (trial.result, trial.reason) == ("no_data", "few_answers")


def test_links_removed_while_watching(db, cid):  # noqa: F811
    trial, at = watched(db, cid)
    answer(db, [p["url"] for p in trial.pages], at)
    some = select(PageEdit.id).limit(5).scalar_subquery()
    db.execute(update(PageEdit).where(PageEdit.id.in_(some)).values(status="rolled_back"))
    db.commit()
    trial = step(db, cid, at)
    assert (trial.result, trial.reason) == ("no_data", "few_links")


def test_daily_pass_moves_the_trial(cid, db, ggw):  # noqa: F811
    urls = ["/blog/p%02d/" % i for i in range(24)]
    go(cid, ggw, Api(default=UNKNOWN), site_of(*urls))
    assert pt.begin(db, cid, queue(db, cid), None, now()) is None
    db.commit()
    for url in arm(trial_of(db), "link"):
        link(db, cid, url)
    db.execute(update(PageWatchPage).values(inspected_at=START - DAY, tried_at=START - DAY))
    db.commit()
    go(cid, ggw, Api(default=UNKNOWN), site_of(*urls))
    trial = trial_of(db)
    assert trial.check_from is not None
    db.execute(update(PageTrial).values(check_from=START - DAY))
    db.execute(update(PageWatchPage).values(inspected_at=START - 2 * DAY, tried_at=START - 2 * DAY))
    db.commit()
    read = {u[len(SITE):]: NOT_TAKEN for u in arm(trial, "link")}
    go(cid, ggw, Api(read, default=UNKNOWN), site_of(*urls))
    assert trial_of(db).result == "helped"


def test_two_clients_with_the_same_addresses(db, cid):  # noqa: F811
    trial = begun(db, cid)
    other = make_client(db, slug="page-trials-other")
    db.add(PageWatch(client_id=other, enabled=True))
    db.execute(update(Site).where(Site.client_id == other).values(url=SITE))
    db.commit()
    pages(db, other, 40)
    control = arm(trial, "control")[0]
    assert pt.is_control(db, cid, control.rstrip("/")) and not pt.is_control(db, other, control)
    assert not pt.is_control(db, cid, "https://[/blog/")
    assert len(pt.candidates(db, other, queue(db, other), START)) == 40
    for url in arm(trial, "link"):
        link(db, other, url)
    db.commit()
    assert pt.view(db, cid, [], START)["running"]["linked"] == 0
    pt.step(db, db.get(PageWatch, other), START + 20 * DAY)
    db.commit()
    assert trial_of(db).status == "running"


# ---------- ссылки на контрольные страницы ----------

def test_control_page_gets_no_link(st):  # noqa: F811
    st.db.commit()
    edit = propose(st)
    client_id = st.db.scalar(select(PageEdit.client_id))

    def group(name, url=TARGET):
        st.db.execute(delete(PageTrial))
        st.db.add(PageTrial(client_id=client_id, kind="links", status="running", started_at=START, apply_until=START,
                            pages=[{"url": url.rstrip("/"), "arm": name, "pair": 0, "read": None}]))
        st.db.commit()

    group("control")
    refuses("trial_control", find, st)
    refuses("trial_control", propose, st)
    with pytest.raises(pe.Refused) as e:  # предложили до начала проверки, согласие уже во время нее
        pe.approve(st.db, client_id=client_id, user_id=None, edit_id=edit.id, sha=edit.preview_sha, deps=None,
                   runner=None)
    assert e.value.code == "trial_control"
    group("link")
    assert find(st)["sources"]
    group("control", SOURCE)  # Google прочитал контрольную сам: источником ссылки она тоже не будет
    watch(st, "kak-vybrat", "Письмо поставщику")
    refuses("trial_control", find, st)
    refuses("trial_control", propose, st)
    with pytest.raises(pe.Refused) as e:
        pe.approve(st.db, client_id=client_id, user_id=None, edit_id=edit.id, sha=edit.preview_sha, deps=None,
                   runner=None)
    assert e.value.code == "trial_control"
    st.db.execute(delete(PageEdit))
    st.db.commit()
    assert find(st, source=None)["sources"] == []
    st.db.execute(delete(PageTrial))
    st.db.commit()
    assert len(find(st, source=None)["sources"]) == 1


def test_title_of_a_control_page_waits(db, cid):  # noqa: F811
    trial = begun(db, cid)
    allow_edits(db, cid)
    with pytest.raises(pe.Refused) as e:
        pe.propose(db, client_id=cid, user_id=None, url=arm(trial, "control")[0], title="Новый", description=None,
                   file_sha="", deps=None)
    assert e.value.code == "trial_control"


def test_ready_needs_permission_and_access(st):  # noqa: F811
    client_id = st.db.scalar(select(Site.client_id))
    assert pe.ready(st.db, client_id)
    st.db.execute(update(PageEditSetting).values(version="2026-12-22.1"))
    st.db.commit()
    assert not pe.ready(st.db, client_id)
    st.db.execute(update(PageEditSetting).values(version=pe.PERMISSION_VERSION))
    st.db.execute(update(RepoAccess).values(status="needs_action"))
    st.db.commit()
    assert not pe.ready(st.db, client_id)


# ---------- кабинет ----------

@pytest.fixture
def repo(monkeypatch):
    """Доступ к репозиторию есть (его проверяет test_ready_needs_permission_and_access)."""
    monkeypatch.setattr(pe, "_access", lambda db, client_id: None)


def allow_edits(db, cid, **over):  # noqa: F811
    site_id = db.scalar(select(Site.id).where(Site.client_id == cid))
    db.add(PageEditSetting(site_id=site_id, client_id=cid, 
                           **{"enabled": True, "version": pe.PERMISSION_VERSION, **over}))
    db.commit()


def put(web, on):
    r = web.put("/api/site/page-watch/trial", headers=H, json={"on": on})
    return r.status_code, r.json()


def test_owner_starts_and_stops(cid, web, db, repo):  # noqa: F811
    pages(db, cid, 24)
    body = web.get("/api/site/page-watch").json()
    assert body["trial"]["can_start"] is True and body["trial"]["running"] is None
    assert put(web, True) == (409, {"error": "edit_off"})
    allow_edits(db, cid)
    assert put(web, False) == (409, {"error": "no_trial"})
    code, body = put(web, True)
    assert code == 200 and body["trial"]["can_start"] is False
    assert (body["trial"]["running"]["linked"], body["trial"]["running"]["pages"]) == (0, 12)
    rows = next(g["rows"] for g in body["groups"] if g["kind"] == "links")
    assert [r["trial"] for r in rows] == ["link"] * 12 + ["control"] * 12
    assert put(web, True) == (409, {"error": "trial_running"})
    code, body = put(web, False)
    assert code == 200 and body["trial"]["running"] is None and body["trial"]["last"] is None
    assert put(web, True)[0] == 200  # итога не было, поделить те же страницы заново можно
    assert [a.detail for a in db.scalars(select(AuditLog).where(AuditLog.action == "page_watch.trial")
                                         .order_by(AuditLog.id))] == [{"on": True}, {"on": False}, {"on": True}]


def test_old_text_of_permission_is_not_enough(cid, web, db, repo):  # noqa: F811
    pages(db, cid, 24)
    allow_edits(db, cid, version="2026-12-22.1")
    assert put(web, True) == (409, {"error": "edit_off"})


def test_decided_pages_are_left_out(cid, web, db, repo):  # noqa: F811
    pages(db, cid, 25)
    allow_edits(db, cid)
    for i in range(2):
        db.add(PageTask(client_id=cid, url="%s/blog/p%02d/" % (SITE, i), kind="links", status="dismissed"))
    db.commit()
    assert put(web, True) == (409, {"error": "few_pages"})


def test_member_and_switched_off_check(cid, web, db, repo):  # noqa: F811
    pages(db, cid, 24)
    allow_edits(db, cid)
    db.execute(update(Membership).values(role="member"))
    db.commit()
    assert put(web, True)[0] == 403
    db.execute(update(Membership).values(role="owner"))
    db.execute(update(PageWatch).values(enabled=False))
    db.commit()
    assert put(web, True) == (409, {"error": "watch_off"})
    assert web.get("/api/site/page-watch").json()["trial"] is None


def test_pages_google_read_itself_stay_in_the_trial(cid, web, db, repo):  # noqa: F811
    """Из очереди ссылок страница ушла: ссылка ей по правилам нужна, а контрольную по-прежнему не трогаем."""
    pages(db, cid, 24)
    allow_edits(db, cid)
    put(web, True)
    trial = trial_of(db)
    treated, control = arm(trial, "link"), arm(trial, "control")
    answer(db, [treated[0], control[0]], now(), "crawled_not_indexed")
    link(db, cid, treated[1])
    link(db, cid, treated[1], "open")  # вторая ссылка в работе проверенную не отменяет
    link(db, cid, treated[2], "open")
    link(db, cid, treated[3], "closed", pr_number=7)  # ссылки нет, место нужно подобрать снова
    link(db, cid, treated[4], "diverged", pr_number=8)
    db.commit()
    body = web.get("/api/site/page-watch").json()
    assert sorted(body["trial"]["running"]["todo"]) == sorted([treated[0], *treated[3:]])
    assert body["trial"]["running"]["linked"] == 1
    rework = next(g["rows"] for g in body["groups"] if g["kind"] == "rework")
    assert {r["url"]: r["trial"] for r in rework} == {treated[0]: "link", control[0]: "control"}
    task = {"url": control[0], "kind": "rework", "status": "in_work"}
    r = web.post("/api/site/page-watch/tasks", headers=H, json=task)
    assert (r.status_code, r.json()) == (409, {"error": "trial_control"})
    assert web.post("/api/site/page-watch/tasks", headers=H, json={**task, "status": None}).status_code == 200
    put(web, False)
    assert web.post("/api/site/page-watch/tasks", headers=H, json=task).status_code == 200


def test_result_is_shown_and_erased_with_google_data(cid, web, db):  # noqa: F811
    trial, at = watched(db, cid)
    answer(db, [p["url"] for p in trial.pages], at, "not_crawled")
    answer(db, arm(trial, "link")[:6], at)
    step(db, cid, at)
    last = web.get("/api/site/page-watch").json()["trial"]["last"]
    assert (last["result"], last["link"], last["control"]) == (
        "helped", {"read": 6, "pages": 20}, {"read": 0, "pages": 20})
    web.put("/api/site/page-watch/settings", headers=H, json={"enabled": False, "hold_new": True})
    db.expire_all()
    assert db.scalar(select(func.count()).select_from(PageTrial)) == 0
