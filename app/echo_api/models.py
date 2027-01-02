"""Таблицы входа и клиентов (миграция 0002). Клиентские таблицы обязаны иметь client_id NOT NULL."""
import uuid
from datetime import UTC, date, datetime

import sqlalchemy as sa
from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    Float,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    LargeBinary,
    SmallInteger,
    String,
    Text,
    UniqueConstraint,
    Uuid,
    false,
    text,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.ext.hybrid import hybrid_property
from sqlalchemy.orm import Mapped, mapped_column

from echo_api.database import Base
from echo_api.domain_names import plain_name


def now() -> datetime:
    return datetime.now(UTC)


def _id():
    return mapped_column(Uuid, primary_key=True, default=uuid.uuid4)


def _ts(**kw):
    return mapped_column(DateTime(timezone=True), **kw)


class PlainName(sa.types.TypeDecorator):
    """Название клиента читается без «https://», «www.» и косой черты, если это адрес сайта (как было введено,
    остается в базе). Один читатель на все списки, подписи, письма и отчеты."""

    impl = String
    cache_ok = True

    def process_result_value(self, value, dialect):
        return None if value is None else plain_name(value)


class Client(Base):
    __tablename__ = "client"
    __table_args__ = (
        CheckConstraint("site_daily_limit BETWEEN 0 AND 2", name="ck_client_site_daily_limit"),
        CheckConstraint("channel_daily_limit BETWEEN 0 AND 2", name="ck_client_channel_daily_limit"),
        CheckConstraint("publishing_paused_role IS NULL OR publishing_paused_role IN ('client', 'admin')",
                        name="ck_client_paused_role"),
        CheckConstraint("status IS NULL OR status IN ('trial', 'active', 'suspended', 'closed', 'deleted')",
                        name="ck_client_status"),
        CheckConstraint("strategy_month_articles IS NULL OR strategy_month_articles BETWEEN 1 AND 60",
                        name="ck_client_strategy_month"),
        CheckConstraint("strategy_month_override IS NULL OR strategy_month_override BETWEEN 1 AND 60",
                        name="ck_client_month_override_range"),
        # исключение целиком или ничего: число, причина и время задаются вместе (миграция 0077, PR #825 З3)
        CheckConstraint("(strategy_month_override IS NULL AND strategy_month_override_reason IS NULL "
                        "AND strategy_month_override_at IS NULL) OR (strategy_month_override IS NOT NULL "
                        "AND strategy_month_override_reason IS NOT NULL "
                        "AND length(btrim(strategy_month_override_reason)) > 0 "
                        "AND strategy_month_override_at IS NOT NULL)", name="ck_client_month_override"),
        CheckConstraint("contact_email = lower(contact_email)", name="ck_client_contact_email_lower"),
    )
    id: Mapped[uuid.UUID] = _id()
    name: Mapped[str] = mapped_column(PlainName(200))
    slug: Mapped[str] = mapped_column(String(64), unique=True)
    created_at: Mapped[datetime] = _ts(default=now)
    # пауза публикаций клиента и пределы в сутки (решения 35, 42; публикатор #95)
    publishing_paused_at: Mapped[datetime | None] = _ts(nullable=True)
    publishing_paused_reason: Mapped[str | None] = mapped_column(String(500), nullable=True)
    publishing_paused_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("app_user.id", ondelete="SET NULL", name="fk_client_paused_by"), nullable=True)
    publishing_paused_role: Mapped[str | None] = mapped_column(String(16), nullable=True)
    site_daily_limit: Mapped[int] = mapped_column(SmallInteger, default=2, server_default="2")
    channel_daily_limit: Mapped[int] = mapped_column(SmallInteger, default=1, server_default="1")
    # статус аккаунта (docs/ADMIN.md, раздел 4а; Issue #93): меняет админ с разделом «finance». NULL: не задан,
    # это не «активен» и не «пробный». Пока только отметка для учета: доступ клиента статус не ограничивает.
    # deleted (миграция 0064, Issue #627): строка стала обезличенной заглушкой после исполнения удаления
    # (echo_api.client_delete); ее ставит только исполнение, экран денег ее не меняет и не снимает.
    status: Mapped[str | None] = mapped_column(String(16), nullable=True)
    status_changed_at: Mapped[datetime | None] = _ts(nullable=True)
    # внутренний проект компании (решение 945, миграция 0092): обслуживается полностью, но не входит в выручку и
    # коммерческие показатели; пакет только free. Ставит и снимает super_admin
    internal: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    # тестовый проект команды (миграция 0130): только метка в списках и вне очереди застоев, работу проекта не меняет
    test: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    # вид этой метки (миграция 0140): training, not_client; NULL: просто «Тест»
    test_tag: Mapped[str | None] = mapped_column(String(16), nullable=True)
    # убран из списка «Клиенты» в архив (миграция 0140); действует по правилу `client_overview.archived_ids`
    archived_at: Mapped[datetime | None] = _ts(nullable=True)
    # скрыт от остальных администраторов (миграция 0143): видит и отмечает только super_admin, правило hidden_projects
    hidden: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    # УСТАРЕЛО с миграции 0077 (PR #825 З3): прежний ручной потолок статей в месяц (Issue #452). Код его больше не
    # читает: потолок берется из тарифа (`service_package.month_cap`), отличие от тарифа это исключение ниже. Пишется
    # только зеркалом исключения (strategy_service.set_month) для отката релиза; стирается при удалении данных клиента.
    strategy_month_articles: Mapped[int | None] = mapped_column(SmallInteger, nullable=True)
    # исключение из тарифа: потолок статей в месяц, отличный от тарифа (1-60), всегда с причиной (миграция 0077).
    # Потолок, а не цель: план месяца бывает короче (решение 34, «объем месяца не цель»). NULL: исключения нет.
    strategy_month_override: Mapped[int | None] = mapped_column(SmallInteger, nullable=True)
    strategy_month_override_reason: Mapped[str | None] = mapped_column(String(500), nullable=True)
    strategy_month_override_at: Mapped[datetime | None] = _ts(nullable=True)
    # перенесенное миграцией 0077 ручное число (причина «задано вручную до тарифов»): действует, пока нет начавшегося
    # пакета, как прежнее ручное число (решение 145), и уступает тарифу, когда пакет начался; исключение, заданное
    # админом сейчас, всегда сильнее тарифа и это поле сбрасывает
    strategy_month_override_legacy: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    strategy_month_override_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("app_user.id", ondelete="SET NULL", name="fk_client_month_override_by"), nullable=True)
    # сайт отключен владельцем проекта (решение 917, миграция 0086): обратимая пауза всей работы по клиенту
    # (service_hold.SITE_OFF, полная ступень). Данные и доступы сохраняются; включает владелец одной кнопкой.
    site_off_at: Mapped[datetime | None] = _ts(nullable=True)
    site_off_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("app_user.id", ondelete="SET NULL", name="fk_client_site_off_by"), nullable=True)
    # контакт для связи по клиенту (миграция 0093, echo_api.client_contacts): имя, почта, телефон. Задает админ с
    # разделом «Клиенты» (перенос из приглашения отложен, решение 949). Контактная почта не способ входа
    # и не подтверждается.
    contact_name: Mapped[str | None] = mapped_column(String(200), nullable=True)
    contact_email: Mapped[str | None] = mapped_column(String(254), nullable=True)
    contact_phone: Mapped[str | None] = mapped_column(String(32), nullable=True)
    contact_updated_at: Mapped[datetime | None] = _ts(nullable=True)
    contact_updated_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("app_user.id", ondelete="SET NULL", name="fk_client_contact_updated_by"), nullable=True)
    # сотрудник, который привел клиента (миграция 0147). Только отметка: прав не дает, передача проекта ее не меняет
    referred_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("app_user.id", ondelete="SET NULL", name="fk_client_referred_by"), nullable=True)
    # канал в Дзене со слов владельца проекта (миграция 0149, dzen_routes.py): только адрес, в Дзен не обращаемся
    dzen_url: Mapped[str | None] = mapped_column(String(128), nullable=True)
    # какие соцсети есть, со слов клиента по ссылке: "tg,vk" (0150, access_social.py); пусто: нет, NULL: не спрашивали
    social_chosen: Mapped[str | None] = mapped_column(String(32), nullable=True)


class AppUser(Base):
    """Человек. Таблица называется app_user: user зарезервировано в PostgreSQL."""

    __tablename__ = "app_user"
    __table_args__ = (
        CheckConstraint("platform_role IN ('client', 'admin', 'super_admin')", name="ck_app_user_role"),
        # super_admin ровно один (docs/ADMIN.md, раздел 2, правило 1); миграция 0009
        Index("uq_app_user_one_super_admin", "platform_role", unique=True,
              postgresql_where="platform_role = 'super_admin'"),
        # вход через Яндекс ID или по почте (решение 50, миграция 0011): у человека есть хотя бы один способ
        CheckConstraint("yandex_uid IS NOT NULL OR email IS NOT NULL", name="ck_app_user_identity"),
        CheckConstraint("email = lower(email)", name="ck_app_user_email_lower"),
        CheckConstraint("(yandex_uid IS NULL) = (yandex_login IS NULL)", name="ck_app_user_yandex_pair"),
        CheckConstraint("yandex_email = lower(yandex_email)", name="ck_app_user_yandex_email_lower"),
    )
    id: Mapped[uuid.UUID] = _id()
    yandex_uid: Mapped[str | None] = mapped_column(String(64), unique=True, nullable=True)
    yandex_login: Mapped[str | None] = mapped_column(String(128), nullable=True)
    # подтвержденный кодом из письма адрес; без подтверждения в эту колонку ничего не пишется
    email: Mapped[str | None] = mapped_column(String(254), unique=True, nullable=True)
    email_verified_at: Mapped[datetime | None] = _ts(nullable=True)
    # адрес из Яндекс ID (право login:email, выключатель ECHO_YANDEX_EMAIL, миграция 0093): для связи, не способ входа,
    # без UNIQUE; аккаунты по нему не связываются. Войти по почте можно только после кода (колонка email выше).
    yandex_email: Mapped[str | None] = mapped_column(String(254), nullable=True)
    yandex_email_at: Mapped[datetime | None] = _ts(nullable=True)
    display_name: Mapped[str] = mapped_column(String(200))
    platform_role: Mapped[str] = mapped_column(String(16), default="client", server_default="client")
    created_at: Mapped[datetime] = _ts(default=now)
    last_login_at: Mapped[datetime | None] = _ts(nullable=True)
    disabled_at: Mapped[datetime | None] = _ts(nullable=True)
    # что открывать сотруднику при входе (миграция 0144): ключ из web/src/startPage.ts; null: по открытым разделам
    start_page: Mapped[str | None] = mapped_column(String(32), nullable=True)


class Membership(Base):
    __tablename__ = "membership"
    __table_args__ = (
        CheckConstraint("role IN ('owner', 'member')", name="ck_membership_role"),
        Index("ix_membership_client", "client_id"),
    )
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("app_user.id", ondelete="CASCADE"), primary_key=True)
    client_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("client.id", ondelete="CASCADE"), primary_key=True)
    role: Mapped[str] = mapped_column(String(16))
    # последняя активность человека в кабинете этого клиента (решение 945, миграция 0092): пишет только его собственный
    # запрос к кабинету (api_routes.current), не режим поддержки, не админка и не фоновые процессы
    last_active_at: Mapped[datetime | None] = _ts(nullable=True)
    # письма о том, что нужно действие по проекту (Issue #626, миграция 0111, echo_api.client_mail): выбор самого
    # человека (null: не выбирал, писем нет), когда включил, когда ушло последнее и о чем оно было (ключи пунктов)
    mail_notify: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    mail_notify_at: Mapped[datetime | None] = _ts(nullable=True)
    # отдельное согласие на письма о готовом отчете (Issue #1461, миграция 0124): mail_notify его не дает
    mail_reports: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    mail_reports_at: Mapped[datetime | None] = _ts(nullable=True)
    mail_sent_at: Mapped[datetime | None] = _ts(nullable=True)
    mail_sent_keys: Mapped[list | None] = mapped_column(JSON().with_variant(JSONB(), "postgresql"), nullable=True)


class UserSession(Base):
    """Серверная сессия. В базе только sha256 токена из cookie."""

    __tablename__ = "user_session"
    __table_args__ = (
        Index("ix_user_session_user", "user_id"),
        CheckConstraint("method IN ('yandex', 'email', 'password', 'merge')", name="ck_user_session_method"),
    )
    id: Mapped[uuid.UUID] = _id()
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("app_user.id", ondelete="CASCADE"))
    token_hash: Mapped[bytes] = mapped_column(LargeBinary(32), unique=True)
    created_at: Mapped[datetime] = _ts(default=now)
    last_seen_at: Mapped[datetime] = _ts(default=now)
    expires_at: Mapped[datetime] = _ts()
    # когда в этой сессии последний раз введен код TOTP (Issue #64, миграция 0030). У админа без него админка
    # закрыта; от этого времени идут и 10 минут на смену своих способов входа и приложения (mfa.fresh_until)
    mfa_at: Mapped[datetime | None] = _ts(nullable=True)
    # способ, которым открыт сеанс, и грубое название устройства из User-Agent («Chrome, Windows»): только для списка
    # сеансов в настройках (Issue #889, миграция 0085). Сам User-Agent и IP не храним. null: сеанс открыт до 0084
    method: Mapped[str | None] = mapped_column(String(16), nullable=True)
    device: Mapped[str | None] = mapped_column(String(64), nullable=True)


class UserTotp(Base):
    """Второй фактор входа админа (TOTP, Issue #64, миграция 0030). Одна строка на человека.

    Секрет зашифрован TOKEN_ENC_KEY (AAD: id человека, нельзя перенести в чужую строку). pending_*: новое приложение,
    которое человек еще не подтвердил кодом; прежнее действует до подтверждения. recovery: sha256 неиспользованных
    кодов восстановления, сами коды показываются один раз. failed_count (ошибки подряд, сбрасывает только верный
    код), locked_until и blocked_at: блокировка перебора.
    """

    __tablename__ = "user_totp"
    __table_args__ = (
        CheckConstraint("(secret_enc IS NULL) = (confirmed_at IS NULL)", name="ck_user_totp_confirmed"),
        CheckConstraint("(pending_enc IS NULL) = (pending_at IS NULL)", name="ck_user_totp_pending"),
        CheckConstraint("failed_count >= 0", name="ck_user_totp_failed"),
    )
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("app_user.id", ondelete="CASCADE"), primary_key=True)
    secret_enc: Mapped[bytes | None] = mapped_column(LargeBinary, nullable=True)
    confirmed_at: Mapped[datetime | None] = _ts(nullable=True)
    last_step: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    pending_enc: Mapped[bytes | None] = mapped_column(LargeBinary, nullable=True)
    pending_at: Mapped[datetime | None] = _ts(nullable=True)
    recovery: Mapped[list] = mapped_column(JSONB, default=list, server_default=text("'[]'::jsonb"))
    failed_count: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    locked_until: Mapped[datetime | None] = _ts(nullable=True)
    # HARD_LIMIT неверных кодов подряд: ввод закрыт до сброса приложения (mfa.py)
    blocked_at: Mapped[datetime | None] = _ts(nullable=True)
    created_at: Mapped[datetime] = _ts(default=now)
    updated_at: Mapped[datetime] = _ts(default=now, onupdate=now)


class UserPassword(Base):
    """Постоянный пароль для входа по почте (Issue #889, миграция 0085). Одна строка на человека, только при
    подтвержденной почте. hash_enc: строка argon2id (PHC) зашифрована TOKEN_ENC_KEY (AAD: id человека): утекшая база
    без ключа не дает перебирать пароли. Строка уходит вместе с человеком (слияние, удаление): пароль не переносится."""

    __tablename__ = "user_password"
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("app_user.id", ondelete="CASCADE"), primary_key=True)
    hash_enc: Mapped[bytes] = mapped_column(LargeBinary)
    set_at: Mapped[datetime] = _ts(default=now)


class PasswordAttempt(Base):
    """Неверная попытка пароля (Issue #889): для пределов на адрес и IP. Адреса и IP нет, только HMAC (16 байт,
    ключ OAUTH_STATE_KEY). Строки считаются одинаково для адреса с аккаунтом и без него: предел не выдает аккаунт.
    Старше суток удаляются при попытках."""

    __tablename__ = "password_attempt"
    __table_args__ = (
        Index("ix_password_attempt_email_at", "email_mac", "created_at"),
        Index("ix_password_attempt_ip_at", "ip_hash", "created_at"),
    )
    id: Mapped[uuid.UUID] = _id()
    email_mac: Mapped[bytes] = mapped_column(LargeBinary(16))
    ip_hash: Mapped[bytes] = mapped_column(LargeBinary(16))
    created_at: Mapped[datetime] = _ts(default=now)


class SupportSession(Base):
    """Режим «поддержка» (Issue #90): админ смотрит кабинет клиента только на чтение, ограниченное время. В базе только
    sha256 токена из cookie echo_support. Одна незавершенная сессия на админа (частичный уникальный индекс)."""

    __tablename__ = "support_session"
    __table_args__ = (
        Index("ix_support_session_admin", "admin_user_id"),
        Index("ux_support_session_active", "admin_user_id", unique=True, postgresql_where=text("ended_at IS NULL")),
    )
    id: Mapped[uuid.UUID] = _id()
    admin_user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("app_user.id", ondelete="CASCADE"))
    client_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("client.id", ondelete="CASCADE"))
    token_hash: Mapped[bytes] = mapped_column(LargeBinary(32), unique=True)
    reason: Mapped[str] = mapped_column(String(500))  # причина входа обязательна (решение 31)
    created_at: Mapped[datetime] = _ts(default=now)
    expires_at: Mapped[datetime] = _ts()
    ended_at: Mapped[datetime | None] = _ts(nullable=True)


class OAuthNonce(Base):
    """Использованные nonce входа через Яндекс. Строку пишет только callback после проверки state: INSERT, конфликт
    ключа значит повтор. /start в эту таблицу не пишет (иначе поток запросов закрыл бы вход)."""

    __tablename__ = "oauth_nonce"
    nonce: Mapped[str] = mapped_column(String(64), primary_key=True)
    expires_at: Mapped[datetime] = _ts()


class EmailChallenge(Base):
    """Код из письма для входа (purpose login) или привязки почты к аккаунту (purpose link), решение 50.

    В базе только HMAC кода (ключ OAUTH_STATE_KEY, с id строки) и sha256 cookie потока: код вводится в том же
    браузере, где запрошен. Строка одноразовая (used_at), попыток не больше email_auth.MAX_ATTEMPTS. Строки старше
    суток удаляются при запросах.
    ip_hash и email нужны только для лимитов частоты.
    """

    __tablename__ = "email_challenge"
    __table_args__ = (
        CheckConstraint("purpose IN ('login', 'link')", name="ck_email_challenge_purpose"),
        CheckConstraint("(purpose = 'link') = (user_id IS NOT NULL)", name="ck_email_challenge_link_user"),
        Index("ix_email_challenge_email_at", "email", "created_at"),
        Index("ix_email_challenge_ip_at", "ip_hash", "created_at"),
    )
    id: Mapped[uuid.UUID] = _id()
    purpose: Mapped[str] = mapped_column(String(8))
    email: Mapped[str] = mapped_column(String(254))
    user_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("app_user.id", ondelete="CASCADE"), nullable=True)
    flow_hash: Mapped[bytes] = mapped_column(LargeBinary(32), unique=True)
    code_hash: Mapped[bytes] = mapped_column(LargeBinary(32))
    consent_version: Mapped[str | None] = mapped_column(String(32), nullable=True)
    ip_hash: Mapped[bytes] = mapped_column(LargeBinary(16))
    attempts: Mapped[int] = mapped_column(SmallInteger, default=0, server_default="0")
    # письмо с кодом уходит (адрес допущен); потолок службы считает только такие строки
    mailed: Mapped[bool] = mapped_column(Boolean, default=True, server_default="true")
    created_at: Mapped[datetime] = _ts(default=now)
    expires_at: Mapped[datetime] = _ts()
    used_at: Mapped[datetime | None] = _ts(nullable=True)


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
    # подключено человеком по ссылке (решение 1241): доступ ограничен ресурсами этого домена; NULL = обычное подключение
    delegated_domain: Mapped[str | None] = mapped_column(String(255), nullable=True)
    # когда он же разрешил добавить в своем аккаунте сайт в Вебмастер; NULL = не разрешал
    write_consent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    scopes: Mapped[str] = mapped_column(String(500), default="")
    access_token_enc: Mapped[bytes | None] = mapped_column(LargeBinary, nullable=True)
    refresh_token_enc: Mapped[bytes | None] = mapped_column(LargeBinary, nullable=True)
    expires_at: Mapped[datetime | None] = _ts(nullable=True)
    status: Mapped[str] = mapped_column(String(16))
    created_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("app_user.id", ondelete="SET NULL"), nullable=True)
    created_at: Mapped[datetime] = _ts(default=now)
    updated_at: Mapped[datetime] = _ts(default=now)
    revoked_at: Mapped[datetime | None] = _ts(nullable=True)
    # когда начата попытка, давшая этот доступ, или когда его отключили (решение 1428): более ранняя попытка его уже
    # не меняет. Он же версия подключения для кабинета (shown_version). NULL: подключено до 0117
    attempt_at: Mapped[datetime | None] = _ts(nullable=True)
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
        UniqueConstraint("id", "client_id", name="uq_site_id_client"),  # ключ правки сайта (0041) и стратегии (#452)
        CheckConstraint("engine IN ('wordpress', 'tilda', 'bitrix', 'other', 'unknown', 'static')",
                        name="ck_site_engine"),
        CheckConstraint(
            "wm_state IS NULL OR wm_state IN "
            "('NONE', 'IN_PROGRESS', 'VERIFIED', 'VERIFICATION_FAILED', 'INTERNAL_ERROR')",
            name="ck_site_wm_state",
        ),
        CheckConstraint("blog_place IS NULL OR blog_place IN ('path', 'subdomain', 'none')", name="ck_site_blog_place"),
        # адрес раздела есть ровно у ответа path (решение 768): path без адреса кабинет показать не может
        CheckConstraint("(blog_url IS NOT NULL) = (blog_place IS NOT NULL AND blog_place = 'path')",
                        name="ck_site_blog_url_path"),
        # подключение Тильды (Issue #807, миграция 0075): проект и адрес потока вместе или ни одного
        CheckConstraint("(tilda_project_id IS NULL) = (tilda_feed_url IS NULL) AND "
                        "(tilda_project_id IS NULL OR tilda_project_id ~ '^[1-9][0-9]{0,11}$')", name="ck_site_tilda"),
        UniqueConstraint("tilda_project_id", name="uq_site_tilda_project"),  # один проект Тильды у одного клиента
        CheckConstraint("publish_handoff IS NULL OR publish_handoff IN ('agent', 'developer', 'later')",
                        name="ck_site_publish_handoff"),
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
    # Google (Issue #332, миграция 0040): выбранный сайт Search Console (sc-domain:имя или адрес-префикс) и ресурс GA4
    gsc_site_url: Mapped[str | None] = mapped_column(String(300), nullable=True)
    ga4_property_id: Mapped[str | None] = mapped_column(String(20), nullable=True)
    # цели Метрики, которые клиент считает заявками (Issue #603, решение 138 предв., миграция 0051): номера целей и
    # счетчик, для которого выбор сделан. Выбор действует, только пока lead_goals_counter = metrika_counter_id;
    # NULL или пустой список = «цели заявок не выбраны» (не сумма всех целей и не ноль)
    lead_goal_ids: Mapped[list | None] = mapped_column(JSON().with_variant(JSONB(), "postgresql"), nullable=True)
    lead_goals_counter: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    # набор взял сервер (Issue #2005, миграция 0191): отпечаток этого набора или причина, почему брать нечего
    # (no_goals, unclear); NULL = выбирал человек или цели еще не смотрели (lead_goals.state)
    lead_goals_auto: Mapped[str | None] = mapped_column(String(16), nullable=True)
    # где у клиента выходят статьи, по его ответу в шаге «Как будут выходить статьи» (решение 768, миграция 0069):
    # path = раздел основного сайта (blog_url, например https://lida-ai.ru/blog/), subdomain = блог на поддомене,
    # который ведем мы (ClientBlog), none = блога нет. NULL = клиент еще не ответил: поддомен по умолчанию
    # не предлагается
    blog_place: Mapped[str | None] = mapped_column(String(12), nullable=True)
    blog_url: Mapped[str | None] = mapped_column(String(300), nullable=True)
    # публикатор Тильды (Issue #807, миграция 0075): номер проекта и адрес потока в админке Тильды. Задает только админ
    # Echo AI после проверки, что наша учетка соавтора видит проект клиента; NULL у обоих = канала Тильды нет. Публичный
    # адрес блога на Тильде это blog_url (ответ клиента «В разделе моего сайта»)
    tilda_project_id: Mapped[str | None] = mapped_column(String(12), nullable=True)
    tilda_feed_url: Mapped[str | None] = mapped_column(String(300), nullable=True)
    # кому клиент передал подключение автоматической публикации (миграция 0079): agent (ИИ-агент клиента), developer
    # (разработчик), later (позже); NULL = не передавал. Подключением это не считается: статус дает publish_connection
    publish_handoff: Mapped[str | None] = mapped_column(String(12), nullable=True)
    publish_handoff_at: Mapped[datetime | None] = _ts(nullable=True)
    created_at: Mapped[datetime] = _ts(default=now)
    updated_at: Mapped[datetime] = _ts(default=now)


class ClientBlog(Base):
    """Блог клиента на его поддомене (Issue #323, решение 90, docs/CLIENT-BLOG.md). Одна строка на клиента.

    host вводит клиент в кабинете, но имя работает, только когда клиент подтвердил владение доменом TXT-записью
    с токеном verify_token (verified_at). Без ПДн: имя поддомена, описание блога и номер счетчика Метрики публичны.
    dns_status NULL = «нет данных» (проверки не было или резолверы не ответили), а не «все в порядке».
    """

    __tablename__ = "client_blog"
    __table_args__ = (
        UniqueConstraint("client_id", name="uq_client_blog_client"),
        CheckConstraint("host = lower(host)", name="ck_client_blog_host_lower"),
        CheckConstraint("dns_status IS NULL OR dns_status IN ('ok', 'problem')", name="ck_client_blog_dns_status"),
        CheckConstraint("verify_method IS NULL OR verify_method IN ('txt', 'cname')",
                        name="ck_client_blog_verify_method"),
        # одно подтвержденное имя = один клиент; неподтвержденные заявки на одно имя не мешают друг другу и владельцу
        Index("ux_client_blog_verified_host", "host", unique=True, postgresql_where=text("verified_at IS NOT NULL")),
        Index("ix_client_blog_host", "host"),
    )
    id: Mapped[uuid.UUID] = _id()
    client_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("client.id", ondelete="CASCADE"))
    host: Mapped[str] = mapped_column(String(253))
    enabled: Mapped[bool] = mapped_column(Boolean, default=True, server_default=text("true"))
    description: Mapped[str] = mapped_column(String(160), default="", server_default="")
    metrika_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    indexable: Mapped[bool] = mapped_column(Boolean, default=True, server_default=text("true"))
    verify_token: Mapped[str] = mapped_column(String(32))
    verified_at: Mapped[datetime | None] = _ts(nullable=True)
    # путь подтверждения (txt или cname); пусто у подтвержденных до решения 129
    verify_method: Mapped[str | None] = mapped_column(String(8), nullable=True)
    dns_status: Mapped[str | None] = mapped_column(String(8), nullable=True)
    dns_problems: Mapped[list | None] = mapped_column(JSON().with_variant(JSONB(), "postgresql"), nullable=True)
    dns_checked_at: Mapped[datetime | None] = _ts(nullable=True)
    # ключ IndexNow этого имени (Issue #39, решение 128, миграция 0046): по протоколу публичный, файл {ключ}.txt лежит в
    # корне блога; NULL = еще не выдан (выдает запись настроек и уведомитель). Смена имени блога меняет ключ.
    indexnow_key: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_at: Mapped[datetime] = _ts(default=now)
    updated_at: Mapped[datetime] = _ts(default=now)


REPO_REASONS = ("token_invalid", "repo_not_found", "archived", "contents_unreadable", "pulls_unreadable",
                "forbidden", "network", "unexpected", "format", "client", "site_changed", "repo_moved",
                # доступ через GitHub App (этап 5, github_app.PERMANENT): установку удалили, репозиторий убрали,
                # установку приостановили
                "app_removed", "app_repo_removed", "app_suspended",
                # репозиторий продукта Echo AI (gh_guard, решение 895 (1), миграция 0089)
                "repo_protected", "repo_not_allowed")


class RepoAccess(Base):
    """Доступ клиента к git-репозиторию сайта (канал «репозиторий сайта», решение 131, docs/SITE-REPO.md): fine-grained
    token GitHub на один репозиторий, только зашифрованным (crypto.py, TOKEN_ENC_KEY, в AAD клиент, провайдер и
    репозиторий), и формат файла статьи. Один на клиента. Отключенный доступ хранит только статус и причину: токен,
    маска и репозиторий стираются."""

    __tablename__ = "repo_access"
    __table_args__ = (
        UniqueConstraint("client_id", name="uq_repo_access_client"),
        CheckConstraint("provider IN ('github')", name="ck_repo_access_provider"),
        CheckConstraint("status IN ('active', 'needs_action', 'revoked')", name="ck_repo_access_status"),
        CheckConstraint("method IN ('token', 'app')", name="ck_repo_access_method"),
        # один репозиторий GitHub у одного клиента Echo AI (через приложение, решение 819); у отключенных номер стерт
        Index("uq_repo_access_repository", "repository_id", unique=True,
              postgresql_where=text("repository_id IS NOT NULL")),
        # token: ключ клиента (зашифрован, маска); app: установка GitHub App Echo AI (номера, секрета на клиента нет)
        CheckConstraint(
            "(status = 'revoked' AND token_enc IS NULL AND token_last4 IS NULL AND repo IS NULL "
            "AND installation_id IS NULL AND repository_id IS NULL) OR "
            "(status <> 'revoked' AND repo IS NOT NULL AND consented_at IS NOT NULL AND ("
            "(method = 'token' AND token_enc IS NOT NULL AND token_last4 IS NOT NULL "
            "AND installation_id IS NULL AND repository_id IS NULL) OR "
            "(method = 'app' AND token_enc IS NULL AND token_last4 IS NULL "
            "AND installation_id IS NOT NULL AND repository_id IS NOT NULL)))",
            name="ck_repo_access_secret",
        ),
        # согласие на автослияние (Issue #755): время и версия текста вместе; у отключенного доступа его нет
        CheckConstraint("(auto_merge_at IS NULL) = (auto_merge_version IS NULL) AND "
                        "(status <> 'revoked' OR auto_merge_at IS NULL)", name="ck_repo_access_auto_merge"),
        CheckConstraint("reason IS NULL OR reason IN (%s)" % ", ".join("'%s'" % r for r in REPO_REASONS),
                        name="ck_repo_access_reason"),
        # решение 895 (4), миграция 0099: откуда подтвержденный формат и последнее предложение сервера
        CheckConstraint("format_source IS NULL OR format_source IN ('contract', 'detect', 'admin')",
                        name="ck_repo_access_format_source"),
        CheckConstraint("(format_proposal IS NULL) = (format_proposed_at IS NULL)",
                        name="ck_repo_access_format_proposal"),
    )
    id: Mapped[uuid.UUID] = _id()
    client_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("client.id", ondelete="CASCADE"))
    provider: Mapped[str] = mapped_column(String(16), default="github", server_default="github")
    # способ доступа: token (ключ клиента, этапы 2-4) или app (установка GitHub App Echo AI, этап 5, Issue #757)
    method: Mapped[str] = mapped_column(String(8), default="token", server_default="token")
    installation_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)  # номер установки приложения
    repository_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)  # номер репозитория (ключ на один)
    repo: Mapped[str | None] = mapped_column(String(141), nullable=True)  # owner/name
    base_branch: Mapped[str | None] = mapped_column(String(100), nullable=True)  # ветка по умолчанию при проверке
    token_enc: Mapped[bytes | None] = mapped_column(LargeBinary, nullable=True)
    token_last4: Mapped[str | None] = mapped_column(String(4), nullable=True)
    token_expires_at: Mapped[datetime | None] = _ts(nullable=True)  # из заголовка ответа GitHub; пусто: срока нет
    format: Mapped[dict | None] = mapped_column(JSON().with_variant(JSONB(), "postgresql"), nullable=True)
    format_confirmed_at: Mapped[datetime | None] = _ts(nullable=True)  # формат подтвержден (админ или владелец клиента)
    # contract или detect: владелец клиента подтвердил предложение этого источника; admin: сохранил админ (0099)
    format_source: Mapped[str | None] = mapped_column(String(16), nullable=True)
    # последнее предложение сервера (repo_suggest.propose): формат, предупреждения, сведения, источник, уверенность
    format_proposal: Mapped[dict | None] = mapped_column(  # None это NULL, а не JSON null (CHECK вместе со временем)
        JSON(none_as_null=True).with_variant(JSONB(none_as_null=True), "postgresql"), nullable=True)
    format_proposed_at: Mapped[datetime | None] = _ts(nullable=True)
    status: Mapped[str] = mapped_column(String(16))
    reason: Mapped[str | None] = mapped_column(String(32), nullable=True)
    consented_at: Mapped[datetime | None] = _ts(nullable=True)
    created_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("app_user.id", ondelete="SET NULL"), nullable=True)
    created_at: Mapped[datetime] = _ts(default=now)
    updated_at: Mapped[datetime] = _ts(default=now)
    checked_at: Mapped[datetime | None] = _ts(nullable=True)
    last_check_at: Mapped[datetime | None] = _ts(nullable=True)  # ограничение частоты обращений к GitHub
    # номера попыток (echo_api.attempts): выданный последним, последнего изменения доступа, последнего итога проверки
    attempt_seq: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    changed_seq: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    checked_seq: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    revoked_at: Mapped[datetime | None] = _ts(nullable=True)
    # согласие клиента «сливать статьи автоматически» (Issue #755): когда и с какой версией текста; пусто = выключено
    auto_merge_at: Mapped[datetime | None] = _ts(nullable=True)
    auto_merge_version: Mapped[str | None] = mapped_column(String(32), nullable=True)
    # дойдет ли правка страницы до сайта (repo_reach, Issue #1584, миграция 0125): итог и время последней попытки
    reach: Mapped[dict | None] = mapped_column(
        JSON(none_as_null=True).with_variant(JSONB(none_as_null=True), "postgresql"), nullable=True)
    reach_at: Mapped[datetime | None] = _ts(nullable=True)


class RepoBlobApproval(Base):
    """Решение человека по файлу репозитория статей, который выкладываем сами (блог echo-ai.tech из `echo-ai-blog`,
    решение 895, docs/SITE-REPO-ISOLATION.md, раздел 3, часть 5; миграция 0095). Выкладка берет файл вершины, только
    если его blob SHA совпал с нашей публикацией или одобрен человеком; удаление, только если наша статья снята или
    удаление одобрено. Остальное держится, а сюда пишется строка `pending` (очередь «Ждет решения»).

    Строка = переход файла path от выложенной версии base_sha (пусто: файла на сайте нет) к версии вершины blob_sha
    (пусто: удаление). Одобрение действует только на этот переход: удаление одобрено для удаляемой версии, а не для
    пути навсегда; старая одобренная правка не возвращается поверх более новой выложенной версии (приемка «сломай»
    PR 981, Ж1, Ж2). state: pending (ждет), approved (выходит), rejected (держится, в pending не возвращается). Номер
    репозитория, а не имя: переименование не переносит решения на чужой репозиторий."""

    __tablename__ = "repo_blob_approval"
    __table_args__ = (
        UniqueConstraint("repository_id", "path", "base_sha", "blob_sha", name="uq_repo_blob_approval"),
        CheckConstraint("state IN ('pending', 'approved', 'rejected')", name="ck_repo_blob_approval_state"),
        CheckConstraint("length(blob_sha) IN (0, 40) AND length(base_sha) IN (0, 40) AND base_sha <> blob_sha",
                        name="ck_repo_blob_approval_blob"),
        CheckConstraint("(state = 'pending') = (decided_at IS NULL)", name="ck_repo_blob_approval_decided"),
        Index("ix_repo_blob_approval_client", "client_id", "state"),
    )
    id: Mapped[uuid.UUID] = _id()
    client_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("client.id", ondelete="CASCADE"))
    repository_id: Mapped[int] = mapped_column(BigInteger)
    path: Mapped[str] = mapped_column(String(200))
    base_sha: Mapped[str] = mapped_column(String(40), default="", server_default="")
    blob_sha: Mapped[str] = mapped_column(String(40), default="", server_default="")
    state: Mapped[str] = mapped_column(String(16), default="pending", server_default="pending")
    first_seen_at: Mapped[datetime] = _ts(default=now)
    last_seen_at: Mapped[datetime] = _ts(default=now)
    decided_at: Mapped[datetime | None] = _ts(nullable=True)
    decided_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("app_user.id", ondelete="SET NULL"), nullable=True)


