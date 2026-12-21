"""«Ход работы» клиента в карточке админки и строка cycle в echo-ctl numbers (поручение владельца 18.12, направление 6,
echo_api.client_progress). Яндекс и Google не вызываются."""
import os
import re
from collections import Counter
from datetime import UTC, date, datetime, timedelta

from helpers import sign_in
from notify_support import make_article, make_published
from sqlalchemy import create_engine, select
from test_strategy_api import client_of, sign_boss
from test_strategy_generation_input import H, ready

from echo_api import client_progress, numbers_summary
from echo_api.models import Client, Publication, ServicePackage, Site
from echo_api.service_activation import ServiceActivation

KEYS = ["service", "site", "yandex", "data", "site_study", "company", "package", "strategy", "plan", "handoff",
        "articles", "publish_channel", "published"]


def card(boss, cid):
    r = boss.get("/api/admin/clients/%s/overview" % cid)
    assert r.status_code == 200, r.text
    return r.json()


def steps(progress):
    return {s["key"]: s for s in progress["steps"]}


def numbers(db):
    db.commit()
    return numbers_summary.run(create_engine(os.environ["DATABASE_URL"]))


def cycle_lines(lines):
    return [x for x in lines if x.startswith("  cycle")]


def test_new_client_waits_for_site_company_and_package(web, db, gw, monkeypatch):
    sign_in(web)
    cid = client_of(db)
    boss = sign_boss(gw, monkeypatch)
    p = card(boss, cid)["progress"]
    assert [s["key"] for s in p["steps"]] == KEYS and p["total"] == 13
    s = steps(p)
    assert s["service"]["state"] == "done" and s["service"]["code"] == "ok"
    # мешают сразу три параллельных шага: сайт и анкета за клиентом, пакет за командой
    assert p["blockers"] == ["site", "company", "package"]
    assert (s["site"]["who"], s["company"]["who"], s["package"]["who"]) == ("client", "client", "team")
    assert s["company"]["code"] == "none" and s["package"]["code"] == "none" and "Нет тарифа" in s["package"]["text"]
    # шаг, который ждет другого шага, ни на кого не показывает и называет, чего ждет
    assert s["plan"]["state"] == "wait" and s["plan"]["who"] is None
    assert s["plan"]["after"] == ["Стратегия готова", "Пакет назначен"]
    assert s["published"]["state"] == "wait" and p["articles"] == {} and p["pubs"] == {}
    assert "codes" not in p  # коды для сводки сервера, экрану не нужны


def test_ready_client_moves_from_ymyl_to_articles(web, db, gw, monkeypatch):
    boss, cid = ready(web, db, gw, monkeypatch)
    p = card(boss, cid)["progress"]
    s = steps(p)
    for key in ("service", "site", "site_study", "company", "package", "strategy", "plan"):
        assert s[key]["state"] == "done", key
    assert s["package"]["code"] == "override" and s["company"]["code"] == "approved"
    assert s["handoff"]["state"] == "done" and s["handoff"]["code"] == "ok"
    # явная отметка необязательна и хода работы не меняет: мешает отсутствие статей (это работа команды)
    view = boss.get("/api/admin/clients/%s/strategy-topics" % cid).json()
    for t in view["plan_topics"]:
        r = boss.put("/api/admin/clients/%s/strategy-ymyl" % cid, json={"key": t["key"], "ymyl": "нет"}, headers=H)
        assert r.status_code == 200, r.text
    s = steps(card(boss, cid)["progress"])
    assert s["handoff"]["state"] == "done"
    assert (s["articles"]["state"], s["articles"]["who"], s["articles"]["code"]) == ("blocked", "team", "none_yet")
    # статья пришла и ждет клиента: подготовлено, счетчики по статусам
    client = db.get(Client, cid)
    make_article(db, client)
    p = card(boss, cid)["progress"]
    s = steps(p)
    assert s["articles"]["state"] == "done" and s["articles"]["code"] == "waiting_client"
    assert "Ждут согласования клиентом: 1" in s["articles"]["text"] and p["articles"] == {"in_review": 1}


