"""Доставка наборов тем из ech-content (З5, docs/CONTENT-REPO.md, раздел 4, пункт 7):
content/<клиент>/topics/<ГГГГ-ММ-ДД>.json.

Тесты на настоящем PostgreSQL. Проверяется то же, что у ручной вставки (validate_topic_set, brief_sha), и то, что у
доставки сверх нее: source только model, ПДн, только последний файл по дате, повтор и ручная загрузка не затираются,
изоляция клиентов, остановка клиента, коды выхода команды, журнал платформы без текста тем.
"""
import json
from datetime import date
from pathlib import Path

import pytest
from sqlalchemy import func, select
from test_publisher import make_client
from test_service_hold import hold

from echo_api import strategy_service as svc
from echo_api.database import session_factory
from echo_api.models import Brief, PlatformAuditLog, StrategyTopicSet
from echo_api.publishing import __main__ as cli
from echo_api.publishing.importer import import_release
from echo_api.publishing.topic_sets import import_client_topics

MERGE = "c" * 40
TODAY = date(2026, 12, 17)


def topic(query, intent="покупка", asset="таблица размеров кухонь по помещениям", **over):
    t = {"cluster": "Кухни", "query": query, "intent": intent, "asset": asset, "reason": "есть спрос"}
    t.update(over)
    return t


def make(db, slug="kuhni"):
    cid = make_client(db, slug=slug, site="https://%s.ru" % slug)
    db.add(Brief(client_id=cid, data={"services": "Кухни на заказ", "goal": "заявки", "regions": "Москва"}))
    db.commit()
    return cid


def body_of(db, cid, *topics, source="model", **over):
    out = {"source": source, "generator": "тред Claude", "brief_sha": svc.cloud_brief_sha(db, cid),
           "topics": list(topics) or [topic("как выбрать кухню")]}
    out.update(over)
    return out


def put(root: Path, slug, name, body):
    d = root / "content" / slug / "topics"
    d.mkdir(parents=True, exist_ok=True)
    (d / name).write_text(body if isinstance(body, str) else json.dumps(body, ensure_ascii=False), encoding="utf-8")


def run(root, slug="kuhni", **kw):
    kw.setdefault("today", TODAY)
    return import_client_topics(session_factory(), slug, root / "content" / slug, merge_sha=MERGE, **kw)


def sets(db, cid):
    return db.scalars(select(StrategyTopicSet).where(StrategyTopicSet.client_id == cid)
                      .execution_options(populate_existing=True)).all()


def status(reports):
    return [(r.status, r.reason) for r in reports]


def test_valid_set_is_loaded_as_by_hand(db, tmp_path):
    cid = make(db)
    two = body_of(db, cid, topic("как выбрать кухню"), topic("цена кухни под ключ"))
    put(tmp_path, "kuhni", "2026-12-17.json", two)
    assert status(run(tmp_path)) == [("topics_loaded", "2 тем")]
    [ts] = sets(db, cid)
    assert ts.source == "model" and ts.generator == "тред Claude" and len(ts.topics) == 2 and ts.imported_by is None
    assert ts.brief_sha == svc.cloud_brief_sha(db, cid)
    # то же, что дала бы ручная вставка: канонический хеш проверенного набора
    from echo_api import strategy as st
    assert ts.sha256 == st.sha(st.validate_topic_set(two))
    log = db.scalar(select(PlatformAuditLog).where(PlatformAuditLog.action == "strategy.topics_delivery"))
    assert log.actor_role == "system" and log.actor_user_id is None and log.object_id == str(cid)
    assert log.detail == {"topics": 2, "sha256": ts.sha256, "merge_sha": MERGE}
    assert "кухн" not in json.dumps(log.detail, ensure_ascii=False)  # текст тем в журнал не идет


def test_same_set_is_not_loaded_twice_and_manual_set_is_not_overwritten(db, tmp_path):
    cid = make(db)
    put(tmp_path, "kuhni", "2026-12-17.json", body_of(db, cid))
    assert run(tmp_path)[0].status == "topics_loaded"
    assert status(run(tmp_path)) == [("topics_unchanged", "")]
    assert len(sets(db, cid)) == 1
    # админ загрузил другой набор вручную: файл, который остался в ech-content, его не затирает
    svc.import_topic_set(db, cid, None, body_of(db, cid, topic("совсем другая тема про шкафы"), source="manual"))
    db.commit()
    assert run(tmp_path)[0].status == "topics_unchanged"
    assert len(sets(db, cid)) == 2
    assert svc.topic_set_of(db, cid, svc.site_of(db, cid)).source == "manual"


