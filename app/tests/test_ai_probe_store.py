"""Замеры нейросетей в базе (Issue #658, #659): запись замера и ответа, срок хранения текста, расходы по попыткам,
показатели и сравнение только внутри версии панели, ограничения базы. Сеть и модели не вызываются: ответы поддельные."""
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, date, datetime, timedelta

import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from test_ai_panel import BRIEF, make_client
from test_tg_channel import blocked

from echo_api import ai_panel_service as svc
from echo_api import ai_probe_store as st
from echo_api import audit_retention
from echo_api.models import AiProbeAnswer, AiProbeRun, AiProbeSpend, now

DAY = date(2026, 12, 16)


def approved_panel(db, slug="shop", url="https://shop.ru", brief=BRIEF):
    cid = make_client(db, slug, url, brief)
    svc.start_draft(db, cid, None)
    svc.approve(db, cid, None)
    db.commit()
    return cid, svc.approved(db, cid)


def general_keys(db, panel):
    return [q.question_key for q in svc.questions_of(db, panel.id) if q.kind == "general"]


def run_of(db, cid, system="alice", planned=DAY, mode="live", kind="search"):
    run = st.create_run(db, cid, system=system, kind=kind, route="direct", planned_for=planned, mode=mode,
                        model="m-1")
    db.commit()
    return run


def fill(db, run, ok=15, mentioned=0, linked=0, partial=0, empty=0):
    """Ответы на general-вопросы: ok полных (mentioned с названием, linked со ссылкой на сайт), partial, empty."""
    keys = general_keys(db, db.get(type(svc.approved(db, run.client_id)), run.panel_id))
    i = 0
    for n in range(ok):
        body = "Ответ номер %d про диваны. " % n
        if n < mentioned:
            body += "Советуем Ромашка. "
        cites = ["https://shop.ru/a"] if n < linked else []
        st.record_answer(db, run, keys[i], text=body, citations=cites)
        i += 1
    for _ in range(partial):
        st.record_answer(db, run, keys[i], text="Обрыв на полусл", complete=False)
        i += 1
    for _ in range(empty):
        st.record_failure(db, run, keys[i], error="timeout", attempts=3)
        i += 1
    db.commit()


# --- замер и ответ ------------------------------------------------------------------------------------------------

def test_run_needs_an_approved_panel_and_one_run_per_system_and_date(db):
    cid = make_client(db)
    with pytest.raises(st.PanelError) as err:
        st.create_run(db, cid, system="alice", kind="search", route="direct", planned_for=DAY, mode="fake")
    assert err.value.code == "no_panel"
    svc.start_draft(db, cid, None)  # черновик не панель для замера
    with pytest.raises(st.PanelError):
        st.create_run(db, cid, system="alice", kind="search", route="direct", planned_for=DAY, mode="fake")
    svc.approve(db, cid, None)
    db.commit()
    for kw in (dict(mode="on"), dict(kind="x"), dict(system=""), dict(route="")):
        args = dict(system="alice", kind="search", route="direct", planned_for=DAY, mode="fake") | kw
        with pytest.raises(st.PanelError) as err:
            st.create_run(db, cid, **args)
        assert err.value.code == "bad_run"
    run = st.create_run(db, cid, system="alice", kind="search", route="direct", planned_for=DAY, mode="fake")
    db.commit()
    assert run.status == "planned" and run.region_requested == "Казань" and run.cost_kop == 0
    with pytest.raises(st.PanelError) as err:
        st.create_run(db, cid, system="alice", kind="search", route="direct", planned_for=DAY, mode="fake")
    assert err.value.code == "run_exists"
    st.create_run(db, cid, system="alice", kind="search", route="direct", planned_for=DAY + timedelta(days=15),
                  mode="fake")
    st.create_run(db, cid, system="perplexity", kind="search", route="gateway", planned_for=DAY, mode="fake")
    db.commit()