def test_strategy_screen_steps_carry_codes(web, db, gw, monkeypatch):
    boss, cid = ready(web, db, gw, monkeypatch)
    view = boss.get("/api/admin/clients/%s/strategy-topics" % cid).json()
    codes = {x["key"]: x["code"] for x in view["steps"]}
    assert codes == {"tariff": "override", "brief": "approved", "site": "ok", "topics": "ok", "review": "ok",
                     "plan": "ok", "ymyl": "ok"}


def counts_of(articles=(), pubs=(), human=0, ready=None, scheduled=0, next_at=None, ready_auto=0):
    """ready по умолчанию: все pending готовы к выходу (согласованная статья с наступившей датой)."""
    pubs = Counter(dict(pubs))
    return {"articles": Counter(dict(articles)), "pubs": pubs, "needs_human": human,
            "ready": pubs["pending"] if ready is None else ready, "ready_auto": ready_auto, "scheduled": scheduled,
            "next_at": next_at}


def test_published_step_reasons():
    pub = client_progress._published  # noqa: SLF001 - причины шага без базы
    assert pub(counts_of({"approved": 1}, {"published": 2}))["code"] == "ok"
    assert pub(counts_of({"approved": 1}, {"published": 2}))["done"] is True
    # вышедшая статья не прячет сбой, неизвестный итог и ручной разбор следующих (приемка 950, Д3 и С2)
    for pubs, human in (({"published": 3, "failed": 1}, 0), ({"published": 3, "unknown": 1}, 0),
                        ({"published": 3, "pending": 1}, 1)):
        got = pub(counts_of({"approved": 4}, pubs, human))
        assert (got["done"], got["code"], got["who"]) == (False, "publish_problem", "team"), pubs
        assert got["text"].startswith("Вышло статей на сайте: 3.")
    assert pub(counts_of({"approved": 1}, {"failed": 1}))["who"] == "team"
    # пауза публикаций: чья пауза, тот и действует; пауза сильнее «вышло» и сбоя
    for role, who in (("client", "client"), ("admin", "team")):
        got = pub(counts_of({"approved": 2}, {"published": 1, "failed": 1}), role)
        assert (got["done"], got["code"], got["who"]) == (False, "paused_" + role, who)
    assert pub(counts_of({"approved": 1}, {"awaiting": 1})) == {**pub(counts_of({"approved": 1}, {"awaiting": 1})),
                                                                 "code": "waiting_site_merge", "who": "client"}
    # Тильда и блог на поддомене ждут страницу, а не клиента (Issue #620); со строкой репозитория рядом: слияние
    page = {**counts_of({"approved": 1}, {"awaiting": 1}), "page_wait": 1}
    assert (pub(page)["code"], pub(page)["who"], pub(page)["done"]) == ("waiting_page", "system", False)
    assert "слияния" not in pub(page)["text"]
    mixed = {**counts_of({"approved": 2}, {"awaiting": 2}), "page_wait": 1}
    assert pub(mixed)["code"] == "waiting_site_merge"
    for status in ("pending", "publishing"):
        got = pub(counts_of({"approved": 1}, {status: 1}))
        assert (got["code"], got["who"]) == ("queued", "system"), status
    assert pub(counts_of({"approved": 1}))["code"] == "approved_no_publication"
    # строка pending есть у каждой статьи с импорта: у несогласованной или с датой впереди это не очередь (964, Д1)
    got = pub(counts_of({"in_review": 1}, {"pending": 1}, ready=0))
    assert (got["code"], got["who"]) == ("waiting_client_approval", "client")
    assert pub(counts_of({"revision_requested": 1}, {"pending": 1}, ready=0))["code"] == "revision_requested"
    got = pub(counts_of({"approved": 1}, {"pending": 1}, ready=0, scheduled=1,
                        next_at=datetime(2026, 12, 25, 21, 30, tzinfo=UTC)))
    assert (got["code"], got["who"], got["waits_date"]) == ("scheduled", None, True)
    assert got["text"] == "Статья выйдет по календарю 26.12.2026."
    assert pub(counts_of({"in_review": 1}))["who"] == "client"
    assert pub(counts_of({"revision_requested": 1}))["code"] == "revision_requested"
    assert pub(counts_of())["code"] == "nothing_approved"


