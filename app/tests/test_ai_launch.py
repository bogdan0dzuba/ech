"""Команда `ai-launch`: ключи из GitHub и включение платных функций (решение 1988). Сеть не вызывается."""
import io
import json
import re
from pathlib import Path

import pytest
from helpers import sign_in
from sqlalchemy import false, select
from test_admin_ai_keys import FakeFetcher, FakeResponse
from test_ai_panel_api import setup
from test_strategy_api import sign_boss

from echo_api import ai_gateway, ai_keys, ai_launch
from echo_api import ai_panel_service as panels
from echo_api import ai_probe_limits as lim
from echo_api import ai_probe_live as live
from echo_api import ai_probe_store as store
from echo_api.database import session_factory
from echo_api.models import (
    AuditLog,
    Brief,
    Client,
    CompanyProfileDraft,
    PlatformAuditLog,
    PlatformSecret,
    PlatformSetting,
    Site,
)
from echo_api.publishing import pictures, rewrite

WHO = "octocat:123"
ROUTER, YANDEX, FOLDER = "sk-router-0123456789abcdef", "AQVN-yandex-0123456789abcdef", "b1g" + "a" * 17
GIVEN = {"routerai": ROUTER, "yandex": YANDEX, "yandex_folder": FOLDER}
SHOP = ai_launch.site_hash("https://www.shop.ru/")


def shelf(*models):
    f = FakeFetcher()
    f.reply = FakeResponse(200, json.dumps({"data": [{"id": m} for m in models]}).encode())
    return f


def run(capsys, step, *args, given=None, monkeypatch=None):
    if given is not None:
        monkeypatch.setattr("sys.stdin", io.StringIO("".join("%s=%s\n" % kv for kv in given.items())))
    code = ai_launch.main([step, "--who", WHO, *args])
    return code, capsys.readouterr().out


@pytest.fixture
def ready(web, db, gw, monkeypatch):
    """Клиент shop.ru с анкетой, суперадмин, режим live."""
    cid = setup(web, db)
    sign_boss(gw, monkeypatch)
    monkeypatch.setenv(lim.MODE_ENV, "live")
    return cid


def put_keys(fetcher=None):
    return ai_launch.keys(session_factory(), GIVEN, WHO, fetcher or shelf("perplexity/sonar"))


def test_keys_are_checked_sealed_and_never_printed(ready, db, capsys):
    f = shelf("perplexity/sonar")
    assert put_keys(f)
    out = capsys.readouterr().out
    assert out == "итог: keys routerai=added_ok yandex=added_unverified\n"
    assert {c["url"] for c in f.calls} == {"https://routerai.ru/api/v1/models"}  # ключ Яндекса на проверку не уходит
    rows = {r.base_url: r for r in ai_keys.listing(db)}
    router, alice = rows[live.PERPLEXITY.key_url], rows[live.ALICE.key_url]
    assert (ai_keys.open_key(router), router.model, router.status) == (ROUTER, "perplexity/sonar", "ok")
    assert (ai_keys.open_key(alice), alice.model) == (YANDEX, FOLDER)
    assert live.key_state(db, live.ALICE) == live.key_state(db, live.PERPLEXITY) == "ok" and ai_gateway.has_key(db)
    log = str([(r.action, r.detail) for r in db.scalars(select(PlatformAuditLog))])
    assert WHO in log and not any(k in log for k in (ROUTER, YANDEX, ROUTER[-4:]))


def test_the_whole_command_from_stdin_to_status(ready, db, capsys, monkeypatch):
    """Как на сервере: ключи со ввода, замер, переделка, состояние; повтор ничего не меняет."""
    monkeypatch.setattr(ai_keys, "fetch_models", lambda url, key, fetcher=None: ai_keys.CheckResult(
        "ok", None, ["perplexity/sonar"], 1) if (url, key) == (live.PERPLEXITY.key_url, ROUTER) else
        ai_keys.CheckResult("unverified", "no_list", [], None))
    monkeypatch.setattr(ai_launch.rewriting, "__defaults__", (lambda key: ai_gateway.Price("m", 0.00001, 0.0001),))
    assert run(capsys, "keys", given=GIVEN, monkeypatch=monkeypatch) == (
        0, "итог: keys routerai=added_ok yandex=added_unverified\n")
    assert run(capsys, "probe", "--site", SHOP)[0] == 0
    assert "rewrite=on pictures=on" in run(capsys, "rewrite")[1]
    rows = db.query(PlatformAuditLog).filter(PlatformAuditLog.action.like("draft_%")).count()
    assert "rewrite=kept pictures=kept" in run(capsys, "rewrite")[1]
    assert db.query(PlatformAuditLog).filter(PlatformAuditLog.action.like("draft_%")).count() == rows == 2
    panel = panels.approved(db, ready)
    for mode, state in (("live", "alice"), ("fake", "perplexity")):
        one = store.create_run(db, ready, system=state, kind="search", route="t", planned_for=store.moscow_day(),
                               mode=mode)
        store.start_run(db, one)
        store.record_answer(db, one, panels.questions_of(db, panel.id)[0].question_key, text="Ответ", citations=[])
    db.commit()
    code, out = run(capsys, "status")
    assert code == 0 and "alice=ok perplexity=ok mode=live probe=on systems=2 per_month=1 clients=1" in out
    assert "key=ok rewrite=on pictures=on" in out
    assert out.count("итог: run ") == 1 and "system=alice" in out and "state=running" in out and "full=1" in out


