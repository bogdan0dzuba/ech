"""Замеры нейросетей: провайдеры, лимиты, атомарный резерв, повторы, планировщик (Issue #661, решение 146 предв.).
Сети и платных адаптеров нет: только поддельный адаптер `FakeProvider` и режимы off и fake."""
import logging
import threading
from datetime import date, datetime, timedelta, timezone

import pytest
from sqlalchemy import delete, select, update
from test_ai_probe_store import DAY, approved_panel

from echo_api import ai_probe_limits as lim
from echo_api import ai_probe_runner as rn
from echo_api import ai_probe_store as st
from echo_api import collect_budget as cb
from echo_api.ai_panel import PanelError
from echo_api.ai_providers import (
    REGISTRY,
    Answer,
    FakeProvider,
    LiveDisabled,
    NotSent,
    ProviderError,
    Retryable,
    SentNoAnswer,
    error_code,
    model_state,
    normalize,
    quote_kop,
)
from echo_api.database import session_factory
from echo_api.models import AiProbeAnswer, AiProbeRun, AiProbeSpend, AppUser, PlatformAuditLog, PlatformSetting

QUESTION_TEXTS = "Как выбрать диван"  # часть текста вопросов панели: не должна попасть в журнал и оповещения


class Notes:
    """Поддельные оповещения: запоминает тексты и возвращает ответ Telegram."""

    def __init__(self, ok=True):
        self.items, self.ok = [], ok

    def __call__(self, text):
        self.items.append(text)
        return self.ok


def make_user(db, role="super_admin", uid="b1"):
    user = AppUser(yandex_uid=uid, yandex_login=uid, display_name=uid, platform_role=role)
    db.add(user)
    db.commit()
    return user


def set_limits(db, boss, total=40_000, client=40_000, day=40_000, system=40_000, name="fake"):
    lim.set_limit(db, boss, "total_month", total)
    lim.set_limit(db, boss, "client_month", client)
    lim.set_limit(db, boss, "day_total", day)
    lim.set_limit(db, boss, "system_month", system, system=name)
    db.commit()


def new_run(db, cid, system="fake", mode="fake", planned=None):
    run = st.create_run(db, cid, system=system, kind="search", route="fake", planned_for=planned or DAY, mode=mode)
    db.commit()
    return run


@pytest.fixture(autouse=True)
def clean_registry(monkeypatch):
    REGISTRY.clear()
    monkeypatch.delenv(lim.MODE_ENV, raising=False)
    yield
    REGISTRY.clear()


@pytest.fixture
def ready(db):
    """Клиент с утвержденной панелью (15 general и 5 branded), суперадмин и лимиты, хватающие на замер."""
    boss = make_user(db)
    cid, _ = approved_panel(db)
    set_limits(db, boss)
    return boss, cid


@pytest.fixture
def two(db, ready):
    """То же и второй клиент с панелью: два замера одной системы за запуск."""
    approved_panel(db, "second", "https://second.ru")
    return ready


def spent_rows(db, run):
    return list(db.scalars(select(AiProbeSpend).where(AiProbeSpend.run_id == run.id)
                           .order_by(AiProbeSpend.question_key, AiProbeSpend.attempt)))


# --- выключатель и режимы ------------------------------------------------------------------------------------------

def test_mode_is_off_by_default_and_for_unknown_values(monkeypatch):
    assert lim.mode() == "off"
    for raw in ("", "on", "true", "1", "FAKE2", None, 5):
        assert lim.mode(raw) == "off"
    assert lim.mode("fake") == lim.mode(" Fake ") == "fake"
    assert lim.mode("live") == "live"
    monkeypatch.setenv(lim.MODE_ENV, "fake")
    assert lim.mode() == "fake"
    monkeypatch.setenv(lim.MODE_ENV, "whatever")
    assert lim.mode() == "off"


def test_off_and_live_without_the_flag_do_nothing(db, ready):
    boss, cid = ready
    REGISTRY.register(FakeProvider())
    notes = Notes()
    assert rn.run_due(session_factory(), mode_value="off", notify=notes) == {"off": 1}
    assert rn.run_due(session_factory(), notify=notes) == {"off": 1}  # без переменной тоже off
    assert rn.run_due(session_factory(), mode_value="live", notify=notes) == {"live_off": 1}  # флага суперадмина нет
    assert db.scalar(select(AiProbeRun.id)) is None and db.scalar(select(AiProbeSpend.run_id)) is None
    assert notes.items == []


def test_live_run_and_live_adapter_refuse_before_request(db, ready):
    boss, cid = ready
    provider = FakeProvider()
    live_run = new_run(db, cid, mode="live")
    with pytest.raises(LiveDisabled):
        rn.execute_run(db, live_run, provider, notify=Notes())
    fake_run = new_run(db, cid, planned=DAY + timedelta(days=15))
    paid = FakeProvider()
    paid.live = True
    with pytest.raises(LiveDisabled):
        rn.execute_run(db, fake_run, paid, notify=Notes())
    assert provider.calls == paid.calls == []
    db.refresh(live_run)
    db.refresh(fake_run)
    assert live_run.status == fake_run.status == "planned"
    assert db.scalar(select(AiProbeSpend.run_id)) is None


# --- провайдеры и разбор ответа -----------------------------------------------------------------------------------

def test_normalize_cleans_untrusted_service_fields_and_numbers():
    raw = Answer(text="Ответ\x00 тут", citations=["https://a.ru/\x00x", 5, "https://" + "b" * 3000],
                 model="gpt\x00-5" + "м" * 300, model_version="\x00\x01\x02", region_applied="Казань\x00\n" + "я" * 200,
                 tokens_in=-4, tokens_out=3 * 10**10, search_calls=True, cost_kop=-1)
    got = normalize(raw)
    assert got.text == "Ответ тут" and got.citations == ["https://a.ru/x"]
    assert len(got.model) == 100 and "\x00" not in got.model and got.model.startswith("gpt-5м")
    assert got.model_version is None  # одни управляющие знаки: «нет данных», а не пустая строка
    assert len(got.region_applied) == 100 and got.region_applied.startswith("Казаньяяя")
    assert got.tokens_in is None and got.tokens_out is None and got.search_calls is None and got.cost_kop is None
    assert normalize("не ответ").text == "" and normalize(None).model is None
    assert normalize(Answer(text=None, complete=False)).complete is False


