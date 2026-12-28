"""Замеры нейросетей в базе: запись замера, ответа и расходов, срок хранения текста, показатели (Issue #658, #659,
docs/AI-VISIBILITY.md, 3.3-3.6). Сети и моделей нет: провайдеры, лимиты и служба замеров это #661 и #662.

Что гарантирует модуль:
- замер создается только по утвержденной панели и несет режим fake или live; в показатели и тренд входит только live
  (поддельные данные проверок не смешиваются с настоящими);
- разбор ответа делает `ai_answer.analyze` по вариантам панели; пустой ответ записывается как `no_answer` без
  признаков, обрезанный как `partial`: «нет данных» не превращается в «не упомянут»;
- текст ответа хранится 400 дней (`TEXT_DAYS`), затем очищается `purge_expired_texts`; признаки, источники и числа
  остаются;
- расход: строка на каждую попытку; потраченное считает `spent_kop` (резерв без исхода и «отправлено, ответа нет»
  считаются потраченными по оценке, «не отправлено» нет);
- вывод по замеру только при ответах не меньше чем на 75% вопросов `general` панели, иначе «малая выборка».
"""
from datetime import date, datetime, timedelta

from sqlalchemy import and_, case, delete, func, or_, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from echo_api import ai_answer as aa
from echo_api import ai_panel_service as svc
from echo_api.ai_panel import BRANDED, GENERAL, PanelError
from echo_api.models import AiPanel, AiPanelQuestion, AiProbeAnswer, AiProbeRun, AiProbeSpend, AiProbeSpendPast, now

TEXT_DAYS = 400  # срок хранения текста ответа (docs/AI-VISIBILITY.md, 3.6)
MIN_SHARE = 0.75  # доля general-вопросов с полученным ответом, с которой есть вывод
PARSER_VERSION = 1  # версия разбора ответа: меняется вместе с правилами ai_answer
MAX_STORED_TEXT = aa.MAX_TEXT
MSK_SHIFT = timedelta(hours=3)
CLIENT_TABLES = ("ai_probe_spend", "ai_probe_answer", "ai_probe_run", "ai_brand_alias", "ai_panel_question", "ai_panel")
# CLIENT_TABLES: что удаляет удаление данных клиента (#627, docs/DATA-DELETION.md), включая тексты ответов; порядок от
# зависимых к главным. Тест сверяет список с таблицами, у которых есть эти связи.


def moscow_day(at: datetime | None = None) -> date:
    return ((at or now()) + MSK_SHIFT).date()


LABEL_MAX = 100  # длина model, model_version и region_applied в таблице замеров (String(100))
NAME_MAX = 32  # длина system и route в таблице замеров (String(32))


def _plain(value: str) -> str:
    """Нулевой знак и одиночные суррогаты PostgreSQL не хранит (DataError откатил бы всю транзакцию замера)."""
    return value.replace("\x00", "").encode("utf-8", "ignore").decode("utf-8")


def clean_text(text) -> str:
    """Ответ внешней системы это недоверенные данные: не строка = пусто, нулевой знак убирается (PostgreSQL не хранит
    его в text и JSONB, иначе откатилась бы вся транзакция замера)."""
    return _plain(text) if isinstance(text, str) else ""


def clean_label(value, limit: int = LABEL_MAX) -> str | None:
    """Служебное поле внешней системы (название и версия модели, примененный регион): не строка, пусто или одни
    управляющие знаки = None («нет данных»); нулевой знак и прочие управляющие знаки убираются, длина по колонке.
    Хвост приемки PR 668: иначе DataError откатывает транзакцию замера, как было с текстом ответа."""
    if not isinstance(value, str):
        return None
    value = "".join(ch for ch in _plain(value) if ch >= " " and ch != "\x7f").strip()
    return value[:limit].strip() or None


def clean_citations(citations) -> list[str]:
    """Источники ответа: только строки (или `url` из словаря) не длиннее MAX_URL, без нулевого знака, не больше
    MAX_CITATIONS; остальное отбрасывается."""
    out = []
    for c in list(citations or [])[:aa.MAX_CITATIONS] if isinstance(citations, (list, tuple)) else []:
        url = c.get("url") if isinstance(c, dict) else c
        if isinstance(url, str):
            url = _plain(url).strip()
            if url and len(url) <= aa.MAX_URL:
                out.append(url)
    return out


