"""Таблицы входа и клиентов (миграция 0002). Клиентские таблицы обязаны иметь client_id NOT NULL."""
import uuid
from datetime import UTC, datetime

from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    LargeBinary,
    String,
    UniqueConstraint,
    Uuid,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from echo_api.database import Base


def now() -> datetime:
    return datetime.now(UTC)


def _id():
    return mapped_column(Uuid, primary_key=True, default=uuid.uuid4)


def _ts(**kw):
    return mapped_column(DateTime(timezone=True), **kw)


class Client(Base):
    __tablename__ = "client"
    id: Mapped[uuid.UUID] = _id()
    name: Mapped[str] = mapped_column(String(200))
    slug: Mapped[str] = mapped_column(String(64), unique=True)
    created_at: Mapped[datetime] = _ts(default=now)


class AppUser(Base):
    """Человек. Таблица называется app_user: user зарезервировано в PostgreSQL."""

    __tablename__ = "app_user"
    __table_args__ = (
        CheckConstraint("platform_role IN ('client', 'admin', 'super_admin')", name="ck_app_user_role"),
    )
    id: Mapped[uuid.UUID] = _id()
    yandex_uid: Mapped[str] = mapped_column(String(64), unique=True)
    yandex_login: Mapped[str] = mapped_column(String(128))
    display_name: Mapped[str] = mapped_column(String(200))
    platform_role: Mapped[str] = mapped_column(String(16), default="client", server_default="client")
    created_at: Mapped[datetime] = _ts(default=now)
    last_login_at: Mapped[datetime | None] = _ts(nullable=True)
    disabled_at: Mapped[datetime | None] = _ts(nullable=True)


class Membership(Base):
    __tablename__ = "membership"
    __table_args__ = (CheckConstraint("role IN ('owner', 'member')", name="ck_membership_role"),)
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("app_user.id", ondelete="CASCADE"), primary_key=True)
    client_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("client.id", ondelete="CASCADE"), primary_key=True)
    role: Mapped[str] = mapped_column(String(16))


class UserSession(Base):
    """Серверная сессия. В базе только sha256 токена из cookie."""

    __tablename__ = "user_session"
    __table_args__ = (Index("ix_user_session_user", "user_id"),)
    id: Mapped[uuid.UUID] = _id()
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("app_user.id", ondelete="CASCADE"))
    token_hash: Mapped[bytes] = mapped_column(LargeBinary(32), unique=True)
    created_at: Mapped[datetime] = _ts(default=now)
    last_seen_at: Mapped[datetime] = _ts(default=now)
    expires_at: Mapped[datetime] = _ts()


class OAuthNonce(Base):
    """Использованные nonce входа через Яндекс. Строку пишет только callback после проверки state: INSERT, конфликт
    ключа значит повтор. /start в эту таблицу не пишет (иначе поток запросов закрыл бы вход)."""

    __tablename__ = "oauth_nonce"
    nonce: Mapped[str] = mapped_column(String(64), primary_key=True)
    expires_at: Mapped[datetime] = _ts()


class Consent(Base):
    """Согласия на обработку ПДн и оферту: версия текста и время."""

    __tablename__ = "consent"
    __table_args__ = (
        UniqueConstraint("user_id", "kind", "version", name="uq_consent_user_kind_version"),
        CheckConstraint("kind IN ('pd', 'offer')", name="ck_consent_kind"),
    )
    id: Mapped[uuid.UUID] = _id()
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("app_user.id", ondelete="CASCADE"))
    kind: Mapped[str] = mapped_column(String(16))
    version: Mapped[str] = mapped_column(String(32))
    accepted_at: Mapped[datetime] = _ts(default=now)


