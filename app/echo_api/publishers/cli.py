"""Командная строка прототипа. Ничего не публикует без явной команды publish; build-csv и dry-run безопасны.

  python -m echo_api.publishers.cli build-csv статья.json out.csv
  python -m echo_api.publishers.cli login          (на машине с окном браузера, вход делает человек)
  python -m echo_api.publishers.cli publish статья.json      (ТОЛЬКО тестовый проект: обходит лимит 2 в сутки и согласование)
  python -m echo_api.publishers.cli reconcile статья.json

Настройки из окружения (не из репозитория): TILDA_FEED_URL, TILDA_PROJECT_ID, TILDA_TEST_PROJECT_ID (для publish), TILDA_LOGIN_URL, TILDA_STORAGE_STATE (зашифрованный файл; нужен TOKEN_ENC_KEY), TILDA_ACCOUNT_LOCK (общая блокировка учетки, по умолчанию tilda-account.lock в каталоге сессий), TILDA_HALT_FLAG, TILDA_CHROMIUM.
статья.json: key, slug, title, html, published_on, description.
"""
import argparse
import json
import os
import sys
from pathlib import Path

from .base import Article, Status
from .tilda import HaltFlag, TildaPublisher
from .tilda_csv import build_csv
from .tilda_session import AccountLock, account_lock_path


def _article(path: str) -> Article:
    return Article(**json.loads(Path(path).read_text(encoding="utf-8")))


def _env(name: str) -> str:
    v = os.environ.get(name)
    if not v:
        sys.exit(f"не задана переменная {name}")
    return v


def _lock(state: Path):
    return lambda: AccountLock(account_lock_path(state))


def _publisher(publishing: bool = False) -> TildaPublisher:
    from .tilda_browser import PlaywrightTildaDriver

    feed, state, project = _env("TILDA_FEED_URL"), Path(_env("TILDA_STORAGE_STATE")), _env("TILDA_PROJECT_ID")
    if publishing and os.environ.get("TILDA_TEST_PROJECT_ID") != project:
        sys.exit("publish только для тестового проекта: TILDA_TEST_PROJECT_ID должен совпадать с TILDA_PROJECT_ID")
    chromium = os.environ.get("TILDA_CHROMIUM")
    halt_path = Path(_env("TILDA_HALT_FLAG"))  # обязательный абсолютный путь: из другой папки флаг иначе не виден
    if not halt_path.is_absolute():
        sys.exit("TILDA_HALT_FLAG должен быть абсолютным путем")
    halt = HaltFlag(halt_path)
    return TildaPublisher(lambda: PlaywrightTildaDriver(feed, project, state, executable_path=chromium), halt,
                          notify=lambda msg: print("ОПОВЕЩЕНИЕ:", msg, file=sys.stderr), lock=_lock(state))


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="echo_api.publishers.cli")
    sub = ap.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("build-csv")
    b.add_argument("article")
    b.add_argument("out")
    sub.add_parser("login")
    for name in ("publish", "reconcile"):
        sub.add_parser(name).add_argument("article")
    a = ap.parse_args(argv)
    if a.cmd == "build-csv":
        Path(a.out).write_bytes(build_csv([_article(a.article)]))
        print("CSV записан:", a.out)
    elif a.cmd == "login":
        from .tilda_browser import interactive_login

        state = Path(_env("TILDA_STORAGE_STATE"))
        interactive_login(_env("TILDA_LOGIN_URL"), state, _env("TILDA_PROJECT_ID"), _lock(state), os.environ.get("TILDA_CHROMIUM"))
    elif a.cmd == "publish":
        result = _publisher(publishing=True).publish(_article(a.article))
        print(result)
        return 0 if result.status is Status.PUBLISHED else 1  # cron и CI не должны видеть зеленый при unknown и failed
    else:
        try:
            print(_publisher().reconcile(_article(a.article)))
        except Exception as e:  # без трейса: в нем адрес проекта
            print("сверка не выполнена:", type(e).__name__, file=sys.stderr)
            return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