def test_clean_label_and_run_fields_survive_nul_and_long_values(db):
    assert st.clean_label("a\x00b") == "ab" and st.clean_label("\ud800x") == "x"  # одиночный суррогат
    assert st.clean_label(7) is None and st.clean_label("   ") is None and st.clean_label("\x00") is None
    assert len(st.clean_label("я" * 500)) == 100
    cid, _ = approved_panel(db)
    run = st.create_run(db, cid, system="alice", kind="search", route="direct", planned_for=DAY, mode="fake",
                        model="m\x00" + "x" * 300, model_version="v\x00")
    st.finish_run(db, run, "done", region_applied="Москва\x00" + "я" * 200)
    db.commit()
    db.refresh(run)
    assert run.model.startswith("mxxx") and len(run.model) == 100 and run.model_version == "v"
    assert run.region_applied.startswith("Москва") and len(run.region_applied) == 100
    for bad in (dict(system="s" * 33), dict(route="r" * 33), dict(system=5)):
        args = dict(system="alice", kind="search", route="direct", planned_for=DAY + timedelta(days=1),
                    mode="fake") | bad
        with pytest.raises(PanelError) as err:
            st.create_run(db, cid, **args)
        assert err.value.code == "bad_run"


def test_quote_must_be_a_non_negative_integer():
    class Bad(FakeProvider):
        def __init__(self, value):
            super().__init__()
            self.value = value

        def quote(self, question):
            if isinstance(self.value, Exception):
                raise self.value
            return self.value

    for value in (-1, 1.5, True, "5", None, 10**10, RuntimeError("секрет")):
        with pytest.raises(ProviderError):
            quote_kop(Bad(value), None)
    assert quote_kop(Bad(0), None) == 0 and quote_kop(Bad(250), None) == 250


def test_registry_checks_adapters_and_error_codes_hide_text():
    REGISTRY.register(FakeProvider("alice", "search", "yandex"))
    REGISTRY.register(FakeProvider("deepseek", "model", "direct"))
    assert REGISTRY.get("alice", "search") and REGISTRY.get("alice", "model") is None
    assert [p.system for p in REGISTRY.all(live=False)] == ["alice", "deepseek"] and REGISTRY.all(live=True) == []
    for system, kind in (("Alice", "search"), ("a b", "search"), ("alice", "x"), ("", "search")):
        with pytest.raises(ValueError):
            REGISTRY.register(FakeProvider(system, kind))
    assert error_code(NotSent()) == "not_sent" and error_code(SentNoAnswer("текст")) == "sent_no_answer"
    assert error_code(RuntimeError("ключ sk-123")) == "error"


# --- лимиты: кто задает и в каких пределах -----------------------------------------------------------------------

def test_only_super_admin_sets_limits_and_every_change_is_journaled(db):
    admin, client = make_user(db, "admin", "a1"), make_user(db, "client", "c1")
    cid, _ = approved_panel(db)
    for who in (admin, client, None):
        with pytest.raises(lim.LimitError) as err:
            lim.set_limit(db, who, "day_total", 100)
        assert err.value.status == 403
        with pytest.raises(lim.LimitError):
            lim.set_live(db, who, False)
    assert db.scalar(select(PlatformAuditLog.id)) is None
    boss = make_user(db)
    lim.set_limit(db, boss, "day_total", 700)
    lim.set_limit(db, boss, "day_total", 900)
    lim.set_limit(db, boss, "system_month", 5000, system="alice")
    db.commit()
    rows = db.scalars(select(PlatformAuditLog).where(PlatformAuditLog.action == "ai_probe.limit")
                      .order_by(PlatformAuditLog.id)).all()
    assert [(r.object_id, r.detail["direction"], r.detail["system"], r.detail["decision"])
            for r in rows] == [("day_total", "up", None, "B14.16"), ("day_total", "up", None, "B14.16"),
                               ("system_month", "up", "alice", "B14.16")]
    lim.set_limit(db, boss, "day_total", 100)
    lim.set_limit(db, boss, "day_total", 100)
    db.commit()
    last = db.scalars(select(PlatformAuditLog.detail).where(PlatformAuditLog.action == "ai_probe.limit")
                      .order_by(PlatformAuditLog.id.desc()).limit(2)).all()
    assert [d["direction"] for d in last] == ["same", "down"]
    # суммы в журнал не попадают: его видит admin без раздела finance (docs/ADMIN.md), приемка PR 675
    everything = db.scalars(select(PlatformAuditLog.detail).where(PlatformAuditLog.action.like("ai_probe.%"))).all()
    assert all(not any(k.endswith("_kop") or k in ("kop", "amount") for k in d) for d in everything)
    assert not any(isinstance(v, int) and not isinstance(v, bool) for d in everything for v in d.values())
    assert lim.load(db).day_total == 100 and lim.load(db).system_month == {"alice": 5000}


def test_limit_inputs_and_owner_cap(db):
    boss = make_user(db)
    approved_panel(db)  # один клиент с панелью: общий предел 455 руб.
    assert lim.CLIENT_MONTH_CAP_KOP == 45_500 and lim.total_cap(db) == 45_500
    lim.set_limit(db, boss, "client_month", 45_500)
    lim.set_limit(db, boss, "total_month", 45_500)
    cases = [("client_month", 45_501, None, "over_owner_cap"), ("total_month", 45_501, None, "over_owner_cap"),
             ("day_total", -1, None, "bad_amount"), ("day_total", True, None, "bad_amount"),
             ("day_total", 1.5, None, "bad_amount"), ("day_total", 10**10, None, "bad_amount"),
             ("nope", 1, None, "bad_limit"), ("day_total", 1, "alice", "bad_system"),
             ("system_month", 1, None, "bad_system"), ("system_month", 1, "A l", "bad_system")]
    for name, kop, system, code in cases:
        with pytest.raises(lim.LimitError) as err:
            lim.set_limit(db, boss, name, kop, system=system)
        assert err.value.code == code, (name, kop, system)
    db.rollback()
    # общий предел растет вместе с числом клиентов с панелью
    approved_panel(db, "second", "https://second.ru")
    assert lim.total_cap(db) == 91_000
    lim.set_limit(db, boss, "total_month", 91_000)
    with pytest.raises(lim.LimitError):
        lim.set_limit(db, boss, "total_month", 91_001)


def test_values_above_the_owner_cap_do_not_act_and_zero_means_forbidden(db):
    make_user(db)
    approved_panel(db)
    for key, value in (("total_month", "99999999"), ("client_month", "99999999"), ("day_total", "5"),
                       ("system_month.fake", "x"), ("system_month.Bad Name", "5")):
        db.add(PlatformSetting(key=lim.PREFIX + key, value=value))
    db.commit()
    eff = lim.effective(db)
    assert eff.total_month == 45_500 and eff.client_month == 45_500 and eff.day_total == 5
    assert eff.system_month == {"fake": 0}  # нечисло это ноль: запрещено
    assert lim.load(db).total_month == 99_999_999  # заданное значение видно, но действует меньшее