def demand(count, day="2026-12-16"):
    return {"count": count, "phrase": "выбрать кухню", "month": day[:7], "region": "Россия", "checked_at": day,
            "source": "wordstat",
            "snapshot": "content/kuhni/wordstat/%s.tsv@sha256:%s" % (day, "b" * 64)}


def test_delivered_demand_reaches_the_card_but_pasted_model_demand_does_not(db, tmp_path):
    cid = make(db)
    body = body_of(db, cid, topic("как выбрать кухню", demand=demand(900)))
    with pytest.raises(svc.StrategyError) as e:
        svc.import_topic_set(db, cid, None, body)
    assert e.value.code == "demand_from_model"
    db.rollback()
    put(tmp_path, "kuhni", "2026-12-17.json", body)
    assert run(tmp_path)[0].status == "topics_loaded"
    svc.build(db, cid, None)
    db.commit()
    [card] = svc.latest(db, cid, svc.site_of(db, cid)).result["topics"]
    assert card["demand"]["count"] == 900
    assert card["reasons"][0] == (
        "спрос 900 в месяц по запросу «выбрать кухню» (Яндекс Вордстат, 2026-12, Россия, снято 2026-12-16)"
    )


def test_current_set_gets_demand_once(db, tmp_path):
    cid = make(db)
    names = ("как выбрать кухню", "цена кухни под ключ")

    def deliver(*counts):
        put(tmp_path, "kuhni", "2026-12-17.json", body_of(db, cid, *(
            topic(q, demand=demand(c)) if c is not None else topic(q) for q, c in zip(names, counts))))
        return run(tmp_path)[0].status

    assert deliver(None, None) == "topics_loaded"
    assert deliver(900, None) == "topics_loaded"  # те же темы, появились числа
    # новый снимок, больше чисел и доставка без чисел (откат, клиент убран из списка) план не дергают
    assert [deliver(901, None), deliver(900, 5), deliver(None, None)] == ["topics_unchanged"] * 3
    assert len(sets(db, cid)) == 2
    now = svc.topic_set_of(db, cid, svc.site_of(db, cid))
    assert now.topics[0]["demand"]["count"] == 900
    # хеш без чисел: прежний код после отката узнает набор и не вернет его поверх ручного
    from echo_api import strategy as st
    assert now.sha256 == st.sha(st.validate_topic_set(body_of(db, cid, *map(topic, names))))


def test_demand_does_not_bring_back_a_replaced_or_outdated_set(db, tmp_path):
    cid = make(db)
    old = body_of(db, cid)
    put(tmp_path, "kuhni", "2026-12-17.json", old)
    assert run(tmp_path)[0].status == "topics_loaded"
    measured = {**old, "topics": [{**old["topics"][0], "demand": demand(900)}]}
    svc.import_topic_set(db, cid, None, body_of(db, cid, topic("совсем другая тема про шкафы"), source="manual"))
    db.commit()
    put(tmp_path, "kuhni", "2026-12-17.json", measured)
    assert run(tmp_path)[0].status == "topics_unchanged"
    assert svc.topic_set_of(db, cid, svc.site_of(db, cid)).source == "manual"


def test_same_set_of_another_client_is_not_taken_for_own(db, tmp_path, monkeypatch):
    """Одинаковые темы и бриф у двух клиентов: набор первого не мешает второму получить свой, числа не переходят."""
    monkeypatch.setattr(svc, "cloud_brief_sha", lambda _db, _cid: "a" * 64)
    one, two = make(db, "kuhni"), make(db, "okna")
    bare = body_of(db, one)
    put(tmp_path, "kuhni", "2026-12-17.json", {**bare, "topics": [{**bare["topics"][0], "demand": demand(900)}]})
    put(tmp_path, "okna", "2026-12-17.json", bare)
    assert run(tmp_path)[0].status == "topics_loaded"
    assert run(tmp_path, "okna")[0].status == "topics_loaded"
    assert [t["demand"] for t in svc.topic_set_of(db, two, svc.site_of(db, two)).topics] == [None]


def test_same_set_pasted_again_by_hand_gets_demand_once(db, tmp_path):
    cid = make(db)
    bare = body_of(db, cid)
    put(tmp_path, "kuhni", "2026-12-17.json", {**bare, "topics": [{**bare["topics"][0], "demand": demand(900)}]})
    assert run(tmp_path)[0].status == "topics_loaded"
    svc.import_topic_set(db, cid, None, bare)
    db.commit()
    assert [run(tmp_path)[0].status for _ in range(2)] == ["topics_loaded", "topics_unchanged"]


