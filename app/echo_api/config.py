"""Настройки из окружения. Секреты здесь не хранятся: ключи читает yandex_oauth (secrets.env на сервере)."""
import hashlib
import os
from dataclasses import dataclass

CONSENT_KINDS = ("pd", "offer")

# Решение 53 (уточняет 48): владелец записан в репозитории хэшем SHA-256 своего нормализованного Яндекс-логина
# (сам логин в репозиторий не кладем: AGENTS.md, персональные данные). Хэш действует, только если на сервере не задана
# переменная ECHO_SUPERADMIN_YANDEX_LOGIN (переменная из консоли root важнее; значение "-" выключает владельца совсем).
# По нему владелец при входе получает super_admin, лишь пока роли ни у кого нет; после выдачи роль привязана к человеку,
# и правка этой строки ее никому не передает. Менять строку только решением владельца.
OWNER_YANDEX_LOGIN_SHA256 = "79a2b07b5d4f1716278a03a41ecb1d6a2e49accf8c2deb7b87bddffbd279939b"
OWNER_OFF = "-"


def normalize_login(value: str) -> str:
    """Яндекс считает логины без учета регистра и точку равной дефису."""
    return value.strip().lower().replace(".", "-")


def login_sha256(value: str) -> str:
    return hashlib.sha256(normalize_login(value).encode()).hexdigest()


@dataclass(frozen=True)
class Settings:
    app_origin: str
    cookie_secure: bool
    signup: str  # open | allowlist | closed
    allowlist: frozenset
    consent_version: str
    session_days: int
    owner_login: str = ""  # Яндекс-логин владельца: роль super_admin (решения 48, 53); особого клиента нет (решение 99)
    owner_login_sha256: str = ""  # хэш логина владельца из кода, если переменной нет (решение 53)
    owner_login_source: str = ""  # env (переменная на сервере) | code (OWNER_YANDEX_LOGIN_SHA256) | off
    email_login: bool = True  # вход по коду из письма (решение 50): работает, когда настроен Postbox; off выключает
    # учетка Тильды на сервере настроена (Issue #280, решение 813): кабинет обещает выход статьи Тильды только при on
    tilda_server: bool = False
    admin_invite_mail: bool = False  # письмо приглашения админа (#186): выкл., пока нет ECHO_ADMIN_INVITE_MAIL=on
    # почта из Яндекс ID при входе (право login:email, решение 949): выкл., пока нет ECHO_YANDEX_EMAIL=on; включать
    # только после того, как в приложении Яндекс OAuth включен доступ к адресу почты (иначе Яндекс отказывает во входе)
    yandex_email: bool = False
    # первая диагностика сайта сама после сохранения (Issue #439): off выключает автозапуск, кнопка плана работает
    site_auto_plan: bool = True
    api_origin: str = "https://api.echo-ai.tech"  # адрес API для webhook бота уведомлений Telegram (решение 51)
    # бесплатный аудит с лендинга (решение 59): страницы, которым разрешен CORS открытого адреса /public/audit
    audit_origins: tuple = ("https://echo-ai.tech", "https://www.echo-ai.tech")
    # ECHO_AUDIT_CONSENT_VERSION сбор НЕ включает (Issue #202): версия согласия берется только из настройки админки;
    # поле оставлено, чтобы экран показал «переменная задана и игнорируется»
    audit_consent_version: str = ""


def get_settings() -> Settings:
    signup = os.getenv("ECHO_SIGNUP", "closed").strip().lower()
    if signup not in ("open", "allowlist", "closed"):
        signup = "closed"  # неверное значение не должно открывать регистрацию
    # логины Яндекса и адреса почты (с @) через запятую
    allowlist = frozenset(
        x.strip().lower() for x in os.getenv("ECHO_SIGNUP_ALLOWLIST", "").split(",") if x.strip()
    )
    env_owner = os.getenv("ECHO_SUPERADMIN_YANDEX_LOGIN", "").strip()
    version = os.getenv("ECHO_CONSENT_VERSION", "2026-12-08").strip()
    if not version or len(version) > 32 or "|" in version:
        raise ValueError("ECHO_CONSENT_VERSION: от 1 до 32 символов, без символа |")
    # переменная сбор не включает и не проверяется: любое значение только показывает предупреждение на экране заявок,
    # служба из-за него не должна отказываться запускаться (Issue #202, приемка PR 277)
    audit_version = os.getenv("ECHO_AUDIT_CONSENT_VERSION", "").strip()
    return Settings(
        app_origin=os.getenv("ECHO_APP_ORIGIN", "https://app.echo-ai.tech").rstrip("/"),
        cookie_secure=os.getenv("ECHO_COOKIE_SECURE", "1") != "0",
        signup=signup,
        allowlist=allowlist,
        consent_version=version,
        session_days=30,
        owner_login="" if env_owner == OWNER_OFF else normalize_login(env_owner),
        owner_login_sha256="" if env_owner else OWNER_YANDEX_LOGIN_SHA256,
        owner_login_source="off" if env_owner == OWNER_OFF else "env" if env_owner else "code",
        email_login=os.getenv("ECHO_EMAIL_LOGIN", "on").strip().lower() != "off",
        admin_invite_mail=os.getenv("ECHO_ADMIN_INVITE_MAIL", "off").strip().lower() == "on",
        yandex_email=os.getenv("ECHO_YANDEX_EMAIL", "off").strip().lower() == "on",
        tilda_server=os.getenv("ECHO_TILDA_SERVER", "off").strip().lower() == "on",
        site_auto_plan=os.getenv("ECHO_SITE_AUTO_PLAN", "on").strip().lower() != "off",
        api_origin=os.getenv("ECHO_API_ORIGIN", "https://api.echo-ai.tech").strip().rstrip("/"),
        audit_origins=tuple(
            x.strip().rstrip("/")
            for x in os.getenv("ECHO_AUDIT_ORIGINS", "https://echo-ai.tech,https://www.echo-ai.tech").split(",")
            if x.strip()
        ),
        audit_consent_version=audit_version,
    )
