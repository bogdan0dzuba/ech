"""Как бот представляется в Telegram: описание до Start, приветствие с инструкцией и меню команд (решение 1312).

Приветствие отвечает webhook (/start без кода и /help). Описание и команды хранит сам Telegram: `sync` отправляет их
прогоном echo-notify, когда сменился бот или текст, поэтому после замены токена вручную ничего вводить не нужно.
"""
import hashlib
import json

from sqlalchemy.dialects.postgresql import insert

from echo_api.config import get_settings
from echo_api.models import PlatformSetting, now
from echo_api.notify import bot as bot_mod
from echo_api.telegram_publisher import OK

SETTING = "telegram_profile"
SHORT = "Публикует анонсы статей в вашем канале и присылает сводки. Echo AI"  # до 120 знаков
DESCRIPTION = ("Бот Echo AI публикует анонсы новых статей в вашем Telegram-канале и присылает сводки по вашему "
               "сайту.\n\nНажмите «Старт»: бот пришлет короткую инструкцию.")  # до 512 знаков
COMMANDS = [{"command": "help", "description": "Инструкция"},
            {"command": "status", "description": "Что подключено к этому чату"},
            {"command": "stop", "description": "Остановить сводки"}]
WELCOME = ("Здравствуйте! Это бот Echo AI. Он публикует анонсы новых статей в вашем Telegram-канале и присылает сводки "
           "по вашему сайту.\n\n"
           "Анонсы в канал\n"
           "1. В кабинете откройте «Подключения», «Telegram-канал», нажмите «Подключить Telegram».\n"
           "2. Добавьте этого бота в администраторы канала с правом «Публикация сообщений».\n"
           "3. Опубликуйте в канале код из кабинета и подтвердите канал. Дальше анонсы выходят сами.\n\n"
           "Сводки в личный чат или группу\n"
           "В кабинете откройте «Уведомления», выберите, куда писать, и нажмите «Получить код».\n\n"
           "Команды: /status покажет, что подключено, /stop остановит сводки.\n\n"
           "Кабинет: %s")


def welcome() -> str:
    return WELCOME % get_settings().app_origin


def sync(sessions, transport=None) -> str:
    """none (бота нет), same (уже отправлено), ok или failed (повторит следующий прогон). Токен наружу не уходит."""
    calls = (("setMyDescription", {"description": DESCRIPTION}),
             ("setMyShortDescription", {"short_description": SHORT}),
             ("setMyCommands", {"commands": COMMANDS}))
    with sessions() as db:
        row = bot_mod.get_row(db)
        if row is None:
            return "none"
        mark = hashlib.sha256(json.dumps([row.model, calls], ensure_ascii=False).encode()).hexdigest()
        saved = db.get(PlatformSetting, SETTING)
        if saved is not None and saved.value == mark:
            return "same"
        api = bot_mod.api_for(row, transport)
    if any(api.call(method, payload).kind != OK for method, payload in calls):
        return "failed"
    with sessions() as db, db.begin():
        stmt = insert(PlatformSetting).values(key=SETTING, value=mark, updated_by=None, updated_at=now())
        db.execute(stmt.on_conflict_do_update(index_elements=["key"], set_={
            "value": stmt.excluded.value, "updated_at": stmt.excluded.updated_at}))
    return "ok"