def test_a_second_run_beside_does_not_add_a_second_key(ready, db):
    """Пока ключ проверяли, такой же добавили рядом."""
    f = shelf("perplexity/sonar")
    f.on_call = lambda: put_keys() if len(f.calls) == 1 else None
    assert put_keys(f)
    assert len(ai_keys.listing(db)) == 2


def test_a_key_of_the_same_address_is_never_replaced(ready, db, capsys):
    assert put_keys()
    db.query(PlatformSecret).update({"status": "failed", "check_error": "unauthorized"})
    db.commit()
    before = {r.id: r.key_enc for r in ai_keys.listing(db)}
    f = shelf("perplexity/sonar")
    assert ai_launch.keys(session_factory(), {k: v + "x" for k, v in GIVEN.items() if k != "yandex_folder"}
                          | {"yandex_folder": FOLDER}, WHO, f)
    db.expire_all()
    assert {r.id: r.key_enc for r in ai_keys.listing(db)} == before and f.calls == []
    assert "routerai=kept yandex=kept" in capsys.readouterr().out


@pytest.mark.parametrize("given, fetcher, word", [
    ({**GIVEN, "routerai": ""}, None, "routerai=not_given"),
    ({**GIVEN, "routerai": "с пробелом"}, None, "routerai=bad_key"),
    (GIVEN, shelf("other/model"), "routerai=no_model"),
    ({**GIVEN, "yandex_folder": ""}, None, "yandex=not_given"),
    ({**GIVEN, "yandex_folder": "папка"}, None, "yandex=bad_folder"),
])
def test_a_bad_key_is_not_saved_and_the_other_one_is(ready, db, capsys, given, fetcher, word):
    assert not ai_launch.keys(session_factory(), given, WHO, fetcher or shelf("perplexity/sonar"))
    assert word in capsys.readouterr().out and len(ai_keys.listing(db)) == 1


def test_a_rejected_key_is_not_saved(ready, db, capsys):
    f = FakeFetcher()
    f.reply = FakeResponse(401)
    assert not put_keys(f)
    assert "routerai=rejected_unauthorized" in capsys.readouterr().out
    assert [r.base_url for r in ai_keys.listing(db)] == [live.ALICE.key_url]


def test_stdin_takes_only_known_names(ready, db, capsys, monkeypatch):
    for given in ({"other": "x"}, {"routerai": "x" * 5000}):
        assert run(capsys, "keys", given=given, monkeypatch=monkeypatch) == (2, "итог: keys refused=bad_input\n")
    assert ai_keys.listing(db) == []


def test_probe_starts_for_one_client_within_the_agreed_sum(ready, db, capsys):
    assert run(capsys, "probe", "--site", SHOP) == (2, "итог: probe refused=no_key\n")
    assert put_keys()
    capsys.readouterr()
    assert run(capsys, "probe", "--site", SHOP) == (
        0, "итог: probe questions=approved probe=on month_kop=20792\n")
    assert lim.live_flag(db) and lim.chosen(db) == (["alice", "perplexity"], 1)
    eff = lim.effective(db)
    assert eff.total_month == eff.client_month == 20_792 <= ai_launch.PROBE_MAX_KOP
    rows = db.query(PlatformAuditLog).count()
    assert "questions=kept probe=kept" in run(capsys, "probe", "--site", SHOP)[1]
    assert db.query(PlatformAuditLog).count() == rows + 1  # повтор: только запись о запуске


