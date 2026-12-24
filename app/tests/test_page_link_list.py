"""Список внутренних ссылок с одним согласием (docs/PAGE-EDIT.md, раздел 3б): подбор без человека, согласие, очередь."""
import threading
from datetime import timedelta

import pytest
from sqlalchemy import select, text, update
from test_page_edit import PATH, SEEN, H, again, approve, cabinet, fresh, slot  # noqa: F401
from test_page_links import FILE, TARGET, TOPIC, LinkDeps, link_env, propose, refused, watch
from test_publisher import make_client
from test_site_repo_publisher import SITE
from test_repo_reach_run import verdict

from echo_api import page_edit as pe
from echo_api import page_trials, repo_access
from echo_api.models import AuditLog, Membership, PageEdit, PageTrial, Site, now
from echo_api.publishing import live_page


@pytest.fixture
def st(db):
    e = link_env(db)
    # время слияния у подделки по умолчанию постоянное (10.12.2026): через LIVE_MAX (14 дней) только что слитая
    # правка считалась давней и переставала держать место в очереди, тест упал бы у всех с 24.12.2026
    merge = e.gh.merge
    e.gh.merge = lambda number, at=None: merge(number, at or now().strftime("%Y-%m-%dT%H:%M:%SZ"))
    return e


def target(e, n):
    url = "%s/blog/cel-%d/" % (SITE, n)
    e.deps.heads[url] = live_page.Head("ok", TOPIC, None, h1=TOPIC)
    return url


def auto(e, url=TARGET):
    pe._LINK_AT.clear()  # в тестах время не идет
    return pe.auto_link(e.db, client_id=e.cid, user_id=e.uid, url=url, deps=e.deps)


def listed(e, n):
    """n предложений, каждое со своей страницы на свою."""
    for i in range(n):
        watch(e, "s%d" % i, "Письмо поставщику")
    return [auto(e, target(e, i)) for i in range(n)]


def agree(e, edits, **sha):
    return pe.approve_links(e.db, client_id=e.cid, user_id=e.uid, deps=e.deps, runner=e.runner,
                            items=[(str(x.id), sha.get("sha", x.preview_sha)) for x in edits])


def sweep(e):
    e.db.rollback()
    e.db.execute(update(PageEdit).where(PageEdit.next_at.is_not(None)).values(next_at=now()))
    e.db.commit()
    pe.sweep_once(e.deps)
    e.db.rollback()


def states(e):
    e.db.rollback()
    got = pe.view(e.db, e.cid)["edits"]
    return {s: sum(x["status"] == s for x in got) for s in {x["status"] for x in got}}


# ---------- подбор ----------

def test_place_is_chosen_by_the_server_and_nothing_is_written(st):
    watch(st, "daleko", "Письмо")
    best = watch(st, "blizko", "Письмо поставщику: образец")
    edit = auto(st)
    assert (edit.url, edit.status, edit.links[0]["mode"], edit.links[0]["text"]) == (
        best, "proposed", "wrap", "письмо поставщику")
    assert st.gh.writes() == []
    refused("link_exists", auto, st)


def test_too_general_words_are_replaced_by_the_title(st):
    long = "Письмо поставщику: образец запроса цены, сроков, доставки"
    st.deps.heads[TARGET] = live_page.Head("ok", long, None, h1=long)
    watch(st, "blizko", "Письмо поставщику")
    link = auto(st).links[0]
    assert (link["mode"], link["text"]) == ("line", long)


def test_words_with_half_of_the_topic_are_enough():
    place = {"mode": "wrap", "text": "письмо поставщику"}
    line = {"mode": "line", "text": "x"}
    found = {"title": "Письмо поставщику образец запроса", "sources": [{"places": [place, line]}]}
    assert pe._best_place(found)[1] is place
    found["title"] += " доставка"
    assert pe._best_place(found)[1] is line
    assert pe._best_place({"title": "а", "sources": []}) is None


