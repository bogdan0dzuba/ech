"""Замеры нейросетей в кабинете клиента: раздел «Нейросети», блок «Контрольные вопросы» (Issue #610, B14.14,
docs/AI-VISIBILITY.md, 3.7; решение 159 предв.).

Что видит клиент:
- только замеры `live`: поддельные (`fake`) замеры проверок клиенту не показываются никогда;
- по каждой системе и виду (`search` или `model`) последние закрытые замеры (`done`, `limit`, `failed`) с показателями
  `ai_probe_store.summary` (доля считается только по полным ответам, вывода нет при малой выборке или лимите);
- дату замера по фактическому окончанию (`measured_on`) и около какой даты следующий, только пока расписание работает;
- по вопросам утвержденной панели: признаки ответа последнего замера каждой системы, а текст ответа и источники
  отдельным запросом по одному вопросу (текст до 100 000 знаков, весь замер одним ответом был бы тяжелым).

Что клиент не видит: суммы расходов, попытки, токены, варианты названия, конкурентов и найденные конкуренты в ответе
(это настройки панели админа), черновик панели. Режим «поддержка» маршрут не читает (`support.ALLOWED_GET`).
"""
from datetime import date

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from echo_api import ai_panel_service as svc
from echo_api import ai_probe_limits as lim
from echo_api import ai_probe_runner as runner
from echo_api import ai_probe_store as st
from echo_api import work_access
from echo_api.ai_panel import PanelError
from echo_api.models import AiPanel, AiProbeAnswer, AiProbeRun

CLOSED = ("done", "limit", "failed")
HISTORY = 12  # замеров одной системы в ответе: два в месяц, полгода
SUMMARY_KEYS = ("planned_for", "status", "panel_version", "conclusion", "mention_share", "link_share", "note",
                "general_total", "general_answered", "branded", "series_break")


def _runs(db: Session, client_id) -> list[AiProbeRun]:
    """Закрытые live-замеры от старых к новым. После переутверждения панели планировщик создает замеры новой версии
    на те же даты, что у прежней, поэтому на одной дате выше версия панели, затем время окончания, создания и id:
    порядок не зависит от физического порядка строк (приемка PR 713, С1). Замер `failed` без единой строки ответа
    не начинался (имя модели неизвестно, список моделей недоступен) или оборвался на первом вопросе: показать клиенту
    нечего, строки о нем нет."""
    asked = select(AiProbeAnswer.run_id).where(AiProbeAnswer.run_id == AiProbeRun.id).exists()
    return list(db.scalars(select(AiProbeRun).join(AiPanel, AiPanel.id == AiProbeRun.panel_id).where(
        AiProbeRun.client_id == client_id, AiProbeRun.mode == "live", AiProbeRun.status.in_(CLOSED),
        or_(AiProbeRun.status != "failed", asked))
        .order_by(AiProbeRun.system, AiProbeRun.kind, AiProbeRun.planned_for, AiPanel.version,
                  AiProbeRun.finished_at.asc().nulls_first(), AiProbeRun.created_at, AiProbeRun.id)))


def measured_on(run: AiProbeRun) -> str:
    """Дата замера для клиента: день фактического окончания по Москве. Назначенный замер может ждать ключа или
    службы, поэтому плановая дата не равна дню, когда получены ответы (приемка PR 713, Н1). Без окончания: плановая
    дата."""
    return (st.moscow_day(run.finished_at) if run.finished_at else run.planned_for).isoformat()


def _on(db: Session) -> bool:
    return lim.mode() == "live" and lim.live_flag(db)


def running(db: Session, client_id) -> bool:
    """Замер у клиента сейчас включен: разрешен на сервере и суперадмином, нейросети выбраны, вопросы утверждены,
    работы по проекту разрешены (условия `ai_probe_runner.plan`)."""
    return _on(db) and bool(lim.chosen(db)[0]) and svc.approved(db, client_id) is not None \
        and work_access.allows(db, client_id, "probe")


def _next_slot(db: Session, runs: list[AiProbeRun], today: date) -> str | None:
    """Не раньше какой даты следующий замер: ближайший срок (`ai_probe_runner.next_day`) среди выбранных систем. Замер
    выключен или срок прошел, а замера нет: None, дату, которую никто не выполнит, не обещаем."""
    if not _on(db):
        return None
    systems, per_month = lim.chosen(db)
    last = {(r.system, r.kind): r for r in runs if r.system in systems}  # runs от старых к новым
    dates = [runner.next_day(db, r, per_month) for r in last.values()]
    return min(dates).isoformat() if dates and min(dates) >= today else None


def _latest(db: Session, client_id, panel: AiPanel) -> list[AiProbeRun]:
    """Последний закрытый live-замер этой панели по каждой паре (система, вид). Замер без единого полного ответа
    (лимит кончился до первого вопроса) и незавершенный (`failed`) прежний с ответами не заслоняют, как в
    `ai_insights`; незавершенный показываем, только если другого с ответами нет."""
    runs = [r for r in _runs(db, client_id) if r.panel_id == panel.id]
    ended = [r.id for r in runs if r.status != "failed"]
    full = set(db.scalars(select(AiProbeAnswer.run_id).where(
        AiProbeAnswer.run_id.in_(ended), AiProbeAnswer.status == "ok").distinct()))
    out: dict = {}
    for run in runs:  # по возрастанию даты: остается последний
        prev = out.get((run.system, run.kind))
        if prev is None or run.id in full or prev.id not in full:
            out[(run.system, run.kind)] = run
    return sorted(out.values(), key=lambda r: (r.system, r.kind))


