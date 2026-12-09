"""Вход, регистрация и серверные сессии. Токен сессии в базе только в виде sha256."""
import hashlib
import hmac
import logging
import secrets
from datetime import datetime, timedelta

from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from echo_api import yandex_oauth as y
from echo_api.config import CONSENT_KINDS, Settings, login_sha256, normalize_login
from echo_api.models import (
    AppUser,
    Client,
    Consent,
    Membership,
    OAuthNonce,
    PlatformAuditLog,
    Site,
    UserSession,
    now,
)

TOUCH_EVERY = timedelta(hours=1)
ABSOLUTE_SESSION_DAYS = 90  # скользящее продление не дольше этого срока от создания сессии
STATE_TTL = y.STATE_TTL


class AuthError(RuntimeError):
    """code идет в адрес ?auth_error=, без секретов и персональных данных."""

    def __init__(self, code):
        super().__init__(code)
        self.code = code


class NoNonceStore:
    """Для /start: nonce не запоминается (см. DbNonceStore), поэтому базы там нет."""

    def add(self, nonce, expires_at):
        pass


class DbNonceStore:
    """Хранилище использованных nonce для yandex_oauth (контракт add/consume).

    /start в базу не пишет (state подписан и имеет срок), поэтому поток запросов к /start не заполняет таблицу и не
    закрывает вход. Строка появляется только в callback, после проверки подписи, cookie и срока: вставка nonce,
    конфликт ключа значит повтор. Просроченные строки удаляются при каждой вставке.
    """

    def __init__(self, db: Session):
        self.db = db

    def add(self, nonce, expires_at):
        """Ничего не храним: см. описание класса."""

    def consume(self, nonce, now_ts, expires_at=None):
        expires = expires_at if expires_at is not None else now_ts + STATE_TTL
        if now_ts > expires:
            return False
        # запас 10 секунд: часы проверки state (целые секунды) и очистки не должны разойтись, иначе повтор проскочит
        self.db.execute(delete(OAuthNonce).where(OAuthNonce.expires_at < now() - timedelta(seconds=10)))
        try:
            self.db.add(OAuthNonce(nonce=nonce, expires_at=datetime.fromtimestamp(expires, now().tzinfo)))
            self.db.commit()
        except IntegrityError:
            self.db.rollback()
            return False
        return True


def hash_token(raw: str) -> bytes:
    return hashlib.sha256(raw.encode()).digest()


def _signup_allowed(settings: Settings, login: str) -> bool:
    if settings.signup == "open":
        return True
    if settings.signup == "allowlist":
        return login.lower() in settings.allowlist
    return False


OWN_NAME, OWN_SLUG, OWN_SITE = "Echo AI", "echo-ai", "https://echo-ai.tech"


log = logging.getLogger("echo_api.auth")


def _is_owner(settings: Settings, login: str) -> bool:
    if settings.owner_login:
        return normalize_login(login) == settings.owner_login
    return bool(settings.owner_login_sha256) and hmac.compare_digest(login_sha256(login), settings.owner_login_sha256)


def _ensure_super_admin(db: Session, user: AppUser, source: str):
    """Владелец (логин из ECHO_SUPERADMIN_YANDEX_LOGIN, решение 29, без нее хэш OWNER_YANDEX_LOGIN_SHA256, решение 53)
    получает роль super_admin, если ее ни у кого нет.

    Роль привязывается к человеку (yandex_uid), а не к логину: смена переменной не передает роль другому. Передать
    роль можно только правкой базы на сервере (команды echo-admin пока нет, Issue #65). Выдача пишется в журнал.
    Второй super_admin запрещен и уникальным индексом (миграция 0009).
    """
    if user.platform_role == "super_admin":
        return
    other = db.scalar(select(AppUser.id).where(AppUser.platform_role == "super_admin", AppUser.id != user.id))
    if other is not None:
        log.warning("Роль super_admin уже у другого пользователя: владелец не повышен")
        return
    previous = user.platform_role
    user.platform_role = "super_admin"
    db.flush()
    db.add(PlatformAuditLog(actor_user_id=user.id, actor_role="system", action="role.grant_super_admin",
                            object_id=str(user.id),
                            detail={"reason": "owner_login", "source": source, "previous": previous}))
    log.info("Владелец получил роль super_admin")


def _slug_free(db: Session, slug: str) -> bool:
    return db.scalar(select(Client.id).where(Client.slug == slug)) is None


def _adopt_owner_client(db: Session, user: AppUser):
    """Владелец вошел до того, как задан логин владельца: его пустой клиент становится «Echo AI» (один раз)."""
    found = db.execute(
        select(Client)
        .join(Membership, Membership.client_id == Client.id)
        .where(Membership.user_id == user.id, Membership.role == "owner")
        .order_by(Client.created_at)
    ).first()
    if found is None or db.scalar(select(Client.id).where(Client.slug == OWN_SLUG)) is not None:
        return
    client = found[0]
    if db.scalar(select(Site.id).where(Site.client_id == client.id)) is not None:
        return  # у клиента уже есть сайт: не трогаем
    client.name, client.slug = OWN_NAME, OWN_SLUG
    db.add(Site(client_id=client.id, url=OWN_SITE, engine="other"))


