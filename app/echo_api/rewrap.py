"""Разовая перешифровка токенов после смены ключа: `python -m echo_api.rewrap` (с теми же переменными, что у службы)."""
from echo_api import (
    ai_keys,
    audit_service,
    bank_income,
    connections,
    mfa,
    passwords,
    repo_access,
    sales,
    threads_access,
    threads_app,
    vk_access,
    vk_reader,
    wp_credentials,
)
from echo_api.database import session_factory
from echo_api.notify import bot as notify_bot


def main() -> int:
    with session_factory()() as db:
        done, unreadable = connections.rewrap_all(db)
        keys_done, keys_unreadable = ai_keys.rewrap_all(db)  # ключи шлюза ИИ из админки (решение 48)
        bot_done, bot_unreadable = notify_bot.rewrap_all(db)  # токен бота уведомлений Telegram (решение 51)
        lead_done, lead_unreadable = audit_service.rewrap_all(db)  # контакты заявок бесплатного аудита (решение 59)
        sale_done, sale_unreadable = sales.rewrap_all(db)  # заметки и шаги по заявкам (Issue #1671)
        totp_done, totp_unreadable = mfa.rewrap_all(db)  # секреты TOTP админов (Issue #64)
        wp_done, wp_unreadable = wp_credentials.rewrap_all(db)  # пароли приложений WordPress (решение 76)
        repo_done, repo_unreadable = repo_access.rewrap_all(db)  # токены репозиториев сайтов (решение 131)
        vk_done, vk_unreadable = vk_access.rewrap_all(db)  # ключи сообществ ВКонтакте (Issue #1131)
        th_done, th_unreadable = threads_access.rewrap_all(db)  # токены профилей Threads (Issue #1133)
        app_done, app_unreadable = threads_app.rewrap_all(db)  # секрет приложения Meta
        pw_done, pw_unreadable = passwords.rewrap_all(db)  # строки хеша паролей входа (Issue #889)
        bank_done, bank_unreadable = bank_income.rewrap_all(db)  # токен банка (Issue #1595)
        reader_done, reader_unreadable = vk_reader.rewrap_all(db)  # сервисный ключ ВКонтакте (решение 1661)
    done = (reader_done + done + keys_done + bot_done + lead_done + sale_done + totp_done + wp_done + repo_done
            + vk_done + th_done + app_done + pw_done + bank_done)
    unreadable = (unreadable + keys_unreadable + bot_unreadable + lead_unreadable + sale_unreadable + totp_unreadable
                  + wp_unreadable
                  + reader_unreadable + repo_unreadable + vk_unreadable + pw_unreadable + bank_unreadable
                  + th_unreadable + app_unreadable)
    print(f"перешифровано полей: {done}, нечитаемых: {unreadable}")  # значения токенов не печатаются
    return 1 if unreadable else 0


if __name__ == "__main__":
    raise SystemExit(main())