def test_record_answer_parses_by_the_panel_aliases_and_keeps_text_sources_and_flags(db):
    cid, panel = approved_panel(db)
    run = run_of(db, cid)
    key = general_keys(db, panel)[0]
    row = st.record_answer(
        db, run, key, text="Лучшие: ООО «Ромашка» (https://shop.ru/about) и Лотос. Еще gvozdika.example",
        citations=[{"url": "https://blog.shop.ru/x", "title": "t"}, "https://other.example/a"], tokens_in=60,
        tokens_out=700, search_calls=2, cost_kop=508, cost_estimated=True)
    db.commit()
    assert row.status == "ok" and row.attempts == 1
    assert (row.brand_mentioned, row.domain_mentioned, row.domain_linked, row.site_linked) == (True, True, True, True)
    assert [c["label"] for c in row.competitors] == ["Лотос"]
    assert [x["who"] for x in row.first_order] == ["client", "competitor"]
    assert row.citations == ["https://blog.shop.ru/x", "https://other.example/a"]
    assert {(x["host"], x["class"]) for x in row.links} == {
        ("shop.ru", "client"), ("blog.shop.ru", "client"), ("other.example", "other")}
    assert row.text.startswith("Лучшие") and (row.tokens_in, row.tokens_out, row.search_calls) == (60, 700, 2)
    assert (row.cost_kop, row.cost_estimated, row.parser_version) == (508, True, st.PARSER_VERSION)
    with pytest.raises(st.PanelError) as err:
        st.record_answer(db, run, key, text="еще раз")
    assert err.value.code == "answer_exists"
    with pytest.raises(st.PanelError) as err:
        st.record_answer(db, run, "zz99", text="нет такого вопроса")
    assert err.value.code == "question_not_found"


def test_empty_and_truncated_answers_are_no_data_not_not_mentioned(db):
    cid, panel = approved_panel(db)
    run = run_of(db, cid)
    k = general_keys(db, panel)
    empty = st.record_answer(db, run, k[0], text="   ", citations=["https://shop.ru/x"])
    partial = st.record_answer(db, run, k[1], text="Ответ оборван на полусл", complete=False)
    failed = st.record_failure(db, run, k[2], error="timeout", attempts=3)
    limit = st.record_failure(db, run, k[3], status="limit", error="limit")
    db.commit()
    assert empty.status == "no_answer" and empty.text is None and empty.citations == [] and empty.error == "empty"
    for row in (empty, failed, limit):
        assert (row.brand_mentioned, row.domain_mentioned, row.domain_linked, row.site_linked) == (None,) * 4
    assert partial.status == "partial" and partial.brand_mentioned is None and partial.site_linked is None
    assert partial.text == "Ответ оборван на полусл"
    with pytest.raises(st.PanelError):
        st.record_failure(db, run, k[4], status="ok", error="x")
    with pytest.raises(st.PanelError):
        st.record_failure(db, run, k[4], error="e" * 33)


def test_database_refuses_an_ok_answer_without_flags_and_flags_without_an_answer(db):
    cid, panel = approved_panel(db)
    run = run_of(db, cid)
    key = general_keys(db, panel)[0]
    base = dict(run_id=run.id, question_key=key, client_id=cid, panel_id=panel.id, asked_at=now(), attempts=1)
    for bad in (dict(status="ok"), dict(status="no_answer", brand_mentioned=False),
                dict(status="limit", site_linked=True),
                dict(status="ok", brand_mentioned=True, domain_mentioned=True, domain_linked=True, site_linked=True,
                     text="x", text_purged_at=now()),
                dict(status="weird"), dict(status="no_answer", attempts=0)):
        with pytest.raises(IntegrityError):
            db.add(AiProbeAnswer(**(base | bad)))
            db.flush()
        db.rollback()


