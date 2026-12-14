"""Разовая перешифровка токенов после смены ключа: `python -m echo_api.rewrap` (с теми же переменными, что у службы)."""
from echo_api import ai_keys, audit_service, connections, mfa
from echo_api.database import session_factory
from echo_api.notify import bot as notify_bot


def main() -> int:
    with session_factory()() as db:
        done, unreadable = connections.rewrap_all(db)
        keys_done, keys_unreadable = ai_keys.rewrap_all(db)  # ключи шлюза ИИ из админки (решение 48)
        bot_done, bot_unreadable = notify_bot.rewrap_all(db)  # токен бота уведомлений Telegram (решение 51)
        lead_done, lead_unreadable = audit_service.rewrap_all(db)  # контакты заявок бесплатного аудита (решение 59)
        totp_done, totp_unreadable = mfa.rewrap_all(db)  # секреты TOTP админов (Issue #64)
    done = done + keys_done + bot_done + lead_done + totp_done
    unreadable = unreadable + keys_unreadable + bot_unreadable + lead_unreadable + totp_unreadable
    print(f"перешифровано полей: {done}, нечитаемых: {unreadable}")  # значения токенов не печатаются
    return 1 if unreadable else 0


if __name__ == "__main__":
    raise SystemExit(main())
