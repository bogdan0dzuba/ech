"""Остановка выпуска, когда Google не берет последние статьи (echo_api.page_watch_recent, Issue #1827)."""
from datetime import timedelta

import pytest
from sqlalchemy import select, text, update
from test_google_metrics import genv, ggw  # noqa: F401  (фикстуры)
from test_page_watch import NOINDEX, NOT_TAKEN, NOVEL, SITE, UNKNOWN, Api, H, cid, go, row, save, site_of  # noqa: F401
from test_publisher import new_article, pub
from test_search_problems import Box, clone, known, removed_by_us, scan

from echo_api import connections as conns
from echo_api import page_watch_gate as gate
from echo_api import page_watch_recent as recent
from echo_api import search_problems as sp
from echo_api.config import get_settings
from echo_api.models import Article, AuditLog, Client, PageWatch, PageWatchPage, now

TEN = ["/st-%d/" % n for n in range(10)]


def article(db, client_id, path, days=20, site=SITE):
    """Статья, вышедшая на сайт days дней назад."""
    aid = new_article(db, client_id, slug=path.strip("/"))
    p = pub(db, aid)
    p.status, p.url, p.published_at = "published", site + path, now() - timedelta(days=days)
    db.commit()
    return aid


@pytest.fixture
def young(cid, db):  # noqa: F811
    """Молодой сайт: десять статей отстоялись, запрета владельца нет."""
    db.execute(update(PageWatch).where(PageWatch.client_id == cid).values(hold_new=False))
    db.commit()
    for n, path in enumerate(TEN):
        article(db, cid, path, 14 + n)
    return cid


def check(db, client_id, ggw, bad, answer=UNKNOWN, extra=(), good=30, **more):  # noqa: F811
    """Проход, где у Google нет первых bad статей. good прочих страниц в индексе держат долю выше порога."""
    db.execute(text("UPDATE page_watch_page SET inspected_at = inspected_at - interval '1 day'"))
    db.commit()
    answers = {path: answer for path in TEN[:bad]} | more.get("answers", {})
    go(client_id, ggw, Api(answers), site_of("/", *("/p%d/" % n for n in range(good)), *TEN, *extra))
    return row(db, client_id)


def test_release_stops_on_six_of_ten_and_resumes_by_itself(young, db, ggw, web):  # noqa: F811
    r = check(db, young, ggw, 5)
    assert (r.recent_state, gate.blocked(db, young, now())) == (None, False)  # половина это еще не больше половины
    r = check(db, young, ggw, 6, NOT_TAKEN)
    assert (r.recent_state, r.auto_state, r.gate_state, r.released_at) == ("held", None, "open", None)
    assert gate.blocked(db, young, now())
    assert db.scalar(select(Client.id).where(gate.blocking(Client.id, now()))) == young
    view = web.get("/api/site/page-watch").json()["gate"]
    assert (view["hold_new"], view["auto"], view["by"], view["stuck"], view["blocked"]) == (
        True, "held", ["recent"], 6, True)
    assert db.scalars(select(AuditLog.detail).where(AuditLog.action == "page_watch.auto_hold")).all() == [
        {"rule": "recent"}]
    assert check(db, young, ggw, 5).recent_state == "held"  # запас: одна статья у границы выпуск не дергает
    r = check(db, young, ggw, 4)
    assert r.recent_state is None and r.released_at and not gate.blocked(db, young, now())


@pytest.mark.parametrize("answer", [NOINDEX, NOVEL, None])
def test_site_errors_and_unknown_answers_do_not_stop(young, db, ggw, answer):  # noqa: F811
    from echo_api.google_api import ApiError
    r = check(db, young, ggw, 6, answer or ApiError("bad_response", 400))
    assert (r.recent_state, recent.look(db, young, now()).stuck) == (None, 0)