def test_live_flag_needs_a_nonzero_monthly_budget_and_is_journaled(db):
    boss = make_user(db)
    approved_panel(db)
    with pytest.raises(lim.LimitError) as err:
        lim.set_live(db, boss, True)
    assert err.value.code == "no_budget" and not lim.live_flag(db)
    with pytest.raises(lim.LimitError):
        lim.set_live(db, boss, "yes")
    lim.set_limit(db, boss, "total_month", 1000)
    with pytest.raises(lim.LimitError):
        lim.set_live(db, boss, True)  # клиентский лимит тоже нужен
    lim.set_limit(db, boss, "client_month", 1000)
    assert lim.set_live(db, boss, True) is True and lim.live_flag(db)
    lim.set_live(db, boss, False)
    db.commit()
    assert not lim.live_flag(db)
    acts = db.scalars(select(PlatformAuditLog.detail).where(PlatformAuditLog.action == "ai_probe.live")
                      .order_by(PlatformAuditLog.id)).all()
    assert [a["enabled"] for a in acts] == [True, False]


# --- замер: деньги, повторы, лимиты -------------------------------------------------------------------------------

def test_happy_path_run_costs_by_attempt_and_gives_a_conclusion(db, ready):
    boss, cid = ready
    provider = FakeProvider(price_kop=100, script=[lambda q: Answer(text="Советуем Ромашка, ссылка https://shop.ru/a",
                                                                    citations=["https://shop.ru/a"], model="fake-2",
                                                                    region_applied="Казань")] * 20)
    run = new_run(db, cid)
    notes = Notes()
    assert rn.execute_run(db, run, provider, notify=notes) == "done"
    db.refresh(run)
    assert run.status == "done" and run.cost_kop == 2000 and not run.cost_estimated
    assert run.model == "fake-2" and run.region_applied == "Казань"
    rows = spent_rows(db, run)
    assert len(rows) == 20 and {r.outcome for r in rows} == {"answered"} and {r.attempt for r in rows} == {1}
    assert all(r.reserved_kop == 100 and r.actual_kop == 100 and not r.estimated for r in rows)
    summary = st.summary(db, run)
    assert summary["conclusion"] is True and summary["mention_share"] == 1.0 and summary["link_share"] == 1.0
    assert st.spent_kop(db) == 0 and st.spent_kop(db, mode="fake") == 2000  # fake не расходует настоящий бюджет
    assert notes.items == []


@pytest.mark.parametrize("system, asked", [("perplexity", 15), ("alice", 20), ("gigachat", 20), ("new_one", 15)])
def test_questions_with_a_persons_name_do_not_leave_russia(db, ready, system, asked):
    """Панель с названием ИП утвердили с ответом по передаче за границу: зарубежной системе такие вопросы не уходят."""
    _, cid = ready
    run = st.create_run(db, cid, system=system, kind="search", route="fake", planned_for=DAY, mode="fake")
    for q in rn.svc.questions_of(db, run.panel_id):
        if q.kind == "branded":
            q.text = "%s: что известно об ИП Иванов Иван?" % q.question_key
    db.commit()
    got = rn.questions_of(db, run)
    assert len(got) == asked and any("Иванов" in q.text for q in got) == (asked == 20)
    for q in rn.svc.questions_of(db, run.panel_id):
        if q.kind == "branded":  # проверка панели такое имя не узнает, метки узнают
            q.text = "%s: хвалят ли психолога Эльвиру Каримову?" % q.question_key
    db.commit()
    assert len(rn.questions_of(db, run)) == asked


def test_cost_not_reported_by_the_system_is_an_estimate_with_a_mark(db, ready):
    boss, cid = ready
    provider = FakeProvider(price_kop=100, report_cost=False)
    run = new_run(db, cid)
    assert rn.execute_run(db, run, provider, notify=Notes()) == "done"
    db.refresh(run)
    rows = spent_rows(db, run)
    assert all(r.estimated and r.actual_kop == 100 for r in rows) and run.cost_estimated and run.cost_kop == 2000


def test_zero_limits_forbid_the_request_before_any_call(db):
    cid, _ = approved_panel(db)  # лимитов нет: все нули
    provider = FakeProvider()
    run = new_run(db, cid)
    notes = Notes()
    assert rn.execute_run(db, run, provider, notify=notes) == "limit"
    db.refresh(run)
    assert run.status == "limit" and provider.calls == [] and spent_rows(db, run) == []
    assert db.scalar(select(AiProbeAnswer.run_id)) is None
    assert len(notes.items) == 1 and QUESTION_TEXTS not in notes.items[0] and "fake" in notes.items[0]
    summary = st.summary(db, run)
    assert summary["conclusion"] is False and summary["note"] == "limit"


@pytest.mark.parametrize("which,kwargs", [
    ("total_month", dict(total=1999)), ("client_month", dict(client=1999)), ("day_total", dict(day=1999)),
    ("system_month", dict(system=1999))])
def test_run_does_not_start_if_any_limit_cannot_cover_one_attempt_per_question(db, which, kwargs):
    boss = make_user(db)
    cid, _ = approved_panel(db)
    set_limits(db, boss, **kwargs)
    provider = FakeProvider(price_kop=100)
    run = new_run(db, cid)
    notes = Notes()
    assert rn.execute_run(db, run, provider, notify=notes) == "limit"
    db.refresh(run)
    assert run.status == "limit" and provider.calls == [] and spent_rows(db, run) == []  # частичного замера нет
    assert lim.LIMIT_WORDS[which] in notes.items[0]
    exactly = dict(total=40_000, client=40_000, day=40_000, system=40_000) | {
        {"total_month": "total", "client_month": "client", "day_total": "day", "system_month": "system"}[which]: 2000}
    set_limits(db, boss, **exactly)
    run2 = new_run(db, cid, planned=DAY + timedelta(days=15))
    assert rn.execute_run(db, run2, FakeProvider(price_kop=100), notify=Notes()) == "done"  # ровно на замер хватает


def test_limit_reached_mid_run_keeps_answers_and_spend_and_excludes_the_run_from_the_share(db, ready):
    boss, cid = ready
    set_limits(db, boss, total=4000, client=4000, day=4000, system=4000)
    # цена вопроса оценена в 100, а система берет 250: проверка по оценке пускает дальше, пока факт не выбрал лимит
    provider = FakeProvider(price_kop=100, script=[lambda q: Answer(text="Советуем Ромашка", cost_kop=250)] * 30)
    run = new_run(db, cid)
    notes = Notes()
    assert rn.execute_run(db, run, provider, notify=notes) == "limit"
    db.refresh(run)
    answers = db.scalars(select(AiProbeAnswer).where(AiProbeAnswer.run_id == run.id)).all()
    assert run.status == "limit" and sorted(a.status for a in answers).count("ok") == 16
    assert sorted(a.status for a in answers).count("limit") == 1 and len(answers) == 17
    assert len(provider.calls) == 16  # запроса на 17-й вопрос не было
    assert sum(r.actual_kop for r in spent_rows(db, run) if r.outcome == "answered") == 4000  # строки остались
    summary = st.summary(db, run)
    assert summary["general_answered"] == 15 and summary["conclusion"] is False
    assert summary["mention_share"] is None and summary["note"] == "limit"  # в долю упоминаний не входит
    assert len(st.trend(db, cid, "fake", "search", include_fake=True)) == 1
    assert any("осталось" in n and QUESTION_TEXTS not in n for n in notes.items)


