"""Запуск: `python -m echo_api.notify run` (таймер echo-notify.timer)."""
import sys

from echo_api.notify import sender


def main(argv=None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if argv == ["run"]:
        return sender.main()
    print("python -m echo_api.notify run", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