def test_missing_sources_in_the_repo_are_named(st):
    """Google страницы знает, а их файлов в основной ветке нет: причина своя, а не «нет подходящих»."""
    watch(st, "a1", "Письмо поставщику"), watch(st, "a2", "Письмо поставщику")
    files = st.gh.branches["main"]["files"]
    first, second = (PATH.replace("kak-vybrat", s) for s in ("a1", "a2"))
    kept = files.pop(first), files.pop(second)
    refused("sources_not_in_repo", auto, st)
    files[first] = b"---\ntitle: x\n---\n"  # файл есть, места в нем нет: причина уже не только в файлах
    refused("no_sources", auto, st)
    files[second] = kept[1]
    assert auto(st).path == second


def test_rejected_page_is_not_offered_again(st):
    first, second = watch(st, "a1", "Письмо поставщику"), watch(st, "a2", "Письмо поставщику")
    edit = auto(st)
    assert edit.url == first
    pe.reject(st.db, client_id=st.cid, user_id=st.uid, edit_id=edit.id)
    other = auto(st, target(st, 1))  # отказ был только для той страницы
    assert other.url == first
    pe.reject(st.db, client_id=st.cid, user_id=st.uid, edit_id=other.id)
    again_ = auto(st)
    assert again_.url == second
    pe.reject(st.db, client_id=st.cid, user_id=st.uid, edit_id=again_.id)
    refused("no_sources", auto, st)


def test_control_page_and_permission(st, db, monkeypatch):
    watch(st, "a1", "Письмо поставщику")
    monkeypatch.setattr(page_trials, "is_control", lambda db, cid, url: url == TARGET)
    refused("trial_control", auto, st)
    monkeypatch.undo()
    pe.set_permission(db, client_id=st.cid, user_id=st.uid, on=False, version=None)
    refused("permission_off", auto, st)
    assert st.gh.writes() == []


def test_two_searches_at_once_leave_one_link(st, monkeypatch):
    """Вторая вкладка успела предложить ссылку на ту же страницу, пока первая читала сайт."""
    watch(st, "a1", "Письмо поставщику")
    was = pe.find_links

    def slow(db, **kw):
        found = was(db, **kw)
        monkeypatch.setattr(pe, "find_links", was)
        propose(st)
        return found
    monkeypatch.setattr(pe, "find_links", slow)
    refused("link_exists", auto, st)
    assert len(st.db.scalars(select(PageEdit)).all()) == 1


# ---------- согласие ----------

def test_one_consent_puts_all_links_in_turn(st, monkeypatch):
    verdict(st.db, st.cid, updates="yes")  # сборка меняет страницы: проверено (repo_reach)
    edits = listed(st, 5)
    assert len({x.url for x in edits}) == 5
    st.deps.built = False
    st.deps.shown = dict(st.gh.branches["main"]["files"])
    agree(st, edits)
    assert len(st.gh.merges) == 3 and states(st) == {"merged": 3, "queued": 2}
    sweep(st)
    assert len(st.gh.merges) == 3  # страницы еще прежние: дальше не идем
    st.deps.built = True
    sweep(st)
    sweep(st)
    assert states(st) == {"verified": 5} and len(st.gh.merges) == 5
    journal = st.db.scalars(select(AuditLog).where(AuditLog.action == "page_edit.approved")).all()
    assert [j.detail for j in journal] == [{"listed": 5}] * 5


def test_unproven_site_gets_one_link_first(st):
    """Меняет ли выкладка страницы, неизвестно (repo_reach): остальные ждут, пока сайт не покажет первую."""
    edits = listed(st, 4)
    st.deps.built = False
    st.deps.shown = dict(st.gh.branches["main"]["files"])
    agree(st, edits)
    sweep(st)
    assert len(st.gh.merges) == 1 and states(st) == {"merged": 1, "queued": 3}
    st.deps.built = True
    for _ in range(3):
        sweep(st)
    assert states(st) == {"verified": 4}