def test_not_sent_is_free_and_a_retry_is_a_new_paid_attempt(db, ready):
    boss, cid = ready
    provider = FakeProvider(price_kop=100, script=[None, NotSent(), Retryable("перегрузка"), None])
    run = new_run(db, cid)
    assert rn.execute_run(db, run, provider, notify=Notes()) == "done"
    rows = [r for r in spent_rows(db, run) if r.question_key == "g02"]
    assert [(r.attempt, r.outcome) for r in rows] == [(1, "not_sent"), (2, "sent_no_answer"), (3, "answered")]
    assert st.spent_kop(db, run_id=run.id, mode="fake") == 0 + 100 + 100 + 19 * 100  # not_sent ничего не стоит
    answer = db.get(AiProbeAnswer, (run.id, "g02"))
    assert answer.status == "ok" and answer.attempts == 3


def test_retryable_errors_count_as_sent_and_after_two_retries_there_is_no_answer(db, ready, caplog):
    boss, cid = ready
    boom = [Retryable("sk-secret-key https://api.example/?key=abc")] * 3
    provider = FakeProvider(price_kop=100, script=[None] + boom)
    run = new_run(db, cid)
    with caplog.at_level(logging.DEBUG):
        assert rn.execute_run(db, run, provider, notify=Notes()) == "done"
    rows = [r for r in spent_rows(db, run) if r.question_key == "g02"]
    assert [r.outcome for r in rows] == ["sent_no_answer"] * 3  # отказ поставщика оплачен по оценке
    assert provider.calls[:5] == ["g01", "g02", "g02", "g02", "g03"]  # не больше двух повторов
    answer = db.get(AiProbeAnswer, (run.id, "g02"))
    assert answer.status == "no_answer" and answer.attempts == 3 and answer.error == "retryable"
    assert st.spent_kop(db, run_id=run.id, mode="fake") == 300 + 19 * 100  # три попытки оплачены по оценке
    summary = st.summary(db, run)
    assert summary["general_answered"] == 14 and summary["general_no_data"] == 1  # «нет ответа» не «не упомянут»
    assert summary["conclusion"] is True  # 14 из 15 это не меньше 75%
    logged = caplog.text
    assert "sk-secret" not in logged and "api.example" not in logged and QUESTION_TEXTS not in logged


def test_timeout_cut_connection_and_unknown_errors_are_paid_once_and_not_repeated(db, ready, caplog):
    """Решение 984, раздел 4.4: таймаут и обрыв не повторяются (запрос мог быть оплачен), повторяет только то, что
    адаптер пометил `Retryable`; `NotSent` повторяется бесплатно."""
    boss, cid = ready
    for n, exc, code in ((0, ConnectionResetError("sk-secret-key https://api.example/?key=abc"), "error"),
                         (1, TimeoutError(), "error"), (2, SentNoAnswer("обрыв"), "sent_no_answer"),
                         (3, ProviderError("x"), "provider_error")):
        provider = FakeProvider(price_kop=100, script=[exc])
        run = new_run(db, cid, planned=DAY + timedelta(days=20 * n))
        with caplog.at_level(logging.DEBUG):
            assert rn.execute_run(db, run, provider, notify=Notes()) == "done"
        rows = [r for r in spent_rows(db, run) if r.question_key == "g01"]
        assert [(r.attempt, r.outcome) for r in rows] == [(1, "sent_no_answer")]
        assert provider.calls[:2] == ["g01", "g02"]  # повтора нет, сразу следующий вопрос
        answer = db.get(AiProbeAnswer, (run.id, "g01"))
        assert answer.status == "no_answer" and answer.attempts == 1 and answer.error == code
        assert st.spent_kop(db, run_id=run.id, mode="fake") == 100 + 19 * 100
    assert "sk-secret" not in caplog.text and "api.example" not in caplog.text


def test_not_sent_then_a_plain_error_stops_after_the_second_attempt(db, ready):
    boss, cid = ready
    provider = FakeProvider(price_kop=100, script=[NotSent(), ProviderError("x"), None])
    run = new_run(db, cid)
    rn.execute_run(db, run, provider, notify=Notes())
    rows = [r for r in spent_rows(db, run) if r.question_key == "g01"]
    assert [(r.attempt, r.outcome) for r in rows] == [(1, "not_sent"), (2, "sent_no_answer")]
    assert db.get(AiProbeAnswer, (run.id, "g01")).attempts == 2


def test_unknown_model_name_stops_the_run_before_any_spend(db, ready):
    boss, cid = ready
    notes = Notes()
    provider = FakeProvider(price_kop=100, model_ok=False)
    run = new_run(db, cid)
    assert rn.execute_run(db, run, provider, notify=notes) == "failed"
    db.refresh(run)
    assert run.status == "failed" and run.started_at is not None
    assert provider.calls == [] and provider.model_checks == 1 and spent_rows(db, run) == []
    assert len(notes.items) == 1 and "имя модели" in notes.items[0] and QUESTION_TEXTS not in notes.items[0]


def test_unknown_model_does_not_overwrite_a_run_another_copy_already_started(db, ready):
    """Приемка «сломай» Ж1: замер, взятый в работу другой копией службы, не закрывается как «не начат»."""
    boss, cid = ready
    notes = Notes()
    run = new_run(db, cid)
    assert run.status == "planned"  # копия B держит объект planned
    db.execute(update(AiProbeRun).where(AiProbeRun.id == run.id).values(status="running")
               .execution_options(synchronize_session=False))  # копия A уже взяла замер (в памяти еще planned)
    provider = FakeProvider(price_kop=100, model_ok=False)
    with pytest.raises(PanelError) as err:
        rn.execute_run(db, run, provider, notify=notes)
    assert err.value.code == "already_started" and notes.items == [] and provider.calls == []
    db.expire_all()
    assert db.get(AiProbeRun, run.id).status == "running"


def test_model_list_unavailable_keeps_the_run_planned_until_the_next_start(db, ready):
    boss, cid = ready
    provider = FakeProvider(price_kop=100, model_ok=OSError("sk-secret список недоступен"))
    run = new_run(db, cid)
    assert rn.execute_run(db, run, provider, notify=Notes()) == "model_unavailable"
    db.refresh(run)
    assert run.status == "planned" and provider.calls == [] and spent_rows(db, run) == []
    provider.model_ok = True
    assert rn.execute_run(db, run, provider, notify=Notes()) == "done"
    assert provider.model_checks == 2


