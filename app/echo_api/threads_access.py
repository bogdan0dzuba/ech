"""Профиль Threads клиента для анонсов (Issue #1133, docs/THREADS.md): подключение, продление, отключение.

Владелец проекта входит в Threads и разрешает публикацию; этим он и доказывает, что профиль его.
- Токен живет 60 дней, хранится зашифрованным (crypto.py, в AAD клиент и профиль), не попадает в ответы и журналы.
  Суточная проверка (`daily`) продлевает его раз в REFRESH_EVERY; отозванный токен переводит строку в needs_action.
- Один профиль у одного клиента; строка с недействующим токеном уступает тому, кто принес действующий.
- Подключение и есть разрешение на анонсы новых статей (`crosspost.grant`), дальше переключатель.
"""
import logging
from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import cast

from sqlalchemy import func, select, update
from sqlalchemy.engine import CursorResult
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from echo_api import auth_service as svc
from echo_api import crypto, service_hold, shown_version, threads_app
from echo_api.models import AuditLog, Client, Site, ThreadsChannelAccess, now
from echo_api.publishing import crosspost
from echo_api.support import ADMIN_ROLES
from echo_api.threads_api import ThreadsApi, ThreadsError, Token

log = logging.getLogger("echo_api.threads")
PROVIDER = "threads"
CHANNEL = "threads"
# версия текста согласия из сборки кабинета (web/src/threadsChannel.ts): меняется вместе с текстом, пишется в журнал
CONSENT_VERSION = "2026-12-28.1"
# False: подключают только сотрудники Echo AI и внутренние проекты. Открыть всем можно после живой проверки и проверки
# приложения в Meta: до нее чужой профиль подключится, только если добавлен в приложение тестером (docs/THREADS.md)
OPEN = False
CHECK_INTERVAL = 10
REFRESH_EVERY = timedelta(days=7)  # площадка продлевает токен старше суток, срок 60 дней: запас на 7 сбоев подряд
EXPIRY_ALERT = timedelta(days=14)  # токен не продлевается, а срок близко: зовем команду (token_health)
PERMANENT = frozenset({"token_invalid", "no_publish_right"})  # без действия владельца публиковать нельзя


def available(user, client: Client) -> bool:
    return OPEN or client.internal or user.platform_role in ADMIN_ROLES


class ConnectError(Exception):
    def __init__(self, code: str, status: int = 422):
        super().__init__(code)
        self.code, self.status = code, status


# ---------- строка клиента ----------


def get(db: Session, client_id, lock: bool = False) -> ThreadsChannelAccess | None:
    query = select(ThreadsChannelAccess).where(ThreadsChannelAccess.client_id == client_id)
    if lock:
        query = query.with_for_update().execution_options(populate_existing=True)
    return db.scalar(query)


def _audit(db: Session, client_id, user_id, action: str, role: str = "client", **detail) -> None:
    """Журнал клиента: без токена, номера и имени профиля."""
    db.add(AuditLog(client_id=client_id, actor_user_id=user_id, actor_role=role, action=action, detail=detail))


def _changed(db: Session, query) -> bool:
    return bool(cast(CursorResult, db.execute(query)).rowcount)


def _field(user_id: str | None) -> str:
    return "user:%s" % user_id


def target(user_id: str | None) -> str:
    """Площадка разрешения: та же строка, что у адаптера (ThreadsChannel.target)."""
    return "threads:%s" % user_id


_ERASED = {"token_enc": None, "user_id": None, "username": None, "expires_at": None, "refreshed_at": None}


def _has_site(db: Session, client_id) -> None:
    """Разрешение дается для сайта клиента: без него анонсы молча не начнутся."""
    if not db.scalar(select(Site.url).where(Site.client_id == client_id)):
        raise ConnectError("no_site", 409)


def _still_owner(db: Session, client_id, user_id) -> None:
    """Проект передали другому, пока запрос ждал Threads или блокировку. Вызывать до блокировки строк канала."""
    if not svc.lock_owner(db, user_id, client_id):
        db.rollback()
        raise ConnectError("owner_only", 403)


def _release_stale(db: Session, client_id, profile_id: str) -> None:
    """Чужая строка этого профиля в needs_action не держит его вечно: есть новый действующий токен."""
    others = db.scalars(select(ThreadsChannelAccess).where(
        ThreadsChannelAccess.user_id == profile_id, ThreadsChannelAccess.client_id != client_id,
        ThreadsChannelAccess.status == "needs_action")).all()
    for other in others:
        db.execute(update(ThreadsChannelAccess).where(ThreadsChannelAccess.id == other.id).values(
            status="revoked", reason="profile_released", revoked_at=now(), updated_at=now(), **_ERASED))
        _audit(db, other.client_id, None, "threads.disconnect", role="system", reason="profile_released")
        crosspost.revoke(db, other.client_id, CHANNEL, user_id=None, now=now(), role="system")


