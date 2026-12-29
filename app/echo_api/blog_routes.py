"""Блог клиента на поддомене в кабинете (Issue #323, решение 90): адрес, запись DNS, подтверждение владения.

Смотрит любой участник клиента (и админ в режиме «поддержка», только чтение), меняет только владелец. Ошибки одной
формы {"error": код} (main.py). Проверка DNS идет к открытым резолверам, сайт клиента и Яндекс не вызываются.
"""
import threading
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field, StrictBool, StrictInt, StrictStr
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from echo_api import blog as blog_mod
from echo_api import blog_sweep, repo_access
from echo_api.api_routes import Current, _site, current, owner
from echo_api.database import get_db
from echo_api.publishing.live import place_conflict

router = APIRouter(prefix="/api/blog")
_slots = threading.BoundedSemaphore(4)  # одновременных проверок DNS на процесс: каждая ждет ответа резолверов


class BlogBody(BaseModel):
    host: StrictStr = Field(max_length=300)
    description: StrictStr = Field(default="", max_length=400)
    metrika_id: StrictInt | StrictStr | None = None
    indexable: StrictBool = True
    place: Literal["subdomain"] | None = None  # кнопка «Подключить блог»: она же ответ «на поддомене» (№1206)
    allow_counter: StrictBool = False  # у кнопки сказано про счетчик на блоге: согласие (`site_setup.allow_blog`)
    version: StrictStr | None = Field(default=None, max_length=32)  # GET version: что показывал экран (решение 1429)


def _fail(e: blog_mod.BlogError):
    status = 409 if e.code in ("host_taken", "no_site", "blog_changed", "blog_has_pages") else 422
    raise HTTPException(status, e.code) from None


@router.get("")
def get_blog(cur: Current = Depends(current), db: Session = Depends(get_db)):
    return blog_mod.card(db, blog_mod.get(db, cur.client.id), _site(db, cur.client.id))


def _refuse_on_path(site) -> None:
    """Клиент ответил «В разделе моего сайта» (решение 768): блог на поддомене при таком ответе не подключаем, иначе
    статьи ушли бы в блог, а клиент ставил бы их и в раздел. Сначала поменять ответ (старая вкладка, прямой вызов)."""
    if site is not None and place_conflict(site.blog_place, "blog"):
        raise HTTPException(409, "place_path")


@router.put("")
def put_blog(body: BlogBody, cur: Current = Depends(owner), db: Session = Depends(get_db)):
    site = _site(db, cur.client.id)
    if site is not None and body.place:
        repo_access.hold_place(db, cur.client.id, cur.user.id)
        db.refresh(site, with_for_update=True)  # порядок блокировок как у PUT /api/site/blog-place: сайт, затем блог
    if site is not None and body.place and site.blog_place != "none":
        # ответ и блог сохраняются вместе: отказ (имя занято, чужой домен) прежний ответ не меняет
        if repo_access.state(db, cur.client.id) != "none":
            raise HTTPException(409, "repo_active")  # то же правило, что у PUT /api/site/blog-place
        site.blog_place, site.blog_url, site.updated_at = body.place, None, blog_mod.now()
    _refuse_on_path(site)
    try:
        blog = blog_mod.save(db, cur.client, site, cur.user.id, host=body.host, description=body.description,
                             metrika_id=body.metrika_id, indexable=body.indexable, expected=body.version,
                             allow_counter=body.allow_counter)
        db.commit()
    except blog_mod.BlogError as e:
        db.rollback()
        _fail(e)
    except IntegrityError:  # два запроса одного клиента сразу
        db.rollback()
        raise HTTPException(409, "conflict") from None
    return blog_mod.card(db, blog, site)


@router.delete("")
def delete_blog(version: str | None = Query(default=None, max_length=32), verified: bool | None = None,
                cur: Current = Depends(owner), db: Session = Depends(get_db)):
    """Выключить блог: подтверждение снимается, имя освобождается, выгрузка скажет «снять» (docs/CLIENT-BLOG.md).
    version, verified: о каком блоге спросили человека; действует уже другой: 409 blog_changed, ничего не снято."""
    try:
        blog = blog_mod.disable(db, cur.client, cur.user.id, expected=version, verified=verified)
        db.commit()
    except blog_mod.BlogError as e:
        db.rollback()
        _fail(e)
    return blog_mod.card(db, blog, _site(db, cur.client.id))


@router.post("/check")
def check_blog(
    pressed: bool = False,
    cur: Current = Depends(owner),
    db: Session = Depends(get_db),
    resolver=Depends(blog_mod.get_resolver),
):
    """Проверить запись DNS и подтвердить владение. Не чаще раза в 10 секунд на клиента (429, Retry-After).
    pressed: проверить попросил человек кнопкой (не автопроверка экрана): пока домен не подтвержден, служба начинает
    свои проверки заново, даже если первые 48 часов прошли."""
    blog = blog_mod.get(db, cur.client.id)
    if blog is None or not blog.enabled:
        raise HTTPException(409, "no_blog")
    _refuse_on_path(_site(db, cur.client.id))
    if not _slots.acquire(blocking=False):
        return JSONResponse({"error": "busy"}, status_code=503, headers={"Retry-After": "10"})
    try:
        started = blog_mod.allow_check(db, blog)
        if started is None:
            return JSONResponse({"error": "rate_limited"}, status_code=429,
                                headers={"Retry-After": str(blog_mod.CHECK_INTERVAL)})
        try:
            blog_mod.run_check(db, blog, resolver, cur.user.id, started)
            db.commit()
        except blog_mod.BlogError as e:
            db.rollback()
            _fail(e)
        except IntegrityError:  # то же имя подтвердил другой клиент между проверкой и записью
            db.rollback()
            raise HTTPException(409, "host_taken") from None
    finally:
        _slots.release()
    if pressed and blog.verified_at is None:
        blog_sweep.asked(db, cur.client.id, cur.user.id)
    return blog_mod.card(db, blog, _site(db, cur.client.id))