def test_articles_step_skips_rejected():
    art = client_progress._articles  # noqa: SLF001
    assert art(counts_of({"rejected": 2}))["code"] == "none_yet"
    got = art(counts_of({"rejected": 2, "approved": 1}))
    assert got["done"] and "Подготовлено статей (без отклоненных): 1." == got["text"]


def test_data_step_follows_card_next_action(monkeypatch):
    data = client_progress._data  # noqa: SLF001
    assert (data("site_added", {})["code"], data("site_added", {})["who"]) == ("after_yandex", "client")
    for code in ("wait_first_data", "data_stale"):
        monkeypatch.setattr(client_progress.stage_mod, "next_action", lambda stage, sources, c=code: {"code": c})
        got = data("analytics_connected", {})
        assert (got["done"], got["code"], got["who"]) == (False, code, "team")
    monkeypatch.setattr(client_progress.stage_mod, "next_action", lambda stage, sources: {"code": "fix_google"})
    assert data("analytics_connected", {})["done"] is True


def test_service_hold_stops_everything_else(web, db, gw, monkeypatch):
    sign_in(web)
    cid = client_of(db)
    boss = sign_boss(gw, monkeypatch)
    client = db.get(Client, cid)
    client.status = "suspended"
    db.commit()
    p = card(boss, cid)["progress"]
    s = steps(p)
    assert p["blockers"] == ["service"]
    assert (s["service"]["state"], s["service"]["who"], s["service"]["code"]) == ("blocked", "team", "suspended")
    # остальные несделанные шаги ждут остановку и ни на кого не показывают
    for key in ("site", "company", "package", "published"):
        assert s[key]["state"] == "wait" and s[key]["who"] is None, key
        assert "Работа по клиенту не остановлена" in s[key]["after"], key
    assert "  cycle blocked: service/team" in numbers(db)
    assert any(x.startswith("  cycle: service=suspended ") for x in numbers(db))
    # сайт отключил сам клиент (решение 917): действует клиент
    client.status = "active"
    client.site_off_at = datetime.now(UTC)
    db.commit()
    s = steps(card(boss, cid)["progress"])
    assert (s["service"]["code"], s["service"]["who"]) == ("site_off", "client")


def test_handoff_blocked_by_content_input(web, db, gw, monkeypatch):
    boss, cid = ready(web, db, gw, monkeypatch)
    view = boss.get("/api/admin/clients/%s/strategy-topics" % cid).json()
    for t in view["plan_topics"]:
        assert boss.put("/api/admin/clients/%s/strategy-ymyl" % cid, json={"key": t["key"], "ymyl": "нет"},
                        headers=H).status_code == 200
    assert steps(card(boss, cid)["progress"])["handoff"]["code"] == "ok"
    # ymyl назван, но канал входа в ech-content закрыт (те же коды, что у content-input)
    real = client_progress.tin.preview

    def closed(db_, client_):
        out = real(db_, client_)
        out["blocked"] = {"code": "public_client", "message": "x"}
        return out

    monkeypatch.setattr(client_progress.tin, "preview", closed)
    s = steps(card(boss, cid)["progress"])
    assert (s["handoff"]["state"], s["handoff"]["who"], s["handoff"]["code"]) == ("blocked", "team",
                                                                                  "input_public_client")
    assert s["articles"]["state"] == "wait"
    assert any(" handoff=input_public_client" in x for x in numbers(db))


