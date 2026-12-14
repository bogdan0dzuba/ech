"""Блог клиента на поддомене в кабинете (Issue #323, решение 78): адрес, запись DNS, подтверждение владения.

Смотрит любой участник клиента (и админ в режиме «поддержка», только чтение), меняет только владелец. Ошибки одной
формы {"error": код} (main.py). Проверка DNS идет к открытым резолверам, сайт клиента и Яндекс не вызываются.
"""
import threading

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field, StrictBool, StrictInt, StrictStr
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from echo_api import blog as blog_mod
from echo_api.api_routes import Current, _site, current, owner
from echo_api.database import get_db

router = APIRouter(prefix="/api/blog")
_slots = threading.BoundedSemaphore(4)  # одновременных проверок DNS на процесс: каждая ждет ответа резолверов


class BlogBody(BaseModel):
    host: StrictStr = Field(max_length=300)
    description: StrictStr = Field(default="", max_length=400)
    metrika_id: StrictInt | StrictStr | None = None
    indexable: StrictBool = True


def _fail(e: blog_mod.BlogError):
    status = 409 if e.code in ("host_taken", "no_site") else 422
    raise HTTPException(status, e.code) from None


@router.get("")
def get_blog(cur: Current = Depends(current), db: Session = Depends(get_db)):
    return blog_mod.view(blog_mod.get(db, cur.client.id), _site(db, cur.client.id))


@router.put("")
def put_blog(body: BlogBody, cur: Current = Depends(owner), db: Session = Depends(get_db)):
    site = _site(db, cur.client.id)
    try:
        blog = blog_mod.save(db, cur.client, site, cur.user.id, host=body.host, description=body.description,
                             metrika_id=body.metrika_id, indexable=body.indexable)
        db.commit()
    except blog_mod.BlogError as e:
        db.rollback()
        _fail(e)
    except IntegrityError:  # два запроса одного клиента сразу
        db.rollback()
        raise HTTPException(409, "conflict") from None
    return blog_mod.view(blog, site)


@router.delete("")
def delete_blog(cur: Current = Depends(owner), db: Session = Depends(get_db)):
    """Выключить блог: подтверждение снимается, имя освобождается, выгрузка скажет «снять» (docs/CLIENT-BLOG.md)."""
    blog = blog_mod.disable(db, cur.client, cur.user.id)
    db.commit()
    return blog_mod.view(blog, _site(db, cur.client.id))


@router.post("/check")
def check_blog(
    cur: Current = Depends(owner),
    db: Session = Depends(get_db),
    resolver=Depends(blog_mod.get_resolver),
):
    """Проверить запись DNS и подтвердить владение. Не чаще раза в 10 секунд на клиента (429, Retry-After)."""
    blog = blog_mod.get(db, cur.client.id)
    if blog is None or not blog.enabled:
        raise HTTPException(409, "no_blog")
    if not _slots.acquire(blocking=False):
        return JSONResponse({"error": "busy"}, status_code=503, headers={"Retry-After": "10"})
    try:
        if not blog_mod.allow_check(db, blog):
            return JSONResponse({"error": "rate_limited"}, status_code=429,
                                headers={"Retry-After": str(blog_mod.CHECK_INTERVAL)})
        try:
            blog_mod.run_check(db, blog, resolver, cur.user.id)
            db.commit()
        except blog_mod.BlogError as e:
            db.rollback()
            _fail(e)
        except IntegrityError:  # то же имя подтвердил другой клиент между проверкой и записью
            db.rollback()
            raise HTTPException(409, "host_taken") from None
    finally:
        _slots.release()
    return blog_mod.view(blog, _site(db, cur.client.id))