def test_model_check_is_optional_and_none_means_not_checked():
    class Bare:
        system, kind, route, live = "x", "search", "r", False

    assert model_state(Bare()) == "ok"
    assert model_state(FakeProvider(model_ok=None)) == model_state(FakeProvider(model_ok=True)) == "ok"
    assert model_state(FakeProvider(model_ok=False)) == "unknown"
    assert model_state(FakeProvider(model_ok=KeyError("x"))) == "unavailable"


def test_the_service_counts_a_planned_run_that_waits_for_the_model_list(db, two):
    boss, cid = two
    provider = FakeProvider(price_kop=100, model_ok=OSError("x"))
    REGISTRY.register(provider)
    result = rn.run_due(session_factory(), mode_value="fake", day=date(2026, 12, 28), notify=Notes())
    assert result["model_unavailable"] == 2 and result["planned"] == 2 and provider.calls == []
    provider.model_ok = True  # список снова доступен: те же замеры выполняются следующим запуском
    again = rn.run_due(session_factory(), mode_value="fake", day=date(2026, 12, 28), notify=Notes())
    assert again["planned"] == 0 and again["done"] == 2


def test_small_sample_has_no_conclusion(db, ready):
    boss, cid = ready
    script = [None] + [ProviderError("x")] * 4 + [None] * 100  # 4 general-вопроса подряд без ответа
    provider = FakeProvider(price_kop=100, script=script)
    run = new_run(db, cid)
    rn.execute_run(db, run, provider, notify=Notes())
    summary = st.summary(db, run)
    assert summary["general_answered"] == 11 and summary["conclusion"] is False
    assert summary["note"] == "small_sample" and summary["mention_share"] is None


def test_retry_takes_only_the_money_left_over_from_other_questions(db, ready):
    boss, cid = ready
    set_limits(db, boss, total=2100, client=2100, day=2100, system=2100)
    provider = FakeProvider(price_kop=100, script=[None, Retryable(), Retryable()])
    run = new_run(db, cid)
    assert rn.execute_run(db, run, provider, notify=Notes()) == "done"
    # лишних денег на один повтор: второй отказ закрывает вопрос, а не весь замер
    assert provider.calls[:4] == ["g01", "g02", "g02", "g03"]
    assert st.spent_kop(db, run_id=run.id, mode="fake") == 2100


def test_killed_service_leaves_the_reserve_spent_by_estimate(db, ready):
    boss, cid = ready
    killed = FakeProvider(price_kop=100, script=[KeyboardInterrupt()])
    run = new_run(db, cid)
    with pytest.raises(KeyboardInterrupt):
        rn.execute_run(db, run, killed, notify=Notes())
    db.rollback()
    db.refresh(run)
    rows = spent_rows(db, run)
    assert run.status == "running" and [r.outcome for r in rows] == ["reserved"]  # исхода нет
    assert st.spent_kop(db, mode="fake") == 100  # резерв без факта считается потраченным по оценке
    assert st.fail_stale_runs(db, older_than=timedelta(0)) == 1
    db.commit()
    db.refresh(run)
    assert run.status == "failed" and run.cost_kop == 100 and run.cost_estimated  # резерв сам не возвращается
    assert spent_rows(db, run)[0].outcome == "reserved"
    assert st.fail_stale_runs(db, older_than=timedelta(0)) == 0


def test_a_started_run_cannot_be_started_twice(db, ready):
    boss, cid = ready
    run = new_run(db, cid)
    st.start_run(db, run)
    db.commit()
    with pytest.raises(PanelError) as err:
        st.start_run(db, run)
    assert err.value.code == "already_started"
    with pytest.raises(PanelError):
        rn.execute_run(db, run, FakeProvider(), notify=Notes())


def test_provider_failures_before_the_run_close_it_without_spending(db, ready):
    boss, cid = ready

    class NoQuote(FakeProvider):
        def quote(self, question):
            raise RuntimeError("секрет")

    run = new_run(db, cid)
    assert rn.execute_run(db, run, NoQuote(), notify=Notes()) == "failed"
    db.refresh(run)
    assert run.status == "failed" and spent_rows(db, run) == []


def test_untrusted_answer_fields_do_not_break_the_run_transaction(db, ready):
    boss, cid = ready
    evil = Answer(text="Ответ\x00 про Ромашка", citations=["https://shop.ru/\x00"], model="m\x00" + "я" * 400,
                  model_version="\x00" * 5, region_applied="Р\x00" + "я" * 400, tokens_in=-1, search_calls=10**6,
                  cost_kop=100)
    run = new_run(db, cid)
    assert rn.execute_run(db, run, FakeProvider(script=[evil] * 20), notify=Notes()) == "done"
    db.refresh(run)
    assert run.model.startswith("m") and len(run.model) == 100 and run.model_version is None
    assert len(run.region_applied) == 100 and "\x00" not in db.get(AiProbeAnswer, (run.id, "g01")).text


def test_client_time_limit_ends_the_run_and_keeps_what_was_done(db, ready):
    boss, cid = ready
    clock = {"t": 0.0}

    def slow(question):
        clock["t"] += 100.0
        return Answer(text="Ответ", cost_kop=100)

    budget = cb.Budget(240, clock=lambda: clock["t"])
    provider = FakeProvider(price_kop=100, script=[slow] * 20)
    run = new_run(db, cid)
    assert rn.execute_run(db, run, provider, notify=Notes(), budget=budget) == "client_timeout"
    db.refresh(run)
    assert run.status == "failed" and len(provider.calls) == 3  # время вышло перед четвертым вопросом
    assert st.summary(db, run)["conclusion"] is False


# --- одновременные замеры ------------------------------------------------------------------------------------------

def test_parallel_reserves_never_exceed_the_limit(db):
    boss = make_user(db)
    cid, _ = approved_panel(db)
    set_limits(db, boss, total=40_000, client=500, day=40_000, system=40_000)  # хватает ровно на пять попыток
    run = new_run(db, cid)
    keys = [q.question_key for q in st.svc.questions_of(db, run.panel_id)][:10]  # пул соединений не больше 15
    gate = threading.Barrier(len(keys))
    results = []

    def worker(key):
        with session_factory()() as s:
            r = s.get(AiProbeRun, run.id)
            gate.wait()
            try:
                lim.reserve_attempt(s, r, key, 1, 100)
                s.commit()
                results.append("ok")
            except lim.LimitExceeded as exc:
                s.rollback()
                results.append(exc.which)

    threads = [threading.Thread(target=worker, args=(k,)) for k in keys]
    for t in threads:
        t.start()
    for t in threads:
        t.join(60)
    assert sorted(results) == ["client_month"] * 5 + ["ok"] * 5
    assert st.spent_kop(db, mode="fake") == 500


