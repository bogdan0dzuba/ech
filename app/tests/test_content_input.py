"""Канал входа в ech-content (PR 829, З6, решение 829): echo_api.content_input.

Проверяется: выдается только отличающееся от манифеста (что уже лежит в ech-content); повтор не выдает файлы,
подтверждает план один раз. Журнал брифа пишется до выдачи, один раз на версию (после неудачной записи в ech-content
повтор строку не плодит); отказы те же, что у выгрузки в админке (бриф не одобрен, нет страниц, случайный slug,
Echo AI, остановка обслуживания, заявка на удаление); `ymyl` по умолчанию «нет», явные категории сохраняются.
Ручной plan.tsv не перезаписывается; файлы читают скрипты генерации и проверки
статей; изоляция клиентов; в выдаче нет контактов брифа и чисел Google. Сеть не вызывается.
"""
import hashlib
import io
import json
import pathlib
import subprocess
import sys
import zipfile
from datetime import UTC, date, datetime

import pytest
from helpers import ORIGIN, stable_text
from sqlalchemy import select, text
from sqlalchemy.orm.attributes import flag_modified
from test_article_review import put_closed
from test_strategy_generation_input import gen_state, load_script, ready

from echo_api import brief as brief_mod
from echo_api import content_input as ci
from echo_api import dzen_setup
from echo_api import generation_input as gen
from echo_api import strategy_service as svc
from echo_api.database import session_factory
from echo_api.models import (
    Brief,
    BriefExport,
    Client,
    DeletionRequest,
    DzenSetup,
    PageTrial,
    PageWatch,
    PlatformAuditLog,
    Site,
    SitePlan,
    Strategy,
    now,
)
from echo_api.publishing import crosspost

H = {"Origin": ORIGIN}
ROOT = pathlib.Path(__file__).resolve().parents[2]


def sha(text_):
    return hashlib.sha256(text_.encode("utf-8")).hexdigest()


def give_ymyl(db, cid, value="нет"):
    """Человек назвал ymyl каждой теме согласованного плана (карточка темы в версии стратегии)."""
    row = db.scalar(select(Strategy).where(Strategy.client_id == cid).order_by(Strategy.version.desc()).limit(1))
    for card in row.result["topics"]:
        card["ymyl"] = value
    flag_modified(row, "result")
    db.commit()


def run(db, manifest=None):
    db.expire_all()
    out = ci.build(db, ci.parse_manifest(manifest or ""))
    db.expire_all()
    return out


def manifest_of(item, skip=()):
    """Манифест как его строит workflow по файлам ech-content: sha256 файла, у plan.tsv значение отметки."""
    lines = []
    for name, body in item["files"].items():
        if name in skip:
            continue
        token = sha(body)
        if name == "plan.tsv":
            token = next(x for x in body.split("\n") if x.startswith(ci.MARK_PREFIX))[len(ci.MARK_PREFIX):]
        lines.append("%s\t%s\t%s" % (item["slug"], name, token))
    return "\n".join(lines) + "\n"


def journal(db):
    db.expire_all()
    return db.scalar(text("SELECT count(*) FROM brief_export"))


def counts_of(out):
    """Счетчики без фонового клиента владельца платформы (у него нет сайта: он входит в `blocked`)."""
    c = dict(out["counts"])
    if c.get("blocked", 0) - 1 > 0:
        c["blocked"] -= 1
    else:
        c.pop("blocked", None)
    return c


def approve(boss, cid, full_sha):
    r = boss.post("/api/admin/clients/%s/brief-public/approve" % cid, json={"sha": full_sha}, headers=H)
    assert r.status_code == 200, r.text


def item_of(out, slug="shop-ru"):
    found = [i for i in out["items"] if i["slug"] == slug]
    return found[0] if found else None


@pytest.fixture
def full(web, db, gw, monkeypatch):
    boss, cid = ready(web, db, gw, monkeypatch)
    give_ymyl(db, cid)
    return boss, cid


# ---------- что выдается ----------

def test_first_run_gives_brief_pages_and_plan_and_scripts_read_them(full, db, tmp_path):
    boss, cid = full
    out = run(db)
    item = item_of(out)
    assert sorted(item["files"]) == ["brief-public.md", "plan.tsv", "site-pages.tsv"]
    assert counts_of(out) == {"file_brief_public": 1, "file_plan": 1, "file_site_pages": 1, "items": 1}
    brief = item["files"]["brief-public.md"]
    assert brief == boss.get("/api/admin/clients/%s/brief-public" % cid).json()["text"]
    assert sha(brief) == svc.cloud_brief_sha(db, cid)
    cdir = tmp_path / "content" / "shop-ru"
    cdir.mkdir(parents=True)
    for name, body in item["files"].items():
        (cdir / name).write_bytes(body.encode("utf-8"))
    topics, notes = load_script("generate_articles").load_plan(cdir)
    assert topics and not notes
    assert all(t.ymyl == "нет" for t in topics)
    c = load_script("check_articles").load_client(cdir, [])
    assert c.plan and c.site_pages and set(c.plan_ymyl.values()) == {"нет"}
    plan = item["files"]["plan.tsv"]
    mark = [x for x in plan.split("\n") if x.startswith(ci.MARK_PREFIX)]
    assert mark == [ci.MARK_PREFIX + svc.approved_plan(db, cid)["plan_sha"]]


def test_plan_rows_equal_admin_generation_export(full, db):
    """Строки темы те же, что у выгрузки «Выгрузить для генерации»: один источник правил (generation_input)."""
    boss, cid = full
    item = item_of(run(db))
    view = boss.get("/api/admin/clients/%s/generation-input" % cid).json()
    ymyl = {x["key"]: "нет" for x in view["topics"]}
    r = boss.post("/api/admin/clients/%s/generation-input" % cid, json={"ymyl": ymyl, "plan_sha": view["plan_sha"]},
                  headers=H)
    assert r.status_code == 200, r.text
    admin_plan = zipfile.ZipFile(io.BytesIO(r.content)).read("content/shop-ru/plan.tsv").decode("utf-8")
    ours = [x for x in item["files"]["plan.tsv"].split("\n") if not x.startswith(ci.MARK_PREFIX)]
    assert "\n".join(ours) == admin_plan


def test_no_contacts_google_numbers_or_queries_in_output(full, db):
    text_ = stable_text(run(db))
    for secret in ("secret.person@example.org", "+7 912 345-67-89", "Иван Сидоров", "987654", "765432"):
        assert secret not in text_


def test_only_readback_confirms_delivery_and_repeat_is_idempotent(full, db, web):
    first = run(db)
    assert gen_state(web) == {"state": "waiting", "handed_at": None}
    manifest = manifest_of(item_of(first))
    assert item_of(run(db))  # срыв записи: файлы выданы заново, подтверждения нет
    assert gen_state(web)["state"] == "waiting"
    again = run(db, manifest)
    assert again["items"] == [] and counts_of(again) == {"unchanged": 1}
    [event] = db.scalars(select(PlatformAuditLog).where(PlatformAuditLog.action == svc.PLAN_SEEN)).all()
    assert event.object_id == str(full[1]) and event.actor_role == "system" and event.actor_user_id is None
    assert event.detail == {"plan_sha": svc.approved_plan(db, full[1])["plan_sha"]}
    status = gen_state(web)
    assert status["state"] == "handed" and status["handed_at"]
    logs = db.scalar(text("SELECT count(*) FROM platform_audit_log"))
    assert run(db, manifest)["items"] == []
    assert gen_state(web) == status and journal(db) == 1
    assert db.scalar(text("SELECT count(*) FROM platform_audit_log")) == logs


@pytest.mark.parametrize("missing", ["plan.tsv", "brief-public.md"])
def test_partial_manifest_is_not_confirmation_and_missing_file_invalidates_it(full, db, web, missing):
    first = item_of(run(db))
    partial = manifest_of(first, skip=(missing,))
    assert sorted(item_of(run(db, partial))["files"]) == [missing]
    assert gen_state(web)["state"] == "waiting"
    run(db, manifest_of(first))
    assert gen_state(web)["state"] == "handed"
    run(db, partial)
    run(db, partial)
    assert gen_state(web)["state"] == "waiting"
    assert len(db.scalars(select(PlatformAuditLog).where(PlatformAuditLog.action == svc.PLAN_MISSING)).all()) == 1
    run(db, manifest_of(first))
    assert gen_state(web)["state"] == "handed"