def test_unknown_does_not_resume(young, db, ggw):  # noqa: F811
    """Поставленный запрет не открывают ни устаревшие данные, ни непонятные ответы, ни ошибки сайта."""
    check(db, young, ggw, 6)
    for days, seen in ((6, (10, 6, 4)), (8, (10, 0, 0))):  # срок неделя, числом: вместе с долей страниц
        db.execute(update(PageWatchPage).values(inspected_at=now() - timedelta(days=days)))
        db.commit()
        assert recent.look(db, young, now()) == seen
    assert check(db, young, ggw, 6, NOVEL).recent_state == "held"
    assert check(db, young, ggw, 6, NOINDEX).recent_state == "held"
    assert recent.look(db, young, now()) == (10, 0, 4) and gate.blocked(db, young, now())


def test_window_is_ten_newest_ripe_articles_of_this_site(young, db, ggw):  # noqa: F811
    look = lambda: recent.look(db, young, now())  # noqa: E731
    check(db, young, ggw, 6, extra=("/old/", "/new/"), answers={"/new/": UNKNOWN})
    assert look() == (10, 6, 4)
    article(db, young, "/old/", 90)  # старая взятая статья новых не прикрывает
    article(db, young, "/new/", 13)  # не отстоялась
    article(db, young, "/chuzhoy/", 15, "https://blog.drugoy.ru")  # прежний адрес или другой сайт
    article(db, young, "/dva/", 15, "https://www.example.ru")
    db.execute(text("UPDATE publication SET url = 'https://www.example.ru/st-0' WHERE url LIKE '%/dva/'"))
    db.commit()  # та же страница, записанная иначе: в окне один раз
    assert look() == (10, 6, 4)
    article(db, young, "/net-v-karte/", 14)
    assert look() == (10, 6, 3)  # самая старая из десяти, взятая, вышла из окна


def test_removed_articles_leave_the_window(young, db, ggw):  # noqa: F811
    """Слабые статьи убрали: выпуск возобновляется, хотя полного окна уже нет."""
    check(db, young, ggw, 6)
    removed_by_us(db, young, "/st-0/")
    removed_by_us(db, young, "/st-2/", merged=False)  # запрос не слит: статья на сайте
    removed_by_us(db, clone(db, "sosed"), "/st-3/")  # убрал другой клиент
    assert recent.look(db, young, now()) == (9, 5, 4) and check(db, young, ggw, 6).recent_state == "held"
    db.execute(update(Article).where(Article.id == db.scalar(select(Article.id).where(
        Article.slug == "st-1"))).values(withdrawn_at=now()))
    db.commit()
    assert recent.look(db, young, now()) == (8, 4, 4) and check(db, young, ggw, 6).recent_state is None


def test_nine_articles_are_not_enough(young, db, ggw):  # noqa: F811
    db.execute(update(Article).where(Article.slug == "st-9").values(withdrawn_at=now()))
    db.commit()
    assert check(db, young, ggw, 9).recent_state is None and not gate.blocked(db, young, now())


def test_owner_resumes_and_no_rule_stops_until_it_let_go(young, db, ggw, web):  # noqa: F811
    check(db, young, ggw, 6)
    view = save(web, False)
    assert (view["hold_new"], view["auto"], view["by"], view["stuck"]) == (False, "released", [], None)
    assert row(db, young).released_at and not gate.blocked(db, young, now())
    r = check(db, young, ggw, 8)
    assert (r.recent_state, r.auto_state) == ("released", None) and not gate.blocked(db, young, now())
    assert web.get("/api/site/page-watch").json()["gate"]["auto"] == "released"
    assert check(db, young, ggw, 4).recent_state is None
    assert check(db, young, ggw, 6).recent_state == "held"


def test_owner_lifting_one_rule_is_not_overruled_by_the_other(young, db, ggw, web):  # noqa: F811
    """Снят запрет по доле: правило последних статей не вернет его на следующий день, и наоборот."""
    many = ["/m%d/" % n for n in range(gate.AUTO_MIN_STUCK)]
    r = check(db, young, ggw, 5, extra=many, good=0, answers={p: UNKNOWN for p in many})
    assert (r.auto_state, r.recent_state) == ("held", None)
    assert web.get("/api/site/page-watch").json()["gate"]["by"] == ["share"]
    save(web, False)
    r = check(db, young, ggw, 9, extra=many, good=0, answers={p: UNKNOWN for p in many})
    assert (r.auto_state, r.recent_state) == ("released", "released") and not gate.blocked(db, young, now())

    db.execute(update(PageWatch).values(auto_state=None, recent_state=None))
    db.commit()
    assert check(db, young, ggw, 6, good=0).recent_state == "held"
    save(web, False)
    r = check(db, young, ggw, 6, extra=many, good=0, answers={p: UNKNOWN for p in many})
    assert r.gate_reason == "low" and not gate.blocked(db, young, now())