def test_answer_cannot_point_to_another_clients_run_or_question(db):
    a, pa = approved_panel(db, "a", "https://a.ru")
    b, pb = approved_panel(db, "b", "https://b.ru")
    run_a, run_b = run_of(db, a), run_of(db, b)
    key = general_keys(db, pa)[0]
    row = dict(question_key=key, asked_at=now(), status="no_answer", attempts=1)
    for bad in (dict(run_id=run_a.id, client_id=b, panel_id=pa.id),   # чужой клиент у замера
                dict(run_id=run_a.id, client_id=a, panel_id=pb.id),   # панель другого клиента
                dict(run_id=run_b.id, client_id=a, panel_id=pa.id)):  # замер другого клиента
        with pytest.raises(IntegrityError):
            db.add(AiProbeAnswer(**(row | bad)))
            db.flush()
        db.rollback()
    with pytest.raises(IntegrityError):  # вопрос другой панели
        db.add(AiProbeAnswer(**(row | dict(run_id=run_a.id, client_id=a, panel_id=pa.id, question_key="nope"))))
        db.flush()
    db.rollback()
    for bad in (dict(run_id=run_a.id, client_id=b, panel_id=pa.id), dict(run_id=run_b.id, client_id=a, panel_id=pa.id)):
        with pytest.raises(IntegrityError):
            db.add(AiProbeSpend(question_key=key, attempt=1, system="alice", day=DAY, reserved_kop=1, **bad))
            db.flush()
        db.rollback()


# --- срок хранения текста -----------------------------------------------------------------------------------------

def test_text_is_purged_after_400_days_and_flags_stay(db):
    cid, panel = approved_panel(db)
    run = run_of(db, cid)
    k = general_keys(db, panel)
    old = st.record_answer(db, run, k[0], text="Старый ответ про Ромашка и shop.ru", citations=["https://x.example/a"],
                           asked_at=now() - timedelta(days=401))
    edge = st.record_answer(db, run, k[1], text="На границе срока", asked_at=now() - timedelta(days=399))
    fresh = st.record_answer(db, run, k[2], text="Свежий ответ")
    st.record_failure(db, run, k[3], error="timeout", asked_at=now() - timedelta(days=500))
    db.commit()
    assert st.purge_expired_texts(db) == 1
    db.commit()
    db.refresh(old)
    assert old.text is None and old.text_purged_at is not None
    assert (old.brand_mentioned, old.domain_mentioned, old.status) == (True, True, "ok")  # признаки остаются
    assert old.citations == ["https://x.example/a"] and old.links
    assert edge.text and fresh.text
    assert st.purge_expired_texts(db) == 0  # повтор безопасен
    assert st.purge_expired_texts(db, at=now() + timedelta(days=5)) == 1  # через пять дней граница дошла


def test_daily_retention_job_purges_answer_texts(db):
    from echo_api.database import session_factory

    cid, panel = approved_panel(db)
    run = run_of(db, cid)
    st.record_answer(db, run, general_keys(db, panel)[0], text="Старый ответ", asked_at=now() - timedelta(days=450))
    db.commit()
    out = audit_retention.run(session_factory())
    assert out["ai_texts_purged"] == 1
    db.expire_all()
    assert db.scalar(select(AiProbeAnswer.text)) is None


# --- расходы ------------------------------------------------------------------------------------------------------