TG_REASONS = ("token_invalid", "channel_not_found", "not_channel", "bot_not_admin", "no_post_right", "network",
              "unexpected", "client", "bot_removed", "channel_released", "bot_changed")


class TgChannel(Base):
    """Telegram-канал клиента, куда публикует общий бот Echo AI (Issue #109, docs/TELEGRAM.md, раздел «Канал клиента»):
    числовой id канала, владение которым клиент доказал одноразовым кодом. Один на клиента, один канал у одного клиента.
    Токена здесь нет: бот платформы хранится в platform_secret. Отключенный доступ хранит только статус и причину.
    Подключение в работе: code_sha256 (код выдан, ждем пост в канале) или found_* (код пришел из канала, ждем
    подтверждения владельца); code_expires_at срок и того, и другого. Действующий канал при этом работает дальше."""

    __tablename__ = "tg_channel"
    __table_args__ = (
        UniqueConstraint("client_id", name="uq_tg_channel_client"),
        CheckConstraint("status IN ('active', 'needs_action', 'revoked')", name="ck_tg_channel_status"),
        CheckConstraint(
            "(status = 'revoked') = (chat_id IS NULL) AND "
            "(status <> 'revoked' OR (token_enc IS NULL AND token_last4 IS NULL))",
            name="ck_tg_channel_chat",
        ),
        CheckConstraint(
            "(found_chat_id IS NULL) = (found_at IS NULL) AND (code_sha256 IS NULL OR found_chat_id IS NULL) AND "
            "(code_expires_at IS NULL) = (code_sha256 IS NULL AND found_chat_id IS NULL)",
            name="ck_tg_channel_code",
        ),
        CheckConstraint("reason IS NULL OR reason IN (%s)" % ", ".join("'%s'" % r for r in TG_REASONS),
                        name="ck_tg_channel_reason"),
        # один канал у одного клиента: у отключенного доступа chat_id пуст и индекс его не держит
        Index("ux_tg_channel_chat", "chat_id", unique=True, postgresql_where=text("chat_id IS NOT NULL")),
        Index("ux_tg_channel_code", "code_sha256", unique=True, postgresql_where=text("code_sha256 IS NOT NULL")),
    )
    id: Mapped[uuid.UUID] = _id()
    client_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("client.id", ondelete="CASCADE"))
    # остаток решения 810 (токен бота клиента): код их только стирает, колонки удаляет отдельная миграция после выката
    token_enc: Mapped[bytes | None] = mapped_column(LargeBinary, nullable=True)
    token_last4: Mapped[str | None] = mapped_column(String(4), nullable=True)
    bot_username: Mapped[str | None] = mapped_column(String(64), nullable=True)  # бот, которым подключали
    chat_id: Mapped[str | None] = mapped_column(String(24), nullable=True)  # числовой -100...: имя канала переходит
    chat_username: Mapped[str | None] = mapped_column(String(64), nullable=True)  # публичное имя, если есть
    chat_title: Mapped[str | None] = mapped_column(String(256), nullable=True)
    code_sha256: Mapped[bytes | None] = mapped_column(LargeBinary, nullable=True)  # сам код не хранится
    code_expires_at: Mapped[datetime | None] = _ts(nullable=True)
    found_chat_id: Mapped[str | None] = mapped_column(String(24), nullable=True)
    found_username: Mapped[str | None] = mapped_column(String(64), nullable=True)
    found_title: Mapped[str | None] = mapped_column(String(256), nullable=True)
    found_at: Mapped[datetime | None] = _ts(nullable=True)
    status: Mapped[str] = mapped_column(String(16))
    reason: Mapped[str | None] = mapped_column(String(32), nullable=True)
    created_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("app_user.id", ondelete="SET NULL"), nullable=True)
    created_at: Mapped[datetime] = _ts(default=now)
    updated_at: Mapped[datetime] = _ts(default=now)
    checked_at: Mapped[datetime | None] = _ts(nullable=True)
    last_check_at: Mapped[datetime | None] = _ts(nullable=True)  # ограничение частоты обращений к Telegram
    revoked_at: Mapped[datetime | None] = _ts(nullable=True)


class VkChannelAccess(Base):
    """Сообщество ВКонтакте клиента для анонсов (Issue #1131): ключ сообщества только зашифрованным, в AAD клиент и
    номер сообщества. Одно на клиента, одно сообщество у одного клиента. У отключенного
    доступа только статус и причина."""

    __tablename__ = "vk_channel"
    __table_args__ = (
        UniqueConstraint("client_id", name="uq_vk_channel_client"),
        CheckConstraint("status IN ('active', 'needs_action', 'revoked')", name="ck_vk_channel_status"),
        CheckConstraint("(status = 'revoked') = (group_id IS NULL) AND (status = 'revoked') = (token_enc IS NULL)",
                        name="ck_vk_channel_access"),
        Index("ux_vk_channel_group", "group_id", unique=True, postgresql_where=text("group_id IS NOT NULL")),
    )
    id: Mapped[uuid.UUID] = _id()
    client_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("client.id", ondelete="CASCADE"))
    token_enc: Mapped[bytes | None] = mapped_column(LargeBinary, nullable=True)
    group_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    group_name: Mapped[str | None] = mapped_column(String(256), nullable=True)
    screen_name: Mapped[str | None] = mapped_column(String(64), nullable=True)
    status: Mapped[str] = mapped_column(String(16))
    reason: Mapped[str | None] = mapped_column(String(32), nullable=True)
    created_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("app_user.id", ondelete="SET NULL"), nullable=True)
    created_at: Mapped[datetime] = _ts(default=now)
    updated_at: Mapped[datetime] = _ts(default=now)
    checked_at: Mapped[datetime | None] = _ts(nullable=True)
    last_check_at: Mapped[datetime | None] = _ts(nullable=True)  # ограничение частоты обращений к ВКонтакте
    revoked_at: Mapped[datetime | None] = _ts(nullable=True)


class ThreadsChannelAccess(Base):
    """Профиль Threads клиента для анонсов (Issue #1133, docs/THREADS.md): токен только зашифрованным, в AAD клиент и
    номер профиля. Один на клиента, один профиль у одного клиента. У отключенного только статус и причина."""

    __tablename__ = "threads_channel"
    __table_args__ = (
        UniqueConstraint("client_id", name="uq_threads_channel_client"),
        CheckConstraint("status IN ('active', 'needs_action', 'revoked')", name="ck_threads_channel_status"),
        CheckConstraint("(status = 'revoked') = (user_id IS NULL) AND (status = 'revoked') = (token_enc IS NULL) "
                        "AND (status = 'revoked') = (username IS NULL)", name="ck_threads_channel_access"),
        Index("ux_threads_channel_user", "user_id", unique=True, postgresql_where=text("user_id IS NOT NULL")),
    )
    id: Mapped[uuid.UUID] = _id()
    client_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("client.id", ondelete="CASCADE"))
    token_enc: Mapped[bytes | None] = mapped_column(LargeBinary, nullable=True)
    user_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    username: Mapped[str | None] = mapped_column(String(64), nullable=True)
    expires_at: Mapped[datetime | None] = _ts(nullable=True)  # срок токена, 60 дней от выдачи
    refreshed_at: Mapped[datetime | None] = _ts(nullable=True)  # когда токен выдан или продлен
    status: Mapped[str] = mapped_column(String(16))
    reason: Mapped[str | None] = mapped_column(String(32), nullable=True)
    created_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("app_user.id", ondelete="SET NULL"), nullable=True)
    created_at: Mapped[datetime] = _ts(default=now)
    updated_at: Mapped[datetime] = _ts(default=now)
    checked_at: Mapped[datetime | None] = _ts(nullable=True)
    last_check_at: Mapped[datetime | None] = _ts(nullable=True)  # ограничение частоты обращений к Threads
    revoked_at: Mapped[datetime | None] = _ts(nullable=True)


class WpCredential(Base):
    """Доступ к сайту клиента на WordPress (решение 76): логин и пароль приложения, пароль только зашифрованным
    (crypto.py, TOKEN_ENC_KEY, в AAD клиент, адрес сайта и логин). Один на клиента. Отключенный доступ хранит только
    статус и причину: пароль, логин и адрес стираются."""

    __tablename__ = "wp_credential"
    __table_args__ = (
        UniqueConstraint("client_id", name="uq_wp_credential_client"),
        CheckConstraint("status IN ('active', 'needs_action', 'revoked')", name="ck_wp_credential_status"),
        CheckConstraint(
            "(status = 'revoked' AND app_password_enc IS NULL AND username IS NULL AND site_url IS NULL "
            "AND app_password_uuid IS NULL) OR (status <> 'revoked' AND app_password_enc IS NOT NULL "
            "AND username IS NOT NULL AND site_url IS NOT NULL)",
            name="ck_wp_credential_secret",
        ),
        CheckConstraint("reason IS NULL OR reason IN (%s)" % ", ".join("'%s'" % r for r in (
            "credentials", "not_logged_in", "excessive_rights", "insufficient_rights", "forbidden", "rest_disabled",
            "redirect", "url", "resolve", "tls", "network", "unexpected", "not_app_password", "site_changed",
            "client")), name="ck_wp_credential_reason"),
        CheckConstraint("section_source IS NULL OR section_source IN ('auto', 'manual')",
                        name="ck_wp_credential_section"),
    )
    id: Mapped[uuid.UUID] = _id()
    client_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("client.id", ondelete="CASCADE"))
    site_url: Mapped[str | None] = mapped_column(String(400), nullable=True)  # https://хост[/подкаталог]
    username: Mapped[str | None] = mapped_column(String(60), nullable=True)
    app_password_enc: Mapped[bytes | None] = mapped_column(LargeBinary, nullable=True)
    app_password_uuid: Mapped[str | None] = mapped_column(String(36), nullable=True)  # подтвержден WordPress
    can_reconcile: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    # отметка плагина 1.9.0 разрешает объединять старые статьи и убирать их в корзину (site_retire)
    can_retire: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    status: Mapped[str] = mapped_column(String(16))
    reason: Mapped[str | None] = mapped_column(String(32), nullable=True)
    created_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("app_user.id", ondelete="SET NULL"), nullable=True)
    created_at: Mapped[datetime] = _ts(default=now)
    updated_at: Mapped[datetime] = _ts(default=now)
    checked_at: Mapped[datetime | None] = _ts(nullable=True)  # последняя проверка доступа на сайте
    last_check_at: Mapped[datetime | None] = _ts(nullable=True)  # ограничение частоты обращений к сайту
    # номера попыток (echo_api.attempts): выданный последним, последнего изменения доступа, последнего итога проверки
    attempt_seq: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    changed_seq: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    checked_seq: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    # раздел (рубрика) сайта для статей: source auto (нашли сами, id пуст: не нашли), manual (выбрал сотрудник, id пуст:
    # рубрика по умолчанию), NULL: не выбирали. sections: список с сайта на последней проверке [{id, name, count}]
    section_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    section_name: Mapped[str | None] = mapped_column(String(200), nullable=True)
    section_source: Mapped[str | None] = mapped_column(String(8), nullable=True)
    sections: Mapped[list | None] = mapped_column(JSON(none_as_null=True), nullable=True)
    revoked_at: Mapped[datetime | None] = _ts(nullable=True)

class Brief(Base):
    """Бриф клиента: один на клиента, полные данные только на сервере в России (docs/ARCHITECTURE.md)."""

    __tablename__ = "brief"
    client_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("client.id", ondelete="CASCADE"), primary_key=True)
    data: Mapped[dict] = mapped_column(JSON().with_variant(JSONB(), "postgresql"), default=dict)
    updated_at: Mapped[datetime] = _ts(default=now)
    updated_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("app_user.id", ondelete="SET NULL"), nullable=True)
    # Облачный бриф (Issue #96): владелец просмотрел версию с этим хешем (полный sha256 текста: 12 знаков
    # подбираются) и когда
    # последний раз выгружен файл. Хеш привязывает просмотр к версии: правка поля делает просмотр недействительным.
    approved_sha: Mapped[str | None] = mapped_column(String(64), nullable=True)
    approved_at: Mapped[datetime | None] = _ts(nullable=True)
    approved_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("app_user.id", ondelete="SET NULL"), nullable=True)
    exported_sha: Mapped[str | None] = mapped_column(String(64), nullable=True)
    exported_at: Mapped[datetime | None] = _ts(nullable=True)


class BriefExport(Base):
    """Журнал выгрузки облачного брифа (Issue #371, решение 87, замечание A-DATA-01 аудита): одна строка на выгрузку.

    Что ушло (полный sha256 текста, версия схемы, список выгруженных полей без значений), кому (recipient и путь файла),
    кто разрешил (просмотр: approved_by, approved_at) и кто выгрузил. Выгруженный файл это производная копия брифа вне
    России: copy_deleted_at ставится, когда копию удалили у получателя (файл и история). Как у deletion_request,
    client_ref хранит id клиента текстом, client_id обнуляется с клиентом: запись о неудаленной копии переживает
    удаление клиента. После восстановления базы из копии выгрузки, сделанные позже этой копии, в журнале теряются:
    журнал сверяют с историей content/*/brief-public.md у получателей (Issue #373). Без ПДн: ни текста брифа,
    ни контактов."""

    __tablename__ = "brief_export"
    __table_args__ = (
        CheckConstraint("recipient IN ('ech-content', 'ech')", name="ck_brief_export_recipient"),
        Index("ix_brief_export_client_ref", "client_ref", "exported_at"),
        Index("ix_brief_export_outstanding", "client_ref", postgresql_where=text("copy_deleted_at IS NULL")),
        Index("ix_brief_export_client", "client_id", postgresql_where=text("client_id IS NOT NULL")),
    )
    id: Mapped[uuid.UUID] = _id()
    client_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("client.id", ondelete="SET NULL"), nullable=True)
    client_ref: Mapped[str] = mapped_column(String(64))
    sha: Mapped[str] = mapped_column(String(64))
    schema_version: Mapped[int] = mapped_column(SmallInteger)
    fields: Mapped[list] = mapped_column(JSON().with_variant(JSONB(), "postgresql"))
    recipient: Mapped[str] = mapped_column(String(32))
    path: Mapped[str] = mapped_column(String(200))
    approved_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("app_user.id", ondelete="SET NULL"), nullable=True)
    approved_at: Mapped[datetime | None] = _ts(nullable=True)
    exported_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("app_user.id", ondelete="SET NULL"), nullable=True)
    exported_at: Mapped[datetime] = _ts(default=now)
    copy_deleted_at: Mapped[datetime | None] = _ts(nullable=True)
    copy_deleted_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("app_user.id", ondelete="SET NULL"),
                                                               nullable=True)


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


class SitePlan(Base):
    """Последний план оптимизации сайта клиента (Issue #364, решение 96): одна строка на клиента. Служит и лимитом
    частоты (started_at, занимается до запроса к сайту), и хранилищем готового плана. Сайт только читается. В result
    лежит план без текста страниц и без ответов сайта: пункты, покрытие проверок, итоги. Прежний result остается, пока
    идет новый запуск; результат относится к адресу site_url, если адрес сайта сменился, он помечается устаревшим."""

    __tablename__ = "site_plan"
    __table_args__ = (Index("ix_site_plan_host", "host"),)
    client_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("client.id", ondelete="CASCADE"), primary_key=True)
    host: Mapped[str] = mapped_column(String(255))
    site_url: Mapped[str] = mapped_column(String(255))  # адрес, по которому идет или шел запуск
    started_at: Mapped[datetime] = _ts(default=now)  # слот занят
    finished_at: Mapped[datetime | None] = _ts(nullable=True)  # когда закончился запуск, давший result
    running: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    result: Mapped[dict | None] = mapped_column(JSON().with_variant(JSONB(), "postgresql"), nullable=True)


class SiteIndex(Base):
    """Индекс страниц сайта для стратегии (Issue #624, A9-02, решение 137 предв.): состояние, одна строка на клиента.
    Список адресов (targets) кладет запуск плана оптимизации: адреса карты сайта целиком (первые sitemap_count), затем
    страницы обхода и их ссылки без запроса. Дочитывание (site_index_service) запрашивает адреса без ответа постранично,
    между запусками; ответы лежат в site_index_page. Относится к адресу site_url: смена адреса сайта начинает индекс
    заново. Сайт только читается, текста страниц нет."""

    __tablename__ = "site_index"
    __table_args__ = (
        ForeignKeyConstraint(["site_id", "client_id"], ["site.id", "site.client_id"], ondelete="CASCADE",
                             name="fk_site_index_site"),
        CheckConstraint("sitemap_state IN ('complete', 'partial', 'none')", name="ck_site_index_sitemap"),
    )
    client_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("client.id", ondelete="CASCADE"), primary_key=True)
    site_id: Mapped[uuid.UUID] = mapped_column(Uuid)
    site_url: Mapped[str] = mapped_column(String(255))
    targets: Mapped[list] = mapped_column(JSON().with_variant(JSONB(), "postgresql"))
    sitemap_count: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    sitemap_state: Mapped[str] = mapped_column(String(16))
    targets_cut: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")  # список обрезан пределом
    updated_at: Mapped[datetime] = _ts(default=now)  # когда план оптимизации положил список адресов
    running: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    heartbeat_at: Mapped[datetime | None] = _ts(nullable=True)  # дочитывание идет: отметка после каждой пачки
    finished_at: Mapped[datetime | None] = _ts(nullable=True)  # конец последнего прохода дочитывания
    stop: Mapped[str | None] = mapped_column(String(16), nullable=True)  # почему проход остановился раньше конца
    pass_id: Mapped[str | None] = mapped_column(String(32), nullable=True)  # чей проход идет: чужой проход не пишет


class SiteIndexPage(Base):
    """Ответ сайта по одному адресу индекса (Issue #624): вид ответа, title и h1 страницы, noindex, свои ссылки
    страницы без запроса (links, ими пополняется список) и число своих ссылок, которых не видно (links_lost).
    Без текста страниц."""

    __tablename__ = "site_index_page"
    __table_args__ = (
        ForeignKeyConstraint(["site_id", "client_id"], ["site.id", "site.client_id"], ondelete="CASCADE",
                             name="fk_site_index_page_site"),
        CheckConstraint("kind IN ('page', 'gone', 'file', 'offsite', 'robots', 'unreadable')",
                        name="ck_site_index_page_kind"),
    )
    client_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("client.id", ondelete="CASCADE"), primary_key=True)
    url: Mapped[str] = mapped_column(String(2048), primary_key=True)
    site_id: Mapped[uuid.UUID] = mapped_column(Uuid)
    kind: Mapped[str] = mapped_column(String(16))
    status: Mapped[int | None] = mapped_column(SmallInteger, nullable=True)
    final_url: Mapped[str | None] = mapped_column(String(2048), nullable=True)
    title: Mapped[str | None] = mapped_column(String(300), nullable=True)
    h1: Mapped[str | None] = mapped_column(String(120), nullable=True)
    noindex: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    links: Mapped[list | None] = mapped_column(JSON().with_variant(JSONB(), "postgresql"), nullable=True)
    links_lost: Mapped[int] = mapped_column(SmallInteger, default=0, server_default="0")
    fetched_at: Mapped[datetime] = _ts(default=now)


class CompanyProfileRun(Base):
    """Запуск извлечения сведений о компании с сайта (docs/COMPANY-PROFILE.md, раздел 5.1, решение 935, миграция 0090).
    Хранятся три последних запуска на клиента и хост. Источник не теряется с удалением запуска: элементы черновика и
    предложения хранят снимок источника. Привязан к сайту составным ключом: чужой сайт не сослать (решение 88)."""

    __tablename__ = "company_profile_run"
    __table_args__ = (
        ForeignKeyConstraint(["site_id", "client_id"], ["site.id", "site.client_id"], ondelete="CASCADE",
                             name="fk_company_profile_run_site"),
        UniqueConstraint("id", "client_id", name="uq_company_profile_run_id_client"),  # опора ключа фактов
        CheckConstraint("trigger IN ('site_saved', 'start', 'refresh')", name="ck_company_profile_run_trigger"),
        CheckConstraint("status IN ('queued', 'running', 'done', 'partial', 'unavailable', 'skipped', 'failed')",
                        name="ck_company_profile_run_status"),
        Index("ix_company_profile_run_client", "client_id", "host", "started_at"),
    )
    id: Mapped[uuid.UUID] = _id()
    client_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("client.id", ondelete="CASCADE"))
    site_id: Mapped[uuid.UUID] = mapped_column(Uuid)
    host: Mapped[str] = mapped_column(String(255))  # имя сайта без www в punycode
    trigger: Mapped[str] = mapped_column(String(16))
    requested_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("app_user.id", ondelete="SET NULL"), nullable=True)
    status: Mapped[str] = mapped_column(String(16), default="queued", server_default="queued")
    reason: Mapped[str | None] = mapped_column(String(64), nullable=True)  # код причины, не текст сайта
    pages_planned: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    pages_read: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    facts_count: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    extractor_version: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    # причина -> сколько блоков отбросило извлечение (без текста сайта); NULL: запуск не считал (решение 967, п. 13)
    dropped: Mapped[dict | None] = mapped_column(
        JSON(none_as_null=True).with_variant(JSONB(none_as_null=True), "postgresql"), nullable=True)
    started_at: Mapped[datetime] = _ts(default=now)
    finished_at: Mapped[datetime | None] = _ts(nullable=True)


class CompanyProfileFact(Base):
    """Факт, найденный на странице сайта (раздел 5.2): значение, дословная цитата, страница, правило. Только
    добавление внутри запуска. Без телефонов, почты и имен: такие строки отбрасываются до записи (раздел 4.3)."""

    __tablename__ = "company_profile_fact"
    __table_args__ = (
        ForeignKeyConstraint(["run_id", "client_id"], ["company_profile_run.id", "company_profile_run.client_id"],
                             ondelete="CASCADE", name="fk_company_profile_fact_run"),
        Index("ix_company_profile_fact_run", "client_id", "run_id"),
    )
    id: Mapped[uuid.UUID] = _id()
    run_id: Mapped[uuid.UUID] = mapped_column(Uuid)
    client_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("client.id", ondelete="CASCADE"))
    field: Mapped[str] = mapped_column(String(32))  # поле анкеты
    kind: Mapped[str] = mapped_column(String(24))  # service, price, region, experience, ... (раздел 4.3)
    value: Mapped[str] = mapped_column(String(500))
    quote: Mapped[str] = mapped_column(String(700))  # одна или две цитаты до 300 знаков, через перевод строки
    page_path: Mapped[str] = mapped_column(String(500))  # путь без запроса и якоря
    page_title: Mapped[str | None] = mapped_column(String(200), nullable=True)
    rule: Mapped[str] = mapped_column(String(64))
    sensitive: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    group_key: Mapped[str | None] = mapped_column(String(200), nullable=True)
    captured_at: Mapped[datetime] = _ts(default=now)


class CompanyProfileDraft(Base):
    """Черновик «О компании», одна строка на клиента (раздел 5.3). Анкету (`brief.data`) не трогает: в нее пишет только
    подтверждение клиента. version растет на каждой записи: защита от потери правок из двух вкладок. Смена хоста сайта:
    черновик другого хоста не применяется. Ввод клиента, поэтому при слиянии аккаунтов блокирует слияние."""

    __tablename__ = "company_profile_draft"
    client_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("client.id", ondelete="CASCADE"), primary_key=True)
    host: Mapped[str] = mapped_column(String(255))
    version: Mapped[int] = mapped_column(Integer, default=1, server_default="1")
    # элементы полей: id, text, status, origin, sources (снимок), sensitive, edited, priority, conflict, hidden и
    # added_version (версия черновика, в которой элемент появился или в последний раз изменен системой)
    data: Mapped[dict] = mapped_column(JSON().with_variant(JSONB(), "postgresql"), default=dict)
    answers: Mapped[dict] = mapped_column(JSON().with_variant(JSONB(), "postgresql"), default=dict)
    # значение каждого поля анкеты, от которого строился черновик: проверка конфликта при подтверждении
    base: Mapped[dict] = mapped_column(JSON().with_variant(JSONB(), "postgresql"), default=dict)
    first_opened_at: Mapped[datetime | None] = _ts(nullable=True)
    updated_at: Mapped[datetime] = _ts(default=now)
    updated_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("app_user.id", ondelete="SET NULL"), nullable=True)
    confirmed_at: Mapped[datetime | None] = _ts(nullable=True)
    confirmed_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("app_user.id", ondelete="SET NULL"), nullable=True)


class CompanyProfileChange(Base):
    """Предложение изменения после повторного обхода (раздел 5.4): добавить, заменить или убрать. Хранит снимок
    источника, поэтому от запуска не зависит: run_id без внешнего ключа (запуск может быть удален как старый).
    Решение клиента (принял или отклонил), поэтому при слиянии аккаунтов блокирует слияние."""

    __tablename__ = "company_profile_change"
    __table_args__ = (
        CheckConstraint("action IN ('add', 'replace', 'remove')", name="ck_company_profile_change_action"),
        CheckConstraint("status IN ('pending', 'accepted', 'rejected', 'superseded')",
                        name="ck_company_profile_change_status"),
        Index("ix_company_profile_change_client", "client_id", "status"),
    )
    id: Mapped[uuid.UUID] = _id()
    client_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("client.id", ondelete="CASCADE"))
    run_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, nullable=True)
    field: Mapped[str] = mapped_column(String(32))
    action: Mapped[str] = mapped_column(String(8))
    item_id: Mapped[str | None] = mapped_column(String(64), nullable=True)  # элемент черновика для replace и remove
    old_text: Mapped[str | None] = mapped_column(Text, nullable=True)
    new_text: Mapped[str | None] = mapped_column(Text, nullable=True)
    sources: Mapped[list] = mapped_column(JSON().with_variant(JSONB(), "postgresql"), default=list)
    status: Mapped[str] = mapped_column(String(16), default="pending", server_default="pending")
    created_at: Mapped[datetime] = _ts(default=now)
    decided_at: Mapped[datetime | None] = _ts(nullable=True)
    decided_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("app_user.id", ondelete="SET NULL"), nullable=True)


class CompanyProfileConfirm(Base):
    """Журнал подтверждений (раздел 5.5): кто, когда, какие поля (без значений), sha облачного брифа до и после,
    источники найденных значений (поле -> страница и цитата). Значения полей не дублируются: они в `brief.data`. Запись
    доказательство, поэтому при слиянии аккаунтов блокирует слияние."""

    __tablename__ = "company_profile_confirm"
    __table_args__ = (Index("ix_company_profile_confirm_client", "client_id", "confirmed_at"),)
    id: Mapped[uuid.UUID] = _id()
    client_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("client.id", ondelete="CASCADE"))
    user_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("app_user.id", ondelete="SET NULL"), nullable=True)
    confirmed_at: Mapped[datetime] = _ts(default=now)
    fields: Mapped[list] = mapped_column(JSON().with_variant(JSONB(), "postgresql"), default=list)
    brief_sha_before: Mapped[str | None] = mapped_column(String(64), nullable=True)
    brief_sha_after: Mapped[str | None] = mapped_column(String(64), nullable=True)
    sources: Mapped[dict] = mapped_column(JSON().with_variant(JSONB(), "postgresql"), default=dict)
    answers_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)


class StrategyTopicSet(Base):
    """Набор кандидатов тем стратегии (Issue #452, docs/STRATEGY.md): приходит снаружи (генерация по
    решению 49 или вручную), загружает админ. Только добавление: действует последний набор сайта. Без ПДн: запросы,
    кластеры, активы, спрос с датой. Привязан к клиенту и сайту составным ключом: чужой сайт сослаться не даст."""

    __tablename__ = "strategy_topic_set"
    __table_args__ = (
        ForeignKeyConstraint(["site_id", "client_id"], ["site.id", "site.client_id"], ondelete="CASCADE",
                             name="fk_strategy_topic_set_site"),
        CheckConstraint("source IN ('model', 'manual')", name="ck_strategy_topic_set_source"),
        UniqueConstraint("id", "client_id", name="uq_strategy_topic_set_id_client"),
        Index("ix_strategy_topic_set_site", "site_id", "imported_at"),
    )
    id: Mapped[uuid.UUID] = _id()
    client_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("client.id", ondelete="CASCADE"))
    site_id: Mapped[uuid.UUID] = mapped_column(Uuid)
    site_url: Mapped[str] = mapped_column(String(255))  # адрес сайта на момент загрузки
    source: Mapped[str] = mapped_column(String(8))
    generator: Mapped[str] = mapped_column(String(100), default="")
    sha256: Mapped[str] = mapped_column(String(64))  # хеш проверенного набора (канонический JSON)
    brief_sha: Mapped[str] = mapped_column(String(64))  # полный sha256 облачного брифа, по которому сделан набор
    topics: Mapped[list] = mapped_column(JSON().with_variant(JSONB(), "postgresql"))
    imported_at: Mapped[datetime] = _ts(default=now)
    imported_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("app_user.id", ondelete="SET NULL"), nullable=True)


class Strategy(Base):
    """Версия стратегии продвижения сайта (Issue #452, docs/STRATEGY.md). Собирается сервером без сети из брифа, чисел
    источников, плана оптимизации, набора тем и отклонений клиента. После записи меняется только согласование плана
    месяца, один раз (approved_sha = plan_sha на момент согласования)."""

    __tablename__ = "strategy"
    __table_args__ = (
        ForeignKeyConstraint(["site_id", "client_id"], ["site.id", "site.client_id"], ondelete="CASCADE",
                             name="fk_strategy_site"),
        ForeignKeyConstraint(["topic_set_id", "client_id"], ["strategy_topic_set.id", "strategy_topic_set.client_id"],
                             name="fk_strategy_topic_set"),
        UniqueConstraint("site_id", "version", name="uq_strategy_site_version"),
        CheckConstraint("version >= 1", name="ck_strategy_version"),
        CheckConstraint("(approved_at IS NULL) = (approved_sha IS NULL)", name="ck_strategy_approved_pair"),
        Index("ix_strategy_client_built", "client_id", "built_at"),
    )
    id: Mapped[uuid.UUID] = _id()
    client_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("client.id", ondelete="CASCADE"))
    site_id: Mapped[uuid.UUID] = mapped_column(Uuid)
    site_url: Mapped[str] = mapped_column(String(255))
    version: Mapped[int] = mapped_column(Integer)
    topic_set_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, nullable=True)
    veto_sha: Mapped[str] = mapped_column(String(64))  # хеш набора отклонений на момент сборки (признак «устарела»)
    inputs: Mapped[list] = mapped_column(JSON().with_variant(JSONB(), "postgresql"))
    result: Mapped[dict] = mapped_column(JSON().with_variant(JSONB(), "postgresql"))
    plan_sha: Mapped[str] = mapped_column(String(64))
    built_at: Mapped[datetime] = _ts(default=now)
    built_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("app_user.id", ondelete="SET NULL"), nullable=True)
    approved_at: Mapped[datetime | None] = _ts(nullable=True)
    approved_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("app_user.id", ondelete="SET NULL"), nullable=True)
    approved_sha: Mapped[str | None] = mapped_column(String(64), nullable=True)


class StrategyTopicVeto(Base):
    """Тема, отклоненная клиентом (Issue #452, docs/STRATEGY.md): по ключу темы, а не по версии, поэтому переживает
    пересборку и новый набор тем. Удаление строки возвращает тему; история в журнале действий клиента."""

    __tablename__ = "strategy_topic_veto"
    __table_args__ = (
        ForeignKeyConstraint(["site_id", "client_id"], ["site.id", "site.client_id"], ondelete="CASCADE",
                             name="fk_strategy_topic_veto_site"),
    )
    client_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("client.id", ondelete="CASCADE"), primary_key=True)
    site_id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True)
    topic_key: Mapped[str] = mapped_column(String(200), primary_key=True)
    query: Mapped[str] = mapped_column(String(200))
    reason: Mapped[str] = mapped_column(String(500), default="")
    rejected_at: Mapped[datetime] = _ts(default=now)
    rejected_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("app_user.id", ondelete="SET NULL"), nullable=True)


class StrategyTopicReview(Base):
    """Решение человека Echo AI по теме стратегии (Issue #624, решение 137 предв.): «новая» по теме, на которую правило
    ответило «нужна проверка», или «отказ» с причиной. По ключу темы, как отклонение клиента: переживает пересборку и
    новый набор. Удаление строки возвращает решение правила; история в журнале платформы."""

    __tablename__ = "strategy_topic_review"
    __table_args__ = (
        ForeignKeyConstraint(["site_id", "client_id"], ["site.id", "site.client_id"], ondelete="CASCADE",
                             name="fk_strategy_topic_review_site"),
        CheckConstraint("decision IN ('new', 'refuse')", name="ck_strategy_topic_review_decision"),
    )
    client_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("client.id", ondelete="CASCADE"), primary_key=True)
    site_id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True)
    topic_key: Mapped[str] = mapped_column(String(200), primary_key=True)
    query: Mapped[str] = mapped_column(String(200))
    decision: Mapped[str] = mapped_column(String(8))
    reason: Mapped[str] = mapped_column(String(500), default="")
    decided_at: Mapped[datetime] = _ts(default=now)
    decided_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("app_user.id", ondelete="SET NULL"), nullable=True)


class StrategyTopicYmyl(Base):
    """Категория ymyl, названная человеком Echo AI. Действует по ключу темы и после смены брифа."""

    __tablename__ = "strategy_topic_ymyl"
    __table_args__ = (
        ForeignKeyConstraint(["site_id", "client_id"], ["site.id", "site.client_id"], ondelete="CASCADE",
                             name="fk_strategy_topic_ymyl_site"),
        CheckConstraint("ymyl IN ('нет', 'медицина', 'право', 'финансы', 'безопасность')",
                        name="ck_strategy_topic_ymyl_value"),
    )
    client_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("client.id", ondelete="CASCADE"), primary_key=True)
    site_id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True)
    topic_key: Mapped[str] = mapped_column(String(200), primary_key=True)
    ymyl: Mapped[str] = mapped_column(String(16))
    # облачный бриф плана, при котором категория названа
    brief_sha: Mapped[str] = mapped_column(String(64))
    decided_at: Mapped[datetime] = _ts(default=now)
    decided_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("app_user.id", ondelete="SET NULL"), nullable=True)


class StrategyTopicNote(Base):
    """Комментарий клиента к теме плана месяца без отклонения (приоритет 3 владельца 18.12.2026, миграция 0097).
    По ключу темы, как отклонение: переживает пересборку. Одна строка на тему, повтор заменяет текст; пустой текст
    удаляет строку. План, его хеш и согласование комментарий не меняет; видит его команда Echo AI. История в журнале
    действий клиента (без текста)."""

    __tablename__ = "strategy_topic_note"
    __table_args__ = (
        ForeignKeyConstraint(["site_id", "client_id"], ["site.id", "site.client_id"], ondelete="CASCADE",
                             name="fk_strategy_topic_note_site"),
        CheckConstraint("length(note) BETWEEN 1 AND 1000", name="ck_strategy_topic_note_len"),
    )
    client_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("client.id", ondelete="CASCADE"), primary_key=True)
    site_id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True)
    topic_key: Mapped[str] = mapped_column(String(200), primary_key=True)
    query: Mapped[str] = mapped_column(String(200))
    note: Mapped[str] = mapped_column(String(1000))
    updated_at: Mapped[datetime] = _ts(default=now)
    updated_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("app_user.id", ondelete="SET NULL"), nullable=True)


class StrategyTopicPin(Base):
    """Явная замена темы плана темой из резерва (приоритет 3 владельца 18.12.2026, миграция 0097): тема
    `topic_key` закреплена в плане на место темы `replaces_key` (та отклонена клиентом одновременно, с причиной
    «заменена»).
    `slot`: номер места (с нуля) в плане версии, где стояла замененная тема: сборка вставляет закрепленную тему на это
    место, остальной порядок и потолок статей в месяц остаются. Замена возможна в несогласованном плане, а если планы
    согласует система, то и в согласованном (решение 1267).
    Удаление строки (возврат замененной темы, отклонение закрепленной) снимает закрепление."""

    __tablename__ = "strategy_topic_pin"
    __table_args__ = (
        ForeignKeyConstraint(["site_id", "client_id"], ["site.id", "site.client_id"], ondelete="CASCADE",
                             name="fk_strategy_topic_pin_site"),
        CheckConstraint("slot BETWEEN 0 AND 59", name="ck_strategy_topic_pin_slot"),
    )
    client_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("client.id", ondelete="CASCADE"), primary_key=True)
    site_id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True)
    topic_key: Mapped[str] = mapped_column(String(200), primary_key=True)
    query: Mapped[str] = mapped_column(String(200))
    replaces_key: Mapped[str] = mapped_column(String(200))
    replaces_query: Mapped[str] = mapped_column(String(200))
    slot: Mapped[int] = mapped_column(SmallInteger)
    pinned_at: Mapped[datetime] = _ts(default=now)
    pinned_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("app_user.id", ondelete="SET NULL"), nullable=True)


