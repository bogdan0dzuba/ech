"""Командная строка публикатора Тильды. Ничего не публикует без явной команды publish; остальные команды безопасны.

  python -m echo_api.publishers.cli check-config          (проверка окружения учетки; браузер не запускается, значения не печатаются)
  python -m echo_api.publishers.cli gen-key --out ФАЙЛ    (новый TILDA_SESSION_KEY в файл 0600; на экран ключ не печатается)
  python -m echo_api.publishers.cli login                 (в окне браузера, вход делает человек; на сервере по решению 69, вариант А)
  python -m echo_api.publishers.cli session-info          (сколько куки в файле сессии и когда истекают; без имен и значений)
  python -m echo_api.publishers.cli build-csv статья.json out.csv
  python -m echo_api.publishers.cli publish статья.json   (ТОЛЬКО тестовый проект: обходит лимит 2 в сутки и согласование)
  python -m echo_api.publishers.cli reconcile статья.json

Окружение (не из репозитория): TILDA_ACCOUNT_NAME, TILDA_STORAGE_STATE, TILDA_ACCOUNT_LOCK, TILDA_HALT_FLAG, TILDA_SESSION_KEY
(подробно в tilda_config.py и docs/TILDA-PUBLISHER.md), для login TILDA_LOGIN_URL, TILDA_FEED_URL и TILDA_PROJECT_ID (перед записью сессии открывается список потока), для publish и reconcile TILDA_FEED_URL и
TILDA_PROJECT_ID, для publish еще TILDA_TEST_PROJECT_ID (равен TILDA_PROJECT_ID). TOKEN_ENC_KEY этой командой не используется.
статья.json: key, slug, title, html, published_on, description, content_sha256 (в CLI при отсутствии берется sha256(html):
это допустимо только потому, что CLI publish обходит согласование и работает лишь на тестовом проекте).
"""
import argparse
import hashlib
import json
import os
import sys
import time
from pathlib import Path

from .base import Article, Status
from .tilda import HaltFlag, TildaPublisher
from .tilda_config import TildaAccount, TildaConfigError, check_project, load_account
from .tilda_csv import build_csv
from .tilda_session import LOGIN_LOCK_WAIT_S, AccountBusy, SessionFileError, read_state


def _article(path: str) -> Article:
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    data.setdefault("content_sha256", hashlib.sha256(str(data.get("html", "")).encode("utf-8")).hexdigest())
    return Article(**data)


def _env(name: str) -> str:
    v = os.environ.get(name)
    if not v:
        sys.exit(f"не задана переменная {name}")
    return v


def _account() -> TildaAccount:
    try:
        return load_account()
    except TildaConfigError as e:
        sys.exit("настройка учетки Тильды неверна: %s" % e)


def _publisher(publishing: bool = False) -> TildaPublisher:
    from .tilda_browser import PlaywrightTildaDriver

    acc = _account()
    feed, project = _env("TILDA_FEED_URL"), _env("TILDA_PROJECT_ID")
    try:
        check_project(project, feed)
    except TildaConfigError as e:
        sys.exit(str(e))
    if publishing and os.environ.get("TILDA_TEST_PROJECT_ID") != project:
        sys.exit("publish только для тестового проекта: TILDA_TEST_PROJECT_ID должен совпадать с TILDA_PROJECT_ID")
    return TildaPublisher(lambda: PlaywrightTildaDriver(feed, project, acc.session_path, executable_path=acc.chromium),
                          HaltFlag(acc.halt_path), notify=lambda msg: print("ОПОВЕЩЕНИЕ:", msg, file=sys.stderr), lock=acc.lock)


def _gen_key(out: str) -> int:
    from echo_api import crypto

    path = Path(out)
    if not path.is_absolute():
        sys.exit("--out: нужен абсолютный путь")
    old = os.umask(0o077)
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)  # существующий файл не затираем
    except FileExistsError:
        sys.exit("файл уже есть: не перезаписываю (удалите его сами, если он не нужен)")
    finally:
        os.umask(old)
    with os.fdopen(fd, "w", encoding="ascii") as f:
        f.write("TILDA_SESSION_KEY=%s\n" % crypto.generate_key())
    print("ключ записан в файл (права 0600), на экран не выводился")
    return 0


def _session_info() -> int:
    acc = _account()
    try:
        state = read_state(acc.session_path)
    except SessionFileError as e:
        print("сессия не читается: %s" % e, file=sys.stderr)
        return 1
    cookies = state.get("cookies") or []
    expiries = sorted(c["expires"] for c in cookies if isinstance(c.get("expires"), (int, float)) and c["expires"] > 0)
    fmt = lambda t: time.strftime("%Y-%m-%d", time.gmtime(t))  # noqa: E731
    print("учетка: %s; куки: %d; истекают: %s" % (acc.name, len(cookies),
          "%s .. %s (UTC)" % (fmt(expiries[0]), fmt(expiries[-1])) if expiries else "нет данных (сессионные куки)"))
    print("файл сессии изменен:", time.strftime("%Y-%m-%d %H:%M", time.gmtime(acc.session_path.stat().st_mtime)), "UTC")
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="echo_api.publishers.cli")
    sub = ap.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("build-csv")
    b.add_argument("article")
    b.add_argument("out")
    sub.add_parser("login")
    sub.add_parser("check-config")
    sub.add_parser("session-info")
    sub.add_parser("gen-key").add_argument("--out", required=True)
    for name in ("publish", "reconcile"):
        sub.add_parser(name).add_argument("article")
    a = ap.parse_args(argv)
    if a.cmd == "build-csv":
        Path(a.out).write_bytes(build_csv([_article(a.article)]))
        print("CSV записан:", a.out)
    elif a.cmd == "check-config":
        acc = _account()
        print("настройка учетки «%s» верна (имя, абсолютные пути, отдельный ключ сессии)" % acc.name)
    elif a.cmd == "gen-key":
        return _gen_key(a.out)
    elif a.cmd == "session-info":
        return _session_info()
    elif a.cmd == "login":
        from .tilda_browser import LoginError, interactive_login

        acc = _account()
        feed, project = _env("TILDA_FEED_URL"), _env("TILDA_PROJECT_ID")
        try:
            check_project(project, feed)
        except TildaConfigError as e:
            sys.exit(str(e))
        try:
            interactive_login(_env("TILDA_LOGIN_URL"), acc.session_path,
                              lambda: acc.lock(wait_s=LOGIN_LOCK_WAIT_S, purpose="login"), acc.chromium,
                              feed_url=feed, project_id=project)
        except AccountBusy:
            print("учетка занята другим вызовом (публикация или другой вход): повторите через минуту", file=sys.stderr)
            return 1
        except (LoginError, SessionFileError) as e:
            print("вход не выполнен:", e, file=sys.stderr)
            return 1
        print("сессия записана зашифрованной (TILDA_SESSION_KEY)")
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