def test_daily_limit_holds_the_queue(st, monkeypatch):
    monkeypatch.setattr(pe, "MAX_PER_DAY", 2)
    merge = st.gh.merge
    monkeypatch.setattr(st.gh, "merge", lambda number: merge(number, at=now().isoformat()))
    edits = listed(st, 5)
    agree(st, edits)
    for _ in range(3):
        sweep(st)
    assert states(st) == {"verified": 2, "queued": 3}
    alone = propose(st, url=target(st, 9))
    refused("daily_limit", approve, st, alone)
    # на следующий день уходят следующие две, хотя согласие вчерашнее
    st.db.execute(text("UPDATE page_edit SET approved_at = approved_at - interval '25 hours', "
                       "merged_at = merged_at - interval '25 hours'"))
    st.db.execute(text("UPDATE page_edit_setting SET changed_at = changed_at - interval '26 hours'"))
    st.db.commit()
    for _ in range(3):
        sweep(st)
    assert states(st) == {"verified": 4, "queued": 1, "proposed": 1}


def test_queue_does_not_take_the_place_of_a_single_edit(st):
    edits = listed(st, 5)
    st.db.execute(update(PageEdit).where(PageEdit.id.in_([x.id for x in edits])).values(
        status="opening", error=pe.QUEUED, approved_at=now()))
    st.db.commit()
    alone = propose(st, url=target(st, 9))
    approve(st, alone)
    assert fresh(st, alone).status == "verified"


def test_consent_is_for_the_whole_list_or_nothing(st):
    edits = listed(st, 3)
    refused("preview_changed", agree, st, edits, sha="0" * 64)
    refused("bad_list", agree, st, [])
    refused("bad_list", agree, st, [edits[0], edits[0]])
    st.db.execute(update(PageEdit).where(PageEdit.id == edits[2].id).values(expires_at=now() - timedelta(seconds=1)))
    st.db.commit()
    refused("expired", agree, st, edits)
    assert states(st) == {"proposed": 2, "expired": 1} and st.gh.writes() == []
    header = pe.PageEdit(**{c.key: getattr(edits[0], c.key) for c in PageEdit.__table__.columns
                            if c.key not in ("id", "links", "path", "mark")}, links=None, path="x", mark="f" * 32)
    st.db.add(header)  # заголовок страницы списком не согласуют
    st.db.commit()
    refused("bad_list", agree, st, [edits[0], header])
    other = make_client(st.db, slug="page-list-other")
    refused("not_found", pe.approve_links, st.db, client_id=other, user_id=st.uid, deps=st.deps, runner=st.runner,
            items=[(str(edits[0].id), edits[0].preview_sha)])
    assert states(st)["proposed"] == 3


def test_control_page_stops_the_list(st, monkeypatch):
    edits = listed(st, 2)
    monkeypatch.setattr(page_trials, "is_control", lambda db, cid, url: url == edits[1].url)
    refused("trial_control", agree, st, edits)
    assert states(st) == {"proposed": 2}


# ---------- очередь ----------

def queue_of(e, n=4):
    """Все n ссылок согласованы, ни одна еще не ушла."""
    edits = listed(e, n)
    e.runner = type("Later", (), {"submit": lambda self, fn: None})()
    agree(e, edits)
    e.runner = pe.InlineRunner()
    assert states(e) == {"queued": n} and e.gh.writes() == []
    return edits


def test_queued_link_can_be_removed(st):
    edits = queue_of(st)
    pe.reject(st.db, client_id=st.cid, user_id=st.uid, edit_id=edits[0].id)
    item = next(x for x in pe.view(st.db, st.cid)["edits"] if x["status"] == "queued")
    assert (item["can_reject"], item["can_check"], item["can_approve"], item["error"]) == (True, False, False, None)
    sweep(st)
    assert states(st) == {"rejected": 1, "verified": 3}
    refused("not_proposed", pe.reject, st.db, client_id=st.cid, user_id=st.uid, edit_id=edits[1].id)


def test_queue_stops_with_the_permission(st):
    queue_of(st)
    pe.set_permission(st.db, client_id=st.cid, user_id=st.uid, on=False, version=None)
    pe.set_permission(st.db, client_id=st.cid, user_id=st.uid, on=True, version=pe.PERMISSION_VERSION, **SEEN)
    sweep(st)
    assert states(st) == {"rejected": 4} and st.gh.writes() == []


def test_removed_from_the_queue_is_not_counted(st, monkeypatch):
    monkeypatch.setattr(pe, "MAX_PER_DAY", 2)
    edits = queue_of(st)
    for edit in edits[:2]:
        pe.reject(st.db, client_id=st.cid, user_id=st.uid, edit_id=edit.id)
    sweep(st)
    assert states(st) == {"rejected": 2, "verified": 2}


