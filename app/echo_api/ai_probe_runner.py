"""Выполнение и планирование контрольных замеров нейросетей (Issue #661, docs/AI-VISIBILITY.md, 3.3-3.4;
docs/AI-PROBE-PROVIDERS.md). Сети и платных адаптеров нет: работает только с `off` и `fake`.

Порядок попытки (каждый пункт отдельной транзакцией, замок лимитов держится только в п. 1):
1. резерв: проверка четырех лимитов и строка расхода `reserved` одним шагом, COMMIT;
2. запрос к адаптеру (вне транзакции и вне замка);
3. исход одной транзакцией со строкой ответа: `answered` (факт из ответа или оценка с пометкой), `not_sent` (только
   `NotSent`: соединение не установлено, резерв снят) или `sent_no_answer` (все остальные ошибки, в том числе обрыв
   после начала записи запроса: потрачено по оценке резерва).
Процесс убит между п. 1 и п. 3 (SIGTERM, падение): строка остается `reserved` и считается потраченной по оценке,
сама не возвращается (возврат только сверкой по отчету системы с записью в журнал админа).

Повтор вопроса: не больше `RETRIES` (2) повторов, каждая попытка отдельная строка расходов и новые деньги. Повторяется
только `NotSent` (запрос не уходил, денег нет) и `Retryable` (отказ поставщика, который адаптер сам пометил повторяемым,
решение 984); любая другая ошибка, в том числе таймаут и обрыв, закрывает вопрос без повтора: запрос мог быть
оплачен, второй такой же платный вызов не делается. Имя модели сверяется с бесплатным списком поставщика до первого
платного вызова (`ai_providers.model_state`): неизвестное имя закрывает замер как `failed` без расходов, список не
получен: замер остается назначенным до следующего запуска службы.
Лимит кончился посреди замера: вопрос закрывается ответом `limit`, замер получает статус `limit` («не выполнен: лимит»),
сделанные ответы и строки расходов остаются, в долю упоминаний замер не входит (`ai_probe_store.summary`).
Перед замером проверяется, что остатков хватает на все вопросы по одной попытке: иначе замер не начинается.

Журнал службы пишет имя системы, исход и код ошибки; тексты вопросов и ответов, ключи и адреса не пишет (решения 110,
136). Оповещения нам (alerts.send, решение 93) без текстов: система, имя лимита, суммы.
"""
import logging
import time
from collections import Counter
from datetime import date, timedelta

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from echo_api import access, alerts, service_hold, work_access
from echo_api import ai_panel_service as svc
from echo_api import ai_probe_limits as lim
from echo_api import ai_probe_store as st
from echo_api.ai_panel import PanelError
from echo_api.ai_providers import (
    REGISTRY,
    LiveDisabled,
    NotSent,
    Provider,
    ProviderError,
    Question,
    Retryable,
    error_code,
    model_state,
    normalize,
    quote_kop,
)
from echo_api.collect_budget import CLIENT_LIMIT, Budget, ClientTimeout
from echo_api.models import AiPanel, AiProbeRun

log = logging.getLogger("echo_api.ai_probe")
RETRIES = 2  # повторов вопроса при сбое: попыток не больше трех, каждая оплачивается отдельно
MAX_ATTEMPTS = RETRIES + 1
SLOTS = (1, 16)  # два замера в месяц на систему: около 1 и 16 числа
SPREAD_DAYS = 7  # сдвиг по клиентам, чтобы не упираться в пределы частоты систем


def rub(kop: int) -> str:
    return "%d.%02d" % divmod(max(0, int(kop)), 100)


def _send(notify, message: str) -> bool:
    try:
        return notify(message) is True
    except Exception as exc:  # noqa: BLE001 - сбой оповещения не ломает замер; в журнал только тип
        log.warning("ai_probe: оповещение не отправлено (%s)", type(exc).__name__)
        return False


def _alert_limit(notify, run: AiProbeRun, exc: lim.LimitExceeded) -> None:
    """Каждый отказ по лимиту сообщаем нам: система, имя лимита, суммы; без текстов вопросов и ответов."""
    mark = " (тестовый режим)" if run.mode == "fake" else ""
    _send(notify, "Echo AI: замер нейросети %s не выполнен%s, лимит расходов «%s»: осталось %s руб., нужно %s руб."
          % (run.system, mark, lim.LIMIT_WORDS.get(exc.which, exc.which), rub(exc.left), rub(exc.need)))


def _alert_share(db: Session, notify, run_mode: str) -> None:
    """80% общего месячного лимита: оповещение один раз за месяц (отметка в platform_setting). Отметка снимается, если
    Telegram оповещение не принял: тогда повтор при следующей попытке."""
    day = st.moscow_day()
    spent, total = lim.month_usage(db, run_mode, day)
    if total <= 0 or spent < lim.ALERT_SHARE * total:
        db.rollback()
        return
    if not lim.claim_alert(db, run_mode, day):
        db.rollback()
        return
    db.commit()
    mark = " (тестовый режим)" if run_mode == "fake" else ""
    if not _send(notify, "Echo AI: расходы на замеры нейросетей%s достигли %d%% общего лимита месяца: %s из %s руб."
                         % (mark, round(lim.ALERT_SHARE * 100), rub(spent), rub(total))):
        lim.release_alert(db, run_mode, day)
        db.commit()