def test_probe_refuses_and_writes_nothing(ready, db, capsys, monkeypatch):
    assert put_keys()
    capsys.readouterr()
    assert "client_not_found" in run(capsys, "probe", "--site", "0000" if SHOP != "0000" else "0001")[1]
    assert "bad_arguments" in run(capsys, "probe", "--site", "shop.ru")[1]
    monkeypatch.setattr(ai_launch, "PROBE_MAX_KOP", 20_791)
    assert "over_budget" in run(capsys, "probe", "--site", SHOP)[1]
    monkeypatch.setenv(lim.MODE_ENV, "off")
    assert "server_off" in run(capsys, "probe", "--site", SHOP)[1]
    assert not lim.live_flag(db) and panels.approved(db, ready) is None and panels.draft(db, ready) is None


def test_a_stopped_client_is_not_asked(ready, db, capsys, monkeypatch):
    assert put_keys()
    monkeypatch.setattr(ai_launch.service_hold, "not_held", lambda *_a: false())
    assert "client_not_found" in run(capsys, "probe", "--site", SHOP)[1]


def test_a_description_instead_of_a_name_is_refused(ready, db, capsys):
    row = db.get(Brief, ready)
    row.data = {**row.data, "company": "Мебель для дома"}
    db.commit()
    assert put_keys()
    assert "panel_brand_doubtful" in run(capsys, "probe", "--site", SHOP)[1] and not lim.live_flag(db)


def test_probe_leaves_the_choice_of_a_person(ready, db, gw, capsys):
    assert put_keys() and run(capsys, "probe", "--site", SHOP)[0] == 0
    lim._put(db, ai_launch.owner(db), lim.PER_MONTH_KEY, "2")
    db.commit()
    assert "other_choice" in run(capsys, "probe", "--site", SHOP)[1]
    lim.set_live(db, ai_launch.owner(db), False)  # остановил человек: выбор все равно его
    db.commit()
    assert "other_choice" in run(capsys, "probe", "--site", SHOP)[1]
    db.expire_all()
    assert lim.chosen(db)[1] == 2


def test_probe_leaves_the_systems_chosen_by_a_person(ready, db, capsys):
    assert put_keys()
    boss = ai_launch.owner(db)
    lim._put(db, boss, lim.SYSTEMS_KEY, "perplexity")
    lim._put(db, boss, lim.PER_MONTH_KEY, "1")
    lim.set_live(db, boss, False)
    db.commit()
    assert "other_choice" in run(capsys, "probe", "--site", SHOP)[1]
    db.expire_all()
    assert lim.chosen(db) == (["perplexity"], 1) and not lim.live_flag(db)


def site_draft(db, cid, host="shop.ru"):
    def item(text, status="found", **more):
        return {"id": text, "text": text, "status": status, "origin": "site", **more}
    db.get(Brief, cid).data = {}
    db.add(CompanyProfileDraft(client_id=cid, host=host, answers={}, data={"host": host, "origin": "https://" + host,
        "fields": {"services": [item("Пошив штор"), item("Монтаж карнизов", priority=True),
                                item("Доставка", "suggested"),
                                item("Записаться +7 900 123-45-67"), item("Чистка", "needs_input"),
                                item("Аренда", hidden=True)],
                   "regions": [item("Тверь")]}}))
    db.commit()


def test_an_empty_brief_takes_services_found_on_the_site(ready, db, capsys):
    site_draft(db, ready)
    assert put_keys()
    capsys.readouterr()
    code, out = run(capsys, "probe", "--site", SHOP)
    assert code == 0 and "questions=approved_from_site probe=on" in out and "штор" not in out
    db.expire_all()
    asked = [q.text for q in panels.questions_of(db, panels.approved(db, ready).id) if q.kind == "general"]
    assert len(asked) == 15 and all("Тверь" in t for t in asked)
    assert {("Пошив штор" in t, "Монтаж карнизов" in t) for t in asked} == {(True, False), (False, True)}
    assert not any(w in t for t in asked for w in ("очередь:", "900", "Чистка", "Аренда", "Доставка"))
    assert db.get(Brief, ready).data == {}  # анкету по-прежнему подтверждает человек
    assert db.get(CompanyProfileDraft, ready).confirmed_at is None


def test_a_service_written_by_a_person_is_not_a_guess(ready, db, capsys):
    site_draft(db, ready)
    row = db.get(CompanyProfileDraft, ready)
    data = json.loads(json.dumps(row.data))
    data["fields"]["services"].append(
        {"id": "own", "text": "Реставрация мебели", "status": "suggested", "origin": "client"})
    row.data = data
    db.commit()
    assert put_keys()
    assert "questions=approved_from_site probe=on" in run(capsys, "probe", "--site", SHOP)[1]
    db.expire_all()
    asked = [q.text for q in panels.questions_of(db, panels.approved(db, ready).id)]
    assert any("Реставрация мебели" in t for t in asked) and not any("Доставка" in t for t in asked)


