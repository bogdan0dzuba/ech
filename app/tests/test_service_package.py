"""Тарифы и пакет услуги (Issue #601, B14.5, решение 145 предв.): счет по месяцам с переносом, остаток после срока,
назначение и замена пакета, права разделов, изоляция клиентов, ответ кабинета без цен. Сеть не вызывается."""
import uuid
from datetime import UTC, date, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from helpers import ORIGIN, sign_in
from notify_support import make_article, make_client
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError
from test_admin_ai_keys import staff_user
from test_strategy_api import client_of, sign_boss

from echo_api import service_package as sp
from echo_api.main import app
from echo_api.models import (
    Client,
    PlatformAuditLog,
    Publication,
    ServicePackage,
    ServicePlan,
)

pytestmark = pytest.mark.usefixtures("dated_tariffs")

H = {"Origin": ORIGIN}
MSK = sp.MSK


def at(day: date, hour: int = 12) -> datetime:
    return datetime(day.year, day.month, day.day, hour, tzinfo=MSK).astimezone(UTC)


def plan_of(db, apm=3, term=3, title="Старт"):
    plan = ServicePlan(title=title, articles_per_month=apm, term_months=term)
    db.add(plan)
    db.commit()
    return plan


def make_pkg(db, client, started=date(2026, 10, 1), apm=3, term=3, opening=0):
    pkg = ServicePackage(client_id=client.id, plan_title="Старт", articles_per_month=apm, term_months=term,
                         started_on=started, opening_balance=opening)
    db.add(pkg)
    db.commit()
    return pkg


def publish(db, client, day: date, status="published", withdrawn=False, created=None, target=None, needs_human=False):
    """Статья, вышедшая (или в другом состоянии) на дату `day`."""
    art = make_article(db, client, title="Статья %s" % uuid.uuid4().hex[:6], status="approved", approved=True)
    art.created_at = created or at(day - timedelta(days=2))
    art.approved_at = at(day - timedelta(days=1))
    if withdrawn:
        art.withdrawn_at = at(day)
    pub = Publication(client_id=client.id, article_id=art.id, channel="site", status=status,
                      idempotency_key="k-%s" % uuid.uuid4().hex, url="https://shop.ru/a", target=target,
                      needs_human=needs_human, published_at=at(day) if status == "published" else None)
    db.add(pub)
    db.commit()
    return art


def months(view):
    return {m["n"]: m for m in view["months"]}


def test_add_months_clamps_day_and_is_not_chained():
    assert sp.add_months(date(2026, 1, 31), 1) == date(2026, 2, 28)
    assert sp.add_months(date(2026, 1, 31), 2) == date(2026, 3, 31)
    assert sp.add_months(date(2028, 1, 31), 1) == date(2028, 2, 29)
    assert sp.add_months(date(2026, 12, 15), 1) == date(2027, 1, 15)
    assert sp.month_window(date(2026, 1, 31), 2) == (date(2026, 2, 28), date(2026, 3, 31))


def test_months_carry_and_shortfall(db):
    client, _ = make_client(db)
    pkg = make_pkg(db, client)  # 3 статьи в месяц, 3 месяца с 1 октября
    for d in (date(2026, 10, 3), date(2026, 10, 9), date(2026, 10, 30)):
        publish(db, client, d)
    publish(db, client, date(2026, 11, 20))
    for d in (date(2026, 12, 2), date(2026, 12, 5)):
        publish(db, client, d)
    v = sp.view(db, pkg, date(2026, 12, 16))
    m = months(v)
    assert (m[1]["published"], m[1]["shortfall"], m[1]["state"]) == (3, 0, "past")
    assert (m[2]["published"], m[2]["shortfall"], m[2]["carried_in"], m[2]["carried_out"]) == (1, 2, 0, 2)
    # третий месяц идет: перенос в следующий еще не итог
    assert (m[3]["state"], m[3]["published"], m[3]["carried_in"], m[3]["due"], m[3]["shortfall"]) == (
        "current", 2, 2, 5, 3)
    assert m[3]["carried_out"] is None
    assert v["totals"] == {"paid": 9, "opening_balance": 0, "obligation": 9, "published": 6, "published_in_term": 6,
                           "remaining": 3}
    assert v["after_term"] is None and v["ends_on"] == "2026-12-31"


def test_surplus_covers_later_months(db):
    client, _ = make_client(db)
    pkg = make_pkg(db, client)
    for i in range(5):
        publish(db, client, date(2026, 10, 2 + i))
    publish(db, client, date(2026, 11, 5))
    m = months(sp.view(db, pkg, date(2026, 11, 30)))
    assert (m[1]["published"], m[1]["shortfall"]) == (5, 0)
    assert (m[2]["published"], m[2]["shortfall"]) == (1, 0)  # лишние две из октября закрыли ноябрь
    assert m[3]["state"] == "future" and m[3]["published"] is None and m[3]["shortfall"] is None