def test_spend_counts_every_attempt_and_unsettled_reserves_as_spent(db):
    cid, panel = approved_panel(db)
    run = run_of(db, cid)
    k = general_keys(db, panel)
    a1 = st.reserve(db, run, k[0], 1, 600)
    st.settle(db, a1, "answered", actual_kop=508)
    r2 = st.reserve(db, run, k[1], 1, 600)
    st.settle(db, r2, "sent_no_answer")  # запрос ушел, ответа нет: по оценке
    r3 = st.reserve(db, run, k[1], 2, 600)  # повтор: новая попытка и новые деньги
    st.settle(db, r3, "answered", actual_kop=550, estimated=True)
    r4 = st.reserve(db, run, k[2], 1, 600)
    st.settle(db, r4, "not_sent")  # соединение не установлено: резерв снят
    st.reserve(db, run, k[3], 1, 600)  # сбой службы: исхода нет
    db.commit()
    assert st.spent_kop(db, client_id=cid) == 508 + 600 + 550 + 0 + 600
    assert st.spent_kop(db, run_id=run.id) == 2258 and st.spent_kop(db, system="alice") == 2258
    assert st.spent_kop(db, system="perplexity") == 0
    assert st.recompute_cost(db, run) == 2258 and run.cost_estimated is True
    with pytest.raises(st.PanelError) as err:
        st.settle(db, a1, "not_sent")
    assert err.value.code == "already_settled"
    with pytest.raises(st.PanelError):
        st.settle(db, st.reserve(db, run, k[4], 1, 10), "answered")  # факт обязателен
    with pytest.raises(st.PanelError):
        st.settle(db, db.get(AiProbeSpend, (run.id, k[4], 1)), "weird")
    with pytest.raises(st.PanelError):
        st.reserve(db, run, k[5], 1, -1)
    with pytest.raises(st.PanelError):
        st.reserve(db, run, k[5], 1, True)
    with pytest.raises(IntegrityError):  # попытка одна на ключ (замер, вопрос, номер)
        st.reserve(db, run, k[0], 1, 1)
    db.rollback()


def test_spend_by_day_system_and_only_live_runs_count_against_limits(db):
    cid, panel = approved_panel(db)
    live, fake = run_of(db, cid), run_of(db, cid, system="fakesys", mode="fake")
    k = general_keys(db, panel)
    for i, (run, day, amount) in enumerate(((live, date(2026, 12, 1), 100), (live, date(2026, 12, 16), 200),
                                            (fake, date(2026, 12, 16), 999))):
        st.settle(db, st.reserve(db, run, k[i], 1, amount, day=day), "answered", actual_kop=amount)
    db.commit()
    assert st.spent_kop(db, client_id=cid) == 300  # fake не в счет: проверки без денег
    assert st.spent_kop(db, client_id=cid, since=date(2026, 12, 16)) == 200
    assert st.spent_kop(db, system="alice", since=date(2026, 12, 1), until=date(2026, 12, 15)) == 100
    assert st.spent_kop(db, system="fakesys") == 0
    assert st.recompute_cost(db, fake) == 999  # у самого замера сумма считается всегда
    assert st.moscow_day(datetime(2026, 12, 16, 22, 30, tzinfo=UTC)) == date(2026, 12, 17)  # день по Москве


def test_database_refuses_inconsistent_spend_rows(db):
    cid, panel = approved_panel(db)
    run = run_of(db, cid)
    key = general_keys(db, panel)[0]
    base = dict(run_id=run.id, question_key=key, client_id=cid, panel_id=panel.id, system="alice", day=DAY, attempt=1,
                reserved_kop=10)
    for bad in (dict(outcome="answered"), dict(outcome="reserved", actual_kop=5), dict(outcome="weird"),
                dict(reserved_kop=-1), dict(outcome="not_sent", estimated=True), dict(attempt=0),
                dict(outcome="answered", actual_kop=-2)):
        with pytest.raises(IntegrityError):
            db.add(AiProbeSpend(**(base | bad)))
            db.flush()
        db.rollback()


# --- показатели ---------------------------------------------------------------------------------------------------

