"""Замер нейросетей в админке: выбор, цена, лимиты, включение и остановка (#661, #662, docs/AI-VISIBILITY.md, 3.3).
Только суперадмин. Журнал платформы: `ai_probe.limit`, `ai_probe.live` (имя лимита, система, направление изменения,
ссылка B14.16; сумм в журнале нет). Предел владельца 455 руб. на клиента в месяц обойти отсюда нельзя.

`POST /launch` включает замер одним шагом и требует сумму, которую человек видел на экране; `PUT /live` с `false`
останавливает: следующий вопрос уже не уходит. Пока сервер не в режиме `live`, включить нельзя (`server_off`): иначе
согласие, данное сегодня, сработало бы позже, при смене режима. Сам маршрут платных запросов не делает, их делает
служба по таймеру."""
from typing import Literal

from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict, StrictInt, StrictStr
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from echo_api import ai_probe_limits as lim
from echo_api import ai_probe_live as live
from echo_api import service_hold
from echo_api.admin_routes import Admin, require_admin, require_super, require_super_fresh
from echo_api.database import get_db
from echo_api.models import AiPanel, AiProbeRun, Client, Site
from echo_api.route_tools import reply

router = APIRouter(prefix="/api/admin/ai-probe", dependencies=[Depends(require_admin)])


class LimitIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: StrictStr
    kop: StrictInt
    system: StrictStr | None = None


class LiveIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    enabled: Literal[False]  # включает только `launch`: там сверяются сумма и ключи


class LaunchIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    systems: list[StrictStr]
    per_month: StrictInt
    month_kop: StrictInt


def _clients(db: Session) -> list[dict]:
    """Клиенты с сайтом: есть ли утвержденные вопросы или черновик и когда был последний платный замер."""
    panels: dict = {}
    for client_id, status in db.execute(select(AiPanel.client_id, AiPanel.status).where(
            AiPanel.status.in_(("approved", "draft")))):
        panels.setdefault(client_id, set()).add(status)
    last = {row[0]: row[1] for row in db.execute(select(AiProbeRun.client_id, func.max(AiProbeRun.finished_at)).where(
        AiProbeRun.mode == "live", AiProbeRun.status == "done").group_by(AiProbeRun.client_id))}
    rows = db.execute(select(Client.id, Client.name, Site.url).join(Site, Site.client_id == Client.id).where(
        Client.status.is_distinct_from("deleted"), service_hold.not_held(Client.id, service_hold.FULL))
        .order_by(Client.name, Client.id))
    out = []
    for client_id, name, url in rows:
        done, have = last.get(client_id), panels.get(client_id, set())
        out.append({"id": str(client_id), "name": name, "site": url, "approved": "approved" in have,
                    "draft": "draft" in have, "last_done": done.isoformat() if done else None})
    return out


def _state(db: Session) -> dict:
    systems, per_month = lim.chosen(db)
    quotes = {s: live.CATALOG[s].quote_kop for s in systems if s in live.CATALOG}
    need = lim.month_plan(quotes, per_month, lim.clients_with_panel(db))["total"]
    status = lim.status(db)
    return {**status, "per_month": per_month, "launched": status["live"] and bool(quotes),
            # клиентов стало больше или цена выросла: лимитов на всех не хватит, пока их не подтвердят заново
            "budget_short": status["live"] and need > status["effective"]["total_month"],
            "systems": [{"system": s.system, "kind": s.kind, "title": s.title, "key": live.key_state(db, s),
                         "key_url": s.key_url, "key_model": s.key_model, "chosen": s.system in systems,
                         "client_kop": lim.month_plan({s.system: s.quote_kop}, 1, 1)["client"]}
                        for s in live.CATALOG.values()],
            "client_list": _clients(db)}


@router.get("")
def state(admin: Admin = Depends(require_super), db: Session = Depends(get_db)):
    return reply(_state(db))


@router.post("/launch")
def launch(body: LaunchIn, admin: Admin = Depends(require_super_fresh), db: Session = Depends(get_db)):
    if lim.mode() != "live":
        return reply({"error": "server_off"}, 409)
    wanted = list(dict.fromkeys(body.systems))
    specs = [live.CATALOG[s] for s in wanted if s in live.CATALOG]
    if len(specs) != len(wanted):
        return reply({"error": "bad_system"}, 422)
    try:
        lim.lock(db)
        if any(live.key_state(db, s) != "ok" for s in specs):
            raise lim.LimitError("no_key", 409)
        lim.launch(db, admin.user, {s.system: s.quote_kop for s in specs}, body.per_month, body.month_kop)
        db.commit()
    except lim.LimitError as exc:
        db.rollback()
        return reply({"error": exc.code}, exc.status)
    return reply(_state(db))


@router.put("/limits")
def limit_set(body: LimitIn, admin: Admin = Depends(require_super_fresh), db: Session = Depends(get_db)):
    try:
        lim.lock(db)
        lim.set_limit(db, admin.user, body.name, body.kop, body.system)
        db.commit()
    except lim.LimitError as exc:
        db.rollback()
        return reply({"error": exc.code}, exc.status)
    return reply(_state(db))


@router.put("/live")
def live_stop(body: LiveIn, admin: Admin = Depends(require_super_fresh), db: Session = Depends(get_db)):
    lim.lock(db)
    lim.set_live(db, admin.user, False)
    db.commit()
    return reply(_state(db))