def test_remainder_after_term_is_released_without_extra_payment(db):
    client, _ = make_client(db)
    pkg = make_pkg(db, client)
    for d in (date(2026, 10, 5), date(2026, 11, 5), date(2026, 12, 5), date(2026, 12, 6)):
        publish(db, client, d)
    publish(db, client, date(2027, 1, 12))  # после срока
    v = sp.view(db, pkg, date(2027, 1, 20))
    assert v["after_term"] == {"from": "2027-01-01", "remaining_at_end": 5, "published_after": 1, "remaining": 4}
    assert v["totals"]["paid"] == 9 and v["totals"]["published_in_term"] == 4
    # пока срок идет, блока «после срока» нет, а не нули
    assert sp.view(db, pkg, date(2026, 12, 20))["after_term"] is None


def test_only_site_published_not_withdrawn_counts(db):
    client, _ = make_client(db)
    other, _ = make_client(db, "Другой", "petr")
    pkg = make_pkg(db, client)
    publish(db, client, date(2026, 10, 5))
    publish(db, client, date(2026, 10, 6), status="awaiting")  # ждет слияния на сайте: не вышла
    publish(db, client, date(2026, 10, 7), status="failed")
    publish(db, client, date(2026, 10, 8), withdrawn=True)  # снята: ее нет на сайте
    publish(db, other, date(2026, 10, 9))  # чужая
    v = sp.view(db, pkg, date(2026, 11, 20))
    assert months(v)[1]["published"] == 1
    assert v["pipeline"] == {"waiting_client": 0, "revision": 0, "awaiting_site_merge": 1, "publish_problem": 1,
                             "queued": 0}
    assert v["reasons"] == ["waiting_site_merge", "publication_problem"]


def test_tilda_awaiting_row_is_queue_not_merge(db):
    """Запись Тильды ждет открытия страницы, а не слияния PR (решение 813): это очередь, слияние не называется."""
    client, _ = make_client(db)
    pkg = make_pkg(db, client)
    art = publish(db, client, date(2026, 10, 6), status="awaiting")
    row = db.scalar(select(Publication).where(Publication.article_id == art.id))
    row.target = "tilda:5001"
    db.commit()
    v = sp.view(db, pkg, date(2026, 11, 20))
    assert v["pipeline"]["awaiting_site_merge"] == 0 and v["pipeline"]["queued"] == 1
    assert "waiting_site_merge" not in v["reasons"]
    row.target = "github:o/r"  # контроль: у репозитория то же состояние называется слиянием
    db.commit()
    assert sp.view(db, pkg, date(2026, 11, 20))["pipeline"]["awaiting_site_merge"] == 1


def test_tilda_server_pending_is_not_a_missing_access(db, monkeypatch):
    """Тильда подключена, учетку на сервере настраиваем мы: причина своя, «доступ к сайту не подключен» не пишем."""
    from echo_api.models import Site
    client, _ = make_client(db)
    pkg = make_pkg(db, client)
    art = make_article(db, client, title="Статья", status="approved", approved=True)
    art.created_at = at(date(2026, 10, 5))
    site = db.scalar(select(Site).where(Site.client_id == client.id))
    if site is None:
        site = Site(client_id=client.id, url="https://shop.ru")
        db.add(site)
    site.engine, site.blog_place, site.blog_url = "tilda", "path", "https://shop.ru/blog/"
    site.tilda_project_id, site.tilda_feed_url = "5001", "https://tilda.cc/projects/feeds/?projectid=5001"
    db.commit()
    monkeypatch.delenv("ECHO_TILDA_SERVER", raising=False)
    assert sp.view(db, pkg, date(2026, 11, 5))["reasons"] == ["approved_in_queue", "tilda_setup_pending"]
    monkeypatch.setenv("ECHO_TILDA_SERVER", "on")
    assert sp.view(db, pkg, date(2026, 11, 5))["reasons"] == ["approved_in_queue"]


def test_blog_awaiting_is_queue_not_site_merge(db):
    """Issue #620: строка блога на поддомене в awaiting (передана в блог, страницы еще нет) не «ждет слияния на сайте»:
    это очередь; без страницы 48 часов (needs_human) это проблема публикации."""
    client, _ = make_client(db)
    pkg = make_pkg(db, client)
    publish(db, client, date(2026, 10, 6), status="awaiting", target="blog:blog.shop.ru")
    publish(db, client, date(2026, 10, 7), status="awaiting", target="blog:blog.shop.ru", needs_human=True)
    v = sp.view(db, pkg, date(2026, 11, 20))
    assert months(v)[1]["published"] == 0
    assert v["pipeline"] == {"waiting_client": 0, "revision": 0, "awaiting_site_merge": 0, "publish_problem": 1,
                             "queued": 1}


def test_reasons_come_only_from_facts(db):
    client, _ = make_client(db)
    pkg = make_pkg(db, client)
    late = date(2026, 11, 5)  # октябрь прошел с недовыполнением
    assert sp.view(db, pkg, late)["reasons"] == ["no_articles_prepared"]  # статей нет вовсе
    art = make_article(db, client, status="in_review")
    art.created_at = at(date(2026, 9, 10))  # подготовлена до начала пакета: все равно причина
    db.commit()
    assert sp.view(db, pkg, late)["reasons"] == ["waiting_client_approval"]
    publish(db, client, date(2026, 10, 12), status="awaiting")
    assert set(sp.view(db, pkg, late)["reasons"]) == {"waiting_client_approval", "waiting_site_merge"}


