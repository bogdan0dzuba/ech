"""Очередь сайта в «Ходе работы» клиента (client_progress.site_queue) против настоящего публикатора: если ход работы
говорит «в очереди», публикатор берет статью, и наоборот (иначе ложный или пропущенный застой, client_stall)."""
import uuid
from datetime import UTC, timedelta
from types import SimpleNamespace

import pytest
from helpers import seal_baseline
from sqlalchemy import delete, select, text
from test_publisher import (
    T0,
    FakeChannel,
    FakeClock,
    Platform,
    Source,
    approve,
    imp,
    make_client,
    pub,
    publisher,
    variant,
)
from test_service_publication import activate

from echo_api import (
    articles_routes,
    client_progress,
    echo_results,
    publish_connection,
    release_stop,
    service_activation,
)
from echo_api.models import Article, Client, ClientBlog, DeletionRequest, PageWatch, Publication, ServicePackage, now
from echo_api.publishing import content


def queue(db, cid, now=T0):
    db.expire_all()
    return client_progress.site_queue(db, db.get(Client, cid), now)


def taken(db):
    """Настоящий проход публикатора: сколько раз он пошел на площадку."""
    db.commit()
    site = Platform()
    publisher(Source(site=FakeChannel(site)), FakeClock()).run_once()
    return site.calls


def manual(db, cid, aid):
    assert content.take_manual(db, cid, pub(db, aid).id, user_id=None, role="admin", now=T0)


def later(db, cid, aid):
    db.get(Article, aid).publish_after = T0 + timedelta(days=3)


def block_payment(monkeypatch):
    monkeypatch.setattr(service_activation, "allowed", lambda *a: False)


CASES = ("approved", "in_review", "auto", "auto_reimported", "auto_unpaid_approved", "auto_package_changed",
         "auto_package_changed_approved", "manual", "no_baseline", "restore_hold", "later", "limit_zero",
         "content_changed_in_db", "index_share_hold")
EXPECTED = {"approved": "go", "in_review": "", "auto": "go", "auto_reimported": "go",
            "auto_unpaid_approved": "auto_blocked", "auto_package_changed": "auto_blocked",
            "auto_package_changed_approved": "go", "manual": "manual", "no_baseline": "baseline_wait",
            "restore_hold": "restore_hold", "later": "date", "limit_zero": "limit_zero", "content_changed_in_db": "",
            "index_share_hold": "index_share_hold"}


@pytest.mark.parametrize("case", CASES)
def test_queue_matches_publisher(db, monkeypatch, case):
    cid = make_client(db, baseline=case != "no_baseline", **({"site_daily_limit": 0} if case == "limit_zero" else {}))
    if case.startswith("auto"):
        activate(db, monkeypatch, cid)
    aid = imp(db, cid).article_id
    if case in ("approved", "auto_unpaid_approved", "auto_package_changed_approved", "manual", "no_baseline",
                "restore_hold", "later", "limit_zero", "content_changed_in_db", "index_share_hold"):
        approve(db, cid, aid)
    if case == "auto_reimported":
        imp(db, cid, body="v2")
    if case == "auto_unpaid_approved":
        block_payment(monkeypatch)
    if case.startswith("auto_package_changed"):
        old = db.scalar(select(ServicePackage).where(ServicePackage.client_id == cid))
        row = db.get(service_activation.ServiceActivation, cid)
        row.site_url = "https://old.example"  # адрес сменился после включения: нужно включить заново
        assert old is not None
        block_payment(monkeypatch)  # настоящая allowed при другом адресе отказывает; подмена activate адрес не смотрит
    if case == "manual":
        manual(db, cid, aid)
    if case == "restore_hold":
        db.execute(text("UPDATE publisher_guard SET hold_since = now(), hold_reason = 'manual' WHERE id = 1"))
    if case == "later":
        later(db, cid, aid)
    if case == "content_changed_in_db":
        db.get(Article, aid).approved_sha256 = "0" * 64
    if case == "index_share_hold":  # запрет новых статей по доле страниц в индексе (решение 1344)
        db.add(PageWatch(client_id=cid, hold_new=True))
    db.commit()
    state = queue(db, cid)[0]
    assert state == EXPECTED[case]
    assert taken(db) == (1 if state == "go" else 0)