def _new_slug(db: Session) -> str:
    while True:
        slug = "c-" + secrets.token_hex(4)
        if db.scalar(select(Client.id).where(Client.slug == slug)) is None:
            return slug


def _record_consents(db: Session, user: AppUser, version: str):
    for kind in CONSENT_KINDS:
        exists = db.scalar(
            select(Consent.id).where(
                Consent.user_id == user.id, Consent.kind == kind, Consent.version == version
            )
        )
        if exists is None:
            db.add(Consent(user_id=user.id, kind=kind, version=version))


def sign_in(db: Session, info, settings: Settings) -> AppUser:
    """Найти или создать человека по yandex_uid. info: YandexUser. Согласие уже получено на шаге /start."""
    for attempt in (1, 2):
        user = db.scalar(select(AppUser).where(AppUser.yandex_uid == info.uid))
        if user is None:
            if not _signup_allowed(settings, info.login):
                raise AuthError("signup_closed")
            user = AppUser(yandex_uid=info.uid, yandex_login=info.login, display_name=info.display_name)
            own = _is_owner(settings, info.login)
            if own and _slug_free(db, OWN_SLUG):
                client = Client(name=OWN_NAME, slug=OWN_SLUG)  # наш сайт подключается как обычный клиент (ADMIN.md)
            else:
                if own:
                    log.warning("Клиент Echo AI не создан: slug %s занят", OWN_SLUG)
                client = Client(name=info.display_name, slug=_new_slug(db))
            db.add_all([user, client])
            db.flush()
            db.add(Membership(user_id=user.id, client_id=client.id, role="owner"))
            if client.slug == OWN_SLUG:
                db.add(Site(client_id=client.id, url=OWN_SITE, engine="other"))
        elif user.disabled_at is not None:
            raise AuthError("disabled")
        elif _is_owner(settings, info.login):
            _adopt_owner_client(db, user)
        user.yandex_login, user.display_name, user.last_login_at = info.login, info.display_name, now()
        if _is_owner(settings, info.login):
            _ensure_super_admin(db, user, settings.owner_login_source)
        _record_consents(db, user, settings.consent_version)
        try:
            db.commit()
            return user
        except IntegrityError:  # два первых входа одновременно или совпал slug: одна повторная попытка с нуля
            db.rollback()
            if attempt == 2:
                raise AuthError("oauth_failed") from None
    raise AuthError("oauth_failed")


def create_session(db: Session, user: AppUser, settings: Settings) -> str:
    db.execute(delete(UserSession).where(UserSession.expires_at < now()))  # чистка брошенных сессий
    raw = secrets.token_urlsafe(32)
    db.add(
        UserSession(
            user_id=user.id,
            token_hash=hash_token(raw),
            expires_at=now() + timedelta(days=settings.session_days),
        )
    )
    db.commit()
    return raw


def _aware(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=now().tzinfo)


def user_for_session(db: Session, raw: str | None, settings: Settings):
    """Вернуть (пользователь, сессия, продлена ли) или None. Роль и отключение читаются из базы на каждый запрос."""
    if not raw:
        return None
    sess = db.scalar(select(UserSession).where(UserSession.token_hash == hash_token(raw)))
    if sess is None:
        return None
    current = now()
    hard_limit = _aware(sess.created_at) + timedelta(days=ABSOLUTE_SESSION_DAYS)
    if _aware(sess.expires_at) <= current or hard_limit <= current:
        db.delete(sess)
        db.commit()
        return None
    user = db.get(AppUser, sess.user_id)
    if user is None or user.disabled_at is not None:
        return None
    touched = current - _aware(sess.last_seen_at) > TOUCH_EVERY
    if touched:
        sess.last_seen_at = current
        sess.expires_at = min(current + timedelta(days=settings.session_days), hard_limit)
        db.commit()
    return user, sess, touched


def seconds_left(sess: UserSession) -> int:
    """Сколько секунд осталось сессии: столько живет cookie после продления."""
    return max(0, int((_aware(sess.expires_at) - now()).total_seconds()))


def end_session(db: Session, raw: str | None):
    if raw:
        db.execute(delete(UserSession).where(UserSession.token_hash == hash_token(raw)))
        db.commit()


def client_for_user(db: Session, user: AppUser, requested=None):
    """Клиент берется из членства пользователя. requested (id) допустим только если пользователь в нем состоит."""
    rows = db.execute(
        select(Client, Membership.role)
        .join(Membership, Membership.client_id == Client.id)
        .where(Membership.user_id == user.id)
        .order_by(Client.created_at)
    ).all()
    for client, role in rows:
        if requested is None or str(client.id) == str(requested):
            return client, role
    return None