def _open(run: AiProbeRun) -> None:
    """Писать в замер можно, пока он не закрыт (planned или running): закрытый замер неизменяем."""
    if run.status not in ("planned", "running"):
        raise PanelError("run_finished", 409)


# --- замер --------------------------------------------------------------------------------------------------------

def create_run(db: Session, client_id, *, system: str, kind: str, route: str, planned_for: date, mode: str,
               model: str | None = None, model_version: str | None = None) -> AiProbeRun:
    """Замер по утвержденной панели клиента. Повтор на ту же систему, вид (search или model) и плановую дату:
    PanelError run_exists (409)."""
    panel = svc.approved(db, client_id)
    if panel is None:
        raise PanelError("no_panel", 409)
    if mode not in ("fake", "live") or kind not in ("search", "model") or not isinstance(system, str) \
            or not isinstance(route, str) or not system or not route or len(system) > NAME_MAX \
            or len(route) > NAME_MAX:
        raise PanelError("bad_run", 422)
    model, model_version = clean_label(model), clean_label(model_version)
    exists = db.scalar(select(AiProbeRun.id).where(
        AiProbeRun.client_id == client_id, AiProbeRun.panel_id == panel.id, AiProbeRun.system == system,
        AiProbeRun.kind == kind, AiProbeRun.planned_for == planned_for))
    if exists is not None:
        raise PanelError("run_exists", 409)
    run = AiProbeRun(client_id=client_id, panel_id=panel.id, system=system, kind=kind, route=route,
                     region_requested=panel.region, planned_for=planned_for, mode=mode, model=model,
                     model_version=model_version)
    db.add(run)
    db.flush()
    return run


def finish_run(db: Session, run: AiProbeRun, status: str, region_applied: str | None = None) -> None:
    """Закрыть замер: done, limit («не выполнен: лимит») или failed. Сумма пересчитывается из расходов."""
    if status not in ("done", "limit", "failed"):
        raise PanelError("bad_status", 422)
    if run.status not in ("planned", "running"):
        raise PanelError("already_finished", 409)  # закрытый «лимит» нельзя переписать в «выполнен»
    run.status, run.finished_at = status, now()
    if run.started_at is None:
        run.started_at = run.finished_at
    region_applied = clean_label(region_applied)
    if region_applied is not None:
        run.region_applied = region_applied
    recompute_cost(db, run)


def start_run(db: Session, run: AiProbeRun) -> None:
    """Взять замер в работу: planned -> running одним условным UPDATE, чтобы две копии службы не вели один замер.
    Не planned: PanelError already_started (409)."""
    result = db.execute(update(AiProbeRun).where(AiProbeRun.id == run.id, AiProbeRun.status == "planned")
                        .values(status="running", started_at=now()))
    if result.rowcount != 1:
        raise PanelError("already_started", 409)
    db.refresh(run)


def return_to_plan(db: Session, run: AiProbeRun) -> bool:
    """Вернуть начатый замер без единого ответа в назначенные (ключ не принят на первом вопросе). Попытки остаются в
    расходах с нулем, поэтому повторить их номера нельзя: строки снятых резервов удаляем. Есть ответ: False."""
    if db.scalar(select(func.count()).select_from(AiProbeAnswer).where(AiProbeAnswer.run_id == run.id)):
        return False
    db.execute(delete(AiProbeSpend).where(AiProbeSpend.run_id == run.id, AiProbeSpend.outcome == "not_sent"))
    if db.scalar(select(func.count()).select_from(AiProbeSpend).where(AiProbeSpend.run_id == run.id)):
        return False
    run.status, run.started_at = "planned", None
    db.flush()
    return True


def has_answers(db: Session, run: AiProbeRun) -> bool:
    """Есть ли в замере хоть один ответ нейросети, полный или оборванный."""
    return db.scalar(select(AiProbeAnswer.run_id).where(
        AiProbeAnswer.run_id == run.id, AiProbeAnswer.status.in_(("ok", "partial"))).limit(1)) is not None