def test_no_reasons_without_shortfall(db):
    client, _ = make_client(db)
    pkg = make_pkg(db, client)
    assert sp.view(db, pkg, date(2026, 10, 2))["reasons"] == []  # первый день: недовыполнения еще нет
    for d in (date(2026, 10, 3), date(2026, 10, 9), date(2026, 10, 12)):
        publish(db, client, d)
    art = make_article(db, client, status="in_review")
    art.created_at = at(date(2026, 10, 14))
    db.commit()
    assert sp.view(db, pkg, date(2026, 10, 20))["reasons"] == []  # идет по графику, согласование не причина


def test_pause_and_missing_target_are_named(db):
    client, _ = make_client(db)
    pkg = make_pkg(db, client)
    art = make_article(db, client, status="approved", approved=True)
    art.created_at = at(date(2026, 10, 5))
    db.commit()
    reasons = sp.view(db, pkg, date(2026, 11, 5))["reasons"]
    assert reasons == ["approved_in_queue", "no_publish_target"]  # доступа к сайту и блога нет
    client.publishing_paused_at = at(date(2026, 10, 20))
    db.commit()
    assert "publishing_paused" in sp.view(db, pkg, date(2026, 11, 5))["reasons"]


def test_future_months_have_no_carry_or_due(db):
    client, _ = make_client(db)
    pkg = make_pkg(db, client, started=date(2026, 12, 1))
    m = months(sp.view(db, pkg, date(2026, 12, 16)))
    assert (m[1]["state"], m[1]["carried_in"], m[1]["due"]) == ("current", 0, 3)
    for n in (2, 3):
        assert m[n]["state"] == "future"
        assert (m[n]["carried_in"], m[n]["due"], m[n]["published"], m[n]["shortfall"]) == (None, None, None, None)
        assert m[n]["paid"] == 3


def test_due_counts_surplus_of_past_months(db):
    client, _ = make_client(db)
    pkg = make_pkg(db, client)
    for i in range(5):
        publish(db, client, date(2026, 10, 2 + i))
    m = months(sp.view(db, pkg, date(2026, 11, 20)))
    assert (m[2]["carried_in"], m[2]["due"]) == (0, 1)  # пять вышло в октябре: к концу ноября нужна еще одна


def test_package_not_started_has_no_numbers(db):
    client, _ = make_client(db)
    pkg = make_pkg(db, client, started=date(2027, 2, 1))
    v = sp.view(db, pkg, date(2026, 12, 16))
    assert v["totals"]["published"] is None and v["totals"]["remaining"] is None
    assert all(m["state"] == "future" and m["published"] is None for m in v["months"])
    assert v["reasons"] == [] and v["pipeline"] is None


def test_assign_replaces_open_package_and_carries_remainder(db):
    client, _ = make_client(db)
    old_plan = plan_of(db, 3, 3, "Старый")
    new_plan = plan_of(db, 5, 2, "Новый")
    first, carried = sp.assign(db, client.id, None, old_plan.id, date(2026, 10, 1), at=date(2026, 12, 16))
    assert carried == 0
    for d in (date(2026, 10, 5), date(2026, 11, 5)):
        publish(db, client, d)
    second, carried = sp.assign(db, client.id, None, new_plan.id, date(2026, 12, 16), at=date(2026, 12, 16))
    assert carried == 7  # 9 оплаченных минус 2 вышедших
    db.refresh(first)
    assert first.closed_reason == "replaced" and first.closed_at is not None
    assert second.opening_balance == 7 and second.plan_title == "Новый"
    assert sp.open_package(db, client.id).id == second.id
    third, carried = sp.assign(db, client.id, None, old_plan.id, date(2026, 12, 16), carry_over=False,
                               at=date(2026, 12, 16))
    assert carried == 0 and third.opening_balance == 0


def test_replace_does_not_count_an_article_twice(db):
    client, _ = make_client(db)
    plan = plan_of(db, 3, 3)
    sp.assign(db, client.id, None, plan.id, date(2026, 10, 1), at=date(2026, 12, 16))
    publish(db, client, date(2026, 12, 2))
    publish(db, client, date(2026, 12, 5))
    days = sp.admin_view(db, client.id)["totals"]["published_days"]
    assert days == ["2026-12-02", "2026-12-05"]  # окно замены считает перенос по ним
    assert "published_days" not in sp.client_view(db, client.id)["totals"]  # клиенту дни не нужны
    # новый пакет с 1 декабря: обе декабрьские статьи считает он, остаток старого берет только вышедшее до 1 декабря
    new, carried = sp.assign(db, client.id, None, plan.id, date(2026, 12, 1), at=date(2026, 12, 16))
    assert carried == 9
    v = sp.view(db, new, date(2026, 12, 16))
    assert v["totals"]["obligation"] == 18 and v["totals"]["published"] == 2 and v["totals"]["remaining"] == 16
    # замена в день замены: статья, вышедшая сегодня, принадлежит новому пакету
    publish(db, client, date(2026, 12, 16))
    again, carried = sp.assign(db, client.id, None, plan.id, date(2026, 12, 16), at=date(2026, 12, 16))
    assert carried == 16  # до 16 декабря вышло две статьи из 18
    v = sp.view(db, again, date(2026, 12, 16))
    assert (v["totals"]["obligation"], v["totals"]["published"], v["totals"]["remaining"]) == (25, 1, 24)


