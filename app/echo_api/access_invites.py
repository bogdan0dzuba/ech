"""Приглашения на подключение сайта. Вызывающий управляет транзакцией."""
import hashlib
import hmac
import secrets
import uuid
from datetime import UTC, datetime, timedelta
from urllib.parse import urlsplit

import sqlalchemy as sa

# Отдельные описания таблиц для запросов. Схему создает миграция 0103.
_meta = sa.MetaData()
_inv = sa.Table(
    "access_invite", _meta,
    sa.Column("id", sa.Uuid, primary_key=True),
    sa.Column("client_id", sa.Uuid, nullable=False),
    sa.Column("domain", sa.String(255), nullable=False),
    sa.Column("email_hash", sa.LargeBinary, nullable=False),
    sa.Column("google_email_hash", sa.LargeBinary),
    sa.Column("secret_hash", sa.LargeBinary, nullable=False),
    sa.Column("created_by", sa.Uuid),
    sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
    sa.Column("revoked_at", sa.DateTime(timezone=True)),
)
_step = sa.Table(
    "access_invite_provider", _meta,
    sa.Column("invite_id", sa.Uuid, primary_key=True),
    sa.Column("provider", sa.String(16), primary_key=True),
    sa.Column("status", sa.String(16), nullable=False),
    sa.Column("state_hash", sa.LargeBinary),
    sa.Column("browser_hash", sa.LargeBinary),
    sa.Column("state_expires_at", sa.DateTime(timezone=True)),
)
_client = sa.table("client", sa.column("id", sa.Uuid))
_site = sa.table("site", sa.column("client_id", sa.Uuid), sa.column("url", sa.String))
PROVIDERS = ("yandex", "google")
STATUSES = ("pending", "connected", "skipped", "failed", "waiting", "missing")
MAX_TTL = 7 * 86400
STATE_TTL = 600


def _now():
    return datetime.now(UTC)


def _hash(value):
    return hashlib.sha256(value.encode("utf-8")).digest()


def _domain(value):
    host = urlsplit(value if "://" in value else "//" + value).hostname
    if not host:
        raise ValueError("Некорректный домен")
    return host.rstrip(".").encode("idna").decode("ascii").lower()


def _site_domain(db, client_id, lock=False):
    query = sa.select(_site.c.url).where(_site.c.client_id == client_id)
    if lock:
        query = query.with_for_update()
    value = db.execute(query).scalar_one_or_none()
    return _domain(value) if value else None


def _provider(provider):
    if provider not in PROVIDERS:
        raise ValueError("Неизвестный провайдер")


def _active(row, now):
    if row is None or row.revoked_at is not None:
        return False
    expires = row.expires_at
    if expires.tzinfo is None:  # SQLite в тестах возвращает время без зоны
        expires = expires.replace(tzinfo=UTC)
    return expires > now


def _valid_site(db, row, lock=False):
    return _site_domain(db, row.client_id, lock) == row.domain


def issue(db, client_id, domain, email, actor_id, ttl=86400, *, google_email=None):
    """Отозвать прежнюю ссылку и выдать новую. Возвращает id и секрет один раз."""
    if actor_id is None:
        raise ValueError("Не указан автор приглашения")
    if not 1 <= ttl <= MAX_TTL:
        raise ValueError("Некорректный срок приглашения")
    domain = _domain(domain)
    email = email.strip().lower()
    if not email or len(email) > 254 or "@" not in email:
        raise ValueError("Некорректная почта")
    # Блокировка клиента сериализует выпуск, в том числе когда приглашений еще нет.
    found = db.execute(sa.select(_client.c.id).where(_client.c.id == client_id).with_for_update()).scalar_one_or_none()
    if found is None:
        raise ValueError("Клиент не найден")
    revoke(db, client_id)
    if _site_domain(db, client_id, lock=True) != domain:
        raise ValueError("Домен сайта изменился")
    ident, raw = uuid.uuid4(), secrets.token_urlsafe(32)
    db.execute(_inv.insert().values(id=ident, client_id=client_id, domain=domain, email_hash=_hash(email),
                                     google_email_hash=_hash(google_email.strip().lower()) if google_email else None,
                                     secret_hash=_hash(raw), created_by=actor_id, created_at=_now(),
                                     expires_at=_now() + timedelta(seconds=ttl)))
    db.execute(_step.insert(), [{"invite_id": ident, "provider": p, "status": "pending"} for p in PROVIDERS])
    return ident, raw


def revoke(db, client_id):
    """Отозвать ссылки клиента. Для выпуска и отзыва используется одна блокировка клиента."""
    db.execute(sa.select(_client.c.id).where(_client.c.id == client_id).with_for_update())
    return db.execute(_inv.update().where(_inv.c.client_id == client_id, _inv.c.revoked_at.is_(None))
                      .values(revoked_at=_now())).rowcount