def last_error(db: Session, run: AiProbeRun) -> str:
    return db.scalar(select(AiProbeAnswer.error).where(AiProbeAnswer.run_id == run.id, AiProbeAnswer.error.is_not(None))
                     .order_by(AiProbeAnswer.asked_at.desc()).limit(1)) or "error"


def silent_systems(db: Session, mode: str, since: datetime, late: int) -> set:
    """Пары (система, вид), у которых после `since` закрыт замер, где нейросеть молчала: ни одного ответа или `late`
    последних вопросов подряд без ответа."""
    out = set()
    for run in db.scalars(select(AiProbeRun).where(AiProbeRun.mode == mode, AiProbeRun.finished_at > since)):
        last = db.scalars(select(AiProbeAnswer.status).where(AiProbeAnswer.run_id == run.id)
                          .order_by(AiProbeAnswer.asked_at.desc()).limit(late)).all()
        if last and set(last) == {"no_answer"} and (len(last) == late or not has_answers(db, run)):
            out.add((run.system, run.kind))
    return out


def fail_planned_run(db: Session, run: AiProbeRun) -> None:
    """Закрыть назначенный замер как `failed` без запросов (имя модели неизвестно): одним условным UPDATE planned ->
    failed, чтобы не перезаписать замер, который другая копия службы уже взяла в работу. Не planned: PanelError
    already_started (409)."""
    stamp = now()
    result = db.execute(update(AiProbeRun).where(AiProbeRun.id == run.id, AiProbeRun.status == "planned")
                        .values(status="failed", started_at=stamp, finished_at=stamp))
    if result.rowcount != 1:
        raise PanelError("already_started", 409)
    db.refresh(run)


def fail_stale_runs(db: Session, older_than: timedelta = timedelta(hours=3), at: datetime | None = None) -> int:
    """Замеры, оставшиеся в работе после сбоя службы (SIGTERM, падение), закрыть как `failed`. Резерв без исхода у
    таких замеров остается и считается потраченным по оценке (docs/AI-VISIBILITY.md, 3.3). Возвращает число замеров."""
    current = at or now()
    runs = db.scalars(select(AiProbeRun).where(AiProbeRun.status == "running",
                                               AiProbeRun.started_at < current - older_than)).all()
    for run in runs:
        finish_run(db, run, "failed")
    return len(runs)


# --- ответы -------------------------------------------------------------------------------------------------------

def _question(db: Session, run: AiProbeRun, key: str) -> AiPanelQuestion:
    row = db.get(AiPanelQuestion, (run.panel_id, key))
    if row is None:
        raise PanelError("question_not_found", 404)
    return row


def record_answer(db: Session, run: AiProbeRun, key: str, *, text, citations=None, complete: bool = True,
                  attempts: int = 1, tokens_in=None, tokens_out=None, search_calls=None, cost_kop: int = 0,
                  cost_estimated: bool = False, asked_at: datetime | None = None) -> AiProbeAnswer:
    """Ответ на вопрос замера: разбор по вариантам панели и запись. Пустой текст это `no_answer` (признаков нет),
    обрезанный (complete=False) это `partial`. Вопрос уже записан: PanelError answer_exists (409)."""
    _open(run)
    _question(db, run, key)
    if db.get(AiProbeAnswer, (run.id, key)) is not None:
        raise PanelError("answer_exists", 409)
    text, citations = clean_text(text), clean_citations(citations)
    result = aa.analyze(text, citations, complete=complete, **svc.analysis_config(db, run.panel_id))
    status = {"empty": "no_answer", "partial": "partial", "ok": "ok"}[result["status"]]
    row = AiProbeAnswer(
        run_id=run.id, question_key=key, client_id=run.client_id, panel_id=run.panel_id,
        asked_at=asked_at or now(), status=status, attempts=attempts, parser_version=PARSER_VERSION,
        tokens_in=tokens_in, tokens_out=tokens_out, search_calls=search_calls, cost_kop=cost_kop,
        cost_estimated=cost_estimated)
    if status != "no_answer":
        row.text = text[:MAX_STORED_TEXT]
        row.citations = citations
        row.brand_mentioned, row.domain_mentioned = result["brand"], result["domain"]
        row.domain_linked, row.site_linked = result["domain_linked"], result["site_linked"]
        row.links, row.competitors = result["links"], result["competitors"]
        row.first_order = result["order"]
    else:
        row.error = "empty"
    db.add(row)
    db.flush()
    return row