def test_published_days_keep_both_articles_of_one_day(db):
    client, _ = make_client(db)
    sp.assign(db, client.id, None, plan_of(db, 3, 3).id, date(2026, 10, 1), at=date(2026, 12, 16))
    for d in (date(2026, 12, 2), date(2026, 12, 5), date(2026, 12, 2)):
        publish(db, client, d)
    assert sp.admin_view(db, client.id)["totals"]["published_days"] == ["2026-12-02", "2026-12-02", "2026-12-05"]


def test_replace_with_future_start_and_too_large_carry_are_refused(db):
    client, _ = make_client(db)
    big = plan_of(db, 60, 36, "Большой")
    sp.assign(db, client.id, None, big.id, date(2026, 12, 1), at=date(2026, 12, 16))
    with pytest.raises(sp.PackageError) as exc:
        sp.assign(db, client.id, None, big.id, date(2026, 12, 20), at=date(2026, 12, 16))
    assert exc.value.code == "bad_start_replace"
    sp.assign(db, client.id, None, big.id, date(2026, 12, 16), at=date(2026, 12, 16))  # перенос 2160: ровно предел
    with pytest.raises(sp.PackageError) as exc:
        sp.assign(db, client.id, None, big.id, date(2026, 12, 16), at=date(2026, 12, 16))  # 4320: молча не режется
    assert exc.value.code == "carry_too_large"
    pkg, carried = sp.assign(db, client.id, None, big.id, date(2026, 12, 16), carry_over=False, at=date(2026, 12, 16))
    assert (carried, pkg.opening_balance) == (0, 0)


def test_one_open_package_per_client_in_database(db):
    client, _ = make_client(db)
    make_pkg(db, client)
    db.add(ServicePackage(client_id=client.id, plan_title="Второй", articles_per_month=1, term_months=1,
                          started_on=date(2026, 11, 1)))
    with pytest.raises(IntegrityError):
        db.commit()
    db.rollback()


def test_plan_edit_does_not_rewrite_assigned_package(db):
    client, _ = make_client(db)
    plan = plan_of(db, 3, 3, "Старт")
    pkg, _ = sp.assign(db, client.id, None, plan.id, date(2026, 12, 1), at=date(2026, 12, 16))
    with pytest.raises(sp.PackageError, match="bad_articles"):
        sp.update_plan(db, plan.id, articles_per_month=32)  # предел и при правке
    sp.update_plan(db, plan.id, articles_per_month=30, term_months=12, title="Другое")
    db.commit()
    db.refresh(pkg)
    assert (pkg.plan_title, pkg.articles_per_month, pkg.term_months) == ("Старт", 3, 3)
    assert sp.month_cap(db, client.id) == (3, "package")


def test_assign_validation(db):
    client, _ = make_client(db)
    other, _ = make_client(db, "Другой", "petr")
    plan = plan_of(db)
    off = plan_of(db, title="Выключен")
    sp.update_plan(db, off.id, active=False)
    cases = [
        (dict(plan_id=uuid.uuid4()), "plan_not_found"),
        (dict(plan_id=off.id), "plan_inactive"),
        (dict(plan_id=plan.id, started_on=date(2020, 1, 1)), "bad_start"),
        (dict(plan_id=plan.id, started_on=date(2030, 1, 1)), "bad_start"),
        (dict(plan_id=plan.id, started_on="2026-12-01"), "bad_start"),
    ]
    for kw, code in cases:
        kw.setdefault("started_on", date(2026, 12, 1))
        with pytest.raises(sp.PackageError) as exc:
            sp.assign(db, client.id, None, at=date(2026, 12, 16), **kw)
        assert exc.value.code == code, kw
    with pytest.raises(sp.PackageError) as exc:
        sp.assign(db, uuid.uuid4(), None, plan.id, date(2026, 12, 1), at=date(2026, 12, 16))
    assert exc.value.code == "not_found"
    assert sp.open_package(db, other.id) is None


def test_plan_validation(db):
    for title, apm, term, code in [("", 3, 3, "bad_title"), ("x" * 81, 3, 3, "bad_title"),
                                   ("a\x00b", 3, 3, "bad_title"), (5, 3, 3, "bad_title"),
                                   ("T", 0, 3, "bad_articles"), ("T", 32, 3, "bad_articles"),
                                   ("T", True, 3, "bad_articles"), ("T", 3.5, 3, "bad_articles"),
                                   ("T", 3, 0, "bad_term"), ("T", 3, 37, "bad_term")]:
        with pytest.raises(sp.PackageError) as exc:
            sp.create_plan(db, None, title, apm, term)
        assert exc.value.code == code, (title, apm, term)
    sp.create_plan(db, None, "  Старт   плюс ", 30, 3)
    with pytest.raises(sp.PackageError) as exc:
        sp.create_plan(db, None, "Старт плюс", 1, 1)
    assert (exc.value.code, exc.value.status) == ("title_taken", 409)