def test_counts_skip_withdrawn_and_other_channels(web, db, gw, monkeypatch):
    sign_in(web)
    cid = client_of(db)
    client = db.get(Client, cid)
    at = datetime.now(UTC)
    make_published(db, client, "Вышла на сайте", at)
    gone = make_published(db, client, "Снята с сайта", at)
    gone.withdrawn_at = at
    make_article(db, client, "Снята до выхода").withdrawn_at = at
    make_published(db, client, "Пост в канале", at, channel="tg")
    pending = make_article(db, client, "В очереди", status="approved", approved=True)
    db.add(Publication(client_id=cid, article_id=pending.id, channel="site", status="pending",
                       idempotency_key="echo-%s-%s-site" % (cid, pending.id)))
    db.commit()
    got = client_progress.article_counts(db, [cid])[cid]
    # статья под пост в канале сама на сайт не выходила: в статьях она есть, в публикациях сайта нет
    assert dict(got["articles"]) == {"approved": 3}
    assert dict(got["pubs"]) == {"published": 1, "pending": 1}


def test_import_pending_rows_are_not_a_queue(web, db, gw, monkeypatch):
    """Импорт создает строку pending сразу у статьи на согласовании; публикатор берет только согласованную статью с
    наступившей датой (publisher.claimable). Ход работы считает так же (приемка PR 964, Д1)."""
    sign_in(web)
    cid = client_of(db)
    client = db.get(Client, cid)
    now = datetime.now(UTC)

    def pending(article):
        db.add(Publication(client_id=cid, article_id=article.id, channel="site", status="pending",
                           idempotency_key="echo-%s-%s-site" % (cid, article.id)))
        db.commit()

    pending(make_article(db, client, "На согласовании"))
    got = client_progress.article_counts(db, [cid])[cid]
    assert (got["ready"], got["scheduled"]) == (0, 0) and got["pubs"]["pending"] == 1
    assert client_progress._published(got)["code"] == "waiting_client_approval"  # noqa: SLF001
    later = make_article(db, client, "По календарю", status="approved", approved=True)
    later.publish_after = now + timedelta(days=7)
    pending(later)
    got = client_progress.article_counts(db, [cid])[cid]
    assert (got["ready"], got["scheduled"]) == (0, 1) and got["next_at"] is not None
    assert client_progress._published(got)["code"] == "scheduled"  # noqa: SLF001
    pending(make_article(db, client, "Пора выходить", status="approved", approved=True))
    got = client_progress.article_counts(db, [cid])[cid]
    assert (got["ready"], got["scheduled"]) == (1, 1)
    assert client_progress._published(got)["code"] == "queued"  # noqa: SLF001


def test_scheduled_step_waits_without_blocking():
    steps_ = [client_progress._step(k, True, "ok") for k in client_progress.STEPS[:-1]]  # noqa: SLF001
    last = client_progress._published(counts_of({"approved": 1}, {"pending": 1}, ready=0, scheduled=1))  # noqa: SLF001
    client_progress._states(steps_ + [last])  # noqa: SLF001
    assert (last["state"], last["who"], last["after"]) == ("wait", None, []) and "waits_date" not in last


