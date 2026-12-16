"""Замеры нейросетей в кабинете клиента: раздел «Нейросети», блок «Контрольные вопросы» (Issue #610, B14.14,
docs/AI-VISIBILITY.md, 3.7; решение 159 предв.).

Что видит клиент:
- только замеры `live`: поддельные (`fake`) замеры проверок клиенту не показываются никогда;
- по каждой системе и виду (`search` или `model`) последние закрытые замеры (`done`, `limit`, `failed`) с показателями
  `ai_probe_store.summary` (доля считается только по полным ответам, вывода нет при малой выборке или лимите);
- ближайшую плановую дату замера, если она есть;
- по вопросам утвержденной панели: признаки ответа последнего замера каждой системы, а текст ответа и источники
  отдельным запросом по одному вопросу (текст до 100 000 знаков, весь замер одним ответом был бы тяжелым).

Что клиент не видит: суммы расходов, попытки, токены, варианты названия, конкурентов и найденные конкуренты в ответе
(это настройки панели админа), черновик панели. Режим «поддержка» маршрут не читает (`support.ALLOWED_GET`).
"""
from sqlalchemy import select
from sqlalchemy.orm import Session

from echo_api import ai_panel_service as svc
from echo_api import ai_probe_store as st
from echo_api.ai_panel import PanelError
from echo_api.models import AiPanel, AiProbeAnswer, AiProbeRun

CLOSED = ("done", "limit", "failed")
HISTORY = 12  # замеров одной системы в ответе: два в месяц, полгода
SUMMARY_KEYS = ("planned_for", "status", "panel_version", "conclusion", "mention_share", "link_share", "note",
                "general_total", "general_answered", "branded", "series_break")


def _runs(db: Session, client_id) -> list[AiProbeRun]:
    """Закрытые live-замеры от старых к новым. После переутверждения панели планировщик создает замеры новой версии
    на те же даты, что у прежней, поэтому на одной дате выше версия панели, затем время окончания, создания и id:
    порядок не зависит от физического порядка строк (приемка PR 713, С1)."""
    return list(db.scalars(select(AiProbeRun).join(AiPanel, AiPanel.id == AiProbeRun.panel_id).where(
        AiProbeRun.client_id == client_id, AiProbeRun.mode == "live", AiProbeRun.status.in_(CLOSED))
        .order_by(AiProbeRun.system, AiProbeRun.kind, AiProbeRun.planned_for, AiPanel.version,
                  AiProbeRun.finished_at.asc().nulls_first(), AiProbeRun.created_at, AiProbeRun.id)))


def _latest(db: Session, client_id) -> dict:
    """Последний закрытый live-замер по (система, вид)."""
    out: dict = {}
    for run in _runs(db, client_id):
        out[(run.system, run.kind)] = run  # по возрастанию даты: остается последний
    return out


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
    nxt = None
    if panel is not None:  # только будущие даты текущей панели: застрявший план прошлой даты не обещаем
        nxt = db.scalar(select(AiProbeRun.planned_for).where(
            AiProbeRun.client_id == client_id, AiProbeRun.panel_id == panel.id, AiProbeRun.mode == "live",
            AiProbeRun.status == "planned", AiProbeRun.planned_for >= st.moscow_day())
            .order_by(AiProbeRun.planned_for).limit(1))
    out = {"panel_version": panel.version if panel else None,
           "next_planned": nxt.isoformat() if nxt else None, "systems": [], "questions": []}
    groups: dict = {}
    for run in _runs(db, client_id):
        groups.setdefault((run.system, run.kind), []).append(run)
    for (system, kind), runs in groups.items():
        history, prev = [], None
        for run in runs[-HISTORY:]:
            row = st.summary(db, run)
            row["series_break"] = prev is not None and prev != row["panel_version"]
            prev = row["panel_version"]
            history.append({k: row.get(k) for k in SUMMARY_KEYS})
        last = runs[-1]
        # маршрут (напрямую или шлюз) это наша настройка доступа: клиенту не отдается
        out["systems"].append({"system": system, "kind": kind, "model": last.model,
                               "model_version": last.model_version, "region_applied": last.region_applied,
                               "history": history[::-1]})  # новые сверху
    if panel is None:
        return out
    latest = [r for r in _latest(db, client_id).values() if r.panel_id == panel.id]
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
    latest = sorted((r for r in _latest(db, client_id).values() if r.panel_id == panel.id),
                    key=lambda r: (r.system, r.kind))
    items = []
    for run in latest:
        a = db.get(AiProbeAnswer, (run.id, key))
        if a is None:
            continue
        items.append({"system": run.system, "kind": run.kind, "planned_for": run.planned_for.isoformat(),
                      "model": run.model, "status": a.status, "mentioned": _mentioned(a), "linked": _linked(a),
                      "text": a.text if a.text_purged_at is None else None,
                      "purged": a.text_purged_at is not None,
                      "sources": list(a.citations or []) if a.status in ("ok", "partial") else []})
    return {"key": key, "text": question.text, "answers": items}

