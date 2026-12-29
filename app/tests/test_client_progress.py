"""«Ход работы» клиента в карточке админки и строка cycle в echo-ctl numbers (поручение владельца 18.12, направление 6,
echo_api.client_progress). Яндекс и Google не вызываются."""
import os
import re
from collections import Counter
from datetime import UTC, date, datetime

import pytest
from helpers import sign_in
from notify_support import make_article, make_published
from sqlalchemy import create_engine, update
from test_content_input import item_of, manifest_of, run
from test_strategy_api import client_of, sign_boss
from test_strategy_generation_input import H, ready

from echo_api import client_overview, client_progress, numbers_summary, strategy_next, strategy_steps, work_access
from echo_api.models import AppUser, Client, Membership, Publication, ServicePackage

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
    assert s["plan"]["after"] == ["Стратегия готова", "Тариф назначен"]
    assert s["published"]["state"] == "wait" and p["articles"] == {} and p["pubs"] == {}
    assert "codes" not in p  # коды для сводки сервера, экрану не нужны


def test_staff_project_does_client_steps_itself(web, db, gw, monkeypatch):
    """№1206: клиент пришел по ссылке и в кабинет не входит, анкету и способ публикации за него делает сотрудник."""
    sign_in(web)
    cid = client_of(db)
    assert web.put("/api/site", json={"url": "https://example.ru", "engine": "other"}, headers=H).status_code == 200
    client = db.get(Client, cid)
    before = steps(client_progress.build(db, client))
    assert (before["company"]["who"], before["publish_channel"]["who"]) == ("client", "client")
    assert before["publish_channel"]["code"].startswith("publish_action_required")
    db.execute(update(AppUser).values(platform_role="admin"))
    db.commit()
    after = steps(client_progress.build(db, client))
    assert (after["company"]["who"], after["publish_channel"]["who"]) == ("team", "team")
    same = client_overview.card(db, client)["next_publish"]  # в карточке два блока, исполнитель один
    assert (same["who"], same["reason"]) == ("team", "place_unknown")
    assert "за клиента" in after["company"]["text"] and "Клиент" not in after["publish_channel"]["text"]
    assert after["yandex"]["who"] == before["yandex"]["who"] == "client"  # доступ по ссылке дает клиент
    # способ выбран, ждем доступ или запись домена: это по-прежнему за клиентом
    for reason in ("dns_pending", "no_access"):
        got = steps(client_progress.build(db, client, publish={"state": "action_required", "reason": reason}))
        assert got["publish_channel"]["who"] == "client", reason
        assert "не выбрал" not in got["publish_channel"]["text"], reason
    # участник без прав владельца способ публикации не выбирает: на исполнителя не влияет
    guest = AppUser(yandex_uid="78", yandex_login="guest", platform_role="client", display_name="Участник")
    db.add(guest)
    db.flush()
    db.add(Membership(user_id=guest.id, client_id=cid, role="member"))
    db.commit()
    assert steps(client_progress.build(db, client))["company"]["who"] == "team"
    # второй владелец клиент: шаги снова его
    other = AppUser(yandex_uid="77", yandex_login="klient", platform_role="client", display_name="Клиент")
    db.add(other)
    db.flush()
    db.add(Membership(user_id=other.id, client_id=cid, role="owner"))
    db.commit()
    assert steps(client_progress.build(db, client))["company"]["who"] == "client"


def test_staff_approves_until_the_client_enters(web, db, gw, monkeypatch):
    """Issue #1671: до входа клиента и после его отключения ждать согласования не от кого, действует сотрудник."""
    sign_in(web)
    client = db.get(Client, client_of(db))
    review = counts_of({"in_review": 1})

    def published():
        db.commit()
        return steps(client_progress.build(db, client, counts=review))["published"]

    assert (published()["code"], client_progress.build(db, client, counts=review)["steps"][-1]["key"]) == (
        "waiting_client_approval", "published")
    monkeypatch.setattr(client_progress, "NEEDS", {**client_progress.NEEDS, "published": ()})
    assert published()["who"] == "client"  # свой кабинет клиента
    db.execute(update(AppUser).values(platform_role="admin"))
    assert (published()["who"], published()["text"]) == ("team", client_progress.APPROVE)
    guest = AppUser(yandex_uid="78", yandex_login="guest", platform_role="client", display_name="Клиент")
    db.add(guest)
    db.flush()
    db.add(Membership(user_id=guest.id, client_id=client.id, role="member"))
    assert published()["who"] == "client"
    guest.disabled_at = datetime.now(UTC)
    assert published()["who"] == "team"


