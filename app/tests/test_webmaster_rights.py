"""Права на сайт Вебмастера в ответах кабинета (Issue #454): /api/me и /api/site/health говорят то же, что видел
последний сбор и последняя проверка. Строка «подключено» при отказе Яндекса читать сайт была ложью (Лида, 403)."""
from datetime import timedelta

import pytest
from helpers import ORIGIN, sign_in
from sqlalchemy import select

from echo_api import site_health as sh
from echo_api.models import Client, Connection, Site, now

HOST = "https:example.ru:443"
SUBJECT = "https:example.ru:443"


@pytest.fixture
def cid(web, db):
    sign_in(web)
    return db.scalar(select(Connection.client_id))


def make_site(db, cid, **over):
    values = {"client_id": cid, "url": "https://example.ru", "engine": "wordpress", "webmaster_host_id": HOST,
              "wm_state": "VERIFIED", "wm_checked_at": now() - timedelta(days=1)}
    values.update(over)
    db.add(Site(**values))
    db.commit()


def refuse(db, cid, code, sources=("indexing", "search", "diagnostics"), subject=SUBJECT, at=None):
    for source in sources:
        assert sh.record_error(db, cid, source, subject, code, started_at=at)
    db.commit()


def rights(web):
    return web.get("/api/me").json()["site"]["webmaster_rights"]


def health(web):
    body = web.get("/api/site/health").json()
    return next(s for s in body["sources"] if s["key"] == "webmaster")


def test_no_refusal_and_verified_is_ok(web, db, cid):
    make_site(db, cid)
    assert rights(web) == "ok"
    assert health(web)["status"] in ("ok", "stale")


@pytest.mark.parametrize("code,expected", [("forbidden", "needs_confirm"), ("not_found", "host_missing")])
def test_collector_refusal_beats_an_older_verified(web, db, cid, code, expected):
    """Права подтверждены давно, а последний сбор отказ получил: «подключено» не утверждаем."""
    make_site(db, cid)
    refuse(db, cid, code)
    assert rights(web) == expected


def test_unavailable_means_rights_check_only_when_rights_were_not_verified(web, db, cid):
    """У сайта с подтвержденными правами проверки в сборе не было: временный сбой чтения чисел права не меняет, ни в
    «Подключениях», ни на «Здоровье сайта». Если права не подтверждены, «Яндекс не ответил» это отказ их проверки."""
    make_site(db, cid)
    refuse(db, cid, "yandex_unavailable")
    assert rights(web) == "ok"
    assert health(web)["status"] in ("ok", "stale")
    db.execute(Site.__table__.update().values(wm_state=None, wm_checked_at=None))
    db.commit()
    assert rights(web) == "unavailable"
    assert (health(web)["status"], health(web)["reason"]) == ("error", "yandex_error")


def test_refusal_of_one_client_is_not_seen_by_another_with_the_same_webmaster_site(web, db, cid):
    """Два клиента с одним сайтом Вебмастера (тот же subject): отказ у первого второму не виден."""
    make_site(db, cid)
    refuse(db, cid, "forbidden")
    assert rights(web) == "needs_confirm"
    other_client = Client(name="Второй", slug="second")
    db.add(other_client)
    db.flush()
    db.add(Site(client_id=other_client.id, url="https://example.ru", engine="wordpress", webmaster_host_id=HOST,
                wm_state="VERIFIED", wm_checked_at=now() - timedelta(days=1)))
    db.commit()
    other_site = db.scalar(select(Site).where(Site.client_id == other_client.id))
    assert sh.webmaster_rights(db, other_site) == "ok"
    assert sh.webmaster_rights(db, db.scalar(select(Site).where(Site.client_id == cid))) == "needs_confirm"


def test_refusal_in_any_one_of_the_three_sources_counts(web, db, cid):
    make_site(db, cid)
    refuse(db, cid, "forbidden", sources=("diagnostics",))
    assert rights(web) == "needs_confirm"


def test_forbidden_is_shown_before_not_found_before_unavailable(web, db, cid):
    make_site(db, cid)
    refuse(db, cid, "yandex_unavailable", sources=("indexing",))
    refuse(db, cid, "not_found", sources=("search",))
    assert rights(web) == "host_missing"
    refuse(db, cid, "forbidden", sources=("diagnostics",))
    assert rights(web) == "needs_confirm"