def test_queue_waits_for_package_start(db, monkeypatch):
    cid = make_client(db)
    activate(db, monkeypatch, cid)
    imp(db, cid)
    pkg = db.scalar(select(ServicePackage).where(ServicePackage.client_id == cid))
    pkg.started_on = T0.date() + timedelta(days=10)
    db.commit()
    block_payment(monkeypatch)
    monkeypatch.setattr(service_activation, "eligibility", lambda *a, **k: "payment_required")
    assert queue(db, cid) == ("auto_blocked", None)  # не оплачено: ждать начала нечего, действует команда
    monkeypatch.setattr(service_activation, "eligibility", lambda *a, **k: None)
    assert queue(db, cid) == ("starts", pkg.started_on)


def test_queue_is_scoped_to_client_channel_and_live_articles(db):
    mine = make_client(db)
    other = make_client(db, slug="drugoy", site="https://drugoy.ru")
    theirs = imp(db, other).article_id
    approve(db, other, theirs)
    assert queue(db, mine) == ("", None) and queue(db, other)[0] == "go"  # чужая очередь не моя
    aid = imp(db, mine, variants=(variant(),)).article_id
    approve(db, mine, aid)
    db.execute(delete(Publication).where(Publication.article_id == aid, Publication.channel == "site"))
    db.commit()
    assert pub(db, aid, "tg").status == "pending" and queue(db, mine) == ("", None)  # анонс это не статья на сайт
    db.execute(delete(Publication).where(Publication.client_id == mine))
    gone = imp(db, mine, slug="snyataya").article_id
    approve(db, mine, gone)
    db.get(Article, gone).withdrawn_at = T0.astimezone(UTC)
    db.commit()
    assert queue(db, mine) == ("", None)


def test_restore_check_row_is_not_reported_as_queued(db):
    """Issue #1271 (1257-Д1): после восстановления базы `Publisher.claim` не берет строку, пока ее не сверили."""
    cid = make_client(db)
    aid = imp(db, cid).article_id
    approve(db, cid, aid)
    row = pub(db, aid)
    row.restore_check = True
    db.commit()
    assert queue(db, cid) == ("restore_check", None)
    db.execute(text("UPDATE publisher_guard SET hold_since = now(), hold_reason = 'manual' WHERE id = 1"))
    db.commit()
    assert queue(db, cid) == ("restore_hold", None)  # после восстановления стоят оба: главный общий запрет
    db.execute(text("UPDATE publisher_guard SET hold_since = NULL, hold_reason = '' WHERE id = 1"))
    db.commit()
    site = Platform()
    site.reconcile_error = True  # сверка не удалась: строка остается помеченной и не уходит
    publisher(Source(site=FakeChannel(site)), FakeClock()).run_once()
    assert site.calls == 0 and queue(db, cid) == ("restore_check", None)
    other = imp(db, cid, slug="drugaya").article_id  # обычная строка рядом: очередь есть
    approve(db, cid, other)
    assert queue(db, cid) == ("go", None)


def test_queue_stops_without_work_access(db, monkeypatch):
    cid = make_client(db)
    approve(db, cid, imp(db, cid).article_id)
    monkeypatch.setattr(client_progress.work_access, "allows", lambda *a: False)
    assert queue(db, cid) == ("work_access", None)


def test_auto_approved_article_needs_its_permission(db, monkeypatch):
    cid = make_client(db)
    activate(db, monkeypatch, cid)
    approve(db, cid, imp(db, cid).article_id)
    db.commit()
    monkeypatch.setattr(client_progress.service_publication, "service_approved", lambda *a: True)
    monkeypatch.setattr(client_progress.service_publication, "authorized", lambda *a: False)
    assert queue(db, cid) == ("auto_blocked", None)
    assert taken(db) == 0  # публикатор отказывает той же проверкой
    monkeypatch.setattr(client_progress.service_publication, "authorized", lambda *a: True)
    assert queue(db, cid) == ("go", None)