def test_new_site_pages_keep_confirmation_and_its_date(full, db, web):
    """Обновился только список страниц: план и бриф на месте, клиент не видит «ждет передачи» (приемка PR 1089, Д1)."""
    first = item_of(run(db))
    only_pages_missing = manifest_of(first, skip=("site-pages.tsv",))
    assert sorted(item_of(run(db, only_pages_missing))["files"]) == ["site-pages.tsv"]
    status = gen_state(web)  # первое подтверждение списка страниц не ждет (приемка PR 1256, Н4)
    assert status["state"] == "handed"
    for _ in range(2):
        assert sorted(item_of(run(db, only_pages_missing))["files"]) == ["site-pages.tsv"]
        assert gen_state(web) == status
    run(db, manifest_of(first))
    assert gen_state(web) == status
    actions = db.scalars(select(PlatformAuditLog.action).where(
        PlatformAuditLog.action.in_((svc.PLAN_SEEN, svc.PLAN_MISSING)))).all()
    assert actions == [svc.PLAN_SEEN]


def test_manual_file_or_other_clients_manifest_never_confirms_delivery(full, db, web):
    first = item_of(run(db))
    run(db, manifest_of(first).replace("shop-ru", "other-ru"))
    assert gen_state(web)["state"] == "waiting"
    run(db, manifest_of(first, skip=("plan.tsv",)) + "shop-ru\tplan.tsv\tmanual\n")
    assert gen_state(web)["state"] == "waiting"
    db.add(PlatformAuditLog(action=svc.PLAN_SEEN, actor_role="system", object_id="other",
                            detail={"plan_sha": svc.approved_plan(db, full[1])["plan_sha"]}))
    db.commit()
    assert gen_state(web)["state"] == "waiting"


def test_manual_export_is_still_visible_without_automatic_confirmation(full, db, web):
    boss, cid = full
    view = boss.get("/api/admin/clients/%s/generation-input" % cid).json()
    data = {"plan_sha": view["plan_sha"], "ymyl": {t["key"]: "нет" for t in view["topics"]}}
    response = boss.post("/api/admin/clients/%s/generation-input" % cid, json=data, headers=H)
    assert response.status_code == 200
    status = gen_state(web)
    assert status["state"] == "handed"
    run(db)
    assert gen_state(web) == status


def test_ymyl_change_keeps_confirmation_and_new_plan_needs_its_own(full, db, web):
    first = item_of(run(db))
    manifest = manifest_of(first)
    run(db, manifest)
    status = gen_state(web)
    assert status["state"] == "handed"
    give_ymyl(db, full[1], None)  # без явной категории действует «нет» (решение 1226): передача не отменяется
    out = run(db, manifest)
    assert not out["items"] and "plan_ymyl_missing" not in out["counts"]
    assert gen_state(web) == status
    row = db.scalar(select(Strategy).where(Strategy.client_id == full[1]))
    old, new = row.plan_sha, "a" * 64
    row.plan_sha = row.approved_sha = new
    db.commit()
    assert gen_state(web)["state"] == "waiting"
    # новый план лег в ech-content без промежуточной выдачи (его положил человек): подтверждается своим хешем
    run(db, manifest.replace(old, new))
    assert gen_state(web)["state"] == "handed"
    seen = db.scalars(select(PlatformAuditLog).where(PlatformAuditLog.action == svc.PLAN_SEEN)).all()
    assert sorted(e.detail["plan_sha"] for e in seen) == sorted([old, new])
    assert sorted(item_of(run(db, manifest))["files"]) == ["plan.tsv"]
    assert gen_state(web)["state"] == "waiting"


def test_failed_push_repeats_files_without_second_journal_row(full, db):
    run(db)
    again = run(db)  # манифест пуст: прошлая запись в ech-content не дошла
    assert item_of(again) and len(item_of(again)["files"]) == 3
    assert journal(db) == 1


def test_journal_row_and_platform_log_are_system(full, db):
    boss, cid = full
    run(db)
    row = db.scalar(select(BriefExport))
    assert (row.recipient, row.path, row.sha) == ("ech-content", "content/shop-ru/brief-public.md",
                                                  svc.cloud_brief_sha(db, cid))
    assert row.exported_by is None and row.approved_by is not None
    acts = db.execute(select(PlatformAuditLog.action, PlatformAuditLog.actor_role, PlatformAuditLog.actor_user_id,
                             PlatformAuditLog.detail)
                       .where(PlatformAuditLog.action.in_(("brief.export", "content_input.export")))).all()
    assert {a[0] for a in acts} == {"brief.export", "content_input.export"}
    assert all(a[1] == "system" and a[2] is None for a in acts)
    export_detail = [a[3] for a in acts if a[0] == "content_input.export"][0]
    assert export_detail == {"files": ["brief-public.md", "plan.tsv", "site-pages.tsv"]}


def test_only_changed_pages_are_given(full, db):
    first = item_of(run(db))
    row = db.scalar(select(SitePlan).where(SitePlan.client_id == full[1]))
    new = {"url": "https://shop.ru/new", "title": "Новая", "h1": "Н"}
    row.result = {**row.result, "pages": row.result["pages"] + [new]}
    flag_modified(row, "result")
    db.commit()
    out = item_of(run(db, manifest_of(first)))
    assert sorted(out["files"]) == ["site-pages.tsv"] and "https://shop.ru/new" in out["files"]["site-pages.tsv"]
    assert journal(db) == 1


def test_index_hold_marks_pages_and_goes_away(full, db):
    """Новые статьи стоят по доле страниц в индексе: очередь узнает об этом из первой строки списка страниц."""
    first = item_of(run(db))
    db.add(PageWatch(client_id=full[1], auto_state="held"))
    db.commit()
    held = item_of(run(db, manifest_of(first)))["files"]
    assert sorted(held) == ["site-pages.tsv"]
    assert held["site-pages.tsv"] == gen.HOLD_MARK + "\n" + first["files"]["site-pages.tsv"]
    db.get(PageWatch, full[1]).auto_state = None
    db.commit()
    after = {**first, "files": {**first["files"], **held}}
    assert item_of(run(db, manifest_of(after)))["files"] == {"site-pages.tsv": first["files"]["site-pages.tsv"]}


def test_post_formats_verdict_reaches_the_author(full, db, monkeypatch):
    first = item_of(run(db))
    monkeypatch.setattr(ci.post_results, "standings",
                        lambda _db, cid, _at: {"tg": {"chek": "more"}} if cid == full[1] else {})
    changed = item_of(run(db, manifest_of(first)))["files"]
    assert changed == {"site-pages.tsv": gen.FORMATS_MARK + "tg:chek:more\n" + first["files"]["site-pages.tsv"]}


def test_pages_people_find_are_named_without_numbers(full, db, monkeypatch):
    """Автор набора тем узнает адреса, а не числа: порядок, состав и день запуска о них не говорят."""
    cid = full[1]
    plan = db.scalar(select(SitePlan).where(SitePlan.client_id == cid))
    listed = ["https://shop.ru/ya", "https://shop.ru/b/", "https://shop.ru/врачи/анна-смирнова"]
    plan.result = {**plan.result, "pages": [{"url": u, "title": "Т", "h1": ""} for u in listed]}
    site = db.scalar(select(Site).where(Site.client_id == cid))
    site.metrika_counter_id = 111
    db.commit()
    plain = item_of(run(db))["files"]["site-pages.tsv"]
    assert "смирнова" not in plain and gen.FOUND_MARK not in plain
    put_closed(db, cid, ("shop.ru/b", 5), ("shop.ru/ya", 50), ("shop.ru/врачи/анна-смирнова", 90),
               ("shop.ru/net-v-spiske", 80))
    marks = "".join(gen.FOUND_MARK + u + "\n" for u in ("https://shop.ru/b/", "https://shop.ru/ya"))
    monkeypatch.setattr(ci, "now", lambda: datetime(2026, 12, 28, 9, tzinfo=UTC))
    assert item_of(run(db))["files"]["site-pages.tsv"] == marks + plain
    monkeypatch.setattr(ci, "now", lambda: datetime(2027, 3, 28, 9, tzinfo=UTC))  # окно давно не обновлялось
    assert item_of(run(db))["files"]["site-pages.tsv"] == plain


