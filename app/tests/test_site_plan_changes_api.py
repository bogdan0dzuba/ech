"""Сравнение прогонов плана в кабинете (Issue #970): запуск пишет срез и итог сравнения, GET отдает итог без среза."""
from helpers import sign_in
from sqlalchemy import select
from test_site_plan import good_site, html
from test_site_plan_api import FakeTools, expire, run, save_site, tools  # noqa: F401 - фикстура tools

from echo_api import audit_crawl as ac
from echo_api import site_plan_service as svc
from echo_api.main import app
from echo_api.models import SitePlan

BROKEN = {"https://shop.ru/a": (200, html(title="", links=["/"], canonical="https://shop.ru/a"))}


class CappedTools(FakeTools):
    """Обход, остановленный по пределу страниц: неполный прогон."""

    def crawl(self, result):
        self.crawl_calls += 1
        return ac.crawl(result, fetch=self.site, sleep=lambda s: None, detail=True, max_pages=1)


def use(tool):
    app.dependency_overrides[svc.get_tools] = lambda: tool


def stored(db):
    db.expire_all()
    return db.scalar(select(SitePlan.result))


def test_second_full_run_reports_what_was_fixed_and_the_baseline_stays_internal(web, db, gw, tools):  # noqa: F811
    sign_in(web)
    save_site(web)
    use(FakeTools(site=good_site(**BROKEN)))
    assert run(web).status_code == 202
    first = web.get("/api/site/plan").json()["plan"]
    assert "baseline" not in first and first["changes"]["status"] == "no_data" and "первый" in first["changes"]["reason"]
    assert any(i["id"] == "title_missing" for i in first["items"])
    assert stored(db)["baseline"]["items"]["title_missing"]["addrs"] == ["/a"]  # внутри базы срез есть
    expire(db)
    use(FakeTools(site=good_site()))
    assert run(web).status_code == 202
    second = web.get("/api/site/plan").json()["plan"]
    ch = second["changes"]
    assert ch["status"] == "ok" and ch["counts"]["fixed"] >= 1 and ch["counts"]["new"] == 0
    assert {"id": "title_missing", "title": "У страниц нет заголовка (title)", "address": "/a"} in ch["fixed"]
    assert "baseline" not in second


def test_partial_run_between_two_full_runs_keeps_the_baseline(web, db, gw, tools):  # noqa: F811
    sign_in(web)
    save_site(web)
    use(FakeTools(site=good_site(**BROKEN)))
    run(web)
    expire(db)
    use(CappedTools(site=good_site()))
    run(web)
    partial = web.get("/api/site/plan").json()["plan"]
    assert partial["crawl"]["partial"] is True and partial["changes"]["status"] == "no_data" and "неполный" in partial["changes"]["reason"]
    assert stored(db)["baseline"]["items"]["title_missing"]["addrs"] == ["/a"]  # неполный прогон срез не стер
    expire(db)
    use(FakeTools(site=good_site()))
    run(web)
    third = web.get("/api/site/plan").json()["plan"]["changes"]
    assert third["status"] == "ok" and third["counts"]["fixed"] >= 1


def test_failed_run_keeps_the_baseline(web, db, gw, tools):  # noqa: F811
    sign_in(web)
    save_site(web)
    use(FakeTools(site=good_site(**BROKEN)))
    run(web)
    expire(db)
    broken = FakeTools(site=good_site())
    broken.error = RuntimeError("сбой")
    use(broken)
    run(web)
    assert stored(db)["status"] == "no_data" and stored(db)["baseline"]["items"]["title_missing"]["addrs"] == ["/a"]


def _first_full_run_then_expire(web, db):
    sign_in(web)
    save_site(web)
    use(FakeTools(site=good_site(**BROKEN)))
    run(web)
    expire(db)


def test_failed_store_keeps_the_baseline(web, db, gw, tools, monkeypatch):  # noqa: F811
    """Результат не лег в базу (первый store бросает): пишется «нет данных», а прежний срез переносится дальше."""
    _first_full_run_then_expire(web, db)
    real, calls = svc.store, []

    def flaky(*a, **kw):
        calls.append(1)
        if len(calls) == 1:
            raise RuntimeError("сбой записи")
        return real(*a, **kw)

    monkeypatch.setattr(svc, "store", flaky)
    use(FakeTools(site=good_site()))
    run(web)
    assert len(calls) == 2 and stored(db)["status"] == "no_data" and "сохранить" in stored(db)["reason"]
    assert stored(db)["baseline"]["items"]["title_missing"]["addrs"] == ["/a"]
    monkeypatch.setattr(svc, "store", real)
    expire(db)
    run(web)
    ch = web.get("/api/site/plan").json()["plan"]["changes"]
    assert ch["status"] == "ok" and ch["counts"]["fixed"] >= 1


def test_runner_refusing_the_job_keeps_the_baseline(web, db, gw, tools):  # noqa: F811
    class Broken:
        def submit(self, fn):
            raise RuntimeError("пул закрыт")

    _first_full_run_then_expire(web, db)
    web.app.dependency_overrides[svc.get_runner] = lambda: Broken()
    use(FakeTools(site=good_site()))
    run(web)
    assert stored(db)["status"] == "no_data" and stored(db)["baseline"]["items"]["title_missing"]["addrs"] == ["/a"]
    web.app.dependency_overrides[svc.get_runner] = lambda: svc.InlineRunner()
    expire(db)
    run(web)
    ch = web.get("/api/site/plan").json()["plan"]["changes"]
    assert ch["status"] == "ok" and ch["counts"]["fixed"] >= 1
