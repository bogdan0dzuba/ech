"""Админка (/api/admin/*): решение 48, docs/ADMIN.md раздел 2 «Проверка на сервере».

Каждый маршрут роутера проходит require_admin (роль читается из базы на каждый запрос). main.py при запуске
проверяет, что ни один маршрут /api/admin/* не обходит эту зависимость; тест матрицы маршрутов перебирает их все.
Роль админа не дает доступа к данным клиентов: здесь только данные компании.
"""
import os
import uuid

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field, SecretStr, StrictBool, StrictStr
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from echo_api import (
    access,
    account_switch,
    ai_gateway,
    ai_keys,
    crypto,
    hidden_projects,
    mfa,
    session_cookie,
    threads_app,
    vk_reader,
)
from echo_api import auth_service as svc
from echo_api import support as support_mod
from echo_api.config import Settings, get_settings
from echo_api.database import get_db
from echo_api.models import AppUser, PlatformSecret, now
from echo_api.notify import bot as notify_bot
from echo_api.notify import team as notify_team
from echo_api.publishing import pictures, rewrite

ADMIN_ROLES = ("admin", "super_admin")


class Admin:
    def __init__(self, user, session):
        self.user, self.session = user, session


def require_admin(
    request: Request,
    response: Response,
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> Admin:
    admin = admin_any_mode(request, response, db, settings)
    if support_mod.active(db, request, admin.user) is not None:
        raise HTTPException(403, "support_mode")  # контекст клиента и контекст админки не смешиваются (ADMIN.md 3а)
    return admin


def admin_any_mode(request: Request, response: Response, db: Session, settings: Settings) -> Admin:
    """Админ по сессии, в том числе в режиме «поддержка» (нужно только для входа в режим и выхода из него)."""
    raw = session_cookie.token(request.scope, settings)
    found = svc.user_for_session(db, raw, settings)
    if found is None:
        raise HTTPException(401, "unauthorized")
    user, sess, touched = found
    account_switch.check_header(request, user)  # вкладка под прежним аккаунтом после смены аккаунта: 409
    if user.platform_role not in ADMIN_ROLES:
        raise HTTPException(403, "admin_only")
    # второй фактор (Issue #64, ADMIN.md правило 5, решение 93): добровольный; кто подключил приложение TOTP,
    # в каждой сессии сначала вводит код (403 totp_required)
    mfa.check_session(db, user, sess)
    if touched or session_cookie.outdated(request.scope, settings):
        session_cookie.put_session(response, raw, settings, svc.seconds_left(sess))
    hidden_projects.hide(db, request, user)  # скрытых проектов для сотрудника нет ни в одном маршруте админки
    return Admin(user, sess)


def fresh_until(sess):
    """До какого времени доступны изменения в админке: до конца сессии. Повторного входа или кода через 10 минут нет
    ни у одного действия (docs/ADMIN.md, раздел 2б). Свои способы входа и приложение для кодов: mfa.fresh_until."""
    return svc._aware(sess.expires_at)


def _trace(db: Session, request: Request, admin: Admin) -> None:
    """След в журнале клиента, когда право на маршрут уже подтверждено (team_project.note_admin)."""
    from echo_api import team_project  # не на уровне модуля: круг импортов

    team_project.note_admin(db, admin.user, getattr(request.scope.get("route"), "path", ""),
                            request.path_params.get("client_id"))


def require_super(request: Request, admin: Admin = Depends(require_admin), db: Session = Depends(get_db)) -> Admin:
    """Только super_admin: роли, допуск регистрации, изменение ключей ИИ (решение 52). Проверка после require_admin,
    поэтому клиент получает admin_only, а admin получает super_admin_only."""
    if admin.user.platform_role != "super_admin":
        raise HTTPException(403, "super_admin_only")
    _trace(db, request, admin)
    return admin


def require_section(*keys: str, trace: bool = True):
    """Раздел админки: super_admin проходит всегда, admin только с открытым ему разделом (решение 52). Разделов
    несколько: достаточно любого из них. trace=False: у маршрута дальше стоит еще одна проверка, след пишет она."""
    if not keys or not set(keys) <= set(access.SECTION_KEYS):
        raise ValueError(keys)

    def dependency(request: Request, admin: Admin = Depends(require_admin), db: Session = Depends(get_db)) -> Admin:
        if not access.may(db, admin.user, *keys):
            raise HTTPException(403, "section_closed")
        if trace:
            _trace(db, request, admin)
        return admin

    dependency.__name__ = "require_section_" + "_or_".join(keys)
    # sections: матрица маршрутов в тестах сверяет, какие разделы открывают маршрут
    vars(dependency).update(role_guard=True, sections=frozenset(keys), traced=trace)
    return dependency


require_ai_keys = require_section("ai_keys")


def require_super_fresh(admin: Admin = Depends(require_super)) -> Admin:
    """Изменения суперадмина: в течение всей сессии, повторный вход не нужен. Окно задает только fresh_until."""
    if fresh_until(admin.session) is None:
        raise HTTPException(403, "reauth_required")
    return admin


router = APIRouter(prefix="/api/admin", dependencies=[Depends(require_admin)])


def api_routes(app):
    """(путь, методы, dependant) всех маршрутов приложения. FastAPI 0.16x хранит подключенные роутеры обертками
    (effective_route_contexts), старые версии плоским списком APIRoute: поддержаны оба вида."""
    for route in app.routes:
        contexts = getattr(route, "effective_route_contexts", None)
        for item in (contexts() if contexts else [route]):
            if getattr(item, "dependant", None) is not None:
                yield item.path, set(item.methods or ()), item.dependant


def guarded(app) -> list[str]:
    """Маршруты /api/admin/*, которые не проходят require_admin и вторую проверку: раздел (require_section) или
    super_admin (require_super). Иначе новый маршрут открылся бы любому admin (решение 52). Пустой список = все
    защищены."""
    def deps(dependant):
        for d in dependant.dependencies:
            yield d.call
            yield from deps(d)

    bad = []
    for path, _, dependant in api_routes(app):
        if not path.startswith("/api/admin"):
            continue
        calls = set(deps(dependant))
        narrowed = require_super in calls or any(getattr(c, "role_guard", False) for c in calls)
        if require_admin not in calls or not narrowed:
            bad.append(path)
    return bad


class KeyIn(BaseModel):
    name: StrictStr = Field("Шлюз ИИ", max_length=200)
    base_url: StrictStr = Field(max_length=400)
    model: StrictStr = Field("", max_length=300)
    key: SecretStr = Field(max_length=600)  # SecretStr: значение не попадает в repr и сообщения проверки
    is_primary: StrictBool = False


class KeyPatch(BaseModel):
    name: StrictStr | None = Field(None, max_length=200)
    base_url: StrictStr | None = Field(None, max_length=400)
    model: StrictStr | None = Field(None, max_length=300)
    key: SecretStr | None = Field(None, max_length=600)
    is_primary: StrictBool | None = None


def _names(db: Session, rows) -> dict:
    ids = {r.updated_by for r in rows if r.updated_by}
    if not ids:
        return {}
    return dict(db.execute(select(AppUser.id, AppUser.display_name).where(AppUser.id.in_(ids))).all())


def _row(db: Session, key_id: str, lock=False) -> PlatformSecret:
    try:
        rid = uuid.UUID(key_id)
    except ValueError:
        raise HTTPException(404, "not_found") from None
    query = select(PlatformSecret).where(PlatformSecret.id == rid, PlatformSecret.kind == ai_keys.KIND)
    row = db.scalar(query.with_for_update() if lock else query)
    if row is None:
        raise HTTPException(404, "not_found")
    return row


def _error(response: Response, code: str, status: int = 400) -> dict:
    """Ошибка через внедренный Response: так продленная сессия (Set-Cookie из require_admin) доходит до браузера."""
    response.status_code = status
    return {"error": code}


def _conflict(response: Response, error: IntegrityError) -> dict:
    """Дубль названия: name_taken. Два основных одновременно (гонка двух админов): conflict, повторить."""
    text = str(getattr(error, "orig", error))
    return _error(response, "name_taken" if "uq_platform_secret_kind_name" in text else "conflict", 409)


def _save(db: Session, response: Response, action) -> dict | None:
    """Выполнить изменение и зафиксировать. Ошибка ввода или конфликт: откат и ответ с кодом."""
    try:
        action()
        db.flush()
        db.commit()
    except ai_keys.InputError as e:
        db.rollback()
        return _error(response, e.code)
    except IntegrityError as e:
        db.rollback()
        return _conflict(response, e)
    return None


@router.get("/ai-keys")
def list_keys(admin: Admin = Depends(require_ai_keys), db: Session = Depends(get_db)):
    rows = ai_keys.listing(db)
    until = fresh_until(admin.session)
    names = _names(db, rows)
    return {"items": [ai_keys.view(r, names) for r in rows], "fresh_until": until.isoformat() if until else None}


@router.post("/ai-keys", status_code=201)
def create_key(body: KeyIn, response: Response, admin: Admin = Depends(require_super_fresh),
               db: Session = Depends(get_db)):
    made = []
    ai_keys.lock_kind(db)

    def action():
        made.append(ai_keys.create(db, admin.user, body.name, body.base_url, body.model,
                                   body.key.get_secret_value(), body.is_primary))

    failed = _save(db, response, action)
    if failed:
        return failed
    return ai_keys.view(made[0], _names(db, made))


@router.patch("/ai-keys/{key_id}")
def change_key(key_id: str, body: KeyPatch, response: Response, admin: Admin = Depends(require_super_fresh),
               db: Session = Depends(get_db)):
    ai_keys.lock_kind(db)
    row = _row(db, key_id, lock=True)

    def action():
        ai_keys.change(db, admin.user, row, name=body.name, base_url=body.base_url, model=body.model,
                       key=None if body.key is None else body.key.get_secret_value(), is_primary=body.is_primary)

    failed = _save(db, response, action)
    if failed:
        return failed
    return ai_keys.view(row, _names(db, [row]))


@router.delete("/ai-keys/{key_id}", status_code=204)
def delete_key(key_id: str, response: Response, admin: Admin = Depends(require_super_fresh),
               db: Session = Depends(get_db)):
    ai_keys.lock_kind(db)
    row = _row(db, key_id, lock=True)
    failed = _save(db, response, lambda: ai_keys.remove(db, admin.user, row))
    return failed


def get_fetcher():
    """Подменяется в тестах: настоящая проверка ходит в сеть."""
    return None


@router.post("/ai-keys/{key_id}/check")
def run_check(key_id: str, response: Response, admin: Admin = Depends(require_ai_keys),
              db: Session = Depends(get_db), fetcher=Depends(get_fetcher)):
    """Проверить ключ запросом GET {base_url}/models. Не чаще раза в 10 секунд на ключ."""
    row = _row(db, key_id)
    if not ai_keys.claim_check(db, row):
        response.headers["Retry-After"] = "10"
        return _error(response, "rate_limited", 429)
    db.refresh(row)
    rid, used_blob, used_url, used_model = row.id, row.key_enc, row.base_url, row.model
    db.commit()  # без открытой транзакции на время сетевого запроса
    try:
        key = ai_keys.open_key(row)
    except crypto.KeyUnavailable:
        raise
    except crypto.CryptoError:
        result = ai_keys.CheckResult("failed", "key_unreadable", [], None)
    else:
        result = ai_keys.fetch_models(used_url, key, fetcher)
        del key
    stored = ai_keys.store_check(db, rid, used_blob, used_url, used_model, result)
    if stored:
        ai_keys.audit(db, admin.user, "ai_key.check", row, status=result.status, error=result.error)
    db.commit()  # итог про замененные за время проверки настройки не пишется ни в строку, ни в журнал
    db.expire_all()
    fresh = db.get(PlatformSecret, rid)
    if fresh is None:  # ключ удалили, пока шла проверка
        return _error(response, "not_found", 404)
    return {"item": ai_keys.view(fresh, _names(db, [fresh])),
            "models": result.models[: ai_keys.MODELS_SHOWN] if stored else []}


# ---------------------------------------------------------------- переделка черновиков клиентом (publishing/rewrite.py)

class RewriteSwitch(BaseModel):
    enabled: StrictBool


@router.get("/draft-rewrite")
def rewrite_info(admin: Admin = Depends(require_super), db: Session = Depends(get_db)):
    """Платная переделка черновиков: включена ли, есть ли ключ RouterAI, расход месяца."""
    return _rewrite_summary(db)


@router.put("/draft-rewrite")
def rewrite_switch(body: RewriteSwitch, admin: Admin = Depends(require_super_fresh), db: Session = Depends(get_db)):
    rewrite.switch(db, admin.user, body.enabled, now())
    db.commit()
    return _rewrite_summary(db)


def picture_price():
    """Цена картинки по каталогу шлюза. Тесты подменяют."""
    return ai_gateway.picture_price


@router.put("/draft-rewrite/pictures")
def picture_switch(body: RewriteSwitch, admin: Admin = Depends(require_super_fresh), db: Session = Depends(get_db),
                   price=Depends(picture_price)):
    """Картинки по описанию клиента. Включить можно, только когда каталог шлюза назвал цену: ответ ее показывает."""
    at = None
    if body.enabled:
        try:
            key = ai_gateway.open_key(db)
            db.commit()
            at = price(key)
        except ai_gateway.Unavailable:
            db.rollback()
            raise HTTPException(409, "picture_price_unknown") from None
    pictures.switch(db, admin.user, at, now())
    db.commit()
    return _rewrite_summary(db)


def _rewrite_summary(db: Session) -> dict:
    return {**rewrite.summary(db, now()), "pictures": pictures.summary(db)}


# ---------------------------------------------------------------- бот уведомлений Telegram (решение 51)

class BotIn(BaseModel):
    token: SecretStr = Field(max_length=200)  # SecretStr: значение не попадает в repr и сообщения проверки


def get_notify_transport():
    """Подменяется в тестах: настоящие вызовы Telegram ходят в сеть. None: транспорт telegram_publisher."""
    return None


@router.get("/telegram-bot")
def bot_info(response: Response, admin: Admin = Depends(require_ai_keys), db: Session = Depends(get_db),
             settings: Settings = Depends(get_settings), transport=Depends(get_notify_transport)):
    """Настроен ли бот, его имя, последние 4 знака токена и состояние webhook (getWebhookInfo). Токена нет.
    Видит раздел «Ключи ИИ» (ключи компании, решение 52); менять токен может только super_admin."""
    return notify_bot.info(db, settings.api_origin, transport)


@router.put("/telegram-bot")
def bot_set(body: BotIn, response: Response, admin: Admin = Depends(require_super_fresh), db: Session = Depends(get_db),
            settings: Settings = Depends(get_settings), transport=Depends(get_notify_transport)):
    """Токен бота: формат, getMe, запись зашифрованно, setWebhook. Сбой setWebhook: токен сохранен, статус failed."""
    try:
        return notify_bot.set_token(db, admin.user, body.token.get_secret_value(), settings.api_origin, transport)
    except notify_bot.BotError as e:
        db.rollback()
        return _error(response, e.code, {"telegram_unavailable": 502, "changed_concurrently": 409}.get(e.code, 400))


@router.delete("/telegram-bot")
def bot_remove(admin: Admin = Depends(require_super_fresh), db: Session = Depends(get_db),
               transport=Depends(get_notify_transport)):
    """deleteWebhook и удаление токена: все сводки стоят (бот не настроен)."""
    notify_bot.remove(db, admin.user, transport)
    return {"configured": False}


# Сервисный ключ ВКонтакте: только читать записи открытых сообществ для отчета продаж (решение 1661).

class VkKeyIn(BaseModel):
    key: SecretStr = Field(max_length=600)


@router.get("/vk-key")
def vk_key(admin: Admin = Depends(require_ai_keys), db: Session = Depends(get_db)):
    return vk_reader.view(db)


@router.put("/vk-key")
def vk_key_set(body: VkKeyIn, response: Response, admin: Admin = Depends(require_super_fresh),
               db: Session = Depends(get_db), transport=Depends(get_notify_transport)):
    """Ключ проверяется чтением открытой стены и только потом сохраняется."""
    try:
        return vk_reader.set_key(db, admin.user, body.key.get_secret_value(), transport)
    except vk_reader.KeyRefused as e:
        db.rollback()
        return _error(response, e.code, 502 if e.code == "vk_unavailable" else 400)


# Приложение Echo AI в Meta для Threads (Issue #1133): номер и секрет, без них профиль не подключить.

class ThreadsAppIn(BaseModel):
    app_id: str = Field(max_length=64)
    secret: SecretStr = Field(max_length=300)


@router.get("/threads-app")
def threads_app_view(admin: Admin = Depends(require_ai_keys), db: Session = Depends(get_db),
                     settings: Settings = Depends(get_settings)):
    """redirect_uri: адрес возврата, который вписывают в приложение Meta. Секрета в ответе нет."""
    return {**threads_app.view(db), "redirect_uri": settings.api_origin + threads_app.CALLBACK}


@router.put("/threads-app")
def threads_app_set(body: ThreadsAppIn, response: Response, admin: Admin = Depends(require_super_fresh),
                    db: Session = Depends(get_db), settings: Settings = Depends(get_settings)):
    if threads_app.save(db, admin.user, body.app_id, body.secret.get_secret_value()) is None:
        return _error(response, "app_format", 400)
    return {**threads_app.view(db), "redirect_uri": settings.api_origin + threads_app.CALLBACK}


@router.delete("/threads-app")
def threads_app_remove(admin: Admin = Depends(require_super_fresh), db: Session = Depends(get_db),
                       settings: Settings = Depends(get_settings)):
    threads_app.remove(db, admin.user)
    return {"configured": False, "redirect_uri": settings.api_origin + threads_app.CALLBACK}


@router.delete("/vk-key")
def vk_key_remove(admin: Admin = Depends(require_super_fresh), db: Session = Depends(get_db)):
    vk_reader.remove(db, admin.user)
    return {"configured": False}


# Оповещения команды: чат привязывается кодом из этой страницы, а не ручным TELEGRAM_ALERT_CHAT_ID (решение 1228).

@router.get("/telegram-bot/team-chat")
def team_chat(response: Response, admin: Admin = Depends(require_ai_keys), db: Session = Depends(get_db)):
    """Привязан ли чат оповещений команды (тип, названия и время). Id чата есть только внутри ссылки на тему,
    ее видит один суперадмин. Еще: ждет ли непогашенный код, задан ли запасной
    TELEGRAM_ALERT_CHAT_ID. Видит раздел «Ключи ИИ»."""
    return notify_team.view(db, bool((os.getenv("TELEGRAM_ALERT_CHAT_ID") or "").strip()),
                            with_url=admin.user.platform_role == "super_admin")


@router.post("/telegram-bot/team-chat/code")
def team_chat_code(response: Response, admin: Admin = Depends(require_super_fresh), db: Session = Depends(get_db)):
    """Одноразовый код на 30 минут и две ссылки: в личный чат с ботом и в группу. Бот должен быть настроен."""
    username = notify_bot.bot_username(db)
    if username is None:
        return _error(response, "not_configured", 409)
    issued = notify_team.issue(db, admin.user)
    bare = username.lstrip("@")
    return {"link": "https://t.me/%s?start=%s" % (bare, issued.code),
            "group_link": "https://t.me/%s?startgroup=%s" % (bare, issued.code),
            "expires_at": issued.expires_at.isoformat()}


@router.post("/telegram-bot/team-chat/test")
def team_chat_test(response: Response, admin: Admin = Depends(require_super_fresh), db: Session = Depends(get_db),
                   transport=Depends(get_notify_transport)):
    """Пробное сообщение в привязанный чат: тот же путь, что у настоящих оповещений (alerts.send)."""
    from echo_api import alerts

    row = notify_bot.get_row(db)
    if row is None:
        return _error(response, "not_configured", 409)
    if notify_team.chat_id(db) is None:
        return _error(response, "not_linked", 409)
    api = notify_bot.api_for(row, transport)
    lost: list[bool] = []
    said: list = []
    sent = alerts.send(alerts.check_message(), api_provider=lambda: api, on_topic_lost=lambda: lost.append(True),
                       on_sent=said.append)
    if said:  # заодно узнаем, как группа и тема называются сейчас
        notify_team.remember_names(db, said[0])
        db.commit()
    return {"sent": sent, "topic_lost": bool(lost)}


class TopicIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    link: str = Field(max_length=300)


@router.put("/telegram-bot/team-chat/topic")
def team_chat_topic(body: TopicIn, response: Response, admin: Admin = Depends(require_super_fresh),
                    db: Session = Depends(get_db), transport=Depends(get_notify_transport)):
    """Тема подключенной группы по ссылке из Telegram; пустая строка: общий чат группы."""
    try:
        notify_team.choose_topic(db, admin.user, body.link, transport)
    except notify_team.TopicError as e:
        db.rollback()
        return _error(response, e.code, 409)
    return team_chat(response, admin, db)


@router.delete("/telegram-bot/team-chat")
def team_chat_unlink(admin: Admin = Depends(require_super_fresh), db: Session = Depends(get_db),
                     transport=Depends(get_notify_transport)):
    """Отвязать чат и погасить код. Оповещения вернутся к TELEGRAM_ALERT_CHAT_ID, а без него останутся в журнале.
    Прежний чат получает сообщение об отключении: тихо отключить оповещения (решение 112) нельзя."""
    from echo_api import alerts

    row = notify_bot.get_row(db)
    _, old = notify_team.unlink_returning(db, admin.user)
    db.commit()
    if old is not None and row is not None:
        try:
            alerts.send_to(old.chat, notify_team.UNLINKED_TEXT,
                           api_provider=lambda: notify_bot.api_for(row, transport), thread=old.thread)
        except Exception:  # noqa: BLE001 - отвязка уже выполнена, сообщение о ней вторично
            pass
    return {"linked": False}