def test_kinds_of_articles_people_find_reach_the_author(full, db, monkeypatch):
    """Автору уходит слово о видах статей; числа вывода остаются на сервере, запрет писать стоит первой строкой."""
    plain = item_of(run(db))["files"]["site-pages.tsv"]
    asked = []

    def works(_db, client_id, today):
        asked.append((client_id, today))
        return {"status": "ok", "articles": 64, "need": 20, "more": ["price"], "less": ["learn", "general"]}

    monkeypatch.setattr(ci.article_review, "works", works)
    monkeypatch.setattr(ci, "now", lambda: datetime(2026, 12, 30, 9, tzinfo=UTC))
    line = "# article_traits=чаще: цена в заголовке; реже: намерение обучение, источник Общая тема\n"
    assert item_of(run(db))["files"]["site-pages.tsv"] == line + plain
    assert asked == [(full[1], date(2026, 12, 30))]
    db.add(PageWatch(client_id=full[1], auto_state="held"))
    db.commit()
    assert item_of(run(db))["files"]["site-pages.tsv"] == gen.HOLD_MARK + "\n" + line + plain


@pytest.mark.parametrize("read, code", [("found_pages", "found_error"), ("works", "works_error")])
def test_failed_conclusions_do_not_stop_the_input(full, db, monkeypatch, read, code):
    first = item_of(run(db))

    monkeypatch.setattr(ci.article_review, read, lambda db_, *_a: db_.execute(text("SELECT 1/0")))
    out = run(db)
    assert (item_of(out)["files"], out["counts"][code]) == (first["files"], 1)


def test_page_mark_names_one_address_of_the_list():
    long = "https://shop.ru/" + "kuhni/" * 50 + "a"  # такой адрес поле темы не примет
    pages = [(u, "", "") for u in ("https://www.shop.ru/b/", "http://shop.ru/a", "https://shop.ru/a?page=2", long,
                                   "https://shop.ru/i.php?x=1", "https://shop.ru/i.php?x=2", "https://shop.ru/one?x=1",
                                   "https://shop.ru/%d0%b0", "https://shop.ru/%D0%B0")]

    def marked(pages, *found):
        lines = gen.site_pages_tsv(pages, frozenset(), found=list(found)).split("\n")
        return [x.removeprefix(gen.FOUND_MARK) for x in lines if x.startswith(gen.FOUND_MARK)]

    # под «i.php» разные страницы: чьи это визиты, неизвестно
    assert marked(pages, "shop.ru/one", "shop.ru/i.php", "shop.ru/b", "shop.ru/a", "shop.ru/net", "shop.ru/а",
                  long.removeprefix("https://")) == [
        "http://shop.ru/a", "https://shop.ru/%d0%b0", "https://shop.ru/one?x=1", "https://www.shop.ru/b/"]
    many = [("https://shop.ru/%02d" % i, "", "") for i in range(25)]
    assert marked(many, *["shop.ru/%02d" % i for i in reversed(range(25))]) == [
        "https://shop.ru/%02d" % i for i in range(5, 25)]  # двадцать самых заметных, а стоят по алфавиту
    held = gen.site_pages_tsv(pages, frozenset(), hold=True, found=["shop.ru/a"])
    assert held.startswith(gen.HOLD_MARK + "\n" + gen.FOUND_MARK)  # запрет очередь ищет только в первой строке


def test_dzen_client_gets_long_post_mark(full, db):
    """Дзен берет посты из Telegram клиента: автор узнает об этом из списка страниц. Анонсы выключены: отметки нет."""
    plain = item_of(run(db))["files"]["site-pages.tsv"]
    client = db.get(Client, full[1])
    client.dzen_url = "https://dzen.ru/acme"
    db.commit()
    assert item_of(run(db))["files"]["site-pages.tsv"] == plain
    crosspost.grant(db, client.id, "tg", "-1001234567890", user_id=None, now=now())
    db.commit()
    assert item_of(run(db))["files"]["site-pages.tsv"] == gen.LONG_MARK + "\n" + plain
    db.add(PageWatch(client_id=client.id, auto_state="held"))
    db.commit()
    assert item_of(run(db))["files"]["site-pages.tsv"] == gen.HOLD_MARK + "\n" + gen.LONG_MARK + "\n" + plain
    accepted = DzenSetup(client_id=client.id, host=dzen_setup.host_of(db, client.id), feed_status="accepted",
                         feed_status_at=now())
    db.add(accepted)  # Дзен берет статьи лентой: длинный пост ради него не нужен
    db.commit()
    assert item_of(run(db))["files"]["site-pages.tsv"] == gen.HOLD_MARK + "\n" + plain
    db.delete(accepted)
    db.commit()
    assert gen.LONG_MARK in item_of(run(db))["files"]["site-pages.tsv"]
    client.dzen_url = None
    db.commit()
    assert item_of(run(db))["files"]["site-pages.tsv"] == gen.HOLD_MARK + "\n" + plain


def test_month_cap_mark_follows_the_cap_of_import(full, db):
    """Автор ставит даты в пределах потолка месяца: канал и ручная выгрузка называют то же число, что у импорта."""
    first = item_of(run(db))
    client = db.get(Client, full[1])
    db.add(Client(name="Другой", slug="other-ru", strategy_month_override=7,
                  strategy_month_override_reason="чужой потолок", strategy_month_override_at=now()))
    for cap in (30, 12):
        client.strategy_month_override, client.strategy_month_override_reason = cap, "тест потолка"
        client.strategy_month_override_at, client.strategy_month_override_legacy = now(), False
        db.commit()
        pages = item_of(run(db, manifest_of(first)))["files"]["site-pages.tsv"]
        assert pages.split("\n").count(gen.MONTH_CAP_MARK + str(cap)) == 1 and pages.count(gen.MONTH_CAP_MARK) == 1
        boss, url = full[0], "/api/admin/clients/%s/generation-input" % full[1]
        view = boss.get(url).json()
        r = boss.post(url, json={"ymyl": {}, "plan_sha": view["plan_sha"]}, headers=H)
        by_hand = zipfile.ZipFile(io.BytesIO(r.content)).read("content/shop-ru/site-pages.tsv").decode("utf-8")
        assert gen.MONTH_CAP_MARK + str(cap) in by_hand.split("\n")
    assert gen.MONTH_CAP_MARK not in gen.site_pages_tsv([("https://a.ru/", "А", "А")], frozenset())  # потолка нет


def test_link_trial_mark_names_no_pages(full, db):
    """Идет проверка ссылок: автор ссылается только на главную. Адреса групп это данные Google, в файл они не идут."""
    first = item_of(run(db))
    trial = PageTrial(client_id=full[1], kind="links", status="running", started_at=now(), apply_until=now(),
                      pages=[{"url": "https://shop.ru/unread", "arm": "control", "pair": 0, "read": None}])
    db.add(trial)
    db.commit()
    boss, url = full[0], "/api/admin/clients/%s/generation-input" % full[1]
    view = boss.get(url).json()
    r = boss.post(url, json={"ymyl": {x["key"]: "нет" for x in view["topics"]}, "plan_sha": view["plan_sha"]},
                  headers=H)
    by_hand = zipfile.ZipFile(io.BytesIO(r.content)).read("content/shop-ru/site-pages.tsv").decode("utf-8")
    assert by_hand.startswith(gen.LINKS_HOME_MARK + "\n")  # ручная выгрузка говорит то же
    changed = item_of(run(db, manifest_of(first)))["files"]
    assert changed == {"site-pages.tsv": gen.LINKS_HOME_MARK + "\n" + first["files"]["site-pages.tsv"]}
    trial.status, trial.finished_at = "stopped", now()
    db.commit()
    assert item_of(run(db))["files"]["site-pages.tsv"] == first["files"]["site-pages.tsv"]


