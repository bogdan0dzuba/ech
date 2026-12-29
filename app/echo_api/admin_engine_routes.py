"""«Состояние движка» одним экраном владельцу (Issue #1100): GET /api/admin/engine, только super_admin.

Только счетчики по всей платформе: ни названий, ни адресов, ни id клиентов. Числа считаются теми же функциями и по тем
же правилам, что печатает `server-verify` (`echo-ctl numbers` и `publisher-status`), поэтому экран и запуск не
расходятся. Отличие одно: удаленные проекты в разбивку по клиентам не входят и показаны отдельным числом.

Чисел, периода и даты Google здесь нет (решение 110): только состояние сбора Search Console и GA4, как его печатает
`numbers`. Только чтение.
"""
import logging
from collections import Counter
from datetime import timedelta

from fastapi import APIRouter, Depends
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from echo_api import connections as conns
from echo_api import job_health, publish_connection, site_health
from echo_api import numbers_summary as numbers
from echo_api.admin_routes import require_super
from echo_api.database import get_db
from echo_api.models import Client, Connection, Publication, SiteMetric, now
from echo_api.publishing import attention, restore_guard

log = logging.getLogger("echo_api.admin_engine")

router = APIRouter(prefix="/api/admin", dependencies=[Depends(require_super)])

# основные источники групп строки `totals` в `echo-ctl numbers`
SOURCES = ("goals", "indexing", "google_search", "google_traffic", "speed")
GOOGLE_OFF = ("google_not_connected", "google_scope_not_granted")
GOOGLE_STALE = timedelta(days=2)  # сбор идет раз в сутки
PROVIDERS = (conns.PROVIDER, conns.GOOGLE)
ALERTS_LATE = timedelta(hours=1)  # тот же порог, что `alerts_overdue` в `echo-ctl publisher-status`
# причины из «Требует человека», по которым список «Клиенты» умеет отбирать (`?reason=`): правила те же, что у счетчиков
REASONS = (*PROVIDERS, "channels", "site_error", "site_pending", *SOURCES)


def _site_state(state: dict) -> str:
    """`team_pending` с форматом, который подтверждает или дополняет клиент, это ход клиента, а не наш."""
    if state["reason"] == "no_site":
        return "no_site"
    if state["state"] == "team_pending" and state.get("format_wait") in ("confirm", "article"):
        return "action_required"
    return state["state"]


def _google_state(source: dict, attempted_at) -> str:
    """Состояние сбора Google по тому же, что печатает `numbers` (`status`, `reason`, `result`): сбой и застрявший
    сборщик видны и тогда, когда числа есть и потому скрыты (`support_hidden`)."""
    if source["reason"] in GOOGLE_OFF:
        return "not_connected"
    if source["reason"] != "support_hidden":
        return source["status"]
    if source["result"] != "done":
        return "error"
    return "stale" if attempted_at < now() - GOOGLE_STALE else "ok"


def _source_state(db: Session, client_id, key: str, built: dict | None) -> str:
    if key not in site_health.GOOGLE_KEYS:
        return built["status"] if built else "no_data"
    row = db.get(SiteMetric, (client_id, key))
    return _google_state(numbers._source(key, built, row, None), row.attempted_at if row else None)


def _client_state(db: Session, client_id) -> tuple[dict[str, str], str, list[str]]:
    built = {s["key"]: s for s in site_health.build(db, client_id, nested=True)["sources"]}
    states = {key: _source_state(db, client_id, key, built.get(key)) for key in SOURCES}
    state = publish_connection.status(db, client_id)
    return states, _site_state(state), numbers._channels(db, client_id).split()


def _broken(on: list[str]) -> int:
    return sum(item.split("=", 1)[1].startswith("needs_action/") for item in on)


def clients_with(db: Session, reason: str) -> set:
    """Id клиентов, из которых сложен счетчик строки `reason`. Клиент, которого не удалось посчитать, не входит."""
    live = Client.status.is_distinct_from("deleted")
    if reason in PROVIDERS:
        return set(db.scalars(select(Connection.client_id).join(Client, Client.id == Connection.client_id)
                              .where(live, Connection.provider == reason, Connection.status == "needs_action")))
    found = set()
    for client_id in db.scalars(select(Client.id).where(live)):
        try:
            with db.begin_nested():
                states, site, on = _client_state(db, client_id)
        except Exception as e:  # noqa: BLE001 - текст ошибки наружу не идет
            log.warning("отбор по причине: клиент не посчитан (%s)", type(e).__name__)
            continue
        if reason == "channels":
            hit = _broken(on) > 0
        elif reason in ("site_error", "site_pending"):
            hit = site == {"site_error": "error", "site_pending": "team_pending"}[reason]
        else:
            hit = states[reason] in ("error", "stale")
        if hit:
            found.add(client_id)
    return found


