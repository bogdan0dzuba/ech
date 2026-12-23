"""Лимиты расходов на замеры нейросетей в админке (Issue #661, docs/AI-VISIBILITY.md, 3.3). Только суперадмин:
чтение состояния (`require_super`), изменение лимитов и флага `live`
(`require_super_fresh`, как у ключей ИИ). Журнал платформы: `ai_probe.limit`, `ai_probe.live` (имя лимита, система,
направление изменения, ссылка B14.16; сумм в журнале нет). Сумма лимита не выше предела владельца (455 руб. на клиента в
месяц, общий не выше 455 руб. на каждого клиента с панелью). Платных запросов нет: `live` флаг запросов не включает."""
from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict, StrictBool, StrictInt, StrictStr
from sqlalchemy.orm import Session

from echo_api import ai_probe_limits as lim
from echo_api.admin_routes import Admin, require_admin, require_super, require_super_fresh
from echo_api.database import get_db
from echo_api.route_tools import reply

router = APIRouter(prefix="/api/admin/ai-probe", dependencies=[Depends(require_admin)])


class LimitIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: StrictStr
    kop: StrictInt
    system: StrictStr | None = None


class LiveIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    enabled: StrictBool


@router.get("")
def state(admin: Admin = Depends(require_super), db: Session = Depends(get_db)):
    return reply(lim.status(db))


@router.put("/limits")
def limit_set(body: LimitIn, admin: Admin = Depends(require_super_fresh), db: Session = Depends(get_db)):
    try:
        lim.lock(db)
        lim.set_limit(db, admin.user, body.name, body.kop, body.system)
        db.commit()
    except lim.LimitError as exc:
        db.rollback()
        return reply({"error": exc.code}, exc.status)
    return reply(lim.status(db))


@router.put("/live")
def live_set(body: LiveIn, admin: Admin = Depends(require_super_fresh), db: Session = Depends(get_db)):
    try:
        lim.lock(db)
        lim.set_live(db, admin.user, body.enabled)
        db.commit()
    except lim.LimitError as exc:
        db.rollback()
        return reply({"error": exc.code}, exc.status)
    return reply(lim.status(db))
