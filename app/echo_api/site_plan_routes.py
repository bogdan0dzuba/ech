"""План оптимизации сайта клиента (Issue #364, решение 96): GET и POST /api/site/plan. Сайт только читается.

GET видят все участники клиента и админ в режиме «поддержка» (только чтение). POST запускает проверку сохраненного
сайта клиента (только владелец): адреса в запросе нет, проверяется всегда сайт из кабинета (защита от SSRF).
POST /plan/auto: первая диагностика сайта сама (Issue #439), только владелец, без тела и без адреса. Идемпотентна: запускает
только если диагностика сохраненного адреса еще не запускалась или пришло время повтора неудачной (решение 1518); тот же лимит, замок домена и потолок процесса, что у кнопки;
всегда 200 с состоянием плана, retry_after > 0 значит «рано, повторите позже». Выключатель: ECHO_SITE_AUTO_PLAN=off.
Ответы POST: 202 (запущено или уже идет), 409 no_site (сайт не сохранен), 429 rate_limited (рано, Retry-After),
503 busy (процесс занят проверками, Retry-After).
"""
from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from echo_api import site_plan_service as svc
from echo_api.api_routes import Current, current, owner
from echo_api.config import Settings, get_settings
from echo_api.database import get_db
from echo_api.models import Site

router = APIRouter(prefix="/api/site")


@router.get("/plan")
def get_plan(cur: Current = Depends(current), db: Session = Depends(get_db), settings: Settings = Depends(get_settings)):
    return svc.view(db, cur.client.id, settings.site_auto_plan)


@router.post("/plan")
def run_plan(cur: Current = Depends(owner), db: Session = Depends(get_db), tools=Depends(svc.get_tools),
             runner=Depends(svc.get_runner), settings: Settings = Depends(get_settings)):
    site = db.scalar(select(Site).where(Site.client_id == cur.client.id))
    if site is None:
        return JSONResponse({"error": "no_site"}, status_code=409)
    if not svc.try_acquire():  # слот процесса занят до запроса к базе: у клиента лимит не тратится
        return JSONResponse({"error": "busy"}, status_code=503, headers={"Retry-After": "30"})
    claim = svc.start(db, cur.client.id, site, tools, runner)
    if claim.kind == "unavailable":
        return JSONResponse({"error": "work_unavailable"}, status_code=403)
    if claim.kind == "limited":
        return JSONResponse({"error": "rate_limited", "retry_after": claim.retry_after}, status_code=429,
                            headers={"Retry-After": str(claim.retry_after)})
    return JSONResponse(svc.view(db, cur.client.id, settings.site_auto_plan), status_code=202)


@router.post("/plan/auto")
def auto_plan(cur: Current = Depends(owner), db: Session = Depends(get_db), tools=Depends(svc.get_tools),
              runner=Depends(svc.get_runner), settings: Settings = Depends(get_settings)):
    site = db.scalar(select(Site).where(Site.client_id == cur.client.id))
    claim = None
    if settings.site_auto_plan:
        claim = svc.auto_start(db, cur.client.id, site, tools, runner)
    out = svc.view(db, cur.client.id, settings.site_auto_plan)
    if claim is not None and claim.kind == "limited":
        out["retry_after"] = max(out["retry_after"], claim.retry_after)
    return JSONResponse(out, headers={"Cache-Control": "no-store"})
