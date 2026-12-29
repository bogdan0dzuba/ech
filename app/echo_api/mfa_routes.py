"""Второй фактор админа для самого человека (Issue #64): /api/account/totp/*. Логика в echo_api/mfa.py.

Маршруты вне /api/admin: кто подключил приложение, без кода в админку не попадет, а ввести код нужно именно до
нее. Второй фактор добровольный (решение 93): подключить и отключить его человек может сам. Доступны только
админу и super_admin (клиент получает 403 admin_only), в том числе в режиме поддержки: это
действия над собственным аккаунтом, данные клиента они не трогают.
"""
from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field, StrictStr
from sqlalchemy.orm import Session

from echo_api import account_switch, alerts, crypto, mfa, session_cookie
from echo_api import auth_service as svc
from echo_api.config import Settings, get_settings
from echo_api.database import get_db

router = APIRouter(prefix="/api/account/totp")


class CodeIn(BaseModel):
    code: StrictStr = Field(max_length=32)


class Me:
    def __init__(self, user, session):
        self.user, self.session = user, session


def signed_in(request: Request, response: Response, db: Session = Depends(get_db),
              settings: Settings = Depends(get_settings)) -> Me:
    raw = session_cookie.token(request.scope, settings)
    found = svc.user_for_session(db, raw, settings)
    if found is None:
        raise HTTPException(401, "unauthorized")
    user, sess, touched = found
    account_switch.check_header(request, user)  # вкладка под прежним аккаунтом после смены аккаунта: 409
    if touched or session_cookie.outdated(request.scope, settings):
        session_cookie.put_session(response, raw, settings, svc.seconds_left(sess))
    return Me(user, sess)


def _call(fn, *args):
    try:
        return fn(*args)
    except mfa.MfaError as e:
        headers = {"Retry-After": str(e.extra["retry_after"])} if "retry_after" in e.extra else None
        return JSONResponse({"error": e.code, **e.extra}, status_code=e.status, headers=headers)
    except crypto.CryptoError:
        # ключ шифрования не задан или не читается: проблема сервера, код человека тут ни при чем
        return JSONResponse({"error": "totp_unavailable"}, status_code=503)


@router.get("")
def state(me: Me = Depends(signed_in), db: Session = Depends(get_db)):
    return _call(mfa.view, db, me.user, me.session)


@router.post("/setup")
def setup(me: Me = Depends(signed_in), db: Session = Depends(get_db)):
    """Новый секрет (QR и строка для ручного ввода). Показывается один раз, ответ не кэшируется (guard в main)."""
    return _call(mfa.begin_setup, db, me.user, me.session)


def _alerter(tasks: BackgroundTasks):
    """Оповещение владельцу уходит после ответа: сбой Telegram не задерживает и не ломает ввод кода."""
    return lambda text: tasks.add_task(alerts.send, text)


@router.post("/confirm")
def confirm(body: CodeIn, tasks: BackgroundTasks, me: Me = Depends(signed_in), db: Session = Depends(get_db)):
    """Код из нового приложения. Ответ: коды восстановления (один раз)."""
    return _call(mfa.confirm_setup, db, me.user, me.session, body.code, _alerter(tasks))


@router.post("/verify")
def verify(body: CodeIn, tasks: BackgroundTasks, me: Me = Depends(signed_in), db: Session = Depends(get_db)):
    """Код из приложения или код восстановления: открывает админку в этой сессии и окно опасных действий."""
    return _call(mfa.verify, db, me.user, me.session, body.code, _alerter(tasks))


@router.post("/disable")
def disable(body: CodeIn, tasks: BackgroundTasks, me: Me = Depends(signed_in), db: Session = Depends(get_db)):
    """Отключить свое приложение: только верным кодом из приложения или кодом восстановления в этом запросе."""
    return _call(mfa.disable, db, me.user, me.session, body.code, _alerter(tasks))


@router.post("/recovery")
def recovery(me: Me = Depends(signed_in), db: Session = Depends(get_db)):
    """Новый набор кодов восстановления (прежние сгорают), только со свежим кодом."""
    return _call(mfa.regenerate_recovery, db, me.user, me.session)