def test_check_in_cabinet_after_the_refusal_clears_it(web, db, cid):
    """Клиент нажал «Проверить права» позже отказа: новее запись о проверке."""
    make_site(db, cid, wm_checked_at=now() - timedelta(days=2))
    refuse(db, cid, "forbidden")
    assert rights(web) == "needs_confirm"
    db.execute(Site.__table__.update().values(wm_checked_at=now() + timedelta(seconds=1)))
    db.commit()
    assert rights(web) == "ok"


def test_refusal_after_the_check_wins_again(web, db, cid):
    make_site(db, cid, wm_checked_at=now() - timedelta(hours=3))
    refuse(db, cid, "forbidden", at=now() - timedelta(hours=1))
    assert rights(web) == "needs_confirm"


def test_refusal_about_another_host_is_ignored(web, db, cid):
    make_site(db, cid)
    refuse(db, cid, "forbidden", subject="https:old.ru:443")
    assert rights(web) == "ok"


def test_ok_rows_and_other_errors_are_not_a_refusal(web, db, cid):
    make_site(db, cid)
    refuse(db, cid, "rate_limited")
    refuse(db, cid, "bad_response", sources=("search",))
    assert rights(web) == "ok"


@pytest.mark.parametrize("wm_state,expected", [("NONE", "needs_confirm"), ("VERIFICATION_FAILED", "needs_confirm"),
                                               ("IN_PROGRESS", "checking"), ("INTERNAL_ERROR", "unavailable"),
                                               ("VERIFIED", "ok"), (None, None)])
def test_state_from_the_cabinet_check_without_any_collection(web, db, cid, wm_state, expected):
    """Состояние из кнопки проверки: «еще не подтвержден» и «не удалось» тоже не «подключено»; пусто = нет данных."""
    make_site(db, cid, wm_state=wm_state, wm_checked_at=None if wm_state is None else now())
    assert rights(web) == expected


def test_no_host_foreign_host_and_no_site_give_no_data(web, db, cid):
    assert web.get("/api/me").json()["site"] is None
    make_site(db, cid, webmaster_host_id=None)
    assert rights(web) is None
    db.execute(Site.__table__.update().values(webmaster_host_id="https:other.ru:443"))
    db.commit()
    refuse(db, cid, "forbidden", subject="https:other.ru:443")
    assert rights(web) is None  # чужой сайт Вебмастера за сайт клиента не выдаем


def test_health_page_says_action_required_instead_of_ok(web, db, cid):
    make_site(db, cid)
    refuse(db, cid, "forbidden")
    s = health(web)
    assert (s["status"], s["reason"]) == ("action_required", "verification_needed")
    db.execute(Site.__table__.update().values(wm_checked_at=now() - timedelta(days=1)))
    refuse(db, cid, "not_found")
    s = health(web)
    assert (s["status"], s["reason"]) == ("action_required", "host_not_found")
    db.execute(Site.__table__.update().values(wm_state=None, wm_checked_at=None))
    db.commit()
    refuse(db, cid, "yandex_unavailable")
    # права не подтверждены, остался только «yandex_unavailable» (остальные коды перезаписаны): отказ проверки прав
    s = health(web)
    assert (s["status"], s["reason"]) == ("error", "yandex_error")


def test_support_view_and_site_save_carry_the_same_field(web, db, cid):
    make_site(db, cid)
    refuse(db, cid, "forbidden")
    r = web.put("/api/site", headers={"Origin": ORIGIN}, json={
        "url": "https://example.ru", "engine": "wordpress", "metrika_counter_id": None, "webmaster_host_id": HOST})
    assert r.status_code == 200, r.text
    assert r.json()["webmaster_rights"] == "needs_confirm"


def test_health_keeps_the_specific_reason_of_the_cabinet_check(web, db, cid):
    """Кнопка вернула «не удалось» (причина проверки точнее общего отказа), а «сайта нет в Вебмастере» точнее любой."""
    make_site(db, cid, wm_state="VERIFICATION_FAILED", wm_checked_at=now() - timedelta(days=1))
    refuse(db, cid, "forbidden")
    assert (health(web)["status"], health(web)["reason"]) == ("action_required", "verification_failed")
    refuse(db, cid, "not_found")
    assert (health(web)["status"], health(web)["reason"]) == ("action_required", "host_not_found")