def record_failure(db: Session, run: AiProbeRun, key: str, *, status: str = "no_answer", error: str,
                   attempts: int = 1, asked_at: datetime | None = None) -> AiProbeAnswer:
    """Ответа нет после повторов (`no_answer`, класс ошибки) или замер оборван лимитом на этом вопросе (`limit`)."""
    _open(run)
    _question(db, run, key)
    if status not in ("no_answer", "limit") or not isinstance(error, str) or not error \
            or len(error) > 32 or "\x00" in error:
        raise PanelError("bad_status", 422)
    if db.get(AiProbeAnswer, (run.id, key)) is not None:
        raise PanelError("answer_exists", 409)
    row = AiProbeAnswer(run_id=run.id, question_key=key, client_id=run.client_id, panel_id=run.panel_id,
                        asked_at=asked_at or now(), status=status, attempts=attempts, error=error,
                        parser_version=PARSER_VERSION)
    db.add(row)
    db.flush()
    return row


def purge_expired_texts(db: Session, at: datetime | None = None, days: int = TEXT_DAYS) -> int:
    """Очистить текст ответов старше срока хранения: признаки, источники и числа остаются. Повтор безопасен.
    Возвращает число очищенных ответов."""
    current = at or now()
    result = db.execute(
        update(AiProbeAnswer)
        .where(AiProbeAnswer.text.is_not(None), AiProbeAnswer.asked_at < current - timedelta(days=days))
        .values(text=None, text_purged_at=current))
    return result.rowcount or 0


# --- расходы ------------------------------------------------------------------------------------------------------

def reserve(db: Session, run: AiProbeRun, key: str, attempt: int, reserved_kop: int,
            day: date | None = None) -> AiProbeSpend:
    """Расход на попытку: резерв по оценке до запроса. Лимиты проверяет вызывающий (#661), в той же транзакции."""
    _open(run)
    _question(db, run, key)
    if not isinstance(attempt, int) or isinstance(attempt, bool) or not 1 <= attempt <= 9:
        raise PanelError("bad_attempt", 422)
    if not isinstance(reserved_kop, int) or isinstance(reserved_kop, bool) or reserved_kop < 0:
        raise PanelError("bad_amount", 422)
    row = AiProbeSpend(run_id=run.id, question_key=key, attempt=attempt, client_id=run.client_id, panel_id=run.panel_id,
                       system=run.system, day=day or moscow_day(), reserved_kop=reserved_kop, outcome="reserved")
    db.add(row)
    db.flush()
    return row


def settle(db: Session, row: AiProbeSpend, outcome: str, actual_kop: int | None = None,
           estimated: bool = False) -> None:
    """Исход попытки. answered: фактическая сумма из ответа или оценка с пометкой estimated; not_sent: соединение не
    установлено, резерв снят; sent_no_answer: запрос ушел, ответа нет, потрачено по оценке резерва. Исход один раз."""
    if row.outcome != "reserved":
        raise PanelError("already_settled", 409)
    if outcome == "answered":
        if not isinstance(actual_kop, int) or isinstance(actual_kop, bool) or actual_kop < 0:
            raise PanelError("bad_amount", 422)
        row.actual_kop, row.estimated = actual_kop, bool(estimated)
    elif outcome in ("not_sent", "sent_no_answer"):
        row.actual_kop, row.estimated = None, False
    else:
        raise PanelError("bad_status", 422)
    row.outcome, row.settled_at = outcome, now()
    db.flush()
    run = db.get(AiProbeRun, row.run_id)
    if run is not None and run.status not in ("planned", "running"):
        recompute_cost(db, run)  # исход пришел после закрытия замера: сумма замера остается верной


def spent_expr():
    """Сколько попытка стоит в учете лимитов: not_sent это 0; answered это факт (или оценка); резерв без исхода и
    sent_no_answer это резерв по оценке (после сбоя службы он не возвращается сам)."""
    return case((AiProbeSpend.outcome == "not_sent", 0),
                (AiProbeSpend.outcome == "answered", AiProbeSpend.actual_kop),
                else_=AiProbeSpend.reserved_kop)