def test_summary_counts_only_complete_general_answers_and_needs_three_quarters(db):
    cid, panel = approved_panel(db)
    run = run_of(db, cid)
    fill(db, run, ok=12, mentioned=6, linked=3, partial=2, empty=1)
    st.finish_run(db, run, "done", region_applied="Казань")
    db.commit()
    s = st.summary(db, run)
    counts = (s["general_total"], s["general_answered"], s["general_partial"], s["general_no_data"])
    assert counts == (15, 12, 2, 1)
    assert s["conclusion"] is True and s["mention_share"] == 0.5 and s["link_share"] == 0.25
    assert (s["panel_version"], s["mode"]) == (1, "live")
    assert (s["region_applied"], s["region_requested"]) == ("Казань", "Казань")
    # 11 полных ответов из 15 это меньше 75%: вывода нет, долю не показываем
    run2 = run_of(db, cid, planned=DAY + timedelta(days=15))
    fill(db, run2, ok=11, mentioned=11)
    st.finish_run(db, run2, "done")
    db.commit()
    s2 = st.summary(db, run2)
    assert s2["conclusion"] is False and s2["mention_share"] is None and s2["note"] == "small_sample"
    # замер закрыт как «не выполнен: лимит»: в долю не входит, даже если ответов много; причина названа лимитом
    run3 = run_of(db, cid, planned=DAY + timedelta(days=30))
    fill(db, run3, ok=15, mentioned=15)
    st.finish_run(db, run3, "limit")
    db.commit()
    s3 = st.summary(db, run3)
    assert s3["conclusion"] is False and s3["mention_share"] is None and s3["note"] == "limit"


def test_branded_answers_are_a_separate_block_and_never_enter_the_share(db):
    cid, panel = approved_panel(db)
    run = run_of(db, cid)
    fill(db, run, ok=15, mentioned=0)
    branded = [q.question_key for q in svc.questions_of(db, panel.id) if q.kind == "branded"]
    for key in branded:
        st.record_answer(db, run, key, text="Компания Ромашка известна, shop.ru", citations=["https://shop.ru/"])
    st.finish_run(db, run, "done")
    db.commit()
    s = st.summary(db, run)
    assert s["mention_share"] == 0.0 and s["link_share"] == 0.0  # branded не подняли долю
    assert s["branded"] == {"total": 5, "answered": 5, "linked": 5}


def test_trend_breaks_the_series_on_a_new_panel_version_and_hides_fake_runs(db):
    cid, panel = approved_panel(db)
    live1 = run_of(db, cid)
    fill(db, live1, ok=15, mentioned=3)
    st.finish_run(db, live1, "done")
    fake = run_of(db, cid, planned=DAY + timedelta(days=1), mode="fake")
    fill(db, fake, ok=15, mentioned=15)
    st.finish_run(db, fake, "done")
    db.commit()
    svc.start_draft(db, cid, None)
    svc.edit_question(db, cid, "g01", text="Как выбрать диван: на что смотреть в первую очередь?")
    svc.approve(db, cid, None)
    db.commit()
    live2 = run_of(db, cid, planned=DAY + timedelta(days=15))
    fill(db, live2, ok=15, mentioned=9)
    st.finish_run(db, live2, "done")
    db.commit()
    rows = st.trend(db, cid, "alice", "search")
    got = [(r["panel_version"], r["series_break"], r["mention_share"]) for r in rows]
    assert got == [(1, False, 0.2), (2, True, 0.6)]
    assert [r["mode"] for r in st.trend(db, cid, "alice", "search", include_fake=True)] == ["live", "fake", "live"]
    with pytest.raises(st.PanelError) as err:  # сравнение через смену версии запрещено
        st.compare(db, live1, live2)
    assert err.value.code == "not_comparable"
    with pytest.raises(st.PanelError):  # поддельный и настоящий замер не сравниваются
        st.compare(db, live1, fake)
    live3 = run_of(db, cid, planned=DAY + timedelta(days=30))
    fill(db, live3, ok=15, mentioned=12)
    st.finish_run(db, live3, "done")
    db.commit()
    cmp = st.compare(db, live2, live3)
    assert cmp["delta"] == {"mention_share": 0.2, "link_share": 0.0}
    other = run_of(db, cid, system="perplexity", planned=DAY + timedelta(days=30))
    with pytest.raises(st.PanelError):  # разные системы не сравниваются
        st.compare(db, live2, other)