def test_card_names_why_taken_article_is_stuck(db, monkeypatch):
    """1326-Е1: статью взяли на ручную публикацию, а среза уже нет (сменили адрес сайта): карточка называет срез."""
    cid = make_client(db)
    aid = imp(db, cid).article_id
    approve(db, cid, aid)
    manual(db, cid, aid)
    db.commit()
    code = lambda: next(s["code"] for s in client_progress.build(db, db.get(Client, cid))["steps"]  # noqa: E731
                        if s["key"] == "published")
    assert code() == "manual_pending"
    monkeypatch.setattr(client_progress.site_baseline, "publish_gate", lambda *_: "baseline_missing")
    assert code() == "baseline_missing"


def test_client_sees_numbers_wait_only_when_it_is_the_reason(db):
    """Кабинет и админка называют одну причину: статья стоит из-за чисел сайта (решение 1313), а не «в ближайшее
    время». Пауза, остановка и площадка важнее, статья с датой впереди не «ждет чисел»."""
    cid = make_client(db, baseline=False)
    aid = imp(db, cid).article_id
    approve(db, cid, aid)
    blog = ClientBlog(client_id=cid, host="blog.kuhni.ru", verify_token="a" * 32, enabled=True, verified_at=T0)
    db.add(blog)
    db.commit()
    client, art = db.get(Client, cid), db.get(Article, aid)

    def waits():
        db.flush()
        return (client_progress.held_by_numbers(pub(db, aid), art.publish_after, T0)
                and client_progress.numbers_wait(db, client, T0))

    assert waits()
    assert echo_results._planned(db, cid, T0.date())["queue"][0]["waits_numbers"] is True
    assert articles_routes._wait_numbers_ids(db, client, [(art, pub(db, aid))], set()) == {aid}
    client.publishing_paused_at = T0
    assert not waits()
    client.publishing_paused_at = None
    art.publish_after = T0 + timedelta(days=3)
    assert not waits()
    art.publish_after = None
    blog.enabled = False
    assert not waits()
    blog.enabled = True
    seal_baseline(db, cid)
    assert not waits()
    assert echo_results._planned(db, cid, T0.date())["queue"][0]["waits_numbers"] is False


def cabinet(db, client):
    """Признак ожидания по статьям в трех ответах кабинета: список, карточка, очередь «Обзора» (по заголовку)."""
    db.commit()
    db.expire_all()
    cur = SimpleNamespace(client=client)
    rows = {a["id"]: a["waits_numbers"] for a in articles_routes.list_articles(cur, db)}
    cards = {i: articles_routes._card(db, cur, db.get(Article, uuid.UUID(i)))["waits_numbers"] for i in rows}
    assert cards == rows
    home = {q["title"]: q["waits_numbers"] for q in echo_results._planned(db, client.id, now().date())["queue"]}
    return {db.get(Article, uuid.UUID(i)).slug: w for i, w in rows.items()}, home


def test_numbers_wait_marks_only_due_automatic_rows(db, monkeypatch):
    """Список, карточка и «Обзор» согласны: ждут чисел наступившие строки публикатора, а ручная, снятая, будущая и
    несогласованная статьи нет. При остановке обслуживания не ждет никто."""
    cid = make_client(db, baseline=False)
    db.add(ClientBlog(client_id=cid, host="blog.kuhni.ru", verify_token="a" * 32, enabled=True, verified_at=T0))
    ids = {}
    for slug in ("due", "due-too", "hand", "gone", "future", "review"):
        ids[slug] = imp(db, cid, slug=slug).article_id
        db.get(Article, ids[slug]).title = slug
        if slug != "review":
            approve(db, cid, ids[slug])
    pub(db, ids["hand"]).mode = "manual"
    db.get(Article, ids["gone"]).withdrawn_at = T0
    db.get(Article, ids["future"]).publish_after = now() + timedelta(days=3)
    client = db.get(Client, cid)
    listed, home = cabinet(db, client)
    assert {s for s, w in listed.items() if w} == {"due", "due-too"} and len(listed) == 6
    assert home == {"due": True, "due-too": True, "hand": False, "future": False}
    monkeypatch.setattr(client_progress.service_hold, "service_hold", lambda *a, **k: "stopped")
    listed, home = cabinet(db, client)
    assert not any(listed.values()) and not any(home.values())