def test_demand_for_a_set_of_the_previous_brief_is_not_a_refusal(db, tmp_path):
    cid = make(db)
    old = body_of(db, cid)
    put(tmp_path, "kuhni", "2026-12-17.json", old)
    assert run(tmp_path)[0].status == "topics_loaded"
    db.get(Brief, cid).data = {"services": "Шкафы на заказ", "goal": "заявки", "regions": "Москва"}
    db.commit()
    put(tmp_path, "kuhni", "2026-12-17.json", {**old, "topics": [{**old["topics"][0], "demand": demand(900)}]})
    assert run(tmp_path)[0].status == "topics_unchanged"
    assert len(sets(db, cid)) == 1


def test_only_latest_file_by_date_is_taken(db, tmp_path):
    cid = make(db)
    put(tmp_path, "kuhni", "2026-12-10.json", body_of(db, cid, topic("старая тема про диваны")))
    put(tmp_path, "kuhni", "2026-12-16.json", body_of(db, cid, topic("новая тема про кухни")))
    put(tmp_path, "kuhni", "2026-12-12.json", "не json")
    put(tmp_path, "kuhni", "notes.json", "не набор")
    put(tmp_path, "kuhni", "2026-02-30.json", body_of(db, cid, topic("несуществующий день")))
    assert run(tmp_path)[0].status == "topics_loaded"
    [ts] = sets(db, cid)
    assert ts.topics[0]["query"] == "новая тема про кухни"


def test_latest_file_is_invalid_older_valid_is_not_loaded(db, tmp_path):
    cid = make(db)
    put(tmp_path, "kuhni", "2026-12-10.json", body_of(db, cid))
    put(tmp_path, "kuhni", "2026-12-16.json", body_of(db, cid, topic("тема", intent="нет такого")))
    assert status(run(tmp_path)) == [("topics_refused", "bad_intent:0:intent")]
    assert sets(db, cid) == []


@pytest.mark.parametrize("raw,reason", [
    ("не json", "bad_json"), ("[]", "bad_body"), ("\xff", "bad_json"), ("[" * 100000, "bad_json"),
])
def test_bad_json_or_shape_is_refused(db, tmp_path, raw, reason):
    make(db)
    put(tmp_path, "kuhni", "2026-12-17.json", raw)
    assert status(run(tmp_path)) == [("topics_refused", reason)]


@pytest.mark.parametrize("over,code", [
    ({"source": "manual"}, "not_model"), ({"source": "x"}, "bad_source"),
    ({"brief_sha": "abc"}, "bad_value"), ({"topics": []}, "no_topics"), ({"extra": 1}, "bad_body"),
])
def test_same_checks_as_manual_upload(db, tmp_path, over, code):
    cid = make(db)
    put(tmp_path, "kuhni", "2026-12-17.json", body_of(db, cid, **over))
    [r] = run(tmp_path)
    assert r.status == "topics_refused" and r.reason.split(":")[0] == code
    assert sets(db, cid) == []


def test_delivered_demand_is_still_checked(db, tmp_path):
    """Само число от модели до сервера не доходит: его стирает упаковка (scripts/test_content_ext_pack.py)."""
    cid = make(db)
    bad = {**demand(100), "snapshot": "без хеша"}
    put(tmp_path, "kuhni", "2026-12-17.json", body_of(db, cid, topic("как выбрать кухню", demand=bad)))
    [r] = run(tmp_path)
    assert r.status == "topics_refused" and r.reason == "bad_demand:0:demand.snapshot"


def test_pii_in_query_or_asset_is_refused(db, tmp_path):
    cid = make(db)
    put(tmp_path, "kuhni", "2026-12-17.json", body_of(db, cid, topic("кухни, звоните ivan@example.com")))
    assert status(run(tmp_path)) == [("topics_refused", "pii:0:query")]
    mail = topic("кухни для кафе ivan example com", segment="кафе ivan@example.com")  # в запросе не адрес
    put(tmp_path, "kuhni", "2026-12-17.json", body_of(db, cid, mail))
    assert run(tmp_path)[0].reason == "pii:0:segment"
    mail = topic("кухни на заказ цена", intent="покупка", service="Кухни ivan@example.com")
    put(tmp_path, "kuhni", "2026-12-17.json", body_of(db, cid, mail))
    assert run(tmp_path)[0].reason == "pii:0:service"
    phone = topic("как выбрать кухню", asset="мой телефон +7 916 123-45-67")
    put(tmp_path, "kuhni", "2026-12-18.json", body_of(db, cid, phone))
    assert run(tmp_path)[0].reason == "pii:0:query"
    assert sets(db, cid) == []