def test_client_tables_list_covers_every_table_of_the_feature(db):
    names = {r[0] for r in db.execute(text(
        "SELECT table_name FROM information_schema.tables WHERE table_schema = 'public' AND table_name LIKE 'ai\\_%' "
        "AND table_name NOT LIKE 'ai\\_bot\\_%'"))}  # ai_bot_*: роботы нейросетей (Issue #611), не замеры
    names -= {"ai_probe_spend_past"}  # суммы удаленных клиентов, без клиента (Issue #627)
    assert names == set(st.CLIENT_TABLES)


def test_deleting_the_client_removes_runs_answers_spend_and_texts(db):
    cid, panel = approved_panel(db)
    run = run_of(db, cid)
    key = general_keys(db, panel)[0]
    st.record_answer(db, run, key, text="Секретный текст ответа")
    st.settle(db, st.reserve(db, run, key, 1, 50), "answered", actual_kop=40)
    db.commit()
    db.execute(text("DELETE FROM client WHERE id = :c"), {"c": cid})
    db.commit()
    for table in st.CLIENT_TABLES:
        assert db.scalar(text("SELECT count(*) FROM %s" % table)) == 0, table
    assert db.scalar(select(AiProbeRun.id)) is None


def test_spend_of_deleted_clients_stays_in_the_common_limit(db):
    """Issue #662, #627: удаление клиента не освобождает общий лимит, суммы двух клиентов за день складываются."""
    spent = {}
    for slug, kop in (("shop", 40), ("salon", 25), ("kafe", 7)):
        cid, panel = approved_panel(db, slug, "https://%s.ru" % slug)
        key = general_keys(db, panel)[0]
        for mode, amount in (("live", kop), ("fake", 1000)):  # один замер системы на дату
            run = run_of(db, cid, mode=mode, planned=DAY + timedelta(days=mode == "fake"))
            st.settle(db, st.reserve(db, run, key, 1, 5000, day=DAY), "answered", actual_kop=amount)
        st.settle(db, st.reserve(db, run_of(db, cid, system="perplexity"), key, 1, 5, day=DAY), "not_sent")
        spent[slug] = cid
    db.commit()

    def common(**kw):
        return st.spent_kop(db, **kw), st.spent_kop(db, system="alice", since=DAY, until=DAY, **kw)

    for slug in ("shop", "salon"):
        st.keep_spend(db, spent[slug])
        db.execute(text("DELETE FROM client WHERE id = :c"), {"c": spent[slug]})
        db.commit()
        assert common() == (72, 72) and common(mode="fake") == (3000, 3000), slug
    assert dict(db.execute(text("SELECT mode, kop FROM ai_probe_spend_past")).all()) == {"live": 65, "fake": 2000}
    assert st.spent_kop(db, system="perplexity") == 0 and st.spent_kop(db, since=DAY + timedelta(days=1)) == 0
    assert st.spent_kop(db, until=DAY - timedelta(days=1)) == 0
    assert st.spent_kop(db, client_id=spent["kafe"]) == 7  # лимит клиента и замера чужих сумм не видит
    last = db.scalar(select(AiProbeRun.id).where(AiProbeRun.system == "alice", AiProbeRun.mode == "live"))
    assert st.spent_kop(db, run_id=last) == 7


def test_answer_that_arrives_during_deletion_is_counted_by_its_real_cost(db):
    """Замер списывает оплату в ту же минуту: удаление ждет его строку и переносит факт, а не резерв."""
    cid, panel = approved_panel(db)
    run = run_of(db, cid)
    row = st.reserve(db, run, general_keys(db, panel)[0], 1, 50, day=DAY)
    db.commit()
    st.settle(db, row, "answered", actual_kop=40)  # строка расхода занята, но еще не сохранена
    bind = db.get_bind()

    def erase():
        with Session(bind=bind) as s:
            st.keep_spend(s, cid)
            s.commit()

    with ThreadPoolExecutor(1) as pool:
        job = pool.submit(erase)
        for _ in range(100):
            if job.done() or blocked(bind):
                break
            time.sleep(0.05)
        db.commit()
        job.result(timeout=10)
    assert db.scalar(text("SELECT kop FROM ai_probe_spend_past")) == 40