class SiteEditSetting(Base):
    """Разрешение клиента на безопасную правку своего сайта (Issue #365, решение 109): одна строка на сайт.
    Нет строки или enabled = false: правок и запросов к сайту ради правок нет. Меняет только владелец клиента.
    old_*: старые записи и заголовки слабых (Issue #1590, #1605): версия принятого текста, кто и когда. Пусто или версия
    site_edit.NO_CHOICE: человек не решал, правка включена, если доступ их открывает (отметка в плагине). Версии нет, а
    дата есть: выключил человек, само не включится."""

    __tablename__ = "site_edit_setting"
    __table_args__ = (
        ForeignKeyConstraint(["site_id", "client_id"], ["site.id", "site.client_id"], ondelete="CASCADE",
                             name="fk_site_edit_setting_site"),
    )
    site_id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True)
    client_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("client.id", ondelete="CASCADE"))
    enabled: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    changed_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("app_user.id", ondelete="SET NULL"), nullable=True)
    changed_at: Mapped[datetime] = _ts(default=now)
    old_version: Mapped[str | None] = mapped_column(String(32), nullable=True)
    old_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("app_user.id", ondelete="SET NULL", name="fk_site_edit_setting_old_by"), nullable=True)
    old_at: Mapped[datetime | None] = _ts(nullable=True)


EDIT_STATUSES = ("proposed", "applying", "verified", "failed", "unknown", "stale", "rolling_back", "rolled_back",
                 "rejected", "expired")


class SiteEdit(Base):
    """Одна правка записи на сайте клиента (Issue #365, решение 109): что было, что станет, кто согласовал, итог.
    Поля title и excerpt записи WordPress; только у старой записи: link (внутренняя ссылка в тексте), text (новый
    текст статьи), merge (адрес ведет на другую статью) и trash (запись в корзине). publication_id: запись
    опубликовали мы; пусто: старая запись сайта, ее правит сотрудник по отдельному разрешению (Issue #1590).
    before_* это то, что прочитано с сайта до правки
    (откат пишет его обратно); before_sha связывает согласие клиента с тем состоянием, которое он видел в предпросмотре.
    Одно действие на сайт за раз (частичный уникальный индекс) и одно открытое предложение на запись и поле.
    auto: заголовок меняет page_improve без человека, согласием служит разрешение владельца (site_edit.auto_allowed)."""

    __tablename__ = "site_edit"
    __table_args__ = (
        UniqueConstraint("id", "client_id", name="uq_site_edit_id_client"),
        ForeignKeyConstraint(["publication_id", "client_id"], ["publication.id", "publication.client_id"],
                             name="fk_site_edit_publication_id_client"),
        ForeignKeyConstraint(["site_id", "client_id"], ["site.id", "site.client_id"], ondelete="CASCADE",
                             name="fk_site_edit_site"),
        CheckConstraint("status IN %s" % (EDIT_STATUSES,), name="ck_site_edit_status"),
        CheckConstraint("field IN ('title', 'excerpt', 'link', 'text', 'merge', 'trash')", name="ck_site_edit_field"),
        CheckConstraint("(field = 'link') = (link IS NOT NULL)", name="ck_site_edit_link"),
        CheckConstraint("(field = 'text') = (body IS NOT NULL)", name="ck_site_edit_body"),
        CheckConstraint("(field IN ('merge', 'trash')) = (retire IS NOT NULL)", name="ck_site_edit_retire"),
        CheckConstraint("phase IS NULL OR phase IN ('apply', 'rollback')", name="ck_site_edit_phase"),
        Index("ux_site_edit_active", "site_id", unique=True,
              postgresql_where=text("status IN ('applying', 'rolling_back')")),
        Index("ux_site_edit_open", "site_id", "publication_id", "field", unique=True,
              postgresql_where=text("status = 'proposed'")),
        Index("ux_site_edit_open_old", "site_id", "post_id", "field", unique=True,
              postgresql_where=text("status = 'proposed' AND publication_id IS NULL")),
        Index("ix_site_edit_site_created", "site_id", "created_at"),
        Index("ix_site_edit_publication", "publication_id", postgresql_where=text("publication_id IS NOT NULL")),
    )
    id: Mapped[uuid.UUID] = _id()
    client_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("client.id", ondelete="CASCADE"))
    site_id: Mapped[uuid.UUID] = mapped_column(Uuid)
    publication_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("publication.id"), nullable=True)
    post_id: Mapped[int] = mapped_column(BigInteger)  # номер записи в WordPress
    post_url: Mapped[str] = mapped_column(String(1000))
    field: Mapped[str] = mapped_column(String(12))
    before_value: Mapped[str] = mapped_column(Text)
    after_value: Mapped[str] = mapped_column(Text)
    before_modified: Mapped[str] = mapped_column(String(40))  # modified_gmt записи в предпросмотре
    # хеш всей записи: метка before_modified точна до секунды
    before_state: Mapped[str | None] = mapped_column(String(64), nullable=True)
    before_sha: Mapped[str] = mapped_column(String(64))
    snapshot: Mapped[dict | None] = mapped_column(JSON().with_variant(JSONB(), "postgresql"), nullable=True)
    # ссылка: url, title, style, at (байт текста), words, before, after (вокруг слов), before_sha256, after_sha256
    link: Mapped[dict | None] = mapped_column(
        JSON(none_as_null=True).with_variant(JSONB(none_as_null=True), "postgresql"), nullable=True)
    # новый текст: before и after целиком (прежний нужен для возврата), их хеши, parts (что отправить плагину), dropped,
    # moved. Читается отдельно: в списке правок сотни килобайт текста не нужны
    body: Mapped[dict | None] = mapped_column(
        JSON(none_as_null=True).with_variant(JSONB(none_as_null=True), "postgresql"), nullable=True, deferred=True)
    # статья уходит (site_retire): to, url и title записи, куда поведет адрес (у корзины 0 и пусто), и что сотрудник
    # видел об уходящей: words, headings, visits (из поиска за 28 дней), linked (сколько страниц на нее ссылаются)
    retire: Mapped[dict | None] = mapped_column(
        JSON(none_as_null=True).with_variant(JSONB(none_as_null=True), "postgresql"), nullable=True)
    basis: Mapped[str] = mapped_column(String(40), default="manual")  # пункт плана оптимизации или manual
    auto: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    status: Mapped[str] = mapped_column(String(16), default="proposed")
    phase: Mapped[str | None] = mapped_column(String(10), nullable=True)  # последнее действие на сайте: apply, rollback
    error: Mapped[str | None] = mapped_column(String(40), nullable=True)
    proposed_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("app_user.id", ondelete="SET NULL"), nullable=True)
    approved_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("app_user.id", ondelete="SET NULL"), nullable=True)
    created_at: Mapped[datetime] = _ts(default=now)
    expires_at: Mapped[datetime] = _ts()
    approved_at: Mapped[datetime | None] = _ts(nullable=True)
    applying_at: Mapped[datetime | None] = _ts(nullable=True)  # начало записи на сайт; по нему считается предел в сутки
    verified_at: Mapped[datetime | None] = _ts(nullable=True)
    rolled_back_at: Mapped[datetime | None] = _ts(nullable=True)
    updated_at: Mapped[datetime] = _ts(default=now)


class SiteEditEvent(Base):
    """Журнал безопасной правки (Issue #365): что и когда сделано по сайту. Без паролей, адресов и ответов сайта:
    действие, исход, короткий код и номера. Тексты правки лежат в site_edit. Строки не меняются и не удаляются."""

    __tablename__ = "site_edit_event"
    __table_args__ = (
        ForeignKeyConstraint(["edit_id", "client_id"], ["site_edit.id", "site_edit.client_id"], ondelete="CASCADE",
                             name="fk_site_edit_event_edit_id_client"),
        ForeignKeyConstraint(["site_id", "client_id"], ["site.id", "site.client_id"], ondelete="CASCADE",
                             name="fk_site_edit_event_site"),
        Index("ix_site_edit_event_site", "site_id", "id"),
        Index("ix_site_edit_event_client", "client_id"),
        Index("ix_site_edit_event_edit", "edit_id", postgresql_where=text("edit_id IS NOT NULL")),
    )
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    client_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("client.id", ondelete="CASCADE"))
    site_id: Mapped[uuid.UUID] = mapped_column(Uuid)
    edit_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("site_edit.id", ondelete="CASCADE"), nullable=True)
    at: Mapped[datetime] = _ts(default=now)
    actor_role: Mapped[str] = mapped_column(String(8))  # client, system
    actor_user_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("app_user.id", ondelete="SET NULL"),
                                                             nullable=True)
    action: Mapped[str] = mapped_column(String(32))
    outcome: Mapped[str] = mapped_column(String(16))  # ok, refused, error, sent
    detail: Mapped[dict] = mapped_column(JSON().with_variant(JSONB(), "postgresql"), default=dict)


PAGE_EDIT_STATUSES = ("proposed", "opening", "open", "merged", "verified", "diverged", "closed", "failed", "stale",
                      "rejected", "expired", "rolled_back", "replaced")


class PageEditSetting(Base):
    """Разрешение владельца на правку вышедших страниц через репозиторий сайта (Issue #1359, docs/PAGE-EDIT.md): одна
    строка на сайт. Нет строки или версия page_edit.NO_CHOICE: человек не решал, правка включена, пока подключен
    репозиторий. enabled = false с пустой версией:
    выключил человек, само не включится. Версия вне page_edit.OWNER_VERSIONS: ни предложений, ни PR. changed_by: кто
    разрешил; принятое кнопкой действует для сотрудника и правок без человека, пока он владеет проектом
    (page_edit.staff_allowed, page_edit.auto_allowed)."""

    __tablename__ = "page_edit_setting"
    __table_args__ = (
        ForeignKeyConstraint(["site_id", "client_id"], ["site.id", "site.client_id"], ondelete="CASCADE",
                             name="fk_page_edit_setting_site"),
    )
    site_id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True)
    client_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("client.id", ondelete="CASCADE"))
    enabled: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    version: Mapped[str | None] = mapped_column(String(32), nullable=True)  # версия текста разрешения
    changed_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("app_user.id", ondelete="SET NULL"), nullable=True)
    changed_at: Mapped[datetime] = _ts(default=now)
    # объединение страниц (этап 3, docs/PAGE-MERGE.md): отдельное согласие, оно разрешает убирать страницы
    merge_version: Mapped[str | None] = mapped_column(String(32), nullable=True)  # пусто: выключено
    merge_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("app_user.id", ondelete="SET NULL"), nullable=True)
    merge_at: Mapped[datetime | None] = _ts(nullable=True)
    merge_resumed_at: Mapped[datetime | None] = _ts(nullable=True)  # человек продолжил очередь после сбоя пачки


class PageEdit(Base):
    """Одна правка вышедшей страницы (Issue #1359): что было, что станет, версии файла до и после (blob SHA), PR и итог
    на живой странице. Правка это заголовок с описанием или внутренняя ссылка в тексте (links). Файла здесь нет:
    before_tokens хранит прежнюю запись двух значений, links вставки и соседние слова, по ним откат возвращает файл байт
    в байт. Откат это отдельная строка kind = rollback."""

    __tablename__ = "page_edit"
    __table_args__ = (
        UniqueConstraint("id", "client_id", name="uq_page_edit_id_client"),
        ForeignKeyConstraint(["rollback_of", "client_id"], ["page_edit.id", "page_edit.client_id"], ondelete="CASCADE",
                             name="fk_page_edit_rollback_of_client"),
        ForeignKeyConstraint(["site_id", "client_id"], ["site.id", "site.client_id"], ondelete="CASCADE",
                             name="fk_page_edit_site"),
        CheckConstraint("status IN %s" % (PAGE_EDIT_STATUSES,), name="ck_page_edit_status"),
        CheckConstraint("kind IN ('edit', 'rollback')", name="ck_page_edit_kind"),
        CheckConstraint("(kind = 'rollback') = (rollback_of IS NOT NULL)", name="ck_page_edit_rollback"),
        # на одну страницу одна незаконченная правка
        Index("ux_page_edit_active", "site_id", "path", unique=True,
              postgresql_where=text("status IN ('proposed', 'opening', 'open')")),
        Index("ix_page_edit_site_created", "site_id", "created_at"),
        Index("ix_page_edit_next", "next_at", postgresql_where=text("next_at IS NOT NULL")),
        Index("ix_page_edit_rollback_of", "rollback_of", postgresql_where=text("rollback_of IS NOT NULL")),
    )
    id: Mapped[uuid.UUID] = _id()
    client_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("client.id", ondelete="CASCADE"))
    site_id: Mapped[uuid.UUID] = mapped_column(Uuid)
    kind: Mapped[str] = mapped_column(String(10), default="edit")
    rollback_of: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("page_edit.id", ondelete="CASCADE"), nullable=True)
    url: Mapped[str] = mapped_column(String(500))
    slug: Mapped[str] = mapped_column(String(150))
    repo: Mapped[str] = mapped_column(String(141))  # репозиторий предпросмотра: в другой правка не уйдет
    path: Mapped[str] = mapped_column(String(600))
    before_title: Mapped[str] = mapped_column(Text)
    after_title: Mapped[str] = mapped_column(Text)
    before_description: Mapped[str | None] = mapped_column(Text, nullable=True)  # пусто: ключа в файле нет
    after_description: Mapped[str | None] = mapped_column(Text, nullable=True)
    before_tokens: Mapped[dict] = mapped_column(JSON().with_variant(JSONB(), "postgresql"))
    after_tokens: Mapped[dict] = mapped_column(JSON().with_variant(JSONB(), "postgresql"))
    # ссылки правки: [{url, title, mode, text, before, after, ops}] (page_edit.propose_link); пусто: правка шапки
    links: Mapped[list | None] = mapped_column(
        JSON(none_as_null=True).with_variant(JSONB(none_as_null=True), "postgresql"), nullable=True)
    before_blob: Mapped[str] = mapped_column(String(40))
    after_blob: Mapped[str] = mapped_column(String(40))
    preview_sha: Mapped[str] = mapped_column(String(64))
    mark: Mapped[str] = mapped_column(String(32))  # случайная метка ветки и коммитов
    pr_number: Mapped[int | None] = mapped_column(Integer, nullable=True)
    status: Mapped[str] = mapped_column(String(16), default="proposed")
    error: Mapped[str | None] = mapped_column(String(40), nullable=True)
    tries: Mapped[int] = mapped_column(SmallInteger, default=0, server_default="0")
    # правку или возврат начал page_improve: согласием служит разрешение владельца (page_edit.auto_allowed)
    auto: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    proposed_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("app_user.id", ondelete="SET NULL"), nullable=True)
    approved_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("app_user.id", ondelete="SET NULL"), nullable=True)
    created_at: Mapped[datetime] = _ts(default=now)
    expires_at: Mapped[datetime] = _ts()
    approved_at: Mapped[datetime | None] = _ts(nullable=True)
    merged_at: Mapped[datetime | None] = _ts(nullable=True)
    verified_at: Mapped[datetime | None] = _ts(nullable=True)
    checked_at: Mapped[datetime | None] = _ts(nullable=True)
    next_at: Mapped[datetime | None] = _ts(nullable=True)  # когда проверить снова; пусто: сами не проверяем
    lease_until: Mapped[datetime | None] = _ts(nullable=True)  # один проход по правке за раз


PAGE_IMPROVE_STATUSES = ("asked", "ready", "applying", "watching", "returning", "done", "stopped")
PAGE_IMPROVE_RESULTS = ("better", "worse", "same", "unknown")


class PageImprove(Base):
    """Улучшение вышедшей страницы без человека (Issue #1605, docs/PAGE-IMPROVE.md): новый заголовок и описание от
    запроса текста до итога по числам поиска. Состояния: asked ждем текст, ready текст есть, applying правка идет на
    сайт (edit_id), watching ждем чисел, returning возвращаем прежнее (back_id), done итог есть, stopped снято
    с причиной (reason). page_text: видимый текст страницы, по которому пишут; стирается, как только
    текст пришел или снят. base: числа Google до правки и страницы сравнения, after: после; вместе с result стираются
    при отключении Google (page_watch_gate.forget). wp: запись сайта на WordPress, ее правка это site_edit_id, а не
    edit_id; возврат идет в той же правке."""

    __tablename__ = "page_improve"
    __table_args__ = (
        ForeignKeyConstraint(["site_edit_id", "client_id"], ["site_edit.id", "site_edit.client_id"],
                             ondelete="SET NULL (site_edit_id)", name="fk_page_improve_site_edit_id_client"),
        ForeignKeyConstraint(["edit_id", "client_id"], ["page_edit.id", "page_edit.client_id"],
                             ondelete="SET NULL (edit_id)", name="fk_page_improve_edit_id_client"),
        ForeignKeyConstraint(["back_id", "client_id"], ["page_edit.id", "page_edit.client_id"],
                             ondelete="SET NULL (back_id)", name="fk_page_improve_back_id_client"),
        ForeignKeyConstraint(["site_id", "client_id"], ["site.id", "site.client_id"], ondelete="CASCADE",
                             name="fk_page_improve_site"),
        CheckConstraint("status IN %s" % (PAGE_IMPROVE_STATUSES,), name="ck_page_improve_status"),
        CheckConstraint("result IS NULL OR result IN %s" % (PAGE_IMPROVE_RESULTS,), name="ck_page_improve_result"),
        CheckConstraint("status NOT IN ('ready', 'applying', 'watching', 'returning', 'done') OR title IS NOT NULL",
                        name="ck_page_improve_title"),
        Index("ux_page_improve_active", "site_id", "url", unique=True,
              postgresql_where=text("status NOT IN ('done', 'stopped')")),
        Index("ix_page_improve_site", "site_id", "asked_at"),
        Index("ix_page_improve_edit", "edit_id", postgresql_where=text("edit_id IS NOT NULL")),
        Index("ix_page_improve_back", "back_id", postgresql_where=text("back_id IS NOT NULL")),
        Index("ix_page_improve_site_edit", "site_edit_id", postgresql_where=text("site_edit_id IS NOT NULL")),
    )
    id: Mapped[uuid.UUID] = _id()
    client_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("client.id", ondelete="CASCADE"))
    site_id: Mapped[uuid.UUID] = mapped_column(Uuid)
    url: Mapped[str] = mapped_column(String(500))
    status: Mapped[str] = mapped_column(String(16), default="asked")
    reason: Mapped[str | None] = mapped_column(String(40), nullable=True)
    file_sha: Mapped[str] = mapped_column(String(40))  # версия файла или записи, для которой пишут текст
    before_title: Mapped[str] = mapped_column(Text)
    before_description: Mapped[str | None] = mapped_column(Text, nullable=True)
    # описание страница берет из файла: его можно менять (page_edit._description_works)
    with_description: Mapped[bool] = mapped_column(Boolean)
    page_text: Mapped[str | None] = mapped_column(Text, nullable=True)
    title: Mapped[str | None] = mapped_column(Text, nullable=True)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    base: Mapped[dict | None] = mapped_column(
        JSON(none_as_null=True).with_variant(JSONB(none_as_null=True), "postgresql"), nullable=True)
    after: Mapped[dict | None] = mapped_column(
        JSON(none_as_null=True).with_variant(JSONB(none_as_null=True), "postgresql"), nullable=True)
    result: Mapped[str | None] = mapped_column(String(8), nullable=True)
    edit_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("page_edit.id", ondelete="SET NULL"), nullable=True)
    back_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("page_edit.id", ondelete="SET NULL"), nullable=True)
    wp: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    site_edit_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("site_edit.id", ondelete="SET NULL", name="fk_page_improve_site_edit"), nullable=True)
    asked_at: Mapped[datetime] = _ts(default=now)
    ready_at: Mapped[datetime | None] = _ts(nullable=True)
    applied_at: Mapped[datetime | None] = _ts(nullable=True)  # страница показала новый заголовок
    ended_at: Mapped[datetime | None] = _ts(nullable=True)
    next_at: Mapped[datetime | None] = _ts(nullable=True)  # раньше этого времени шаг не повторяем


class PageLift(Base):
    """Ссылка, поставленная на страницу с мест 11-30, и что она дала (Issue #2054, echo_api.page_lift, миграция 0199).
    Строка на правку и поисковик. base: место, показы и клики за 28 дней до ссылки и места страниц сравнения; after: то
    же после нее; result пуст, пока ждем чисел. Строки Google удаляются при его отключении (page_watch_gate.forget)."""

    __tablename__ = "page_lift"
    __table_args__ = (
        ForeignKeyConstraint(["edit_id", "client_id"], ["page_edit.id", "page_edit.client_id"], ondelete="CASCADE",
                             name="fk_page_lift_edit"),
        CheckConstraint("engine IN ('google', 'yandex')", name="ck_page_lift_engine"),
        CheckConstraint("result IS NULL OR result IN ('better', 'worse', 'same', 'unknown')",
                        name="ck_page_lift_result"),
        CheckConstraint("(result IS NULL) = (ended_at IS NULL)", name="ck_page_lift_ended"),
        Index("ix_page_lift_client", "client_id"),
    )
    edit_id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True)
    engine: Mapped[str] = mapped_column(String(8), primary_key=True)
    client_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("client.id", ondelete="CASCADE"))
    url: Mapped[str] = mapped_column(String(500))  # страница, на которую ведет ссылка
    placed_at: Mapped[datetime] = _ts()
    base: Mapped[dict] = mapped_column(JSON().with_variant(JSONB(), "postgresql"))
    after: Mapped[dict | None] = mapped_column(
        JSON(none_as_null=True).with_variant(JSONB(none_as_null=True), "postgresql"), nullable=True)
    result: Mapped[str | None] = mapped_column(String(8), nullable=True)
    reason: Mapped[str | None] = mapped_column(String(16), nullable=True)
    ended_at: Mapped[datetime | None] = _ts(nullable=True)


MERGE_ITEM_STATUSES = ("proposed", "queued", "moving", "verified", "returning", "rolled_back", "rejected", "expired",
                       "stale", "failed", "closed")
MERGE_BATCH_STATUSES = ("opening", "open", "merged", "verified", "stale", "failed", "closed", "diverged")


class PageMergeBatch(Base):
    """Пачка объединений страниц: один PR в репозиторий сайта (Issue #1359, этап 3, docs/PAGE-MERGE.md). changes: файлы
    пачки с версиями до и после, по ним сверяется PR перед слиянием. kind rollback возвращает страницы на место."""

    __tablename__ = "page_merge_batch"
    __table_args__ = (
        UniqueConstraint("id", "client_id", name="uq_page_merge_batch_id_client"),
        ForeignKeyConstraint(["site_id", "client_id"], ["site.id", "site.client_id"], ondelete="CASCADE",
                             name="fk_page_merge_batch_site"),
        CheckConstraint("status IN %s" % (MERGE_BATCH_STATUSES,), name="ck_page_merge_batch_status"),
        CheckConstraint("kind IN ('merge', 'rollback')", name="ck_page_merge_batch_kind"),
        # на сайт один запрос пачки за раз: все пачки пишут в один файл переадресаций
        Index("ux_page_merge_batch_active", "site_id", unique=True,
              postgresql_where=text("status IN ('opening', 'open')")),
        Index("ix_page_merge_batch_next", "next_at", postgresql_where=text("next_at IS NOT NULL")),
    )
    id: Mapped[uuid.UUID] = _id()
    client_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("client.id", ondelete="CASCADE"))
    site_id: Mapped[uuid.UUID] = mapped_column(Uuid)
    kind: Mapped[str] = mapped_column(String(10), default="merge")
    repo: Mapped[str] = mapped_column(String(141))
    mark: Mapped[str] = mapped_column(String(32))
    redirects: Mapped[dict | None] = mapped_column(  # {file, kind}: где стоят переадресации этой пачки
        JSON(none_as_null=True).with_variant(JSONB(none_as_null=True), "postgresql"), nullable=True)
    changes: Mapped[list | None] = mapped_column(  # [[путь, blob до, blob после], ...]
        JSON(none_as_null=True).with_variant(JSONB(none_as_null=True), "postgresql"), nullable=True)
    pr_number: Mapped[int | None] = mapped_column(Integer, nullable=True)
    status: Mapped[str] = mapped_column(String(16), default="opening")
    error: Mapped[str | None] = mapped_column(String(40), nullable=True)
    tries: Mapped[int] = mapped_column(SmallInteger, default=0, server_default="0")
    created_at: Mapped[datetime] = _ts(default=now)
    merged_at: Mapped[datetime | None] = _ts(nullable=True)
    finished_at: Mapped[datetime | None] = _ts(nullable=True)
    checked_at: Mapped[datetime | None] = _ts(nullable=True)
    next_at: Mapped[datetime | None] = _ts(nullable=True)
    lease_until: Mapped[datetime | None] = _ts(nullable=True)


class PageMergeItem(Base):
    """Одна слабая страница: куда ее содержание переехало (target_url) или «убрать» (пусто), что согласовал человек и
    чем кончилось. blob: версия файла, для которой дано согласие, по ней же возврат восстанавливает файл байт в байт."""

    __tablename__ = "page_merge_item"
    __table_args__ = (
        ForeignKeyConstraint(["batch_id", "client_id"], ["page_merge_batch.id", "page_merge_batch.client_id"],
                             ondelete="SET NULL (batch_id)", name="fk_page_merge_item_batch_id_client"),
        ForeignKeyConstraint(["rollback_id", "client_id"], ["page_merge_batch.id", "page_merge_batch.client_id"],
                             ondelete="SET NULL (rollback_id)", name="fk_page_merge_item_rollback_id_client"),
        ForeignKeyConstraint(["site_id", "client_id"], ["site.id", "site.client_id"], ondelete="CASCADE",
                             name="fk_page_merge_item_site"),
        CheckConstraint("status IN %s" % (MERGE_ITEM_STATUSES,), name="ck_page_merge_item_status"),
        Index("ux_page_merge_item_active", "site_id", "path", unique=True,
              postgresql_where=text("status IN ('proposed', 'queued', 'moving', 'returning')")),
        Index("ix_page_merge_item_site_status", "site_id", "status"),
        Index("ix_page_merge_item_batch", "batch_id", postgresql_where=text("batch_id IS NOT NULL")),
        Index("ix_page_merge_item_rollback", "rollback_id", postgresql_where=text("rollback_id IS NOT NULL")),
    )
    id: Mapped[uuid.UUID] = _id()
    client_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("client.id", ondelete="CASCADE"))
    site_id: Mapped[uuid.UUID] = mapped_column(Uuid)
    batch_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("page_merge_batch.id", ondelete="SET NULL"),
                                                       nullable=True)
    rollback_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("page_merge_batch.id", ondelete="SET NULL"),
                                                          nullable=True)
    url: Mapped[str] = mapped_column(String(500))
    slug: Mapped[str] = mapped_column(String(150))
    repo: Mapped[str] = mapped_column(String(141))
    path: Mapped[str] = mapped_column(String(600))
    blob: Mapped[str] = mapped_column(String(40))
    title: Mapped[str] = mapped_column(Text)
    target_url: Mapped[str | None] = mapped_column(String(500), nullable=True)
    target_title: Mapped[str | None] = mapped_column(Text, nullable=True)
    section: Mapped[str | None] = mapped_column(Text, nullable=True)  # раздел, который дописываем в сильную страницу
    placed: Mapped[dict | None] = mapped_column(  # {path, piece}: что и куда вставлено, для возврата
        JSON(none_as_null=True).with_variant(JSONB(none_as_null=True), "postgresql"), nullable=True)
    info: Mapped[dict] = mapped_column(JSON().with_variant(JSONB(), "postgresql"))  # подсказки к предпросмотру
    preview_sha: Mapped[str] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(String(16), default="proposed")
    error: Mapped[str | None] = mapped_column(String(40), nullable=True)
    tries: Mapped[int] = mapped_column(SmallInteger, default=0, server_default="0")
    proposed_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("app_user.id", ondelete="SET NULL"), nullable=True)
    approved_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("app_user.id", ondelete="SET NULL"), nullable=True)
    created_at: Mapped[datetime] = _ts(default=now)
    expires_at: Mapped[datetime] = _ts()
    approved_at: Mapped[datetime | None] = _ts(nullable=True)
    verified_at: Mapped[datetime | None] = _ts(nullable=True)


SETUP_STATUSES = ("off", "active", "done", "expired")
SETUP_ACTIONS = ("counter_create", "webmaster_add", "install_blog", "install_wordpress", "install_repo")
SETUP_OP_STATUSES = ("sent", "unknown", "done", "failed", "rolling_back", "rolled_back")


class SiteSetup(Base):
    """Настройка сайта под ключ (Issue #1207, echo_api.site_setup): одна строка на сайт. Согласие владельца на список
    действий для этого хоста, состояние наблюдения и аренда прохода (один проход на сайт за раз). Нет строки или
    status off: сервер ничего не создает, не ставит и сайт ради настройки не читает."""

    __tablename__ = "site_setup"
    __table_args__ = (
        ForeignKeyConstraint(["site_id", "client_id"], ["site.id", "site.client_id"], ondelete="CASCADE",
                             name="fk_site_setup_site"),
        CheckConstraint("status IN %s" % (SETUP_STATUSES,), name="ck_site_setup_status"),
        CheckConstraint("status <> 'active' OR consent_at IS NOT NULL", name="ck_site_setup_consent"),
        CheckConstraint("consent_source IS NULL OR consent_source IN ('owner', 'link')", name="ck_site_setup_source"),
        Index("ix_site_setup_due", "next_at", postgresql_where=text("status = 'active'")),
    )
    site_id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True)
    client_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("client.id", ondelete="CASCADE"))
    host: Mapped[str] = mapped_column(String(253))  # для какого сайта дано согласие (host_of, без www)
    status: Mapped[str] = mapped_column(String(8), default="off", server_default="off")
    consent_at: Mapped[datetime | None] = _ts(nullable=True)
    consent_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("app_user.id", ondelete="SET NULL"), nullable=True)
    consent_version: Mapped[str | None] = mapped_column(String(20), nullable=True)
    consent_source: Mapped[str | None] = mapped_column(String(8), nullable=True)  # owner (кнопка), link (ссылка)
    consent_actions: Mapped[list] = mapped_column(JSON().with_variant(JSONB(), "postgresql"), default=list,
                                                  server_default=text("'[]'::jsonb"))
    # чей аккаунт Яндекса сотрудник подтвердил при доступе по ссылке (site_setup._account_mark, сам номер не хранится)
    account_mark: Mapped[str | None] = mapped_column(String(16), nullable=True)
    # что нужно от человека по итогам последнего прохода: [{"code": ..., подробности без текста}]
    needs: Mapped[list] = mapped_column(JSON().with_variant(JSONB(), "postgresql"), default=list,
                                        server_default=text("'[]'::jsonb"))
    checks: Mapped[int] = mapped_column(Integer, default=0, server_default="0")  # проходов подряд без продвижения
    next_at: Mapped[datetime | None] = _ts(nullable=True)
    deadline_at: Mapped[datetime | None] = _ts(nullable=True)
    lease_token: Mapped[uuid.UUID | None] = mapped_column(Uuid, nullable=True)
    lease_until: Mapped[datetime | None] = _ts(nullable=True)
    checked_at: Mapped[datetime | None] = _ts(nullable=True)  # последний завершенный проход
    code_seen_at: Mapped[datetime | None] = _ts(nullable=True)  # счетчик проекта найден в коде главной
    data_seen_at: Mapped[datetime | None] = _ts(nullable=True)  # Метрика отдала визиты больше нуля
    created_at: Mapped[datetime] = _ts(default=now)
    updated_at: Mapped[datetime] = _ts(default=now)


class SiteSetupOp(Base):
    """Журнал изменений настройки сайта (Issue #1207): строка фиксируется до внешней записи (sent), итог после.
    before и after: прежнее и новое значение (номер счетчика, код подтверждения, номер PR), без токенов и паролей.
    Не больше одной незаконченной операции каждого вида на сайт (частичный уникальный индекс): вторую запись при
    неизвестном исходе первой не сделать."""

    __tablename__ = "site_setup_op"
    __table_args__ = (
        ForeignKeyConstraint(["site_id", "client_id"], ["site.id", "site.client_id"], ondelete="CASCADE",
                             name="fk_site_setup_op_site"),
        CheckConstraint("action IN %s" % (SETUP_ACTIONS,), name="ck_site_setup_op_action"),
        CheckConstraint("status IN %s" % (SETUP_OP_STATUSES,), name="ck_site_setup_op_status"),
        Index("ux_site_setup_op_open", "site_id", "host", "action", unique=True,
              postgresql_where=text("status IN ('sent', 'unknown', 'rolling_back')")),
        Index("ix_site_setup_op_site", "site_id", "created_at"),
    )
    id: Mapped[uuid.UUID] = _id()
    client_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("client.id", ondelete="CASCADE"))
    site_id: Mapped[uuid.UUID] = mapped_column(Uuid)
    host: Mapped[str] = mapped_column(String(253))
    action: Mapped[str] = mapped_column(String(20))
    status: Mapped[str] = mapped_column(String(12))
    resource: Mapped[str | None] = mapped_column(String(300), nullable=True)
    before: Mapped[dict] = mapped_column(JSON().with_variant(JSONB(), "postgresql"), default=dict)
    after: Mapped[dict] = mapped_column(JSON().with_variant(JSONB(), "postgresql"), default=dict)
    error: Mapped[str | None] = mapped_column(String(40), nullable=True)
    actor_role: Mapped[str] = mapped_column(String(8))  # client (кнопка владельца), link (согласие по ссылке)
    actor_user_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("app_user.id", ondelete="SET NULL"),
                                                             nullable=True)
    undone_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("app_user.id", ondelete="SET NULL"), nullable=True)
    created_at: Mapped[datetime] = _ts(default=now)
    finished_at: Mapped[datetime | None] = _ts(nullable=True)
    undone_at: Mapped[datetime | None] = _ts(nullable=True)
    updated_at: Mapped[datetime] = _ts(default=now)


GOOGLE_SITE_STATUSES = ("active", "done", "expired")


class GoogleSite(Base):
    """Добавление сайта клиента в Search Console за него (Issue #357, echo_api.google_site): одна строка на сайт, пока
    подключен Google. conn_version: какое подключение (shown_version), с другим подтверждение аккаунта не действует, а
    код проход спрашивает заново. tag: значение метатега google-site-verification, на сайте оно публичное; блог клиента
    несет его и после смены подключения (решение 1961)."""

    __tablename__ = "google_site"
    __table_args__ = (
        ForeignKeyConstraint(["site_id", "client_id"], ["site.id", "site.client_id"], ondelete="CASCADE",
                             name="fk_google_site_site"),
        CheckConstraint("status IN %s" % (GOOGLE_SITE_STATUSES,), name="ck_google_site_status"),
        CheckConstraint("status <> 'active' OR (next_at IS NOT NULL AND deadline_at IS NOT NULL)",
                        name="ck_google_site_active"),
        Index("ix_google_site_due", "next_at", postgresql_where=text("status = 'active'")),
    )
    site_id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True)
    client_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("client.id", ondelete="CASCADE"))
    host: Mapped[str] = mapped_column(String(253))
    conn_version: Mapped[str] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(String(8), default="active")
    # чей доступ и кто запустил; доступ по ссылке: сотрудник, который ее выпустил
    started_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("app_user.id", ondelete="SET NULL"), nullable=True)
    account_checked: Mapped[bool] = mapped_column(Boolean, default=False, server_default=text("false"))
    property_url: Mapped[str | None] = mapped_column(String(300), nullable=True)  # https://имя/, как сайт открывается
    # адрес показал сам сайт; False: сайт не ответил, адрес взят из проекта и перепроверяется
    url_seen: Mapped[bool] = mapped_column(Boolean, default=False, server_default=text("false"))
    tag: Mapped[str | None] = mapped_column(String(100), nullable=True)
    need: Mapped[str | None] = mapped_column(String(24), nullable=True)  # чего ждем от человека, короткий код
    checks: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    next_at: Mapped[datetime | None] = _ts(nullable=True)
    deadline_at: Mapped[datetime | None] = _ts(nullable=True)
    lease_token: Mapped[uuid.UUID | None] = mapped_column(Uuid, nullable=True)
    lease_until: Mapped[datetime | None] = _ts(nullable=True)
    checked_at: Mapped[datetime | None] = _ts(nullable=True)
    created_at: Mapped[datetime] = _ts(default=now)
    updated_at: Mapped[datetime] = _ts(default=now)