def test_ready_client_moves_from_ymyl_to_articles(web, db, gw, monkeypatch):
    boss, cid = ready(web, db, gw, monkeypatch)
    p = card(boss, cid)["progress"]
    s = steps(p)
    for key in ("service", "site", "site_study", "company", "package", "strategy", "plan"):
        assert s[key]["state"] == "done", key
    assert s["package"]["code"] == "override" and s["company"]["code"] == "approved"
    # план согласован и готов к передаче, но файлов в ech-content еще нет: ждем систему
    assert (s["handoff"]["state"], s["handoff"]["who"], s["handoff"]["code"]) == (
        "blocked", "system", "awaiting_delivery")
    assert "Это идет само" in s["handoff"]["text"] and "ech-content" not in s["handoff"]["text"]
    # явная отметка ymyl необязательна и хода работы не меняет
    view = boss.get("/api/admin/clients/%s/strategy-topics" % cid).json()
    for t in view["plan_topics"]:
        r = boss.put("/api/admin/clients/%s/strategy-ymyl" % cid, json={"key": t["key"], "ymyl": "нет"}, headers=H)
        assert r.status_code == 200, r.text
    s = steps(card(boss, cid)["progress"])
    assert (s["handoff"]["state"], s["handoff"]["who"], s["handoff"]["code"]) == (
        "blocked", "system", "awaiting_delivery")
    assert s["articles"]["state"] == "wait"
    first = run(db)
    item = item_of(first)
    assert sorted(item["files"]) == ["brief-public.md", "plan.tsv", "site-pages.tsv"]
    run(db, manifest_of(item))
    s = steps(card(boss, cid)["progress"])
    assert s["handoff"]["state"] == "done" and s["handoff"]["code"] == "ok"
    assert (s["articles"]["state"], s["articles"]["who"], s["articles"]["code"]) == ("blocked", "team", "none_yet")
    # статья пришла и ждет клиента: подготовлено, счетчики по статусам
    client = db.get(Client, cid)
    make_article(db, client)
    p = card(boss, cid)["progress"]
    s = steps(p)
    assert s["articles"]["state"] == "done" and s["articles"]["code"] == "waiting_client"
    assert "Ждут согласования: 1" in s["articles"]["text"] and p["articles"] == {"in_review": 1}


def test_strategy_screen_steps_carry_codes(web, db, gw, monkeypatch):
    boss, cid = ready(web, db, gw, monkeypatch)
    view = boss.get("/api/admin/clients/%s/strategy-topics" % cid).json()
    codes = {x["key"]: x["code"] for x in view["steps"]}
    assert codes == {"tariff": "override", "brief": "approved", "site": "ok", "topics": "ok", "review": "ok",
                     "plan": "ok", "ymyl": "ok"}


def counts_of(articles=(), pubs=(), human=0):
    return {"articles": Counter(dict(articles)), "pubs": Counter(dict(pubs)), "needs_human": human}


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
    for counts, queue in ((counts_of({"approved": 1}, {"pending": 1}), ("go", None)),
                          (counts_of({"approved": 1}, {"publishing": 1}), ("", None)),
                          (counts_of({"approved": 1}, {"publishing": 1}), ("auto_blocked", None))):
        got = pub(counts, queue=queue)
        assert (got["code"], got["who"]) == ("queued", "system"), queue
    # строка pending есть у каждой статьи с импорта: без работы для публикатора это не очередь (964, Д1)
    got = pub(counts_of({"in_review": 1}, {"pending": 1}))
    assert (got["code"], got["who"]) == ("waiting_client_approval", "client")
    got = pub(counts_of({"approved": 1}, {"pending": 1}), queue=("date", datetime(2026, 12, 25, 21, 30, tzinfo=UTC)))
    assert (got["code"], got["who"], got["waits_date"]) == ("scheduled", None, True)
    assert got["text"] == "Статья выйдет по календарю 26.12.2026."
    got = pub(counts_of({"in_review": 1}, {"pending": 1}), queue=("starts", date(2027, 1, 5)))
    assert (got["code"], got["waits_date"]) == ("scheduled", True) and "05.01.2027" in got["text"]
    for state, code in (("manual", "manual_pending"), ("auto_blocked", "auto_publish_blocked"),
                        ("baseline_missing", "baseline_missing"), ("limit_zero", "limit_zero")):
        got = pub(counts_of({"approved": 1}, {"pending": 1}), queue=(state, None))
        assert (got["code"], got["who"]) == (code, "team"), state
        # после вышедшей статьи шаг сделан (без оповещения), но причину остановки следующей называет (1320, Д1)
        after = pub(counts_of({"approved": 3}, {"published": 2, "pending": 1}), queue=(state, None))
        assert (after["done"], after["code"]) == (True, "ok")
        assert after["text"] == "Вышло статей на сайте: 2. " + got["text"]
    assert pub(counts_of({"approved": 1}), queue=("no_publication", None))["code"] == "approved_no_publication"
    assert pub(counts_of({"approved": 2}, {"published": 1}), queue=("go", None))["text"] == "Вышло статей на сайте: 1."
    assert pub(counts_of({"in_review": 1}))["who"] == "client"
    assert pub(counts_of({"revision_requested": 1}))["code"] == "revision_requested"
    assert pub(counts_of())["code"] == "nothing_approved"


