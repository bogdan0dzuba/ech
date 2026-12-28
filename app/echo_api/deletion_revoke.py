"""Отзыв внешних доступов клиента по одобренной заявке на удаление (Issue #627, docs/DATA-DELETION.md, раздел 3,
группа Г, и раздел 5.1, шаг 1; решение 139).

Включается только флагом исполнения (client_delete.execution_enabled): без него одобрение остается отметкой, как в
решении 79. Отзыв необратим: у нас токены стираются всегда, у внешнего сервиса отзыв пробуется один раз.

| Доступ | Что делаем | Итог (код в deletion_request.revoke_state) |
|---|---|---|
| Google | отзыв токена у Google, стирание у нас | revoked, not_confirmed (у нас стерто), shared, none |
| Google по ссылке | стирание у нас, разрешение в аккаунте Google убирает клиент | erased_client_must_revoke, none |
| Яндекс | стирание у нас; метода отзыва у Яндекса в коде нет (#137) | erased_client_must_revoke, none |
| WordPress | удаление пароля приложения на сайте по uuid, стирание у нас | revoked, not_confirmed, none |
| Репозиторий сайта | отзыв токена в GitHub, стирание у нас | revoked, not_confirmed, none |
| Репозиторий сайта, приложение | стирание у нас, установку удаляет клиент | erased_client_must_revoke, none |
| Канал клиента | стирание у нас, общий бот выходит из канала | revoked, not_confirmed (бот остался), shared, none |
| Сообщество ВКонтакте | стирание у нас; ключ в сообществе удаляет клиент | erased_client_must_revoke, none |
| Telegram | бот выходит из групп и каналов, чаты и сводки отменяются | {left, failed, private, shared}, none |

shared: у нас стерто, а у сервиса доступ оставлен, потому что он нужен и другому клиенту: бот в канале или группе,
разрешение аккаунта Google (_google_shared).

Итог хранится без значений: ни токенов, ни адресов сайтов, ни id чатов; пишется по виду сразу после его шага.
Повторный вызов (команда revoke до сухого прогона) не затирает прежний итог словом none: стертый токен второй раз
не отзовешь, и акт должен показать первый итог; итоги Telegram складываются. Доступ, подключенный после отзыва,
находит live_access, и исполнение без нового отзыва отказывает.
"""
import logging
from datetime import datetime

from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from echo_api import connections, crypto, repo_access, tg_channel, threads_access, vk_access
from echo_api import wp_credentials as wpc
from echo_api.models import (
    AuditLog,
    Connection,
    DeletionRequest,
    NotifyChat,
    RepoAccess,
    Site,
    TgChannel,
    ThreadsChannelAccess,
    VkChannelAccess,
    WpCredential,
    now,
)
from echo_api.notify import bot as notify_bot
from echo_api.notify import link as notify_link
from echo_api.telegram_publisher import OK, REJECTED
from echo_api.yandex_api import host_of

log = logging.getLogger(__name__)

NONE = "none"
KINDS = ("google", "yandex", "wordpress", "repo", "telegram", "tg_channel", "vk", "threads")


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


def _google_shared(db: Session, client_id) -> bool:
    """Нужно ли разрешение Google другому клиенту. Отзыв любого токена снимает у аккаунта Google все разрешение нашему
    приложению, и сайты других клиентов на том же аккаунте отключились бы. Чей аккаунт, мы не знаем (личность в Google
    не запрашиваем), поэтому судим по признакам: Google там подключал тот же человек или сайт тот же (дубль проекта).
    Лишнее совпадение не страшно: у нас доступ стирается в любом случае."""
    mine = select(Connection.created_by).where(Connection.client_id == client_id,
                                               Connection.provider == connections.GOOGLE).scalar_subquery()
    host = host_of(db.scalar(select(Site.url).where(Site.client_id == client_id)))
    others = db.execute(select(Connection.created_by == mine, Site.url)
                        .outerjoin(Site, Site.client_id == Connection.client_id)
                        .where(Connection.client_id != client_id, Connection.provider == connections.GOOGLE,
                               Connection.status != "revoked")).all()
    return any(same_person or (host and host_of(url) == host) for same_person, url in others)


