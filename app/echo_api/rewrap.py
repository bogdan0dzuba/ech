"""Разовая перешифровка токенов после смены ключа: `python -m echo_api.rewrap` (с теми же переменными, что у службы)."""
from echo_api import connections
from echo_api.database import session_factory


def main() -> int:
    with session_factory()() as db:
        done, unreadable = connections.rewrap_all(db)
    print(f"перешифровано полей: {done}, нечитаемых: {unreadable}")  # значения токенов не печатаются
    return 1 if unreadable else 0


if __name__ == "__main__":
    raise SystemExit(main())