def test_auto_publish_queue_follows_publisher_gate(web, db, gw, monkeypatch):
    """Решение 1124: у клиента с автопубликацией по пакету статья «на согласовании» стоит в очереди публикатора.
    Согласия клиента не ждем; если выпуск сейчас не разрешен, это действие команды, а не «ждем сервер»."""
    sign_in(web)
    cid = client_of(db)
    client = db.get(Client, cid)
    art = make_article(db, client, "По пакету")
    art.source = "import"
    db.add(Publication(client_id=cid, article_id=art.id, channel="site", status="pending",
                       idempotency_key="echo-%s-%s-site" % (cid, art.id)))
    site = db.scalar(select(Site).where(Site.client_id == cid))
    if site is None:
        site = Site(client_id=cid, url="https://example.org")
        db.add(site)
    pkg = ServicePackage(client_id=cid, plan_title="Тест", articles_per_month=4, term_months=1,
                         started_on=date.today() - timedelta(days=1), kind="paid")
    db.add(pkg)
    db.flush()
    got = client_progress.article_counts(db, [cid])[cid]
    assert (got["ready"], got["ready_auto"]) == (0, 0)  # без разрешения ждем клиента
    assert client_progress._published(got)["code"] == "waiting_client_approval"  # noqa: SLF001
    db.add(ServiceActivation(client_id=cid, site_id=site.id, package_id=pkg.id, site_url=site.url, enabled=True))
    db.commit()
    got = client_progress.article_counts(db, [cid])[cid]
    assert (got["ready"], got["ready_auto"]) == (1, 1)
    now = datetime.now(UTC)
    # оплаты нет: настоящая проверка service_activation не разрешает выпуск
    gate = client_progress._auto_gate(db, cid, now)  # noqa: SLF001
    assert gate == ("blocked", None)
    step = client_progress._published(got, gate=gate)  # noqa: SLF001
    assert (step["code"], step["who"]) == ("auto_publish_blocked", "team")
    built = {s["key"]: s for s in client_progress.build(db, client)["steps"]}
    assert built["published"]["code"] == "auto_publish_blocked"
    step = client_progress._published(got, gate=("open", None))  # noqa: SLF001
    assert (step["code"], step["who"], step["text"]) == (
        "queued", "system", "Статья в очереди автоматической публикации по пакету.")
    step = client_progress._published(got, gate=("starts", date(2027, 1, 5)))  # noqa: SLF001
    assert (step["code"], step["waits_date"]) == ("scheduled", True) and "05.01.2027" in step["text"]
    pkg.started_on = date.today() + timedelta(days=10)
    db.commit()
    monkeypatch.setattr(client_progress.service_activation, "eligibility", lambda *a, **k: None)
    assert client_progress._auto_gate(db, cid, now) == ("starts", pkg.started_on)  # noqa: SLF001


def test_package_state(web, db, gw, monkeypatch):
    sign_in(web)
    cid = client_of(db)
    assert client_progress.package_state(db, cid) == "none"
    today = datetime.now(UTC).date()
    old = ServicePackage(client_id=cid, plan_title="Старт", articles_per_month=8, term_months=3, started_on=today,
                         closed_at=datetime.now(UTC), closed_reason="ended")
    db.add(old)
    db.commit()
    assert client_progress.package_state(db, cid) == "ended"
    db.add(ServicePackage(client_id=cid, plan_title="Старт", articles_per_month=8, term_months=3, started_on=today))
    db.commit()
    assert client_progress.package_state(db, cid) == "active"


def test_numbers_cycle_lines_are_codes_only(web, db, gw, monkeypatch):
    boss, cid = ready(web, db, gw, monkeypatch)
    make_article(db, db.get(Client, cid), title="Кухонный уголок своими руками")
    lines = numbers(db)
    got = cycle_lines(lines)
    assert got, lines
    text = "\n".join(lines)
    for word in ("Мебель", "shop.ru", "уголок", "Иван", "@"):
        assert word not in text
    assert all(re.fullmatch(r"[A-Za-z0-9 _=:.,()/+-]{0,300}", x) for x in lines)  # то, что пропускает ops/echo-ctl
    assert ("  cycle: service=ok package=none cap=override per_month=5 brief=approved pages=ok topics=loaded "
            "review_left=0 plan=ok ymyl_left=0 handoff=ok") in got
    assert "  cycle articles: in_review:1" in got and "  cycle pubs: 0" in got
    assert "  cycle blocked: yandex/client,publish_channel/client" in got
    # клиент без сайта (сотрудник из ready): сайт, анкета и пакет
    assert "  cycle blocked: site/client,company/client,package/team" in got