class SiteMetric(Base):
    """Последние числа для страницы «Здоровье сайта» (Issue #114): одна строка на клиента и источник.

    Пишет только сборщик (echo_api.site_health.record), значения проверяются по каталогу SOURCES. Нет строки или
    нет ключа в data = «нет данных», в ноль это не превращается. Токенов и ответов Яндекса здесь нет, только числа."""

    __tablename__ = "site_metric"
    __table_args__ = (
        # diagnostics добавлен миграцией 0044 (Issue #36, решение 117), google_* миграцией 0042 (решение 110):
        # google_genai миграцией 0053 (решение 140, Issue #605); список только расширяется (решение 6)
        CheckConstraint(
            ("source IN ('speed', 'indexing', 'search', 'goals', 'google_search', 'google_traffic', 'diagnostics', "
            "'google_genai')"),
            name="ck_site_metric_source"),
        CheckConstraint("status IN ('ok', 'error')", name="ck_site_metric_status"),
        CheckConstraint("status = 'ok' OR error IS NOT NULL", name="ck_site_metric_error_code"),
        CheckConstraint("status = 'error' OR data IS NOT NULL", name="ck_site_metric_ok_data"),
        CheckConstraint("status = 'error' OR error IS NULL", name="ck_site_metric_ok_no_error"),  # миграция 0026
    )
    client_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("client.id", ondelete="CASCADE"), primary_key=True)
    source: Mapped[str] = mapped_column(String(16), primary_key=True)
    # объект измерения: сайт Вебмастера, счетчик Метрики или адрес сайта; сменился объект: числа не показываются
    subject: Mapped[str] = mapped_column(String(300))
    status: Mapped[str] = mapped_column(String(8))
    data: Mapped[dict | None] = mapped_column(JSON().with_variant(JSONB(), "postgresql"), nullable=True)
    period_from: Mapped[datetime | None] = _ts(nullable=True)  # за какие даты числа (не день записи)
    period_to: Mapped[datetime | None] = _ts(nullable=True)
    fetched_at: Mapped[datetime] = _ts(default=now)  # когда сборщик получил числа; по нему считается свежесть
    error: Mapped[str | None] = mapped_column(String(32), nullable=True)  # код сбоя сбора, не текст Яндекса
    # когда начался прогон сборщика (успешный или нет): по нему, а не по дате данных, сбой и успех сравниваются
    # между собой, и более старый прогон не затирает более новый (миграция 0026)
    attempted_at: Mapped[datetime] = _ts(default=now, server_default=text("now()"))


class SiteMetricHistory(Base):
    """История чисел источника по дням (Issue #602, решение 136 предв., миграция 0049): строка на клиента, источник,
    объект измерения и день. Нужна для графиков и сравнения окон; «Здоровье сайта» по-прежнему читает site_metric.

    Пишет site_health.record в той же транзакции, что и site_metric (успешный сбор, запись легла); прошлые дни
    индексации после нее дописывает site_health.remember_past (Issue #940, origin backfilled). Сбой сбора
    строку не пишет, поэтому пропуск сбора это пропущенный день (разрыв ряда), а не ноль. day: для источников с периодом
    это последний день окна чисел (period_to по Москве), для остальных день получения чисел (fetched_at по Москве);
    два сбора за один день: остается более поздний по fetched_at. Ключ включает grain: сумма окна и число одного дня
    (догрузка, будущие разрезы по дням) за одну дату лежат рядом и не смешиваются. Смена объекта (другой счетчик,
    сайт Вебмастера, ресурс Google) начинает новый ряд: строки с прежним subject в ряд текущего не попадают. Срок
    хранения site_health.HISTORY_DAYS, очистка в той же точке записи. Токенов и ответов внешних сервисов здесь нет,
    только числа из каталога site_health.SOURCES."""

    __tablename__ = "site_metric_history"
    __table_args__ = (
        UniqueConstraint("client_id", "source", "subject", "grain", "day", name="uq_site_metric_history_day"),
        # тот же список, что ck_site_metric_source: расширяется вместе с ним (тест сверяет оба с SOURCES)
        CheckConstraint(
            ("source IN ('speed', 'indexing', 'search', 'goals', 'google_search', 'google_traffic', 'diagnostics', "
            "'google_genai')"),
            name="ck_site_metric_history_source"),
        CheckConstraint("grain IN ('window', 'day', 'snapshot', 'fresh')", name="ck_site_metric_history_grain"),
        CheckConstraint("origin IN ('observed', 'backfilled')", name="ck_site_metric_history_origin"),
    )
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    client_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("client.id", ondelete="CASCADE"))
    source: Mapped[str] = mapped_column(String(16))
    subject: Mapped[str] = mapped_column(String(300))
    day: Mapped[date] = mapped_column(Date)
    # что за число: window = сумма за окно сборщика, кончившееся в day (28 дней); day = число одного дня (для любых
    # периодов: 28, 90 дней, с начала сотрудничества); snapshot = состояние на день (индексация, диагностика, скорость);
    # fresh = предварительное число одного из последних 7 дней (оперативные числа, echo_api.fresh_numbers, решение
    # 937): заменяется целиком при каждом обновлении, в периоды для анализа и другие выборки не попадает
    grain: Mapped[str] = mapped_column(String(8))
    # observed = получено ежедневным сбором; backfilled = догружено задним числом из истории сервиса (решение владельца
    # 16.12: показывать «догружено», а не «наблюдалось»); наблюденное заменяет догруженное за тот же день, догрузка
    # (отдельная задача) наблюденное не затирает
    origin: Mapped[str] = mapped_column(String(10), default="observed", server_default="observed")
    data: Mapped[dict] = mapped_column(JSON().with_variant(JSONB(), "postgresql"))
    period_from: Mapped[datetime | None] = _ts(nullable=True)
    period_to: Mapped[datetime | None] = _ts(nullable=True)
    fetched_at: Mapped[datetime] = _ts()


class SiteSpeedRun(Base):
    """Замер скорости страницы сайта клиента по PageSpeed Insights (Issue #38, docs/SEO-INTEGRATIONS.md, раздел «Сбор
    скорости»): строка на клиента, адрес, стратегию (mobile или desktop) и день замера. Пишет только сборщик
    pagespeed_collect. Главная и до 5 страниц сайта; числа главной идут и в site_metric (источник speed), сюда ложатся
    все замеры с провалившимися аудитами Lighthouse и полевыми данными.

    status ok: числа из ответа PSI; нет числа в ответе = NULL («нет данных», не ноль). status error: замер не
    удался, error это код из site_health.ERROR_CODES или pagespeed_collect.UNREACHABLE (страница не открылась у самого
    Google), чисел и аудитов нет. field: полевые данные из loadingExperience
    ответа (отдельный API CrUX не вызывается), NULL = у адреса полевых данных нет. audits: список провалившихся
    аудитов Lighthouse (id, title, score, savings_ms, savings_bytes, severity critical, warning или info). Сырой ответ
    PSI не хранится (как у других источников), только разобранные поля. Токенов и ключа здесь нет."""

    __tablename__ = "site_speed_run"
    __table_args__ = (
        UniqueConstraint("client_id", "url", "strategy", "day", name="uq_site_speed_run_day"),
        CheckConstraint("strategy IN ('mobile', 'desktop')", name="ck_site_speed_run_strategy"),
        CheckConstraint("status IN ('ok', 'error')", name="ck_site_speed_run_status"),
        CheckConstraint("(status = 'error') = (error IS NOT NULL)", name="ck_site_speed_run_error"),
        CheckConstraint("score IS NULL OR score BETWEEN 0 AND 100", name="ck_site_speed_run_score"),
        Index("ix_site_speed_run_client_day", "client_id", "day"),
    )
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    client_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("client.id", ondelete="CASCADE"))
    url: Mapped[str] = mapped_column(String(2048))
    strategy: Mapped[str] = mapped_column(String(7))
    day: Mapped[date] = mapped_column(Date)  # день замера по Москве
    fetched_at: Mapped[datetime] = _ts()
    status: Mapped[str] = mapped_column(String(5))
    error: Mapped[str | None] = mapped_column(String(32), nullable=True)
    score: Mapped[int | None] = mapped_column(SmallInteger, nullable=True)  # performance, 0-100
    lcp_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    cls: Mapped[float | None] = mapped_column(Float, nullable=True)
    tbt_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    inp_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)  # только полевые данные: в лаборатории INP нет
    # none_as_null: «нет данных» это SQL NULL, а не JSON null
    field: Mapped[dict | None] = mapped_column(JSON(none_as_null=True).with_variant(JSONB(none_as_null=True),
                                                                                    "postgresql"), nullable=True)
    audits: Mapped[list | None] = mapped_column(JSON(none_as_null=True).with_variant(JSONB(none_as_null=True),
                                                                                     "postgresql"), nullable=True)


class WmSync(Base):
    """Карта сайта клиента в Вебмастере и пауза после 429 (Issue #36, решение 117, миграция 0044). Строка на клиента.

    Пишет только сборщик Вебмастера (echo_api.webmaster_collect). host_id: сайт Вебмастера, к которому относится
    строка; сменился сайт или адрес карты: прежняя отметка об отправке к новому не относится. NULL = «нет данных»
    (не читали, не отправляли), не «нет карты» и не «ошибка». Токенов и ответов Яндекса здесь нет: только адрес
    публичной карты сайта, ее хеш, счетчик адресов и короткие коды исхода."""

    __tablename__ = "wm_sync"
    client_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("client.id", ondelete="CASCADE"), primary_key=True)
    host_id: Mapped[str] = mapped_column(String(300))
    sitemap_url: Mapped[str | None] = mapped_column(String(500), nullable=True)
    sitemap_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)  # sha256 адресов карты
    sitemap_urls: Mapped[int | None] = mapped_column(Integer, nullable=True)
    read_status: Mapped[str | None] = mapped_column(String(16), nullable=True)  # ok или код причины
    read_at: Mapped[datetime | None] = _ts(nullable=True)
    submit_status: Mapped[str | None] = mapped_column(String(24), nullable=True)  # ok, known, unknown или код
    # хеш карты, которую Яндекс принял (ok) или уже знал (known)
    submit_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    submitted_at: Mapped[datetime | None] = _ts(nullable=True)
    attempted_at: Mapped[datetime | None] = _ts(nullable=True)  # последняя попытка отправки: не чаще раза в сутки
    retry_after_at: Mapped[datetime | None] = _ts(nullable=True)  # до этого времени Яндекс просил не обращаться (429)
    updated_at: Mapped[datetime] = _ts(default=now, server_default=text("now()"))


class WmQuery(Base):
    """Популярные запросы Яндекс Вебмастера по сайту клиента (Issue #679, решение 153 предв., миграция 0061 предв.).
    Строка на клиента: последний снимок до 500 запросов за окно 28 дней (пусто: за последнюю неделю, пусто и там: за две
    недели мониторинга запросов), только агрегаты (запрос, показы, клики, средняя позиция), без данных посетителей и
    без связи запроса со страницей.

    Пишет только сборщик Вебмастера (webmaster_collect, флаг ECHO_WM_QUERIES); читают админка («Набор тем») и
    стратегия. host_id: сайт Вебмастера снимка; сменился сайт: снимок к новому не относится (не показывается).
    status: ok (строки есть), empty (Яндекс ответил без запросов: «нет данных», не ноль), error (код в error; прежние
    строки того же сайта и их дата остаются). Запросы, похожие на ПДн (pii.kinds), не сохраняются: считаются в
    dropped_pii. Стирается при отключении Яндекса (connections.revoke), при слиянии аккаунтов (DROP) и с клиентом
    (каскад). Наружу (ech-content, внешние модели) уходят только общие фразы после маски (phrases_export.py)."""

    __tablename__ = "wm_query"
    __table_args__ = (
        CheckConstraint("status IN ('ok', 'empty', 'error')", name="ck_wm_query_status"),
        CheckConstraint("status <> 'error' OR error IS NOT NULL", name="ck_wm_query_error"),
        CheckConstraint("status <> 'ok' OR rows IS NOT NULL", name="ck_wm_query_rows"),
    )
    client_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("client.id", ondelete="CASCADE"), primary_key=True)
    host_id: Mapped[str] = mapped_column(String(300))
    status: Mapped[str] = mapped_column(String(8))
    error: Mapped[str | None] = mapped_column(String(32), nullable=True)  # код сбоя сбора, не текст Яндекса
    # [{"query", "shows", "clicks", "position"}] по убыванию показов; None у показателя = «нет данных»
    rows: Mapped[list | None] = mapped_column(JSON().with_variant(JSONB(), "postgresql"), nullable=True)
    total: Mapped[int | None] = mapped_column(Integer, nullable=True)  # сколько запросов у Яндекса всего (count)
    dropped_pii: Mapped[int] = mapped_column(Integer, default=0, server_default=text("0"))
    period_from: Mapped[date | None] = mapped_column(Date, nullable=True)  # за какие даты числа
    period_to: Mapped[date | None] = mapped_column(Date, nullable=True)
    fetched_at: Mapped[datetime | None] = _ts(nullable=True)  # когда получены строки (дата снимка)
    attempted_at: Mapped[datetime] = _ts(default=now)  # последняя попытка сбора (удачная или нет)


class SearchSplit(Base):
    """Сколько показов и переходов из поиска пришло по названию компании, а сколько по остальным запросам (Issue #2055,
    миграция 0196): строка на клиента, систему и период. span: last28 (последнее окно 28 дней, заменяется каждым сбором)
    календарный месяц ГГГГ-ММ (для месячного отчета; собранный целиком не меняется) или день Яндекса ГГГГММДД (из дней
    складывается месяц, за который Яндекс запросов не дал). Только четыре числа: текстов
    запросов здесь нет. Google делит запросы сам, Яндекс считает echo_api.search_split по названию клиента и домену.
    status no_data: система ответила, но разделить нечего (причина в reason), это не ноль; число None: неизвестно.
    Стирается при отключении своей системы, при слиянии аккаунтов (DROP) и с клиентом (каскад)."""

    __tablename__ = "search_split"
    __table_args__ = (
        CheckConstraint("system IN ('yandex', 'google')", name="ck_search_split_system"),
        CheckConstraint("status IN ('ok', 'no_data')", name="ck_search_split_status"),
        CheckConstraint("status = 'ok' OR reason IS NOT NULL", name="ck_search_split_reason"),
    )
    client_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("client.id", ondelete="CASCADE"), primary_key=True)
    system: Mapped[str] = mapped_column(String(8), primary_key=True)
    span: Mapped[str] = mapped_column(String(8), primary_key=True)
    subject: Mapped[str] = mapped_column(String(300))  # сайт Вебмастера или Search Console: сменился, числа не его
    status: Mapped[str] = mapped_column(String(8))
    reason: Mapped[str | None] = mapped_column(String(16), nullable=True)
    brand_shows: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    brand_clicks: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    other_shows: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    other_clicks: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    rule: Mapped[str | None] = mapped_column(String(16), nullable=True)  # отпечаток правила Яндекса (Brand.mark)
    period_from: Mapped[date] = mapped_column(Date)
    period_to: Mapped[date] = mapped_column(Date)
    fetched_at: Mapped[datetime] = _ts(default=now)


class WmSnapshot(Base):
    """Подробности Яндекс Вебмастера сайта клиента (Issue #973, этап 2, пакет П5 направления OpenSEO): последний снимок
    по виду, строка на (client_id, kind). kind: diagnostics (коды проблем сайта с важностью, состоянием и датой),
    events (последние события «появилась в поиске» и «исключена из поиска» по страницам с причиной исключения),
    links_samples (образцы внешних ссылок на сайт), links_history (число внешних ссылок по дням). Пишет только сборщик
    Вебмастера (webmaster_collect, шаг details и источник diagnostics); читает админка (GET webmaster-details).

    host_id: сайт Вебмастера, к которому относятся данные; не совпал с нынешним сайтом клиента значит снимок устарел
    (показывается с пометкой stale, при следующем успехе перезаписывается). status ok: items получены, fetched_at задан.
    status error: последняя попытка не удалась, error это код из site_health.ERROR_CODES; items, fetched_at и api_count
    прежнего успеха того же сайта остаются (прежние данные не обнуляются). attempted_at: последняя попытка (удачная или
    нет), по ней считается пауза. api_count: поле count ответа Яндекса, если оно есть (число адресов или ссылок, которые
    Яндекс предлагал). truncated: прочитали не все, что предлагал Яндекс, из-за нашего предела страниц. items:
    разобранные поля (не сырой ответ), без токенов; адреса чужих сайтов из ссылок только хранятся для показа и
    никогда не запрашиваются. Стирается с клиентом (каскад), при удалении данных клиента (DELETE) и при слиянии
    аккаунтов (DROP: соберется заново)."""

    __tablename__ = "wm_snapshot"
    __table_args__ = (
        UniqueConstraint("client_id", "kind", name="uq_wm_snapshot_kind"),
        CheckConstraint("kind IN ('diagnostics', 'events', 'links_history', 'links_samples')",
                        name="ck_wm_snapshot_kind"),
        CheckConstraint("status IN ('ok', 'error')", name="ck_wm_snapshot_status"),
        CheckConstraint("(status = 'error') = (error IS NOT NULL)", name="ck_wm_snapshot_error"),
        CheckConstraint("status <> 'ok' OR fetched_at IS NOT NULL", name="ck_wm_snapshot_fetched"),
    )
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    client_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("client.id", ondelete="CASCADE"))
    host_id: Mapped[str] = mapped_column(String(300))
    kind: Mapped[str] = mapped_column(String(16))
    attempted_at: Mapped[datetime] = _ts()
    fetched_at: Mapped[datetime | None] = _ts(nullable=True)
    status: Mapped[str] = mapped_column(String(5))
    error: Mapped[str | None] = mapped_column(String(32), nullable=True)
    api_count: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    truncated: Mapped[bool] = mapped_column(Boolean, default=False, server_default=text("false"))
    # none_as_null: «нет данных» это SQL NULL, а не JSON null
    items: Mapped[dict | None] = mapped_column(JSON(none_as_null=True).with_variant(JSONB(none_as_null=True),
                                                                                    "postgresql"), nullable=True)


class IndexnowSubmission(Base):
    """Журнал уведомлений IndexNow по блогам (Issue #39, решение 128, миграция 0046): одна строка на версию страницы
    (клиент, имя блога, адрес, sha256 версии статьи). Строка создается атомарно ДО запроса к поисковику (резерв),
    поэтому вторая попытка с той же версией невозможна; итог пишет только владелец резерва (ticket).

    Статусы: reserved (запрос мог уйти, итог не записан: автоповтора нет), received (200), key_pending (202),
    rate_limited (429), invalid (400, 422), invalid_key (403), unknown (сбой сети и прочие коды: автоповтора нет).
    Повторяются только key_pending и rate_limited, не больше MAX_ATTEMPTS попыток и не раньше next_try_at.
    Данных клиента, кроме публичного адреса страницы блога, здесь нет; ключ не хранится."""

    __tablename__ = "indexnow_submission"
    __table_args__ = (
        UniqueConstraint("client_id", "host", "url", "sha256", name="uq_indexnow_version"),
        CheckConstraint("status IN ('reserved', 'received', 'key_pending', 'rate_limited', 'invalid', 'invalid_key',"
                        " 'unknown')", name="ck_indexnow_status"),
        Index("ix_indexnow_host_reserved", "client_id", "host", "reserved_at"),
    )
    id: Mapped[uuid.UUID] = _id()
    client_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("client.id", ondelete="CASCADE"))
    host: Mapped[str] = mapped_column(String(253))
    url: Mapped[str] = mapped_column(String(500))
    sha256: Mapped[str] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(String(16), default="reserved")
    attempts: Mapped[int] = mapped_column(SmallInteger, default=1, server_default=text("1"))
    http_status: Mapped[int | None] = mapped_column(SmallInteger, nullable=True)
    ticket: Mapped[str] = mapped_column(String(32))
    reserved_at: Mapped[datetime] = _ts(default=now, server_default=text("now()"))
    finished_at: Mapped[datetime | None] = _ts(nullable=True)
    next_try_at: Mapped[datetime | None] = _ts(nullable=True)


class SiteBaseline(Base):
    """Исходный срез показателей сайта до первого изменения нашей стороной (Issue #377, решение 85).

    Один на клиента и адрес сайта (переезд на новый адрес начинает новый срез, прежний остается историей).
    Пока не запечатан (sealed_at пуст), в него добавляют наблюдения; после печати он неизменен.
    Не заменяет «Здоровье сайта» (site_metric держит только последнее значение): срез хранится отдельно и только
    на добавление. Правила неизменности держит триггер в базе (миграция 0032), а не только код."""

    __tablename__ = "site_baseline"
    __table_args__ = (
        UniqueConstraint("client_id", "site_url", name="uq_site_baseline_client_url"),  # по одному на адрес сайта
        UniqueConstraint("id", "client_id", name="uq_site_baseline_id_client"),  # опора составного ключа наблюдений
        CheckConstraint("control_url IS NULL OR control_reason IS NULL", name="ck_site_baseline_control_one"),
        CheckConstraint("control_reason IS NULL OR control_reason IN ('no_suitable_page', 'single_page_site')",
                        name="ck_site_baseline_control_reason"),
        CheckConstraint("(sealed_at IS NULL) = (sealed_role IS NULL)", name="ck_site_baseline_sealed_pair"),
    )
    id: Mapped[uuid.UUID] = _id()
    client_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("client.id", ondelete="CASCADE"))
    site_url: Mapped[str] = mapped_column(String(255))  # адрес сайта на момент начала среза
    control_url: Mapped[str | None] = mapped_column(String(500), nullable=True)  # страница, которую мы не меняем
    control_reason: Mapped[str | None] = mapped_column(String(24), nullable=True)  # почему такой страницы нет
    created_at: Mapped[datetime] = _ts(default=now)
    created_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("app_user.id", ondelete="SET NULL"),
                                                         nullable=True)
    sealed_at: Mapped[datetime | None] = _ts(nullable=True)
    sealed_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("app_user.id", ondelete="SET NULL"),
                                                        nullable=True)
    sealed_role: Mapped[str | None] = mapped_column(String(16), nullable=True)


class SiteBaselineItem(Base):
    """Наблюдение исходного среза: одно измерение одного поставщика. Только добавление: изменить и удалить строку
    нельзя (триггер); ошибку исправляют новой строкой с тем же ключом, действует более поздняя, прежняя остается."""

    __tablename__ = "site_baseline_item"
    __table_args__ = (
        ForeignKeyConstraint(["baseline_id", "client_id"], ["site_baseline.id", "site_baseline.client_id"],
                             ondelete="CASCADE", name="fk_site_baseline_item_baseline"),
        CheckConstraint("status IN ('ok', 'unavailable')", name="ck_site_baseline_item_status"),
        CheckConstraint("source IN ('speed', 'indexing', 'search', 'goals')", name="ck_site_baseline_item_source"),
        CheckConstraint("method IN ('api', 'projection', 'export', 'manual')", name="ck_site_baseline_item_method"),
        CheckConstraint("(status = 'ok') = (data IS NOT NULL)", name="ck_site_baseline_item_data"),
        CheckConstraint("(status = 'unavailable') = (reason IS NOT NULL)", name="ck_site_baseline_item_reason"),
        Index("ix_site_baseline_item_baseline", "baseline_id", "recorded_at"),
    )
    id: Mapped[uuid.UUID] = _id()
    baseline_id: Mapped[uuid.UUID] = mapped_column(Uuid)
    client_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("client.id", ondelete="CASCADE"))
    source: Mapped[str] = mapped_column(String(16))  # каталог site_health.SOURCES
    origin: Mapped[str] = mapped_column(String(24))  # поставщик: yandex_webmaster, yandex_metrika, ...
    status: Mapped[str] = mapped_column(String(12))
    reason: Mapped[str | None] = mapped_column(String(24), nullable=True)  # почему данных нет (закрытый список)
    subject: Mapped[str] = mapped_column(String(300))  # объект: сайт Вебмастера, счетчик, ресурс Google, адрес
    region: Mapped[str | None] = mapped_column(String(64), nullable=True)
    query: Mapped[str | None] = mapped_column(String(300), nullable=True)
    device: Mapped[str | None] = mapped_column(String(8), nullable=True)
    method: Mapped[str] = mapped_column(String(12))
    target_version: Mapped[str | None] = mapped_column(String(64), nullable=True)  # версия цели (набор целей)
    # none_as_null: «нет данных» это SQL NULL, а не JSON null (иначе CHECK «ok = есть числа» не сработал бы)
    data: Mapped[dict | None] = mapped_column(JSON(none_as_null=True).with_variant(JSONB(none_as_null=True),
                                                                                    "postgresql"), nullable=True)
    period_from: Mapped[datetime | None] = _ts(nullable=True)
    period_to: Mapped[datetime | None] = _ts(nullable=True)
    captured_at: Mapped[datetime] = _ts()  # когда числа сняты (у выгрузки дата выгрузки)
    recorded_at: Mapped[datetime] = _ts(default=now)
    recorded_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("app_user.id", ondelete="SET NULL"),
                                                          nullable=True)


# ---------- статьи и публикация (Issue #95, решения 19, 33, 35, 42, 43, 47) ----------

# awaiting: канал «репозиторий сайта» (решение 131): PR со статьей открыт или слит, страницы на сайте еще нет
PUB_STATUSES = "('pending', 'publishing', 'published', 'failed', 'unknown', 'awaiting')"
CHANNELS = "('site', 'tg', 'max', 'vk', 'ok', 'dzen', 'threads')"


class Article(Base):
    """Статья клиента из main. content_sha256 это версия: sha256 исходного файла, а если клиент переделал текст, sha256
    его версии (publishing/rewrite_site.py), и файл назван в source_sha256."""

    __tablename__ = "article"
    __table_args__ = (
        UniqueConstraint("client_id", "slug", name="uq_article_client_slug"),
        UniqueConstraint("id", "client_id", name="uq_article_id_client"),  # опора составных ключей (миграция 0035)
        CheckConstraint("status IN ('in_review', 'approved', 'revision_requested', 'rejected')",
                        name="ck_article_status"),
        CheckConstraint("source IN ('import', 'api')", name="ck_article_source"),
    )
    id: Mapped[uuid.UUID] = _id()
    client_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("client.id", ondelete="CASCADE"))
    slug: Mapped[str] = mapped_column(String(150))
    title: Mapped[str] = mapped_column(String(300))
    html: Mapped[str] = mapped_column(Text)
    html_sha256: Mapped[str] = mapped_column(String(64))  # хеш html при импорте: публикатор сверяет перед отправкой
    # текст статьи после front matter, как в файле (Issue #806): каналам, где тело уходит в markdown. Пусто у статей,
    # импортированных до миграции 0073: заполняется следующим импортом (хеш версии при этом не меняется)
    body_md: Mapped[str] = mapped_column(Text, default="", server_default="")
    content_sha256: Mapped[str] = mapped_column(String(64))
    # хеш файла, из которого клиент переделал текст (publishing/rewrite_site.py); пусто: клиент статью не менял
    source_sha256: Mapped[str | None] = mapped_column(String(64), nullable=True)
    approved_sha256: Mapped[str | None] = mapped_column(String(64), nullable=True)
    approved_at: Mapped[datetime | None] = _ts(nullable=True)
    approved_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("app_user.id", ondelete="SET NULL"), nullable=True)
    status: Mapped[str] = mapped_column(String(24), default="in_review")
    brief_sha: Mapped[str] = mapped_column(String(64), default="")
    # отпечаток цен брифа при приеме статьи (publishing/prices.py, Issue #388); пусто: от цен статья не зависит
    price_sha: Mapped[str | None] = mapped_column(String(64), nullable=True)
    pr_number: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # коммит main: ech для публичных клиентов, ech-content для внешних (решение 83)
    merge_sha: Mapped[str] = mapped_column(String(40))
    source: Mapped[str] = mapped_column(String(16), default="import")
    publish_after: Mapped[datetime | None] = _ts(nullable=True)  # дата из календаря; пусто: как позволит предел
    # статью сняли (в main `status: draft`): согласовать и опубликовать можно только после нового подтвержденного
    # импорта (решение 84, A-PUB-01); импорт очищает признак, в том числе при тех же байтах
    withdrawn_at: Mapped[datetime | None] = _ts(nullable=True)
    # description из front matter; пусто = нет данных
    meta_description: Mapped[str] = mapped_column(String(300), default="", server_default="")
    segment: Mapped[str] = mapped_column(String(60), default="", server_default="")  # отрасль; пусто: обычная статья
    client_comment: Mapped[str | None] = mapped_column(Text, nullable=True)  # комментарий клиента к правкам или отказу
    created_at: Mapped[datetime] = _ts(default=now)
    updated_at: Mapped[datetime] = _ts(default=now)


class ArticleMedia(Base):
    """Картинка статьи: байты и подпись версии из каталога `<stem>.media/` (Issue #806, docs/ARTICLE-MEDIA.md).
    Одна строка на файл и роль: inline (в тексте) или cover (обложка); файл и в тексте, и обложкой лежит двумя
    строками. Заменяется целиком при новой версии статьи. Байты те же, что в main: sha256 сверяет публикатор."""

    __tablename__ = "article_media"
    __table_args__ = (
        ForeignKeyConstraint(["article_id", "client_id"], ["article.id", "article.client_id"], ondelete="CASCADE",
                             name="fk_article_media_article"),
        CheckConstraint("role IN ('inline', 'cover')", name="ck_article_media_role"),
        CheckConstraint("mime IN ('image/webp', 'image/jpeg', 'image/png')", name="ck_article_media_mime"),
        CheckConstraint("width BETWEEN 1 AND 4000 AND height BETWEEN 1 AND 4000 AND size BETWEEN 1 AND 1000000",
                        name="ck_article_media_dims"),
        Index("ix_article_media_client", "client_id"),
    )
    article_id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(70), primary_key=True)
    role: Mapped[str] = mapped_column(String(8), primary_key=True)
    client_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("client.id", ondelete="CASCADE"))
    mime: Mapped[str] = mapped_column(String(16))
    width: Mapped[int] = mapped_column(Integer)
    height: Mapped[int] = mapped_column(Integer)
    size: Mapped[int] = mapped_column(Integer)
    sha256: Mapped[str] = mapped_column(String(64))
    alt: Mapped[str] = mapped_column(String(200))
    data: Mapped[bytes] = mapped_column(LargeBinary)
    created_at: Mapped[datetime] = _ts(default=now)


class ArticleVariant(Base):
    """Вариант статьи под канал (раздел 14 CONTENT-QUALITY.md): шаблон с одной меткой {{article_url}}."""

    __tablename__ = "article_variant"
    __table_args__ = (
        UniqueConstraint("article_id", "channel", name="uq_article_variant_channel"),
        # опора составного ключа публикации; вариант и статья одного клиента (миграция 0035, A-DB-02)
        UniqueConstraint("id", "client_id", "article_id", "channel", name="uq_article_variant_scope"),
        ForeignKeyConstraint(["article_id", "client_id"], ["article.id", "article.client_id"], ondelete="CASCADE",
                             name="fk_article_variant_article"),
        CheckConstraint("channel IN %s AND channel <> 'site'" % CHANNELS, name="ck_article_variant_channel"),
        CheckConstraint("origin IN ('import', 'auto')", name="ck_article_variant_origin"),
        Index("ix_article_variant_client", "client_id"),
        ForeignKeyConstraint(["picture_id", "client_id"], ["draft_picture.id", "draft_picture.client_id"],
                             ondelete="SET NULL (picture_id)", name="fk_article_variant_picture"),
        Index("ix_article_variant_picture", "picture_id", postgresql_where=text("picture_id IS NOT NULL")),
    )
    id: Mapped[uuid.UUID] = _id()
    client_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("client.id", ondelete="CASCADE"))
    article_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("article.id", ondelete="CASCADE"))
    channel: Mapped[str] = mapped_column(String(8))
    body: Mapped[str] = mapped_column(Text)
    body_sha256: Mapped[str] = mapped_column(String(64))  # хеш body при импорте: публикатор сверяет перед отправкой
    content_sha256: Mapped[str] = mapped_column(String(64))
    # import: анонс из репозитория статей; auto: сервер собрал его из вышедшей статьи (publishing/announce.py)
    origin: Mapped[str] = mapped_column(String(8), default="import", server_default="import")
    # формат поста автора (docs/SOCIAL-POSTS.md, миграция 0151); у собранного сервером анонса пусто
    format: Mapped[str | None] = mapped_column(String(16), nullable=True)
    # обложка поста «предмет: слова», картинку рисует сервер (publishing/covers.py, миграция 0162)
    cover: Mapped[str | None] = mapped_column(String(100), nullable=True)
    # отпечаток цен брифа при приеме поста, как у статьи (миграция 0170); у собранного сервером пусто: цен в нем нет
    price_sha: Mapped[str | None] = mapped_column(String(64), nullable=True)
    approved_sha256: Mapped[str | None] = mapped_column(String(64), nullable=True)
    approved_at: Mapped[datetime | None] = _ts(nullable=True)
    approved_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("app_user.id", ondelete="SET NULL"), nullable=True)
    # клиент менял текст (publishing/rewrite.py): без его «Утвердить» пост не выходит, импорт текст не трогает
    edited_at: Mapped[datetime | None] = _ts(nullable=True)
    # картинка поста, которую клиент попросил нарисовать (publishing/pictures.py); пусто: обложка как раньше
    picture_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, nullable=True)
    created_at: Mapped[datetime] = _ts(default=now)
    updated_at: Mapped[datetime] = _ts(default=now)


class ChannelAutopost(Base):
    """Разрешение клиента публиковать анонсы в его канал без согласования каждого (Issue #1131). Дается один раз при
    подтверждении канала, выключается переключателем. Действует только для площадки target и сайта site_url: сменили
    канал или сайт, нужно новое.
    since: с какого момента; статьи, вышедшие на сайте раньше, сами в канал не уходят."""

    __tablename__ = "channel_autopost"
    __table_args__ = (CheckConstraint("channel IN ('tg', 'vk', 'threads')", name="ck_channel_autopost_channel"),
                      CheckConstraint("target <> ''", name="ck_channel_autopost_target"))
    client_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("client.id", ondelete="CASCADE"), primary_key=True)
    channel: Mapped[str] = mapped_column(String(8), primary_key=True)
    enabled: Mapped[bool] = mapped_column(Boolean)
    target: Mapped[str] = mapped_column(String(255))
    site_url: Mapped[str] = mapped_column(String(255))  # адрес сайта на момент разрешения
    since: Mapped[datetime] = _ts()
    updated_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("app_user.id", ondelete="SET NULL"), nullable=True)
    updated_at: Mapped[datetime] = _ts(default=now)


class DraftVersion(Base):
    """Версия черновика поста по просьбе клиента (publishing/rewrite.py). original: текст до первой просьбы.
    Строка working заводится до запроса к нейросети и держит наибольшую стоимость, потом в ней настоящая. По cost_kop и
    day считаются пределы месяца, поэтому неудачные просьбы тоже остаются."""

    __tablename__ = "draft_version"
    __table_args__ = (
        ForeignKeyConstraint(["article_id", "client_id"], ["article.id", "article.client_id"], ondelete="CASCADE",
                             name="fk_draft_version_article"),
        Index("ix_draft_version_post", "article_id", "channel", "created_at"),
        Index("ix_draft_version_month", "client_id", "day"),
        Index("ix_draft_version_working", "created_at", postgresql_where=text("status = 'working'")),
        CheckConstraint("status IN ('original', 'working', 'done', 'failed')", name="ck_draft_version_status"),
        CheckConstraint("(body IS NOT NULL) = (status IN ('original', 'done'))", name="ck_draft_version_body"),
        CheckConstraint("cost_kop >= 0", name="ck_draft_version_cost"),
    )
    id: Mapped[uuid.UUID] = _id()
    client_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("client.id", ondelete="CASCADE"))
    article_id: Mapped[uuid.UUID] = mapped_column(Uuid)
    channel: Mapped[str] = mapped_column(String(8))
    status: Mapped[str] = mapped_column(String(8))
    ask: Mapped[str] = mapped_column(Text, default="")
    body: Mapped[str | None] = mapped_column(Text, nullable=True)
    error: Mapped[str | None] = mapped_column(String(32), nullable=True)
    model: Mapped[str | None] = mapped_column(String(100), nullable=True)
    cost_kop: Mapped[int] = mapped_column(Integer, default=0)
    day: Mapped[date] = mapped_column(Date)  # по Москве
    # предложение клиенту: какой текст был до просьбы (draft_version.id) и в каком состоянии. «Оставить прежний»
    # возвращает ровно это (rewrite.keep, миграция 0186). Пусто: версию писали до 0186
    base_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, nullable=True)
    base_state: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    created_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("app_user.id", ondelete="SET NULL"), nullable=True)
    created_at: Mapped[datetime] = _ts(default=now)