def test_services_with_the_name_or_an_address_are_skipped(ready, db, capsys):
    site_draft(db, ready)
    db.get(Client, ready).name = "Уютный дом"
    row = db.get(CompanyProfileDraft, ready)
    data = json.loads(json.dumps(row.data))
    data["fields"]["services"] += [{"id": t, "text": t, "status": "found", "origin": "site"} for t in (
        "Каталог Уютный дом", "Работы на Tilda.com", "Крои\u0306ка ткани")]
    row.data = data
    db.commit()
    assert put_keys()
    assert "questions=approved_from_site probe=on" in run(capsys, "probe", "--site", SHOP)[1]
    db.expire_all()
    asked = [q.text for q in panels.questions_of(db, panels.approved(db, ready).id) if q.kind == "general"]
    assert not any(w in t for t in asked for w in ("Уютный", "Tilda")) and any("Кро\u0439ка ткани" in t for t in asked)


def test_menu_pages_are_taken_only_without_found_services(ready, db, capsys):
    site_draft(db, ready)
    row = db.get(CompanyProfileDraft, ready)
    data = json.loads(json.dumps(row.data))
    data["fields"]["services"] = [s for s in data["fields"]["services"] if s["status"] == "suggested"]
    row.data = data
    db.commit()
    assert put_keys()
    assert "questions=approved_from_menu probe=on" in run(capsys, "probe", "--site", SHOP)[1]


def test_services_of_another_address_are_not_taken(ready, db, capsys):
    site_draft(db, ready, host="old.ru")
    assert put_keys()
    assert "brief_incomplete" in run(capsys, "probe", "--site", SHOP)[1]
    assert panels.draft(db, ready) is None and not lim.live_flag(db)


def test_a_filled_brief_wins_over_the_site(ready, db, capsys):
    kept = dict(db.get(Brief, ready).data)
    site_draft(db, ready)
    db.get(Brief, ready).data = kept
    db.commit()
    assert put_keys()
    assert "questions=approved probe=on" in run(capsys, "probe", "--site", SHOP)[1]
    db.expire_all()
    assert not any("Пошив штор" in q.text for q in panels.questions_of(db, panels.approved(db, ready).id))


def test_two_clients_with_one_hash_are_refused(ready, db, capsys, monkeypatch):
    assert put_keys()
    other = Client(name="Второй", slug="second")
    db.add(other)
    db.flush()
    db.add(Site(client_id=other.id, url="https://second.ru/"))
    db.commit()
    capsys.readouterr()
    monkeypatch.setattr(ai_launch, "site_hash", lambda _url: SHOP)
    assert "client_not_single" in run(capsys, "probe", "--site", SHOP)[1]
    assert panels.approved(db, ready) is None and not lim.live_flag(db)


def test_the_agreed_sum_is_208_rubles():
    assert ai_launch.PROBE_MAX_KOP == 20_800


def test_a_draft_started_by_a_person_is_not_approved(ready, db, capsys):
    panels.start_draft(db, ready, ai_launch.owner(db).id)
    db.commit()
    assert put_keys()
    assert "draft_exists" in run(capsys, "probe", "--site", SHOP)[1]
    assert panels.approved(db, ready) is None and not lim.live_flag(db)


def test_probe_with_a_second_approved_client_is_refused(ready, db, capsys, monkeypatch):
    assert put_keys()
    capsys.readouterr()
    monkeypatch.setattr(lim, "clients_with_panel", lambda _db: 2)
    assert "other_clients" in run(capsys, "probe", "--site", SHOP)[1] and not lim.live_flag(db)


@pytest.mark.parametrize("name, brand", [("Ромашка", "Ромашка"), ("Romashka.ru", "Romashka")])
def test_a_brief_without_a_name_takes_the_project_name(ready, db, capsys, name, brand):
    row = db.get(Brief, ready)
    row.data = {k: v for k, v in row.data.items() if k != "company"}
    db.get(Client, ready).name = name
    db.commit()
    assert put_keys() and run(capsys, "probe", "--site", SHOP)[0] == 0
    assert panels.aliases_of(db, panels.approved(db, ready).id)["brands"] == [brand]


def test_a_panel_with_problems_is_not_approved(ready, db, capsys):
    row = db.get(Brief, ready)
    row.data = {k: v for k, v in row.data.items() if k != "company"}
    db.get(Client, ready).name = "Продажа мебели для дома"
    db.commit()
    assert put_keys()
    capsys.readouterr()
    assert run(capsys, "probe", "--site", SHOP) == (2, "итог: probe refused=panel_no_brand\n")
    assert panels.draft(db, ready) is None and not lim.live_flag(db)