def spent_kop(db: Session, *, client_id=None, system=None, since: date | None = None, until: date | None = None,
              run_id=None, mode: str = "live") -> int:
    """Потрачено копеек по выбранным признакам (день по Москве включительно) в замерах одного режима. По умолчанию
    live: расходы fake-замеров это проверки без денег и в учет настоящих лимитов не входят; лимиты fake-замеров
    считаются отдельно от live (тесты лимитов с поддельным адаптером, #661). Без клиента и замера в сумму входят и
    расходы удаленных клиентов (keep_spend)."""
    q = (select(func.coalesce(func.sum(spent_expr()), 0)).select_from(AiProbeSpend)
         .join(AiProbeRun, AiProbeRun.id == AiProbeSpend.run_id))
    conds, past = [AiProbeRun.mode == mode], [AiProbeSpendPast.mode == mode]
    if client_id is not None:
        conds.append(AiProbeSpend.client_id == client_id)
    if run_id is not None:
        conds.append(AiProbeSpend.run_id == run_id)
    for model, out in ((AiProbeSpend, conds), (AiProbeSpendPast, past)):
        if system is not None:
            out.append(model.system == system)
        if since is not None:
            out.append(model.day >= since)
        if until is not None:
            out.append(model.day <= until)
    total = select(q.where(and_(*conds)).scalar_subquery())
    if client_id is None and run_id is None:
        # одним запросом: удаление клиента между двумя запросами пропало бы из суммы или вошло бы в нее дважды
        kept = select(func.coalesce(func.sum(AiProbeSpendPast.kop), 0)).where(and_(*past)).scalar_subquery()
        total = select(q.where(and_(*conds)).scalar_subquery() + kept)
    return int(db.scalar(total) or 0)


def keep_spend(db: Session, client_id) -> None:
    """Перед удалением данных клиента (#627): его расходы переходят в суммы по дням и системам без клиента. Строки
    расходов удаляет вызывающий в той же транзакции; блокировка строк не дает списанию пройти мимо суммы."""
    db.execute(select(AiProbeSpend.run_id).where(AiProbeSpend.client_id == client_id).with_for_update())
    kop = func.sum(spent_expr())
    rows = (select(AiProbeSpend.day, AiProbeSpend.system, AiProbeRun.mode, kop)
            .join(AiProbeRun, AiProbeRun.id == AiProbeSpend.run_id).where(AiProbeSpend.client_id == client_id)
            .group_by(AiProbeSpend.day, AiProbeSpend.system, AiProbeRun.mode).having(kop > 0))
    stmt = insert(AiProbeSpendPast).from_select(["day", "system", "mode", "kop"], rows)
    db.execute(stmt.on_conflict_do_update(index_elements=["day", "system", "mode"],
                                          set_={"kop": AiProbeSpendPast.kop + stmt.excluded.kop}))


def recompute_cost(db: Session, run: AiProbeRun) -> int:
    """Сумма замера из строк расходов (любой режим); оценка, если есть попытка без факта."""
    total = db.scalar(select(func.coalesce(func.sum(spent_expr()), 0)).where(AiProbeSpend.run_id == run.id))
    estimated = db.scalar(select(func.count()).select_from(AiProbeSpend).where(
        AiProbeSpend.run_id == run.id, or_(AiProbeSpend.estimated.is_(True), AiProbeSpend.outcome.in_(
            ("reserved", "sent_no_answer"))))) > 0
    run.cost_kop, run.cost_estimated = int(total), estimated
    db.flush()
    return run.cost_kop


# --- показатели ---------------------------------------------------------------------------------------------------

