"""Отзыв внешних доступов клиента по одобренной заявке на удаление (Issue #627, docs/DATA-DELETION.md, раздел 3,
группа Г, и раздел 5.1, шаг 1; решение 139).

Включается только флагом исполнения (client_delete.execution_enabled): без него одобрение остается отметкой, как в
решении 79. Отзыв необратим: у нас токены стираются всегда, у внешнего сервиса отзыв пробуется один раз.

| Доступ | Что делаем | Итог (код в deletion_request.revoke_state) |
|---|---|---|
| Google | отзыв токена у Google, стирание у нас | revoked, not_confirmed (стерто у нас, Google не подтвердил), none |
| Яндекс | стирание у нас; метода отзыва у Яндекса в коде нет (#137) | erased_client_must_revoke, none |
| WordPress | удаление пароля приложения на сайте по uuid, стирание у нас | revoked, not_confirmed, none |
| Репозиторий сайта | отзыв токена в GitHub, стирание у нас | revoked, not_confirmed, none |
| Telegram | бот выходит из групп и каналов, чаты отвязываются, сводки отменяются | {left, failed, private}, none |

Итог хранится без значений: ни токенов, ни адресов сайтов, ни id чатов. Повторный вызов (исполнение, раздел 5.2,
шаг 1, если флаг включили уже после одобрения) не затирает прежний итог словом none: стертый токен второй раз не
отзовешь, и акт должен показать первый итог.
"""
import logging
from datetime import datetime

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from echo_api import connections, crypto, repo_access
from echo_api import wp_credentials as wpc
from echo_api.models import AuditLog, DeletionRequest, NotifyChat, now
from echo_api.notify import bot as notify_bot
from echo_api.notify import link as notify_link
from echo_api.telegram_publisher import OK

log = logging.getLogger(__name__)

NONE = "none"
KINDS = ("google", "yandex", "wordpress", "repo", "telegram")


class Gateways:
    """Внешние вызовы одним объектом: в тестах подменяются. По умолчанию настоящие клиенты сервисов."""

    def __init__(self, google=None, wordpress=None, repo=None, telegram=None):
        self._google, self._wordpress, self._repo, self._telegram = google, wordpress, repo, telegram

    def google(self):
        if self._google is None:
            from echo_api.google_oauth import get_google_gateway
            self._google = get_google_gateway()
        return self._google

    def wordpress(self):
        if self._wordpress is None:
            self._wordpress = wpc.get_checker()
        return self._wordpress

    def repo(self):
        if self._repo is None:
            self._repo = repo_access.get_checker()
        return self._repo

    def telegram(self, db: Session):
        """TelegramApi бота уведомлений или None, если бот не настроен."""
        if self._telegram is not None:
            return self._telegram
        row = notify_bot.get_row(db)
        return notify_bot.api_for(row) if row is not None else None


def _google(db: Session, client_id, gw: Gateways) -> str:
    conn = connections.get(db, client_id, provider=connections.GOOGLE)
    secret = None
    if conn is not None and conn.status != "revoked":
        blob, field = conn.refresh_token_enc, "refresh"
        if blob is None:
            blob, field = conn.access_token_enc, "access"
        if blob is not None:
            try:
                secret = crypto.decrypt(blob, conn.client_id, connections.GOOGLE, field)
            except crypto.KeyUnavailable:
                db.rollback()
                raise  # без ключа не стираем: иначе отозвать доступ у Google потом будет нечем
            except crypto.CryptoError:
                secret = None
    db.rollback()
    erased = connections.revoke(db, client_id, provider=connections.GOOGLE)  # commit внутри
    if not erased:
        return NONE
    try:
        return "revoked" if secret and gw.google().revoke(secret) else "not_confirmed"
    except Exception:  # noqa: BLE001 - у нас уже стерто; клиент проверит доступы в аккаунте Google
        return "not_confirmed"


def _yandex(db: Session, client_id) -> str:
    return "erased_client_must_revoke" if connections.revoke(db, client_id, provider=connections.PROVIDER) else NONE


def _wordpress(db: Session, client_id, gw: Gateways) -> str:
    erased = wpc.revoke(db, client_id, None, reason="client")  # commit внутри; KeyUnavailable наружу
    if erased is None:
        return NONE
    creds, uuid = erased
    if creds is None:
        return "not_confirmed"
    try:
        return "revoked" if gw.wordpress().revoke(creds, uuid) else "not_confirmed"
    except Exception:  # noqa: BLE001 - у нас стерто; на сайте пароль удаляет клиент
        return "not_confirmed"