def test_article_accepted_without_client_is_in_home_queue(db, monkeypatch):
    """Статья, которая выйдет без решения клиента, до захвата остается in_review: «Обзор» показывает ее в очереди, а
    не «Пока не запланирована» (решения 1277 и 1313). Без автоматического принятия ее в очереди нет."""
    cid = make_client(db, baseline=False)
    db.add(ClientBlog(client_id=cid, host="blog.kuhni.ru", verify_token="a" * 32, enabled=True, verified_at=T0))
    db.get(Article, imp(db, cid, slug="auto").article_id).title = "auto"
    client = db.get(Client, cid)
    assert cabinet(db, client) == ({"auto": False}, {})
    activate(db, monkeypatch, cid)
    assert cabinet(db, client) == ({"auto": True}, {"auto": True})


def test_home_queue_goes_in_publisher_order_and_counts_hidden_rows(db):
    """«Обзор» ставит статьи так же, как их берет публикатор: статья с датой идет после согласованной раньше этой даты,
    а при равных сроках решает порядок загрузки, а не заголовок. Строки сверх предела показа остаются в queue_total."""
    cid = make_client(db)
    start = now() - timedelta(hours=1)
    slugs = ["dated", "z-first", "y-second", "x-third", "w-fourth", "v-fifth"]
    for n, slug in enumerate(slugs):
        article = db.get(Article, imp(db, cid, slug=slug).article_id)
        approve(db, cid, article.id)
        article.title, article.approved_at, article.created_at = slug, start, start + timedelta(minutes=n)
    db.scalar(select(Article).where(Article.slug == "dated")).publish_after = now() + timedelta(days=2)
    db.flush()
    planned = echo_results._planned(db, cid, now().date())
    assert [q["title"] for q in planned["queue"]] == slugs[1:]
    assert len(planned["queue"]) == echo_results.QUEUE_LIMIT and planned["queue_total"] == len(slugs)


def test_cabinet_names_one_reason_and_publisher_agrees(db, monkeypatch):
    """Запрет новых статей: список, карточка и «Обзор» называют одну причину, и публикатор статью правда не берет.
    Без запрета причины нет. Ручной и начатой строке причина не подписывается."""
    cid = make_client(db)
    db.add(ClientBlog(client_id=cid, host="blog.kuhni.ru", verify_token="a" * 32, enabled=True, verified_at=T0))
    aid = imp(db, cid).article_id
    approve(db, cid, aid)
    watch = PageWatch(client_id=cid, enabled=True, auto_state="held")
    db.add(watch)
    client, publisher_state = db.get(Client, cid), {"now": "on"}
    monkeypatch.setattr(publish_connection, "publisher_state", lambda _db: publisher_state["now"])
    monkeypatch.setattr(publish_connection, "_blog_problem", lambda *a: None)

    def told():
        db.commit()
        cur = SimpleNamespace(client=client)
        listed = {a["stopped"] for a in articles_routes.list_articles(cur, db)}
        card = articles_routes._card(db, cur, db.get(Article, aid))["stopped"]
        home = {q["stopped"] for q in echo_results._planned(db, cid, now().date())["queue"]}
        assert listed == home == {card}
        return card

    assert told() == "index"
    assert articles_routes.get_auto_accept(SimpleNamespace(client=client), db)["stopped"] == "index"
    detail = {"why": "share", "checking": False, "needs_google": True, "starts_itself": False,
              "next_check": None, "then_merge": False}
    cur = SimpleNamespace(client=client)
    assert articles_routes.get_auto_accept(cur, db)["stopped_index"] == detail
    assert articles_routes._card(db, cur, db.get(Article, aid))["stopped_index"] == detail
    assert taken(db) == 0
    db.get(PageWatch, cid).enabled = False  # проверка страниц выключена, а запрет держит (docs/PAGE-WATCH.md, раздел 3)
    assert told() == "index" and taken(db) == 0
    client = db.get(Client, cid)
    client.publishing_paused_at = T0
    assert told() == "paused"
    assert "stopped_index" not in articles_routes.get_auto_accept(SimpleNamespace(client=client), db)
    client.publishing_paused_at = None
    db.get(PageWatch, cid).auto_state = None
    assert told() is None
    client = db.get(Client, cid)
    client.site_off_at = T0
    assert told() == "held" and taken(db) == 0
    client = db.get(Client, cid)
    client.site_off_at, client.status = None, "suspended"
    assert told() == "held" and taken(db) == 0
    client = db.get(Client, cid)
    client.status = "active"
    request = DeletionRequest(client_id=cid, client_ref=str(cid), status="new")
    db.add(request)
    assert told() == "held" and taken(db) == 0
    db.delete(db.get(DeletionRequest, request.id))
    client = db.get(Client, cid)
    assert told() is None
    publisher_state["now"] = "off"
    assert told() == "publisher"
    pub(db, aid).mode = "manual"
    assert told() is None


