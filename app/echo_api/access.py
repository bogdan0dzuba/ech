"""Допуск к регистрации и роль admin по логину Яндекса или e-mail (решение 52, docs/ADMIN.md раздел 2б).

Ключ человека (identity): «ya:<логин>» или «email:<адрес>». Почта на домене Яндекса сводится к логину Яндекса:
владелец ящика ivan.petrov@yandex.ru и есть владелец аккаунта ivan-petrov, поэтому допуск по любой из записей
действует и при входе через Яндекс ID, и при регистрации по почте (вход по почте делает отдельная задача: ей
достаточно передать сюда ключи человека через keys_for).

Кто может зарегистрироваться:
1. владелец (ECHO_SUPERADMIN_YANDEX_LOGIN): всегда, иначе закрытая регистрация заперла бы его самого;
2. человек с действующим приглашением в админы или приглашением клиента (раздел «Клиенты», echo_api.client_invites);
3. в режиме наблюдения: open всем, allowlist по списку кабинета или ECHO_SIGNUP_ALLOWLIST, closed никому.
Режим из кабинета (platform_setting.signup_mode) важнее ECHO_SIGNUP; пока его не меняли, действует окружение.
"""
import hmac
import re
from datetime import timedelta

from sqlalchemy import case, delete, func, select
from sqlalchemy.orm import Session

from echo_api.config import Settings, login_sha256, normalize_login
from echo_api.models import AccessGrant, AdminAccess, AppUser, Client, PlatformAuditLog, PlatformSetting, now

MODES = ("closed", "allowlist", "open")

# Разделы админки (решение 52). super_admin видит все; admin только открытые ему строкой admin_access.
# grantable=False: раздел только у суперадмина и не выдается (иначе admin управлял бы доступами).
SECTIONS = (
    {"key": "clients", "label": "Клиенты", "hint": "Сопровождение клиентов: список, статусы, оплаты",
     "default_for_admin": True, "grantable": True},
    {"key": "articles", "label": "Статьи", "hint": "Статьи клиентов на проверке и в публикации",
     "default_for_admin": True, "grantable": True},
    {"key": "ai_keys", "label": "Ключи ИИ", "hint": "Только просмотр и проверка; менять может только суперадмин",
     "default_for_admin": False, "grantable": True},
    {"key": "service_packages", "label": "Тарифы и автопубликация",
     "hint": "Назначить клиенту тариф, продлить, приостановить, снять. Вместе с разделом «Клиенты». Цены видны, "
             "суммы оплат и расходы нет",
     "default_for_admin": False, "grantable": True},
    {"key": "tariffs", "label": "Создание тарифов",
     "hint": "Список тарифов: добавить, изменить цену и условия, убрать в архив",
     "default_for_admin": False, "grantable": True},
    {"key": "finance", "label": "ДДС и финансы", "hint": "Счета, выписки, движение денег",
     "default_for_admin": False, "grantable": True},
    {"key": "finance_view", "label": "Прибыль и счет Echo AI",
     "hint": "Прибыль по клиентам и движение по счету Echo AI, только просмотр. Видны расходы и вывод владельцу",
     "default_for_admin": False, "grantable": True},
    {"key": "receipts", "label": "Поступления",
     "hint": "Приходы на счет Echo AI без клиента: указать, чей платеж, и отметить оплаченный период. Видны "
             "плательщик, назначение и все клиенты: сайт, первый неоплаченный день, при совпадении периодов даты "
             "прежних оплат. Расходов, остатка и прибыли нет",
     "default_for_admin": False, "grantable": True},
    {"key": "api", "label": "API и интеграции", "hint": "Ключи и подключения внешних сервисов компании",
     "default_for_admin": False, "grantable": True},
    {"key": "audit", "label": "Журнал действий", "hint": "Кто что менял в админке",
     "default_for_admin": False, "grantable": True},
    {"key": "leads", "label": "Продажи", "hint": "Заявки: контакт, результат разговора, заметки, предложение, удаление",
     "default_for_admin": False, "grantable": True},
    {"key": "settings", "label": "Настройки платформы", "hint": "Общие настройки кабинета",
     "default_for_admin": False, "grantable": True},
    {"key": "team", "label": "Команда", "hint": "Люди, роли, доступы и регистрация: только суперадмин",
     "default_for_admin": False, "grantable": False},
)
SECTION_KEYS = tuple(x["key"] for x in SECTIONS)
GRANTABLE = frozenset(x["key"] for x in SECTIONS if x["grantable"])
ADMIN_DEFAULT = frozenset(x["key"] for x in SECTIONS if x["default_for_admin"])
# Разделы сверх умолчания (деньги, ключи, интеграции, журнал, заявки, настройки): их число владелец видит в оповещении
# о включении входа админу (team_routes._set_disabled); выдача такого раздела сама дает оповещение (Issue #1737).
SENSITIVE_SECTIONS = GRANTABLE - ADMIN_DEFAULT
SIGNUP_MODE = "signup_mode"
INVITE_TTL = timedelta(days=7)
YANDEX_DOMAINS = frozenset({"yandex.ru", "ya.ru", "yandex.com", "yandex.by", "yandex.kz", "yandex.ua", "narod.ru"})
_CONTROL = re.compile(r"[\x00-\x1f\x7f]")
_LOGIN = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,62}[a-z0-9])?")
_EMAIL = re.compile(r"[^@\s\"'<>(),;:\\\[\]]{1,64}@(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}")