def test_permission_off_drops_the_queue_without_counting(st, monkeypatch):
    monkeypatch.setattr(pe, "MAX_PER_DAY", 1)
    queue_of(st, 2)
    pe.set_permission(st.db, client_id=st.cid, user_id=st.uid, on=False, version=None)
    pe.set_permission(st.db, client_id=st.cid, user_id=st.uid, on=True, version=pe.PERMISSION_VERSION, **SEEN)
    alone = auto(st, SITE + "/blog/cel-0/")  # снято не человеком: ту же страницу предлагаем снова
    assert alone.slug == "s0"
    approve(st, alone)
    assert fresh(st, alone).status == "verified"


def test_queue_waits_for_a_stopped_client_and_broken_access(st, monkeypatch):
    queue_of(st)
    monkeypatch.setattr(pe, "_stopped", lambda db, cid: "service_hold")
    sweep(st)
    assert states(st) == {"queued": 4}
    monkeypatch.undo()
    repo_access.mark_problem(st.db, st.cid, repo_access.get(st.db, st.cid).repo, "token_invalid")
    sweep(st)
    assert states(st) == {"queued": 4} and st.gh.writes() == []


def test_old_consent_does_not_reach_the_site(st):
    queue_of(st, 1)
    st.db.execute(update(PageEdit).values(approved_at=now() - pe.PR_MAX_AGE - timedelta(minutes=1)))
    st.db.commit()
    sweep(st)
    assert states(st) == {"expired": 1} and st.gh.writes() == []


def test_changed_file_drops_only_its_link(st):
    edits = queue_of(st, 2)
    st.gh.foreign_file(PATH.replace("kak-vybrat", edits[0].slug), FILE + b"x")
    sweep(st)
    assert states(st) == {"stale": 1, "verified": 1}


def test_queue_item_goes_to_work_when_its_turn_comes(st, monkeypatch):
    seen = []
    monkeypatch.setattr(pe, "_task", lambda db, edit, user_id: seen.append((edit.id, user_id)))
    edits = queue_of(st, 1)
    assert seen == []
    sweep(st)
    assert seen == [(edits[0].id, st.uid)]


def test_queue_of_another_site_takes_no_place(st):
    edits = queue_of(st, 1)
    other = make_client(st.db, slug="page-list-busy")
    site = st.db.scalar(select(Site.id).where(Site.client_id == other))
    row = {c.key: getattr(edits[0], c.key) for c in PageEdit.__table__.columns if c.key not in ("id", "path", "mark")}
    for n in range(pe.MAX_PER_DAY):
        st.db.add(PageEdit(**{**row, "client_id": other, "site_id": site, "status": "open", "error": None,
                              "next_at": None, "path": str(n), "mark": "%032d" % n}))
    st.db.commit()
    sweep(st)
    assert fresh(st, edits[0]).status == "verified"


def test_cabinet_list_flow(cabinet, db):  # noqa: F811
    web, gh, cid = cabinet
    from types import SimpleNamespace

    from echo_api.main import app

    deps = LinkDeps(gh)
    e = SimpleNamespace(db=db, gh=gh, cid=cid, deps=deps, site=db.scalar(select(Site.id).where(Site.client_id == cid)))
    app.dependency_overrides[pe.get_deps] = lambda: deps
    base = "/api/site/page-edit"
    web.put(base + "/permission", json={"enabled": True, "version": pe.PERMISSION_VERSION, **SEEN}, headers=H)
    watch(e, "s1", "Письмо поставщику")
    watch(e, "s2", "Письмо поставщику")
    for n in range(2):
        pe._LINK_AT.clear()
        got = web.post(base + "/links/auto", json={"url": target(e, n)}, headers=H)
        assert got.status_code == 200
    items = [{"id": x["id"], "preview_sha": x["preview_sha"]} for x in got.json()["edits"]]
    assert len(items) == 2
    for bad in ([], items * 11, [{**items[0], "url": "x"}]):
        assert web.post(base + "/links/approve", json={"items": bad}, headers=H).status_code == 422
    assert web.post(base + "/links/approve", json={"items": [{"id": "x", "preview_sha": ""}]},
                    headers=H).status_code == 404
    done = web.post(base + "/links/approve", json={"items": items}, headers=H).json()
    assert [x["status"] for x in done["edits"]] == ["verified", "verified"]
    db.execute(update(Membership).where(Membership.client_id == cid).values(role="member"))
    db.commit()
    for path, sent in (("/links/auto", {"url": TARGET}), ("/links/approve", {"items": items})):
        assert web.post(base + path, json=sent, headers=H).status_code == 403
        assert web.post(base + path, json=sent).status_code == 403  # без Origin


