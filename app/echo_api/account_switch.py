"""Несколько аккаунтов в одном браузере и смена аккаунта без повторного входа (решение в docs/ACCOUNT-SWITCH.md).

Аккаунты не объединяются и не связываются: каждый вход по-прежнему дает свою серверную сессию (`user_session`) со своим
сроком, своим окном свежего входа и своим вторым фактором. Новое только одно: браузер хранит сессии других аккаунтов,
в которые в нем входили, в cookie `echo_accounts` (httponly, путь `/auth`, те же флаги, что у cookie сеанса).
На сервере ничего нового не хранится: нет таблицы «аккаунты браузера», нет связи между людьми, миграции нет.

Правила:
- в cookie только токены сессий (как в cookie сеанса, session_cookie), до `MAX_OTHER` штук, без адресов и имен;
- сессия попадает туда только из cookie сеанса этого же браузера при входе в другой аккаунт или при смене аккаунта;
- одна сессия на человека: прежняя сессия того же человека в этом браузере закрывается на сервере;
- смена аккаунта ничего не продлевает и не освежает: срок, `created_at` и `mfa_at` целевой сессии не меняются, поэтому
  смена своих способов входа и приложения требует свежего входа именно этого аккаунта;
- режим поддержки прежнего аккаунта закрывается на сервере, cookie `echo_support` и выбор проекта `echo_project`
  стираются: ни поддержка, ни проект не переходят в другой аккаунт;
- список аккаунтов для экрана читается только из cookie этого браузера, адреса и логины в нем замаскированы.

Модуль не импортирует auth_routes (цикл импорта): имена cookie здесь свои и совпадают с support, projects.
"""
import hashlib
import logging
import re
from datetime import timedelta

from fastapi import HTTPException, Request, Response
from sqlalchemy import select
from sqlalchemy.orm import Session

from echo_api import auth_service as svc
from echo_api import session_cookie
from echo_api.config import Settings
from echo_api.models import AppUser, PlatformAuditLog, UserSession, now

log = logging.getLogger("echo_api.auth")

SUPPORT_COOKIE = "echo_support"  # support.COOKIE
PROJECT_COOKIE = "echo_project"  # projects.COOKIE
WALLET_COOKIE = "echo_accounts"
WALLET_PATH = "/auth"  # cookie уходит только на маршруты входа, не с каждым запросом /api
MAX_OTHER = 4  # кроме текущего: всего до 5 аккаунтов в браузере
HEADER = "X-Echo-Account"  # id человека, под которым вкладка показывает кабинет
_TOKEN = re.compile(r"^[A-Za-z0-9_-]{20,128}$")
_KEY = re.compile(r"^[0-9a-f]{20}$")


def parse(raw: str | None) -> list[str]:
    """Токены из cookie: только знакомый вид, без повторов, не больше MAX_OTHER. Мусор молча отбрасывается."""
    out: list[str] = []
    for part in (raw or "")[:2048].split("."):
        if _TOKEN.match(part) and part not in out:
            out.append(part)
        if len(out) >= MAX_OTHER:
            break
    return out


def key_of(raw: str) -> str:
    """Ключ записи для экрана и для POST /auth/switch: не токен и не хеш из базы (из него токен не получить)."""
    return hashlib.sha256(b"echo-account|" + svc.hash_token(raw)).hexdigest()[:20]


def valid_key(key) -> bool:
    return isinstance(key, str) and bool(_KEY.match(key))


def peek(db: Session, raw: str | None):
    """(человек, сессия) для живой сессии или None. В отличие от user_for_session ничего не продлевает, не удаляет и
    не отмечает в ограничителе: чтение списка аккаунтов не должно освежать чужие сессии браузера."""
    if not raw or not _TOKEN.match(raw):
        return None
    sess = db.scalar(select(UserSession).where(UserSession.token_hash == svc.hash_token(raw)))
    if sess is None:
        return None
    current = now()
    hard_limit = svc._aware(sess.created_at) + timedelta(days=svc.ABSOLUTE_SESSION_DAYS)
    if svc._aware(sess.expires_at) <= current or hard_limit <= current:
        return None
    user = db.get(AppUser, sess.user_id)
    if user is None or user.disabled_at is not None:
        return None
    return user, sess