class DraftPicture(Base):
    """Картинка поста или статьи по описанию клиента; original: прежняя обложка статьи (publishing/pictures.py).
    Деньги и дни как у draft_version: предел общий."""

    __tablename__ = "draft_picture"
    __table_args__ = (
        ForeignKeyConstraint(["article_id", "client_id"], ["article.id", "article.client_id"], ondelete="CASCADE",
                             name="fk_draft_picture_article"),
        UniqueConstraint("id", "client_id", name="uq_draft_picture_id_client"),  # опора ключа article_variant
        Index("ix_draft_picture_post", "article_id", "channel", "created_at"),
        Index("ix_draft_picture_month", "client_id", "day"),
        Index("ix_draft_picture_working", "created_at", postgresql_where=text("status = 'working'")),
        CheckConstraint("status IN ('working', 'done', 'failed', 'original')", name="ck_draft_picture_status"),
        CheckConstraint("(data IS NOT NULL) = (status IN ('done', 'original')) AND "
                        "(sha256 IS NOT NULL) = (status IN ('done', 'original'))",
                        name="ck_draft_picture_data"),
        CheckConstraint("cost_kop >= 0", name="ck_draft_picture_cost"),
    )
    id: Mapped[uuid.UUID] = _id()
    client_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("client.id", ondelete="CASCADE"))
    article_id: Mapped[uuid.UUID] = mapped_column(Uuid)
    channel: Mapped[str] = mapped_column(String(8))
    status: Mapped[str] = mapped_column(String(8))
    ask: Mapped[str] = mapped_column(Text, default="")
    data: Mapped[bytes | None] = mapped_column(LargeBinary, nullable=True)  # JPEG 1280 на 720
    name: Mapped[str | None] = mapped_column(String(70), nullable=True)  # original: имя файла обложки, подпись в ask
    sha256: Mapped[str | None] = mapped_column(String(64), nullable=True)
    error: Mapped[str | None] = mapped_column(String(32), nullable=True)
    model: Mapped[str | None] = mapped_column(String(100), nullable=True)
    cost_kop: Mapped[int] = mapped_column(Integer, default=0)
    day: Mapped[date] = mapped_column(Date)  # по Москве
    created_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("app_user.id", ondelete="SET NULL"), nullable=True)
    created_at: Mapped[datetime] = _ts(default=now)


class PictureTemplate(Base):
    """Описание картинки, которое клиент сохранил, чтобы подставлять его к другим постам (publishing/pictures.py)."""

    __tablename__ = "picture_template"
    __table_args__ = (UniqueConstraint("client_id", "name", name="uq_picture_template_name"),)
    id: Mapped[uuid.UUID] = _id()
    client_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("client.id", ondelete="CASCADE"))
    name: Mapped[str] = mapped_column(String(40))
    # стиль площадки: им рисуется публикация без своего промпта. Один на площадку, следит pictures.save_prompt
    for_site: Mapped[bool] = mapped_column(Boolean, default=False, server_default=text("false"))
    for_tg: Mapped[bool] = mapped_column(Boolean, default=False, server_default=text("false"))
    text: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = _ts(default=now)


class PicturePrompt(Base):
    """Промпт картинки одной публикации. Стиль хранится текстом: правка или удаление шаблона его не меняет."""

    __tablename__ = "picture_prompt"
    __table_args__ = (
        ForeignKeyConstraint(["article_id", "client_id"], ["article.id", "article.client_id"], ondelete="CASCADE",
                             name="fk_picture_prompt_article"),
        Index("ix_picture_prompt_client", "client_id"),
        CheckConstraint("channel IN ('site', 'tg')", name="ck_picture_prompt_channel"),
        CheckConstraint("style <> '' AND char_length(style) <= 800 AND char_length(scene) <= 800",
                        name="ck_picture_prompt_text"),
    )
    article_id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True)
    channel: Mapped[str] = mapped_column(String(8), primary_key=True)
    client_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("client.id", ondelete="CASCADE"))
    style: Mapped[str] = mapped_column(Text)
    scene: Mapped[str] = mapped_column(Text, default="")
    updated_at: Mapped[datetime] = _ts(default=now)


class CallTemplate(Base):
    """Подпись, которую клиент сохранил под именем: у каждого проекта и площадки свои (publishing/post_calls.py)."""

    __tablename__ = "call_template"
    __table_args__ = (
        UniqueConstraint("client_id", "channel", "name", name="uq_call_template_name"),
        CheckConstraint("channel IN ('site', 'dzen', 'tg', 'vk', 'threads')", name="ck_call_template_channel"),
        CheckConstraint("text <> '' AND char_length(text) <= 200", name="ck_call_template_text"),
        Index("uq_call_template_rule", "client_id", "channel", unique=True, postgresql_where=text("in_rule")),
    )
    id: Mapped[uuid.UUID] = _id()
    client_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("client.id", ondelete="CASCADE"))
    channel: Mapped[str] = mapped_column(String(8))
    name: Mapped[str] = mapped_column(String(45))
    # эту подпись ставит правило сети; само правило (текст и как часто) это строка post_call без статьи
    in_rule: Mapped[bool] = mapped_column(Boolean, default=False, server_default=text("false"))
    text: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = _ts(default=now)


class PostCall(Base):
    """Призыв клиента в конце поста соцсети или статьи (publishing/post_calls.py, page_call.py). article_id пуст:
    правило сети, призыв ставится в каждый every-й пост; у строки поста пустой text значит «без призыва»."""

    __tablename__ = "post_call"
    __table_args__ = (
        ForeignKeyConstraint(["article_id", "client_id"], ["article.id", "article.client_id"], ondelete="CASCADE",
                             name="fk_post_call_article"),
        UniqueConstraint("client_id", "channel", "article_id", name="uq_post_call_post"),
        Index("uq_post_call_common", "client_id", "channel", unique=True, postgresql_where=text("article_id IS NULL")),
        CheckConstraint("channel IN ('site', 'dzen', 'tg', 'vk', 'threads')", name="ck_post_call_channel"),
        CheckConstraint("char_length(text) <= 200 AND (article_id IS NOT NULL OR text <> '')",
                        name="ck_post_call_text"),
        CheckConstraint("every IN (1, 3, 5)", name="ck_post_call_every"),
    )
    id: Mapped[uuid.UUID] = _id()
    client_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("client.id", ondelete="CASCADE"))
    article_id: Mapped[uuid.UUID | None] = mapped_column(nullable=True)
    channel: Mapped[str] = mapped_column(String(8))
    text: Mapped[str] = mapped_column(Text)
    every: Mapped[int] = mapped_column(SmallInteger, default=1, server_default="1")
    updated_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("app_user.id", ondelete="SET NULL"), nullable=True)
    updated_at: Mapped[datetime] = _ts(default=now)


class DzenSetup(Base):
    """Подключение Дзена по шагам (dzen_setup.py, миграция 0183): метатег из Студии, подписчики и ответ Дзена со слов
    клиента. host: имя сайта, к которому это относится."""

    __tablename__ = "dzen_setup"
    __table_args__ = (
        CheckConstraint("feed_status IN ('sent', 'accepted', 'rejected')", name="ck_dzen_setup_feed_status"),
        CheckConstraint("subscribers >= 0", name="ck_dzen_setup_subscribers"),
        CheckConstraint("(feed_status IS NULL) = (feed_status_at IS NULL)", name="ck_dzen_setup_feed_status_at"),
    )
    client_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("client.id", ondelete="CASCADE"), primary_key=True)
    host: Mapped[str] = mapped_column(String(255))
    tag_code: Mapped[str | None] = mapped_column(String(200), nullable=True)
    tag_seen_at: Mapped[datetime | None] = _ts(nullable=True)  # последний раз видели метатег на главной
    site_confirmed_at: Mapped[datetime | None] = _ts(nullable=True)
    subscribers: Mapped[int | None] = mapped_column(Integer, nullable=True)
    feed_status: Mapped[str | None] = mapped_column(String(16), nullable=True)
    feed_status_at: Mapped[datetime | None] = _ts(nullable=True)
    # обход dzen_sweep.py (миграция 0189): когда проверяли, когда все условия заявки сошлись, когда лента читалась,
    # с какого времени не читается и когда о ее сбое сказали команде
    checked_at: Mapped[datetime | None] = _ts(nullable=True)
    ready_at: Mapped[datetime | None] = _ts(nullable=True)
    feed_ok_at: Mapped[datetime | None] = _ts(nullable=True)
    feed_down_at: Mapped[datetime | None] = _ts(nullable=True)
    down_told_at: Mapped[datetime | None] = _ts(nullable=True)
    updated_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("app_user.id", ondelete="SET NULL"), nullable=True)
    updated_at: Mapped[datetime] = _ts(default=now)


class DzenRepoFeed(Base):
    """Лента для Дзена файлом в репозитории сайта (dzen_repo.py, миграция 0195, Issue #1938): разрешение владельца
    проекта и что с файлом. host и repo: к какому сайту и репозиторию относится разрешение."""

    __tablename__ = "dzen_repo_feed"
    __table_args__ = (
        CheckConstraint("status IN ('on', 'open', 'stopped', 'off')", name="ck_dzen_repo_feed_status"),
        CheckConstraint("status = 'off' OR (consent_version IS NOT NULL AND consent_at IS NOT NULL)",
                        name="ck_dzen_repo_feed_consent"),
        CheckConstraint("status <> 'open' OR (mark IS NOT NULL AND next_blob IS NOT NULL)",
                        name="ck_dzen_repo_feed_open"),
    )
    client_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("client.id", ondelete="CASCADE"), primary_key=True)
    host: Mapped[str] = mapped_column(String(255))
    repo: Mapped[str] = mapped_column(String(255))
    path: Mapped[str] = mapped_column(String(400))
    consent_version: Mapped[str | None] = mapped_column(String(32), nullable=True)
    consent_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("app_user.id", ondelete="SET NULL"), nullable=True)
    consent_at: Mapped[datetime | None] = _ts(nullable=True)  # меняется с каждым разрешением: итог прежнего не пишется
    status: Mapped[str] = mapped_column(String(16))
    reason: Mapped[str | None] = mapped_column(String(32), nullable=True)
    # запрос на слияние, который сейчас открываем или ждем: случайная метка ветки и коммитов, номер, blob нового файла
    mark: Mapped[str | None] = mapped_column(String(64), nullable=True)
    pr_number: Mapped[int | None] = mapped_column(Integer, nullable=True)
    next_blob: Mapped[str | None] = mapped_column(String(40), nullable=True)
    base_blob: Mapped[str | None] = mapped_column(String(40), nullable=True)  # наш файл в основной ветке; пусто: нет
    merged_at: Mapped[datetime | None] = _ts(nullable=True)
    seen_at: Mapped[datetime | None] = _ts(nullable=True)  # когда последний раз видели наш файл в основной ветке
    live_at: Mapped[datetime | None] = _ts(nullable=True)  # когда впервые прочитали ленту на сайте
    told_at: Mapped[datetime | None] = _ts(nullable=True)  # когда сказали команде, что сайт ее не отдает
    next_at: Mapped[datetime] = _ts(default=now)
    updated_at: Mapped[datetime] = _ts(default=now)


class Publication(Base):
    """Одна строка на статью и канал. Машина состояний: docs/ARCHITECTURE.md, «Публикация без дублей»."""

    __tablename__ = "publication"
    __table_args__ = (
        UniqueConstraint("id", "client_id", name="uq_publication_id_client"),
        UniqueConstraint("article_id", "channel", name="uq_publication_article_channel"),
        UniqueConstraint("idempotency_key", name="uq_publication_key"),
        # согласованность клиента, статьи, варианта и канала держит база (миграция 0035, A-DB-02). У строки site
        # variant_id пуст, и по MATCH SIMPLE ключ варианта для нее не проверяется: пустой variant_id у остальных
        # каналов запрещает ck_publication_variant
        ForeignKeyConstraint(["article_id", "client_id"], ["article.id", "article.client_id"],
                             name="fk_publication_article"),
        ForeignKeyConstraint(["variant_id", "client_id", "article_id", "channel"],
                             ["article_variant.id", "article_variant.client_id", "article_variant.article_id",
                              "article_variant.channel"], name="fk_publication_variant"),
        CheckConstraint("status IN %s" % PUB_STATUSES, name="ck_publication_status"),
        CheckConstraint("channel IN %s" % CHANNELS, name="ck_publication_channel"),
        CheckConstraint("(channel = 'site') = (variant_id IS NULL)", name="ck_publication_variant"),
        CheckConstraint("mode IN ('auto', 'manual')", name="ck_publication_mode"),
        CheckConstraint("status <> 'publishing' OR (attempt_id IS NOT NULL AND attempt_started_at IS NOT NULL"
                        " AND heartbeat_at IS NOT NULL)", name="ck_publication_attempt"),
        Index("ix_publication_client_status", "client_id", "status"),
        # выбор клиентов с работой у публикатора (A-SCALE-01): открытых строк мало, опубликованных много
        Index("ix_publication_open", "client_id", "channel",
              postgresql_where=text("status IN ('pending', 'unknown') AND mode = 'auto'")),
        # строки, ждущие слияния PR и выхода страницы (решение 131): их проверяет шаг публикатора follow
        Index("ix_publication_awaiting", "client_id", "channel", postgresql_where=text("status = 'awaiting'")),
        Index("ix_publication_variant", "variant_id", postgresql_where=text("variant_id IS NOT NULL")),
    )
    id: Mapped[uuid.UUID] = _id()
    client_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("client.id", ondelete="CASCADE"))
    # без каскада: удалить статью или вариант с начатой публикацией нельзя (иначе повторный импорт дал бы дубль)
    article_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("article.id"))
    variant_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("article_variant.id"), nullable=True)
    channel: Mapped[str] = mapped_column(String(8))
    mode: Mapped[str] = mapped_column(String(8), default="auto")  # manual: публикует человек (раздел 14.1)
    idempotency_key: Mapped[str] = mapped_column(String(120))
    status: Mapped[str] = mapped_column(String(16), default="pending")
    attempts: Mapped[int] = mapped_column(SmallInteger, default=0)
    auto_retries_from_unknown: Mapped[int] = mapped_column(SmallInteger, default=0)
    page_checks: Mapped[int] = mapped_column(SmallInteger, default=0)  # неудачных проверок страницы статьи
    reconcile_first: Mapped[bool] = mapped_column(Boolean, default=False)  # перед повтором сверить (решение человека)
    # призыв клиента, с которым текст последний раз ушел на площадку или выдан человеку (post_calls.py, миграция 0178)
    call_text: Mapped[str | None] = mapped_column(Text, nullable=True)
    # который это пост в сети: пишется при отправке или выдаче, повтор его не меняет (post_calls.number, миграция 0186)
    post_number: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # строка сайта: подпись и номер этой статьи в Дзене, который берет ее лентой (page_call.py, миграция 0188)
    feed_call_text: Mapped[str | None] = mapped_column(Text, nullable=True)
    feed_number: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # строка сайта: адрес сайта, на который она ушла. Пишет триггер publication_site_url (миграция 0190), код только
    # читает (site_baseline.py)
    site_url: Mapped[str | None] = mapped_column(String(255), nullable=True)
    # строка была в unknown и пост мог выйти: такая строка считается начатой (импорт, удаление, предел), пока сверка
    # не скажет «не найдено» или не выйдет пост
    maybe_posted: Mapped[bool] = mapped_column(Boolean, default=False)
    reconcile_errors: Mapped[int] = mapped_column(SmallInteger, default=0)  # подряд сбоев сверки перед повтором
    # строка могла выйти в окне от копии базы до аварии (восстановление, решение 86): до сверки с площадкой по ключу
    # маркера или решения человека не захватывается (publishing/restore_guard.py)
    # server_default: старый код после отката релиза вставляет строки без этого столбца (решение 6)
    restore_check: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    not_before: Mapped[datetime | None] = _ts(nullable=True)  # пауза после 429 или ошибки проверки страницы
    attempt_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, nullable=True)
    attempt_started_at: Mapped[datetime | None] = _ts(nullable=True)
    heartbeat_at: Mapped[datetime | None] = _ts(nullable=True)
    attempt_sha256: Mapped[str | None] = mapped_column(String(64), nullable=True)  # sha256 текста, отданного адаптеру
    target: Mapped[str | None] = mapped_column(String(255), nullable=True)  # площадка первой попытки (хост, канал)
    external_id: Mapped[str | None] = mapped_column(String(255), nullable=True)
    url: Mapped[str | None] = mapped_column(String(1000), nullable=True)
    published_sha256: Mapped[str | None] = mapped_column(String(64), nullable=True)
    published_at: Mapped[datetime | None] = _ts(nullable=True)
    reconcile_after: Mapped[datetime | None] = _ts(nullable=True)
    last_reason: Mapped[str] = mapped_column(String(300), default="")
    needs_human: Mapped[bool] = mapped_column(Boolean, default=False)
    alert_pending: Mapped[bool] = mapped_column(Boolean, default=False)
    # событие оповещения (Issue #322, A-INT-01, решение 95): попытка, из-за которой оно возникло, когда возникло
    # (по часам публикатора) и сколько отправок не подтвердил Telegram; возраст до подтверждения = подтверждение минус
    # alert_since. Действительны, пока alert_pending; при новом событии (alert_pending был false) пишутся заново
    alert_attempt_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, nullable=True)
    alert_since: Mapped[datetime | None] = _ts(nullable=True)
    alert_tries: Mapped[int] = mapped_column(SmallInteger, default=0, server_default="0")
    # канал «репозиторий сайта» (решение 131): раунд PR (растет только по решению человека после закрытого PR)
    # и blob SHA нашего файла статьи (сравнивается с файлом в ветке по умолчанию после слияния:
    # правка владельца это owner_edited)
    repo_round: Mapped[int] = mapped_column(SmallInteger, default=0, server_default="0")
    repo_blob_sha: Mapped[str | None] = mapped_column(String(40), nullable=True)
    # автослияние своего PR по согласию клиента (Issue #755, миграция 0070): сколько раз GitHub отказал в слиянии
    # этого раунда (после MERGE_TRIES решает человек; новый раунд начинает счет заново)
    merge_tries: Mapped[int] = mapped_column(SmallInteger, default=0, server_default="0")
    created_at: Mapped[datetime] = _ts(default=now)
    updated_at: Mapped[datetime] = _ts(default=now)


class PublisherGuard(Base):
    """Опознание базы публикатором и запрет отправки после восстановления (Issue #373, A-DR-01, решение 86).
    Одна строка (id = 1).

    db_identity: идентификатор кластера PostgreSQL и oid базы, где публикатор работал. Копия базы, восстановленная в
    новую базу (BACKUP.md: всегда новая база, затем переименование) или на новом сервере, несет старое значение, а
    текущее другое: публикатор сам включает запрет (hold_since) и помечает очередь на сверку. Снимает запрет только
    человек (released_by). window_from: нижняя граница окна, в котором пост мог выйти без следа в базе."""

    __tablename__ = "publisher_guard"
    __table_args__ = (CheckConstraint("id = 1", name="ck_publisher_guard_single"),)
    id: Mapped[int] = mapped_column(SmallInteger, primary_key=True, autoincrement=False)
    db_identity: Mapped[str] = mapped_column(String(80))
    last_run_at: Mapped[datetime | None] = _ts(nullable=True)
    hold_since: Mapped[datetime | None] = _ts(nullable=True)
    hold_reason: Mapped[str] = mapped_column(String(64), default="")
    window_from: Mapped[datetime | None] = _ts(nullable=True)
    # круг обхода клиентов публикатором (A-SCALE-01, решение 89): последний клиент прошлой пачки; пусто = с начала
    client_cursor: Mapped[uuid.UUID | None] = mapped_column(Uuid, nullable=True)
    alert_pending: Mapped[bool] = mapped_column(Boolean, default=False)
    released_at: Mapped[datetime | None] = _ts(nullable=True)
    released_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("app_user.id", ondelete="SET NULL"), nullable=True)
    release_note: Mapped[str] = mapped_column(String(300), default="")
    updated_at: Mapped[datetime] = _ts(default=now)


class JobHealth(Base):
    """Получаются ли фоновые работы (echo_api.job_health, Issue #1635, миграция 0163): строка на работу прогона
    echo-notify или обхода внутри API. errors и failing_since считают ошибки подряд, удачный проход их обнуляет; error
    это класс ошибки без текста. alert_tried_at и alerted_at: когда пробовали сказать команде и когда сказали. Данных
    клиентов нет."""

    __tablename__ = "job_health"
    job: Mapped[str] = mapped_column(String(32), primary_key=True)
    last_run_at: Mapped[datetime] = _ts()
    last_ok_at: Mapped[datetime | None] = _ts(nullable=True)
    errors: Mapped[int] = mapped_column(Integer, default=0)
    failing_since: Mapped[datetime | None] = _ts(nullable=True)
    last_error_at: Mapped[datetime | None] = _ts(nullable=True)
    error: Mapped[str | None] = mapped_column(String(64), nullable=True)
    alert_tried_at: Mapped[datetime | None] = _ts(nullable=True)
    alerted_at: Mapped[datetime | None] = _ts(nullable=True)


class ContentImportMark(Base):
    """Последний полный импорт статей по источнику (Issue #622, A5-02, A12-03, решение 1259). Одна строка на
    источник: `release` (content/ релиза, публичные клиенты) и `ext` (закрытый ech-content, внешние клиенты).

    Хранится в базе, а не на диске сервера: после восстановления базы из копии отметка тоже из копии, поэтому
    доставка ech-content снова импортирует вершину, а снятие запрета публикатора (restore_guard.release) требует
    импорта, начатого после включения запрета. Пишет только `import-release` при коде 0 или 3 (полный проход, отказы
    только у статей в публикации). Данных клиентов нет: коммит, время, счетчик."""

    __tablename__ = "content_import_mark"
    __table_args__ = (CheckConstraint("source IN ('release', 'ext')", name="ck_content_import_mark_source"),)
    source: Mapped[str] = mapped_column(String(16), primary_key=True)
    sha: Mapped[str] = mapped_column(String(40))
    # время коммита ech-content (секунды с 1970 года); у релиза нет
    commit_time: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    missing: Mapped[int] = mapped_column(Integer, default=0)  # каталогов клиентов без записи в базе
    rc: Mapped[int] = mapped_column(SmallInteger)  # 0 или 3
    started_at: Mapped[datetime] = _ts()  # начало импорта: для запрета считается импорт, начатый после hold_since
    finished_at: Mapped[datetime] = _ts()


class RestoreUnaccepted(Base):
    """Статья, файл которой полный импорт во время запрета публикатора не принял (Issue #622, решение 1259): клиента нет
    в базе, потолок месяца, нет оплаты, остановка, черновик, отказ. До аварии она могла выйти, поэтому строка, которую
    импорт создаст позже, идет на сверку при любой дате. Прием статьи запись не удаляет (канал могут вернуть позже),
    удаляется с данными клиента.

    `key` это sha256 «имя каталога клиента/slug статьи» (restore_guard.article_key), `client_key` sha256 имени каталога:
    самих имен в таблице нет."""

    __tablename__ = "restore_unaccepted"
    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    client_key: Mapped[str] = mapped_column(String(64))
    noted_at: Mapped[datetime] = _ts()


class AuditLog(Base):
    """Журнал действий по клиенту: согласование, пауза, решения человека, смена хеша при импорте. Без ПДн и текстов."""

    __tablename__ = "audit_log"
    __table_args__ = (Index("ix_audit_log_client_at", "client_id", "created_at"),)
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    client_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("client.id", ondelete="CASCADE"))
    actor_user_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("app_user.id", ondelete="SET NULL"),
                                                             nullable=True)
    actor_role: Mapped[str] = mapped_column(String(16))  # client, admin, system
    action: Mapped[str] = mapped_column(String(64))
    object_id: Mapped[str] = mapped_column(String(64), default="")
    detail: Mapped[dict] = mapped_column(JSON().with_variant(JSONB(), "postgresql"), default=dict)
    created_at: Mapped[datetime] = _ts(default=now)


class DeletionRequest(Base):
    """Заявка владельца клиента на удаление аккаунта и данных (Issue #195, решение 79, 152-ФЗ). Заявка ничего не
    удаляет: исполнение отдельным шагом и только по разрешению владельца платформы по каждой заявке (AGENTS.md).
    Одна действующая заявка (new или approved) на клиента: частичный уникальный индекс. client_ref хранит id клиента
    текстом. После исполнения строка клиента остается обезличенной заглушкой (status deleted, id тот же), поэтому
    client_id не обнуляется; обнуляется он только при удалении клиента слиянием аккаунтов. Статус done пишет только
    исполнение (echo_api.client_delete) вместе с executed_at; withdrawn: клиент отозвал заявку до решения. Без ПДн:
    имя и почту человека не копируем, note это короткий текст админа (причина отказа, пометка; исполнение стирает)."""

    __tablename__ = "deletion_request"
    __table_args__ = (
        CheckConstraint("status IN ('new', 'approved', 'done', 'declined', 'withdrawn')",
                        name="ck_deletion_request_status"),
        Index("ux_deletion_request_active", "client_id", unique=True,
              postgresql_where=text("status IN ('new', 'approved')")),
        Index("ix_deletion_request_status", "status", "created_at"),
        # done ставит только исполнение удаления вместе с датой (миграция 0064, echo_api.client_delete)
        CheckConstraint("(status = 'done') = (executed_at IS NOT NULL)", name="ck_deletion_request_done"),
    )
    id: Mapped[uuid.UUID] = _id()
    client_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("client.id", ondelete="SET NULL"), nullable=True)
    client_ref: Mapped[str] = mapped_column(String(64))
    requested_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("app_user.id", ondelete="SET NULL"),
                                                            nullable=True)
    status: Mapped[str] = mapped_column(String(16), default="new")
    created_at: Mapped[datetime] = _ts(default=now)
    decided_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("app_user.id", ondelete="SET NULL"),
                                                          nullable=True)
    decided_at: Mapped[datetime | None] = _ts(nullable=True)
    note: Mapped[str | None] = mapped_column(String(500), nullable=True)
    withdrawn_at: Mapped[datetime | None] = _ts(nullable=True)
    # исполнение (миграция 0064, docs/DATA-DELETION.md, раздел 5): дата исполнения; когда отозваны внешние доступы
    # и итог отзыва по видам доступа (только коды, без токенов, адресов и имен; echo_api.deletion_revoke)
    executed_at: Mapped[datetime | None] = _ts(nullable=True)
    revoked_at: Mapped[datetime | None] = _ts(nullable=True)
    revoke_state: Mapped[dict | None] = mapped_column(JSON().with_variant(JSONB(), "postgresql"), nullable=True)


class VkReaderKey(Base):
    """Сервисный ключ приложения Echo AI во ВКонтакте: только чтение открытых сообществ (vk_reader, миграция 0139)."""

    __tablename__ = "vk_reader_key"
    __table_args__ = (CheckConstraint("id = 1", name="ck_vk_reader_key_single"),)
    id: Mapped[int] = mapped_column(SmallInteger, primary_key=True, autoincrement=False)
    key_enc: Mapped[bytes] = mapped_column(LargeBinary)
    key_hint: Mapped[str] = mapped_column(String(8))
    updated_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("app_user.id", ondelete="SET NULL"), nullable=True)
    updated_at: Mapped[datetime] = _ts()


class ThreadsApp(Base):
    """Приложение Echo AI в Meta для Threads: номер и секрет (threads_app, миграция 0153)."""

    __tablename__ = "threads_app"
    __table_args__ = (CheckConstraint("id = 1", name="ck_threads_app_single"),)
    id: Mapped[int] = mapped_column(SmallInteger, primary_key=True, autoincrement=False)
    app_id: Mapped[str] = mapped_column(String(32))
    secret_enc: Mapped[bytes] = mapped_column(LargeBinary)
    updated_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("app_user.id", ondelete="SET NULL"), nullable=True)
    updated_at: Mapped[datetime] = _ts()


class PlatformSecret(Base):
    """Ключ внешнего сервиса компании (не клиента), который админ вводит в кабинете: сейчас только шлюз ИИ
    (OpenAI-совместимый: шлюз Beget, routerai.ru). Решение 48, миграция 0009. С миграции 0012 еще токен бота
    уведомлений Telegram (kind = 'telegram_notify', одна строка, решение 51).

    Ключ только зашифрованным (crypto.py, TOKEN_ENC_KEY вне базы); AAD связывает шифртекст с id строки и base_url:
    смена адреса без нового ключа не расшифруется, поэтому сохраненный ключ нельзя отправить на другой адрес.
    key_hint: последние 4 символа для узнавания, только если ключ не короче 20 символов.
    """

    __tablename__ = "platform_secret"
    __table_args__ = (
        UniqueConstraint("kind", "name", name="uq_platform_secret_kind_name"),
        CheckConstraint("kind IN ('ai_gateway', 'telegram_notify')", name="ck_platform_secret_kind"),
        CheckConstraint("status IN ('unchecked', 'ok', 'unverified', 'failed')", name="ck_platform_secret_status"),
        Index("uq_platform_secret_primary", "kind", unique=True, postgresql_where="is_primary"),
    )
    id: Mapped[uuid.UUID] = _id()
    kind: Mapped[str] = mapped_column(String(32))
    name: Mapped[str] = mapped_column(String(64))
    base_url: Mapped[str] = mapped_column(String(300))
    model: Mapped[str] = mapped_column(String(200), default="")
    key_enc: Mapped[bytes] = mapped_column(LargeBinary)
    key_hint: Mapped[str] = mapped_column(String(8), default="")
    is_primary: Mapped[bool] = mapped_column(Boolean, default=False)
    status: Mapped[str] = mapped_column(String(16), default="unchecked")
    check_error: Mapped[str | None] = mapped_column(String(32), nullable=True)
    checked_at: Mapped[datetime | None] = _ts(nullable=True)
    check_claimed_at: Mapped[datetime | None] = _ts(nullable=True)  # предел «раз в 10 секунд», не дата итога
    models_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    model_found: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    created_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("app_user.id", ondelete="SET NULL"),
                                                         nullable=True)
    created_at: Mapped[datetime] = _ts(default=now)
    updated_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("app_user.id", ondelete="SET NULL"),
                                                         nullable=True)
    updated_at: Mapped[datetime] = _ts(default=now)


class PlatformAuditLog(Base):
    """Журнал действий админов вне клиентов (ключи компании, позже роли). audit_log требует client_id, а эти
    действия ничьи; клиент этот журнал не видит. Без значений ключей и ПДн: только имена, хосты и флаги."""

    __tablename__ = "platform_audit_log"
    __table_args__ = (
        Index("ix_platform_audit_log_at", "created_at"),
        Index("ix_platform_audit_log_action", "action", "object_id"),
    )
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    actor_user_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("app_user.id", ondelete="SET NULL"),
                                                             nullable=True)
    actor_role: Mapped[str] = mapped_column(String(16))  # admin, super_admin, system
    action: Mapped[str] = mapped_column(String(64))
    object_id: Mapped[str] = mapped_column(String(64), default="")
    detail: Mapped[dict] = mapped_column(JSON().with_variant(JSONB(), "postgresql"), default=dict)
    created_at: Mapped[datetime] = _ts(default=now)


class TeamAlertChat(Base):
    """Чат оповещений команды Echo AI (решение 1228, миграция 0103, docs/TELEGRAM-NOTIFY.md).

    Одна строка `team`. Суперадмин в админке получает одноразовый код (в базе только sha256, срок 30 минут), пишет боту
    `/start team-<код>`, и webhook записывает id чата сюда: искать id вручную и класть его в
    TELEGRAM_ALERT_CHAT_ID не нужно. echo_api.alerts берет чат отсюда, а если не привязан, из окружения.
    Клиентского здесь нет.
    """

    __tablename__ = "team_alert_chat"
    __table_args__ = (
        CheckConstraint("name = 'team'", name="ck_team_alert_chat_name"),
        CheckConstraint("chat_type IS NULL OR chat_type IN ('private', 'group', 'supergroup')",
                        name="ck_team_alert_chat_type"),
        CheckConstraint("(tg_chat_id IS NULL) = (chat_type IS NULL) AND (tg_chat_id IS NULL) = (linked_at IS NULL)",
                        name="ck_team_alert_chat_linked"),
        CheckConstraint("(code_sha256 IS NULL) = (code_expires_at IS NULL)", name="ck_team_alert_chat_code"),
    )
    name: Mapped[str] = mapped_column(String(16), primary_key=True)
    code_sha256: Mapped[bytes | None] = mapped_column(LargeBinary, nullable=True)
    code_expires_at: Mapped[datetime | None] = _ts(nullable=True)
    tg_chat_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    chat_type: Mapped[str | None] = mapped_column(String(16), nullable=True)
    # тема супергруппы (миграция 0142); у личного чата и обычной группы не читается (tg_target.make)
    tg_thread_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    # как группа и тема называются в Telegram (миграция 0148): из ответа на сообщение бота, только для экрана
    chat_title: Mapped[str | None] = mapped_column(String(128), nullable=True)
    topic_name: Mapped[str | None] = mapped_column(String(128), nullable=True)
    linked_at: Mapped[datetime | None] = _ts(nullable=True)
    updated_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("app_user.id", ondelete="SET NULL"),
                                                         nullable=True)
    updated_at: Mapped[datetime] = _ts(default=now)


class BankFeed(Base):
    """Сообщения о приходах на счет компании (Issue #1595, миграция 0128, echo_api.bank_income). Одна строка `bank`.

    Токен банка только зашифрованным. accounts: названия счетов, последние 4 цифры и код отказа по счету. Сумм,
    плательщиков и полных номеров счетов нет.
    """

    __tablename__ = "bank_feed"
    __table_args__ = (
        CheckConstraint("name = 'bank'", name="ck_bank_feed_name"),
        CheckConstraint("(tg_chat_id IS NULL) = (linked_at IS NULL)", name="ck_bank_feed_linked"),
        CheckConstraint("(code_sha256 IS NULL) = (code_expires_at IS NULL)", name="ck_bank_feed_code"),
    )
    name: Mapped[str] = mapped_column(String(16), primary_key=True)
    token_enc: Mapped[bytes] = mapped_column(LargeBinary)
    token_hint: Mapped[str] = mapped_column(String(8))
    show_payer: Mapped[bool] = mapped_column(Boolean, default=False, server_default=sa.false())
    code_sha256: Mapped[bytes | None] = mapped_column(LargeBinary, nullable=True)
    code_expires_at: Mapped[datetime | None] = _ts(nullable=True)
    tg_chat_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    # тема супергруппы (миграция 0141); у личного чата и обычной группы не читается (tg_target.make)
    tg_thread_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    linked_at: Mapped[datetime | None] = _ts(nullable=True)
    # чей это чат: перестал быть суперадмином, приходы туда больше не идут
    linked_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("app_user.id", ondelete="SET NULL"), nullable=True)
    since_at: Mapped[datetime | None] = _ts(nullable=True)  # с какой минуты шлем приходы; перенос чата не меняет
    ok_at: Mapped[datetime | None] = _ts(nullable=True)  # последний проход, в котором прочитано и отправлено все
    error: Mapped[str | None] = mapped_column(String(32), nullable=True)
    told: Mapped[str | None] = mapped_column(String(16), nullable=True)  # о какой причине уже сказали в чат
    accounts: Mapped[list] = mapped_column(JSON().with_variant(JSONB(), "postgresql"), default=list,
                                           server_default=sa.text("'[]'"))
    # операции каких счетов получать: ключи account_key, миграция 0136. NULL: всех, и новых тоже
    only: Mapped[list | None] = mapped_column(
        JSON(none_as_null=True).with_variant(JSONB(none_as_null=True), "postgresql"), nullable=True)
    # какие счета показывать в «Финансах» и о каких писать в Telegram, миграция 0184. NULL: те же, что в only
    shown: Mapped[list | None] = mapped_column(
        JSON(none_as_null=True).with_variant(JSONB(none_as_null=True), "postgresql"), nullable=True)
    notify: Mapped[list | None] = mapped_column(
        JSON(none_as_null=True).with_variant(JSONB(none_as_null=True), "postgresql"), nullable=True)
    # «Финансы» (finance.bank_sync, миграция 0132): когда последний раз читали выписку и чем кончилось
    ledger_at: Mapped[datetime | None] = _ts(nullable=True)
    ledger_error: Mapped[str | None] = mapped_column(String(32), nullable=True)
    updated_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("app_user.id", ondelete="SET NULL"),
                                                         nullable=True)
    updated_at: Mapped[datetime] = _ts(default=now, server_default=sa.func.now())