# Самые длинные коды, которые бывают у каждого поля (решение 950), и шестизначные числа: строки сводки не подходят
# к пределу ops/echo-ctl (приемка 950, Д1 и С1)
WORST = {"service": "deletion_approved", "package": "active", "cap": "override", "articles_per_month": 999999,
         "brief": "not_approved", "pages": "no_pages", "topics": "stale", "review_left": 999999,
         "plan": "brief_changed", "ymyl_left": 999999, "handoff": "input_not_approved_brief",
         "articles": ",".join("%s:999999" % k for k in client_progress.ARTICLE_STATUSES),
         "pubs": ",".join("%s:999999" % k for k in client_progress.PUB_STATUSES),
         "blocked": ",".join("%s/client" % k for k in client_progress.STEPS)}


def test_numbers_cycle_worst_case_fits(web, db, gw, monkeypatch):
    sign_in(web)
    client_of(db)
    monkeypatch.setattr(client_progress, "build", lambda db_, client: {"codes": dict(WORST)})
    got = cycle_lines(numbers(db))
    assert len(got) == 4 and all(len(x) <= 250 for x in got), [len(x) for x in got]
    assert not any("too_long" in x for x in got)
    assert all(re.fullmatch(r"[A-Za-z0-9 _=:.,()/+-]{0,300}", x) for x in got)
    # код длиннее любого настоящего: строка не роняет сводку, а заменяется пометкой
    monkeypatch.setattr(client_progress, "build", lambda db_, client: {"codes": {
        **WORST, **{k: "x" * 40 for k in ("service", "cap", "brief", "pages", "plan")},
        "handoff": ".".join(["y" * 40] * 3)}})
    got = cycle_lines(numbers(db))
    assert "  cycle: too_long" in got and len(got) == 4


def test_progress_failure_does_not_break_card_or_numbers(web, db, gw, monkeypatch):
    sign_in(web)
    cid = client_of(db)
    boss = sign_boss(gw, monkeypatch)

    def boom(*a, **kw):
        raise RuntimeError("секретный текст https://shop.ru")

    monkeypatch.setattr(client_progress, "build", boom)
    c = card(boss, cid)
    assert c["progress"] is None and c["stage"] == "registered"
    lines = numbers(db)
    assert "  cycle: failed (runtimeerror)" in lines and "секретный" not in "\n".join(lines)


def test_data_step_knows_no_visits_and_tech_error():
    """Решение 946: визитов нет это не сбой (шаг ждет клиента или идет сам), техническая ошибка за командой."""
    from echo_api import client_progress as cp

    def src(**states):
        return {k: {"state": states.get(k, "ok"), "reason": None, **({"fresh_visits": states.get("fresh")}
                                                                     if k == "metrika" else {})}
                for k in ("metrika", "webmaster", "gsc", "ga4")}

    step = cp._data("analytics_connected", src(metrika="no_visits", fresh=False))  # noqa: SLF001
    assert step["code"] == "check_counter" and step["who"] == "client" and not step["done"]
    step = cp._data("analytics_connected", src(metrika="no_visits", fresh=True))  # noqa: SLF001
    assert step["code"] == "visits_delayed" and step["done"]
    step = cp._data("analytics_connected", src(webmaster="error"))  # noqa: SLF001
    assert step["code"] == "tech_error_webmaster" and step["who"] == "team"


def test_complete_brief_waits_for_project_owner_until_version_approved(web, db, gw, monkeypatch):
    boss, cid = ready(web, db, gw, monkeypatch, with_brief=False)
    first = steps(card(boss, cid)["progress"])["company"]
    assert (first["code"], first["who"]) == ("not_approved", "client")
    assert "О компании" in first["text"]
    public = web.get("/api/brief/public").json()
    response = web.post("/api/brief/public/approve", json={"sha": public["full_sha"]}, headers=H)
    assert response.status_code == 200
    assert steps(card(boss, cid)["progress"])["company"]["state"] == "done"
