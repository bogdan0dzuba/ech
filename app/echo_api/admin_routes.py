"""Админка (/api/admin/*): решение 48, docs/ADMIN.md раздел 2 «Проверка на сервере».

Каждый маршрут роутера проходит require_admin (роль читается из базы на каждый запрос). main.py при запуске
проверяет, что ни один маршрут /api/admin/* не обходит эту зависимость; тест матрицы маршрутов перебирает их все.
Роль админа не дает доступа к данным клиентов: здесь только данные компании.
"""
import uuid
from datetime import timedelta

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field, SecretStr, StrictBool, StrictStr
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from echo_api import ai_keys, crypto
from echo_api import auth_service as svc
from echo_api.auth_routes import SESSION_COOKIE, put_cookie
from echo_api.config import Settings, get_settings
from echo_api.database import get_db
from echo_api.models import AppUser, PlatformSecret, now

ADMIN_ROLES = ("admin", "super_admin")
FRESH_LOGIN = timedelta(minutes=10)  # изменения ключей только в первые 10 минут после входа (ADMIN.md, правило 5)


class Admin:
    def __init__(self, user, session):
        self.user, self.session = user, session


def require_admin(
    request: Request,
    response: Response,
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> Admin:
    raw = request.cookies.get(SESSION_COOKIE)
    found = svc.user_for_session(db, raw, settings)
    if found is None:
        raise HTTPException(401, "unauthorized")
    user, sess, touched = found
    if user.platform_role not in ADMIN_ROLES:
        raise HTTPException(403, "admin_only")
    if touched:
        put_cookie(response, SESSION_COOKIE, raw, settings, "/", svc.seconds_left(sess))
    return Admin(user, sess)


def fresh_until(sess):
    until = svc._aware(sess.created_at) + FRESH_LOGIN
    return until if until > now() else None


def require_fresh(admin: Admin = Depends(require_admin)) -> Admin:
    """Повторный вход вместо пароля (вход через Яндекс ID, решение 29): менять ключи можно только со свежей сессией."""
    if fresh_until(admin.session) is None:
        raise HTTPException(403, "reauth_required")
    return admin


router = APIRouter(prefix="/api/admin", dependencies=[Depends(require_admin)])


def api_routes(app):
    """(путь, методы, dependant) всех маршрутов приложения. FastAPI 0.16x хранит подключенные роутеры обертками
    (effective_route_contexts), старые версии плоским списком APIRoute: поддержаны оба вида."""
    for route in app.routes:
        contexts = getattr(route, "effective_route_contexts", None)
        for item in (contexts() if contexts else [route]):
            if getattr(item, "dependant", None) is not None:
                yield item.path, set(item.methods or ()), item.dependant


def guarded(app) -> list[str]:
    """Маршруты /api/admin/*, которые не проходят require_admin. Пустой список = все защищены."""
    def deps(dependant):
        for d in dependant.dependencies:
            yield d.call
            yield from deps(d)

    return [path for path, _, dependant in api_routes(app)
            if path.startswith("/api/admin") and require_admin not in set(deps(dependant))]


class KeyIn(BaseModel):
    name: StrictStr = Field("Шлюз ИИ", max_length=200)
    base_url: StrictStr = Field(max_length=400)
    model: StrictStr = Field("", max_length=300)
    key: SecretStr = Field(max_length=600)  # SecretStr: значение не попадает в repr и сообщения проверки
    is_primary: StrictBool = False


class KeyPatch(BaseModel):
    name: StrictStr | None = Field(None, max_length=200)
    base_url: StrictStr | None = Field(None, max_length=400)
    model: StrictStr | None = Field(None, max_length=300)
    key: SecretStr | None = Field(None, max_length=600)
    is_primary: StrictBool | None = None


def _names(db: Session, rows) -> dict:
    ids = {r.updated_by for r in rows if r.updated_by}
    if not ids:
        return {}
    return dict(db.execute(select(AppUser.id, AppUser.display_name).where(AppUser.id.in_(ids))).all())


def _row(db: Session, key_id: str, lock=False) -> PlatformSecret:
    try:
        rid = uuid.UUID(key_id)
    except ValueError:
        raise HTTPException(404, "not_found") from None
    query = select(PlatformSecret).where(PlatformSecret.id == rid, PlatformSecret.kind == ai_keys.KIND)
    row = db.scalar(query.with_for_update() if lock else query)
    if row is None:
        raise HTTPException(404, "not_found")
    return row


def _error(code: str, status: int = 400):
    return JSONResponse({"error": code}, status_code=status)


def _commit(db: Session):
    """Конфликт имени или основного ключа (два админа одновременно): 409, а не 500."""
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        return _error("name_taken", 409)
    return None


@router.get("/ai-keys")
def list_keys(admin: Admin = Depends(require_admin), db: Session = Depends(get_db)):
    rows = ai_keys.listing(db)
    until = fresh_until(admin.session)
    names = _names(db, rows)
    return {"items": [ai_keys.view(r, names) for r in rows], "fresh_until": until.isoformat() if until else None}


@router.post("/ai-keys", status_code=201)
def create_key(body: KeyIn, admin: Admin = Depends(require_fresh), db: Session = Depends(get_db)):
    try:
        row = ai_keys.create(db, admin.user, body.name, body.base_url, body.model, body.key.get_secret_value(),
                             body.is_primary)
    except ai_keys.InputError as e:
        db.rollback()
        return _error(e.code)
    except IntegrityError:
        db.rollback()
        return _error("name_taken", 409)
    failed = _commit(db)
    if failed:
        return failed
    return JSONResponse(ai_keys.view(row, _names(db, [row])), status_code=201)


@router.patch("/ai-keys/{key_id}")
def change_key(key_id: str, body: KeyPatch, admin: Admin = Depends(require_fresh), db: Session = Depends(get_db)):
    row = _row(db, key_id, lock=True)
    try:
        ai_keys.change(db, admin.user, row, name=body.name, base_url=body.base_url, model=body.model,
                       key=None if body.key is None else body.key.get_secret_value(), is_primary=body.is_primary)
        db.flush()
    except ai_keys.InputError as e:
        db.rollback()
        return _error(e.code)
    except IntegrityError:
        db.rollback()
        return _error("name_taken", 409)
    failed = _commit(db)
    if failed:
        return failed
    return ai_keys.view(row, _names(db, [row]))


@router.delete("/ai-keys/{key_id}", status_code=204)
def delete_key(key_id: str, admin: Admin = Depends(require_fresh), db: Session = Depends(get_db)):
    row = _row(db, key_id, lock=True)
    ai_keys.remove(db, admin.user, row)
    db.commit()
    return Response(status_code=204)


def get_fetcher():
    """Подменяется в тестах: настоящая проверка ходит в сеть."""
    return None


@router.post("/ai-keys/{key_id}/check")
def run_check(key_id: str, admin: Admin = Depends(require_admin), db: Session = Depends(get_db),
              fetcher=Depends(get_fetcher)):
    """Проверить ключ запросом GET {base_url}/models. Не чаще раза в 10 секунд на ключ."""
    row = _row(db, key_id)
    if not ai_keys.claim_check(db, row):
        return JSONResponse({"error": "rate_limited"}, status_code=429, headers={"Retry-After": "10"})
    db.refresh(row)
    used_blob, used_url = row.key_enc, row.base_url
    try:
        key = ai_keys.open_key(row)
    except crypto.KeyUnavailable:
        raise
    except crypto.CryptoError:
        result = ai_keys.CheckResult("failed", "key_unreadable", [], None)
    else:
        result = ai_keys.fetch_models(used_url, key, fetcher)
        del key
    ai_keys.store_check(db, row, used_blob, used_url, result)
    ai_keys.audit(db, admin.user, "ai_key.check", row, status=result.status, error=result.error)
    db.commit()
    db.refresh(row)
    return {"item": ai_keys.view(row, _names(db, [row])), "models": result.models[: ai_keys.MODELS_SHOWN]}