def of_period(db: Session, client_id, first: date, last: date) -> list[dict]:
    """Замеры, законченные за first..last (дни по Москве), для месячного отчета: по каждой системе последний замер с
    выводом, а без него последний с причиной note. named: в скольких из answered полных ответов о нише назвали компанию
    или ее сайт; без вывода None. Вопросы, тексты и чужие названия не отдаются."""
    out: dict = {}
    for run in _runs(db, client_id):  # по возрастанию даты: остается последний
        day = measured_on(run)
        if not first.isoformat() <= day <= last.isoformat():
            continue
        s, prev = st.summary(db, run), out.get((run.system, run.kind))
        if prev is not None and prev["named"] is not None and not s["conclusion"]:
            continue
        # доля округлена до сотых: обратный счет точен, пока ответов меньше ста (в панели их до 20)
        named = round(s["mention_share"] * s["general_answered"]) if s["conclusion"] else None
        out[(run.system, run.kind)] = {"system": run.system, "kind": run.kind, "measured_on": day, "named": named,
                                       "answered": s["general_answered"], "total": s["general_total"],
                                       "note": s.get("note")}
    return [out[key] for key in sorted(out)]


def _mentioned(a: AiProbeAnswer):
    """Название или домен в ответе: True, False или None («нет данных»: ответа нет или он оборван без находки)."""
    if a.status not in ("ok", "partial"):
        return None
    if a.brand_mentioned or a.domain_mentioned:
        return True
    if a.brand_mentioned is None or a.domain_mentioned is None:
        return None
    return False


def _linked(a: AiProbeAnswer):
    return a.site_linked if a.status in ("ok", "partial") else None


def results(db: Session, client_id) -> dict:
    """Ответ GET /api/ai-panel/results. Нет утвержденной панели: `panel_version` пусто, систем и вопросов нет."""
    panel = svc.approved(db, client_id)
    runs = _runs(db, client_id)
    out = {"panel_version": panel.version if panel else None,
           "next_planned": _next_slot(db, runs, st.moscow_day()) if panel else None,
           "systems": [], "questions": []}
    groups: dict = {}
    for run in runs:
        groups.setdefault((run.system, run.kind), []).append(run)
    for (system, kind), runs in groups.items():
        history, prev = [], None
        for run in runs[-HISTORY:]:
            row = st.summary(db, run)
            row["series_break"] = prev is not None and prev != row["panel_version"]
            prev = row["panel_version"]
            history.append({**{k: row.get(k) for k in SUMMARY_KEYS}, "measured_on": measured_on(run)})
        last = runs[-1]
        # маршрут (напрямую или шлюз) это наша настройка доступа: клиенту не отдается
        out["systems"].append({"system": system, "kind": kind, "model": last.model,
                               "model_version": last.model_version, "region_applied": last.region_applied,
                               "history": history[::-1]})  # новые сверху
    if panel is None:
        return out
    latest = _latest(db, client_id, panel)
    answers: dict = {}
    if latest:
        for a in db.scalars(select(AiProbeAnswer).where(AiProbeAnswer.run_id.in_([r.id for r in latest]))):
            answers.setdefault(a.question_key, {})[a.run_id] = a
    by_id = {r.id: r for r in latest}
    for q in svc.questions_of(db, panel.id):
        got = answers.get(q.question_key, {})
        out["questions"].append({
            "key": q.question_key, "kind": q.kind, "text": q.text,
            "answers": [{"system": by_id[rid].system, "kind": by_id[rid].kind, "status": a.status,
                         "mentioned": _mentioned(a), "linked": _linked(a)}
                        for rid, a in sorted(got.items(), key=lambda kv: (by_id[kv[0]].system, by_id[kv[0]].kind))]})
    return out


def answers_of(db: Session, client_id, key: str) -> dict:
    """Ответ GET /api/ai-panel/results/{key}: текст и источники ответа последнего замера каждой системы на вопрос
    утвержденной панели. Нет панели или вопроса: PanelError 404. Текст после срока хранения (400 дней) удален:
    `text` пусто, `purged` true."""
    panel = svc.approved(db, client_id)
    if panel is None:
        raise PanelError("no_panel", 404)
    question = next((q for q in svc.questions_of(db, panel.id) if q.question_key == key), None)
    if question is None:
        raise PanelError("question_not_found", 404)
    items = []
    for run in _latest(db, client_id, panel):
        a = db.get(AiProbeAnswer, (run.id, key))
        if a is None:
            continue
        items.append({"system": run.system, "kind": run.kind, "planned_for": run.planned_for.isoformat(),
                      "measured_on": measured_on(run),
                      "model": run.model, "status": a.status, "mentioned": _mentioned(a), "linked": _linked(a),
                      "text": a.text if a.text_purged_at is None else None,
                      "purged": a.text_purged_at is not None,
                      "sources": list(a.citations or []) if a.status in ("ok", "partial") else []})
    return {"key": key, "text": question.text, "answers": items}