def identity_of(text: str | None) -> str | None:
    """Ключ человека из того, что ввел суперадмин или вернул вход. None: это не логин Яндекса и не e-mail."""
    value = (text or "").strip().lower()
    if not value or len(value) > 254 or _CONTROL.search(value):
        return None
    if "@" in value:
        if not _EMAIL.fullmatch(value):
            return None
        local, domain = value.rsplit("@", 1)
        if domain not in YANDEX_DOMAINS:
            return "email:" + value
        value = local.split("+", 1)[0]  # ivan+shop@yandex.ru приходит в тот же ящик
    login = normalize_login(value)
    return "ya:" + login if _LOGIN.fullmatch(login) and "--" not in login else None


def identity_lenient(text: str | None) -> str | None:
    """Ключ для того, что пришло от Яндекса или из окружения: строгий разбор, а если он не подошел (логин с «_»,
    очень длинный, редкий домен), то сам логин без учета регистра. Иначе такой человек не прошел бы даже открытую
    регистрацию. Ввод суперадмина разбирается строго (identity_of), чтобы опечатка не стала допуском."""
    key = identity_of(text)
    raw = (text or "").strip().lower()
    if key is None and re.search(r"[a-z0-9]", raw) and not re.search(r"\s", raw) and not _CONTROL.search(raw):
        key = ("email:" if "@" in raw else "ya:") + (raw if "@" in raw else normalize_login(raw))
    return key


def shown(identity: str) -> str:
    """Как показать ключ в кабинете: логин Яндекса или адрес."""
    return identity.split(":", 1)[1]


def keys_for(user: AppUser) -> set[str]:
    """Все ключи человека. Почта появится вместе с регистрацией по e-mail (атрибут email у app_user)."""
    keys = {identity_lenient(getattr(user, "yandex_login", None)), identity_lenient(getattr(user, "email", None))}
    keys.discard(None)
    return keys


def ya_login_of_email_sql(column):
    """SQL-выражение: логин Яндекса из почты на домене Яндекса (как identity_of), иначе NULL."""
    low = func.lower(column)
    local = func.split_part(func.split_part(low, "@", 1), "+", 1)
    return case((func.split_part(low, "@", 2).in_(sorted(YANDEX_DOMAINS)), func.replace(local, ".", "-")),
                else_=None)


def users_by_identity(db: Session, identity: str, lock=False) -> list[AppUser]:
    kind, value = identity.split(":", 1)
    if kind == "ya":
        cond = func.replace(func.lower(AppUser.yandex_login), ".", "-") == value
        if hasattr(AppUser, "email"):  # вошел только по почте ivan.petrov@yandex.ru: тот же человек, что ivan-petrov
            cond = cond | (ya_login_of_email_sql(AppUser.email) == value)
    else:
        # логин Яндекса бывает адресом (аккаунт на своем домене в Яндекс 360): keys_for дает ему ключ email:
        cond = func.lower(AppUser.yandex_login) == value
        if hasattr(AppUser, "email"):
            cond = cond | (func.lower(AppUser.email) == value)
    query = select(AppUser).where(cond)
    if lock:  # два аккаунта одного человека берем по номерам, как люди в остальных действиях (Issue #1514)
        query = query.order_by(AppUser.id).with_for_update()
    return sorted(db.scalars(query), key=lambda u: u.created_at)