def _verdict(api: ThreadsApi, client_id, uid: str | None, blob: bytes) -> tuple[str | None, str | None]:
    """Действует ли токен: (причина или None, имя профиля). "network": понятного ответа нет."""
    try:
        profile = api.profile(crypto.decrypt(blob, client_id, PROVIDER, _field(uid)))
    except crypto.KeyUnavailable:
        raise
    except crypto.CryptoError:
        return "token_invalid", None
    except ThreadsError as e:
        return "token_invalid" if e.code == "dead" else "network", None
    return (None, profile.username) if profile.user_id == uid else ("token_invalid", None)


def _check_holder(db: Session, api: ThreadsApi, client_id, uid: str) -> None:
    """Профиль числится за другим клиентом. Его доступ могли отозвать, а мы узнали бы об этом только через сутки:
    проверяем, прежде чем отказать тому, кто вошел в профиль. Сбой сети ничего не меняет. Вызывать без блокировок."""
    holder = db.scalar(select(ThreadsChannelAccess).where(
        ThreadsChannelAccess.user_id == uid, ThreadsChannelAccess.client_id != client_id,
        ThreadsChannelAccess.status == "active"))
    if holder is None:
        return
    holder_id, blob = holder.client_id, cast(bytes, holder.token_enc)
    db.commit()  # запрос идет без открытой транзакции
    problem, _name = _verdict(api, holder_id, uid, blob)
    if problem is not None:
        mark_problem(db, holder_id, blob, problem)


def connect(db: Session, api: ThreadsApi, app: threads_app.App, client_id, user_id, code: str,
            redirect_uri: str, consent_version: str) -> ThreadsChannelAccess:
    """Код согласия Threads: токен, профиль, разрешение на анонсы. Отказ ничего не меняет.
    Вызывать после проверки state (threads_routes) и без открытой транзакции: ответ площадки ждем без блокировок."""
    _has_site(db, client_id)
    db.commit()
    try:
        token = api.exchange(app.app_id, app.secret, redirect_uri, code)
        profile = api.profile(token.value)
    except ThreadsError as e:
        raise ConnectError("network" if e.code == "network" else "refused") from None
    uid = profile.user_id
    _check_holder(db, api, client_id, uid)
    holders = db.scalars(select(ThreadsChannelAccess.client_id).where(ThreadsChannelAccess.user_id == uid)).all()
    crosspost.lock_change(db, [client_id, *holders], user_id)
    _still_owner(db, client_id, user_id)
    row = get(db, client_id)
    if row is None:
        row = ThreadsChannelAccess(client_id=client_id, status="revoked")
        db.add(row)
        db.flush()
    # свою строку и строку, которая держит профиль, берем в порядке id: встречные подключения не ждут друг друга
    db.execute(select(ThreadsChannelAccess.id).where((ThreadsChannelAccess.client_id == client_id)
                                                     | (ThreadsChannelAccess.user_id == uid))
               .order_by(ThreadsChannelAccess.id).with_for_update())
    _release_stale(db, client_id, uid)
    if db.scalar(select(ThreadsChannelAccess.id).where(ThreadsChannelAccess.user_id == uid,
                                                       ThreadsChannelAccess.client_id != client_id)) is not None:
        db.rollback()
        raise ConnectError("profile_taken", 409)
    db.refresh(row)
    replaced, same = row.status != "revoked", row.user_id == uid
    row.user_id, row.username = uid, profile.username
    _put_token(row, token)
    row.status, row.reason, row.revoked_at, row.created_by = "active", None, None, user_id
    row.created_at = row.updated_at = row.checked_at = now()
    _audit(db, client_id, user_id, "threads.connect", replaced=replaced, same_profile=same,
           consent_version=consent_version)
    try:
        crosspost.grant(db, client_id, CHANNEL, target(uid), user_id=user_id, now=now())
        db.commit()
    except IntegrityError:  # два клиента одновременно: последний рубеж, уникальный индекс user_id
        db.rollback()
        raise ConnectError("profile_taken", 409) from None
    return row


def _put_token(row: ThreadsChannelAccess, token: Token) -> None:
    row.token_enc = crypto.encrypt(token.value, row.client_id, PROVIDER, _field(row.user_id))
    row.refreshed_at = now()
    row.expires_at = row.refreshed_at + timedelta(seconds=token.expires_in)