def _repo(db: Session, client_id, gw: Gateways) -> str:
    row = repo_access.get(db, client_id)
    if row is None or row.status == "revoked":
        db.rollback()
        return NONE
    token = repo_access.revoke(db, client_id, None, reason="client")  # commit внутри; KeyUnavailable наружу
    if not token:
        return "not_confirmed"
    try:
        return "revoked" if gw.repo().revoke(token) else "not_confirmed"
    except Exception:  # noqa: BLE001 - у нас стерто; токен в GitHub удаляет клиент
        return "not_confirmed"


def _telegram(db: Session, client_id, gw: Gateways):
    chats = db.scalars(select(NotifyChat).where(NotifyChat.client_id == client_id,
                                                NotifyChat.status != "unlinked").with_for_update()).all()
    if not chats:
        db.rollback()
        return NONE
    targets = [(c.tg_chat_id, c.chat_type) for c in chats]
    ids = [c.id for c in chats]
    db.execute(update(NotifyChat).where(NotifyChat.id.in_(ids)).values(status="unlinked", status_reason="unlinked"))
    notify_link.cancel_pending(db, ids, "unlinked")
    db.add(AuditLog(client_id=client_id, actor_user_id=None, actor_role="system", action="notify.unlink",
                    object_id="deletion", detail={"chats": len(ids)}))
    db.commit()
    result = {"left": 0, "failed": 0, "private": 0}
    api = None
    if any(kind != "private" for _, kind in targets):
        try:
            api = gw.telegram(db)
        except crypto.CryptoError:
            api = None
        db.rollback()
    for chat_id, kind in targets:
        if kind == "private":
            result["private"] += 1  # из личного чата бот не выходит; сводок больше нет: чат отвязан
            continue
        try:
            ok = api is not None and api.call("leaveChat", {"chat_id": chat_id}).kind == OK
        except Exception:  # noqa: BLE001 - чат отвязан у нас; бота из группы удаляет клиент
            ok = False
        result["left" if ok else "failed"] += 1
    return result


def _merge(old: dict | None, new: dict) -> dict:
    """Новый итог, но none не затирает прежний итог отзыва того же доступа."""
    merged = dict(old or {})
    for key, value in new.items():
        if value != NONE or key not in merged:
            merged[key] = value
    return merged


def revoke_all(db: Session, request_id, gw: Gateways | None = None, at: datetime | None = None) -> dict:
    """Отозвать все внешние доступы клиента заявки и записать итог в заявку. Заявка должна быть approved.
    Каждый доступ стирается своей транзакцией до внешнего вызова (внешний сервис не держит блокировки базы).
    KeyUnavailable (нет ключа шифрования) поднимается наружу до любого стирания этого доступа."""
    gw = gw or Gateways()
    req = db.get(DeletionRequest, request_id)
    if req is None or req.status != "approved" or req.client_id is None:
        db.rollback()
        raise ValueError("revoke: заявка не одобрена или клиента нет")
    client_id = req.client_id
    db.rollback()
    state = {"google": _google(db, client_id, gw), "yandex": _yandex(db, client_id),
             "wordpress": _wordpress(db, client_id, gw), "repo": _repo(db, client_id, gw),
             "telegram": _telegram(db, client_id, gw)}
    req = db.scalar(select(DeletionRequest).where(DeletionRequest.id == request_id).with_for_update())
    req.revoke_state = _merge(req.revoke_state, state)
    req.revoked_at = req.revoked_at or at or now()
    db.add(AuditLog(client_id=client_id, actor_user_id=None, actor_role="system", action="deletion.revoke",
                    object_id=str(request_id), detail={k: (v if isinstance(v, str) else "chats")
                                                       for k, v in state.items()}))
    db.commit()
    log.info("deletion revoke %s: %s", request_id, {k: v for k, v in state.items()})
    return dict(req.revoke_state)


def needs_retry(state: dict | None) -> bool:
    """Нужен ли отзыв перед исполнением: только если его еще не было (флаг исполнения включили после одобрения).
    Повтор неудач бессмысленен: токены у нас уже стерты, чаты отвязаны; неудачи видны в акте и на экране заявки."""
    return not state