def signup_mode(db: Session, settings: Settings) -> tuple[str, str]:
    """(режим, источник): interface, если суперадмин выбрал режим в кабинете, иначе server (ECHO_SIGNUP)."""
    row = db.get(PlatformSetting, SIGNUP_MODE)
    if row is not None and row.value in MODES:
        return row.value, "interface"
    return settings.signup, "server"


def server_allowlist(settings: Settings) -> set[str]:
    return {k for k in (identity_lenient(x) for x in settings.allowlist) if k}


def _active(query):
    current = now()
    return query.where(AccessGrant.used_at.is_(None),
                       (AccessGrant.expires_at.is_(None)) | (AccessGrant.expires_at > current))


def active_invites(db: Session, keys, lock=False) -> list[AccessGrant]:
    if not keys:
        return []
    query = _active(select(AccessGrant).where(AccessGrant.kind == "admin_invite", AccessGrant.identity.in_(keys)))
    return list(db.scalars(query.with_for_update() if lock else query))


def is_owner_login(settings: Settings, login: str) -> bool:
    """Владелец: логин из ECHO_SUPERADMIN_YANDEX_LOGIN, а без переменной хэш из кода (решение 53). Одна проверка
    для входа (auth_service) и для допуска регистрации."""
    if settings.owner_login:
        return normalize_login(login) == settings.owner_login
    return bool(settings.owner_login_sha256) and hmac.compare_digest(login_sha256(login), settings.owner_login_sha256)


def is_owner(settings: Settings, keys) -> bool:
    """Для допуска регистрации владелец только по переменной сервера ECHO_SUPERADMIN_YANDEX_LOGIN: хэш из кода
    регистрацию не открывает (решение 53, test_code_login_does_not_open_signup). Аккаунт владельца уже есть, так что
    вход ему это не закрывает; новый владелец без переменной проходит обычный режим регистрации."""
    return bool(settings.owner_login) and ("ya:" + settings.owner_login) in keys


def registration_target(db: Session, settings: Settings, keys, *, yandex=False) -> tuple[bool, Client | None]:
    """Решение и уже оплаченная карточка для первой регистрации. Вызывается повторно после проверки кода."""
    from echo_api import client_invites as ci
    from echo_api import client_seat
    from echo_api.work_access import enforcing

    keys = set(keys)
    mode, _ = signup_mode(db, settings)
    strict = enforcing()
    if not keys:
        return not strict and mode == "open", None
    if (is_owner(settings, keys) and (yandex or not strict)) or active_invites(db, keys, lock=True):
        return True, None
    query = _active(select(AccessGrant).where(
        AccessGrant.kind == "client_invite", AccessGrant.identity.in_(keys)))
    if mode == "closed":
        query = query.join(AppUser, AppUser.id == AccessGrant.created_by).where(
            AppUser.platform_role == "super_admin", AppUser.disabled_at.is_(None))
    query = query.order_by(AccessGrant.created_at).limit(1)
    ci.card_first(db, query)
    grant = db.scalar(query.with_for_update(of=AccessGrant))
    if grant is not None and client_seat.is_seat(db, grant):
        project = client_seat.target(db, grant)
        if project is not None:
            return True, project
        grant = None  # место пропало: дальше обычные правила, приглашение им не мешает и не помогает
    if grant is not None and grant.invited_client_id is not None:
        try:
            client = ci.paid_client(db, grant.invited_client_id, grant.id)
            if grant.expires_at <= now():
                return False, None
            return True, client
        except ci.InviteError:
            return False, None
    # Список, открытый режим и старое приглашение без оплаченной карточки не дают доступ.
    if strict:
        return False, None
    if mode == "open" or grant is not None:
        return True, None
    if mode != "allowlist":
        return False, None
    if keys & server_allowlist(settings):
        return True, None
    listed = select(AccessGrant.id).where(AccessGrant.kind == "signup", AccessGrant.identity.in_(keys))
    return db.scalar(listed.limit(1)) is not None, None


def signup_allowed(db: Session, settings: Settings, keys) -> bool:
    return registration_target(db, settings, keys)[0]


def audit(db: Session, actor: AppUser | None, action: str, object_id="", **detail) -> None:
    """Журнал платформы. Без логинов и адресов (это ПДн): только id строк и флаги."""
    db.add(PlatformAuditLog(actor_user_id=actor.id if actor else None,
                            actor_role=actor.platform_role if actor else "system",
                            action=action, object_id=str(object_id), detail=detail))