def header_mismatch(request: Request, user_id) -> bool:
    """Заголовок аккаунта вкладки есть и называет другого человека."""
    asked = request.headers.get(HEADER)
    return asked is not None and bool(asked.strip()) and asked.strip() != str(user_id)


def check_header(request: Request, user: AppUser) -> None:
    """Вкладка, открытая под другим аккаунтом, после смены аккаунта в соседней вкладке шлет id прежнего человека:
    409 account_changed, запрос не выполняется, вкладка перезагружается. Без заголовка (переход по ссылке, старый
    кабинет) проверки нет: права решает сессия, заголовок только защищает от записи «не в тот аккаунт»."""
    if header_mismatch(request, user.id):
        raise HTTPException(409, "account_changed")


def _put(response: Response, name: str, value: str, settings: Settings, path: str, max_age: int):
    response.set_cookie(name, value, max_age=max_age, path=path, httponly=True, secure=settings.cookie_secure,
                        samesite="lax")


def _write_wallet(response: Response, tokens: list[str], settings: Settings):
    if tokens:
        _put(response, WALLET_COOKIE, ".".join(tokens), settings, WALLET_PATH, settings.session_days * 86400)
    else:
        response.delete_cookie(WALLET_COOKIE, path=WALLET_PATH)


def _forget_context(response: Response):
    """Режим поддержки и выбранный проект принадлежат аккаунту, а не браузеру: в другой аккаунт они не переходят."""
    response.delete_cookie(SUPPORT_COOKIE, path="/")
    response.delete_cookie(PROJECT_COOKIE, path="/")


def _end_support(db: Session, user: AppUser):
    from echo_api import (
        support as support_mod,  # support импортирует auth_service: импорт здесь, как в end_user_sessions
    )

    support_mod.end_open(db, user.id, reason="account_switch")


def _arrange(db: Session, active_user_id, candidates: list[str]) -> tuple[list[str], list[str]]:
    """Разложить токены (по убыванию свежести) на «оставить» и «закрыть»: живые, по одному на человека, не активного
    человека, не больше MAX_OTHER. Закрываются только живые лишние сессии (того же человека или сверх предела)."""
    keep: list[str] = []
    close: list[str] = []
    seen = {active_user_id}
    for tok in candidates:
        found = peek(db, tok)
        if found is None:
            continue
        user, _ = found
        if user.id in seen or len(keep) >= MAX_OTHER:
            close.append(tok)
            continue
        seen.add(user.id)
        keep.append(tok)
    return keep, close


def after_login(request: Request, response: Response, db: Session, user: AppUser, new_raw: str,
                settings: Settings) -> None:
    """Вызывается после удачного входа, когда новая сессия уже выдана (cookie сеанса ставит вызывающий).

    Прежняя сессия этого браузера другого человека уходит в cookie echo_accounts: так вход в еще один аккаунт не
    выкидывает из первого. Прежняя сессия того же человека закрывается (повторный вход заменяет ее). Если сменился
    человек, его режим поддержки закрывается и выбор проекта стирается."""
    old_raw = session_cookie.token(request.scope, settings)
    old = peek(db, old_raw) if old_raw and old_raw != new_raw else None
    candidates = ([old_raw] if old is not None else []) + [t for t in parse(request.cookies.get(WALLET_COOKIE))
                                                          if t != new_raw]
    keep, close = _arrange(db, user.id, candidates)
    if old is not None and old[0].id != user.id:
        _end_support(db, old[0])
        _forget_context(response)
        db.commit()
    for tok in close:
        svc.end_session(db, tok)  # commit внутри
    _write_wallet(response, keep, settings)


def _mask_domain(domain: str) -> str:
    """mail.ru -> m•••.ru: зона остается (отличить аккаунты), имя домена (часто название компании) скрыто."""
    name, dot, zone = domain.rpartition(".")
    return (name[:1] + "•••" + dot + zone) if name else "•••"


def account_hint(user: AppUser) -> str | None:
    """Почта или логин с маской: свой аккаунт человек узнает, чужому адрес не раскрываем."""
    if user.email:
        local, _, domain = user.email.partition("@")
        return (local[:1] + "•••@" + _mask_domain(domain)) if local else None
    return user.yandex_login[:2] + "•••" if user.yandex_login else None