def test_month_cap_sources(db):
    client, _ = make_client(db)
    assert sp.month_cap(db, client.id) == (None, "none")
    client.strategy_month_articles = 4  # прежнее ручное число (З3, миграция 0077): больше не читается
    db.commit()
    assert sp.month_cap(db, client.id) == (None, "none")
    make_pkg(db, client, apm=7)
    assert sp.month_cap(db, client.id) == (7, "package")


def test_history_marks_package_month_and_after_term(db):
    client, _ = make_client(db)
    make_pkg(db, client)
    publish(db, client, date(2026, 10, 5))
    publish(db, client, date(2026, 12, 20))
    publish(db, client, date(2027, 1, 8))
    publish(db, client, date(2026, 9, 1))  # до пакета
    publish(db, client, date(2026, 11, 1), withdrawn=True)
    h = sp.history(db, client.id)
    assert h["total"] == 4
    got = [(i["published_at"][:10], i["month"], i["after_term"], i["package"]) for i in h["items"]]
    assert got == [("2027-01-08", None, True, "Старт"), ("2026-12-20", 3, False, "Старт"),
                   ("2026-10-05", 1, False, "Старт"), ("2026-09-01", None, False, None)]
    assert len(sp.history(db, client.id, limit=2, offset=3)["items"]) == 1


# ---- API -------------------------------------------------------------------------------------------------------


def boss_of(gw, monkeypatch):
    return sign_boss(gw, monkeypatch)


def test_admin_flow_and_client_view(web, db, gw, monkeypatch):
    sign_in(web)
    cid = client_of(db)
    b = boss_of(gw, monkeypatch)
    assert web.get("/api/package").json()["package"] is None  # тариф не назначен: null, не ноль
    assert web.get("/api/admin/tariffs").status_code in (401, 403)
    r = b.post("/api/admin/tariffs", json={"title": "Пилот", "articles_per_month": 30, "term_months": 3}, headers=H)
    assert r.status_code == 201, r.text
    pid = r.json()["plan"]["id"]
    assert b.post("/api/admin/tariffs", json={"title": "Пилот", "articles_per_month": 1, "term_months": 1},
                  headers=H).json() == {"error": "title_taken"}
    assert b.post("/api/admin/tariffs", json={"title": "X", "articles_per_month": "3", "term_months": 1},
                  headers=H).status_code == 422
    start = (sp.today() - timedelta(days=40)).isoformat()
    # клиент назначать не может
    assert web.put("/api/admin/clients/%s/package" % cid, json={"plan_id": pid, "started_on": start},
                   headers=H).status_code in (401, 403)
    r = b.put("/api/admin/clients/%s/package" % cid, json={"plan_id": pid, "started_on": start}, headers=H)
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["package"]["title"] == "Пилот" and body["package"]["articles_per_month"] == 30
    assert body["totals"]["paid"] == 90 and len(body["months"]) == 3 and body["plans"][0]["id"] == pid
    mine = web.get("/api/package").json()
    assert mine["totals"]["paid"] == 90 and mine["months"][0]["paid"] == 30
    assert "plans" not in mine and "previous" not in mine  # справочник и прежние назначения только админу
    assert "plan_id" not in mine["package"]
    assert body["package"]["plan_id"] == pid
    flat = str(mine).lower()
    assert "price" not in flat and "цен" not in flat and "руб" not in flat
    # правка тарифа пакет не меняет
    assert b.patch("/api/admin/tariffs/%s" % pid, json={"articles_per_month": 5}, headers=H).status_code == 200
    assert web.get("/api/package").json()["package"]["articles_per_month"] == 30
    r = b.post("/api/admin/clients/%s/package/end" % cid, headers=H)
    assert r.status_code == 200 and r.json()["package"] is None and r.json()["previous"][0]["closed_reason"] == "ended"
    assert b.post("/api/admin/clients/%s/package/end" % cid, headers=H).status_code == 404
    log = db.scalars(select(PlatformAuditLog.action).where(PlatformAuditLog.action.like("tariff.%")
                                                          | PlatformAuditLog.action.like("package.%"))).all()
    assert sorted(log) == ["package.assign", "package.end", "tariff.create", "tariff.update"]
    detail = " ".join(str(x) for x in db.scalars(select(PlatformAuditLog.detail)).all())
    assert "Пилот" not in detail


def test_assign_bad_input_through_api(web, db, gw, monkeypatch):
    sign_in(web)
    cid = client_of(db)
    b = boss_of(gw, monkeypatch)
    pid = str(plan_of(db).id)
    url = "/api/admin/clients/%s/package" % cid
    for body, status, code in [({"plan_id": pid, "started_on": "01.12.2026"}, 422, "bad_start"),
                               ({"plan_id": pid, "started_on": "2026-12-1"}, 422, "bad_start"),
                               ({"plan_id": "x", "started_on": sp.today().isoformat()}, 404, "plan_not_found"),
                               ({"plan_id": pid, "started_on": sp.today().isoformat(), "extra": 1}, 422, None)]:
        r = b.put(url, json=body, headers=H)
        assert r.status_code == status, (body, r.text)
        if code:
            assert r.json() == {"error": code}
    assert b.put("/api/admin/clients/%s/package" % uuid.uuid4(), json={"plan_id": pid,
                                                                       "started_on": sp.today().isoformat()},
                 headers=H).status_code == 404
    assert db.scalar(select(ServicePackage.id)) is None