def _allow_call(db: Session, client_id) -> None:
    done = _changed(db, update(ThreadsChannelAccess).where(
        ThreadsChannelAccess.client_id == client_id,
        (ThreadsChannelAccess.last_check_at.is_(None))
        | (ThreadsChannelAccess.last_check_at < func.now() - timedelta(seconds=CHECK_INTERVAL)))
        .values(last_check_at=func.now()))
    db.commit()
    if not done:
        raise ConnectError("rate_limited", 429)


def verify(db: Session, api: ThreadsApi, row: ThreadsChannelAccess) -> str | None:
    """Спросить Threads, действует ли сохраненный токен, и записать итог. Возвращает причину или None; "network":
    понятного ответа нет, статус прежний."""
    used, blob, uid, client_id = row.id, cast(bytes, row.token_enc), row.user_id, row.client_id
    before = row.username
    db.commit()  # запрос идет без открытой транзакции
    problem, name = _verdict(api, client_id, uid, blob)
    if problem == "token_invalid":
        mark_problem(db, client_id, blob, problem)
    # пока шла проверка, доступ могли заменить или отключить: тогда итог не о нем
    same = (ThreadsChannelAccess.id == used, ThreadsChannelAccess.token_enc == blob)
    db.execute(update(ThreadsChannelAccess).where(*same).values(checked_at=now(), updated_at=now(),
                                                                username=name or before))
    if problem is None:  # право публикации этим запросом не видно: отказ по нему снимает только новое подключение
        db.execute(update(ThreadsChannelAccess).where(*same, ThreadsChannelAccess.reason == "token_invalid")
                   .values(status="active", reason=None))
    db.commit()
    db.refresh(row)
    return problem


def recheck(db: Session, api: ThreadsApi, client_id, user_id) -> tuple[ThreadsChannelAccess, str | None]:
    """Кнопка «Проверить»: (строка, временный сбой). Сбой сети статус не меняет."""
    row = get(db, client_id)
    if row is None or row.status == "revoked":
        raise ConnectError("not_connected", 409)
    _allow_call(db, client_id)
    problem = verify(db, api, row)
    _audit(db, client_id, user_id, "threads.check", problem=problem)
    db.commit()
    return row, "network" if problem == "network" else None


def set_autopost(db: Session, client_id, user_id, on: bool) -> ThreadsChannelAccess:
    if on:
        _has_site(db, client_id)
    crosspost.lock_change(db, [client_id], user_id)
    _still_owner(db, client_id, user_id)
    row = get(db, client_id, lock=True)
    if row is None or row.status == "revoked":
        db.rollback()
        raise ConnectError("not_connected", 409)
    if on:
        crosspost.grant(db, client_id, CHANNEL, target(row.user_id), user_id=user_id, now=now())
    else:
        crosspost.revoke(db, client_id, CHANNEL, user_id=user_id, now=now())
    db.commit()
    return row


def revoke(db: Session, client_id, user_id, reason: str = "client", expected: str | None = None) -> bool:
    """Стереть токен у нас. True, если доступ был. Разрешение приложению владелец снимает в настройках Threads.
    expected: версия с экрана (shown_version); доступ уже другой: Changed, ничего не стерто.
    user_id None: удаление данных клиента (deletion_revoke), владелец не нужен."""
    crosspost.lock_change(db, [client_id], user_id)
    if user_id is not None:
        _still_owner(db, client_id, user_id)
    row = get(db, client_id, lock=True)
    shown_version.check(db, row, expected)
    had = row is not None and row.status != "revoked"
    if had:
        db.execute(update(ThreadsChannelAccess).where(ThreadsChannelAccess.client_id == client_id).values(
            status="revoked", reason=reason, revoked_at=now(), updated_at=now(), **_ERASED))
        _audit(db, client_id, user_id, "threads.disconnect", reason=reason)
        crosspost.revoke(db, client_id, CHANNEL, user_id=user_id, now=now())
    db.commit()
    return had


# ---------- публикатор и служебное ----------


@dataclass(frozen=True, repr=False)
class Loaded:
    token: str
    user_id: str
    username: str


def load(row: ThreadsChannelAccess | None) -> Loaded | None:
    """Действующий доступ для публикатора, иначе None (строки ждут). CryptoError и KeyUnavailable идут наружу."""
    if row is None or row.status != "active":
        return None
    token = crypto.decrypt(cast(bytes, row.token_enc), row.client_id, PROVIDER, _field(row.user_id))
    return Loaded(token, cast(str, row.user_id), cast(str, row.username))  # у действующей строки не пусты (CHECK)