def test_restore_check_step_waits_for_the_server():
    got = client_progress._published(counts_of({"approved": 1}, {"pending": 1}),  # noqa: SLF001
                                     queue=("restore_check", None))
    assert (got["done"], got["code"], got["who"]) == (False, "restore_check", "system")


def test_access_stop_texts_do_not_name_payment():
    """1257-Д3: в разделе «Клиенты» статусов оплат нет, текст не должен отправлять проверять оплату."""
    for code, text in client_progress.QUEUE_STOP.values():
        assert "оплат" not in text, code


def test_dated_step_waits_without_blocking():
    """Дата по календарю и начало пакета впереди: действовать некому, это не застой."""
    steps_ = [client_progress._step(k, True, "ok") for k in client_progress.STEPS[:-1]]  # noqa: SLF001
    last = client_progress._published(counts_of({"approved": 1}), queue=("date", datetime(2027, 1, 1, tzinfo=UTC)))  # noqa: SLF001
    client_progress._states(steps_ + [last])  # noqa: SLF001
    assert (last["state"], last["who"], last["after"]) == ("wait", None, []) and "waits_date" not in last
    package = client_progress._package({"done": False, "who": "admin", "code": "future",  # noqa: SLF001
                                        "text": "Тариф начнется позже.", "key": "tariff"})
    client_progress._states([client_progress._step("service", True, "ok"), package])  # noqa: SLF001
    assert (package["state"], package["who"]) == ("wait", None)
    none = client_progress._package({"done": False, "who": "admin", "code": "none", "text": "Нет тарифа",  # noqa: SLF001
                                     "key": "tariff"})
    client_progress._states([client_progress._step("service", True, "ok"), none])  # noqa: SLF001
    assert (none["state"], none["who"]) == ("blocked", "team")


def test_articles_step_skips_rejected():
    art = client_progress._articles  # noqa: SLF001
    assert art(counts_of({"rejected": 2}))["code"] == "none_yet"
    got = art(counts_of({"rejected": 2, "approved": 1}))
    assert got["done"] and "Подготовлено статей (без отклоненных): 1." == got["text"]


def test_data_step_follows_card_next_action(monkeypatch):
    data = client_progress._data  # noqa: SLF001
    assert (data("site_added", {})["code"], data("site_added", {})["who"]) == ("after_yandex", "client")
    for code in ("wait_first_data", "data_stale"):
        monkeypatch.setattr(client_progress.stage_mod, "next_action", lambda stage, sources, setup, c=code: {"code": c})
        got = data("analytics_connected", {})
        assert (got["done"], got["code"], got["who"]) == (False, code, "team")
    monkeypatch.setattr(client_progress.stage_mod, "next_action", lambda stage, sources, setup: {"code": "fix_google"})
    assert data("analytics_connected", {})["done"] is True


def test_data_step_names_the_missing_code_only_without_visits():
    row = lambda state: {"state": state, "reason": None}  # noqa: E731
    setup = {"needs": [{"code": "install_code"}]}
    sources = {"metrika": row("no_visits"), "webmaster": row("ok"), "gsc": row("off"), "ga4": row("off")}
    got = client_progress._data("analytics_connected", sources, setup)  # noqa: SLF001
    assert (got["done"], got["code"], got["who"]) == (False, "site_setup.install_code", "client")
    assert client_progress._data("analytics_connected", {**sources, "metrika": row("ok")}, setup)["done"]  # noqa: SLF001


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
    s = steps(card(boss, cid)["progress"])
    assert (s["handoff"]["state"], s["handoff"]["who"], s["handoff"]["code"]) == (
        "blocked", "system", "awaiting_delivery")
    assert s["articles"]["state"] == "wait"
    first = run(db)
    item = item_of(first)
    assert sorted(item["files"]) == ["brief-public.md", "plan.tsv", "site-pages.tsv"]
    run(db, manifest_of(item))
    assert steps(card(boss, cid)["progress"])["handoff"]["code"] == "ok"
    # план передан, но канал входа в ech-content закрыт (те же коды, что у content-input)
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