def test_parallel_runs_of_two_clients_share_one_daily_limit(db):
    boss = make_user(db)
    a, _ = approved_panel(db, "alpha", "https://alpha.ru")
    b, _ = approved_panel(db, "beta", "https://beta.ru")
    set_limits(db, boss, total=80_000, client=40_000, day=3000, system=80_000)  # на два замера по 2000 не хватит
    runs = [new_run(db, a), new_run(db, b)]
    gate = threading.Barrier(2)
    outcomes = []

    def worker(run_id):
        with session_factory()() as s:
            r = s.get(AiProbeRun, run_id)
            gate.wait()
            outcomes.append(rn.execute_run(s, r, FakeProvider(price_kop=100), notify=Notes()))

    threads = [threading.Thread(target=worker, args=(r.id,)) for r in runs]
    for t in threads:
        t.start()
    for t in threads:
        t.join(120)
    assert len(outcomes) == 2 and "limit" in outcomes
    db.expire_all()
    assert st.spent_kop(db, mode="fake") <= 3000  # лимит не превышен ни при какой очередности


# --- оповещения ---------------------------------------------------------------------------------------------------

def test_alert_at_80_percent_once_per_month_and_on_every_refusal(db):
    boss = make_user(db)
    a, _ = approved_panel(db, "alpha", "https://alpha.ru")
    b, _ = approved_panel(db, "beta", "https://beta.ru")
    c, _ = approved_panel(db, "gamma", "https://gamma.ru")
    set_limits(db, boss, total=5000, client=40_000, day=40_000, system=40_000)
    notes = Notes()
    assert rn.execute_run(db, new_run(db, a), FakeProvider(), notify=notes) == "done"  # 2000 из 5000
    assert notes.items == []
    assert rn.execute_run(db, new_run(db, b), FakeProvider(), notify=notes) == "done"  # 4000 это 80%
    shares = [n for n in notes.items if "достигли" in n]
    assert len(shares) == 1 and "80%" in shares[0] and "40.00 из 50.00" in shares[0]
    assert QUESTION_TEXTS not in shares[0]
    assert rn.execute_run(db, new_run(db, c), FakeProvider(), notify=notes) == "limit"  # еще 2000: выше лимита
    assert len([n for n in notes.items if "достигли" in n]) == 1  # повторно в этом месяце не шлем
    assert len([n for n in notes.items if "не выполнен" in n]) == 1
    assert "общий в месяц" in notes.items[-1]


def test_alert_marker_is_per_mode_so_fake_does_not_silence_live(db):
    boss = make_user(db)
    a, _ = approved_panel(db, "alpha", "https://alpha.ru")
    lim.set_limit(db, boss, "total_month", 1000)
    db.commit()

    def spend(mode_, day_):
        run = st.create_run(db, a, system="s_" + mode_, kind="search", route="x", planned_for=day_, mode=mode_)
        st.reserve(db, run, "g01", 1, 900)
        db.commit()

    day = st.moscow_day()
    notes = Notes()
    spend("fake", day)
    rn._alert_share(db, notes, "fake")
    assert len(notes.items) == 1 and "тестовый" in notes.items[0]
    rn._alert_share(db, notes, "fake")
    assert len(notes.items) == 1  # тот же режим в том же месяце второй раз не шлем
    spend("live", day + timedelta(days=1))
    rn._alert_share(db, notes, "live")
    assert len(notes.items) == 2 and "тестовый" not in notes.items[1]  # настоящие деньги оповещены отдельно
    keys = set(db.scalars(select(PlatformSetting.key).where(PlatformSetting.key.like(lim.ALERT_PREFIX + "%"))))
    assert keys == {lim.alert_key("fake", day), lim.alert_key("live", day)}


def test_alert_marker_is_released_if_telegram_did_not_accept_it(db):
    boss = make_user(db)
    a, _ = approved_panel(db, "alpha", "https://alpha.ru")
    set_limits(db, boss, total=2000, client=40_000, day=40_000, system=40_000)
    down = Notes(ok=False)
    rn.execute_run(db, new_run(db, a), FakeProvider(), notify=down)
    assert any("достигли" in n for n in down.items)
    marker = db.scalar(select(PlatformSetting.key).where(PlatformSetting.key.like(lim.ALERT_PREFIX + "%")))
    assert marker is None  # не принято: повторим при следующей попытке


# --- планировщик ---------------------------------------------------------------------------------------------------

def test_plan_starts_at_once_then_waits_for_the_period_and_never_goes_back(db):
    a, _ = approved_panel(db, "alpha", "https://alpha.ru")
    from test_ai_panel import make_client
    make_client(db, "nopanel", "https://nopanel.ru")  # без утвержденной панели
    providers = [FakeProvider("alice"), FakeProvider("deepseek", "model")]
    day = date(2026, 12, 28)
    assert rn.plan(db, day, providers) == 2  # две системы, один клиент
    assert rn.plan(db, day, providers) == 0 and rn.plan(db, day + timedelta(days=60), providers) == 0  # назначенные
    db.commit()
    runs = db.scalars(select(AiProbeRun)).all()
    assert {r.client_id for r in runs} == {a} and {r.mode for r in runs} == {"fake"}
    assert {(r.system, r.kind, r.planned_for) for r in runs} == {("alice", "search", day), ("deepseek", "model", day)}
    db.execute(update(AiProbeRun).values(status="done", cost_kop=100))
    db.commit()
    for per_month, gap in lim.GAP_DAYS.items():
        assert rn.plan(db, day + timedelta(days=gap - 1), providers, per_month=per_month) == 0
        with db.begin_nested() as probe:
            assert rn.plan(db, day + timedelta(days=gap), providers, per_month=per_month) == 2
            probe.rollback()


@pytest.mark.parametrize("status, answer, days", [
    ("failed", None, 7), ("limit", None, 7), ("failed", "no_answer", 7), ("failed", "ok", 31), ("limit", "ok", 31),
    ("failed", "partial", 31), ("done", "no_answer", 31), ("done", "ok", 31)])
def test_only_a_failure_without_answers_is_repeated_soon(db, ready, status, answer, days):
    boss, cid = ready
    run = new_run(db, cid)
    if answer == "no_answer":
        st.record_failure(db, run, "g01", error="http_402")
    elif answer:
        st.record_answer(db, run, "g01", text="Ответ", complete=answer == "ok")
    run.status = status
    db.commit()
    assert rn.next_day(db, run, 1) == run.planned_for + timedelta(days=days)


def test_old_planned_runs_are_closed_and_not_done_late(db, ready):
    boss, cid = ready
    provider = FakeProvider(price_kop=100)
    REGISTRY.register(provider)
    today = date(2026, 12, 28)
    old = new_run(db, cid, planned=today - rn.FREE_RETRY)
    counts = rn.run_due(session_factory(), mode_value="fake", day=today, notify=Notes())
    db.expire_all()
    assert old.status == "failed" and counts["stale_failed"] == 1 and counts["done"] == 1  # вместо старого новый
    assert len(provider.calls) == 20


