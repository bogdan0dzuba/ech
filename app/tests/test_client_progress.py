"""«Ход работы» клиента в карточке админки и строка cycle в echo-ctl numbers (поручение владельца 18.12, направление 6,
echo_api.client_progress). Яндекс и Google не вызываются."""
import os
import re
from collections import Counter

from helpers import sign_in
from notify_support import make_article
from sqlalchemy import create_engine
from test_strategy_api import client_of, sign_boss
from test_strategy_generation_input import H, ready

from echo_api import client_progress, numbers_summary
from echo_api.models import Client

KEYS = ["site", "yandex", "data", "site_study", "company", "package", "strategy", "plan", "handoff", "articles",
        "publish_channel", "published"]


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
    assert [s["key"] for s in p["steps"]] == KEYS and p["total"] == 12
    s = steps(p)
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
    for key in ("site", "site_study", "company", "package", "strategy", "plan"):
        assert s[key]["state"] == "done", key
    assert s["package"]["code"] == "override" and s["company"]["code"] == "approved"
    assert s["handoff"]["state"] == "blocked" and s["handoff"]["who"] == "team"
    assert s["handoff"]["code"] == "ymyl_missing" and "Тем без ymyl: 2" in s["handoff"]["text"]
    assert s["articles"]["state"] == "wait"
    # ymyl назван: план уходит в подготовку статей, мешает отсутствие статей (это работа команды)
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
                     "plan": "ok", "ymyl": "ymyl_missing"}


def test_published_step_reasons():
    def counts(articles=(), pubs=(), human=0):
        return {"articles": Counter(dict(articles)), "pubs": Counter(dict(pubs)), "needs_human": human}

    pub = client_progress._published  # noqa: SLF001 - причины шага без базы
    assert pub(counts({"approved": 1}, {"published": 2}))["code"] == "ok"
    assert pub(counts({"approved": 1}, {"failed": 1}))["who"] == "team"
    assert pub(counts({"approved": 1}, {"pending": 1}, human=1))["code"] == "publish_problem"
    assert pub(counts({"approved": 1}, {"awaiting": 1})) == {**pub(counts({"approved": 1}, {"awaiting": 1})),
                                                              "code": "waiting_site_merge", "who": "client"}
    assert pub(counts({"approved": 1}, {"pending": 1}))["who"] == "system"
    assert pub(counts({"approved": 1}))["code"] == "approved_no_publication"
    assert pub(counts({"in_review": 1}))["who"] == "client"
    assert pub(counts({"revision_requested": 1}))["code"] == "revision_requested"
    assert pub(counts())["code"] == "nothing_approved"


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
    ready_line = next(x for x in got if "plan=ok" in x)
    assert ("package=none cap=override per_month=5 brief=approved pages=ok topics=loaded review_left=0 plan=ok "
            "ymyl_left=2 handoff=ymyl_missing articles=in_review:1 pubs=0") in ready_line
    assert "  cycle blocked: yandex/client,handoff/team,publish_channel/client" in got
    # клиент без сайта (сотрудник из ready): сайт, анкета и пакет
    assert "  cycle blocked: site/client,company/client,package/team" in got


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