def _clients(db: Session, ids: list) -> dict:
    """По клиентам: сбор чисел, подключение сайта и анонсы. Сбой на одном клиенте не роняет экран: он в `failed`."""
    sources: dict[str, Counter[str]] = {key: Counter() for key in SOURCES}
    publish: Counter[str] = Counter()
    channels: Counter[str] = Counter()
    broken = failed = 0
    for client_id in ids:
        try:
            with db.begin_nested():
                states, site, on = _client_state(db, client_id)
        except Exception as e:  # noqa: BLE001 - текст ошибки наружу не идет
            log.warning("состояние движка: клиент не посчитан (%s)", type(e).__name__)
            failed += 1
            continue
        for key in SOURCES:
            sources[key][states[key]] += 1
        publish[site] += 1
        for item in on:
            name, value = item.split("=", 1)
            if value == "active/on":
                channels[name] += 1
        broken += _broken(on)
    return {"sources": sources, "publish": publish, "channels": channels, "broken": broken, "failed": failed}


def _connections(db: Session, total: int) -> dict:
    rows = db.execute(select(Connection.provider, Connection.status, func.count())
                      .join(Client, Client.id == Connection.client_id)
                      .where(Client.status.is_distinct_from("deleted"), Connection.provider.in_(PROVIDERS))
                      .group_by(Connection.provider, Connection.status)).all()
    out = {}
    for provider in PROVIDERS:
        counts = {status: n for name, status, n in rows if name == provider}
        out[provider] = {**{s: counts.get(s, 0) for s in ("active", "needs_action", "revoked")},
                         "none": total - sum(counts.values())}
    return out


def _publications(db: Session) -> dict:
    """Те же запросы, что `python -m echo_api.publishing status` (это сверяет тест)."""
    statuses = dict(db.execute(select(Publication.status, func.count()).group_by(Publication.status)).all())
    late_alerts = db.scalar(select(func.count()).select_from(Publication).where(
        Publication.alert_pending.is_(True),
        func.coalesce(Publication.alert_since, Publication.updated_at) < now() - ALERTS_LATE))
    return {
        "statuses": statuses,
        "publisher": publish_connection.publisher_state(db),
        "restore_check": sum(restore_guard.counts(db)["restore_check"].values()),
        "alerts_overdue": late_alerts,
    }


def _jobs(db: Session) -> dict:
    moment = now()
    rows, silent, failing = job_health.current(db, moment)

    def view(row):
        return {"title": job_health.JOBS[row.job].title, "errors": row.errors,
                "last_ok_at": row.last_ok_at.isoformat() if row.last_ok_at else None}

    # прогон `echo-notify`: обходы внутри API отмечаются сами и его остановку скрыли бы
    runs = [r.last_run_at for r in rows if not job_health.JOBS[r.job].sweep]
    return {"total": job_health.TOTAL, "known": len(rows),
            "last_run_at": max(runs).isoformat() if runs else None,
            "failing": [{**view(r), "overdue": job_health.overdue(r, moment)} for r in failing],
            "silent": [view(r) for r in silent]}


def overview(db: Session) -> dict:
    moment = now()
    ids = list(db.scalars(select(Client.id).where(Client.status.is_distinct_from("deleted"))
                          .order_by(Client.created_at, Client.id)))
    deleted = db.scalar(select(func.count()).select_from(Client).where(Client.status == "deleted"))
    per_client = _clients(db, ids)
    return {
        "generated_at": moment.isoformat(),
        "clients": {"total": len(ids), "deleted": deleted, "failed": per_client["failed"]},
        "connections": _connections(db, len(ids)),
        "site": dict(per_client["publish"]),
        "channels": {name: per_client["channels"][name] for name in ("tg", "vk", "threads")},
        "channels_broken": per_client["broken"],
        "sources": {key: dict(per_client["sources"][key]) for key in SOURCES},
        "publications": _publications(db),
        "attention": attention.counts(db),
        "jobs": _jobs(db),
    }


@router.get("/engine")
def engine(db: Session = Depends(get_db)):
    return overview(db)