def test_run_due_plans_runs_each_within_its_client_budget_and_reports_counts(db, two, monkeypatch):
    boss, cid = two
    set_limits(db, boss, total=45_000, client=45_000, day=45_000, system=45_000)
    provider = FakeProvider(price_kop=100)
    REGISTRY.register(provider)
    notes = Notes()
    counts = rn.run_due(session_factory(), mode_value="fake", day=date(2026, 12, 28), notify=notes)
    assert counts["planned"] == 2 and counts["done"] == 2 and counts["error"] == 0
    assert len(provider.calls) == 40
    again = rn.run_due(session_factory(), mode_value="fake", day=date(2026, 12, 28), notify=notes)
    assert again["planned"] == 0 and again["done"] == 0 and len(provider.calls) == 40  # ничего не повторяется
    # платный адаптер службой не берется, выключенный выключатель ничего не запускает
    paid = FakeProvider("paid")
    paid.live = True
    REGISTRY.register(paid)
    rn.run_due(session_factory(), mode_value="fake", day=date(2026, 12, 28), notify=notes)
    assert paid.calls == [] and db.scalar(select(AiProbeRun.id).where(AiProbeRun.system == "paid")) is None


def test_run_due_stops_at_the_hard_deadline_and_skips_after_client_timeout(db, two):
    boss, cid = two
    REGISTRY.register(FakeProvider(price_kop=100))
    clock = {"t": 0.0}
    counts = rn.run_due(session_factory(), mode_value="fake", day=date(2026, 12, 28), notify=Notes(), hard_stop=-1.0,
                        clock=lambda: clock["t"])
    assert counts["deadline"] == 1 and counts["done"] == 0
    left = db.scalars(select(AiProbeRun).where(AiProbeRun.status == "planned")).all()
    assert len(left) == 2  # назначены и ждут следующего запуска


def test_a_failing_adapter_does_not_stop_other_runs(db):
    boss = make_user(db)
    a, _ = approved_panel(db, "alpha", "https://alpha.ru")
    set_limits(db, boss, total=45_000, client=45_000, day=45_000, system=45_000)
    lim.set_limit(db, boss, "system_month", 45_000, system="good")
    db.commit()

    class Broken(FakeProvider):
        def quote(self, question):
            raise RuntimeError("секрет-ключ")

    REGISTRY.register(Broken("alice"))
    REGISTRY.register(FakeProvider("good", price_kop=100))
    counts = rn.run_due(session_factory(), mode_value="fake", day=date(2026, 12, 28), notify=Notes())
    assert counts["failed"] == 1 and counts["done"] == 1


def test_full_hold_gets_no_new_runs_and_planned_runs_wait(db, ready):
    """Отключенный владельцем сайт (решение 917) и другие причины полной остановки: новых замеров нет,
    назначенный замер не выполняется и остается назначенным; после включения выполняется."""
    from datetime import UTC, datetime

    from echo_api.models import Client
    boss, cid = ready
    provider = FakeProvider(price_kop=100)
    REGISTRY.register(provider)
    new_run(db, cid, planned=date(2026, 12, 28))
    db.get(Client, cid).site_off_at = datetime.now(UTC)
    db.commit()
    counts = rn.run_due(session_factory(), mode_value="fake", day=date(2026, 12, 28), notify=Notes())
    assert counts["planned"] == 0 and counts["service_hold"] == 1 and counts["done"] == 0 and provider.calls == []
    assert db.scalar(select(AiProbeRun.status)) == "planned"
    db.get(Client, cid).site_off_at = None
    db.commit()
    counts = rn.run_due(session_factory(), mode_value="fake", day=date(2026, 12, 28), notify=Notes())
    assert counts["done"] >= 1 and counts["service_hold"] == 0


# --- недоступный список моделей и неизвестное имя: предел ожидания, одно оповещение (Issue #662, решение 984) ---

START = datetime(2026, 12, 28, 9, 0, tzinfo=timezone.utc)


def due(notes, moment, day=date(2026, 12, 28)):
    return rn.run_due(session_factory(), mode_value="fake", day=day, notify=notes, moment=moment)


def aged(db, moment):
    db.execute(update(AiProbeRun).values(created_at=moment))
    db.commit()


def test_runs_wait_for_the_model_list_only_for_the_limit_and_then_close_without_spend(db, two):
    provider = FakeProvider(price_kop=100, model_ok=OSError("sk-secret список недоступен"))
    REGISTRY.register(provider)
    notes = Notes()
    assert due(notes, START)["model_unavailable"] == 2 and provider.model_checks == 1  # одна на систему за запуск
    assert len(notes.items) == 1 and "ждут до 3 дн." in notes.items[0] and "sk-secret" not in notes.items[0]
    aged(db, START)
    almost = due(notes, START + rn.MODEL_WAIT - timedelta(seconds=1))
    assert almost["model_unavailable"] == 2 and len(notes.items) == 1  # о том же ожидании второй раз не пишем
    closed = due(notes, START + rn.MODEL_WAIT)
    assert closed["model_timeout"] == 2 and closed["model_unavailable"] == 0
    assert len(notes.items) == 2 and "закрыты без запросов" in notes.items[1] and "28.12.2026" in notes.items[1]
    assert "Следующая попытка с 04.01.2027" in notes.items[1]  # неделя от назначенного дня, а не от закрытия
    db.expire_all()
    assert set(db.scalars(select(AiProbeRun.status))) == {"failed"}
    assert provider.calls == [] and db.scalar(select(AiProbeSpend.run_id)) is None


def test_a_run_created_during_the_outage_gets_its_own_waiting_time(db, two):
    provider = FakeProvider(price_kop=100, model_ok=OSError("x"))
    REGISTRY.register(provider)
    due(Notes(), START)
    later = START + rn.MODEL_WAIT * 5
    aged(db, later - timedelta(days=1))
    assert due(Notes(), later)["model_unavailable"] == 2


def test_the_model_list_is_back_the_mark_is_cleared_and_the_next_outage_counts_anew(db, two):
    provider = FakeProvider(price_kop=100, model_ok=OSError("x"))
    REGISTRY.register(provider)
    due(Notes(), START)
    provider.model_ok = True
    assert due(Notes(), START + timedelta(days=1))["done"] == 2
    db.expire_all()
    assert db.scalar(select(PlatformSetting.key).where(PlatformSetting.key.like(lim.WAIT_PREFIX + "%"))) is None
    assert lim.models_wait(db, "fake", "fake", "search", True, START + timedelta(days=9)) == START + timedelta(days=9)


