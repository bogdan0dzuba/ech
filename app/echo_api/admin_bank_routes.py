"""Админка: сообщения о приходах на счет компании (решение 1599, Issue #1595). Все маршруты только для super_admin.

Токена, кода привязки в открытом виде (кроме ссылки сразу после выдачи), id чата, сумм и полных номеров счетов в
ответах нет.
"""
from typing import Annotated

from fastapi import APIRouter, Depends, Response
from pydantic import BaseModel, ConfigDict, Field, SecretStr, StrictBool
from sqlalchemy.orm import Session

from echo_api import bank_income
from echo_api.admin_routes import (
    Admin,
    TopicIn,
    _error,
    get_notify_transport,
    require_admin,
    require_super,
    require_super_fresh,
)
from echo_api.database import get_db
from echo_api.notify import bot as notify_bot
from echo_api.telegram_publisher import OK

router = APIRouter(prefix="/api/admin/bank-income", dependencies=[Depends(require_admin)])


class TokenIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    token: SecretStr = Field(max_length=4000)


class SettingsIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    show_payer: StrictBool


Keys = Annotated[list[Annotated[str, Field(max_length=16)]], Field(max_length=200)]


class AccountsIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    keys: Keys  # операции каких счетов получать
    show: Keys | None = None  # какие видны в «Финансах»; нет: те же
    notify: Keys | None = None  # о каких писать в Telegram; нет: те же


def get_bank_transport():
    """Подменяется в тестах. None: настоящий банк."""
    return None


@router.get("")
def bank_view(admin: Admin = Depends(require_super), db: Session = Depends(get_db)):
    return bank_income.view(db)


@router.put("/token")
def bank_token(body: TokenIn, response: Response, admin: Admin = Depends(require_super_fresh),
               db: Session = Depends(get_db), transport=Depends(get_bank_transport)):
    try:
        return bank_income.set_token(db, admin.user, body.token.get_secret_value(), transport)
    except bank_income.FeedError as e:
        db.rollback()
        error = _error(response, e.code, 502 if e.code in ("bank_unavailable", "bank_tls", "bank_bad_answer") else 400)
        return {**error, "shape": e.shape} if e.shape else error  # имена полей ответа банка, без значений


@router.patch("")
def bank_settings(body: SettingsIn, response: Response, admin: Admin = Depends(require_super_fresh),
                  db: Session = Depends(get_db)):
    try:
        return bank_income.set_show_payer(db, admin.user, body.show_payer)
    except bank_income.FeedError as e:
        db.rollback()
        return _error(response, e.code, 409)


@router.put("/accounts")
def bank_accounts(body: AccountsIn, response: Response, admin: Admin = Depends(require_super_fresh),
                  db: Session = Depends(get_db)):
    try:
        return bank_income.set_accounts(db, admin.user, body.keys, body.show, body.notify)
    except bank_income.FeedError as e:
        db.rollback()
        return _error(response, e.code, 409)


@router.post("/code")
def bank_code(response: Response, admin: Admin = Depends(require_super_fresh), db: Session = Depends(get_db)):
    """Одноразовый код на 30 минут: ссылка в личный чат с ботом и ссылка для группы."""
    username = notify_bot.bot_username(db)
    if username is None:
        return _error(response, "not_configured", 409)
    try:
        code, expires = bank_income.issue(db, admin.user)
    except bank_income.FeedError as e:
        db.rollback()
        return _error(response, e.code, 409)
    base = "https://t.me/%s?" % username.lstrip("@")
    return {"link": base + "start=" + code, "group_link": base + "startgroup=" + code,
            "expires_at": expires.isoformat()}


@router.put("/topic")
def bank_topic(body: TopicIn, response: Response, admin: Admin = Depends(require_super_fresh),
               db: Session = Depends(get_db), transport=Depends(get_notify_transport)):
    """Тема подключенной группы по ссылке из Telegram; пустая строка: общий чат группы."""
    try:
        return bank_income.choose_topic(db, admin.user, body.link, transport)
    except bank_income.FeedError as e:
        db.rollback()
        return _error(response, e.code, 409)


@router.post("/test")
def bank_test(response: Response, admin: Admin = Depends(require_super_fresh), db: Session = Depends(get_db),
              transport=Depends(get_notify_transport)):
    row, chat = notify_bot.get_row(db), bank_income.target(db)
    if row is None or chat is None:
        return _error(response, "not_configured" if row is None else "not_linked", 409)
    reply = bank_income.send(notify_bot.api_for(row, transport), chat, bank_income.TEXT_TEST)
    if reply.migrate_to_chat_id is not None:  # у группы новый id: второй раз нажимать не заставляем
        bank_income.follow(db, chat, reply)
        chat = bank_income.target(db) or chat
        reply = bank_income.send(notify_bot.api_for(row, transport), chat, bank_income.TEXT_TEST)
    return {"sent": reply.kind == OK}


@router.delete("")
def bank_remove(admin: Admin = Depends(require_super_fresh), db: Session = Depends(get_db)):
    bank_income.remove(db, admin.user)
    return {"configured": False}