class BankIncomeSeen(Base):
    """Показанные поступления, 60 дней: sha256 номера счета и операции и HMAC содержания (bank_income._plan)."""

    __tablename__ = "bank_income_seen"
    op_sha256: Mapped[bytes] = mapped_column(LargeBinary, primary_key=True)
    seen_at: Mapped[datetime] = _ts()


class StaffChat(Base):
    """Личный Telegram сотрудника для диагностики сайтов (notify.site_bot, миграция 0135). Код только как sha256."""

    __tablename__ = "staff_chat"
    __table_args__ = (
        UniqueConstraint("code_sha256", name="uq_staff_chat_code"),
        UniqueConstraint("tg_chat_id", name="uq_staff_chat_tg"),
        CheckConstraint("(code_sha256 IS NULL) = (code_expires_at IS NULL)", name="ck_staff_chat_code"),
        CheckConstraint("(tg_chat_id IS NULL) = (linked_at IS NULL)", name="ck_staff_chat_linked"),
    )
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("app_user.id", ondelete="CASCADE"), primary_key=True)
    code_sha256: Mapped[bytes | None] = mapped_column(LargeBinary, nullable=True)
    code_expires_at: Mapped[datetime | None] = _ts(nullable=True)
    tg_chat_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    linked_at: Mapped[datetime | None] = _ts(nullable=True)


class StaffAuditSend(Base):
    """Просьба сотрудника прислать отчет в Telegram (миграция 0135). Незакрытая просьба на отчет у человека одна.
    Удаляется вместе с отчетом или сотрудником. tg_chat_id: группа, где просили (миграция 0138), пусто: личный чат."""

    __tablename__ = "staff_audit_send"
    __table_args__ = (
        CheckConstraint("status IN ('pending', 'sending', 'sent', 'failed', 'cancelled')",
                        name="ck_staff_audit_send_status"),
        Index("uq_staff_audit_send_open", "report_id", "user_id", unique=True,
              postgresql_where=text("status IN ('pending', 'sending')")),
        Index("ix_staff_audit_send_user", "user_id"),
    )
    id: Mapped[uuid.UUID] = _id()
    report_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("audit_report.id", ondelete="CASCADE"))
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("app_user.id", ondelete="CASCADE"))
    status: Mapped[str] = mapped_column(String(10), default="pending", server_default="pending")
    attempts: Mapped[int] = mapped_column(SmallInteger, default=0, server_default="0")
    created_at: Mapped[datetime] = _ts(default=now, server_default=sa.func.now())
    claimed_at: Mapped[datetime | None] = _ts(nullable=True)
    not_before: Mapped[datetime | None] = _ts(nullable=True)
    tg_chat_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    tg_thread_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)


class AccessGrant(Base):
    """Допуск по логину Яндекса или e-mail до того, как человек вошел (решение 52, миграция 0010).

    kind: signup (можно зарегистрироваться при режиме «по списку»), admin_invite (при первом входе человек
    получает роль admin; срок 7 дней) или client_invite (приглашение клиента из раздела «Клиенты», миграция 0083:
    регистрация при любом режиме, срок 14 дней, при регистрации название компании и тариф из приглашения, см.
    echo_api.client_invites). identity: нормализованный ключ «ya:<логин>» или «email:<адрес>» (access.identity_of),
    почта на домене Яндекса сводится к логину. Клиент эту таблицу не видит.
    """

    __tablename__ = "access_grant"
    __table_args__ = (
        UniqueConstraint("kind", "identity", name="uq_access_grant_kind_identity"),
        CheckConstraint("kind IN ('signup', 'admin_invite', 'client_invite')", name="ck_access_grant_kind"),
        CheckConstraint("kind = 'client_invite' OR (company IS NULL AND site_url IS NULL AND plan_id IS NULL)",
                        name="ck_access_grant_client_fields"),
        CheckConstraint("kind <> 'client_invite' OR expires_at IS NOT NULL", name="ck_access_grant_client_expires"),
        CheckConstraint("mail_count BETWEEN 0 AND 100", name="ck_access_grant_mail_count"),
    )
    id: Mapped[uuid.UUID] = _id()
    kind: Mapped[str] = mapped_column(String(16))
    identity: Mapped[str] = mapped_column(String(330))
    label: Mapped[str] = mapped_column(String(320), default="")  # как ввел суперадмин: для показа, не для сравнения
    created_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("app_user.id", ondelete="SET NULL"),
                                                         nullable=True)
    created_at: Mapped[datetime] = _ts(default=now)
    expires_at: Mapped[datetime | None] = _ts(nullable=True)
    used_at: Mapped[datetime | None] = _ts(nullable=True)
    used_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("app_user.id", ondelete="SET NULL"),
                                                      nullable=True)
    # только client_invite (миграция 0083): что админ указал при приглашении. Компания становится названием клиента,
    # тариф назначается пакетом при регистрации; сайт только для админа (адрес сайта клиент вводит сам).
    company: Mapped[str | None] = mapped_column(String(200), nullable=True)
    site_url: Mapped[str | None] = mapped_column(String(255), nullable=True)
    plan_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("service_plan.id", ondelete="SET NULL", name="fk_access_grant_plan"), nullable=True)
    # след последнего письма приглашения: статус приема (client_invite_mail.STATUSES), время и число попыток
    mail_status: Mapped[str | None] = mapped_column(String(16), nullable=True)
    mail_sent_at: Mapped[datetime | None] = _ts(nullable=True)
    mail_count: Mapped[int] = mapped_column(SmallInteger, default=0, server_default="0")
    # только client_invite (миграция 0096, решение 945, п. 7): контакт и телефон (при регистрации переносятся в
    # контакт клиента), внутренний комментарий, начало обслуживания и условия пакета. Проверки в миграции 0096.
    contact_name: Mapped[str | None] = mapped_column(String(200), nullable=True)
    contact_phone: Mapped[str | None] = mapped_column(String(32), nullable=True)
    note: Mapped[str | None] = mapped_column(String(500), nullable=True)
    start_mode: Mapped[str | None] = mapped_column(String(8), nullable=True)  # signup | admin | date
    start_on: Mapped[date | None] = mapped_column(Date, nullable=True)
    package_kind: Mapped[str | None] = mapped_column(String(8), nullable=True)  # paid | trial | free
    price_minor: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    term_months: Mapped[int | None] = mapped_column(SmallInteger, nullable=True)
    trial_days: Mapped[int | None] = mapped_column(SmallInteger, nullable=True)
    package_applied_at: Mapped[datetime | None] = _ts(nullable=True)
    # клиент, созданный регистрацией по этому приглашению: «Тариф ждет активации» только у него (приемка PR 990, С1).
    # Без внешнего ключа: ссылка на client из данных человека нарушила бы правила слияния аккаунтов (решение 50)
    invited_client_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, nullable=True)


class PlatformSetting(Base):
    """Настройки платформы, которые суперадмин меняет в кабинете (сейчас только signup_mode). Нет строки: действует
    значение из окружения сервера (ECHO_SIGNUP)."""

    __tablename__ = "platform_setting"
    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    value: Mapped[str] = mapped_column(String(64))
    updated_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("app_user.id", ondelete="SET NULL"),
                                                         nullable=True)
    updated_at: Mapped[datetime] = _ts(default=now)


class AdminAccess(Base):
    """Открытый админу раздел админки (решение 52). Строка = доступ. super_admin видит все без строк; у client строк
    нет (снятие роли admin удаляет все). Ключи разделов: access.SECTIONS."""

    __tablename__ = "admin_access"
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("app_user.id", ondelete="CASCADE"), primary_key=True)
    section: Mapped[str] = mapped_column(String(32), primary_key=True)
    granted_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("app_user.id", ondelete="SET NULL"),
                                                         nullable=True)
    granted_at: Mapped[datetime] = _ts(default=now)


# ---------- бот уведомлений в Telegram (решение 51, docs/TELEGRAM-NOTIFY.md, миграция 0012) ----------

NOTIFY_CHAT_TYPES = "('private', 'group', 'supergroup', 'channel')"
NOTIFY_CHAT_STATUSES = "('active', 'stopped', 'blocked', 'unlinked')"
NOTIFY_REASONS = "('user_blocked', 'bot_removed', 'chat_not_found', 'no_rights', 'stop_command', 'unlinked')"
NOTIFY_FREQUENCIES = "('daily1', 'daily2', 'daily3', 'weekly')"
# weekly_report и monthly_report: отчет за неделю и за месяц (миграции 0072, 0131); остальные виды это сводки
NOTIFY_KINDS_SQL = "ARRAY['published', 'awaiting', 'connections', 'weekly_report', 'monthly_report']::varchar[]"
NOTIFY_MESSAGE_STATUSES = "('pending', 'sending', 'sent', 'skipped', 'cancelled', 'failed', 'unknown')"


class NotifyChat(Base):
    """Привязанный чат клиента и его настройки: одна подписка на чат."""

    __tablename__ = "notify_chat"
    __table_args__ = (
        UniqueConstraint("id", "client_id", name="uq_notify_chat_id_client"),
        UniqueConstraint("client_id", "tg_chat_id", name="uq_notify_chat_client_tg"),
        CheckConstraint("chat_type IN %s" % NOTIFY_CHAT_TYPES, name="ck_notify_chat_type"),
        CheckConstraint("status IN %s" % NOTIFY_CHAT_STATUSES, name="ck_notify_chat_status"),
        CheckConstraint("status_reason IS NULL OR status_reason IN %s" % NOTIFY_REASONS, name="ck_notify_chat_reason"),
        CheckConstraint("frequency IN %s" % NOTIFY_FREQUENCIES, name="ck_notify_chat_frequency"),
        CheckConstraint("kinds <@ %s" % NOTIFY_KINDS_SQL, name="ck_notify_chat_kinds"),
        Index("ix_notify_chat_tg", "tg_chat_id"),
    )
    id: Mapped[uuid.UUID] = _id()
    client_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("client.id", ondelete="CASCADE"))
    tg_chat_id: Mapped[int] = mapped_column(BigInteger)
    chat_type: Mapped[str] = mapped_column(String(16))
    title: Mapped[str | None] = mapped_column(String(128), nullable=True)  # личный чат: пусто, имя не храним
    tg_thread_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)  # тема форум-группы; пусто: общий чат
    status: Mapped[str] = mapped_column(String(16), default="active", server_default="active")
    status_reason: Mapped[str | None] = mapped_column(String(32), nullable=True)
    frequency: Mapped[str] = mapped_column(String(16), default="daily1", server_default="daily1")
    kinds: Mapped[list[str]] = mapped_column(ARRAY(String(16)), default=list, server_default="{}")
    consent_at: Mapped[datetime | None] = _ts(nullable=True)
    consent_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("app_user.id", ondelete="SET NULL"),
                                                         nullable=True)
    paused_at: Mapped[datetime | None] = _ts(nullable=True)
    linked_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("app_user.id", ondelete="SET NULL"),
                                                        nullable=True)
    linked_at: Mapped[datetime] = _ts(default=now)
    last_sent_at: Mapped[datetime | None] = _ts(nullable=True)


class NotifyLinkCode(Base):
    """Одноразовый код привязки чата. В базе только sha256: сам код показан владельцу один раз."""

    __tablename__ = "notify_link_code"
    __table_args__ = (
        ForeignKeyConstraint(["used_chat", "client_id"], ["notify_chat.id", "notify_chat.client_id"],
                             ondelete="SET NULL (used_chat)", name="fk_notify_link_code_used_chat_client"),
        CheckConstraint("purpose IN ('private', 'group', 'channel')", name="ck_notify_code_purpose"),
        Index("ix_notify_link_code_client_at", "client_id", "created_at"),
    )
    id: Mapped[uuid.UUID] = _id()
    client_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("client.id", ondelete="CASCADE"))
    created_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("app_user.id", ondelete="SET NULL"),
                                                         nullable=True)
    purpose: Mapped[str] = mapped_column(String(8))
    code_sha256: Mapped[bytes] = mapped_column(LargeBinary(32), unique=True)
    created_at: Mapped[datetime] = _ts(default=now)
    expires_at: Mapped[datetime] = _ts()
    used_at: Mapped[datetime | None] = _ts(nullable=True)
    used_chat: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("notify_chat.id", ondelete="SET NULL"),
                                                        nullable=True)
    # код выдан кнопкой «Подключить группу» у отчета сайта: погашение сразу включает чату недельный отчет
    report: Mapped[bool | None] = mapped_column(Boolean, nullable=True)


class NotifyMessage(Base):
    """Очередь сводок и защита от дублей: один слот чата это одна строка (UNIQUE chat_id, slot_at)."""

    __tablename__ = "notify_message"
    __table_args__ = (
        ForeignKeyConstraint(["chat_id", "client_id"], ["notify_chat.id", "notify_chat.client_id"], ondelete="CASCADE",
                             name="fk_notify_message_chat_id_client"),
        UniqueConstraint("chat_id", "slot_at", name="uq_notify_message_slot"),
        CheckConstraint("status IN %s" % NOTIFY_MESSAGE_STATUSES, name="ck_notify_message_status"),
        Index("ix_notify_message_status", "status"),
        Index("ix_notify_message_client", "client_id"),
    )
    id: Mapped[uuid.UUID] = _id()
    client_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("client.id", ondelete="CASCADE"))
    chat_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("notify_chat.id", ondelete="CASCADE"))
    slot_at: Mapped[datetime] = _ts()
    window_from: Mapped[datetime] = _ts()
    window_to: Mapped[datetime] = _ts()
    text: Mapped[str] = mapped_column(Text)
    rich: Mapped[str | None] = mapped_column(Text, nullable=True)  # та же сводка таблицами (HTML сообщений Bot API)
    text_sha256: Mapped[str] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(String(16), default="pending", server_default="pending")
    attempts: Mapped[int] = mapped_column(SmallInteger, default=0, server_default="0")
    not_before: Mapped[datetime | None] = _ts(nullable=True)
    send_started_at: Mapped[datetime | None] = _ts(nullable=True)
    tg_message_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    error: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_at: Mapped[datetime] = _ts(default=now)


class NotifyReportMessage(Base):
    """Очередь отчетов в Telegram (Issue #722, B5.9, docs/WEEKLY-REPORT.md, 7.2, миграции 0072 и 0131).

    period: week, month или пример (week_sample, month_sample); week_start это первый день периода, у примера день
    нажатия. rich: тот же отчет таблицей (HTML сообщений Bot API); text уходит, если Telegram таблицу не принял.

    Отдельно от notify_message: у сводок ключ (chat_id, slot_at), отчет в слот 10:00 вытеснил бы сводку, а его window_to
    сдвинул бы окно следующей сводки. Ключ (chat_id, week_start): одно сообщение на неделю проекта в чат, пересборка
    недели его не повторяет. Строка создается при сборке недели в свой срок (weekly_report.build_week) для чатов с видом
    weekly_report; text хранится готовым и не содержит чисел Google (решение 1507, #483). not_before: самое
    раннее время отправки (10:00 по Москве или позже, при 429 пауза); expires_at: не отправлено до этого времени
    значит cancelled/expired (48 часов от сборки). status: pending, sending, sent, skipped (сказать нечего), cancelled,
    failed, unknown (результат отправки неизвестен: повтора нет)."""

    __tablename__ = "notify_report_message"
    __table_args__ = (
        ForeignKeyConstraint(["chat_id", "client_id"], ["notify_chat.id", "notify_chat.client_id"], ondelete="CASCADE",
                             name="fk_notify_report_message_chat_id_client"),
        UniqueConstraint("chat_id", "period", "week_start", name="uq_notify_report_week"),
        CheckConstraint("status IN %s" % NOTIFY_MESSAGE_STATUSES, name="ck_notify_report_status"),
        CheckConstraint("period <> 'week' OR EXTRACT(ISODOW FROM week_start) = 1", name="ck_notify_report_monday"),
        CheckConstraint("period IN ('week', 'month', 'week_sample', 'month_sample')", name="ck_notify_report_period"),
        Index("ix_notify_report_status", "status"),
        Index("ix_notify_report_client_week", "client_id", "week_start"),
    )
    id: Mapped[uuid.UUID] = _id()
    client_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("client.id", ondelete="CASCADE"))
    chat_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("notify_chat.id", ondelete="CASCADE"))
    period: Mapped[str] = mapped_column(String(16), default="week", server_default="week")
    week_start: Mapped[date] = mapped_column(Date)
    text: Mapped[str] = mapped_column(Text)
    rich: Mapped[str | None] = mapped_column(Text, nullable=True)
    text_sha256: Mapped[str] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(String(16), default="pending", server_default="pending")
    attempts: Mapped[int] = mapped_column(SmallInteger, default=0, server_default="0")
    not_before: Mapped[datetime | None] = _ts(nullable=True)
    expires_at: Mapped[datetime] = _ts()
    send_started_at: Mapped[datetime | None] = _ts(nullable=True)
    tg_message_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    error: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_at: Mapped[datetime] = _ts(default=now)


class NotifyTgUpdate(Base):
    """Принятые update_id Telegram: повтор доставки не обрабатывается дважды. Не клиентская таблица."""

    __tablename__ = "notify_tg_update"
    update_id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=False)
    received_at: Mapped[datetime] = _ts(default=now)


# ---------- бесплатный аудит по адресу сайта на лендинге (решение 59) ----------

AUDIT_STATUSES = "('queued', 'running', 'done', 'failed')"
AUDIT_CONTACT_KINDS = "('telegram', 'phone')"
AUDIT_LEAD_STATUSES = "('new', 'in_work', 'done')"


class AuditReport(Base):
    """Отчет бесплатного аудита: один случайный ключ = один отчет (в базе только sha256 ключа). Не клиентская
    таблица: посетитель лендинга аккаунта не имеет; client_id заполняется, когда отчет привязан при регистрации.
    Заявка (контакт и согласие) лежит в той же строке: один отчет = не больше одной заявки. Контакт хранится
    зашифрованным и в журнал не попадает."""

    __tablename__ = "audit_report"
    __table_args__ = (
        UniqueConstraint("key_sha256", name="uq_audit_report_key"),
        CheckConstraint("status IN %s" % AUDIT_STATUSES, name="ck_audit_report_status"),
        CheckConstraint("contact_kind IS NULL OR contact_kind IN %s" % AUDIT_CONTACT_KINDS,
                        name="ck_audit_report_contact_kind"),
        CheckConstraint(
            "(contact_kind IS NULL) = (contact_enc IS NULL) AND (contact_kind IS NULL) = (consent_version IS NULL) "
            "AND (contact_kind IS NULL) = (lead_at IS NULL)", name="ck_audit_report_lead_whole"),
        # статус заявки из известного набора или пусто (миграция 0024)
        CheckConstraint("lead_status IS NULL OR lead_status IN %s" % AUDIT_LEAD_STATUSES,
                        name="ck_audit_report_lead_status"),
        Index("ix_audit_report_host", "host", "finished_at"),
        Index("ix_audit_report_created", "created_at"),
        # срок хранения заявок: выборка просроченных не обходит таблицу целиком (миграция 0024)
        Index("ix_audit_report_lead_at", "lead_at", postgresql_where=text("lead_at IS NOT NULL")),
        # отчеты клиента кабинета: список, счетчик предела и ON DELETE SET NULL не обходят таблицу (миграция 0029)
        Index("ix_audit_report_client", "client_id", postgresql_where=text("client_id IS NOT NULL")),
        # одноразовый токен привязки: поиск по sha256, строк с токеном единицы (миграция 0029)
        Index("uq_audit_report_claim_token", "claim_token_sha256", unique=True,
              postgresql_where=text("claim_token_sha256 IS NOT NULL")),
        # проверки, которые запустил сотрудник для продажи: список в админке (миграция 0133)
        Index("ix_audit_report_staff", "staff_at", postgresql_where=text("staff_at IS NOT NULL")),
    )
    id: Mapped[uuid.UUID] = _id()
    key_sha256: Mapped[str] = mapped_column(String(64))
    host: Mapped[str] = mapped_column(String(255))  # без www, punycode
    url: Mapped[str] = mapped_column(String(300))
    status: Mapped[str] = mapped_column(String(10), default="queued", server_default="queued")
    site_status: Mapped[str | None] = mapped_column(String(16), nullable=True)
    result: Mapped[dict | None] = mapped_column(JSON().with_variant(JSONB(), "postgresql"), nullable=True)
    # ход обхода страниц (stage, pages_checked, pages_total), пока проверка идет
    progress: Mapped[dict | None] = mapped_column(JSON().with_variant(JSONB(), "postgresql"), nullable=True)
    checked_at: Mapped[datetime | None] = _ts(nullable=True)  # когда сервер реально смотрел сайт
    error_code: Mapped[str | None] = mapped_column(String(16), nullable=True)
    copied_from: Mapped[uuid.UUID | None] = mapped_column(Uuid, nullable=True)  # свежий отчет по тому же сайту
    created_at: Mapped[datetime] = _ts(default=now)
    finished_at: Mapped[datetime | None] = _ts(nullable=True)
    contact_kind: Mapped[str | None] = mapped_column(String(8), nullable=True)
    contact_enc: Mapped[bytes | None] = mapped_column(LargeBinary, nullable=True)
    consent_version: Mapped[str | None] = mapped_column(String(32), nullable=True)
    lead_at: Mapped[datetime | None] = _ts(nullable=True)
    lead_status: Mapped[str | None] = mapped_column(String(12), nullable=True)  # new | in_work | done (решает менеджер)
    client_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("client.id", ondelete="SET NULL"), nullable=True)
    claimed_at: Mapped[datetime | None] = _ts(nullable=True)
    # одноразовый токен привязки к кабинету (решение 81): в базе только sha256, сам токен знает посетитель
    claim_token_sha256: Mapped[str | None] = mapped_column(String(64), nullable=True)
    claim_token_expires_at: Mapped[datetime | None] = _ts(nullable=True)
    # проверку сайта потенциального клиента запустил сотрудник из админки (sales_audit): заявки и ключа у нее нет
    staff_at: Mapped[datetime | None] = _ts(nullable=True)
    staff_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("app_user.id", ondelete="SET NULL"), nullable=True)
    page: Mapped[str | None] = mapped_column(String(80), nullable=True)  # страница echo-ai.tech с формой (audit_source)
    # пробная заявка команды: в воронку и в счет оплат по заявкам не входит (миграция 0198)
    is_test: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())


class AuditMail(Base):
    """Почта в заявке диагностики (echo_api.lead_mail): необязательная, живет и удаляется вместе с заявкой. Адрес
    зашифрован. news_version: версия текста, по которому человек согласился на советы и предложения; согласие
    действует после confirmed_at (кнопка по ссылке из письма) и до stopped_at."""

    __tablename__ = "audit_mail"
    __table_args__ = (
        CheckConstraint("state IN ('unknown', 'sent', 'failed', 'limited')", name="ck_audit_mail_state"),
        CheckConstraint("news_version IS NOT NULL OR (confirmed_at IS NULL AND stopped_at IS NULL)",
                        name="ck_audit_mail_news"),
    )
    id: Mapped[uuid.UUID] = _id()
    report_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("audit_report.id", ondelete="CASCADE"), unique=True)
    email_enc: Mapped[bytes] = mapped_column(LargeBinary)
    state: Mapped[str] = mapped_column(String(8))  # что стало с письмом, в котором отчет
    news_version: Mapped[str | None] = mapped_column(String(32), nullable=True)
    confirmed_at: Mapped[datetime | None] = _ts(nullable=True)
    stopped_at: Mapped[datetime | None] = _ts(nullable=True)
    created_at: Mapped[datetime] = _ts(default=now)


class AuditHit(Base):
    """Счетчик обращений для лимитов открытого адреса аудита. subject = HMAC адреса посетителя (не сам адрес) или
    домен. Строки старше суток удаляются при очередном запросе."""

    __tablename__ = "audit_hit"
    __table_args__ = (Index("ix_audit_hit_subject", "kind", "subject", "at"), Index("ix_audit_hit_at", "at"))
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    kind: Mapped[str] = mapped_column(String(12))
    subject: Mapped[str] = mapped_column(String(64))
    at: Mapped[datetime] = _ts(default=now)


class ArticleResult(Base):
    """Результаты по вышедшей статье (Issue #453, решение 126, миграция 0045): строка на публикацию, источник, отрезок.

    source google_search: показы, клики, CTR (доля), средняя позиция страницы из Search Console за отрезок
    after7/after28 (первые 7 и 28 дней с даты выхода) или before7/before28 (такие же отрезки до выхода); отрезок
    записывается один раз, когда он весь закончился и данные окончательные (3 дня задержки), и больше не меняется.
    source yandex_index: отрезок index, состояние страницы в поиске Яндекса (state) на дату проверки; строка
    обновляется каждым прогоном Вебмастера. source yandex_search (решение 154, миграция 0062): показы, клики, CTR и
    оценка средней позиции из мониторинга запросов Вебмастера за after7/after28, собранные из дней ArticleSearchDay;
    status error с error = gap: день отрезка не прочитан окончательным и уже вне двух недель истории Яндекса.
    status no_rows: источник ответил без строк (нет данных, не ноль).
    Пишет только сборщик (echo_api.article_results); токенов и ответов поставщиков здесь нет."""

    __tablename__ = "article_result"
    __table_args__ = (
        ForeignKeyConstraint(["publication_id", "client_id"], ["publication.id", "publication.client_id"],
                             ondelete="CASCADE", name="fk_article_result_publication_id_client"),
        CheckConstraint("source IN ('google_search', 'yandex_index', 'yandex_search')",
                        name="ck_article_result_source"),
        CheckConstraint("span IN ('after7', 'after28', 'before7', 'before28', 'index')", name="ck_article_result_span"),
        CheckConstraint("status IN ('ok', 'no_rows', 'error')", name="ck_article_result_status"),
        CheckConstraint("(status = 'error') = (error IS NOT NULL)", name="ck_article_result_error"),
        CheckConstraint("(source = 'yandex_index') = (span = 'index')", name="ck_article_result_span_source"),
        CheckConstraint("status <> 'ok' OR source <> 'google_search' OR (impressions IS NOT NULL"
                        " AND clicks IS NOT NULL)", name="ck_article_result_google_ok"),
        CheckConstraint("status <> 'ok' OR source <> 'yandex_search' OR (impressions IS NOT NULL"
                        " AND clicks IS NOT NULL)", name="ck_article_result_yandex_ok"),
        CheckConstraint("source <> 'yandex_search' OR span IN ('after7', 'after28')",
                        name="ck_article_result_yandex_span"),
        CheckConstraint("status <> 'ok' OR source <> 'yandex_index' OR state IN ('in_search', 'not_in_search')",
                        name="ck_article_result_index_ok"),
        CheckConstraint("status = 'ok' OR (impressions IS NULL AND clicks IS NULL AND ctr IS NULL"
                        " AND position IS NULL AND state IS NULL)", name="ck_article_result_empty"),
        Index("ix_article_result_client", "client_id"),
    )
    publication_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("publication.id", ondelete="CASCADE"),
                                                      primary_key=True)
    source: Mapped[str] = mapped_column(String(16), primary_key=True)
    span: Mapped[str] = mapped_column(String(8), primary_key=True)
    client_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("client.id", ondelete="CASCADE"))
    subject: Mapped[str] = mapped_column(String(300))  # сайт Search Console или Вебмастера, откуда числа
    status: Mapped[str] = mapped_column(String(8))
    impressions: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    clicks: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    ctr: Mapped[float | None] = mapped_column(Float, nullable=True)  # доля 0..1, как отдает Search Console
    position: Mapped[float | None] = mapped_column(Float, nullable=True)
    state: Mapped[str | None] = mapped_column(String(16), nullable=True)
    period_from: Mapped[date | None] = mapped_column(Date, nullable=True)
    period_to: Mapped[date | None] = mapped_column(Date, nullable=True)
    fetched_at: Mapped[datetime] = _ts(default=now)
    attempted_at: Mapped[datetime] = _ts(default=now)
    error: Mapped[str | None] = mapped_column(String(32), nullable=True)


class YandexQaDay(Base):
    """День мониторинга запросов Вебмастера клиента (Issue #608, решение 154, миграция 0062): когда день последний раз
    прочитан целиком (все страницы выдачи по адресам, уникальных адресов столько же, сколько count), сколько дней было
    дню в этом чтении (read_age = дата чтения UTC минус день) и суммы показов и кликов всего сайта за день (по ним
    видно, пересматривает ли Яндекс прошлые дни; адресов здесь нет). День засчитывается в отрезок статьи, только если
    read_age не меньше порога окончательности (article_results.final_days). Пишет только сборщик Вебмастера."""

    __tablename__ = "yandex_qa_day"
    __table_args__ = (
        CheckConstraint("read_age >= 0 AND read_age < 60", name="ck_yandex_qa_day_age"),
        CheckConstraint("impressions >= 0 AND clicks >= 0", name="ck_yandex_qa_day_counts"),
        CheckConstraint("(impressions IS NULL) = (clicks IS NULL)", name="ck_yandex_qa_day_sums"),
    )
    client_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("client.id", ondelete="CASCADE"), primary_key=True)
    day: Mapped[date] = mapped_column(Date, primary_key=True)
    subject: Mapped[str] = mapped_column(String(300))  # сайт Вебмастера, откуда день
    read_at: Mapped[datetime] = _ts(default=now)
    read_age: Mapped[int] = mapped_column(SmallInteger)
    # суммы сайта; NULL: день отмечен чтением с неверной чужой строкой, суммы неполные и для пересмотра не годятся
    impressions: Mapped[int | None] = mapped_column(BigInteger)
    clicks: Mapped[int | None] = mapped_column(BigInteger)


class YandexQaRun(Base):
    """Что чтение мониторинга запросов показало о пересмотре прошлых дней (Issue #2069, миграция 0194): строка на
    клиента и день чтения (UTC). checked_days: дней с показами, сравненных со вчерашним чтением; revised_days: у
    скольких дней суммы сайта изменились; revised_age: возраст самого старого из них. Показов, кликов и адресов здесь
    нет. По строкам всех клиентов сервер ставит порог окончательности дня (article_results.measured_final)."""

    __tablename__ = "yandex_qa_run"
    __table_args__ = (
        CheckConstraint("checked_days >= 0 AND revised_days >= 0", name="ck_yandex_qa_run_days"),
        CheckConstraint("revised_age >= 0 AND revised_age < 60", name="ck_yandex_qa_run_age"),
        CheckConstraint("(revised_days = 0) = (revised_age IS NULL)", name="ck_yandex_qa_run_revised"),
        Index("ix_yandex_qa_run_read_day", "read_day"),
    )
    client_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("client.id", ondelete="CASCADE"), primary_key=True)
    read_day: Mapped[date] = mapped_column(Date, primary_key=True)
    checked_days: Mapped[int] = mapped_column(SmallInteger)
    revised_days: Mapped[int] = mapped_column(SmallInteger)
    revised_age: Mapped[int | None] = mapped_column(SmallInteger)


class ArticleSearchDay(Base):
    """Показы и клики Яндекса по адресу вышедшей статьи за один день (Issue #608, решение 154, миграция 0062): строка
    из того же полного чтения, что записало YandexQaDay клиента за этот день (оба пишутся одной транзакцией, прежние
    строки дня заменяются). Строку получает каждая статья, участвовавшая в чтении; нули = Яндекс не прислал адрес за
    день. Нет строки при прочитанном дне = статья в чтение не входила (вне охвата), не ноль (решение о границах
    статьи и охвате, Issue #863). Только адреса наших статей; запросы и чужие страницы сайта не хранятся."""

    __tablename__ = "article_search_day"
    __table_args__ = (
        ForeignKeyConstraint(["publication_id", "client_id"], ["publication.id", "publication.client_id"],
                             ondelete="CASCADE", name="fk_article_search_day_publication_id_client"),
        CheckConstraint("impressions >= 0 AND clicks >= 0", name="ck_article_search_day_counts"),
        CheckConstraint("position IS NULL OR position >= 1", name="ck_article_search_day_position"),
        Index("ix_article_search_day_client_day", "client_id", "day"),
    )
    publication_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("publication.id", ondelete="CASCADE"),
                                                      primary_key=True)
    day: Mapped[date] = mapped_column(Date, primary_key=True)
    client_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("client.id", ondelete="CASCADE"))
    subject: Mapped[str] = mapped_column(String(300))
    impressions: Mapped[int] = mapped_column(BigInteger)
    clicks: Mapped[int] = mapped_column(BigInteger)
    position: Mapped[float | None] = mapped_column(Float, nullable=True)  # средняя позиция показа за день
    read_at: Mapped[datetime] = _ts(default=now)


# --- контрольные вопросы к нейросетям (Issue #658, docs/AI-VISIBILITY.md, 3.6; миграция 0052) -------------------------
# Все шесть таблиц с client_id и составными ключами: строка ответа не может сослаться на замер или панель другого
# клиента. Режим замера (fake или live) хранится в замере: поддельные данные тестов не смешиваются с настоящими.

AI_PANEL_STATUS = "status IN ('draft', 'approved', 'superseded')"
AI_QUESTION_KINDS = "kind IN ('general', 'branded')"
AI_ALIAS_KINDS = "kind IN ('brand', 'domain', 'competitor_name', 'competitor_domain')"
AI_RUN_STATUS = "status IN ('planned', 'running', 'done', 'limit', 'failed')"
AI_ANSWER_STATUS = "status IN ('ok', 'partial', 'no_answer', 'limit')"
AI_SPEND_OUTCOME = "outcome IN ('reserved', 'answered', 'not_sent', 'sent_no_answer')"


class AiPanel(Base):
    """Панель контрольных вопросов клиента и сайта: версия, язык и регион, статус (черновик, утверждена, заменена).
    Вопросы утвержденной версии не меняются: правка создает новый черновик (версию). Не больше одной утвержденной и
    одного черновика на клиента."""

    __tablename__ = "ai_panel"
    __table_args__ = (
        ForeignKeyConstraint(["site_id", "client_id"], ["site.id", "site.client_id"], ondelete="CASCADE",
                             name="fk_ai_panel_site"),
        UniqueConstraint("client_id", "version", name="uq_ai_panel_version"),
        UniqueConstraint("id", "client_id", name="uq_ai_panel_id_client"),
        CheckConstraint("version >= 1", name="ck_ai_panel_version"),
        CheckConstraint(AI_PANEL_STATUS, name="ck_ai_panel_status"),
        CheckConstraint("(status = 'draft') = (approved_at IS NULL)", name="ck_ai_panel_approved_pair"),
        Index("uq_ai_panel_one_approved", "client_id", unique=True, postgresql_where=text("status = 'approved'")),
        Index("uq_ai_panel_one_draft", "client_id", unique=True, postgresql_where=text("status = 'draft'")),
    )
    id: Mapped[uuid.UUID] = _id()
    client_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("client.id", ondelete="CASCADE"))
    site_id: Mapped[uuid.UUID] = mapped_column(Uuid)
    version: Mapped[int] = mapped_column(Integer)
    locale: Mapped[str] = mapped_column(String(16), default="ru", server_default="ru")
    region: Mapped[str | None] = mapped_column(String(100), nullable=True)
    status: Mapped[str] = mapped_column(String(12), default="draft", server_default="draft")
    brief_sha: Mapped[str | None] = mapped_column(String(64), nullable=True)  # облачный бриф, по которому собрана
    # ответ по передаче за границу (#16): до него `branded` с именем человека не утверждается (индивидуальный
    # предприниматель)
    transfer_ack: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    created_at: Mapped[datetime] = _ts(default=now)
    created_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("app_user.id", ondelete="SET NULL"), nullable=True)
    approved_at: Mapped[datetime | None] = _ts(nullable=True)
    approved_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("app_user.id", ondelete="SET NULL"), nullable=True)
    superseded_at: Mapped[datetime | None] = _ts(nullable=True)