def test_a_new_outage_after_closed_runs_is_reported_with_its_own_date(db, two):
    """Замеры закрыты по сроку, список починился, пока ждать было некому: новый сбой не выдаем за старый."""
    REGISTRY.register(FakeProvider(price_kop=100, model_ok=OSError("x")))
    notes = Notes()
    due(notes, START)
    aged(db, START)
    assert due(notes, START + rn.MODEL_WAIT)["model_timeout"] == 2
    due(notes, START + timedelta(days=5), day=date(2027, 1, 2))  # назначенных замеров нет
    again = START + timedelta(days=28)
    assert due(notes, again, day=date(2027, 1, 25))["model_unavailable"] == 2
    assert len(notes.items) == 3 and "ждут до 3 дн." in notes.items[2]
    db.expire_all()
    assert lim.models_wait(db, "fake", "fake", "search", True, again + timedelta(days=1)) == again


def test_wait_alert_not_accepted_is_repeated_and_the_start_of_waiting_stays(db, two):
    REGISTRY.register(FakeProvider(price_kop=100, model_ok=OSError("x")))
    due(Notes(ok=False), START)
    notes = Notes()
    due(notes, START + timedelta(days=1))
    due(notes, START + timedelta(days=2))
    assert len(notes.items) == 1
    assert lim.models_wait(db, "fake", "fake", "search", True, START + timedelta(days=2)) == START


def test_two_services_at_once_report_the_outage_once(db, two):
    REGISTRY.register(FakeProvider(price_kop=100, model_ok=OSError("x")))
    due(Notes(), START)  # замеры созданы
    db.execute(delete(PlatformSetting))
    db.commit()
    notes, gate = Notes(), threading.Barrier(4)

    def worker():
        gate.wait()
        rn._models(session_factory(), REGISTRY.get("fake", "search"), "fake", START, notes)

    threads = [threading.Thread(target=worker) for _ in range(4)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert len(notes.items) == 1


def test_two_copies_with_different_answers_do_not_fall(db, ready):
    """Одна копия службы видит список моделей, другая нет: отметку снимают под рукой (приемка PR 1803)."""
    errors = []

    def copy(waiting):
        for n in range(60):
            try:
                with session_factory()() as other:
                    lim.models_wait(other, "fake", "fake", "search", waiting, START + timedelta(seconds=n))
                    other.commit()
            except Exception as exc:  # noqa: BLE001 - любой сбой это провал теста
                errors.append(type(exc).__name__)

    threads = [threading.Thread(target=copy, args=(n % 2 == 0,)) for n in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert errors == []


def test_live_adapter_is_refused_before_the_model_list_request(db, two):
    """Замер fake и платный адаптер той же системы: отказ до запроса с ключом поставщика и без оповещения."""
    REGISTRY.register(FakeProvider(price_kop=100, model_ok=OSError("x")))
    due(Notes(), START)
    db.execute(delete(PlatformSetting))
    db.commit()
    REGISTRY.clear()
    paid = FakeProvider(price_kop=100, model_ok=OSError("x"))
    paid.live = True
    REGISTRY.register(paid)
    notes = Notes()
    assert due(notes, START)["skipped"] == 2
    assert paid.model_checks == 0 and notes.items == []
    assert db.scalar(select(PlatformSetting.key).where(PlatformSetting.key.like(lim.WAIT_PREFIX + "%"))) is None


def test_wait_mark_is_per_mode_and_system_fits_the_key_and_survives_garbage(db, ready):
    name = "s" * 32
    assert lim.models_wait(db, "live", name, "search", True, START) == START
    assert lim.claim_wait_alert(db, "live", name, "search") and not lim.claim_wait_alert(db, "live", name, "search")
    assert lim.models_wait(db, "live", name, "search", True, START + timedelta(days=1)) == START
    lim.release_wait_alert(db, "live", name, "search")
    assert lim.claim_wait_alert(db, "live", name, "search")
    assert lim.models_wait(db, "fake", name, "search", True, START + timedelta(days=1)) == START + timedelta(days=1)
    lim.forget_waits(db, "fake", set())  # отметки другого режима целы
    assert db.scalars(select(PlatformSetting.key).where(PlatformSetting.key.like(lim.WAIT_PREFIX + "%"))).all() == [
        "%slive.%s.search" % (lim.WAIT_PREFIX, name)]
    later = START + timedelta(days=2)
    for broken in ("мусор", "2026-12-28T09:00:00", (later + timedelta(days=1)).isoformat()):  # без зоны, из будущего
        db.get(PlatformSetting, "%slive.%s.search" % (lim.WAIT_PREFIX, name)).value = broken + lim.WAIT_TOLD
        db.flush()
        assert lim.models_wait(db, "live", name, "search", True, later) == later
        assert lim.claim_wait_alert(db, "live", name, "search")


def test_unknown_model_is_reported_once_per_start(db, two):
    provider = FakeProvider(price_kop=100, model_ok=False)
    REGISTRY.register(provider)
    notes = Notes()
    assert due(notes, START)["failed"] == 2
    assert len(notes.items) == 1 and "имя модели" in notes.items[0] and provider.model_checks == 1


def test_unknown_model_is_reported_even_if_the_first_run_had_no_right_to_work(db, two, monkeypatch):
    REGISTRY.register(FakeProvider(price_kop=100, model_ok=False))
    rights = iter([True, True, False, True])  # два допуска при планировании, затем по одному на замер
    monkeypatch.setattr(rn.work_access, "allows", lambda *a, **k: next(rights, True))
    notes = Notes()
    counts = due(notes, START)
    assert counts["work_unavailable"] == 1 and counts["failed"] == 1 and len(notes.items) == 1


def test_planned_run_without_an_adapter_is_skipped(db, two):
    REGISTRY.register(FakeProvider(price_kop=100, model_ok=OSError("x")))
    due(Notes(), START)
    REGISTRY.clear()
    assert due(Notes(), START)["skipped"] == 2


def test_the_day_of_the_start_is_today_by_moscow_when_not_given(db, two, monkeypatch):
    REGISTRY.register(FakeProvider(price_kop=100, model_ok=OSError("x")))
    monkeypatch.setattr(rn.st, "moscow_day", lambda *a: date(2026, 12, 28))
    assert rn.run_due(session_factory(), mode_value="fake", notify=Notes())["planned"] == 2


def test_waiting_run_without_the_right_to_work_is_not_closed_by_the_limit(db, ready, monkeypatch):
    boss, cid = ready
    run = new_run(db, cid)
    monkeypatch.setattr(rn.work_access, "allows", lambda *a, **k: False)
    out = rn.execute_run(db, run, FakeProvider(), notify=Notes(), state="unavailable", wait_since=START,
                         moment=run.created_at + timedelta(days=90))
    assert out == "work_unavailable" and run.status == "planned"