# ---------- по замечаниям приемки PR 1398 ----------
def trial(e, control):
    e.db.execute(text("delete from page_trial"))
    e.db.add(PageTrial(client_id=e.cid, kind="links", status="running", started_by=e.uid, started_at=now(),
                       apply_until=now() + timedelta(days=14),
                       pages=[{"url": control, "arm": "control", "pair": 0, "read": None}]))
    e.db.commit()


def test_real_control_page_stops_the_list_as_target_and_source(st):
    """Настоящая строка проверки, а не подмена is_control: контрольная страница как цель ссылки и как источник."""
    edits = listed(st, 2)
    for control in (edits[1].links[0]["url"].rstrip("/"), edits[0].url):
        trial(st, control)
        refused("trial_control", agree, st, edits)
    assert states(st) == {"proposed": 2} and st.gh.writes() == []


def test_parallel_passes_keep_three_places(st):
    ids = [e.id for e in queue_of(st, 8)]
    st.deps.built = False  # сайт не собрался: слитые ссылки места не отдают
    st.deps.shown = dict(st.gh.branches["main"]["files"])
    st.db.rollback()
    start, errors = threading.Barrier(len(ids)), []

    def one(edit_id):
        start.wait(30)
        try:
            pe.advance(edit_id, st.deps)
        except Exception as e:
            errors.append(e)

    threads = [threading.Thread(target=one, args=(i,), daemon=True) for i in ids]
    for t in threads:
        t.start()
    for t in threads:
        t.join(60)
    assert not errors and not any(t.is_alive() for t in threads)
    assert len(st.gh.merges) <= pe.MAX_ACTIVE and states(st)["queued"] >= len(ids) - pe.MAX_ACTIVE


def test_one_link_in_two_spellings_is_refused(st):
    edit = listed(st, 1)[0]
    with pytest.raises(pe.Refused) as got:
        pe.approve_links(st.db, client_id=st.cid, user_id=st.uid, deps=st.deps, runner=st.runner,
                         items=[(str(edit.id), edit.preview_sha), (edit.id.hex, edit.preview_sha)])
    assert got.value.code == "bad_list" and states(st) == {"proposed": 1}


def test_unfinished_edit_counts_after_a_day(st):
    """Открытый запрос идет в суточный предел при любом возрасте согласия, законченный без слияния нет."""
    edit = queue_of(st, 1)[0]
    old = now() - timedelta(hours=30)
    for status, count in (("open", 1), ("failed", 0)):
        st.db.execute(update(PageEdit).where(PageEdit.id == edit.id).values(status=status, error=None, approved_at=old))
        st.db.commit()
        assert pe._used_today(st.db, edit.site_id) == count


def test_link_removed_while_waiting_does_not_leave(st, monkeypatch):
    """Ссылку сняли, пока проход ждал места: дальше он не идет и строку задачи не заводит."""
    edit, tasks, count = queue_of(st, 1)[0], [], pe._used_today

    def removed_meanwhile(db, site_id):
        with st.deps.factory()() as other:
            other.execute(update(PageEdit).values(status="rejected", error=None, next_at=None))
            other.commit()
        return count(db, site_id)

    monkeypatch.setattr(pe, "_used_today", removed_meanwhile)
    monkeypatch.setattr(pe, "_task", lambda *a: tasks.append(a))
    edit_id = edit.id
    st.db.rollback()
    pe.advance(edit_id, st.deps)
    assert states(st) == {"rejected": 1} and tasks == [] and st.gh.writes() == []