def questions_of(db: Session, run: AiProbeRun) -> list[Question]:
    panel = db.get(AiPanel, run.panel_id)
    return [Question(key=q.question_key, text=q.text, kind=q.kind, locale=panel.locale, region=panel.region)
            for q in svc.questions_of(db, run.panel_id)]


def _ask(db: Session, run: AiProbeRun, provider: Provider, question: Question, quote: int, notify) -> str:
    """Один вопрос с повторами. Проверяет право на новую попытку до резерва."""
    last, tried = "error", 0
    for attempt in range(1, MAX_ATTEMPTS + 1):
        if not work_access.allows(db, run.client_id, "probe"):
            return "work_unavailable"
        tried = attempt
        try:
            spend = lim.reserve_attempt(db, run, question.key, attempt, quote)
            db.commit()  # строка расхода зафиксирована, замок снят: запрос идет вне транзакции
        except lim.LimitExceeded as exc:
            db.rollback()
            st.record_failure(db, run, question.key, status="limit", error="limit", attempts=max(1, attempt - 1))
            db.commit()
            _alert_limit(notify, run, exc)
            return "limit"
        _alert_share(db, notify, run.mode)
        if work_access.enforcing() and not work_access.allows(db, run.client_id, "probe"):
            st.settle(db, spend, "not_sent")
            db.commit()
            return "work_unavailable"
        try:
            raw = provider.ask(question)
        except NotSent as exc:
            st.settle(db, spend, "not_sent")  # соединения не было: деньги не потрачены
            db.commit()
            last = error_code(exc)
            log.info("ai_probe: %s попытка %d: не отправлено (%s)", run.system, attempt, last)
            continue
        except Exception as exc:  # noqa: BLE001 - запрос мог уйти: потрачено по оценке; в журнал только код ошибки
            st.settle(db, spend, "sent_no_answer")
            db.commit()
            last = error_code(exc)
            log.info("ai_probe: %s попытка %d: отправлено, ответа нет (%s)", run.system, attempt, last)
            if isinstance(exc, Retryable):
                continue  # отказ поставщика, помеченный адаптером повторяемым
            break  # таймаут, обрыв и прочее: запрос мог быть оплачен, второй платный вызов не делаем
        got = normalize(raw)
        actual, estimated = (got.cost_kop, False) if got.cost_kop is not None else (quote, True)
        st.settle(db, spend, "answered", actual, estimated)
        st.record_answer(db, run, question.key, text=got.text, citations=got.citations, complete=got.complete,
                         attempts=attempt, tokens_in=got.tokens_in, tokens_out=got.tokens_out,
                         search_calls=got.search_calls, cost_kop=actual, cost_estimated=estimated)
        if run.model is None and got.model is not None:
            run.model, run.model_version = got.model, got.model_version
        if got.region_applied is not None:
            run.region_applied = got.region_applied
        db.commit()
        return "answered"
    st.record_failure(db, run, question.key, status="no_answer", error=last, attempts=tried)
    db.commit()
    return "no_answer"


def execute_run(db: Session, run: AiProbeRun, provider: Provider, *, notify=alerts.send,
                budget: Budget | None = None) -> str:
    """Выполнить замер. При отсутствии права на запуск замер остается назначенным.
    `live`-замер и `live`-адаптер отказывают (LiveDisabled) до записи и до запроса."""
    if run.mode != "fake" or getattr(provider, "live", True):
        raise LiveDisabled("платные запросы выключены: платных адаптеров и решения о запуске нет")
    if provider.system != run.system or provider.kind != run.kind:
        raise ValueError("адаптер не той системы")
    if not work_access.allows(db, run.client_id, "probe"):
        return "work_unavailable"
    state = model_state(provider)
    if state == "unavailable":
        log.warning("ai_probe: %s: список моделей не получен, замер ждет следующего запуска", run.system)
        return "model_unavailable"
    if state == "unknown":
        st.fail_planned_run(db, run)  # условно: замер, взятый другой копией службы, не перезаписывается
        db.commit()
        log.warning("ai_probe: %s: имя модели не найдено в списке поставщика, замер не начат", run.system)
        _send(notify, "Echo AI: замер нейросети %s не начат: имя модели не найдено в списке поставщика (платных "
                      "запросов не было)." % run.system)
        return "failed"
    st.start_run(db, run)
    db.commit()
    questions = questions_of(db, run)
    try:
        quotes = [quote_kop(provider, q) for q in questions]
    except ProviderError as exc:
        st.finish_run(db, run, "failed")
        db.commit()
        log.warning("ai_probe: %s: оценка цены не получена (%s)", run.system, error_code(exc))
        return "failed"
    try:
        lim.precheck(db, run, sum(quotes))
    except lim.LimitExceeded as exc:
        db.rollback()
        st.finish_run(db, run, "limit")
        db.commit()
        _alert_limit(notify, run, exc)
        return "limit"
    db.rollback()  # precheck ничего не писал, снять замок
    outcome = "done"
    for question, quote in zip(questions, quotes):
        try:
            if budget is not None:
                budget.check()
        except ClientTimeout:
            outcome = "client_timeout"
            break
        result = _ask(db, run, provider, question, quote, notify)
        if result in ("limit", "work_unavailable"):
            outcome = result
            break
    st.finish_run(db, run, outcome if outcome in ("done", "limit") else "failed")
    if outcome == "work_unavailable":
        # Отдельная причина в журнале платформы в той же транзакции. Не выдаем неполный замер за результат.
        access.audit(db, None, "ai_probe.work_unavailable", run.id, system=run.system)
    db.commit()
    if outcome == "work_unavailable":
        # Начатый неполный замер закрываем без повторной отправки уже оплаченных вопросов.
        log.warning("ai_probe: замер %s прерван, нет допуска к работе (work_unavailable)", run.system)
    else:
        log.info("ai_probe: замер %s: %s", run.system, outcome)
    return outcome


