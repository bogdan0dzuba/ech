"""План оптимизации сайта клиента (Issue #364, решение 94): GET и POST /api/site/plan. Сайт только читается.

GET видят все участники клиента и админ в режиме «поддержка» (только чтение). POST запускает проверку сохраненного
сайта клиента (только владелец): адреса в запросе нет, проверяется всегда сайт из кабинета (защита от SSRF).
Ответы POST: 202 (запущено или уже идет), 409 no_site (сайт не сохранен), 429 rate_limited (рано, Retry-After),
503 busy (процесс занят проверками, Retry-After).
"""
from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from echo_api import site_plan_service as svc
from echo_api.api_routes import Current, current, owner
from echo_api.database import get_db
from echo_api.models import Site

router = APIRouter(prefix="/api/site")


@router.get("/plan")
def get_plan(cur: Current = Depends(current), db: Session = Depends(get_db)):
    return svc.view(db, cur.client.id)


@router.post("/plan")
def run_plan(cur: Current = Depends(owner), db: Session = Depends(get_db), tools=Depends(svc.get_tools),
             runner=Depends(svc.get_runner)):
    site = db.scalar(select(Site).where(Site.client_id == cur.client.id))
    if site is None:
        return JSONResponse({"error": "no_site"}, status_code=409)
    if not svc.try_acquire():  # слот процесса занят до запроса к базе: у клиента лимит не тратится
        return JSONResponse({"error": "busy"}, status_code=503, headers={"Retry-After": "30"})
    claim = svc.start(db, cur.client.id, site, tools, runner)
    if claim.kind == "limited":
        return JSONResponse({"error": "rate_limited", "retry_after": claim.retry_after}, status_code=429,
                            headers={"Retry-After": str(claim.retry_after)})
    return JSONResponse(svc.view(db, cur.client.id), status_code=202)