def may_post(db: Session, client_id, token_enc: bytes | None) -> bool:
    """Прямо перед выпуском поста: тот же доступ действует, посты не выключены, проект не на паузе и не остановлен."""
    row, client = get(db, client_id), db.get(Client, client_id)
    return (row is not None and row.status == "active" and row.token_enc == token_enc
            and client is not None and client.publishing_paused_at is None
            and not service_hold.is_held(db, client_id) and crosspost.enabled(db, client_id, CHANNEL))


def mark_problem(db: Session, client_id, token_enc: bytes | None, reason: str) -> bool:
    """Токен больше не дает публиковать: needs_action, если токен в строке тот же самый."""
    if reason not in PERMANENT:
        return False
    done = _changed(db, update(ThreadsChannelAccess).where(
        ThreadsChannelAccess.client_id == client_id, ThreadsChannelAccess.status == "active",
        ThreadsChannelAccess.token_enc == token_enc)
        .values(status="needs_action", reason=reason, updated_at=now()))
    if done:
        _audit(db, client_id, None, "threads.needs_action", role="system", reason=reason)
    db.commit()
    return done


def _refresh(db: Session, api: ThreadsApi, row: ThreadsChannelAccess) -> str:
    """Продлить токен. Прежний действует до своего срока, поэтому сбой ничего не портит: завтра попробуем снова."""
    used, blob, uid = row.id, cast(bytes, row.token_enc), row.user_id
    value = crypto.decrypt(blob, row.client_id, PROVIDER, _field(uid))
    client_id = row.client_id
    db.commit()
    try:
        token = api.refresh(value)
    except ThreadsError as e:
        if e.code == "dead":
            mark_problem(db, client_id, blob, "token_invalid")
            return "needs_action"
        return "refresh_failed"
    fresh = now()
    done = _changed(db, update(ThreadsChannelAccess).where(ThreadsChannelAccess.id == used,
                                                         ThreadsChannelAccess.token_enc == blob).values(
        token_enc=crypto.encrypt(token.value, client_id, PROVIDER, _field(uid)), refreshed_at=fresh,
        expires_at=fresh + timedelta(seconds=token.expires_in), updated_at=fresh))
    db.commit()
    return "refreshed" if done else "changed"


def daily(factory, api: ThreadsApi) -> Counter:
    """Суточная проверка (token_health): действует ли токен каждого профиля, и продление тех, что старше
    REFRESH_EVERY. Итог только счетчиками, без данных клиентов."""
    counts: Counter = Counter()
    with factory() as db:
        ids = db.scalars(select(ThreadsChannelAccess.client_id).where(
            ThreadsChannelAccess.status == "active",
            service_hold.not_held(ThreadsChannelAccess.client_id, service_hold.FULL))).all()
        for client_id in ids:
            try:
                row = get(db, client_id)
                if row is None or row.status != "active":
                    continue
                problem = verify(db, api, row)
                if problem is not None:
                    counts["needs_action" if problem in PERMANENT else "unavailable"] += 1
                elif row.status == "active" and cast(datetime, row.refreshed_at) < now() - REFRESH_EVERY:
                    late = cast(datetime, row.expires_at) < now() + EXPIRY_ALERT
                    done = _refresh(db, api, row)
                    counts[done] += 1
                    counts["expiring"] += done == "refresh_failed" and late
                else:
                    counts["ok"] += 1
            except crypto.KeyUnavailable:
                db.rollback()
                counts["key_unavailable"] += 1
                break
            except Exception as e:  # noqa: BLE001 - один профиль не останавливает остальные
                db.rollback()
                log.error("Проверка профиля Threads упала: %s", type(e).__name__)
                counts["error"] += 1
    return +counts  # без нулей


def rewrap_all(db: Session) -> tuple[int, int]:
    """После смены TOKEN_ENC_KEY: перешифровать токены профилей (token_enc)."""
    rows = select(ThreadsChannelAccess).where(ThreadsChannelAccess.token_enc.is_not(None))
    return crypto.rewrap_rows(db, rows, lambda row: [("token_enc", row.client_id, PROVIDER, _field(row.user_id))])


def view(db: Session, row: ThreadsChannelAccess | None, user, client: Client) -> dict:
    """Для кабинета: токена в ответе нет никогда. ready: приложение Echo AI в Meta настроено."""
    out = {"status": "none", "reason": row.reason if row is not None else None, "consent_version": CONSENT_VERSION,
           "available": available(user, client), "ready": threads_app.configured(db)}
    if row is not None and row.status != "revoked":
        out.update(status=row.status, version=shown_version.of(row), profile=row.username,
                   profile_url="https://www.threads.com/@%s" % row.username,
                   checked_at=row.checked_at.isoformat() if row.checked_at else None,
                   autopost=crosspost.enabled(db, row.client_id, CHANNEL))
    return out
