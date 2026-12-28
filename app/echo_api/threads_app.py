"""Приложение Echo AI в Meta для Threads: номер и секрет (docs/THREADS.md).

Их вводит суперадмин в «Настройках», секрет хранится зашифрованным (таблица threads_app, одна строка) и наружу не
выходит. Нет приложения: подключать профили нельзя, уже подключенные публикуют дальше (секрет им не нужен).
"""
import re
from dataclasses import dataclass

from sqlalchemy import select, text
from sqlalchemy.orm import Session

from echo_api import crypto
from echo_api.models import PlatformAuditLog, ThreadsApp, now

KIND, FIELD = "threads_app", "secret"
CALLBACK = "/auth/threads/callback"  # возврат из Threads (threads_routes), этот адрес вписан в приложение
AAD_CLIENT = "platform"  # секрет компании, а не клиента (как у ключей ИИ)
APP_ID = re.compile(r"[0-9]{5,32}")
SECRET = re.compile(r"[A-Za-z0-9]{16,128}")


@dataclass(frozen=True, repr=False)
class App:
    app_id: str
    secret: str


def _row(db: Session) -> ThreadsApp | None:
    return db.get(ThreadsApp, 1, populate_existing=True)


def _lock(db: Session) -> None:
    db.execute(text("SELECT pg_advisory_xact_lock(hashtext(:k))"), {"k": KIND})


def _audit(db: Session, actor, action: str) -> None:
    db.add(PlatformAuditLog(actor_user_id=actor.id, actor_role=actor.platform_role, action=action, detail={}))


def configured(db: Session) -> bool:
    return db.scalar(select(ThreadsApp.id)) is not None


def load(db: Session) -> App | None:
    row = _row(db)
    return App(row.app_id, crypto.decrypt(row.secret_enc, AAD_CLIENT, KIND, FIELD)) if row is not None else None


def view(db: Session) -> dict:
    row = _row(db)
    if row is None:
        return {"configured": False}
    return {"configured": True, "app_id": row.app_id, "updated_at": row.updated_at.isoformat()}


def save(db: Session, actor, app_id: str, secret: str) -> dict | None:
    """None: это не номер и секрет. Годны ли они, видно при первом подключении профиля."""
    app_id, secret = app_id.strip(), secret.strip()
    if not APP_ID.fullmatch(app_id) or not SECRET.fullmatch(secret):
        return None
    _lock(db)
    row = _row(db)
    if row is None:
        row = ThreadsApp(id=1)
        db.add(row)
    row.app_id, row.secret_enc = app_id, crypto.encrypt(secret, AAD_CLIENT, KIND, FIELD)
    row.updated_by, row.updated_at = actor.id, now()
    _audit(db, actor, "threads_app.set")
    db.commit()
    return view(db)


def remove(db: Session, actor) -> None:
    _lock(db)
    row = _row(db)
    if row is not None:
        _audit(db, actor, "threads_app.remove")
        db.delete(row)
        db.commit()


def rewrap_all(db: Session) -> tuple[int, int]:
    """После смены TOKEN_ENC_KEY: перешифровать секрет (secret_enc)."""
    return crypto.rewrap_rows(db, select(ThreadsApp), lambda _row: [("secret_enc", AAD_CLIENT, KIND, FIELD)])