def test_set_made_for_older_brief_is_skipped_not_refused(db, tmp_path):
    """Набор по прежней версии брифа не грузится, но и не код 3: иначе доставка краснела бы на каждом коммите."""
    cid = make(db)
    put(tmp_path, "kuhni", "2026-12-17.json", body_of(db, cid))
    brief = db.get(Brief, cid)
    brief.data = {"services": "Кухни и шкафы", "goal": "заявки", "regions": "Москва"}
    db.commit()
    assert status(run(tmp_path)) == [("topics_skipped", "brief_mismatch")]
    assert sets(db, cid) == []


def test_loaded_set_stays_unchanged_after_brief_changed(db, tmp_path):
    cid = make(db)
    put(tmp_path, "kuhni", "2026-12-17.json", body_of(db, cid))
    assert run(tmp_path)[0].status == "topics_loaded"
    brief = db.get(Brief, cid)
    brief.data = {"services": "Кухни и шкафы", "goal": "заявки", "regions": "Москва"}
    db.commit()
    assert status(run(tmp_path)) == [("topics_unchanged", "")]
    assert len(sets(db, cid)) == 1
    # набор по новой версии брифа загружается как обычно
    put(tmp_path, "kuhni", "2026-12-18.json", body_of(db, cid, topic("как выбрать шкаф для кухни")))
    assert run(tmp_path)[0].status == "topics_loaded" and len(sets(db, cid)) == 2


def test_future_date_in_name_is_refused(db, tmp_path):
    cid = make(db)
    put(tmp_path, "kuhni", "2027-12-17.json", body_of(db, cid))
    assert status(run(tmp_path)) == [("topics_refused", "future_date")]
    put(tmp_path, "kuhni", "2026-12-18.json", body_of(db, cid))  # завтра по UTC допустимо (часовые пояса)
    (tmp_path / "content/kuhni/topics/2027-12-17.json").unlink()
    assert run(tmp_path)[0].status == "topics_loaded"


def test_too_large_file_symlink_and_directory(db, tmp_path):
    cid = make(db)
    put(tmp_path, "kuhni", "2026-12-17.json", "x" * (512 * 1024 + 1))
    assert status(run(tmp_path)) == [("topics_refused", "too_large")]
    d = tmp_path / "content/kuhni/topics"
    (d / "2026-12-17.json").unlink()
    (tmp_path / "secret.json").write_text(json.dumps(body_of(db, cid)), encoding="utf-8")
    (d / "2026-12-17.json").symlink_to(tmp_path / "secret.json")
    assert status(run(tmp_path)) == [("topics_refused", "not_a_file")]
    assert sets(db, cid) == []
    (d / "2026-12-17.json").unlink()
    (d / "2026-12-17.json").mkdir()
    assert status(run(tmp_path)) == [("topics_refused", "not_a_file")]


def test_topics_dir_symlink_is_refused(db, tmp_path):
    cid = make(db)
    out = tmp_path / "elsewhere"
    out.mkdir()
    (out / "2026-12-17.json").write_text(json.dumps(body_of(db, cid)), encoding="utf-8")
    (tmp_path / "content" / "kuhni").mkdir(parents=True)
    (tmp_path / "content/kuhni/topics").symlink_to(out)
    assert status(run(tmp_path)) == [("topics_refused", "not_a_directory")]
    assert sets(db, cid) == []


def test_no_topics_dir_or_no_matching_files_do_nothing(db, tmp_path):
    make(db)
    (tmp_path / "content" / "kuhni").mkdir(parents=True)
    assert run(tmp_path) == []
    put(tmp_path, "kuhni", "readme.json", "{}")
    assert run(tmp_path) == []


def test_clients_are_isolated(db, tmp_path):
    a, b = make(db, "kuhni"), make(db, "okna")
    put(tmp_path, "kuhni", "2026-12-17.json", body_of(db, a, topic("как выбрать кухню")))
    # набор клиента okna сделан по брифу kuhni: не принимается (brief_sha другого клиента)
    put(tmp_path, "okna", "2026-12-17.json", body_of(db, a, topic("как выбрать окно")))
    assert run(tmp_path, "kuhni")[0].status == "topics_loaded"
    assert status(run(tmp_path, "okna")) == [("topics_skipped", "brief_mismatch")]
    assert [ts.topics[0]["query"] for ts in sets(db, a)] == ["как выбрать кухню"] and sets(db, b) == []