def test_index_hold_does_not_wait_for_brief_approval(full, db):
    """Бриф меняют, прежний план лежит в ech-content: отметка о запрете и ее снятие доходят, бриф не выдается."""
    first = item_of(run(db))
    db.get(Brief, full[1]).approved_sha = None
    db.add(PageWatch(client_id=full[1], auto_state="held"))
    db.commit()
    assert run(db)["items"] == []  # файлов у клиента еще нет: до одобрения не выдаем и список страниц
    held = item_of(run(db, manifest_of(first)))["files"]
    assert held == {"site-pages.tsv": gen.HOLD_MARK + "\n" + first["files"]["site-pages.tsv"]}
    after = {**first, "files": {**first["files"], **held}}
    assert run(db, manifest_of(after))["items"] == []
    db.get(PageWatch, full[1]).auto_state = None
    db.commit()
    assert item_of(run(db, manifest_of(after)))["files"] == {"site-pages.tsv": first["files"]["site-pages.tsv"]}
    db.get(Client, full[1]).status = "suspended"
    db.commit()
    # обслуживание остановлено: из файлов только пометка для очереди (#1856), ни брифа, ни страниц
    assert item_of(run(db, manifest_of(after)))["files"] == {ci.IMPROVE: ci.improve_text([], off=True)}


def test_new_approved_brief_gives_new_brief_and_second_journal_row(full, db):
    boss, cid = full
    first = item_of(run(db))
    row = db.get(Brief, cid)
    row.data = {**row.data, "experience": "Работаем с 2015 года"}
    db.commit()
    # без повторного одобрения бриф не уходит
    v = boss.get("/api/admin/clients/%s/brief-public" % cid).json()
    out = run(db, manifest_of(first))
    assert out["items"] == [] and blocked_n(out) == 1
    approve(boss, cid, v["full_sha"])
    out = item_of(run(db, manifest_of(first)))
    assert "brief-public.md" in out["files"] and sha(out["files"]["brief-public.md"]) == v["full_sha"]
    assert journal(db) == 2


def test_brief_change_with_marked_plan_in_repo_counts_stale_plan(full, db):
    """Н2 приемки: после смены брифа прежний план с отметкой лежит рядом с новым брифом: счетчик, не молчание."""
    boss, cid = full
    first = item_of(run(db))
    row = db.get(Brief, cid)
    row.data = {**row.data, "experience": "Работаем с 2015 года"}
    db.commit()
    v = boss.get("/api/admin/clients/%s/brief-public" % cid).json()
    approve(boss, cid, v["full_sha"])
    out = run(db, manifest_of(first))
    assert "brief-public.md" in item_of(out)["files"] and "plan.tsv" not in item_of(out)["files"]
    assert out["counts"]["plan_stale_brief"] == 1
    # ручной план этот счетчик не поднимает: человек отвечает за него сам
    out = run(db, manifest_of(first, skip=("plan.tsv",)) + "shop-ru\tplan.tsv\tmanual\n")
    assert "plan_stale_brief" not in out["counts"]


# ---------- пределы размера: один большой клиент не рушит ответ ----------

def test_too_large_pages_skip_client_before_journal(full, db, monkeypatch):
    monkeypatch.setattr(ci, "MAX_FILE_BYTES", 10)
    out = run(db)
    assert out["items"] == [] and counts_of(out) == {"too_large": 1}
    assert journal(db) == 0  # бриф за пределы не ушел и в журнал не записан


def test_too_large_brief_skips_client_but_journal_is_kept(full, db, monkeypatch):
    real = ci._size
    monkeypatch.setattr(ci, "_size", lambda t: ci.MAX_FILE_BYTES + 1 if t.startswith("# Облачный бриф") else real(t))
    out = run(db)
    assert out["items"] == [] and counts_of(out) == {"too_large": 1}
    assert journal(db) == 1  # запись консервативна: копия могла уйти


def test_brief_race_refusal_goes_to_blocked_without_reason_name(full, db, monkeypatch):
    def refuse(*a, **k):
        raise brief_mod.BriefError("deletion_pending")

    monkeypatch.setattr(brief_mod, "export_public", refuse)
    out = run(db)
    assert out["items"] == [] and counts_of(out) == {"blocked": 1}


def test_total_limit_defers_rest_without_journal(full, db, monkeypatch):
    monkeypatch.setattr(ci, "MAX_TOTAL_BYTES", 0)
    out = run(db)
    assert out["items"] == [] and counts_of(out) == {"deferred_size": 1} and journal(db) == 0
    monkeypatch.undo()
    assert item_of(run(db))["slug"] == "shop-ru"  # следующий запуск выдает


# ---------- plan.tsv: человек, ручной файл, отметка ----------

def test_plan_without_named_ymyl_is_given_with_defaults(web, db, gw, monkeypatch):
    boss, cid = ready(web, db, gw, monkeypatch)  # ymyl в карточках нет
    out = run(db)
    assert sorted(item_of(out)["files"]) == ["brief-public.md", "plan.tsv", "site-pages.tsv"]
    rows = [x for x in item_of(out)["files"]["plan.tsv"].splitlines() if not x.startswith("#")]
    assert [x.split("\t")[7] for x in rows] == ["нет", "нет"]


def test_partial_plan_gives_only_eligible_new_topics(web, db, gw, monkeypatch):
    from test_strategy_api import t
    from test_strategy_steps import steps, view

    boss, cid = ready(web, db, gw, monkeypatch, t("кухонный уголок", demand=3000),
                      t("шкаф купе на заказ", asset="таблица"), t("столы", asset="таблица"), t("диваны с доставкой"))
    out = run(db)
    item = item_of(out)
    plan = item["files"]["plan.tsv"]
    assert "кухонный уголок" in plan and "шкаф купе" not in plan and "столы" not in plan and "диваны" not in plan
    assert out["counts"]["plan_topics_dropped"] == 1  # один частичный план, а не число отсеянных тем
    step = steps(view(boss, cid))["ymyl"]
    assert not step["done"] and step["code"] == "topics_dropped" and step["action"] == "topics_input"
    assert "готова только часть плана. Тем готово к передаче: 1." in step["text"]
    assert "Отсеяно 2 из 3 новых тем плана" in step["text"]
    repeated = run(db, manifest_of(item))
    assert not repeated["items"] and "plan_topics_dropped" not in repeated["counts"]
    # решение 1256, п. (3): клиент видит «передан», исправление набора остается за командой
    assert gen_state(web)["state"] == "handed"
    assert steps(view(boss, cid))["ymyl"]["code"] == "topics_dropped"


def test_legacy_card_preserves_explicit_sensitive_ymyl(web, db, gw, monkeypatch):
    boss, cid = ready(web, db, gw, monkeypatch)
    give_ymyl(db, cid, "медицина")
    out = run(db)
    rows = [x for x in item_of(out)["files"]["plan.tsv"].splitlines() if not x.startswith("#")]
    assert rows and all(x.split("\t")[7] == "медицина" for x in rows)


def test_manual_plan_file_is_never_overwritten(full, db):
    first = item_of(run(db))
    lines = manifest_of(first, skip=("plan.tsv",)) + "shop-ru\tplan.tsv\tmanual\n"
    out = run(db, lines)
    assert out["items"] == [] and out["counts"]["plan_manual"] == 1


def test_same_plan_keeps_human_edits_and_new_plan_replaces(full, db):
    boss, cid = full
    first = item_of(run(db))
    assert run(db, manifest_of(first))["items"] == []
    # новая согласованная версия плана: другой plan_sha, файл заменяется
    plan = svc.approved_plan(db, cid)
    row = db.scalar(select(Strategy).where(Strategy.client_id == cid).order_by(Strategy.version.desc()).limit(1))
    row.plan_sha = row.approved_sha = "f" * 64
    db.commit()
    assert svc.approved_plan(db, cid)["plan_sha"] != plan["plan_sha"]
    out = item_of(run(db, manifest_of(first)))
    assert out is not None and sorted(out["files"]) == ["plan.tsv"]
    assert ci.MARK_PREFIX + "f" * 64 in out["files"]["plan.tsv"]


def test_plan_of_other_brief_is_not_given(full, db):
    boss, cid = full
    row = db.get(Brief, cid)
    row.data = {**row.data, "experience": "Новая версия брифа"}
    db.commit()
    v = boss.get("/api/admin/clients/%s/brief-public" % cid).json()
    approve(boss, cid, v["full_sha"])
    out = run(db)
    assert sorted(item_of(out)["files"]) == ["brief-public.md", "site-pages.tsv"]
    assert out["counts"]["plan_brief_changed"] == 1


# ---------- отказы ----------

def blocked_n(out):
    """Отказанные клиенты без фонового клиента владельца платформы (у него нет сайта); причины в ответ не идут."""
    return out["counts"].get("blocked", 0) - 1