def test_word_given_before_ten_articles_ripened_still_counts(young, db, ggw):  # noqa: F811
    """Запрет по доле снят до появления этого правила или до десятой статьи: оно ждет, пока доля не дойдет до порога."""
    many = ["/m%d/" % n for n in range(gate.AUTO_MIN_STUCK)]
    db.execute(update(PageWatch).values(auto_state="released"))
    db.commit()
    r = check(db, young, ggw, 6, extra=many, good=0, answers={p: UNKNOWN for p in many})
    assert (r.auto_state, r.recent_state) == ("released", "released") and not gate.blocked(db, young, now())
    assert db.scalar(select(AuditLog.id).where(AuditLog.action == "page_watch.auto_hold")) is None
    check(db, young, ggw, 0, extra=many, good=0)
    assert check(db, young, ggw, 6, extra=many, good=0).recent_state == "held"


def test_window_is_asked_first(young, db, ggw, monkeypatch):  # noqa: F811
    from echo_api import page_watch as pw
    monkeypatch.setattr(pw, "DAILY_LIMIT", 10)
    api = Api()
    go(young, ggw, api, site_of("/", *("/a%d/" % n for n in range(30)), *TEN))
    assert sorted(api.asked) == sorted(SITE + p for p in TEN)


def test_both_rules_must_let_go(young, db, ggw):  # noqa: F811
    many = ["/m%d/" % n for n in range(gate.AUTO_MIN_STUCK)]
    r = check(db, young, ggw, 6, extra=many, good=0, answers={p: UNKNOWN for p in many})
    assert (r.auto_state, r.recent_state) == ("held", "held")
    r = check(db, young, ggw, 6, extra=many, good=0)  # доля дошла до порога, последние статьи Google все еще не берет
    assert (r.auto_state, r.recent_state, r.released_at) == (None, "held", None) and gate.blocked(db, young, now())
    r = check(db, young, ggw, 0, extra=many, good=0)
    assert r.released_at and not gate.blocked(db, young, now())


def test_own_ban_lifted_with_known_failure_is_the_owners_word(young, db, ggw, web):  # noqa: F811
    """Свой запрет: плохое окно владелец уже видел, поэтому «возобновить» относится и к нему, а хорошее нет."""
    check(db, young, ggw, 6)
    for bad, state in ((True, "released"), (False, None)):
        if not bad:
            check(db, young, ggw, 0)
        db.execute(update(PageWatch).values(hold_new=True, gate_state="closed", gate_reason="unchecked",
                                            auto_state=None, recent_state=None))
        db.commit()
        save(web, False)
        assert (row(db, young).recent_state, row(db, young).auto_state) == (state, None)


def test_stop_survives_switch_off_and_goes_with_the_site(young, db, ggw, web):  # noqa: F811
    check(db, young, ggw, 6)
    assert save(web, False, enabled=False)["by"] == ["recent"] and gate.blocked(db, young, now())
    assert save(web, False)["by"] == ["recent"]
    r = web.put("/api/site", headers={"Origin": get_settings().app_origin},
                json={"url": "https://drugoy.ru", "engine": "wordpress"})
    assert r.status_code == 200, r.text
    assert row(db, young).recent_state is None and not gate.blocked(db, young, now())


def test_owner_resumes_even_when_states_are_erased(young, db, ggw, web):  # noqa: F811
    check(db, young, ggw, 6)
    conns.revoke(db, young, provider=conns.GOOGLE)
    r = web.put("/api/site/page-watch/settings", headers=H, json={"hold_new": False})
    assert (r.json()["gate"]["blocked"], r.json()["gate"]["by"]) == (False, [])
    assert row(db, young).recent_state == "released" and not gate.blocked(db, young, now())