def test_client_missing_site_and_hold(db, tmp_path):
    cid = make(db)
    put(tmp_path, "kuhni", "2026-12-17.json", body_of(db, cid))
    hold(db, cid, "suspended")
    assert status(run(tmp_path)) == [("topics_skipped", "service_hold")]
    assert sets(db, cid) == []
    from test_service_hold import release
    release(db, cid)
    assert run(tmp_path)[0].status == "topics_loaded"
    assert status(run(tmp_path, "net-takogo")) == []  # каталога нет совсем
    (tmp_path / "content/nobody/topics").mkdir(parents=True)
    put(tmp_path, "nobody", "2026-12-17.json", "{}")
    assert status(run(tmp_path, "nobody")) == [("topics_skipped", "client_missing")]


def test_dry_run_changes_nothing(db, tmp_path):
    cid = make(db)
    put(tmp_path, "kuhni", "2026-12-17.json", body_of(db, cid))
    assert run(tmp_path, dry_run=True)[0].status == "topics_loaded"
    assert sets(db, cid) == [] and db.scalar(select(func.count()).select_from(PlatformAuditLog)) == 0


def test_rate_limit_is_skipped_and_does_not_hide_code_3(db, tmp_path):
    cid = make(db)
    for i in range(svc.SETS_PER_DAY):
        own = topic("тема номер %s про кухни" % ("а" * i or "я"))
        svc.import_topic_set(db, cid, None, body_of(db, cid, own, source="manual"))
    db.commit()
    put(tmp_path, "kuhni", "2026-12-17.json", body_of(db, cid, topic("совсем новая тема про шкафы")))
    assert status(run(tmp_path)) == [("topics_skipped", "rate_limited")]


def test_release_import_runs_topics_only_when_asked(db, tmp_path):
    cid = make(db)
    put(tmp_path, "kuhni", "2026-12-17.json", body_of(db, cid))
    got = import_release(session_factory(), tmp_path / "content", merge_sha=MERGE)
    assert got["kuhni"] == [] and sets(db, cid) == []
    got = import_release(session_factory(), tmp_path / "content", merge_sha=MERGE, topic_sets=True)
    assert [r.status for r in got["kuhni"]] == ["topics_loaded"] and len(sets(db, cid)) == 1


def test_cli_exit_codes_and_report(db, tmp_path, capsys):
    cid = make(db)
    args = ["import-release", str(tmp_path / "content"), "--merge-sha", MERGE, "--topic-sets"]
    put(tmp_path, "kuhni", "2026-12-17.json", body_of(db, cid))
    assert cli.main(args) == 0
    out = capsys.readouterr().out
    assert "итого: topics_loaded 1" in out
    assert cli.main(args) == 0 and "topics_unchanged 1" in capsys.readouterr().out
    put(tmp_path, "kuhni", "2026-12-18.json", body_of(db, cid, source="manual"))  # нужен человек: код 3
    assert cli.main(args) == 3
    assert "topics_refused 1" in capsys.readouterr().out
    # без флага наборы не читаются: тот же каталог дает «нет файлов»
    assert cli.main(args[:-1]) == 0 and "итого: нет файлов" in capsys.readouterr().out


def test_cli_db_error_is_exit_1(db, tmp_path, capsys, monkeypatch):
    cid = make(db)
    put(tmp_path, "kuhni", "2026-12-17.json", body_of(db, cid))

    def boom(*a, **k):
        raise RuntimeError("секретный текст ошибки kuhni")

    monkeypatch.setattr(svc, "import_delivered_topic_set", boom)
    assert cli.main(["import-release", str(tmp_path / "content"), "--merge-sha", MERGE, "--topic-sets"]) == 1
    out = capsys.readouterr().out
    assert "topics_error\tkuhni\ttopics/2026-12-17.json\t\tRuntimeError" in out and "секретный" not in out


def test_delivered_set_feeds_strategy_like_manual_one(db, tmp_path):
    """Загруженный доставкой набор тот же, что вставленный вручную: действует последний набор сайта."""
    cid = make(db)
    put(tmp_path, "kuhni", "2026-12-17.json", body_of(db, cid))
    run(tmp_path)
    site = svc.site_of(db, cid)
    ts = svc.topic_set_of(db, cid, site)
    assert svc.topic_set_view(db, cid)["topic_set"]["sha256"] == ts.sha256


def test_client_without_site_is_skipped_not_refused(db, tmp_path):
    cid = make(db)
    body = body_of(db, cid)
    from echo_api.models import Site
    db.query(Site).filter(Site.client_id == cid).delete()
    db.commit()
    put(tmp_path, "kuhni", "2026-12-17.json", body)
    assert status(run(tmp_path)) == [("topics_skipped", "no_site")]
