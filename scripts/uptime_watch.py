#!/usr/bin/env python3
"""Доступность сервера снаружи: сайт, кабинет и сервер приложения глазами GitHub (Issue 628, docs/decisions/__PR__.md).

Вызывает .github/workflows/uptime-watch.yml. Выключенный сервер сторож echo-watch на нем самом не заметит.
Адрес, не ответивший верно, спрашивается еще дважды с паузами: разовый сбой и смена версии тревоги не поднимают.
Не ответил все три раза: задача GitHub. Повторно в нее пишется, когда меняется список молчащих адресов или
прошло REMIND; когда все снова отвечает, задача получает комментарий и закрывается. Красный запуск (код 1) только
вместе с записью в задачу, при ее сбое и при ручном запуске: GitHub шлет письмо о каждом красном, а проверку будят
события по многу раз в час.
Нужны gh, GH_TOKEN с issues: write и GITHUB_REPOSITORY; секретов сервера нет.
"""
from __future__ import annotations

import http.client
import json
import os
import re
import subprocess
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone

# имя, адрес, что должно быть в ответе 200 (чужая заглушка с кодом 200 не проходит)
TARGETS = (
    ("сайт", "https://echo-ai.tech/", "Echo AI"),
    ("кабинет", "https://app.echo-ai.tech/", "<title>Echo AI</title>"),
    ("сервер приложения", "https://api.echo-ai.tech/health", '"status":"ok"'),
)
WAITS = (60, 120)    # паузы перед повторными проверками, секунды
TIMEOUT = 45         # api без службы отвечает 502 через 30 секунд (ops/Caddyfile)
REMIND = timedelta(hours=6)
TITLE = "Сервер не отвечает снаружи (автопроверка)"
BOT = "github-actions%5Bbot%5D"  # чужую задачу с тем же заголовком в публичном репозитории не берем
MARK = re.compile(r"<!-- uptime-watch: (?P<names>[^|>]*)\|(?P<at>[^ >]+) -->")


def probe(url: str, expect: str) -> str | None:
    """Причина, по которой адрес считается молчащим, или None."""
    request = urllib.request.Request(url, headers={"User-Agent": "echo-uptime-watch", "Cache-Control": "no-cache"})
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT) as answer:
            code, body = answer.status, answer.read(1_000_000).decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        return f"код {e.code}"
    except (OSError, http.client.HTTPException) as e:
        return f"нет ответа: {getattr(e, 'reason', e)}"[:200]
    if code != 200:
        return f"код {code}"
    return None if expect in body else "код 200, но в ответе нет ожидаемого текста"


def check(targets, ask=probe, sleep=time.sleep) -> dict[str, tuple[str, str]]:
    """Молчащие после всех повторов: имя -> (адрес, причина последней проверки)."""
    down = {}
    for attempt, wait in enumerate((0, *WAITS)):
        if attempt and not down:
            break
        sleep(wait)
        for name, url, expect in targets:
            if attempt and name not in down:
                continue
            why = ask(url, expect)
            print(f"проверка {attempt + 1}: {name} {url}: {why or 'отвечает'}")
            if why:
                down[name] = (url, why)
            else:
                down.pop(name, None)
    return down


def gh(method: str, path: str, fields: dict | None = None):
    args = [os.environ.get("GH_BIN", "gh"), "api", "-X", method, f"repos/{os.environ['GITHUB_REPOSITORY']}/{path}"]
    done = subprocess.run(args + (["--input", "-"] if fields else []), input=json.dumps(fields) if fields else None,
                          capture_output=True, text=True, timeout=60)
    if done.returncode:
        raise RuntimeError((done.stderr or done.stdout).strip()[:300])
    return json.loads(done.stdout) if done.stdout.strip() else None


def open_issue() -> dict | None:
    found = gh("GET", f"issues?state=open&creator={BOT}&per_page=100")
    return next((i for i in found if i["title"] == TITLE and "pull_request" not in i), None)


def report(down: dict[str, tuple[str, str]], now: datetime, run_url: str) -> bool:
    """Записывает итог в задачу; правда, если о молчащих адресах сейчас что-то записано."""
    issue = open_issue()
    stamp = now.strftime("%Y-%m-%dT%H:%M:%SZ")
    if not down:
        if issue:
            gh("POST", f"issues/{issue['number']}/comments",
               {"body": f"Все адреса снова отвечают ({stamp}, запуск {run_url}). Задача закрыта сама."})
            gh("PATCH", f"issues/{issue['number']}", {"state": "closed", "state_reason": "completed"})
        return False
    names = ",".join(sorted(down))
    lines = "\n".join(f"- {name} ({url}): {why}" for name, (url, why) in down.items())
    text = f"Не отвечает снаружи ({stamp}):\n\n{lines}\n\nЗапуск: {run_url}"
    mark = f"<!-- uptime-watch: {names}|{stamp} -->"
    body = (f"{text}\n\nПроверка из GitHub (scripts/uptime_watch.py), три попытки подряд. Что смотреть: Actions, "
            "«Проверка сервера» и последний «Выкат»; сам сервер включается в панели хостинга. Задача закроется сама, "
            f"когда все ответит. Refs #628.\n\n{mark}")
    if not issue:
        gh("POST", "issues", {"title": TITLE, "body": body})
        return True
    seen = MARK.search(issue.get("body") or "")
    if seen and seen["names"] == names and now - datetime.fromisoformat(seen["at"].replace("Z", "+00:00")) < REMIND:
        return False
    gh("POST", f"issues/{issue['number']}/comments", {"body": text})
    # отметка о последнем сообщении в описании: правка описания писем не шлет
    gh("PATCH", f"issues/{issue['number']}", {"body": body})
    return True


def main(targets=TARGETS, sleep=time.sleep) -> int:
    down = check(targets, sleep=sleep)
    run_url = "{}/{}/actions/runs/{}".format(os.environ.get("GITHUB_SERVER_URL", "https://github.com"),
                                            os.environ["GITHUB_REPOSITORY"], os.environ.get("GITHUB_RUN_ID", "0"))
    red = bool(down) and os.environ.get("GITHUB_EVENT_NAME") == "workflow_dispatch"
    try:
        red = report(down, datetime.now(timezone.utc), run_url) or red
    except (RuntimeError, OSError, subprocess.TimeoutExpired, ValueError, KeyError, TypeError, AttributeError) as e:
        # при живом сервере сбой API GitHub не повод для красного запуска: следующий повторит
        print(f"::{'error' if down else 'warning'}::задача GitHub: {type(e).__name__}: {e}")
        red = bool(down)
    for name, (url, why) in down.items():
        print(f"::{'error' if red else 'warning'}::{name} не отвечает снаружи ({url}): {why}")
    return 1 if red else 0


if __name__ == "__main__":
    sys.exit(main())