def _view(user: AppUser, sess: UserSession, raw: str, is_current: bool) -> dict:
    """Запись списка без адресов и логинов целиком: имя (если это не часть адреса), подсказка с маской, роль, способ."""
    name = (user.display_name or "").strip() or None
    if user.email:
        if name and name.lower() == user.email.partition("@")[0].lower():
            name = None  # имя по умолчанию это часть адреса до @: целиком не показываем
    elif user.yandex_login:
        if name and name.lower() == user.yandex_login.lower():
            name = None
    return {"key": key_of(raw), "name": name, "hint": account_hint(user), "role": user.platform_role,
            "method": sess.method, "current": is_current}


def listing(request: Request, db: Session, settings: Settings) -> tuple[list[dict], list[str], bool]:
    """Аккаунты браузера: текущий первым, затем остальные по свежести. Возвращает (записи, токены для cookie, нужно ли
    переписать cookie). Только чтение базы."""
    active_raw = session_cookie.token(request.scope, settings)
    active = peek(db, active_raw)
    wallet = parse(request.cookies.get(WALLET_COOKIE))
    items: list[dict] = []
    seen = set()
    if active is not None:
        items.append(_view(active[0], active[1], active_raw, True))
        seen.add(active[0].id)
    keep: list[str] = []
    for tok in wallet:
        if tok == active_raw:
            continue
        found = peek(db, tok)
        if found is None or found[0].id in seen:
            continue
        seen.add(found[0].id)
        keep.append(tok)
        items.append(_view(found[0], found[1], tok, False))
    return items, keep, keep != wallet


def switch(request: Request, response: Response, db: Session, key: str, settings: Settings) -> AppUser | None:
    """Сделать текущим аккаунт с ключом key из cookie этого браузера. None, если такой живой записи нет (чужой ключ,
    сессия закончилась или закрыта): тогда в response только исправленная cookie. Ставит cookie; commit внутри."""
    wallet = parse(request.cookies.get(WALLET_COOKIE))
    target_raw = next((t for t in wallet if key_of(t) == key), None) if valid_key(key) else None
    target = peek(db, target_raw) if target_raw else None
    active_raw = session_cookie.token(request.scope, settings)
    active = peek(db, active_raw) if active_raw != target_raw else None
    if target is None:
        keep, _ = _arrange(db, active[0].id if active else None, [t for t in wallet if t != target_raw])
        db.rollback()
        _write_wallet(response, keep, settings)
        return None
    user, sess = target
    rest = [t for t in wallet if t != target_raw]
    if active is not None and active[0].id != user.id:
        rest = [active_raw] + rest
    elif active is not None:
        svc.end_session(db, active_raw)  # та же личность дважды: старшая сессия лишняя
    keep, close = _arrange(db, user.id, rest)
    if active is not None and active[0].id != user.id:
        _end_support(db, active[0])
    db.add(PlatformAuditLog(actor_user_id=user.id, actor_role=user.platform_role, action="account.switch",
                            object_id=str(user.id), detail={}))
    db.commit()
    for tok in close:
        svc.end_session(db, tok)
    session_cookie.put_session(response, target_raw, settings, svc.seconds_left(sess))
    _write_wallet(response, keep, settings)
    _forget_context(response)
    log.info("Смена аккаунта в браузере")
    return user


def logout_browser(request: Request, response: Response, db: Session, settings: Settings) -> int:
    """Выйти из всех аккаунтов этого браузера (общий компьютер): закрыть на сервере текущую сессию и все сессии из
    echo_accounts, закрыть режим поддержки, стереть cookie. Сеансы этих людей на других устройствах не трогаются
    (для этого «Выйти на всех устройствах»). Возвращает число закрытых сессий."""
    active_raw = session_cookie.token(request.scope, settings)
    tokens = [t for t in [active_raw] if t] + parse(request.cookies.get(WALLET_COOKIE))
    ended = 0
    for tok in dict.fromkeys(tokens):
        found = peek(db, tok)
        if found is not None:
            _end_support(db, found[0])
            db.commit()
            ended += 1
        svc.end_session(db, tok)
    session_cookie.drop_session(response, settings)
    response.delete_cookie(WALLET_COOKIE, path=WALLET_PATH)
    _forget_context(response)
    return ended