class AiPanelQuestion(Base):
    """Вопрос панели: постоянный question_key (одинаков во всех версиях, где вопрос есть), вид, текст, тема. Предложение
    клиента заменить формулировку лежит рядом и ничего не меняет, пока админ не внесет его в новую версию."""

    __tablename__ = "ai_panel_question"
    __table_args__ = (
        ForeignKeyConstraint(["panel_id", "client_id"], ["ai_panel.id", "ai_panel.client_id"], ondelete="CASCADE",
                             name="fk_ai_panel_question_panel"),
        CheckConstraint(AI_QUESTION_KINDS, name="ck_ai_panel_question_kind"),
        CheckConstraint("question_key ~ '^[a-z0-9-]{1,32}$'", name="ck_ai_panel_question_key"),
        CheckConstraint("char_length(text) BETWEEN 1 AND 300", name="ck_ai_panel_question_text"),
        CheckConstraint("position BETWEEN 1 AND 99", name="ck_ai_panel_question_position"),
        CheckConstraint("(suggested_text IS NULL) = (suggested_at IS NULL)", name="ck_ai_panel_question_suggest"),
    )
    panel_id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True)
    question_key: Mapped[str] = mapped_column(String(32), primary_key=True)
    client_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("client.id", ondelete="CASCADE"))
    kind: Mapped[str] = mapped_column(String(8))
    text: Mapped[str] = mapped_column(String(300))
    topic: Mapped[str | None] = mapped_column(String(100), nullable=True)
    position: Mapped[int] = mapped_column(SmallInteger)
    suggested_text: Mapped[str | None] = mapped_column(String(300), nullable=True)
    suggested_at: Mapped[datetime | None] = _ts(nullable=True)
    suggested_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("app_user.id", ondelete="SET NULL"), nullable=True)


class AiBrandAlias(Base):
    """Варианты названия и домены клиента и конкурентов для разбора ответов; утверждает админ вместе с панелью. У
    конкурента label общий для названий и доменов одного конкурента."""

    __tablename__ = "ai_brand_alias"
    __table_args__ = (
        ForeignKeyConstraint(["panel_id", "client_id"], ["ai_panel.id", "ai_panel.client_id"], ondelete="CASCADE",
                             name="fk_ai_brand_alias_panel"),
        CheckConstraint(AI_ALIAS_KINDS, name="ck_ai_brand_alias_kind"),
        CheckConstraint("(kind IN ('competitor_name', 'competitor_domain')) = (label IS NOT NULL)",
                        name="ck_ai_brand_alias_label"),
        CheckConstraint("char_length(value) BETWEEN 1 AND 255", name="ck_ai_brand_alias_value"),
    )
    panel_id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True)
    kind: Mapped[str] = mapped_column(String(20), primary_key=True)
    value: Mapped[str] = mapped_column(String(255), primary_key=True)
    client_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("client.id", ondelete="CASCADE"))
    label: Mapped[str | None] = mapped_column(String(100), nullable=True)


class AiProbeRun(Base):
    """Замер: клиент, версия панели, система и вид (с поиском или знания модели), маршрут доступа, модель, регион
    запрошенный и примененный, статус, сумма. Один замер на клиента, панель, систему и плановую дату. mode: fake
    (тесты и проверки без денег) или live; в показатели и тренд входит только live."""

    __tablename__ = "ai_probe_run"
    __table_args__ = (
        ForeignKeyConstraint(["panel_id", "client_id"], ["ai_panel.id", "ai_panel.client_id"], ondelete="CASCADE",
                             name="fk_ai_probe_run_panel"),
        UniqueConstraint("client_id", "panel_id", "system", "kind", "planned_for", name="uq_ai_probe_run_plan"),
        UniqueConstraint("id", "client_id", name="uq_ai_probe_run_id_client"),
        UniqueConstraint("id", "client_id", "panel_id", name="uq_ai_probe_run_scope"),
        CheckConstraint("kind IN ('search', 'model')", name="ck_ai_probe_run_kind"),
        CheckConstraint(AI_RUN_STATUS, name="ck_ai_probe_run_status"),
        CheckConstraint("mode IN ('fake', 'live')", name="ck_ai_probe_run_mode"),
        CheckConstraint("cost_kop >= 0", name="ck_ai_probe_run_cost"),
        Index("ix_ai_probe_run_client_day", "client_id", "planned_for"),
    )
    id: Mapped[uuid.UUID] = _id()
    client_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("client.id", ondelete="CASCADE"))
    panel_id: Mapped[uuid.UUID] = mapped_column(Uuid)
    system: Mapped[str] = mapped_column(String(32))
    kind: Mapped[str] = mapped_column(String(8))
    route: Mapped[str] = mapped_column(String(32))
    model: Mapped[str | None] = mapped_column(String(100), nullable=True)
    model_version: Mapped[str | None] = mapped_column(String(100), nullable=True)
    region_requested: Mapped[str | None] = mapped_column(String(100), nullable=True)
    region_applied: Mapped[str | None] = mapped_column(String(100), nullable=True)  # NULL: система не сообщает
    planned_for: Mapped[date] = mapped_column(Date)
    started_at: Mapped[datetime | None] = _ts(nullable=True)
    finished_at: Mapped[datetime | None] = _ts(nullable=True)
    status: Mapped[str] = mapped_column(String(8), default="planned", server_default="planned")
    mode: Mapped[str] = mapped_column(String(4))
    cost_kop: Mapped[int] = mapped_column(BigInteger, default=0, server_default="0")
    cost_estimated: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    created_at: Mapped[datetime] = _ts(default=now)


class AiProbeAnswer(Base):
    """Ответ системы на вопрос замера: текст (хранится 400 дней, потом очищается, остальное остается), источники,
    признаки разбора (ai_answer.analyze), токены и стоимость. Нет ответа после повторов это no_answer с пустыми
    признаками, а не «не упомянут»: у ok признаки обязательны, у остальных их нет."""

    __tablename__ = "ai_probe_answer"
    __table_args__ = (
        ForeignKeyConstraint(["run_id", "client_id", "panel_id"],
                             ["ai_probe_run.id", "ai_probe_run.client_id", "ai_probe_run.panel_id"],
                             ondelete="CASCADE", name="fk_ai_probe_answer_run"),
        ForeignKeyConstraint(["panel_id", "question_key"],
                             ["ai_panel_question.panel_id", "ai_panel_question.question_key"], ondelete="CASCADE",
                             name="fk_ai_probe_answer_question"),
        CheckConstraint(AI_ANSWER_STATUS, name="ck_ai_probe_answer_status"),
        CheckConstraint("attempts BETWEEN 1 AND 9", name="ck_ai_probe_answer_attempts"),
        CheckConstraint("text_purged_at IS NULL OR text IS NULL", name="ck_ai_probe_answer_purged"),
        CheckConstraint(
            "status <> 'ok' OR (brand_mentioned IS NOT NULL AND domain_mentioned IS NOT NULL "
            "AND domain_linked IS NOT NULL AND site_linked IS NOT NULL)", name="ck_ai_probe_answer_ok_flags"),
        CheckConstraint(
            "status IN ('ok', 'partial') OR (brand_mentioned IS NULL AND domain_mentioned IS NULL "
            "AND domain_linked IS NULL AND site_linked IS NULL)", name="ck_ai_probe_answer_empty_flags"),
        CheckConstraint("cost_kop >= 0", name="ck_ai_probe_answer_cost"),
        Index("ix_ai_probe_answer_text", "asked_at", postgresql_where=text("text IS NOT NULL")),
        Index("ix_ai_probe_answer_client", "client_id"),
        Index("ix_ai_probe_answer_question", "panel_id", "question_key"),
    )
    run_id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True)
    question_key: Mapped[str] = mapped_column(String(32), primary_key=True)
    client_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("client.id", ondelete="CASCADE"))
    panel_id: Mapped[uuid.UUID] = mapped_column(Uuid)
    asked_at: Mapped[datetime] = _ts()
    status: Mapped[str] = mapped_column(String(10))
    attempts: Mapped[int] = mapped_column(SmallInteger, default=1, server_default="1")
    text: Mapped[str | None] = mapped_column(Text, nullable=True)
    text_purged_at: Mapped[datetime | None] = _ts(nullable=True)
    citations: Mapped[list] = mapped_column(JSON().with_variant(JSONB(), "postgresql"), default=list)
    # признаки разбора: NULL это «нет данных» (пустой или обрезанный ответ), False это «не найдено в полном ответе»
    brand_mentioned: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    domain_mentioned: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    domain_linked: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    site_linked: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    links: Mapped[list] = mapped_column(JSON().with_variant(JSONB(), "postgresql"), default=list)
    competitors: Mapped[list] = mapped_column(JSON().with_variant(JSONB(), "postgresql"), default=list)
    first_order: Mapped[list] = mapped_column(JSON().with_variant(JSONB(), "postgresql"), default=list)
    parser_version: Mapped[int] = mapped_column(SmallInteger, default=1, server_default="1")
    tokens_in: Mapped[int | None] = mapped_column(Integer, nullable=True)
    tokens_out: Mapped[int | None] = mapped_column(Integer, nullable=True)
    search_calls: Mapped[int | None] = mapped_column(SmallInteger, nullable=True)
    cost_kop: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    cost_estimated: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    error: Mapped[str | None] = mapped_column(String(32), nullable=True)  # класс ошибки, не текст


class AiProbeSpend(Base):
    """Расходы замера: строка на каждую попытку (замер, вопрос, номер попытки). Повтор это новая попытка и новые деньги.
    outcome: reserved (резерв взят, исхода нет: после сбоя службы считается потраченным по оценке), answered (факт или
    оценка с пометкой estimated), not_sent (соединение не установлено: резерв снят, 0), sent_no_answer (запрос ушел,
    ответа нет: потрачено по оценке резерва). Лимиты и их проверка это #661; здесь журнал и расчет потраченного."""

    __tablename__ = "ai_probe_spend"
    __table_args__ = (
        ForeignKeyConstraint(["run_id", "client_id", "panel_id"],
                             ["ai_probe_run.id", "ai_probe_run.client_id", "ai_probe_run.panel_id"],
                             ondelete="CASCADE", name="fk_ai_probe_spend_run"),
        ForeignKeyConstraint(["panel_id", "question_key"],
                             ["ai_panel_question.panel_id", "ai_panel_question.question_key"], ondelete="CASCADE",
                             name="fk_ai_probe_spend_question"),
        CheckConstraint(AI_SPEND_OUTCOME, name="ck_ai_probe_spend_outcome"),
        CheckConstraint("attempt BETWEEN 1 AND 9", name="ck_ai_probe_spend_attempt"),
        CheckConstraint("reserved_kop >= 0 AND (actual_kop IS NULL OR actual_kop >= 0)", name="ck_ai_probe_spend_sums"),
        CheckConstraint("(outcome = 'answered') = (actual_kop IS NOT NULL)", name="ck_ai_probe_spend_actual"),
        CheckConstraint("estimated IS FALSE OR outcome = 'answered'", name="ck_ai_probe_spend_estimated"),
        Index("ix_ai_probe_spend_system_day", "system", "day"),
        Index("ix_ai_probe_spend_client_day", "client_id", "day"),
        Index("ix_ai_probe_spend_question", "panel_id", "question_key"),
    )
    run_id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True)
    question_key: Mapped[str] = mapped_column(String(32), primary_key=True)
    attempt: Mapped[int] = mapped_column(SmallInteger, primary_key=True)
    client_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("client.id", ondelete="CASCADE"))
    panel_id: Mapped[uuid.UUID] = mapped_column(Uuid)
    system: Mapped[str] = mapped_column(String(32))
    day: Mapped[date] = mapped_column(Date)  # день попытки по Москве: по нему считаются суточный и месячный лимиты
    reserved_kop: Mapped[int] = mapped_column(Integer)
    actual_kop: Mapped[int | None] = mapped_column(Integer, nullable=True)
    estimated: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    outcome: Mapped[str] = mapped_column(String(14), default="reserved", server_default="reserved")
    created_at: Mapped[datetime] = _ts(default=now)
    settled_at: Mapped[datetime | None] = _ts(nullable=True)


class AiProbeSpendPast(Base):
    """Расходы замеров удаленных клиентов по дням и системам, без клиента (Issue #627). Их складывает сюда исполнение
    удаления (ai_probe_store.keep_spend): иначе общий лимит месяца разрешил бы потратить те же деньги второй раз."""

    __tablename__ = "ai_probe_spend_past"
    __table_args__ = (CheckConstraint("kop > 0", name="ck_ai_probe_spend_past_kop"),)
    day: Mapped[date] = mapped_column(Date, primary_key=True)
    system: Mapped[str] = mapped_column(String(32), primary_key=True)
    mode: Mapped[str] = mapped_column(String(4), primary_key=True)
    kop: Mapped[int] = mapped_column(BigInteger)


# Роботы нейросетей на блоге клиента на нашем поддомене (Issue #611, решение 152 предв., docs/AI-BOTS.md). Агрегаты:
# адреса и строки агента в базу не попадают. Пишет служба echo-ai-bots, кабинет читает по client_id. Срок 400 дней.
AI_BOT_CLASS = "bot_class IN ('search', 'ai_training', 'ai_search', 'ai_user')"
AI_BOT_STATUS = "verification IN ('confirmed', 'unconfirmed', 'no_ranges', 'fake')"


class AiBotVisit(Base):
    __tablename__ = "ai_bot_visit"
    __table_args__ = (
        CheckConstraint(AI_BOT_CLASS, name="ck_ai_bot_visit_class"),
        CheckConstraint(AI_BOT_STATUS, name="ck_ai_bot_visit_status"),
        CheckConstraint("hits > 0", name="ck_ai_bot_visit_hits"),
        Index("ix_ai_bot_visit_day", "day"),
    )
    client_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("client.id", ondelete="CASCADE"), primary_key=True)
    day: Mapped[date] = mapped_column(Date, primary_key=True)  # день визита по Москве
    family: Mapped[str] = mapped_column(String(40), primary_key=True)
    bot_class: Mapped[str] = mapped_column(String(16), primary_key=True)
    path: Mapped[str] = mapped_column(String(300), primary_key=True)
    verification: Mapped[str] = mapped_column(String(12), primary_key=True)
    hits: Mapped[int] = mapped_column(BigInteger)
    updated_at: Mapped[datetime] = _ts(default=now)


class AiBotCollector(Base):
    """Состояние службы echo-ai-bots, одна строка (id = 1): без нее кабинет пишет «нет данных», а не 0.
    ranges: источник -> {ok, loaded_at, prefixes}; адресов роботов нет."""
    __tablename__ = "ai_bot_collector"
    __table_args__ = (CheckConstraint("id = 1", name="ck_ai_bot_collector_single"),)
    id: Mapped[int] = mapped_column(SmallInteger, primary_key=True)
    started_at: Mapped[datetime] = _ts()
    flushed_at: Mapped[datetime] = _ts()
    ranges: Mapped[dict] = mapped_column(JSON().with_variant(JSONB(), "postgresql"), default=dict)
    received: Mapped[int] = mapped_column(BigInteger, default=0, server_default="0")
    dropped: Mapped[int] = mapped_column(BigInteger, default=0, server_default="0")
    unknown_host: Mapped[int] = mapped_column(BigInteger, default=0, server_default="0")


class ServicePlan(Base):
    """Справочник тарифов (Issue #601, B14.5, решение 145 предв., миграция 0054): сколько статей в месяц и на сколько
    месяцев. Это условия услуги, не цена: цен в кабинете клиента нет. Тариф не удаляется (active = false): на него
    ссылаются пакеты клиентов. Правка тарифа пакеты не меняет: у пакета своя копия условий. Данные компании, не
    клиента (client_id нет); клиент видит только копию условий своего пакета."""

    __tablename__ = "service_plan"
    __table_args__ = (
        UniqueConstraint("title", name="uq_service_plan_title"),
        CheckConstraint("articles_per_month BETWEEN 1 AND 60", name="ck_service_plan_articles"),
        CheckConstraint("term_months BETWEEN 1 AND 36", name="ck_service_plan_term"),
        CheckConstraint("price_minor IS NULL OR price_minor BETWEEN 1 AND 100000000000", name="ck_service_plan_price"),
    )
    id: Mapped[uuid.UUID] = _id()
    title: Mapped[str] = mapped_column(String(80))
    articles_per_month: Mapped[int] = mapped_column(SmallInteger)
    term_months: Mapped[int] = mapped_column(SmallInteger)
    # цена в месяц в копейках (решение 945, миграция 0092): null = цена не задана, а не ноль. Видна только с правом на
    # тарифы (service_packages, tariffs, finance); клиенту цена не отдается
    price_minor: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    active: Mapped[bool] = mapped_column(Boolean, default=True, server_default="true")
    created_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("app_user.id", ondelete="SET NULL"), nullable=True)
    created_at: Mapped[datetime] = _ts(default=now)
    updated_at: Mapped[datetime] = _ts(default=now)


class ServicePackage(Base):
    """Пакет услуги клиента: оплаченный объем статей (Issue #601, B14.5). Хранит копию условий тарифа на момент
    назначения (изменение справочника прошлые месяцы не переписывает) и дату начала работы по Москве (начало периода
    «с начала работы» в #602 и #604). Не больше одного открытого пакета (closed_at IS NULL) на клиента; закрытые
    остаются историей (replaced: заменен новым, ended: снят админом). opening_balance: сколько статей перенесено из
    закрытого пакета при замене по решению админа. Счетчики по месяцам и перенос здесь НЕ хранятся: их считает
    echo_api.service_package по статьям и публикациям клиента, чтобы они не расходились с фактом. Ссылки на оплату
    (схема finance) здесь нет: доступ к finance только через finance_db, связь тарифа с оплатой ведет админ вручную."""

    __tablename__ = "service_package"
    __table_args__ = (
        UniqueConstraint("id", "client_id", name="uq_service_package_id_client"),
        CheckConstraint("articles_per_month BETWEEN 1 AND 60", name="ck_service_package_articles"),
        CheckConstraint("term_months BETWEEN 1 AND 36", name="ck_service_package_term"),
        CheckConstraint("opening_balance BETWEEN 0 AND 2160", name="ck_service_package_opening"),
        CheckConstraint("(closed_at IS NULL) = (closed_reason IS NULL)", name="ck_service_package_closed"),
        CheckConstraint("closed_reason IS NULL OR closed_reason IN ('replaced', 'ended')",
                        name="ck_service_package_reason"),
        Index("ux_service_package_open", "client_id", unique=True, postgresql_where=text("closed_at IS NULL")),
        Index("ix_service_package_client", "client_id", "started_on"),
        CheckConstraint("kind IN ('paid', 'trial', 'free')", name="ck_service_package_kind"),
        CheckConstraint("price_minor IS NULL OR (kind = 'paid' AND price_minor BETWEEN 1 AND 100000000000)",
                        name="ck_service_package_price"),
        CheckConstraint("ends_on IS NULL OR ends_on >= started_on", name="ck_service_package_ends"),
        CheckConstraint("kind <> 'trial' OR ends_on IS NOT NULL", name="ck_service_package_trial_ends"),
    )
    id: Mapped[uuid.UUID] = _id()
    client_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("client.id", ondelete="CASCADE"))
    plan_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("service_plan.id", ondelete="SET NULL"),
                                                      nullable=True)
    plan_title: Mapped[str] = mapped_column(String(80))
    articles_per_month: Mapped[int] = mapped_column(SmallInteger)
    term_months: Mapped[int] = mapped_column(SmallInteger)
    # дата, записанная в базе; наружу `started_on` ниже
    start_day: Mapped[date] = mapped_column("started_on", Date)
    # платный тариф ждет первой статьи клиента на сайте: срок еще не идет (work_access.start_waiting)
    awaits_first_article: Mapped[bool] = mapped_column(Boolean, default=False, server_default=text("false"))
    opening_balance: Mapped[int] = mapped_column(SmallInteger, default=0, server_default="0")
    # решение 945 (миграция 0092): вид (paid, trial: пробный, free: бесплатно), цена в месяц у этого клиента (копия
    # цены тарифа или индивидуальная, только у paid), последний день обслуживания, если задан датой (null: по сроку
    # тарифа), индивидуальные условия словами. Цена и условия только для тех, кто назначает тарифы
    kind: Mapped[str] = mapped_column(String(8), default="paid", server_default="paid")
    price_minor: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    ends_on: Mapped[date | None] = mapped_column(Date, nullable=True)
    note: Mapped[str | None] = mapped_column(String(500), nullable=True)
    created_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("app_user.id", ondelete="SET NULL"), nullable=True)
    created_at: Mapped[datetime] = _ts(default=now)
    closed_at: Mapped[datetime | None] = _ts(nullable=True)
    closed_reason: Mapped[str | None] = mapped_column(String(16), nullable=True)

    @hybrid_property
    def started_on(self) -> date:
        """Первый день срока. Пока тариф ждет первой статьи, это сегодня: работа уже разрешена, а срок не убывает.
        В запросах (SQL) это записанная дата: она не позже, для отбора начавшихся пакетов ответ тот же."""
        if not self.awaits_first_article or self.closed_at is not None:  # закрыт до первой статьи: срок не начинался
            return self.start_day
        from echo_api import service_package

        return max(self.start_day, service_package.today())

    @started_on.inplace.setter
    def _set_started_on(self, day: date) -> None:
        self.start_day = day

    @started_on.inplace.expression
    @classmethod
    def _started_on_sql(cls):
        return cls.start_day


PACKAGE_EVENT_ACTIONS = ("assign", "replace", "extend", "end", "suspend", "resume", "close", "internal_on",
                         "internal_off", "start")


class ServicePackageEvent(Base):
    """История изменений тарифа клиента (решение 945, миграция 0092): назначен, заменен, продлен, снят, приостановлено,
    возобновлено, завершено, отмечен внутренним и снята отметка. detail: вид, даты, название тарифа и цена на момент
    события (копия: справочник и пакет потом меняются). Читает тот, кто назначает тарифы; журнал платформы остается без
    сумм и названий (решение 72). Удаляется вместе с клиентом."""

    __tablename__ = "service_package_event"
    __table_args__ = (
        ForeignKeyConstraint(["package_id", "client_id"], ["service_package.id", "service_package.client_id"],
                             ondelete="SET NULL (package_id)", name="fk_service_package_event_package_id_client"),
        CheckConstraint("action IN (%s)" % ", ".join(f"'{a}'" for a in PACKAGE_EVENT_ACTIONS),
                        name="ck_service_package_event_action"),
        Index("ix_service_package_event_client", "client_id", "created_at"),
    )
    id: Mapped[uuid.UUID] = _id()
    client_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("client.id", ondelete="CASCADE"))
    package_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("service_package.id", ondelete="SET NULL"),
                                                         nullable=True)
    action: Mapped[str] = mapped_column(String(16))
    detail: Mapped[dict] = mapped_column(JSONB, default=dict, server_default=text("'{}'::jsonb"))
    reason: Mapped[str | None] = mapped_column(String(500), nullable=True)
    actor_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("app_user.id", ondelete="SET NULL"), nullable=True)
    created_at: Mapped[datetime] = _ts(default=now)


class SiteTrafficDay(Base):
    """Визиты и заявки по источнику визита за один день (Issue #613, B14.17, решение 149, миграция 0064):
    вкладка «Источники и заявки» Аналитики. Строка на клиента, счетчик Метрики (subject), день, группу источника и
    систему ИИ. Только агрегаты: ни адресов ссылающихся страниц, ни данных посетителей здесь нет.

    Пишет только сборщик Метрики (echo_api.traffic_sources.refresh под блокировкой клиента): за каждый собранный день
    есть строка bucket = 'total' (итог дня), по ней видно, что день собран; дня без нее нет в данных, сумма окна с таким
    днем не показывается (нет данных, а не ноль). Строки групп за собранный день, которых нет, означают ноль визитов
    этой группы по полному отчету Метрики. leads: достижения целей, которые клиент отметил заявками (lead_goals.chosen),
    по визитам без роботов; NULL = цели не выбраны или отмеченной цели больше нет в счетчике; leads_set: отпечаток
    набора целей (lead_goals.fingerprint), заявки другого набора кабинет не показывает. Смена счетчика стирает строки
    прежнего счетчика при следующем сборе; срок хранения site_health.HISTORY_DAYS."""

    __tablename__ = "site_traffic_day"
    __table_args__ = (
        UniqueConstraint("client_id", "subject", "day", "bucket", "system", name="uq_site_traffic_day"),
        CheckConstraint(
            ("bucket IN ('total', 'search_yandex', 'search_google', 'search_other', 'ai', 'ads', 'direct', 'links', "
             "'other')"),
            name="ck_site_traffic_day_bucket"),
        # система ИИ только у группы ai, у остальных пустая строка (ключ уникальности без NULL)
        CheckConstraint("(bucket = 'ai') = (system <> '')", name="ck_site_traffic_day_system"),
        CheckConstraint("visits >= 0 AND (leads IS NULL OR leads >= 0)", name="ck_site_traffic_day_counts"),
        CheckConstraint("leads IS NULL OR leads_set IS NOT NULL", name="ck_site_traffic_day_leads_set"),
    )
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    client_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("client.id", ondelete="CASCADE"))
    subject: Mapped[str] = mapped_column(String(300))  # номер счетчика Метрики (site_health.subject_of)
    day: Mapped[date] = mapped_column(Date)  # день визита по часовому поясу счетчика (так считает Метрика)
    bucket: Mapped[str] = mapped_column(String(16))
    system: Mapped[str] = mapped_column(String(16), default="", server_default="")
    visits: Mapped[int] = mapped_column(BigInteger)
    leads: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    leads_set: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    fetched_at: Mapped[datetime] = _ts()


class SiteTrafficState(Base):
    """Итог последнего сбора разрезов по источнику визита (Issue #613): одна строка на клиента. Статус ok или error с
    кодом из закрытого списка site_health.ERROR_CODES; при сбое прежние дни в site_traffic_day остаются. Служебные
    счетчики для живой сверки (echo-ctl numbers): сколько строк отчета пришло с неизвестным источником, сколько
    переходов из поиска без ссылающегося домена и сколько рекламных переходов с домена нейросети (число строк отчета,
    не визитов)."""

    __tablename__ = "site_traffic_state"
    __table_args__ = (
        CheckConstraint("status IN ('ok', 'error')", name="ck_site_traffic_state_status"),
        CheckConstraint("(status = 'ok') = (error IS NULL)", name="ck_site_traffic_state_error"),
    )
    client_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("client.id", ondelete="CASCADE"), primary_key=True)
    subject: Mapped[str] = mapped_column(String(300))
    status: Mapped[str] = mapped_column(String(8))
    error: Mapped[str | None] = mapped_column(String(32), nullable=True)
    attempted_at: Mapped[datetime] = _ts()  # начало прогона сборщика
    fetched_at: Mapped[datetime | None] = _ts(nullable=True)  # последний удачный сбор этого счетчика
    day_from: Mapped[date | None] = mapped_column(Date, nullable=True)  # какие дни переписал последний удачный сбор
    day_to: Mapped[date | None] = mapped_column(Date, nullable=True)
    unknown_sources: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    unknown_engines: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    ai_ads: Mapped[int] = mapped_column(Integer, default=0, server_default="0")  # строк «реклама» с домена нейросети
    domains_version: Mapped[str | None] = mapped_column(String(16), nullable=True)  # версия списка доменов ИИ


class SitePageWindow(Base):
    """Страницы сайта по данным Метрики за один период (решение 872, миграция 0081): вкладка «Страницы и статьи»
    раздела «Аналитика». Одна строка на клиента и период (28, 90, start): снимок нынешнего окна и прежнего окна той же
    длины (у start прежнего нет). data: {"cur": снимок, "prev": снимок или null}, снимок это {"rows": [[ключ страницы,
    визиты, из поиска, заявки], ...] до site_pages.TOP_ROWS по визитам, "rest": [страниц, визиты, из поиска, заявки]
    или null, "other", "no_page", "total": [визиты, из поиска, заявки], "pages": число страниц}. Ключ страницы это имя
    сайта и путь без параметров запроса (кроме номера записи WordPress), без схемы и www, сегмент пути с почтой,
    номером или ключом заменен на «*» (site_pages._secret): ни меток, ни данных посетителей. Пишет только сборщик
    Метрики (site_pages.refresh под блокировкой клиента); при сбое прежний снимок остается, статус error с кодом.
    status skipped: окна нет (start_unknown, too_early), причина в error."""

    __tablename__ = "site_page_window"
    __table_args__ = (
        ForeignKeyConstraint(["site_id", "client_id"], ["site.id", "site.client_id"], ondelete="CASCADE",
                             name="fk_site_page_window_site"),
        CheckConstraint("period IN ('28', '90', 'start')", name="ck_site_page_window_period"),
        CheckConstraint("status IN ('ok', 'error', 'skipped')", name="ck_site_page_window_status"),
        CheckConstraint("(status = 'ok') = (error IS NULL)", name="ck_site_page_window_error"),
        CheckConstraint("status <> 'ok' OR (data IS NOT NULL AND first_day IS NOT NULL AND last_day IS NOT NULL)",
                        name="ck_site_page_window_data"),
    )
    client_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("client.id", ondelete="CASCADE"), primary_key=True)
    period: Mapped[str] = mapped_column(String(8), primary_key=True)
    site_id: Mapped[uuid.UUID] = mapped_column(Uuid)
    subject: Mapped[str] = mapped_column(String(300))  # номер счетчика Метрики (site_health.subject_of)
    status: Mapped[str] = mapped_column(String(8))
    error: Mapped[str | None] = mapped_column(String(48), nullable=True)
    first_day: Mapped[date | None] = mapped_column(Date, nullable=True)
    last_day: Mapped[date | None] = mapped_column(Date, nullable=True)
    prev_first: Mapped[date | None] = mapped_column(Date, nullable=True)
    prev_last: Mapped[date | None] = mapped_column(Date, nullable=True)
    data: Mapped[dict | None] = mapped_column(JSON(none_as_null=True).with_variant(JSONB(none_as_null=True),
                                                                                    "postgresql"), nullable=True)
    leads_set: Mapped[int | None] = mapped_column(BigInteger, nullable=True)  # отпечаток целей-заявок снимка
    fetched_at: Mapped[datetime | None] = _ts(nullable=True)  # последний удачный сбор периода
    tried_at: Mapped[datetime] = _ts()  # начало прогона последней попытки


class SitePageDay(Base):
    """Страницы сайта по данным Метрики за один день (Issue #760, миграция 0167): из дней складывается окно «7 дней» и
    своих дат вкладки «Страницы и статьи». Строка есть = день собран; окно с днем без строки не показывается. data:
    {"rows": [[ключ страницы, визиты, из поиска, заявки], ...] до site_pages.TOP_ROWS, "other", "no_page", "total":
    [визиты, из поиска, заявки], "cut": то же или null}. Ключ страницы как в SitePageWindow: ни меток, ни данных
    посетителей. Пишет только сборщик Метрики (echo_api.site_page_days под блокировкой клиента); смена счетчика стирает
    дни прежнего, срок хранения site_health.HISTORY_DAYS."""

    __tablename__ = "site_page_day"
    __table_args__ = (
        ForeignKeyConstraint(["site_id", "client_id"], ["site.id", "site.client_id"], ondelete="CASCADE",
                             name="fk_site_page_day_site"),
    )
    client_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("client.id", ondelete="CASCADE"), primary_key=True)
    site_id: Mapped[uuid.UUID] = mapped_column(Uuid)
    subject: Mapped[str] = mapped_column(String(300), primary_key=True)  # номер счетчика Метрики
    day: Mapped[date] = mapped_column(Date, primary_key=True)  # день визита по часовому поясу счетчика
    data: Mapped[dict] = mapped_column(JSON().with_variant(JSONB(), "postgresql"))
    leads_set: Mapped[int | None] = mapped_column(BigInteger, nullable=True)  # отпечаток целей-заявок дня
    basis: Mapped[str] = mapped_column(String(16))  # отпечаток имен сайта и правил ключа (site_page_days.basis)
    fetched_at: Mapped[datetime] = _ts()


class WeeklyReportPart(Base):
    """Часть недельного отчета клиенту (Issue #719, B5.9, docs/WEEKLY-REPORT.md, раздел 6, решение 744,
    миграция 0068): сохраненный снимок одной календарной недели (понедельник-воскресенье по Москве) одного проекта.
    Строка на клиента, неделю и часть. part: раздел отчета и, для Google, суффикс `_google` (header, summary_yandex,
    summary_google, traffic, articles, indexing, ai, start_yandex, start_google, notes, notes_google).

    Правило частей Google (решение 110): любая часть, которая прочитала данные Google (Search Console, GA4), хранится
    отдельной строкой с google = true; ее стирает одно условие в connections.erase_google_data, ее не видит
    поддержка. Согласованность имени и флага держит база (ck_weekly_report_part_google).

    Строки после сборки не обновляются, кроме стирания данных при отключении Google и Яндекса: клиент видит ту же
    неделю теми же числами, что получил. Пересборка только командой с причиной в журнале платформы, прежние части
    заменяются целиком. status: ok, partial («неполно»: у источника нет какого-то дня или показателя), no_data (нет
    данных, не ноль), skipped (неделя пропущена из-за сбоя запусков: заглушка). late: собрано позже
    обычного. data_as_of: последний день, по которому у отчета есть числа. body: числа, окна дат, причины и даты
    получения без токенов, адресов страниц сайта и данных посетителей. Срок хранения site_health.HISTORY_DAYS."""

    __tablename__ = "weekly_report_part"
    __table_args__ = (
        CheckConstraint("EXTRACT(ISODOW FROM week_start) = 1", name="ck_weekly_report_part_monday"),
        CheckConstraint("status IN ('ok', 'partial', 'no_data', 'skipped')", name="ck_weekly_report_part_status"),
        CheckConstraint("part ~ '^[a-z][a-z_]{0,30}$'", name="ck_weekly_report_part_name"),
        CheckConstraint("google = (part ~ '_google$')", name="ck_weekly_report_part_google"),
        CheckConstraint("rules_version >= 1", name="ck_weekly_report_part_version"),
    )
    client_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("client.id", ondelete="CASCADE"), primary_key=True)
    week_start: Mapped[date] = mapped_column(Date, primary_key=True)  # понедельник недели
    part: Mapped[str] = mapped_column(String(31), primary_key=True)
    google: Mapped[bool] = mapped_column(Boolean)
    status: Mapped[str] = mapped_column(String(8))
    body: Mapped[dict] = mapped_column(JSON().with_variant(JSONB(), "postgresql"))
    rules_version: Mapped[int] = mapped_column(SmallInteger)
    built_at: Mapped[datetime] = _ts()
    data_as_of: Mapped[date | None] = mapped_column(Date, nullable=True)
    late: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")


class MonthlyReportPart(Base):
    """Часть месячного отчета клиенту (Issue #1315, docs/MONTHLY-REPORT.md, миграция 0110): сохраненный снимок одного
    календарного месяца (по Москве) одного проекта. Строка на клиента, месяц и часть: header, materials (вышедшие
    материалы), summary_yandex, traffic, notes, articles (вклад статей), ai_answers (замеры нейросетей) и части Google
    summary_google, notes_google, articles_google.

    Числа считает ядро недельного отчета (echo_api.weekly_report), правила те же, что у WeeklyReportPart: части Google
    отдельными строками с google = true (стирает connections.erase_google_data, поддержка не видит, решение 110), после
    сборки строки не меняются. Отчет сохраняется целиком или не сохраняется: части, не собранной по нашей ошибке, в нем
    нет. materials хранит названия и адреса материалов на дату сборки. Срок хранения site_health.HISTORY_DAYS."""

    __tablename__ = "monthly_report_part"
    __table_args__ = (
        CheckConstraint("EXTRACT(DAY FROM month_start) = 1", name="ck_monthly_report_part_first_day"),
        CheckConstraint("status IN ('ok', 'partial', 'no_data')", name="ck_monthly_report_part_status"),
        CheckConstraint("part ~ '^[a-z][a-z_]{0,30}$'", name="ck_monthly_report_part_name"),
        CheckConstraint("google = (part ~ '_google$')", name="ck_monthly_report_part_google"),
        CheckConstraint("rules_version >= 1", name="ck_monthly_report_part_version"),
    )
    client_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("client.id", ondelete="CASCADE"), primary_key=True)
    month_start: Mapped[date] = mapped_column(Date, primary_key=True)  # первое число месяца
    part: Mapped[str] = mapped_column(String(31), primary_key=True)
    google: Mapped[bool] = mapped_column(Boolean)
    status: Mapped[str] = mapped_column(String(8))
    body: Mapped[dict] = mapped_column(JSON().with_variant(JSONB(), "postgresql"))
    rules_version: Mapped[int] = mapped_column(SmallInteger)
    built_at: Mapped[datetime] = _ts()
    data_as_of: Mapped[date | None] = mapped_column(Date, nullable=True)
    late: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")


