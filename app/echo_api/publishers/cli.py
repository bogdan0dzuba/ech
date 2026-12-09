"""Командная строка прототипа. Ничего не публикует без явной команды publish; build-csv и dry-run безопасны.

  python -m echo_api.publishers.cli build-csv статья.json out.csv
  python -m echo_api.publishers.cli login          (на машине с окном браузера, вход делает человек)
  python -m echo_api.publishers.cli publish статья.json      (только тестовый проект Тильды)
  python -m echo_api.publishers.cli reconcile статья.json

Настройки из окружения (не из репозитория): TILDA_FEED_URL, TILDA_LOGIN_URL, TILDA_STORAGE_STATE, TILDA_HALT_FLAG, TILDA_CHROMIUM.
статья.json: key, slug, title, html, published_on, description.
"""
import argparse
import json
import os
import sys
from pathlib import Path

from .base import Article, Status
from .tilda import DriverError, HaltFlag, TildaPublisher
from .tilda_csv import build_csv


def _article(path: str) -> Article:
    return Article(**json.loads(Path(path).read_text(encoding="utf-8")))


def _env(name: str) -> str:
    v = os.environ.get(name)
    if not v:
        sys.exit(f"не задана переменная {name}")
    return v


def _publisher() -> TildaPublisher:
    from .tilda_browser import PlaywrightTildaDriver

    feed, state = _env("TILDA_FEED_URL"), Path(_env("TILDA_STORAGE_STATE"))
    chromium = os.environ.get("TILDA_CHROMIUM")
    halt = HaltFlag(Path(os.environ.get("TILDA_HALT_FLAG", "tilda-halt.flag")))
    return TildaPublisher(lambda: PlaywrightTildaDriver(feed, state, executable_path=chromium), halt,
                          notify=lambda msg: print("ОПОВЕЩЕНИЕ:", msg, file=sys.stderr))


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

        interactive_login(_env("TILDA_LOGIN_URL"), Path(_env("TILDA_STORAGE_STATE")), os.environ.get("TILDA_CHROMIUM"))
    elif a.cmd == "publish":
        result = _publisher().publish(_article(a.article))
        print(result)
        return 0 if result.status is Status.PUBLISHED else 1  # cron и CI не должны видеть зеленый при unknown и failed
    else:
        try:
            print(_publisher().reconcile(_article(a.article)))
        except DriverError as e:
            print("сверка не выполнена:", type(e).__name__, file=sys.stderr)
            return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