@pytest.mark.parametrize("state, wait, merge, expected", [
    ("team_pending", None, None, "setup"), ("team_pending", "article", None, "place"),
    ("action_required", None, None, "place"),
    ("connected", None, "manual", "merge"), ("connected", None, "auto", None)])
def test_release_stop_from_connection(db, monkeypatch, state, wait, merge, expected):
    cid = make_client(db)
    monkeypatch.setattr(publish_connection, "status", lambda *a: {
        "state": state, "reason": None, "format_wait": wait, "publisher": "on", "merge": merge})
    assert release_stop.reason(db, db.get(Client, cid), T0) == expected


def test_manual_section_has_no_stop(db, monkeypatch):
    """Статьи в раздел сайта ставит сам клиент: «ждет выпуска» было бы ложью."""
    cid = make_client(db)
    monkeypatch.setattr(publish_connection, "status", lambda *a: {
        "state": "manual", "reason": "manual_section", "format_wait": None, "publisher": "off", "merge": None})
    assert release_stop.reason(db, db.get(Client, cid), T0) is None


@pytest.mark.parametrize("fields, why", [
    ({"auto_state": "held"}, "share"), ({"recent_state": "held"}, "recent"),
    ({"auto_state": "held", "recent_state": "held", "hold_new": True}, "both"),
    ({"hold_new": True}, "no_data"),
    ({"hold_new": True, "gate_state": "closed", "gate_reason": "low", "gate_at": T0}, "low"),
    ({"hold_new": True, "gate_state": "closed", "gate_reason": "unchecked", "gate_at": T0}, "unchecked"),
    ({"hold_new": True, "gate_state": "closed", "gate_reason": "low", "gate_at": T0 - timedelta(days=4)}, "stale"),
    ({"hold_new": True, "gate_state": "open", "gate_at": T0 - timedelta(days=4)}, "stale"),
    ({"gate_state": "open", "gate_at": T0}, "stale"), (None, "stale")])  # запрет сняли между двумя чтениями
def test_index_detail_names_the_rule(db, fields, why):
    cid = make_client(db)
    if fields is not None:
        db.add(PageWatch(client_id=cid, **fields))
    db.commit()
    got = release_stop.index_detail(db, db.get(Client, cid), T0)
    assert got == {"why": why, "checking": False, "needs_google": fields is not None,
                   "starts_itself": False, "next_check": None, "then_merge": False}


@pytest.mark.parametrize("ago, enabled, closed, day", [
    (timedelta(hours=5), True, None, 1),  # проход был сегодня в 07:00 по Москве: следующий завтра
    (timedelta(hours=9), True, None, 0),  # ручной проход ночью, в 03:00: ближайший сегодня утром
    (timedelta(hours=20), True, None, 0),  # вчера вечером: ближайший сегодня
    (timedelta(days=2), True, None, None),  # проход пропущен: дня не обещаем
    (None, True, None, None),
    (timedelta(hours=5), False, None, None), (timedelta(hours=5), True, "action_required", None)])
def test_index_detail_next_check(db, monkeypatch, ago, enabled, closed, day):
    make_client(db, slug="other", site="https://other.example")
    cid = make_client(db)
    db.add(PageWatch(client_id=cid, enabled=enabled, auto_state="held", run_at=T0 - ago if ago else None))
    db.commit()
    asked = []
    monkeypatch.setattr(release_stop.sh, "gsc_closed", lambda site, conn: asked.append(site) or closed)
    monkeypatch.setattr(publish_connection, "status", lambda *a: {"merge": "manual"})
    got = release_stop.index_detail(db, db.get(Client, cid), T0)
    assert all(site is not None and site.client_id == cid for site in asked)
    assert got["checking"] is (enabled and closed is None) and got["then_merge"] is True
    assert got["needs_google"] is (closed is not None)
    assert got["next_check"] == (None if day is None else (T0.date() + timedelta(days=day)).isoformat())