def test_brief_not_approved_gives_nothing(web, db, gw, monkeypatch):
    ready(web, db, gw, monkeypatch, with_brief=False)
    out = run(db)
    assert out["items"] == [] and blocked_n(out) == 1
    assert journal(db) == 0


def test_no_pages_gives_nothing_and_no_journal(full, db):
    db.execute(text("DELETE FROM site_plan WHERE client_id = :c"), {"c": full[1]})
    db.commit()
    out = run(db)
    assert out["items"] == [] and out["counts"]["no_pages"] == 1 and journal(db) == 0


def test_random_slug_without_usable_name_gives_nothing(web, db, gw, monkeypatch):
    """Решение 825: случайный slug заменяется читаемым из адреса сайта; отказ только когда имя не назначить."""
    ready(web, db, gw, monkeypatch, rename="random")
    out = run(db)
    assert out["items"] == [] and blocked_n(out) == 1 and journal(db) == 0


def test_random_slug_is_replaced_by_readable_one_before_first_delivery(web, db, gw, monkeypatch):
    """Приемка PR 829: иначе канал выложил бы папку c-xxxxxxxx и закрепил ее навсегда (журнал брифа с этим путем)."""
    boss, cid = ready(web, db, gw, monkeypatch, rename=None)
    db.execute(text("UPDATE client SET slug = 'c-0000abcd' WHERE id = :i"), {"i": cid})
    db.commit()
    out = run(db)
    assert [i["slug"] for i in out["items"]] == ["shop"] and journal(db) == 1
    db.expire_all()
    assert db.get(Client, cid).slug == "shop"
    row = db.execute(text("SELECT detail FROM platform_audit_log WHERE action = 'client.slug'")).scalars().all()
    assert any(d["new"] == "shop" and d["source"] == "auto" for d in row)
    # повтор по манифесту с новой папкой ничего не выдает
    assert run(db, manifest_of(out["items"][0]))["items"] == []


def test_name_lost_between_preview_and_assign_gives_nothing(web, db, gw, monkeypatch):
    """Приемка PR 829, Ж1: просмотр видел свободное имя, а назначить его не вышло: под c-xxxxxxxx не выдаем."""
    boss, cid = ready(web, db, gw, monkeypatch, rename=None)
    db.execute(text("UPDATE client SET slug = 'c-0000abcd' WHERE id = :i"), {"i": cid})
    db.commit()
    monkeypatch.setattr(ci.client_slug, "auto_assign", lambda *a, **k: None)
    out = run(db)
    assert out["items"] == [] and blocked_n(out) == 1 and journal(db) == 0


def test_name_assigned_by_parallel_request_is_used(full, db, monkeypatch):
    """Параллельный запрос назначил имя и выгрузил бриф: канал отдает файлы под новым именем, а не под старым."""
    boss, cid = full
    db.execute(text("UPDATE client SET slug = 'c-0000abcd' WHERE id = :i"), {"i": cid})
    db.commit()
    real = ci.client_slug.auto_assign

    def raced(session, client_id, **kw):
        if client_id == cid:
            with session_factory()() as other:
                real(other, cid)
                brief_mod.export_public(other, cid, svc.cloud_brief_sha(other, cid), None, ci.RECIPIENT)
                other.commit()
        return real(session, client_id, **kw)

    monkeypatch.setattr(ci.client_slug, "auto_assign", raced)
    with session_factory()() as session:
        out = ci.build(session, {})
    assert [i["slug"] for i in out["items"]] == ["shop"]


def test_folder_already_in_ech_content_is_not_taken_over(web, db, gw, monkeypatch):
    """Приемка PR 829, Ж2: папка content/shop лежит без клиента на сервере: имя shop не назначается поверх нее."""
    boss, cid = ready(web, db, gw, monkeypatch, rename=None)
    db.execute(text("UPDATE client SET slug = 'c-0000abcd' WHERE id = :i"), {"i": cid})
    db.commit()
    out = run(db, "shop\tbrief-public.md\t%s\n" % ("a" * 64))
    assert [i["slug"] for i in out["items"]] == ["shop-2"]
    assert db.get(Client, cid).slug == "shop-2"
    assert run(db, manifest_of(out["items"][0]) + "shop\tbrief-public.md\t%s\n" % ("a" * 64))["items"] == []


def test_all_names_taken_by_folders_gives_nothing(web, db, gw, monkeypatch):
    boss, cid = ready(web, db, gw, monkeypatch, rename=None)
    db.execute(text("UPDATE client SET slug = 'c-0000abcd' WHERE id = :i"), {"i": cid})
    db.commit()
    taken = "".join("%s\tbrief-public.md\t%s\n" % (n, "a" * 64) for n in ci.client_slug.candidates("shop"))
    out = run(db, taken)
    assert out["items"] == [] and blocked_n(out) == 1 and journal(db) == 0
    assert db.get(Client, cid).slug == "c-0000abcd"


FOREIGN = "shop\tbrief-public.md\t%s\nshop\tsite-pages.tsv\t%s\n" % ("a" * 64, "b" * 64)


def taken_events(db):
    db.expire_all()
    return [e.detail for e in db.scalars(select(PlatformAuditLog).where(PlatformAuditLog.action == ci.FOLDER_TAKEN))]


def test_name_from_site_save_moves_off_foreign_folder(web, db, gw, monkeypatch):
    """#1893: имя shop назначено при сохранении сайта, а content/shop лежит от другого: канал берет следующее имя."""
    boss, cid = ready(web, db, gw, monkeypatch, rename=None)
    assert db.get(Client, cid).slug == "shop"
    out = run(db, FOREIGN)
    assert [i["slug"] for i in out["items"]] == ["shop-2"] and db.get(Client, cid).slug == "shop-2"
    assert "folder_taken" not in out["counts"] and taken_events(db) == []
    assert db.scalar(select(BriefExport.path)) == "content/shop-2/brief-public.md"
    assert run(db, FOREIGN + manifest_of(out["items"][0]))["items"] == []


@pytest.mark.parametrize("why", ["by_hand", "admin_export", "all_taken", "plan_only"])
def test_foreign_folder_without_new_name_gives_nothing(web, db, gw, monkeypatch, why):
    """Имя выбрал человек, к имени привязана выгрузка архива или свободных имен нет: выдачи нет, причина в журнале."""
    boss, cid = ready(web, db, gw, monkeypatch, rename=None)
    have = FOREIGN
    if why == "all_taken":
        have = "".join("%s\tbrief-public.md\t%s\n" % (n, "a" * 64) for n in ci.client_slug.candidates("shop"))
    elif why == "admin_export":  # архив скачали, но в папке лежит не он
        brief_mod.export_public(db, cid, svc.cloud_brief_sha(db, cid), None, ci.RECIPIENT)
        db.commit()
    else:
        db.execute(text("UPDATE platform_audit_log SET detail = detail || '{\"source\": \"admin\"}'"
                        " WHERE action = 'client.slug'"))
        db.commit()
        if why == "plan_only":
            have = "shop\tplan.tsv\tmanual\n"
    before = journal(db)
    for _ in range(2):
        out = run(db, have)
        assert out["items"] == [] and out["counts"]["folder_taken"] == 1
    assert db.get(Client, cid).slug == "shop" and journal(db) == before
    assert taken_events(db) == [{"slug": "shop"}]
    assert run(db)["items"][0]["slug"] == "shop"  # чужую папку убрали: выдача идет


def test_folder_with_clients_own_brief_is_his(web, db, gw, monkeypatch):
    """Архив из админки положил в ech-content человек: бриф в папке из журнала этого клиента, канал продолжает."""
    boss, cid = ready(web, db, gw, monkeypatch, rename=None)
    sha_ = svc.cloud_brief_sha(db, cid)
    brief_mod.export_public(db, cid, sha_, None, ci.RECIPIENT)
    db.commit()
    out = run(db, "shop\tbrief-public.md\t%s\n" % sha_)
    assert sorted(item_of(out, "shop")["files"]) == ["plan.tsv", "site-pages.tsv"]