def _google(db: Session, client_id, gw: Gateways) -> str:
    conn = connections.get(db, client_id, provider=connections.GOOGLE)
    secret, by_link = None, conn is not None and conn.status != "revoked" and bool(conn.delegated_domain)
    # доступ по ссылке: у Google одно разрешение на аккаунт, а на нем могут быть подключены сайты других клиентов
    if conn is not None and conn.status != "revoked" and not by_link:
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
    shared = _google_shared(db, client_id)
    db.rollback()
    erased = connections.revoke(db, client_id, provider=connections.GOOGLE)  # commit внутри
    if not erased:
        return NONE
    if by_link:
        return "erased_client_must_revoke"
    if shared:
        return "shared"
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
        return "revoked" if gw.wordpress().revoke(client_id, creds, uuid) else "not_confirmed"
    except Exception:  # noqa: BLE001 - у нас стерто; на сайте пароль удаляет клиент
        return "not_confirmed"


def _repo(db: Session, client_id, gw: Gateways) -> str:
    row = repo_access.get(db, client_id)
    if row is None or row.status == "revoked":
        db.rollback()
        return NONE
    # commit внутри; KeyUnavailable наружу
    had, token, method = repo_access._revoke(db, client_id, None, "client")  # noqa: SLF001 - нужен способ доступа
    if had and method == repo_access.METHOD_APP:
        # у приложения отзывать нечего: ключи установки живут час и у нас не хранятся, установку удаляет клиент
        # (как канал клиента; приемка PR 819, Issue #824, п. 4)
        return "erased_client_must_revoke"
    if not had:
        return NONE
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
        if tg_channel.used_by_others(db, client_id, chat_id):
            result["shared"] = result.get("shared", 0) + 1  # бот остается: чатом пользуется другой клиент
            continue
        db.rollback()
        try:
            ok = api is not None and api.call("leaveChat", {"chat_id": chat_id}).kind == OK
        except Exception:  # noqa: BLE001 - чат отвязан у нас; бота из группы удаляет клиент
            ok = False
        result["left" if ok else "failed"] += 1
    return result


def _tg_channel(db: Session, client_id, gw: Gateways) -> str:
    """Канал клиента для анонсов: стираем у нас, и общий бот выходит из канала (токена клиента здесь нет). Найденный, но
    не подтвержденный канал тоже: бота туда добавили ради этого клиента. `shared`: у нас стерто, бот остался, потому что
    каналом пользуется другой клиент."""
    chats = tg_channel.chats(db, client_id)
    tg_channel.revoke(db, client_id, None, reason="client")  # commit внутри
    results = {_leave(db, client_id, gw, chat_id) for chat_id in chats}
    return next((r for r in ("not_confirmed", "shared", "revoked") if r in results), NONE)


def _leave(db: Session, client_id, gw: Gateways, chat_id: str) -> str:
    if tg_channel.used_by_others(db, client_id, chat_id):
        db.rollback()
        return "shared"
    try:
        api = gw.telegram(db)
        db.rollback()
        reply = api.call("leaveChat", {"chat_id": chat_id}) if api is not None else None
    except Exception:  # noqa: BLE001 - у нас стерто; бота из канала убирает клиент
        db.rollback()
        return "not_confirmed"
    # 403: бота в канале уже нет (клиент убрал сам или он вышел шагом раньше как бот сводок)
    left = reply is not None and (reply.kind == OK or (reply.kind == REJECTED and reply.code == 403))
    return "revoked" if left else "not_confirmed"


def _vk(db: Session, client_id) -> str:
    """Ключ сообщества стираем у нас. Метода отзыва ключа у ВКонтакте нет: его удаляет клиент в своем сообществе."""
    return "erased_client_must_revoke" if vk_access.revoke(db, client_id, None, reason="client") else NONE


def _threads(db: Session, client_id) -> str:
    """Токен профиля стираем у нас. Метода отзыва у Threads нет: разрешение приложению клиент снимает в настройках."""
    return "erased_client_must_revoke" if threads_access.revoke(db, client_id, None, reason="client") else NONE