class Connection(Base):
    """Подключение сервиса клиента: токены только зашифрованными (crypto.py), одно на сервис."""

    __tablename__ = "connection"
    __table_args__ = (
        UniqueConstraint("client_id", "provider", name="uq_connection_client_provider"),
        CheckConstraint("status IN ('active', 'needs_action', 'revoked')", name="ck_connection_status"),
        CheckConstraint(
            "reason IS NULL OR reason IN ('scopes_missing', 'refresh_rejected', 'no_refresh_token', 'api_rejected')",
            name="ck_connection_reason",
        ),
    )
    id: Mapped[uuid.UUID] = _id()
    client_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("client.id", ondelete="CASCADE"))
    provider: Mapped[str] = mapped_column(String(32))
    provider_uid: Mapped[str] = mapped_column(String(64))
    scopes: Mapped[str] = mapped_column(String(500), default="")
    access_token_enc: Mapped[bytes | None] = mapped_column(LargeBinary, nullable=True)
    refresh_token_enc: Mapped[bytes | None] = mapped_column(LargeBinary, nullable=True)
    expires_at: Mapped[datetime | None] = _ts(nullable=True)
    status: Mapped[str] = mapped_column(String(16))
    created_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("app_user.id", ondelete="SET NULL"), nullable=True)
    created_at: Mapped[datetime] = _ts(default=now)
    updated_at: Mapped[datetime] = _ts(default=now)
    revoked_at: Mapped[datetime | None] = _ts(nullable=True)
    last_discover_at: Mapped[datetime | None] = _ts(nullable=True)  # ограничение частоты поиска счетчиков
    # живость (Issue #111, миграция 0005): почему нужно действие, последняя проверка, о чем уже сообщили нам
    reason: Mapped[str | None] = mapped_column(String(32), nullable=True)
    refreshed_at: Mapped[datetime | None] = _ts(nullable=True)  # когда Яндекс последний раз выдал токены
    checked_at: Mapped[datetime | None] = _ts(nullable=True)
    check_result: Mapped[str | None] = mapped_column(String(32), nullable=True)
    check_failures: Mapped[int] = mapped_column(Integer, default=0, server_default="0")  # временных сбоев подряд
    alert_kind: Mapped[str | None] = mapped_column(String(32), nullable=True)  # одно оповещение на один сбой


class Site(Base):
    """Сайт клиента (в первой версии один на клиента)."""

    __tablename__ = "site"
    __table_args__ = (
        UniqueConstraint("client_id", name="uq_site_client"),
        CheckConstraint("engine IN ('wordpress', 'tilda', 'bitrix', 'other', 'unknown')", name="ck_site_engine"),
        CheckConstraint(
            "wm_state IS NULL OR wm_state IN "
            "('NONE', 'IN_PROGRESS', 'VERIFIED', 'VERIFICATION_FAILED', 'INTERNAL_ERROR')",
            name="ck_site_wm_state",
        ),
    )
    id: Mapped[uuid.UUID] = _id()
    client_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("client.id", ondelete="CASCADE"))
    url: Mapped[str] = mapped_column(String(255))
    engine: Mapped[str] = mapped_column(String(16), default="unknown")
    metrika_counter_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    webmaster_host_id: Mapped[str | None] = mapped_column(String(300), nullable=True)
    # подтверждение прав в Вебмастере (Issue #113): NULL = «нет данных», в ноль и «не подтвержден» не превращается
    wm_state: Mapped[str | None] = mapped_column(String(24), nullable=True)  # verification_state Яндекса
    wm_method: Mapped[str | None] = mapped_column(String(12), nullable=True)  # verification_type Яндекса
    wm_uin: Mapped[str | None] = mapped_column(String(128), nullable=True)  # код подтверждения (на сайте он публичный)
    wm_fail_reason: Mapped[str | None] = mapped_column(String(60), nullable=True)
    wm_checked_at: Mapped[datetime | None] = _ts(nullable=True)  # когда мы последний раз прочли состояние у Яндекса
    wm_last_call_at: Mapped[datetime | None] = _ts(nullable=True)  # ограничение частоты вызовов Вебмастера
    created_at: Mapped[datetime] = _ts(default=now)
    updated_at: Mapped[datetime] = _ts(default=now)


class Brief(Base):
    """Бриф клиента: один на клиента, полные данные только на сервере в России (docs/ARCHITECTURE.md)."""

    __tablename__ = "brief"
    client_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("client.id", ondelete="CASCADE"), primary_key=True)
    data: Mapped[dict] = mapped_column(JSON().with_variant(JSONB(), "postgresql"), default=dict)
    updated_at: Mapped[datetime] = _ts(default=now)
    updated_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("app_user.id", ondelete="SET NULL"), nullable=True)


class SiteProbe(Base):
    """Последняя проба сайта клиента (Issue #110): одна строка на клиента. Служит и лимитом частоты (probed_at,
    занимается до запроса к сайту), и хранилищем краткого результата, чтобы мастер не перепроверял сайт при
    каждом открытии. host нужен для лимита по домену между клиентами. Полный ответ пробы не хранится."""

    __tablename__ = "site_probe"
    __table_args__ = (Index("ix_site_probe_host", "host"),)
    client_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("client.id", ondelete="CASCADE"), primary_key=True)
    host: Mapped[str] = mapped_column(String(255))
    probed_at: Mapped[datetime] = _ts(default=now)  # занят слот (до запроса к сайту); после результата обновляется
    result: Mapped[dict | None] = mapped_column(JSON().with_variant(JSONB(), "postgresql"), nullable=True)
    # когда проба, давшая result, закончилась (у копии чужого результата время исходной пробы)
    result_at: Mapped[datetime | None] = _ts(nullable=True)
    # проба идет сейчас: result в строке относится к прежнему адресу и чужим клиентам не отдается
    running: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