def test_other_clients_exports_do_not_make_folder_own(web, db, gw, monkeypatch):
    """Выдача и бриф другого клиента папку этому клиенту не открывают."""
    boss, cid = ready(web, db, gw, monkeypatch, rename=None)
    other = Client(name="Другой", slug="other-ru")
    db.add(other)
    db.flush()
    ci.access.audit(db, None, ci.EXPORT, other.id, files=["brief-public.md"])
    db.add(BriefExport(client_id=other.id, client_ref=str(other.id), sha="a" * 64, schema_version=1, fields=[],
                       recipient=ci.RECIPIENT, path="content/shop/brief-public.md", approved_at=datetime.now(UTC),
                       exported_at=datetime.now(UTC)))
    db.commit()
    assert [i["slug"] for i in run(db, FOREIGN)["items"]] == ["shop-2"]


@pytest.mark.parametrize("failed", [False, True])
def test_rename_during_delivery_waits_for_next_run(web, db, gw, monkeypatch, failed):
    """Имя сменили, пока собирался план: ни файлов, ни записей под ним, папку нового имени сверит следующий запуск."""
    boss, cid = ready(web, db, gw, monkeypatch, rename=None)
    real = ci._next_plan  # noqa: SLF001

    def raced(session, client_id):
        with session_factory()() as other:
            ci.client_slug.rename(other, cid, "victim")
            other.commit()
        if failed:
            session.rollback()  # сбой сборки плана: объекты сессии перечитываются
        return real(session, client_id)

    with monkeypatch.context() as m:
        m.setattr(ci, "_next_plan", raced)
        out = run(db)
    assert out["items"] == [] and blocked_n(out) == 1 and journal(db) == 0
    assert db.scalar(select(PlatformAuditLog.id).where(PlatformAuditLog.action == ci.EXPORT)) is None
    assert item_of(run(db, FOREIGN.replace("shop", "victim")), "victim") is None
    assert item_of(run(db), "victim")


@pytest.mark.parametrize("code", ["not_approved_brief", "service_hold"])
def test_skipped_client_does_not_write_to_foreign_folder(web, db, gw, monkeypatch, code):
    """Второй проход (обновление страниц, отзыв запросов и заданий) в чужую папку тоже не пишет, а в свою пишет."""
    boss, cid = ready(web, db, gw, monkeypatch, rename=None)
    monkeypatch.setattr(ci.tin, "preview", lambda db, client: {"blocked": {"code": code}})
    have = FOREIGN + "shop\tqueries-yandex.tsv\t%s\nshop\timprove-tasks.json\t%s\n" % ("c" * 64, "d" * 64)
    assert run(db, have)["items"] == []
    ci.access.audit(db, None, ci.EXPORT, cid, files=["site-pages.tsv"])
    db.commit()
    assert item_of(run(db, have), "shop")


@pytest.mark.parametrize("why", ["bound", "no_pages"])
def test_slug_check_does_not_keep_client_row_locked(web, db, gw, monkeypatch, why):
    """Приемка PR 829, Н1: случайный slug с привязкой или без страниц не держит FOR UPDATE до следующего клиента."""
    boss, cid = ready(web, db, gw, monkeypatch, rename=None)
    assert item_of(run(db), "shop")
    db.execute(text("UPDATE client SET slug = 'c-0000abcd' WHERE id = :i"), {"i": cid})
    db.commit()
    real, seen = ci.gen.site_pages, []

    def pages(session, client_id):
        with session.get_bind().connect() as other:
            other.execute(text("SELECT id FROM client WHERE id = :i FOR UPDATE NOWAIT"), {"i": client_id})
            other.rollback()
        seen.append(client_id)
        return real(session, client_id) if why == "bound" else []

    monkeypatch.setattr(ci.gen, "site_pages", pages)
    run(db)
    assert cid in seen


def test_random_slug_with_bindings_is_not_renamed_and_delivered_under_it(web, db, gw, monkeypatch):
    """Случайный slug с привязкой (журнал брифа с его путем) остается папкой клиента: имя уже не меняется."""
    boss, cid = ready(web, db, gw, monkeypatch, rename=None)
    assert item_of(run(db), "shop")["slug"] == "shop"
    db.execute(text("UPDATE client SET slug = 'c-0000abcd' WHERE id = :i"), {"i": cid})
    db.commit()
    out = run(db)  # журнал брифа уже есть: blocker, auto_assign ничего не меняет
    db.expire_all()
    assert db.get(Client, cid).slug == "c-0000abcd"
    assert [i["slug"] for i in out["items"]] == ["c-0000abcd"]
    assert sorted(out["items"][0]["files"]) == ["brief-public.md", "plan.tsv", "site-pages.tsv"]


def test_public_client_echo_ai_gives_nothing(full, db, monkeypatch):
    monkeypatch.setattr(brief_mod, "PUBLIC_REPO_CLIENTS", frozenset({"echo-ai", "shop-ru"}))
    out = run(db)
    assert out["items"] == [] and blocked_n(out) == 1 and journal(db) == 0


@pytest.mark.parametrize("state", ["suspended", "closed", "deleted"])
def test_service_hold_gives_nothing(full, db, state):
    db.execute(text("UPDATE client SET status = :s WHERE id = :i"), {"s": state, "i": full[1]})
    db.commit()
    out = run(db)
    assert out["items"] == [] and blocked_n(out) == 1 and journal(db) == 0


def test_deletion_request_gives_nothing(full, db):
    db.add(DeletionRequest(client_id=full[1], client_ref=str(full[1]), status="new"))
    db.commit()
    out = run(db)
    assert out["items"] == [] and blocked_n(out) == 1 and journal(db) == 0


def stop_client(db, cid, state):
    if state == "deletion":
        db.add(DeletionRequest(client_id=cid, client_ref=str(cid), status="new"))
    else:
        db.execute(text("UPDATE client SET status = :s WHERE id = :i"), {"s": state, "i": cid})
    db.commit()


def resume_client(db, cid, state):
    if state == "deletion":
        db.execute(text("UPDATE deletion_request SET status = 'withdrawn' WHERE client_id = :i"), {"i": cid})
    else:
        db.execute(text("UPDATE client SET status = 'active' WHERE id = :i"), {"i": cid})
    db.commit()


@pytest.mark.parametrize("state", ["suspended", "closed", "deletion", "unpaid"])
def test_stopped_client_gets_off_mark_until_resumed(full, db, tmp_path, monkeypatch, state):
    """#1856: очередь статей и замер Вордстата узнают об остановке и о возвращении из файла в ech-content."""
    have = manifest_of(item_of(run(db)))  # файла заданий у клиента еще не было
    if state == "unpaid":
        monkeypatch.setenv("ECHO_PAID_ACCESS", "enforce")
    else:
        stop_client(db, full[1], state)
    out = run(db, have)
    files = item_of(out)["files"]
    assert files == {ci.IMPROVE: ci.improve_text([], off=True)}
    assert counts_of(out) == {"blocked": 1, "file_improve_tasks": 1, "items": 1}  # причина в публичный журнал не идет
    wk = load_script("wordstat_keys")
    assert wk.OFF_FILE == ci.IMPROVE
    (tmp_path / ci.IMPROVE).write_text(files[ci.IMPROVE], encoding="utf-8")
    assert wk.service_off(tmp_path)
    have += "shop-ru\t%s\t%s\n" % (ci.IMPROVE, sha(files[ci.IMPROVE]))
    assert run(db, have)["items"] == []  # повтор ничего не шлет
    if state == "unpaid":
        monkeypatch.delenv("ECHO_PAID_ACCESS")
    else:
        resume_client(db, full[1], state)
    back = item_of(run(db, have))["files"]
    assert back[ci.IMPROVE] == ci.improve_text([])
    (tmp_path / ci.IMPROVE).write_text(back[ci.IMPROVE], encoding="utf-8")
    assert not wk.service_off(tmp_path)


def test_off_mark_goes_away_even_if_title_tasks_fail(full, db, monkeypatch):
    have = manifest_of(item_of(run(db)))
    real = ci.page_improve.tasks
    monkeypatch.setattr(ci.page_improve, "tasks", lambda *a: 1 / 0)
    assert run(db, have + "shop-ru\t%s\t%s\n" % (ci.IMPROVE, "a" * 64))["items"] == []  # без пометки файл не трогаем
    monkeypatch.setattr(ci.page_improve, "tasks", real)
    stop_client(db, full[1], "suspended")
    have += "shop-ru\t%s\t%s\n" % (ci.IMPROVE, sha(item_of(run(db, have))["files"][ci.IMPROVE]))
    resume_client(db, full[1], "suspended")
    monkeypatch.setattr(ci.page_improve, "tasks", lambda *a: 1 / 0)
    assert item_of(run(db, have))["files"] == {ci.IMPROVE: ci.improve_text([])}


