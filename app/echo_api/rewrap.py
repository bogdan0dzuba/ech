"""Разовая перешифровка токенов после смены ключа: `python -m echo_api.rewrap` (с теми же переменными, что у службы)."""
from echo_api import ai_keys, connections
from echo_api.database import session_factory


def main() -> int:
    with session_factory()() as db:
        done, unreadable = connections.rewrap_all(db)
        keys_done, keys_unreadable = ai_keys.rewrap_all(db)  # ключи шлюза ИИ из админки (решение 48)
    done, unreadable = done + keys_done, unreadable + keys_unreadable
    print(f"перешифровано полей: {done}, нечитаемых: {unreadable}")  # значения токенов не печатаются
    return 1 if unreadable else 0


if __name__ == "__main__":
    raise SystemExit(main())