def summary(db: Session, run: AiProbeRun) -> dict:
    """Показатели замера. Доля упоминаний и ссылок считается только по вопросам `general` с полным ответом (`ok`)
    и делится на число таких полученных ответов (нет ответа это «нет данных», не «не упомянут»); вывод (`conclusion`)
    только если такие ответы есть не меньше чем на 75% general-вопросов панели, замер завершен (`done`) и ни один
    ответ не оборван лимитом. `branded` отдельным блоком и в долю не входит. Ответы без данных (`no_answer`, `limit`,
    `partial`) считаются отдельно и в долю не входят."""
    panel = db.get(AiPanel, run.panel_id)
    kinds = dict(db.execute(select(AiPanelQuestion.question_key, AiPanelQuestion.kind)
                            .where(AiPanelQuestion.panel_id == run.panel_id)).all())
    answers = db.scalars(select(AiProbeAnswer).where(AiProbeAnswer.run_id == run.id)).all()
    general_total = sum(1 for k in kinds.values() if k == GENERAL)
    out = {"run_id": str(run.id), "system": run.system, "kind": run.kind, "mode": run.mode, "status": run.status,
           "planned_for": run.planned_for.isoformat(), "panel_version": panel.version, "model": run.model,
           "model_version": run.model_version, "region_requested": run.region_requested,
           "region_applied": run.region_applied, "general_total": general_total}
    ok_general = [a for a in answers if kinds.get(a.question_key) == GENERAL and a.status == "ok"]
    out["general_answered"] = len(ok_general)
    out["general_partial"] = sum(1 for a in answers if kinds.get(a.question_key) == GENERAL and a.status == "partial")
    out["general_no_data"] = general_total - len(ok_general) - out["general_partial"]
    need = -(-general_total * 3 // 4)  # не меньше 75%, округление вверх: 15 вопросов это 12 ответов
    # оборван лимитом на любом вопросе или замер закрыт как «не выполнен: лимит» (в том числе до первого вопроса):
    # вывода нет (решение 141)
    cut = run.status == "limit" or any(a.status == "limit" for a in answers)
    sample_ok = general_total > 0 and len(ok_general) >= need and run.status == "done" and not cut
    out["conclusion"] = sample_ok
    if sample_ok:
        mentions = sum(1 for a in ok_general if a.brand_mentioned or a.domain_mentioned)
        links = sum(1 for a in ok_general if a.site_linked)
        out["mention_share"] = round(mentions / len(ok_general), 2)
        out["link_share"] = round(links / len(ok_general), 2)
    else:
        out["mention_share"] = out["link_share"] = None
        out["note"] = ("limit" if run.status == "limit" or cut else "not_done" if run.status != "done"
                       else "small_sample")
    branded = [a for a in answers if kinds.get(a.question_key) == BRANDED]
    out["branded"] = {"total": sum(1 for k in kinds.values() if k == BRANDED),
                      "answered": sum(1 for a in branded if a.status == "ok"),
                      "linked": sum(1 for a in branded if a.status == "ok" and a.site_linked)}
    return out


def trend(db: Session, client_id, system: str, kind: str, include_fake: bool = False) -> list[dict]:
    """Замеры системы по датам: показатели и `series_break` там, где версия панели сменилась (сравнивать через разрыв
    нельзя, на графике это разрыв ряда с подписью). Поддельные замеры (fake) только с include_fake."""
    q = select(AiProbeRun).where(AiProbeRun.client_id == client_id, AiProbeRun.system == system,
                                 AiProbeRun.kind == kind).order_by(AiProbeRun.planned_for)
    if not include_fake:
        q = q.where(AiProbeRun.mode == "live")
    out, prev = [], None
    for run in db.scalars(q):
        row = summary(db, run)
        row["series_break"] = prev is not None and prev != row["panel_version"]
        prev = row["panel_version"]
        out.append(row)
    return out


def compare(db: Session, a: AiProbeRun, b: AiProbeRun) -> dict:
    """Сравнение двух замеров: только одна система, один вид, один режим и одна версия панели; иначе PanelError
    not_comparable (409). Сравниваются показатели с одинаковыми ключами вопросов, поэтому общая версия обязательна."""
    pa, pb = db.get(AiPanel, a.panel_id), db.get(AiPanel, b.panel_id)
    if (a.client_id != b.client_id or a.system != b.system or a.kind != b.kind or a.mode != b.mode
            or pa.version != pb.version):
        raise PanelError("not_comparable", 409)
    sa_, sb_ = summary(db, a), summary(db, b)
    delta = None
    if sa_["conclusion"] and sb_["conclusion"]:
        delta = {"mention_share": round(sb_["mention_share"] - sa_["mention_share"], 2),
                 "link_share": round(sb_["link_share"] - sa_["link_share"], 2)}
    return {"first": sa_, "second": sb_, "delta": delta}