def _find(db, raw, lock=False):
    if not isinstance(raw, str) or not raw or len(raw) > 256:
        return None
    query = sa.select(_inv).where(_inv.c.secret_hash == _hash(raw))
    if lock:
        query = query.with_for_update()
    return db.execute(query).one_or_none()


def lookup(db, raw_secret):
    row = _find(db, raw_secret)
    if not _active(row, _now()) or not _valid_site(db, row):
        return None
    return {"id": row.id, "client_id": row.client_id, "domain": row.domain,
            "expires_at": row.expires_at,
            **dict(db.execute(sa.select(_step.c.provider, _step.c.status)
                              .where(_step.c.invite_id == row.id)).all())}


def begin(db, raw_secret, provider, browser_secret):
    """Создать одноразовый state для браузера. Новый старт заменяет предыдущий."""
    _provider(provider)
    if not isinstance(browser_secret, str) or not 1 <= len(browser_secret) <= 256:
        raise ValueError("Нет привязки браузера")
    row = _find(db, raw_secret, lock=True)
    now = _now()
    if not _active(row, now) or not _valid_site(db, row, lock=True):
        return None
    raw = "access_" + secrets.token_urlsafe(32)
    changed = db.execute(_step.update().where(
        _step.c.invite_id == row.id, _step.c.provider == provider, _step.c.status != "connected")
               .values(status="waiting", state_hash=_hash(raw), browser_hash=_hash(browser_secret),
                       state_expires_at=min(row.expires_at.replace(tzinfo=UTC) if row.expires_at.tzinfo is None
                                            else row.expires_at, now + timedelta(seconds=STATE_TTL)))).rowcount
    return raw if changed == 1 else None


def claim(db, raw_state, provider, browser_secret):
    """Погасить state до обмена кода. Держать транзакцию до завершения привязки."""
    _provider(provider)
    if (not isinstance(raw_state, str) or not raw_state.startswith("access_") or len(raw_state) > 256
            or not isinstance(browser_secret, str) or not 1 <= len(browser_secret) <= 256):
        return None
    digest = _hash(raw_state)
    invite_id = db.execute(sa.select(_step.c.invite_id).where(
        _step.c.state_hash == digest, _step.c.provider == provider)).scalar_one_or_none()
    if invite_id is None:
        return None
    row = db.execute(sa.select(_inv).where(_inv.c.id == invite_id).with_for_update()).one_or_none()
    now = _now()
    if not _active(row, now) or not _valid_site(db, row, lock=True):
        return None
    # Условный UPDATE защищает от повторного callback и замены state во время ожидания.
    changed = db.execute(_step.update().where(
        _step.c.invite_id == invite_id, _step.c.provider == provider,
        _step.c.state_hash == digest, _step.c.browser_hash == _hash(browser_secret),
        _step.c.state_expires_at > now, _step.c.status == "waiting"
    ).values(state_hash=None, browser_hash=None, state_expires_at=None)).rowcount
    if changed != 1 or row.created_by is None:
        return None
    return {"id": row.id, "client_id": row.client_id, "domain": row.domain,
            "email": (row.google_email_hash or row.email_hash) if provider == "google" else row.email_hash,
            "actor_id": row.created_by}


def email_matches(expected, verified):
    """Вызывать только для подтвержденной почты, полученной от провайдера."""
    return bool(isinstance(expected, bytes) and isinstance(verified, str) and verified.strip()
                and hmac.compare_digest(expected, _hash(verified.strip().lower())))


def finish(db, invite_id, provider, status):
    _provider(provider)
    if status not in STATUSES or status == "waiting":
        raise ValueError("Некорректный статус")
    row = db.execute(sa.select(_inv).where(_inv.c.id == invite_id).with_for_update()).one_or_none()
    if not _active(row, _now()) or not _valid_site(db, row, lock=True):
        return False
    return db.execute(_step.update().where(
        _step.c.invite_id == invite_id, _step.c.provider == provider, _step.c.status != "connected")
                      .values(status=status, state_hash=None, browser_hash=None, state_expires_at=None)).rowcount == 1


def skip(db, raw_secret, provider):
    _provider(provider)
    row = _find(db, raw_secret, lock=True)
    return bool(_active(row, _now()) and finish(db, row.id, provider, "skipped"))


def statuses(db, client_id):
    """Последнее приглашение клиента, включая истекшее или отозванное."""
    row = db.execute(sa.select(_inv).where(_inv.c.client_id == client_id)
                     .order_by(_inv.c.created_at.desc()).limit(1)).one_or_none()
    if row is None:
        return {"active": False, "domain": None, "yandex": "missing", "google": "missing", "expires_at": None}
    values = dict(db.execute(sa.select(_step.c.provider, _step.c.status).where(_step.c.invite_id == row.id)).all())
    return {"active": bool(_active(row, _now()) and _valid_site(db, row)), "domain": row.domain,
            "expires_at": row.expires_at, **values}