def test_client_being_erased_is_off(full, db):
    """Заявка исполняется: статус клиента еще не сменился, а выгрузка уже закрыта (решение 79)."""
    have = manifest_of(item_of(run(db)))
    db.add(DeletionRequest(client_id=full[1], client_ref=str(full[1]), status="done", executed_at=now()))
    db.commit()
    assert item_of(run(db, have))["files"] == {ci.IMPROVE: ci.improve_text([], off=True)}


def test_stopped_client_without_folder_gets_no_folder(full, db):
    stop_client(db, full[1], "suspended")
    assert run(db)["items"] == []


def test_waiting_brief_is_not_off(full, db):
    have = manifest_of(item_of(run(db)))
    row = db.get(Brief, full[1])
    row.approved_sha = None
    db.commit()
    assert run(db, have)["items"] == []


def test_pii_in_brief_gives_nothing(full, db):
    row = db.get(Brief, full[1])
    row.data = {**row.data, "experience": "Звоните +7 912 345-67-89"}
    db.commit()
    out = run(db)
    assert out["items"] == [] and blocked_n(out) == 1 and journal(db) == 0


# ---------- изоляция и разбор манифеста ----------

def test_manifest_of_other_slug_does_not_affect_client(full, db):
    out = run(db, "other\tbrief-public.md\t%s\n" % ("a" * 64))
    assert sorted(item_of(out)["files"]) == ["brief-public.md", "plan.tsv", "site-pages.tsv"]


def test_two_clients_files_do_not_mix(web, db, gw, monkeypatch):
    boss, cid = ready(web, db, gw, monkeypatch)
    give_ymyl(db, cid)
    other = Client(name="Другой", slug="other-ru")
    db.add(other)
    db.commit()
    out = run(db)
    assert [i["slug"] for i in out["items"]] == ["shop-ru"]
    assert out["counts"]["blocked"] == 2 and "clients" not in out["counts"]


# ---------- сбой у одного клиента ----------

def add_client(db, slug="other-ru"):
    """Второй клиент, в проходе раньше shop-ru."""
    row = Client(name="Другой", slug=slug)
    db.add(row)
    db.commit()
    return row.id


def fail_for(monkeypatch, owner, name, cid, how=lambda db: 1 / 0):
    """Вызов owner.name(db, клиент или его номер, ...) у клиента cid падает, у остальных работает."""
    real = getattr(owner, name)

    def call(db, client, *a, **k):
        return how(db) if getattr(client, "id", client) == cid else real(db, client, *a, **k)

    monkeypatch.setattr(owner, name, call)


@pytest.mark.parametrize("how", [lambda db: 1 / 0, lambda db: db.execute(text("SELECT 1 / 0"))], ids=["code", "sql"])
def test_failed_client_does_not_stop_the_rest(full, db, monkeypatch, caplog, how):
    cid = add_client(db)
    fail_for(monkeypatch, ci.tin, "preview", cid, how)
    out = run(db)
    assert sorted(item_of(out)["files"]) == ["brief-public.md", "plan.tsv", "site-pages.tsv"] and journal(db) == 1
    assert out["counts"]["client_error"] == 1 and ci.COUNT_KEY.fullmatch("client_error")
    assert str(cid) in caplog.text and "content_input.py:" in caplog.text
    assert "Другой" not in caplog.text and "SELECT" not in caplog.text


def test_failure_before_commit_leaves_no_files_and_no_journal(full, db, monkeypatch):
    """Упал последний шаг: ни файлов, ни записи о выгрузке брифа; следующий запуск выдает все."""
    with monkeypatch.context() as m:
        fail_for(m, ci, "_record_transfer", full[1])
        out = run(db)
    assert out["items"] == [] and counts_of(out)["client_error"] == 1 and "items" not in out["counts"]
    assert journal(db) == 0
    assert db.scalar(select(PlatformAuditLog.id).where(PlatformAuditLog.action == ci.EXPORT)) is None
    out = run(db)
    assert item_of(out) and "client_error" not in out["counts"] and journal(db) == 1


def test_failed_client_still_gets_old_queries_withdrawn(full, db, monkeypatch):
    have = manifest_of(item_of(run(db))) + "shop-ru\tqueries-yandex.tsv\t%s\n" % ("c" * 64)
    fail_for(monkeypatch, ci, "_record_transfer", full[1])
    out = run(db, have)
    assert [i["slug"] for i in out["items"]] == ["shop-ru"]
    assert out["items"][0]["files"] == {"queries-yandex.tsv": ci.queries_export.WITHDRAWN}


@pytest.mark.parametrize("state", ["suspended", "deletion"])
def test_stop_mark_survives_a_failure(full, db, monkeypatch, state):
    """Проверка клиента упала: лежащая пометка остановки не снимается, иначе очередь статей взяла бы его снова."""
    have = manifest_of(item_of(run(db)))
    stop_client(db, full[1], state)
    have += "shop-ru\t%s\t%s\n" % (ci.IMPROVE, sha(item_of(run(db, have))["files"][ci.IMPROVE]))
    fail_for(monkeypatch, ci.tin, "preview", full[1])
    out = run(db, have)
    assert out["items"] == [] and out["counts"]["client_error"] == 1


def test_given_client_is_not_given_again_by_the_second_pass(full, db):
    have = "shop-ru\tqueries-yandex.tsv\t%s\n" % ("c" * 64)
    ci.access.audit(db, None, ci.EXPORT, full[1], files=["queries-yandex.tsv"])
    db.commit()
    assert [i["slug"] for i in run(db, have)["items"]] == ["shop-ru"]


def test_size_of_given_files_counts_towards_the_limit(full, db, monkeypatch):
    """Предел ответа набран первым клиентом: второй ждет следующего запуска."""
    monkeypatch.setattr(ci, "MAX_TOTAL_BYTES", 1)
    late = add_client(db, "zzz-ru")
    real, real_pages = ci.tin.preview, ci.gen.site_pages
    first = db.get(Client, full[1])
    monkeypatch.setattr(ci.tin, "preview", lambda db, client: real(db, first if client.id == late else client))
    monkeypatch.setattr(ci.gen, "site_pages", lambda db, cid: real_pages(db, full[1] if cid == late else cid))
    out = run(db)
    assert [i["slug"] for i in out["items"]] == ["shop-ru"] and out["counts"]["deferred_size"] == 1


def test_second_pass_failure_does_not_stop_the_rest_or_look_like_a_deleted_client(full, db, monkeypatch):
    """Сбой сверки папки: соседу отзыв доезжает, а папка клиента со сбоем не считается брошенной; в счетчике он один."""
    cid = add_client(db)
    monkeypatch.setattr(ci.tin, "preview", lambda db, client: {"blocked": {"code": "no_brief"}})
    ci.access.audit(db, None, ci.EXPORT, full[1], files=["site-pages.tsv"])
    db.commit()
    fail_for(monkeypatch, ci, "_foreign", cid)
    out = run(db, "".join("%s\tqueries-yandex.tsv\t%s\n%s\ttopic-phrases.txt\t%s\n" % (s, "c" * 64, s, "d" * 64)
                          for s in ("other-ru", "shop-ru")))
    assert [i["slug"] for i in out["items"]] == ["shop-ru"] and out["counts"]["client_error"] == 1


@pytest.mark.parametrize("bad", [
    "shop\tbrief-public.md\n",                       # два поля
    "shop\tbrief-public.md\t%s\textra\n" % ("a" * 64),
    "Shop\tbrief-public.md\t%s\n" % ("a" * 64),      # регистр
    "../x\tbrief-public.md\t%s\n" % ("a" * 64),
    "shop\tprices.md\t%s\n" % ("a" * 64),            # чужое имя файла
    "shop\tbrief-public.md\tmanual\n",               # manual только у plan.tsv
    "shop\tbrief-public.md\t%s\n" % ("A" * 64),      # не строчный hex
    "shop\tbrief-public.md\t%s\nshop\tbrief-public.md\t%s\n" % ("a" * 64, "b" * 64),   # повтор
    "shop\tbrief-public.md\t%s\r\n" % ("a" * 64),
])
def test_manifest_is_strict(bad):
    with pytest.raises(ci.ManifestError):
        ci.parse_manifest(bad)