def apply_on_login(db: Session, user: AppUser, created: bool) -> bool:
    """После входа (до commit): отметить использованный допуск и выдать роль admin по приглашению.

    Приглашение применяется и к уже существующему человеку: суперадмин мог пригласить его, пока тот входил впервые.
    Отключенный человек сюда не доходит (вход отказывает раньше). super_admin приглашение не понижает.
    Приглашение клиента гасится здесь же (client_invites.apply_on_signup): новому аккаунту переносятся компания и
    тариф из приглашения, существующего человека оно не меняет.
    Возвращает True, если по приглашению выдана роль admin (вызывающий после commit оповещает владельца, решение 112).
    """
    from echo_api import auth_service, client_invites  # не на уровне модуля: оба импортируют access

    keys = keys_for(user)
    if not keys:
        return False
    granted = False
    current = now()
    if created:
        for grant in db.scalars(select(AccessGrant).where(
                AccessGrant.kind == "signup", AccessGrant.identity.in_(keys), AccessGrant.used_at.is_(None))):
            grant.used_at, grant.used_by = current, user.id
    client_invites.apply_on_signup(db, user, keys, created)
    for invite in active_invites(db, keys, lock=True):
        invite.used_at, invite.used_by = current, user.id
        if user.platform_role == "client":
            user.platform_role = "admin"
            set_sections(db, user, ADMIN_DEFAULT, None)
            # прежние сеансы админскими не становятся (Issue #629, A1-03); сеанс этого входа создается после commit
            ended = auth_service.end_user_sessions(db, user.id)
            audit(db, None, "admin.invite_used", user.id, invite_id=str(invite.id), sections=sorted(ADMIN_DEFAULT),
                  sessions_ended=ended)
            granted = True
    return granted


def sections_of(db: Session, user: AppUser) -> list[str]:
    """Открытые человеку разделы админки в порядке каталога. Читается из базы на каждый запрос."""
    if user.platform_role == "super_admin":
        return list(SECTION_KEYS)
    if user.platform_role != "admin":
        return []
    have = set(db.scalars(select(AdminAccess.section).where(AdminAccess.user_id == user.id)))
    return [k for k in SECTION_KEYS if k in have and k in GRANTABLE]


def may(db: Session, user: AppUser, *sections: str) -> bool:
    """Открыт хотя бы один из разделов. super_admin проходит всегда."""
    return bool(set(sections) & set(sections_of(db, user)))


def client_staff():
    """Сотрудники, которым открыты «Клиенты»: их можно назначить ведущим и отметить, что они привели клиента."""
    opened = select(AdminAccess.user_id).where(AdminAccess.section == "clients")
    return select(AppUser).where(AppUser.disabled_at.is_(None), (AppUser.platform_role == "super_admin") | (
        (AppUser.platform_role == "admin") & AppUser.id.in_(opened)))


def is_staff(db: Session, user_id) -> bool:
    return db.scalar(client_staff().where(AppUser.id == user_id)) is not None


def staff_name(user: AppUser) -> str:
    return user.display_name or user.yandex_login or user.email or "без имени"


def set_sections(db: Session, user: AppUser, sections, actor: AppUser | None) -> tuple[list[str], list[str]]:
    """Заменить набор разделов админа. Вернуть (добавлено, убрано). Ключи уже проверены вызывающим."""
    want = set(sections) & GRANTABLE
    have = set(db.scalars(select(AdminAccess.section).where(AdminAccess.user_id == user.id)))
    added, removed = sorted(want - have), sorted(have - want)
    if removed:
        db.execute(delete(AdminAccess).where(AdminAccess.user_id == user.id, AdminAccess.section.in_(removed)))
    for key in added:
        db.add(AdminAccess(user_id=user.id, section=key, granted_by=actor.id if actor else None))
    return added, removed


def drop_invites(db: Session, user: AppUser, actor: AppUser | None) -> int:
    """Погасить действующие приглашения в админы на любой ключ человека. Вызывается при прямой выдаче и при снятии
    роли: иначе оставшееся приглашение вернуло бы снятую роль при следующем входе (apply_on_login)."""
    invites = active_invites(db, keys_for(user), lock=True)
    for invite in invites:
        db.delete(invite)
        audit(db, actor, "admin.invite_cancel", invite.id, reason="role_changed")
    return len(invites)