def test_finance_section_closed_for_plain_admin(web, db, gw, monkeypatch):
    sign_in(web)
    cid = client_of(db)
    closed = staff_user(gw, db, "4004", "anna", sections=("clients",))
    for method, path in [("get", "/api/admin/tariffs"), ("post", "/api/admin/tariffs"),
                         ("patch", "/api/admin/tariffs/%s" % uuid.uuid4()),
                         ("get", "/api/admin/clients/%s/package" % cid), ("put", "/api/admin/clients/%s/package" % cid),
                         ("post", "/api/admin/clients/%s/package/end" % cid)]:
        r = getattr(closed, method)(path, headers=H, **({"json": {}} if method in ("post", "put", "patch") else {}))
        assert (r.status_code, r.json()) == (403, {"error": "section_closed"}), path
    granted = staff_user(gw, db, "5005", "oleg", sections=("finance",))
    assert granted.get("/api/admin/tariffs").status_code == 200


def test_manager_without_finance_creates_and_assigns_tariff(web, db, gw):
    """Issue #1671: сотрудник создает тариф, назначает, продлевает, приостанавливает и снимает его без раздела
    «finance». Деньги (оплаты, операции, прибыль) ему закрыты, создать тариф и назначить это два разных права."""
    sign_in(web)
    base = "/api/admin/clients/%s" % client_of(db)
    maker = staff_user(gw, db, "4004", "anna", sections=("tariffs",))
    r = maker.post("/api/admin/tariffs", headers=H, json={
        "title": "Новый", "articles_per_month": 4, "term_months": 2, "price_minor": 1_500_000})
    assert r.status_code == 201, r.text
    body = {"plan_id": r.json()["plan"]["id"], "started_on": sp.today().isoformat()}
    r = maker.put(base + "/package", json=body, headers=H)
    assert (r.status_code, r.json()) == (403, {"error": "section_closed"})
    helper = staff_user(gw, db, "5005", "oleg", sections=("service_packages",))
    r = helper.post("/api/admin/tariffs", json={"title": "Еще", "articles_per_month": 1, "term_months": 1}, headers=H)
    assert (r.status_code, r.json()) == (403, {"error": "section_closed"})
    r = helper.put(base + "/package", json=body, headers=H)
    assert r.status_code == 201 and r.json()["package"]["price_minor"] == 1_500_000, r.text
    assert helper.post(base + "/package/extend", json={"months": 1}, headers=H).status_code == 200
    for action in ("suspend", "resume"):
        assert helper.post(base + "/service/" + action, json={"reason": "пауза"}, headers=H).status_code == 200
    assert [e["action"] for e in helper.get(base + "/package/history").json()["events"]] == [
        "resume", "suspend", "extend", "assign"]
    assert helper.post(base + "/package/end", headers=H).status_code == 200
    r = helper.post(base + "/internal", json={"internal": True}, headers=H)
    assert (r.status_code, r.json()) == (403, {"error": "super_admin_only"})
    for c in (maker, helper):
        for path in ("", "/clients", "/transactions", "/profitability", "/reconciliation"):
            r = c.get("/api/admin/finance" + path)
            assert (r.status_code, r.json()) == (403, {"error": "section_closed"}), path


def test_clients_see_only_their_own_package(web, db, gw, monkeypatch):
    sign_in(web)
    cid = client_of(db)
    other, _ = make_client(db, "Чужой", "petr")
    make_pkg(db, other, apm=9, term=2)
    assert web.get("/api/package").json()["package"] is None
    make_pkg(db, db.get(Client, cid), apm=4, term=2)
    got = web.get("/api/package").json()
    assert got["package"]["articles_per_month"] == 4 and got["totals"]["paid"] == 8
    publish(db, other, sp.today())
    assert web.get("/api/package/history").json() == {"items": [], "total": 0}
    anon = TestClient(app, follow_redirects=False)
    assert anon.get("/api/package").status_code == 401 and anon.get("/api/package/history").status_code == 401
    assert web.get("/api/package/history?limit=0").status_code == 422


def test_strategy_month_cap_comes_from_package(web, db, gw, monkeypatch):
    from test_strategy_api import admin_import, setup_site, t, topics_body

    sign_in(web)
    cid = setup_site(web, db)
    b = boss_of(gw, monkeypatch)
    assert admin_import(b, cid, topics_body(db, cid, t("кухонный уголок"), t("шкаф купе"))).status_code == 201
    b.put("/api/admin/clients/%s/strategy-month" % cid, json={"month_articles": 5, "reason": "по договору"}, headers=H)
    v = b.get("/api/admin/clients/%s/strategy-topics" % cid).json()
    assert (v["month_articles"], v["month_articles_source"]) == (5, "override")
    b.put("/api/admin/clients/%s/strategy-month" % cid, json={"month_articles": None}, headers=H)
    pid = str(plan_of(db, 12, 3).id)
    r = b.put("/api/admin/clients/%s/package" % cid, json={"plan_id": pid, "started_on": sp.today().isoformat()},
              headers=H)
    assert r.status_code == 201
    v = b.get("/api/admin/clients/%s/strategy-topics" % cid).json()
    assert (v["month_articles"], v["month_articles_source"]) == (12, "package")
    s = web.post("/api/strategy", headers=H)
    assert s.status_code == 201, s.text
    inputs = {i["name"]: i for i in s.json()["strategy"]["inputs"]}
    assert inputs["month_articles"]["value"] == 12