class WeeklySignal(Base):
    """Сигнал недельного отчета (Issue #720, B5.9, docs/WEEKLY-REPORT.md, разделы 5 и 6, решение 786,
    миграция 0071): находка правила за неделю. Ключ: клиент, неделя (понедельник по Москве), правило, система, место
    (1-10 по очкам).
    Основание находки это numbers (числа, по которым правило сработало); refs называют исходные строки на дату данных
    отчета и после замены этих строк не воспроизводятся.

    Правила стирания: google = true у всех находок системы google (числа Search Console и GA4): их стирает
    connections.erase_google_data одним условием, поддержка видит у них только число по правилу (решение 110). У находки
    на данных Google audience всегда client (CHECK). subject_kind query: текст запроса не хранится никогда (решение
    153): subject это первые 16 байт HMAC-SHA256 ключа запроса (query_norm.key) с ключом платформы и client_id; такие
    находки Яндекса стирает webmaster_queries.erase. audience team видят только админка и режим «поддержка».
    Строки после сборки не обновляются; пересборка заменяет их вместе с частями недели. Срок хранения
    site_health.HISTORY_DAYS."""

    __tablename__ = "weekly_signal"
    __table_args__ = (
        CheckConstraint("EXTRACT(ISODOW FROM week_start) = 1", name="ck_weekly_signal_monday"),
        CheckConstraint("rule ~ '^[a-z][a-z_]{0,31}$'", name="ck_weekly_signal_rule"),
        CheckConstraint("system IN ('yandex', 'google', 'site')", name="ck_weekly_signal_system"),
        CheckConstraint("audience IN ('client', 'team')", name="ck_weekly_signal_audience"),
        CheckConstraint("subject_kind IN ('page', 'article', 'query', 'source', 'site')", name="ck_weekly_signal_kind"),
        CheckConstraint("google = (system = 'google')", name="ck_weekly_signal_google"),
        CheckConstraint("NOT google OR audience = 'client'", name="ck_weekly_signal_google_audience"),
        CheckConstraint("place BETWEEN 1 AND 10", name="ck_weekly_signal_place"),
        CheckConstraint("rules_version >= 1", name="ck_weekly_signal_version"),
        CheckConstraint("subject <> ''", name="ck_weekly_signal_subject"),
        # находки по запросам Яндекса стирает webmaster_queries.erase одним условием
        Index("ix_weekly_signal_query", "client_id", postgresql_where=text("subject_kind = 'query'")),
    )
    client_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("client.id", ondelete="CASCADE"), primary_key=True)
    week_start: Mapped[date] = mapped_column(Date, primary_key=True)
    rule: Mapped[str] = mapped_column(String(32), primary_key=True)
    system: Mapped[str] = mapped_column(String(8), primary_key=True)
    place: Mapped[int] = mapped_column(SmallInteger, primary_key=True)
    google: Mapped[bool] = mapped_column(Boolean)
    audience: Mapped[str] = mapped_column(String(8))
    subject_kind: Mapped[str] = mapped_column(String(8))
    subject: Mapped[str] = mapped_column(String(64))
    numbers: Mapped[dict] = mapped_column(JSON().with_variant(JSONB(), "postgresql"))
    refs: Mapped[list] = mapped_column(JSON().with_variant(JSONB(), "postgresql"))
    score: Mapped[float] = mapped_column(Float)
    is_new: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    rules_version: Mapped[int] = mapped_column(SmallInteger)
    built_at: Mapped[datetime] = _ts()
class ArticleWindow(Base):
    """Вклад статей за период (Issue #604, B14.8, миграция 0080): строка на клиента, источник и период. Вариант
    «Статьи Echo AI» блока результатов: сумма по адресам наших вышедших статей и итог сайта на той же основе (доля).

    source: google_search (показы и клики Search Console по страницам, сайт aggregationType byPage) или metrika
    (визиты людей из поиска без роботов по странице входа и заявки этих визитов; сайт = все такие визиты) или
    google_genai (те же страницы в ответах ИИ Google, только 28 дней и без итога сайта, Issue #2036). period:
    28, 90 дней или start (с даты начала работы, metric_days.start_date). Числа и day_from..day_to это последний
    удачный сбор (снимок целиком, частичных сумм нет); status и error это последняя попытка: при сбое прежний снимок
    остается со своими датами. pages_fp: отпечаток набора статей снимка (вышла новая или снята: снимок пересобирается).
    Пишет только echo_api.article_contribution; строки Google стираются при отключении Google
    (connections.erase_google_data)."""

    __tablename__ = "article_window"
    __table_args__ = (
        CheckConstraint("source IN ('google_search', 'metrika', 'google_genai')", name="ck_article_window_source"),
        CheckConstraint("period IN ('28', '90', 'start')", name="ck_article_window_period"),
        CheckConstraint("status IN ('ok', 'error')", name="ck_article_window_status"),
        CheckConstraint("(status = 'ok') = (error IS NULL)", name="ck_article_window_error"),
        CheckConstraint("(fetched_at IS NULL) = (day_from IS NULL) AND (day_from IS NULL) = (day_to IS NULL)",
                        name="ck_article_window_snapshot"),
        CheckConstraint("site_leads IS NULL OR leads_set IS NOT NULL", name="ck_article_window_leads_set"),
    )
    client_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("client.id", ondelete="CASCADE"), primary_key=True)
    source: Mapped[str] = mapped_column(String(16), primary_key=True)
    period: Mapped[str] = mapped_column(String(8), primary_key=True)
    subject: Mapped[str] = mapped_column(String(300))  # сайт Search Console или номер счетчика снимка
    status: Mapped[str] = mapped_column(String(8))
    error: Mapped[str | None] = mapped_column(String(32), nullable=True)
    attempted_at: Mapped[datetime] = _ts()
    fetched_at: Mapped[datetime | None] = _ts(nullable=True)
    day_from: Mapped[date | None] = mapped_column(Date, nullable=True)
    day_to: Mapped[date | None] = mapped_column(Date, nullable=True)
    pages_fp: Mapped[str | None] = mapped_column(String(64), nullable=True)
    articles: Mapped[int | None] = mapped_column(Integer, nullable=True)  # статей в снимке
    site_impressions: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    site_clicks: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    site_visits: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    site_leads: Mapped[int | None] = mapped_column(BigInteger, nullable=True)  # NULL: цели-заявки не выбраны
    # из итога: визиты и заявки, страницу которых Метрика не назвала (Issue #1926). NULL: не считалось (Google)
    site_visits_rest: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    site_leads_rest: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    leads_set: Mapped[int | None] = mapped_column(BigInteger, nullable=True)  # lead_goals.fingerprint снимка


class ArticleWindowPage(Base):
    """Числа одной статьи в снимке article_window (Issue #604): строка только у статьи с данными; статьи снимка без
    строки имеют ноль визитов (Метрика; при site_visits_rest больше нуля нет данных) или не показывались
    (Search Console). Без адресов посетителей и поисковых фраз."""

    __tablename__ = "article_window_page"
    __table_args__ = (
        ForeignKeyConstraint(["publication_id", "client_id"], ["publication.id", "publication.client_id"],
                             ondelete="CASCADE", name="fk_article_window_page_publication_id_client"),
        CheckConstraint("impressions >= 0 AND clicks >= 0 AND visits >= 0 AND (leads IS NULL OR leads >= 0)",
                        name="ck_article_window_page_counts"),
        ForeignKeyConstraint(["client_id", "source", "period"],
                             ["article_window.client_id", "article_window.source", "article_window.period"],
                             ondelete="CASCADE", name="fk_article_window_page_window"),
        Index("ix_article_window_page_publication", "publication_id"),
    )
    client_id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    source: Mapped[str] = mapped_column(String(16), primary_key=True)
    period: Mapped[str] = mapped_column(String(8), primary_key=True)
    publication_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("publication.id", ondelete="CASCADE"),
                                                      primary_key=True)
    impressions: Mapped[int] = mapped_column(BigInteger, default=0, server_default="0")
    clicks: Mapped[int] = mapped_column(BigInteger, default=0, server_default="0")
    visits: Mapped[int] = mapped_column(BigInteger, default=0, server_default="0")
    leads: Mapped[int | None] = mapped_column(BigInteger, nullable=True)


class ArticleReadingWeek(Base):
    """Чтение статей по неделям (Issue #858, миграция 0084): строка на клиента и закрытую неделю (пн-вс
    по календарю счетчика Метрики). Снимок отчета недели: сколько строк вернула контентная аналитика по всем материалам
    сайтов клиента (rows_total, 0 = нет данных чтения, не нулевое чтение), сколько статей клиента в охвате, часовой пояс
    и признак «контентная аналитика включена» счетчика (NULL = не известно). time_state и recirc_state: состояние групп
    показателей (ok или код ошибки). В них и в error код отказа может содержать счетчик дней (:2 или :3,
    решение 1703). Отказ группы не ломает остальное. Числа и fetched_at это последний удачный сбор;
    status и error это последняя попытка: при сбое прежний снимок остается. Пишет только echo_api.article_reading;
    стирается при отключении Яндекса и по правилам удаления клиента."""

    __tablename__ = "article_reading_week"
    __table_args__ = (
        CheckConstraint("EXTRACT(ISODOW FROM week_start) = 1", name="ck_article_reading_week_monday"),
        CheckConstraint("status IN ('ok', 'error')", name="ck_article_reading_week_status"),
        CheckConstraint("(status = 'ok') = (error IS NULL)", name="ck_article_reading_week_error"),
        CheckConstraint("(fetched_at IS NULL) = (rows_total IS NULL) AND (rows_total IS NULL) = (articles IS NULL)"
                        " AND (rows_total IS NULL) = (pages_fp IS NULL)", name="ck_article_reading_week_snapshot"),
        CheckConstraint("rows_total IS NULL OR (rows_total >= 0 AND articles >= 0)",
                        name="ck_article_reading_week_counts"),
    )
    client_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("client.id", ondelete="CASCADE"), primary_key=True)
    week_start: Mapped[date] = mapped_column(Date, primary_key=True)
    subject: Mapped[str] = mapped_column(String(300))  # номер счетчика снимка
    status: Mapped[str] = mapped_column(String(8))
    error: Mapped[str | None] = mapped_column(String(32), nullable=True)
    attempted_at: Mapped[datetime] = _ts()
    fetched_at: Mapped[datetime | None] = _ts(nullable=True)
    tz: Mapped[str | None] = mapped_column(String(40), nullable=True)
    publisher: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    rows_total: Mapped[int | None] = mapped_column(Integer, nullable=True)
    articles: Mapped[int | None] = mapped_column(Integer, nullable=True)
    pages_fp: Mapped[str | None] = mapped_column(String(64), nullable=True)
    time_state: Mapped[str | None] = mapped_column(String(32), nullable=True)
    recirc_state: Mapped[str | None] = mapped_column(String(32), nullable=True)


class ArticleReadingPage(Base):
    """Чтение одной статьи за неделю (Issue #858): строка только у статьи, которую Метрика показала в отчете недели
    (хранятся строки, показанные Метрикой; отсутствующих не выдумываем:
    «нет строки» это «не показала», не ноль; пустое значение Метрики
    отклоняется, не становится нулем). views, full_scroll, full_read:
    просмотры, просмотры с прокруткой до конца и с дочтением (хранятся как пришли, порядок 0 <= R <= S <= V проверяет
    ответ API); seconds: сумма секунд активности; users, recirculated: посетители статьи и перешедшие к другому
    материалу (за неделю, по неделям не складываются). NULL = группа не прочитана. markup: серия разметки границы
    статьи (echo_v1, echo_v2, mixed, external), числа разных серий не смешиваются. Без данных посетителей."""

    __tablename__ = "article_reading_page"
    __table_args__ = (
        ForeignKeyConstraint(["publication_id", "client_id"], ["publication.id", "publication.client_id"],
                             ondelete="CASCADE", name="fk_article_reading_page_publication_id_client"),
        CheckConstraint("views >= 0 AND full_scroll >= 0 AND full_read >= 0 AND (seconds IS NULL OR seconds >= 0)"
                        " AND (users IS NULL OR users >= 0) AND (recirculated IS NULL OR recirculated >= 0)"
                        " AND (users IS NULL) = (recirculated IS NULL) AND (users IS NULL OR recirculated <= users)",
                        name="ck_article_reading_page_counts"),
        CheckConstraint("markup IN ('echo_v1', 'echo_v2', 'mixed', 'external')", name="ck_article_reading_page_markup"),
        ForeignKeyConstraint(["client_id", "week_start"],
                             ["article_reading_week.client_id", "article_reading_week.week_start"],
                             ondelete="CASCADE", name="fk_article_reading_page_week"),
        Index("ix_article_reading_page_publication", "publication_id"),
    )
    client_id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    week_start: Mapped[date] = mapped_column(Date, primary_key=True)
    publication_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("publication.id", ondelete="CASCADE"),
                                                      primary_key=True)
    markup: Mapped[str] = mapped_column(String(12))
    views: Mapped[int] = mapped_column(BigInteger)
    full_scroll: Mapped[int] = mapped_column(BigInteger)
    full_read: Mapped[int] = mapped_column(BigInteger)
    seconds: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    users: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    recirculated: Mapped[int | None] = mapped_column(BigInteger, nullable=True)


class SocialPostStat(Base):
    """Отклик на пост в соцсети (Issue #1131, миграция 0152, echo_api.post_results): числа поста в возрасте семи дней и
    переходы на сайт за эти дни. NULL это «нет данных», причина кодом в views_state и visits_state (ok: число снято).
    Числа без адресов и людей: при отключении Яндекса остаются, как числа «Здоровья сайта».
    external_id: номер поста, к которому относятся числа. Пост удалили и выпустили заново: строка пишется с начала."""

    __tablename__ = "social_post_stat"
    __table_args__ = (
        ForeignKeyConstraint(["publication_id", "client_id"], ["publication.id", "publication.client_id"],
                             ondelete="CASCADE", name="fk_social_post_stat_publication_id_client"),
        CheckConstraint("(views IS NULL OR views >= 0) AND (reactions IS NULL OR reactions >= 0)"
                        " AND (comments IS NULL OR comments >= 0) AND (reposts IS NULL OR reposts >= 0)"
                        " AND (visits IS NULL OR visits >= 0)", name="ck_social_post_stat_counts"),
        Index("ix_social_post_stat_client", "client_id"),
    )
    publication_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("publication.id", ondelete="CASCADE"),
                                                      primary_key=True)
    client_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("client.id", ondelete="CASCADE"))
    external_id: Mapped[str] = mapped_column(String(255))
    views: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    reactions: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    comments: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    reposts: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    views_state: Mapped[str | None] = mapped_column(String(32), nullable=True)
    views_at: Mapped[datetime | None] = _ts(nullable=True)
    visits: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    visits_state: Mapped[str | None] = mapped_column(String(32), nullable=True)
    visits_at: Mapped[datetime | None] = _ts(nullable=True)


class ArticleDay(Base):
    """Вклад статей за один день (остаток Issue 865, миграция 0087): то же, что article_window, но снимок одного дня,
    чтобы считать «свои даты» суммой дней. Строка на клиента, источник и день; числа это последний удачный сбор дня
    (сумма дней аддитивна: визиты по дню начала визита, показы и клики Search Console по странице за день). pages_fp:
    отпечаток статей, вышедших не позже дня, на момент сбора; при другом наборе день не считается, пока не перечитан.
    Пишет только echo_api.article_days; строки Google стираются при отключении Google
    (connections.erase_google_data)."""

    __tablename__ = "article_day"
    __table_args__ = (
        CheckConstraint("source IN ('google_search', 'metrika')", name="ck_article_day_source"),
        CheckConstraint("status IN ('ok', 'error')", name="ck_article_day_status"),
        CheckConstraint("(status = 'ok') = (error IS NULL)", name="ck_article_day_error"),
        CheckConstraint("(fetched_at IS NULL) = (pages_fp IS NULL)", name="ck_article_day_snapshot"),
        CheckConstraint("site_leads IS NULL OR leads_set IS NOT NULL", name="ck_article_day_leads_set"),
    )
    client_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("client.id", ondelete="CASCADE"), primary_key=True)
    source: Mapped[str] = mapped_column(String(16), primary_key=True)
    day: Mapped[date] = mapped_column(Date, primary_key=True)
    subject: Mapped[str] = mapped_column(String(300))
    status: Mapped[str] = mapped_column(String(8))
    error: Mapped[str | None] = mapped_column(String(32), nullable=True)
    attempted_at: Mapped[datetime] = _ts()
    fetched_at: Mapped[datetime | None] = _ts(nullable=True)
    pages_fp: Mapped[str | None] = mapped_column(String(64), nullable=True)
    articles: Mapped[int | None] = mapped_column(Integer, nullable=True)
    site_impressions: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    site_clicks: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    site_visits: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    site_leads: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    # из итога: визиты и заявки, страницу которых Метрика не назвала (Issue #1926). NULL: не считалось (Google)
    site_visits_rest: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    site_leads_rest: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    leads_set: Mapped[int | None] = mapped_column(BigInteger, nullable=True)


class ArticleDayPage(Base):
    """Числа одной статьи за день article_day: строка только у статьи с данными (без строки ноль, а при
    site_visits_rest больше нуля нет данных)."""

    __tablename__ = "article_day_page"
    __table_args__ = (
        ForeignKeyConstraint(["publication_id", "client_id"], ["publication.id", "publication.client_id"],
                             ondelete="CASCADE", name="fk_article_day_page_publication_id_client"),
        CheckConstraint("impressions >= 0 AND clicks >= 0 AND visits >= 0 AND (leads IS NULL OR leads >= 0)",
                        name="ck_article_day_page_counts"),
        ForeignKeyConstraint(["client_id", "source", "day"],
                             ["article_day.client_id", "article_day.source", "article_day.day"],
                             ondelete="CASCADE", name="fk_article_day_page_day"),
        Index("ix_article_day_page_publication", "publication_id"),
    )
    client_id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    source: Mapped[str] = mapped_column(String(16), primary_key=True)
    day: Mapped[date] = mapped_column(Date, primary_key=True)
    publication_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("publication.id", ondelete="CASCADE"),
                                                      primary_key=True)
    impressions: Mapped[int] = mapped_column(BigInteger, default=0, server_default="0")
    clicks: Mapped[int] = mapped_column(BigInteger, default=0, server_default="0")
    visits: Mapped[int] = mapped_column(BigInteger, default=0, server_default="0")
    leads: Mapped[int | None] = mapped_column(BigInteger, nullable=True)


class PageWatch(Base):
    """Проверка страниц сайта в поиске (решение 1344, B5.19, миграция 0112): строка на клиента.

    enabled: читаем и храним состояние и показы Google по каждой странице карты сайта. Включается само у всех, кто
    подключил Google и выбрал сайт (page_watch.turn_on), пока человек не выключил (off_by_hand). hold_new: владелец
    проекта запретил выпускать новые статьи, пока в индексе Google меньше min_share процентов адресов карты; публикатор
    читает hold_new, gate_state и gate_at (page_watch_gate). Отключение Google выключает enabled и стирает числа, но
    hold_new и auto_state остаются: молча открывать выпуск нельзя. auto_state: запрет, который проверка поставила сама
    (held), или владелец его снял (released); правила в page_watch_gate.decide_auto. recent_state: то же по последним
    статьям (page_watch_recent), recent_alerted_at: когда о нем сказали команде. released_at: когда запрет в
    последний раз перестал держать выпуск: от этой даты публикатор считает сроки 7 и 14 суток у PR, которые он сливает
    сам. subject: сайт Search Console последнего прохода.
    run_*: последний проход (ok, partial, error с кодом). total, checked, indexed: адресов в карте, проверено за
    последние дни, из них в индексе. numbers_*: период показов и кликов."""

    __tablename__ = "page_watch"
    __table_args__ = (
        CheckConstraint("min_share BETWEEN 1 AND 100", name="ck_page_watch_share"),
        CheckConstraint("run_status IS NULL OR run_status IN ('ok', 'partial', 'error')", name="ck_page_watch_run"),
        CheckConstraint("gate_state IS NULL OR gate_state IN ('open', 'closed')", name="ck_page_watch_gate"),
        CheckConstraint("gate_state IS NULL OR gate_at IS NOT NULL", name="ck_page_watch_gate_at"),
        CheckConstraint("auto_state IS NULL OR auto_state IN ('held', 'released')", name="ck_page_watch_auto"),
        CheckConstraint("recent_state IS NULL OR recent_state IN ('held', 'released')", name="ck_page_watch_recent"),
    )
    client_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("client.id", ondelete="CASCADE"), primary_key=True)
    enabled: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    hold_new: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    min_share: Mapped[int] = mapped_column(SmallInteger, default=60, server_default="60")
    subject: Mapped[str | None] = mapped_column(String(300), nullable=True)
    run_at: Mapped[datetime | None] = _ts(nullable=True)
    run_status: Mapped[str | None] = mapped_column(String(8), nullable=True)
    run_error: Mapped[str | None] = mapped_column(String(32), nullable=True)
    total: Mapped[int | None] = mapped_column(Integer, nullable=True)
    checked: Mapped[int | None] = mapped_column(Integer, nullable=True)
    indexed: Mapped[int | None] = mapped_column(Integer, nullable=True)
    gate_state: Mapped[str | None] = mapped_column(String(8), nullable=True)
    gate_reason: Mapped[str | None] = mapped_column(String(16), nullable=True)
    gate_at: Mapped[datetime | None] = _ts(nullable=True)
    auto_state: Mapped[str | None] = mapped_column(String(8), nullable=True)
    recent_state: Mapped[str | None] = mapped_column(String(8), nullable=True)
    recent_alerted_at: Mapped[datetime | None] = _ts(nullable=True)
    released_at: Mapped[datetime | None] = _ts(nullable=True)
    numbers_from: Mapped[date | None] = mapped_column(Date, nullable=True)
    numbers_to: Mapped[date | None] = mapped_column(Date, nullable=True)
    numbers_at: Mapped[datetime | None] = _ts(nullable=True)
    updated_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("app_user.id", ondelete="SET NULL", name="fk_page_watch_updated_by"), nullable=True)
    updated_at: Mapped[datetime] = _ts(default=now)


class SearchProblem(Base):
    """Причина, по которой страницы сайта не попадают в поиск (echo_api.search_problems, миграция 0154): строка на
    причину. engine: google (состояния адресов из page_watch_page, стирается при отключении Google), yandex (снимок
    Вебмастера) или site (своя проверка страниц, page_check). code: состояние page_watch.BUCKETS, код проблемы
    Вебмастера, removed:<причина исключения>, sitemap или unreachable. subject: сайт Search Console, Вебмастера или
    имя сайта, к которому относится. pages: страниц сейчас (NULL: сервис числа не дает).
    resolved_at: данные доказали, что причины больше нет. alerted_*: когда и о скольких страницах сказали команде."""

    __tablename__ = "search_problem"
    __table_args__ = (
        CheckConstraint("engine IN ('google', 'yandex', 'site')", name="ck_search_problem_engine"),
        CheckConstraint("pages IS NULL OR pages > 0", name="ck_search_problem_pages"),
    )
    client_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("client.id", ondelete="CASCADE"), primary_key=True)
    engine: Mapped[str] = mapped_column(String(8), primary_key=True)
    code: Mapped[str] = mapped_column(String(80), primary_key=True)
    subject: Mapped[str] = mapped_column(String(300))
    pages: Mapped[int | None] = mapped_column(Integer, nullable=True)
    first_seen: Mapped[datetime] = _ts()
    last_seen: Mapped[datetime] = _ts()
    resolved_at: Mapped[datetime | None] = _ts(nullable=True)
    alerted_at: Mapped[datetime | None] = _ts(nullable=True)
    alerted_pages: Mapped[int | None] = mapped_column(Integer, nullable=True)


class PageCheck(Base):
    """Своя суточная проверка страниц карты сайта (echo_api.page_check, миграция 0169): строка на клиента. subject: имя
    сайта, к которому относится память. run_error: почему прошлый проход прочитал не все. trouble: карты сайта нет или
    сайт молчит (причиной становится со второго прохода подряд). total, checked: адресов в карте и страниц с ответом в
    прошлом проходе. cursor: докуда дошел круг по карте. bad: плохие страницы [{url, code, at, known, sure}], не
    больше page_check.MAX_BAD на причину: at последняя попытка, known когда поломку видели, sure можно сообщать.
    blog_host: блог клиента на поддомене, ссылку на который искали на главной (NULL: блога нет); blog_linked: нашли ли
    ее (NULL: не знаем). Миграция 0200."""

    __tablename__ = "page_check"
    __table_args__ = (
        CheckConstraint("trouble IS NULL OR trouble IN ('sitemap', 'unreachable')", name="ck_page_check_trouble"),
    )
    client_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("client.id", ondelete="CASCADE"), primary_key=True)
    subject: Mapped[str] = mapped_column(String(300))
    run_at: Mapped[datetime] = _ts()
    run_error: Mapped[str | None] = mapped_column(String(40), nullable=True)
    trouble: Mapped[str | None] = mapped_column(String(16), nullable=True)
    total: Mapped[int | None] = mapped_column(Integer, nullable=True)
    checked: Mapped[int] = mapped_column(Integer)
    cursor: Mapped[str | None] = mapped_column(String(16), nullable=True)
    bad: Mapped[list] = mapped_column(JSONB)
    blog_host: Mapped[str | None] = mapped_column(String(253), nullable=True)
    blog_linked: Mapped[bool | None] = mapped_column(Boolean, nullable=True)


class PageWatchPage(Base):
    """Адрес карты сайта в проверке страниц (решение 1344): состояние в индексе Google (bucket из page_watch.BUCKETS и
    ответ Google кодами, без сырого JSON), показы, клики и средняя позиция за 28 дней и за прежние 28 (NULL: не знаем,
    0: Google показов не прислал в полном списке), состояние в поиске Яндекса по полной выборке Вебмастера. Адрес ушел
    из карты: строка удаляется. Здесь же последние статьи блога на поддомене (их отделяет page_watch_recent.own_pages).
    Стирается при отключении Google."""

    __tablename__ = "page_watch_page"
    __table_args__ = (
        CheckConstraint("bucket IS NULL OR inspected_at IS NOT NULL", name="ck_page_watch_page_bucket"),
        CheckConstraint("yandex_in_search IS NULL OR yandex_at IS NOT NULL", name="ck_page_watch_page_yandex"),
    )
    client_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("client.id", ondelete="CASCADE"), primary_key=True)
    url: Mapped[str] = mapped_column(String(1000), primary_key=True)
    bucket: Mapped[str | None] = mapped_column(String(24), nullable=True)
    coverage: Mapped[str | None] = mapped_column(String(160), nullable=True)
    canonical: Mapped[str | None] = mapped_column(String(2048), nullable=True)  # адрес, который Google выбрал главным
    last_crawl: Mapped[str | None] = mapped_column(String(40), nullable=True)
    inspected_at: Mapped[datetime | None] = _ts(nullable=True)
    tried_at: Mapped[datetime | None] = _ts(nullable=True)  # последний вопрос к Google, в том числе без ответа
    impressions: Mapped[int | None] = mapped_column(Integer, nullable=True)
    clicks: Mapped[int | None] = mapped_column(Integer, nullable=True)
    position: Mapped[float | None] = mapped_column(Float, nullable=True)
    prev_impressions: Mapped[int | None] = mapped_column(Integer, nullable=True)
    prev_clicks: Mapped[int | None] = mapped_column(Integer, nullable=True)
    yandex_in_search: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    yandex_at: Mapped[datetime | None] = _ts(nullable=True)


class PageWatchDay(Base):
    """Итог проверки страниц за день (решение 1344): история «было и стало». buckets: число адресов по состояниям.
    Без адресов. Стирается при отключении Google."""

    __tablename__ = "page_watch_day"
    client_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("client.id", ondelete="CASCADE"), primary_key=True)
    day: Mapped[date] = mapped_column(Date, primary_key=True)
    total: Mapped[int] = mapped_column(Integer)
    checked: Mapped[int] = mapped_column(Integer)
    indexed: Mapped[int] = mapped_column(Integer)
    yandex_in_search: Mapped[int | None] = mapped_column(Integer, nullable=True)
    buckets: Mapped[dict] = mapped_column(JSON().with_variant(JSONB(), "postgresql"))


class PageTask(Base):
    """Решение человека по странице из очереди (решение 1344): взята в работу, сделана или отклонена; строки нет:
    ждет решения. base_visits: визиты из поиска по Метрике за 28 дней на момент решения, с ними сравнивается результат.
    target_url: страница, с которой предложено слить. Чисел Google в строке нет, при отключении Google она остается."""

    __tablename__ = "page_task"
    __table_args__ = (
        CheckConstraint("kind IN ('fix', 'title', 'merge', 'rework', 'links')", name="ck_page_task_kind"),
        CheckConstraint("status IN ('in_work', 'done', 'dismissed')", name="ck_page_task_status"),
    )
    client_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("client.id", ondelete="CASCADE"), primary_key=True)
    url: Mapped[str] = mapped_column(String(1000), primary_key=True)
    kind: Mapped[str] = mapped_column(String(8), primary_key=True)
    status: Mapped[str] = mapped_column(String(12))
    target_url: Mapped[str | None] = mapped_column(String(1000), nullable=True)
    base_visits: Mapped[int | None] = mapped_column(Integer, nullable=True)
    base_to: Mapped[date | None] = mapped_column(Date, nullable=True)  # последний день периода base_visits
    decided_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("app_user.id", ondelete="SET NULL", name="fk_page_task_decided_by"), nullable=True)
    decided_at: Mapped[datetime] = _ts(default=now)


class PageTrial(Base):
    """Проверка приема на страницах сайта с контрольной группой (Issue #861, echo_api.page_trials, миграция 0115).

    pages: [{url, arm: link или control, pair: номер пары, read: прочитал ли Google (null: не знаем)}], состав записан
    при начале и не меняется, read пишет итог. apply_until: срок поставить ссылки. check_from: с какого дня считается
    итог (null: ссылки еще ставим). Состояния страниц это данные Google: строки стираются при его отключении."""

    __tablename__ = "page_trial"
    __table_args__ = (
        CheckConstraint("kind IN ('links')", name="ck_page_trial_kind"),
        CheckConstraint("status IN ('running', 'done', 'stopped')", name="ck_page_trial_status"),
        CheckConstraint("result IS NULL OR result IN ('helped', 'worse', 'not_proven', 'no_data')",
                        name="ck_page_trial_result"),
        CheckConstraint("(status = 'done') = (result IS NOT NULL)", name="ck_page_trial_done"),
        CheckConstraint("(status = 'running') = (finished_at IS NULL)", name="ck_page_trial_finished"),
        Index("ux_page_trial_running", "client_id", unique=True, postgresql_where=text("status = 'running'")),
        Index("ix_page_trial_client", "client_id"),
    )
    id: Mapped[uuid.UUID] = _id()
    client_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("client.id", ondelete="CASCADE"))
    kind: Mapped[str] = mapped_column(String(8))
    status: Mapped[str] = mapped_column(String(8))
    pages: Mapped[list] = mapped_column(JSON().with_variant(JSONB(), "postgresql"))
    started_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("app_user.id", ondelete="SET NULL", name="fk_page_trial_started_by"), nullable=True)
    started_at: Mapped[datetime] = _ts(default=now)
    apply_until: Mapped[datetime] = _ts()
    check_from: Mapped[datetime | None] = _ts(nullable=True)
    finished_at: Mapped[datetime | None] = _ts(nullable=True)
    result: Mapped[str | None] = mapped_column(String(12), nullable=True)
    reason: Mapped[str | None] = mapped_column(String(16), nullable=True)


class IndexGate(Base):
    """Калитка выпуска по индексации (Issue #609, B7.16, решение 147, миграция 0055): строка на клиента.

    Сигнал команде, а не остановка: публикатор эту таблицу не читает, паузу ставит человек существующей паузой клиента
    (решение 35). Строку с enabled = true заводит суточный проход всем с работающим Яндексом, enabled = false это выбор
    человека. min_share (проценты) и min_pages: пороги клиента, NULL = значения по умолчанию (echo_api.index_gate).
    state, sample, in_search, no_data: итог последнего расчета (open, closed, insufficient). closed_since: с какого
    расчета калитка закрыта; переживает insufficient (пропали данные не значит «открылась»). alert_pending:
    оповещение команде о закрытии или открытии еще не принято Telegram (снимается только после подтвержденной
    отправки, как у публикатора, решение 95)."""

    __tablename__ = "index_gate"
    __table_args__ = (
        CheckConstraint("min_share IS NULL OR min_share BETWEEN 1 AND 100", name="ck_index_gate_share"),
        CheckConstraint("min_pages IS NULL OR min_pages BETWEEN 5 AND 100", name="ck_index_gate_pages"),
        CheckConstraint("state IS NULL OR state IN ('open', 'closed', 'insufficient')", name="ck_index_gate_state"),
        CheckConstraint("alert_kind IS NULL OR alert_kind IN ('closed', 'reopened')", name="ck_index_gate_alert_kind"),
        CheckConstraint("alert_pending IS FALSE OR alert_kind IS NOT NULL", name="ck_index_gate_alert"),
        CheckConstraint("state IS NULL OR state <> 'closed' OR closed_since IS NOT NULL", name="ck_index_gate_closed"),
    )
    client_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("client.id", ondelete="CASCADE"), primary_key=True)
    enabled: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    min_share: Mapped[int | None] = mapped_column(SmallInteger, nullable=True)
    min_pages: Mapped[int | None] = mapped_column(SmallInteger, nullable=True)
    state: Mapped[str | None] = mapped_column(String(12), nullable=True)
    reason: Mapped[str | None] = mapped_column(String(16), nullable=True)  # код причины insufficient
    sample: Mapped[int | None] = mapped_column(SmallInteger, nullable=True)
    in_search: Mapped[int | None] = mapped_column(SmallInteger, nullable=True)
    no_data: Mapped[int | None] = mapped_column(SmallInteger, nullable=True)
    evaluated_at: Mapped[datetime | None] = _ts(nullable=True)
    closed_since: Mapped[datetime | None] = _ts(nullable=True)
    alert_pending: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    alert_kind: Mapped[str | None] = mapped_column(String(12), nullable=True)
    alert_tries: Mapped[int] = mapped_column(SmallInteger, default=0, server_default="0")
    alert_sent_at: Mapped[datetime | None] = _ts(nullable=True)
    # числа расчета, на котором калитка закрылась или открылась: их пишет оповещение, а не последний расчет
    alert_sample: Mapped[int | None] = mapped_column(SmallInteger, nullable=True)
    alert_in_search: Mapped[int | None] = mapped_column(SmallInteger, nullable=True)
    alert_at: Mapped[datetime | None] = _ts(nullable=True)
    updated_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("app_user.id", ondelete="SET NULL", name="fk_index_gate_updated_by"), nullable=True)
    updated_at: Mapped[datetime] = _ts(default=now)


access_invite = sa.Table(
    "access_invite", Base.metadata,
    sa.Column("id", sa.Uuid, primary_key=True),
    sa.Column("client_id", sa.Uuid, sa.ForeignKey("client.id", ondelete="CASCADE"), nullable=False),
    sa.UniqueConstraint("id", "client_id", name="uq_access_invite_project"),
    sa.Index("ix_access_invite_client", "client_id"),
    sa.Index("uq_access_invite_open", "client_id", unique=True, postgresql_where=sa.text("revoked_at IS NULL"),
             sqlite_where=sa.text("revoked_at IS NULL")),
    sa.Column("domain", sa.String(255), nullable=False),
    sa.Column("secret_hash", sa.LargeBinary, nullable=False, unique=True),
    sa.Column("created_by", sa.Uuid, sa.ForeignKey("app_user.id", ondelete="SET NULL")),
    sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
    sa.Column("revoked_at", sa.DateTime(timezone=True)),
    # шаг GitHub (access_github): последняя попытка по этой ссылке. Подключен ли репозиторий, знает repo_access
    sa.Column("repo_status", sa.String(16)),
    sa.Column("repo_reason", sa.String(32)),
    sa.Column("repo_at", sa.DateTime(timezone=True)),
    sa.Column("repo_attempt", sa.Integer),
)
access_invite_provider = sa.Table(
    "access_invite_provider", Base.metadata,
    sa.Column("invite_id", sa.Uuid, primary_key=True),
    sa.Column("client_id", sa.Uuid, nullable=False),
    sa.ForeignKeyConstraint(["invite_id", "client_id"], ["access_invite.id", "access_invite.client_id"],
                            name="fk_access_invite_step", ondelete="CASCADE"),
    sa.Column("provider", sa.String(16), primary_key=True),
    sa.Column("status", sa.String(16), nullable=False),
    sa.Column("reason", sa.String(32)),
    sa.Column("create_allowed", sa.Boolean, nullable=False, server_default=sa.false()),
    sa.CheckConstraint("provider IN ('yandex', 'google')", name="ck_access_invite_provider"),
    sa.CheckConstraint("status IN ('pending', 'connected', 'skipped', 'failed', 'waiting', 'missing')",
                       name="ck_access_invite_status"),
    sa.Column("state_hash", sa.LargeBinary, unique=True),
    sa.Column("browser_hash", sa.LargeBinary),
    sa.Column("state_expires_at", sa.DateTime(timezone=True)),
)