def test_rewrite_and_pictures_switch_on_once(ready, db, capsys):
    factory, price = session_factory(), lambda key: ai_gateway.Price("m", 0.00001, 0.0001)
    with pytest.raises(ai_launch.Refused, match="no_key"):
        ai_launch.rewriting(factory, WHO, price)
    assert put_keys()
    capsys.readouterr()

    def unknown(_key):
        raise ai_gateway.Unavailable("price")
    assert not ai_launch.rewriting(factory, WHO, unknown)
    assert "rewrite=on pictures=price_unknown picture_kop=0 client_kop=30000" in capsys.readouterr().out
    assert rewrite.switched_on(db) and not pictures.switched_on(db)
    db.rollback()
    assert ai_launch.rewriting(factory, WHO, price)
    assert "rewrite=kept pictures=on" in capsys.readouterr().out and pictures.switched_on(db)


def test_each_stop_switches_off_only_its_own(ready, db, capsys):
    def state():
        db.expire_all()
        return lim.live_flag(db), rewrite.switched_on(db), pictures.switched_on(db)

    assert put_keys() and run(capsys, "probe", "--site", SHOP)[0] == 0
    price = ai_gateway.Price("m", 0.00001, 0.0001)
    assert ai_launch.rewriting(session_factory(), WHO, price=lambda _key: price)
    assert state() == (True, True, True)
    capsys.readouterr()
    for step, name, after in (("stop-pictures", "pictures", (True, True, False)),
                              ("stop-probe", "probe", (False, True, False)),
                              ("stop-rewrite", "rewrite", (False, False, False))):
        for word in ("off", "kept_off"):
            assert run(capsys, step) == (0, "итог: stop %s=%s\n" % (name, word))
            assert state() == after
        notes = db.scalars(select(PlatformAuditLog).where(PlatformAuditLog.action == "ai_launch.run",
                                                          PlatformAuditLog.object_id == step)).all()
        assert [n.detail for n in notes] == [{"run": WHO}]
    assert panels.approved(db, ready) is not None and lim.chosen(db)[1] == 1  # выбор и вопросы остались
    assert "probe=on" in run(capsys, "probe", "--site", SHOP)[1]


def test_a_refused_stop_keeps_the_output_shape(web, db, capsys):
    db.add(PlatformSetting(key=lim.LIVE_KEY, value="on"))
    db.commit()
    assert run(capsys, "stop-probe") == (2, "итог: stop refused=no_super_admin\n")
    assert run(capsys, "stop-probe", "--site", SHOP) == (2, "итог: stop refused=bad_arguments\n")


def test_status_changes_nothing(ready, db, capsys):
    before = db.query(PlatformAuditLog).count()
    code, out = run(capsys, "status")
    assert code == 0 and "alice=missing perplexity=missing mode=live probe=off" in out
    assert "итог: rewriting key=missing rewrite=off pictures=off asks=0 month_kop=0" in out and "shop" not in out
    assert db.query(PlatformAuditLog).count() == before


def test_status_names_only_the_codes_of_last_asks(ready, db, capsys):
    said = [("draft_rewrite_failed", {"channel": "vk", "reason": "old", "tried": []}),
            ("draft_rewrite_failed", {"channel": "tg", "reason": "length", "tried": ["ad+link", "length 18/0"]}),
            ("draft_rewritten", {"channel": "site"}), ("draft_rewritten", {"channel": "tg", "tried": ["ad"]})]
    for action, detail in said:
        db.add(AuditLog(client_id=ready, actor_role="client", action=action, detail=detail))
        db.flush()
    db.commit()
    lines = [line for line in run(capsys, "status")[1].splitlines() if " asked " in line]
    assert lines == ["итог: asked channel=tg result=done first=ad", "итог: asked channel=site result=done",
                     "итог: asked channel=tg result=length first=ad-link second=length-18-0"]
    shape = r"итог: [a-z]{1,12}( [a-z_]{1,16}=[A-Za-z0-9_-]{1,48}){1,14}"  # тот же вид пропускает ops/echo-ctl
    assert all(re.fullmatch(shape, line) for line in lines)
    assert shape.removeprefix("итог: ") in (Path(__file__).resolve().parents[2] / "ops" / "echo-ctl").read_text("utf-8")


def test_a_crash_prints_only_its_type(web, db, capsys, monkeypatch):
    sign_in(web)

    def boom(_factory):
        raise RuntimeError("секрет " + ROUTER)
    monkeypatch.setattr(ai_launch, "status", boom)
    assert run(capsys, "status") == (1, "итог: status failed=RuntimeError\n")