def test_package_tables_money_only_price(db):
    """Решение 945 добавило цену тарифа в месяц (сумму владелец задает в кабинете, не в репозитории); других денежных
    колонок у тарифа и пакета нет: оплаты остаются в finance.client_payment."""
    cols = db.execute(text("SELECT column_name FROM information_schema.columns "
                           "WHERE table_name IN ('service_package', 'service_plan')"))
    money = {r[0] for r in cols if any(w in r[0] for w in ("price", "amount", "rub", "cost"))}
    assert money == {"price_minor"}


def test_support_mode_reads_package_without_internal_ids(web, db, gw, monkeypatch):
    from echo_api import yandex_oauth as y

    monkeypatch.setenv("ECHO_SUPERADMIN_YANDEX_LOGIN", "ivan")
    sign_in(web)
    gw.info = y.YandexUser("4004", "petr", "Петр")
    petr = TestClient(app, follow_redirects=False)
    sign_in(petr, "code-3")
    cid = petr.get("/api/me").json()["client"]["id"]
    make_pkg(db, db.get(Client, uuid.UUID(cid)), apm=4, term=2, started=sp.today() - timedelta(days=3))
    assert web.post("/api/support/start", json={"client_id": cid, "reason": "Проверка тарифа"},
                    headers=H).status_code == 200
    r = web.get("/api/package")
    assert r.status_code == 200 and r.json()["package"]["articles_per_month"] == 4
    assert "id" not in r.json()["package"] and "plan_id" not in r.json()["package"]
    assert web.get("/api/package/history").json() == {"items": [], "total": 0}  # префикс разрешен целиком, это чтение


def test_bad_input_variants(web, db, gw, monkeypatch):
    sign_in(web)
    cid = client_of(db)
    b = boss_of(gw, monkeypatch)
    pid = str(plan_of(db).id)
    url = "/api/admin/clients/%s/package" % cid
    for raw in ("2026-W51-3", "٢٠٢٦-١٢-٠١", "2026-12-01T00", "2026-1-01"):
        r = b.put(url, json={"plan_id": pid, "started_on": raw}, headers=H)
        assert (r.status_code, r.json()) == (422, {"error": "bad_start"}), raw
    for title in ("a‮b", "a​b", "a⁦b", "a\x9bb"):
        r = b.post("/api/admin/tariffs", json={"title": title, "articles_per_month": 1, "term_months": 1}, headers=H)
        assert (r.status_code, r.json()) == (422, {"error": "bad_title"}), repr(title)
    assert b.patch("/api/admin/tariffs/%s" % pid, json={}, headers=H).json() == {"error": "nothing_to_change"}
    assert db.scalar(select(PlatformAuditLog.id).where(PlatformAuditLog.action == "tariff.update")) is None


def test_duplicate_title_is_refused_with_409_code(db):
    plan_of(db, title="Гонка")
    with pytest.raises(sp.PackageError) as exc:
        sp.create_plan(db, None, "Гонка", 1, 1)  # гонку ловит уникальный индекс
    assert exc.value.code == "title_taken"
    other = plan_of(db, title="Другой")
    with pytest.raises(sp.PackageError) as exc:
        sp.update_plan(db, other.id, title="Гонка")
    assert exc.value.code == "title_taken"


def test_other_channel_publication_is_not_counted(db):
    from notify_support import make_published

    client, _ = make_client(db)
    pkg = make_pkg(db, client)
    make_published(db, client, "В Telegram", at(date(2026, 10, 5)), channel="tg")
    publish(db, client, date(2026, 10, 6))
    assert months(sp.view(db, pkg, date(2026, 10, 20)))[1]["published"] == 1


def test_replace_backdated_before_old_start_is_refused(db):
    client, _ = make_client(db)
    plan = plan_of(db, 3, 3)
    sp.assign(db, client.id, None, plan.id, date(2026, 10, 1), at=date(2026, 12, 16))
    publish(db, client, date(2026, 10, 20))
    with pytest.raises(sp.PackageError) as exc:
        sp.assign(db, client.id, None, plan.id, date(2026, 9, 15), at=date(2026, 12, 16))
    assert exc.value.code == "bad_start_replace"
    # ровно дата начала прежнего пакета допустима: статья октября считается новым, остаток старого полный
    new, carried = sp.assign(db, client.id, None, plan.id, date(2026, 10, 1), at=date(2026, 12, 16))
    assert carried == 9
    assert sp.view(db, new, date(2026, 12, 16))["totals"]["remaining"] == 17