# --- недоверенный ответ и закрытый замер (приемка PR 668) -----------------------------------------------------------

def test_nul_in_text_and_sources_does_not_roll_back_the_run(db):
    cid, panel = approved_panel(db)
    run = run_of(db, cid)
    keys = general_keys(db, panel)
    st.record_answer(db, run, keys[0], text="Первый ответ про диваны")
    row = st.record_answer(db, run, keys[1], text="Ответ\x00 с нулем Ромашка",
                           citations=["https://shop.ru/a\x00b", "\x00"])
    db.commit()  # раньше DataError: вся транзакция замера откатывалась
    assert "\x00" not in row.text and row.citations == ["https://shop.ru/ab"]
    assert row.brand_mentioned is True
    assert db.get(AiProbeAnswer, (run.id, keys[0])) is not None


def test_sources_are_stored_as_bounded_strings_only(db):
    cid, panel = approved_panel(db)
    run = run_of(db, cid)
    keys = general_keys(db, panel)
    junk = ["https://shop.ru/ok", "https://x.ru/" + "a" * 5000, {"url": {"x": [1, 2]}}, None, 7, {"url": "https://b.ru/u"},
            "mailto:a@b.ru"]
    row = st.record_answer(db, run, keys[0], text="Ответ про диваны", citations=junk)
    assert row.citations == ["https://shop.ru/ok", "https://b.ru/u", "mailto:a@b.ru"]
    many = st.record_answer(db, run, keys[1], text="Ответ про матрасы",
                            citations=["https://s%d.ru/" % i for i in range(300)])
    assert len(many.citations) == 100
    nodict = st.record_answer(db, run, keys[2], text="Ответ про шкафы", citations={"a": 1})
    assert nodict.citations == []
    with pytest.raises(st.PanelError):
        st.record_failure(db, run, keys[3], error="bad\x00")


def test_closed_run_cannot_be_reopened_or_written_to(db):
    cid, panel = approved_panel(db)
    run = run_of(db, cid)
    keys = general_keys(db, panel)
    st.finish_run(db, run, "limit")
    with pytest.raises(st.PanelError) as err:
        st.finish_run(db, run, "done")
    assert err.value.code == "already_finished" and run.status == "limit"
    for call in (lambda: st.record_answer(db, run, keys[0], text="Ответ про диваны"),
                 lambda: st.record_failure(db, run, keys[0], error="timeout"),
                 lambda: st.reserve(db, run, keys[0], 1, 100)):
        with pytest.raises(st.PanelError) as err:
            call()
        assert err.value.code == "run_finished"
    assert st.summary(db, run)["conclusion"] is False


def test_a_limit_answer_blocks_the_conclusion_even_in_a_done_run(db):
    cid, panel = approved_panel(db)
    run = run_of(db, cid)
    keys = general_keys(db, panel)
    fill(db, run, ok=12, mentioned=4)
    st.record_failure(db, run, keys[12], status="limit", error="limit")
    st.finish_run(db, run, "done")
    db.commit()
    out = st.summary(db, run)
    assert out["conclusion"] is False and out["mention_share"] is None and out["note"] == "limit"


def test_spend_after_close_updates_the_run_cost_and_attempt_is_checked(db):
    cid, panel = approved_panel(db)
    run = run_of(db, cid)
    key = general_keys(db, panel)[0]
    row = st.reserve(db, run, key, 1, 500)
    with pytest.raises(st.PanelError):
        st.reserve(db, run, key, 10, 500)
    st.finish_run(db, run, "failed")
    assert run.cost_kop == 500
    st.settle(db, row, "not_sent")
    assert run.cost_kop == 0


def test_run_key_includes_the_kind_of_the_system(db):
    cid, _ = approved_panel(db)
    run_of(db, cid, kind="search")
    run_of(db, cid, kind="model")
    with pytest.raises(st.PanelError) as err:
        run_of(db, cid, kind="search")
    assert err.value.code == "run_exists"