def test_manifest_limits_and_empty():
    assert ci.parse_manifest("") == {}
    big = "".join("s%d\tbrief-public.md\t%s\n" % (i, "a" * 64) for i in range(ci.MAX_LINES + 1))
    with pytest.raises(ci.ManifestError):
        ci.parse_manifest(big)
    ok = ci.parse_manifest("shop-ru\tplan.tsv\tmanual\nshop-ru\tsite-pages.tsv\t%s\n" % ("0" * 64))
    assert ok == {"shop-ru": {"plan.tsv": "manual", "site-pages.tsv": "0" * 64}}


# ---------- командная строка ----------

def test_main_prints_one_json_line(full, db, tmp_path, capsys, monkeypatch):
    m = tmp_path / "m.tsv"
    m.write_text("", encoding="utf-8")
    assert ci.main(["run", str(m)]) == 0
    out = capsys.readouterr().out
    assert out.count("\n") == 1
    data = json.loads(out)
    assert data["schema"] == 1 and data["items"][0]["slug"] == "shop-ru"
    assert all(k.replace("_", "").isalpha() for k in data["counts"])


def test_main_refuses_bad_arguments_and_manifest(tmp_path, capsys):
    assert ci.main([]) == 2 and ci.main(["run"]) == 2 and ci.main(["x", "y"]) == 2
    m = tmp_path / "m.tsv"
    m.write_text("плохо\n", encoding="utf-8")
    assert ci.main(["run", str(m)]) == 2
    assert ci.main(["run", str(tmp_path / "нет")]) == 2
    assert capsys.readouterr().out == ""


def test_every_count_key_is_whitelisted():
    for k in ("file_brief_public", "file_site_pages", "file_plan", "plan_ymyl_missing", "blocked", "too_large",
              "deferred_size", "plan_stale_brief", "plan_topics_dropped"):
        assert ci.COUNT_KEY.fullmatch(k)
    for code in list(gen.MESSAGES) + list(brief_mod.BriefError.__dict__.get("codes", [])):
        assert ci.COUNT_KEY.fullmatch("plan_" + code), code


# ---------- сквозной ход: ответ сервера -> раннер -> правила статей и граница клиента ----------

def git(repo, *args):
    return subprocess.run(["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@example.invalid",
                           "-c", "commit.gpgsign=false", *args], capture_output=True, text=True, check=True)


def test_server_output_goes_through_runner_rules_and_boundary(full, db, tmp_path):
    """Ответ сервера кладет раннер, правила статей и граница клиента принимают коммиты, манифест по результату
    совпадает с тем, что сервер считает «уже есть» (повторный запуск ничего не выдает)."""
    sys.path.insert(0, str(ROOT / "scripts"))
    try:
        import content_input_apply as cia
    finally:
        sys.path.remove(str(ROOT / "scripts"))
    assert cia.FILES == ci.FILES and cia.MARK_PREFIX == ci.MARK_PREFIX and cia.MANUAL == ci.MANUAL
    assert cia.MAX_MANIFEST_LINES == ci.MAX_LINES and cia.SLUG_RE.pattern == ci.SLUG_RE.pattern
    repo = tmp_path / "ech-content"
    repo.mkdir()
    git(repo, "init", "-q", "-b", "main")
    (repo / "README.md").write_text("x\n", encoding="utf-8")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "base")
    base = git(repo, "rev-parse", "HEAD").stdout.strip()
    data = json.loads(json.dumps(run(db, cia.build_manifest(repo))))
    res = cia.apply(repo, data)
    assert res["commits"] == 1 and res["files_written"] == 3
    rules = subprocess.run([sys.executable, "-I", str(ROOT / "scripts" / "check_articles.py"), "--repo", str(repo),
                            "--config", str(ROOT / "content" / "quality.toml"), "--no-date-past", "--base", base],
                           capture_output=True, text=True, cwd=ROOT)
    assert rules.returncode == 0, rules.stdout + rules.stderr
    assert "Итог: блокирующих 0" in rules.stdout
    bound = subprocess.run([sys.executable, "-I", str(ROOT / "scripts" / "check_content_range.py"), "--repo", str(repo),
                            "--base", base, "--counts-only"], capture_output=True, text=True)
    assert bound.returncode == 0, bound.stdout
    # по тому, что лежит в репозитории, сервер больше ничего не выдает и журнал не растет
    again = run(db, cia.build_manifest(repo))
    assert again["items"] == [] and counts_of(again) == {"unchanged": 1} and journal(db) == 1


# ---------- brief.export_public(once=True) ----------

def test_export_public_default_shape_and_once_flag(full, db):
    boss, cid = full
    sha_ = svc.cloud_brief_sha(db, cid)
    first = brief_mod.export_public(db, cid, sha_, None, "ech-content")
    assert "journaled" not in first  # ответ кнопки админки не меняется
    db.commit()
    again = brief_mod.export_public(db, cid, sha_, None, "ech-content", once=True)
    assert again["journaled"] is False and again["text"] == first["text"]
    db.commit()
    assert journal(db) == 1
    # копию у получателя удалили: новая выгрузка той же версии пишет новую строку
    db.execute(text("UPDATE brief_export SET copy_deleted_at = now()"))
    db.commit()
    third = brief_mod.export_public(db, cid, sha_, None, "ech-content", once=True)
    assert third["journaled"] is True
    db.commit()
    assert journal(db) == 2


@pytest.mark.parametrize("state", ["suspended", "deleted"])
def test_export_public_once_keeps_all_refusals(full, db, state):
    boss, cid = full
    sha_ = svc.cloud_brief_sha(db, cid)
    brief_mod.export_public(db, cid, sha_, None, "ech-content", once=True)
    db.commit()
    db.execute(text("UPDATE client SET status = :s WHERE id = :i"), {"s": state, "i": cid})
    db.commit()
    with pytest.raises(brief_mod.BriefError) as e:
        brief_mod.export_public(db, cid, sha_, None, "ech-content", once=True)  # строка журнала есть, проверки идут
    assert e.value.code == "service_hold"


def test_improve_tasks_travel_apart_from_the_plan(full, db, monkeypatch):
    """Задания на заголовки: отдельный файл, передачу плана не отменяют; у необслуживаемого клиента файл пустеет."""
    first = item_of(run(db))
    assert ci.IMPROVE not in first["files"]
    tasks = [{"id": "1", "url": "https://shop.example/a/", "title": "Кухни", "description": None,
              "with_description": False, "text": "Текст"}]
    monkeypatch.setattr(ci.page_improve, "tasks", lambda db, client_id: tasks)
    out = run(db, manifest_of(first))
    item = item_of(out)
    assert set(item["files"]) == {ci.IMPROVE} and json.loads(item["files"][ci.IMPROVE]) == {"schema": 1, "tasks": tasks}
    assert out["counts"]["file_improve_tasks"] == 1
    assert svc.last_plan_transfer(db, full[1]).action == svc.PLAN_SEEN
    have = manifest_of(first) + manifest_of(item)
    assert run(db, have)["items"] == []
    # ждет одобрения брифа: страницы уже вышли, задания живут и обновляются, но без лежащего файла не появляются
    monkeypatch.setattr(ci.tin, "preview", lambda db, client: {"blocked": {"code": "not_approved_brief"}})
    assert run(db, have)["items"] == [] and run(db, manifest_of(first))["items"] == []
    tasks[0]["title"] = "Кухни на заказ"
    assert json.loads(item_of(run(db, have))["files"][ci.IMPROVE])["tasks"] == tasks
    monkeypatch.setattr(ci, "MAX_TOTAL_BYTES", 0)
    assert run(db, have)["items"] == []
    # клиента не обслуживаем: файл пустеет даже при исчерпанном пределе ответа
    monkeypatch.setattr(ci.tin, "preview", lambda db, client: {"blocked": {"code": "service_hold"}})
    gone = item_of(run(db, have))
    assert gone["files"] == {ci.IMPROVE: ci.improve_text([])}
    assert run(db, manifest_of(first) + manifest_of(gone))["items"] == []