def test_chain_of_replacements_never_counts_an_article_twice(db):
    client, _ = make_client(db)
    plan = plan_of(db, 3, 3)
    sp.assign(db, client.id, None, plan.id, date(2026, 10, 1), at=date(2026, 12, 16))
    publish(db, client, date(2026, 10, 20))
    sp.assign(db, client.id, None, plan.id, date(2026, 11, 1), at=date(2026, 12, 16))
    last, _ = sp.assign(db, client.id, None, plan.id, date(2026, 11, 5), at=date(2026, 12, 16))
    # обязательство 3 пакетов подряд минус единственная статья: 9 + 9 - 1 = 17 перешло к последнему, плюс его 9, минус 0
    assert sp.view(db, last, date(2026, 12, 16))["totals"]["remaining"] == 26


def test_paused_by_client_and_revision_have_own_reasons(db):
    client, _ = make_client(db)
    pkg = make_pkg(db, client)
    art = make_article(db, client, status="revision_requested")
    art.created_at = at(date(2026, 10, 5))
    client.publishing_paused_at = at(date(2026, 10, 20))
    client.publishing_paused_role = "client"
    db.commit()
    assert sp.view(db, pkg, date(2026, 11, 5))["reasons"] == ["revision_requested", "publishing_paused_client"]
    client.publishing_paused_role = "admin"
    db.commit()
    assert sp.view(db, pkg, date(2026, 11, 5))["reasons"] == ["revision_requested", "publishing_paused"]


def test_history_keeps_after_term_article_of_closed_package(db):
    client, _ = make_client(db)
    plan = plan_of(db, 3, 3)
    sp.assign(db, client.id, None, plan.id, date(2026, 6, 1), at=date(2026, 12, 16))
    publish(db, client, date(2026, 10, 5))  # после срока (июнь-август)
    sp.assign(db, client.id, None, plan.id, date(2026, 12, 16), at=date(2026, 12, 16))
    item = sp.history(db, client.id)["items"][0]
    assert (item["package"], item["month"], item["after_term"]) == ("Старт", None, True)


def test_month_cap_ignores_package_that_has_not_started(db):
    client, _ = make_client(db)
    make_pkg(db, client, started=sp.today() + timedelta(days=30), apm=30)
    assert sp.month_cap(db, client.id) == (None, "none")  # тариф есть, но не начался: потолка нет
    client.strategy_month_override = 7
    client.strategy_month_override_reason = "до начала пакета"
    client.strategy_month_override_at = sp.now()
    db.commit()
    assert sp.month_cap(db, client.id) == (7, "override")


def test_package_that_has_not_started_can_be_replaced_by_any_valid_date(db):
    client, _ = make_client(db)
    plan = plan_of(db, 10, 12)
    first, _ = sp.assign(db, client.id, None, plan.id, date(2027, 1, 1), at=date(2026, 12, 16))
    other = plan_of(db, 3, 3, "Другой")
    new, carried = sp.assign(db, client.id, None, other.id, date(2026, 12, 16), at=date(2026, 12, 16))
    assert carried == 120  # не начавшийся пакет статей не засчитал: переносится все его обязательство
    with pytest.raises(sp.PackageError) as e:  # пакет уже начался: будущая дата замены запрещена
        sp.assign(db, client.id, None, other.id, date(2027, 1, 10), carry_over=False, at=date(2026, 12, 16))
    assert e.value.code == "bad_start_replace"
    new2, carried2 = sp.assign(db, client.id, None, other.id, date(2026, 12, 16), carry_over=False,
                               at=date(2026, 12, 16))
    assert (new2.opening_balance, carried2) == (0, 0)
    db.refresh(new)
    assert new.closed_reason == "replaced"


def test_history_pages_are_stable_with_equal_publication_time(db):
    client, _ = make_client(db)
    for _ in range(5):
        publish(db, client, date(2026, 11, 3))
    seen = []
    for offset in range(5):
        seen += [i["title"] for i in sp.history(db, client.id, limit=1, offset=offset)["items"]]
    assert len(set(seen)) == 5


def test_no_articles_reason_stays_next_to_pause(db):
    client, _ = make_client(db)
    pkg = make_pkg(db, client)
    client.publishing_paused_at = at(date(2026, 10, 20))
    client.publishing_paused_role = "client"
    db.commit()
    assert sp.view(db, pkg, date(2026, 11, 5))["reasons"] == ["no_articles_prepared", "publishing_paused_client"]


def test_admin_strategy_view_shows_override_next_to_tariff(web, db, gw, monkeypatch):
    from test_strategy_api import admin_import, setup_site, t, topics_body

    sign_in(web)
    cid = setup_site(web, db)
    b = boss_of(gw, monkeypatch)
    assert admin_import(b, cid, topics_body(db, cid, t("кухонный уголок"))).status_code == 201
    b.put("/api/admin/clients/%s/strategy-month" % cid, json={"month_articles": 5, "reason": "по договору"}, headers=H)
    pid = str(plan_of(db, 12, 3).id)
    assert b.put("/api/admin/clients/%s/package" % cid, json={"plan_id": pid, "started_on": sp.today().isoformat()},
                 headers=H).status_code == 201
    v = b.get("/api/admin/clients/%s/strategy-topics" % cid).json()
    assert (v["month_articles"], v["month_articles_source"]) == (5, "override")  # исключение сильнее тарифа
    assert v["month_override"]["articles"] == 5 and v["month_override"]["reason"] == "по договору"
    assert v["month_tariff"]["articles_per_month"] == 12 and v["month_tariff"]["started"] is True