def test_server_summary_says_the_system_stopped(young, db, ggw):  # noqa: F811
    from echo_api import numbers_summary
    check(db, young, ggw, 6)
    db.execute(update(Client).where(Client.id == young).values(internal=True))
    db.commit()
    assert numbers_summary._auto(db, db.get(Client, young))["new"] == "auto"


def test_neighbour_articles_and_pages_do_not_count(young, db, ggw):  # noqa: F811
    other = clone(db, "sosed")
    db.add(PageWatch(client_id=other, enabled=True))
    for path in TEN:
        db.add(PageWatchPage(client_id=other, url=SITE + path, bucket="not_crawled", inspected_at=now()))
    db.commit()
    assert recent.look(db, other, now()) == (0, 0, 0)  # своих статей нет
    assert recent.look(db, young, now()) == (10, 0, 0)  # страницы соседа с теми же адресами не наши
    check(db, young, ggw, 0)
    assert recent.look(db, young, now()) == (10, 0, 10)
    db.execute(update(PageWatch).where(PageWatch.client_id == other).values(recent_state="held"))
    db.commit()
    assert not gate.blocked(db, young, now()) and gate.blocked(db, other, now())
    sp._mark(db, young, [], True, now())
    assert row(db, other).recent_alerted_at is None  # отметка о сообщении чужую остановку не гасит


# ---------- сообщение команде ----------

def scan_text():
    box = Box(ok=False)
    scan(box)
    return box.sent[0]


def test_team_is_told_once_per_stop(young, db, ggw):  # noqa: F811
    db.execute(update(Client).where(Client.id == young).values(internal=True))
    db.commit()
    check(db, young, ggw, 6)
    assert scan(Box(), chat=False)["no_chat"] == 1 and scan(Box(ok=False))["send_failed"] == 1
    box = Box()
    assert scan(box)["sent"] == 1 and scan(box)["sent"] == 0
    plain, rich = str(box.sent[0]), box.sent[0].rich
    first = "Новые статьи остановлены: Google не взял больше половины из 10 последних"
    assert "- %s, страниц 6. Улучшить" % first in plain and "<h4>example.ru</h4>" in rich
    assert rich.index(first) < rich.index("Google еще не прочитал")  # остановка первой строкой, причины ниже
    assert "%s/admin/clients/%s/search" % (get_settings().app_origin, young) in plain
    assert known(db, young)["google", "not_crawled"].alerted_at

    check(db, young, ggw, 0)
    check(db, young, ggw, 6)
    check(db, young, ggw, 5)  # не ушло вчера, а сегодня Google взял одну: половина, числа не называем
    assert "из 10 последних. Улучшить" in str(scan_text())
    check(db, young, ggw, 0)
    check(db, young, ggw, 7)
    assert scan(box)["sent"] == 1 and "страниц 7" in str(box.sent[-1])  # остановился снова: снова сообщение


def test_client_stop_does_not_name_google(young, db, ggw):  # noqa: F811
    check(db, young, ggw, 6)
    box = Box()
    assert scan(box)["sent"] == 1
    for said in (str(box.sent[0]), box.sent[0].rich):
        assert "Новые статьи остановлены" in said and "Google" not in said and "6" not in said.replace(str(young), "")


def test_lifted_before_the_message_is_not_reported(young, db, ggw, web):  # noqa: F811
    check(db, young, ggw, 6)
    db.execute(text("DELETE FROM search_problem"))
    db.commit()
    save(web, False)
    assert scan(Box())["sent"] == 0


def test_stop_is_reported_without_a_number_when_states_are_erased(young, db, ggw):  # noqa: F811
    db.execute(update(Client).where(Client.id == young).values(internal=True))
    db.commit()
    check(db, young, ggw, 6)
    conns.revoke(db, young, provider=conns.GOOGLE)
    box = Box()
    assert scan(box)["sent"] == 1 and "из 10 последних. Улучшить" in str(box.sent[0])
    assert row(db, young).recent_state == "held"
