"""Доступ к репозиторию сайта в кабинете (канал «репозиторий сайта», решение 131, docs/SITE-REPO.md, разделы 2 и 9):
/api/repo-access.

Клиент берется из сессии (api_routes.current), менять доступ может только владелец клиента; режим «поддержка» только
читает. Токен приходит в теле запроса, проверяется чтением на api.github.com и сохраняется зашифрованным; в ответы,
журналы и сообщения об ошибках он не попадает (ответы GitHub в причины не копируются). Ответы не кэшируются.
Формат статьи (каталог, адрес, поля) подтверждает админ Echo AI: клиент видит итог.
"""
from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictStr
from sqlalchemy import select
from sqlalchemy.orm import Session

from echo_api import repo_access as ra
from echo_api import service_hold
from echo_api.api_routes import Current, current, owner
from echo_api.database import get_db
from echo_api.models import Site
from echo_api.publishing.live import place_conflict

router = APIRouter(prefix="/api/repo-access")
NO_STORE = {"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"}


def _reply(body, status: int = 200, extra: dict | None = None) -> JSONResponse:
    return JSONResponse(body, status_code=status, headers={**NO_STORE, **(extra or {})})


def _error(code: str, status: int = 422) -> JSONResponse:
    extra = {"Retry-After": str(ra.CHECK_INTERVAL)} if code in ("rate_limited", "busy") else None
    return _reply({"error": code}, status, extra)


def _view(db: Session, client_id) -> dict:
    return ra.view(ra.get(db, client_id), ra.state(db, client_id), ra.consent_version(db, client_id))


class AccessBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    repo: StrictStr = Field(max_length=300)
    # repr=False: тело запроса с токеном не печатается в отладочных выводах pydantic
    token: StrictStr = Field(max_length=300, repr=False)
    consent: StrictBool
    consent_version: StrictStr = Field(max_length=32)


@router.get("")
def get_access(cur: Current = Depends(current), db: Session = Depends(get_db)):
    return _reply(_view(db, cur.client.id))


@router.put("")
def put_access(body: AccessBody, cur: Current = Depends(owner), db: Session = Depends(get_db),
               checker: ra.Checker = Depends(ra.get_checker)):
    """Проверить доступ чтением и сохранить. Непроверенный доступ не сохраняется, прежний остается как был."""
    if service_hold.is_held(db, cur.client.id, service_hold.FULL):  # заявка на удаление, закрытый клиент (#627)
        db.rollback()
        return _error("service_hold", 409)
    place = db.scalar(select(Site.blog_place).where(Site.client_id == cur.client.id))
    if place_conflict(place, "repo"):  # ответ «На поддомене» или «Блога пока нет» (решение 768): сначала поменять ответ
        db.rollback()
        return _error("place_blog", 409)
    try:
        ra.connect(db, checker, cur.client.id, cur.user.id, body.repo, body.token, consent=body.consent,
                   consent_version=body.consent_version)
    except ra.ConnectError as e:
        return _error(e.code, e.status)
    return _reply(_view(db, cur.client.id))


@router.post("/check")
def check_access(cur: Current = Depends(owner), db: Session = Depends(get_db),
                 checker: ra.Checker = Depends(ra.get_checker)):
    """Проверить сохраненный доступ заново. Временный сбой GitHub: статус не меняется, в ответе поле problem."""
    try:
        _, transient = ra.recheck(db, checker, cur.client.id, cur.user.id)
    except ra.ConnectError as e:
        return _error(e.code, e.status)
    body = _view(db, cur.client.id)
    if transient is not None:
        body["problem"] = transient
    return _reply(body)


class ConsentBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    consent: StrictBool
    consent_version: StrictStr = Field(max_length=32)


@router.post("/consent")
def post_consent(body: ConsentBody, cur: Current = Depends(owner), db: Session = Depends(get_db)):
    """Подтвердить новый текст согласия для сохраненного доступа без нового ключа (текст обновился после сохранения)."""
    if not body.consent:
        return _error("consent_required")
    try:
        ra.reconfirm_consent(db, cur.client.id, cur.user.id, body.consent_version)
    except ra.ConnectError as e:
        return _error(e.code, e.status)
    return _reply(_view(db, cur.client.id))


class AutoMergeBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    enabled: StrictBool
    consent_version: StrictStr | None = Field(default=None, max_length=32)


@router.put("/auto-merge")
def put_auto_merge(body: AutoMergeBody, cur: Current = Depends(owner), db: Session = Depends(get_db)):
    """Согласие «сливать статьи автоматически» (Issue #755): включение с версией текста из кабинета, выключение
    одним запросом. Под остановкой обслуживания включить нельзя, выключить можно всегда."""
    if body.enabled and service_hold.is_held(db, cur.client.id, service_hold.FULL):
        db.rollback()
        return _error("service_hold", 409)
    try:
        ra.set_auto_merge(db, cur.client.id, cur.user.id, body.enabled, body.consent_version)
    except ra.ConnectError as e:
        return _error(e.code, e.status)
    return _reply(_view(db, cur.client.id))


@router.delete("")
def delete_access(cur: Current = Depends(owner), db: Session = Depends(get_db),
                  checker: ra.Checker = Depends(ra.get_checker)):
    """Отключить: стереть токен у нас (всегда), затем попытаться отозвать его в GitHub. Отзыв не ограничивается
    частотой проверок: отключение не должно ждать."""
    result = ra.disconnect(db, checker, cur.client.id, cur.user.id)
    if not result["disconnected"]:
        return _error("not_connected", 409)
    extra = {k: result[k] for k in ("method", "app_page") if k in result}  # приложение: удаляет клиент в GitHub
    return _reply({"remote_revoked": result["remote_revoked"], **extra})
