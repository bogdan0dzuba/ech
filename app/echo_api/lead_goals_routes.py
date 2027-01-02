"""Цели Метрики как заявки в кабинете (Issue #603, B14.7): список целей счетчика и выбор целей-заявок.

Клиент из сессии, токен из connection (только чтение, право metrika:read; Яндекс вызывает только список целей).
Ошибки одной формы {"error": код}.
Токены и тела ответов Яндекса в ответы и журналы не попадают; номера целей в журнал не идут.
"""
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field, StrictInt, StrictStr
from sqlalchemy import select
from sqlalchemy.orm import Session

from echo_api import connections, lead_goals
from echo_api.api_routes import Current, _site, _site_view, owner
from echo_api.database import get_db
from echo_api.gateway import YandexGateway, get_gateway
from echo_api.models import Site, now
from echo_api.webmaster_routes import _alive, _fail, _token
from echo_api.yandex_api import ApiError, YandexApi, get_api

router = APIRouter(prefix="/api/site/lead-goals")


class ChooseBody(BaseModel):
    # счетчик, для которого выбраны цели (его показал список): защита от смены счетчика, пока шел выбор
    counter_id: StrictInt | Annotated[StrictStr, Field(max_length=20)]
    goal_ids: list[StrictInt | StrictStr] = Field(max_length=2 * lead_goals.MAX_CHOSEN)


def _counter_goals(db: Session, cur: Current, gateway: YandexGateway, api: YandexApi, counter: int) -> list[dict]:
    """Цели счетчика у Яндекса по токену клиента. Сбой Яндекса это ошибка ответа (webmaster_routes._fail)."""
    conn, token, used = _token(db, cur, gateway)
    if not connections.allow_discover(db, cur.client.id):  # слот занимает только запрос, дошедший до Яндекса
        raise HTTPException(429, "rate_limited", headers={"Retry-After": str(connections.DISCOVER_INTERVAL)})
    try:
        goals = api.metrika_goals(token, counter)
    except ApiError as e:
        _fail(e, db, conn, used, gateway)
        raise  # недостижимо: _fail всегда поднимает HTTPException
    _alive(db, conn)
    seen, out = set(), []
    for g in goals:
        if g["id"] not in seen:  # повтор номера в ответе не должен удвоить строку
            seen.add(g["id"])
            out.append(g)
    return out


def _site_with_counter(db: Session, cur: Current) -> Site:
    site = _site(db, cur.client.id)
    if site is None or not site.metrika_counter_id:
        raise HTTPException(409, "counter_not_selected")
    return site


@router.post("/list")
def list_goals(
    cur: Current = Depends(owner),
    db: Session = Depends(get_db),
    gateway: YandexGateway = Depends(get_gateway),
    api: YandexApi = Depends(get_api),
):
    """Цели выбранного счетчика и отметка, какие из них считаются заявками. `missing`: выбранные ранее цели, которых
    в счетчике больше нет (заявки по ним не считаются, пока выбор не обновят). `auto`: этот выбор сделал сервер, и он
    сам его пересмотрит при ближайшем сборе. Ответ строится по живому списку Яндекса;
    это не запись, поэтому ограничение частоты то же, что у поиска счетчиков."""
    site = _site_with_counter(db, cur)
    counter, picked = site.metrika_counter_id, lead_goals.chosen(site)
    auto = lead_goals.state(site) == lead_goals.AUTO
    goals = _counter_goals(db, cur, gateway, api, counter)
    db.rollback()
    now_ids = {g["id"] for g in goals}
    return {
        "counter_id": str(counter),
        "goals": [{"id": str(g["id"]), "name": g["name"], "type": g["type"], "chosen": g["id"] in picked}
                  for g in goals],
        "missing": [str(i) for i in picked if i not in now_ids],
        "auto": auto,
        "max": lead_goals.MAX_CHOSEN,
    }


@router.put("")
def choose(body: ChooseBody, cur: Current = Depends(owner), db: Session = Depends(get_db)):
    """Сохранить цели-заявки текущего счетчика. Пустой список это тоже выбор: заявки не считаются («цели не выбраны»), и
    сервер цели сам не берет (Issue #2005). Яндекс здесь не
    вызывается: цели, которых нет в счетчике, сборщик замечает при каждом сборе (заявки: нет данных), а список целей
    с отметкой «такой цели больше нет» показывает POST /list. counter_id не совпал с сохраненным счетчиком (его сменили,
    пока выбирали цели): 409 site_changed. Счетчик не выбран: 409 counter_not_selected. Не больше MAX_CHOSEN целей."""
    ids = lead_goals.normalize(body.goal_ids)
    if ids is None:
        raise HTTPException(422, "bad_goals")
    # строка сайта блокируется до конца транзакции (как в put_site): счетчик не сменится между проверкой и записью
    site = db.scalar(select(Site).where(Site.client_id == cur.client.id).with_for_update()
                     .execution_options(populate_existing=True))
    if site is None or not site.metrika_counter_id:
        db.rollback()
        raise HTTPException(409, "counter_not_selected")
    if str(site.metrika_counter_id) != str(body.counter_id).strip():
        db.rollback()
        raise HTTPException(409, "site_changed")
    lead_goals.save(site, ids)
    site.updated_at = now()
    db.commit()
    return _site_view(site, db)