# --- планирование ------------------------------------------------------------------------------------------------

def slot_dates(day: date, client_id) -> list[date]:
    """Плановые даты месяца для клиента: около 1 и 16 числа со сдвигом до недели по клиентам."""
    first = day.replace(day=1)
    shift = client_id.int % SPREAD_DAYS
    return [first + timedelta(days=slot - 1 + shift) for slot in SLOTS]


def plan(db: Session, day: date, providers: list[Provider], run_mode: str = "fake") -> int:
    """Создать замеры на наступившие плановые даты месяца: клиент с утвержденной панелью, адаптер, дата. Повтор
    безопасен (один замер на клиента, панель, систему, вид и дату). Возвращает число созданных."""
    # остановленный клиент (service_hold полной ступени: заявка на удаление после срока, закрытие, отключенный
    # владельцем сайт) новых замеров не получает
    clients = db.scalars(select(AiPanel.client_id).where(
        AiPanel.status == "approved", service_hold.not_held(AiPanel.client_id, service_hold.FULL)).distinct()).all()
    made = 0
    for client_id in sorted(clients, key=str):
        if not work_access.allows(db, client_id, "probe", on=day):
            continue
        for provider in providers:
            for planned in slot_dates(day, client_id):
                if planned > day:
                    continue
                try:
                    with db.begin_nested():
                        st.create_run(db, client_id, system=provider.system, kind=provider.kind,
                                      route=provider.route, planned_for=planned, mode=run_mode)
                    made += 1
                except PanelError as exc:
                    if exc.code not in ("run_exists", "no_panel"):
                        raise
                except IntegrityError:
                    pass  # другая копия службы создала замер одновременно
    return made


def run_due(factory, *, mode_value=None, day: date | None = None, notify=alerts.send, registry=REGISTRY,
            hard_stop: float | None = None, clock=time.monotonic) -> Counter:
    """Один запуск службы: запланировать наступившие замеры и выполнить назначенные, у каждого клиента с пределом
    времени (решение 124). `off`: ничего; `live`: отказ (LiveDisabled) до любой записи и запроса."""
    run_mode = lim.mode(mode_value)
    result: Counter = Counter()
    if run_mode == "off":
        result["off"] += 1
        return result
    if run_mode == "live":
        raise LiveDisabled("платные запросы выключены: платных адаптеров и решения о запуске нет")
    today = day or st.moscow_day()
    with factory() as db:
        result["stale_failed"] += st.fail_stale_runs(db)
        result["planned"] += plan(db, today, registry.all(live=False), "fake")
        db.commit()
        ids = list(db.scalars(select(AiProbeRun.id).where(
            AiProbeRun.status == "planned", AiProbeRun.mode == "fake", AiProbeRun.planned_for <= today)
            .order_by(AiProbeRun.planned_for, AiProbeRun.id)))
    budgets: dict = {}
    for run_id in ids:
        if hard_stop is not None and clock() >= hard_stop:
            result["deadline"] += 1
            break
        with factory() as db:
            run = db.get(AiProbeRun, run_id)
            provider = registry.get(run.system, run.kind) if run is not None else None
            if run is None or run.status != "planned" or provider is None:
                result["skipped"] += 1
                continue
            if service_hold.is_held(db, run.client_id, service_hold.FULL):
                db.rollback()
                result["service_hold"] += 1  # замер остается назначенным; устаревший закроет fail_stale_runs
                continue
            budget = budgets.setdefault(run.client_id, Budget(CLIENT_LIMIT, hard_stop, clock=clock))
            if budget.expired():
                result["client_timeout"] += 1  # замер остается назначенным: следующий запуск начнет с него
                continue
            try:
                result[execute_run(db, run, provider, notify=notify, budget=budget)] += 1
            except PanelError as exc:
                db.rollback()
                result["skipped" if exc.code == "already_started" else "error"] += 1
            except Exception as exc:  # noqa: BLE001 - сбой одного замера не останавливает остальные
                db.rollback()
                result["error"] += 1
                log.error("ai_probe: замер %s упал (%s)", provider.system, type(exc).__name__)
    return result