def _merge(old: dict | None, new: dict) -> dict:
    """Новый итог, но none не затирает прежний итог отзыва того же доступа; итоги Telegram складываются."""
    merged = dict(old or {})
    for key, value in new.items():
        prev = merged.get(key)
        if isinstance(value, dict) and isinstance(prev, dict):
            merged[key] = {k: prev.get(k, 0) + value.get(k, 0) for k in sorted(set(prev) | set(value))}
        elif value != NONE or key not in merged:
            merged[key] = value
    return merged


def _save(db: Session, request_id, key: str, value) -> None:
    """Итог одного вида пишется сразу после его шага: сбой на следующем виде не теряет уже сделанное (приемка PR 680,
    С2: стертый у нас токен Яндекса второй раз не найдешь, и пометка «клиент отзывает сам» пропала бы)."""
    req = db.scalar(select(DeletionRequest).where(DeletionRequest.id == request_id).with_for_update())
    req.revoke_state = _merge(req.revoke_state, {key: value})
    db.commit()


def live_access(db: Session, client_id) -> list:
    """Виды доступа клиента, которые сейчас действуют у нас (подключены после прошлого отзыва или отзыва не было).
    Исполнение с таким доступом отказывает: строку стерло бы у нас, а у внешнего сервиса доступ остался бы."""
    out = []
    for kind, model, column, gone in (("connection", Connection, Connection.status, "revoked"),
                                      ("wordpress", WpCredential, WpCredential.status, "revoked"),
                                      ("repo", RepoAccess, RepoAccess.status, "revoked"),
                                      ("tg_channel", TgChannel, TgChannel.status, "revoked"),
                                      ("vk", VkChannelAccess, VkChannelAccess.status, "revoked"),
                                      ("threads", ThreadsChannelAccess, ThreadsChannelAccess.status, "revoked"),
                                      ("telegram", NotifyChat, NotifyChat.status, "unlinked")):
        if db.scalar(select(func.count()).select_from(model).where(model.client_id == client_id, column != gone)):
            out.append(kind)
    return out


def revoke_all(db: Session, request_id, gw: Gateways | None = None, at: datetime | None = None) -> dict:
    """Отозвать все внешние доступы клиента заявки и записать итог в заявку. Заявка должна быть approved.
    Каждый доступ стирается своей транзакцией до внешнего вызова (внешний сервис не держит блокировки базы), итог
    вида пишется сразу после него. KeyUnavailable (нет ключа шифрования) поднимается наружу до стирания этого доступа;
    revoked_at ставится, только когда прошли все виды."""
    gw = gw or Gateways()
    req = db.get(DeletionRequest, request_id)
    if req is None or req.status != "approved" or req.client_id is None:
        db.rollback()
        raise ValueError("revoke: заявка не одобрена или клиента нет")
    client_id = req.client_id
    db.rollback()
    steps = (("google", lambda: _google(db, client_id, gw)), ("yandex", lambda: _yandex(db, client_id)),
             ("wordpress", lambda: _wordpress(db, client_id, gw)), ("repo", lambda: _repo(db, client_id, gw)),
             ("telegram", lambda: _telegram(db, client_id, gw)),
             ("tg_channel", lambda: _tg_channel(db, client_id, gw)),
             ("vk", lambda: _vk(db, client_id)),
             ("threads", lambda: _threads(db, client_id)))
    state = {}
    for key, step in steps:
        state[key] = step()
        _save(db, request_id, key, state[key])
    req = db.scalar(select(DeletionRequest).where(DeletionRequest.id == request_id).with_for_update())
    req.revoked_at = at or now()
    db.add(AuditLog(client_id=client_id, actor_user_id=None, actor_role="system", action="deletion.revoke",
                    object_id=str(request_id), detail={k: (v if isinstance(v, str) else "chats")
                                                       for k, v in state.items()}))
    db.commit()
    log.info("deletion revoke %s: %s", request_id, state)
    return dict(req.revoke_state)


def needs_retry(req: DeletionRequest) -> bool:
    """Нужен ли отзыв перед исполнением: полного отзыва еще не было (флаг включили после одобрения или отзыв сорвался
    на середине). Действующий доступ, подключенный после отзыва, проверяет live_access."""
    return req.revoked_at is None