def test_handoff_not_required_when_plan_has_no_new_topics(web, db, gw, monkeypatch):
    boss, cid = ready(web, db, gw, monkeypatch)
    rows = boss.get("/api/admin/clients/%s/generation-input" % cid).json()["topics"]
    for n, row in enumerate(rows):
        make_article(db, db.get(Client, cid), title="Статья %d" % n, slug=row["slug"])
    s = steps(card(boss, cid)["progress"])
    assert (s["handoff"]["state"], s["handoff"]["code"]) == ("done", "not_required")
    assert "Новых тем для генерации в этом плане нет" in s["handoff"]["text"]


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
    assert ("  cycle: service=ok package=none cap=override per_month=5 brief=approved pages=ok index=full "
            "topics=loaded review_left=0 plan=ok ymyl_left=0 handoff=awaiting_delivery") in got
    assert "  cycle articles: in_review:1" in got and "  cycle pubs: 0" in got
    assert "  cycle blocked: yandex/client,handoff/system,publish_channel/client" in got
    # клиент без сайта (сотрудник из ready): сайт, анкета и пакет
    assert "  cycle blocked: site/client,company/team,package/team" in got


@pytest.mark.parametrize("handed", [False, True])
@pytest.mark.parametrize("topics_over", [False, True])
def test_numbers_cycle_does_not_show_paid_access(web, db, gw, monkeypatch, handed, topics_over):
    """Issue 1380: при строгой оплате строки cycle внешнего клиента одинаковы с допуском и без него, а карточка
    админки по-прежнему называет отказ."""
    boss, cid = ready(web, db, gw, monkeypatch)
    if handed:
        run(db, manifest_of(item_of(run(db))))
    if topics_over:  # без допуска шаг ymyl не сделан, и темы, которые ждут решения, не считались бы
        monkeypatch.setattr(strategy_next, "missing", lambda *a, **kw: "review")
    monkeypatch.setenv("ECHO_PAID_ACCESS", "enforce")
    seen = []
    for reason in (None, "payment_required"):
        monkeypatch.setattr(work_access, "_result", lambda *a, _reason=reason, **kw: _reason)
        seen.append([x for x in numbers(db) if x.startswith("  cycle")])
    assert seen[0] == seen[1] and "work_unavailable" not in "\n".join(seen[1])
    assert any(" handoff=%s" % ("ok" if handed else "awaiting_delivery") in x for x in seen[1])
    assert any("strategy/team" in x for x in seen[1]) is topics_over
    codes = client_progress.build(db, db.get(Client, cid))["codes"]  # вне сводки допуск действует снова
    assert codes["handoff"].endswith("work_unavailable")


# Самые длинные коды, которые бывают у каждого поля (решение 950), и шестизначные числа: строки сводки не подходят
# к пределу ops/echo-ctl (приемка 950, Д1 и С1)
WORST = {"service": "deletion_approved", "package": "active", "cap": "override", "articles_per_month": 999999,
         "brief": "not_approved", "pages": "no_pages", "index": "sitemap_partial", "topics": "stale",
         "review_left": 999999,
         "plan": "brief_changed", "ymyl_left": 999999, "handoff": "input_not_approved_brief",
         "articles": ",".join("%s:999999" % k for k in client_progress.ARTICLE_STATUSES),
         "pubs": ",".join("%s:999999" % k for k in client_progress.PUB_STATUSES),
         "blocked": ",".join("%s/client" % k for k in client_progress.STEPS)}


def test_numbers_cycle_worst_case_fits(web, db, gw, monkeypatch):
    sign_in(web)
    client_of(db)
    monkeypatch.setattr(client_progress, "build", lambda db_, client: {"codes": dict(WORST)})
    got = cycle_lines(numbers(db))
    assert len(got) == 5 and all(len(x) <= 250 for x in got), [len(x) for x in got]
    assert not any("too_long" in x for x in got)
    assert all(re.fullmatch(r"[A-Za-z0-9 _=:.,()/+-]{0,300}", x) for x in got)
    # код длиннее любого настоящего: строка не роняет сводку, а заменяется пометкой
    monkeypatch.setattr(client_progress, "build", lambda db_, client: {"codes": {
        **WORST, **{k: "x" * 40 for k in ("service", "cap", "brief", "pages", "plan")},
        "handoff": ".".join(["y" * 40] * 3)}})
    got = cycle_lines(numbers(db))
    assert "  cycle: too_long" in got and len(got) == 5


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
    # проект ведет сотрудник: тот же шаг его словами, внутреннего названия брифа нет ни там, ни там
    with monkeypatch.context() as patch:
        patch.setattr(client_progress, "_staff_runs", lambda *a: True)
        ours = steps(card(boss, cid)["progress"])["company"]
    assert (ours["code"], ours["who"]) == ("not_approved", "team")
    assert ours["text"] != first["text"] and "не подтверждены" in ours["text"]
    for text in (first["text"], ours["text"], strategy_steps.TITLES["brief"]):
        assert "бриф" not in text.lower()
    public = web.get("/api/brief/public").json()
    response = web.post("/api/brief/public/approve", json={"sha": public["full_sha"]}, headers=H)
    assert response.status_code == 200
    assert steps(card(boss, cid)["progress"])["company"]["state"] == "done"
