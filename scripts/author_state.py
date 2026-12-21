"""Закрытый журнал исполнителя статей: ветка `author-state` репозитория ech-content (Issue #625).

Машина Actions исчезает после запуска, поэтому журнал расходов и ответы моделей живут в отдельной ветке Git:
    ledger.sqlite                         резервы и расходы (author_ledger.Ledger)
    works/<клиент>/<тема>-<id>.json       одна статья или один набор тем: шаги, ответы моделей, итог

Запись о намерении уходит на GitHub до платного запроса, ответ сразу после него. Каждая запись это обычный push без
принудительной перезаписи: если ветку успел продвинуть другой запуск, push отклоняется и платный запрос не отправляется.
Метка запуска делает коммиты двух запусков разными даже в одну секунду, поэтому «уже есть» от GitHub это только свой
коммит. Так ветка служит и замком на все проекты. Ветка в main не вливается, доставка статей ее не видит.

Потерянный журнал сам не создается: пустой обнулил бы расход месяца. Создание только явное (`init`).
"""
from __future__ import annotations

import datetime as dt
import json
import re
import subprocess
import time
import uuid
from pathlib import Path

from author_ledger import Ledger

BRANCH = "author-state"
PAUSE = 3  # секунд между попытками записи журнала
SCHEMA = 1
PHASES = ("open", "delivered", "stopped", "stale")
OID = re.compile(r"[0-9a-f]{40}")
AUTHOR = ("github-actions[bot]", "41898282+github-actions[bot]@users.noreply.github.com")


class StateError(RuntimeError):
    """Журнал не прочитан или запись не подтверждена. Платный запрос после этого не отправлять."""


def git(repo: Path, *args: str, check: bool = True) -> str:
    """Вывод git. Текст ошибки git наружу не идет: в нем бывает адрес с учетными данными."""
    try:
        p = subprocess.run(["git", "-C", str(repo), "-c", f"user.name={AUTHOR[0]}", "-c", f"user.email={AUTHOR[1]}",
                            "-c", "core.hooksPath=/dev/null", *args],
                           capture_output=True, text=True, timeout=120, check=False)
    except (OSError, subprocess.SubprocessError):
        raise StateError(f"git {args[0]} не выполнен") from None
    if p.returncode and check:
        raise StateError(f"git {args[0]}: код {p.returncode}")
    return p.stdout.strip() if not p.returncode else ""


def remote_tip(repo: Path, branch: str) -> str | None:
    out = git(repo, "ls-remote", "--refs", "origin", f"refs/heads/{branch}")
    if not out:
        return None
    oid = out.split("\t")[0]
    if "\n" in out or not OID.fullmatch(oid):
        raise StateError("неоднозначный ответ git ls-remote")
    return oid


def push(repo: Path, branch: str) -> bool:
    """Отправить HEAD в ветку без перезаписи. True: на GitHub лежит именно наш коммит (в том числе если ответ push
    потерялся). False: ветку продвинул кто-то другой, наша запись не принята."""
    head = git(repo, "rev-parse", "HEAD")
    try:
        git(repo, "push", "--porcelain", "origin", f"HEAD:refs/heads/{branch}")
    except StateError:
        return remote_tip(repo, branch) == head
    return True


def stamp(now: dt.datetime) -> str:
    return now.astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class State:
    def __init__(self, repo: Path, path: Path, *, create: bool = False):
        """repo: клон ech-content с правом записи. path: каталог, куда положить рабочую копию журнала."""
        self.path = Path(path)
        self.run = uuid.uuid4().hex
        tip = remote_tip(repo, BRANCH)
        if create:
            if tip:
                raise StateError("журнал уже создан")
            git(repo, "worktree", "add", "--detach", str(self.path), "HEAD")
            git(self.path, "checkout", "--orphan", BRANCH + "-init")
            git(self.path, "rm", "-rfq", "--cached", ".")
            git(self.path, "clean", "-fdxq")
            self.ledger = Ledger(self.path / "ledger.sqlite", create=True)
            self.save("Журнал создан")
            return
        if not tip:
            raise StateError("журнала нет: сначала выполнить init")
        git(repo, "fetch", "--no-tags", "origin", f"+refs/heads/{BRANCH}:refs/remotes/origin/{BRANCH}")
        git(repo, "worktree", "add", "--detach", str(self.path), tip)
        self.ledger = Ledger(self.path / "ledger.sqlite")

    def save(self, message: str) -> None:
        """Записать все изменения и подтвердить их на GitHub. Не подтверждено: StateError."""
        git(self.path, "add", "-A")
        if not git(self.path, "status", "--porcelain"):
            return
        git(self.path, "commit", "-q", "-m", f"{message}\n\nEcho-Run: {self.run}")
        parent = git(self.path, "rev-parse", "-q", "--verify", "HEAD^", check=False) or None
        for attempt in range(3):
            if attempt:
                time.sleep(PAUSE)
            try:
                if push(self.path, BRANCH):
                    return
                tip = remote_tip(self.path, BRANCH)
            except StateError:
                continue  # сеть: спросить GitHub еще раз
            if tip != parent:
                raise StateError("журнал изменил другой запуск")
        raise StateError("запись журнала не подтверждена")

    def discard(self) -> None:
        """Убрать недописанное после сбоя: дальше журнал ровно такой, какой подтвержден на GitHub."""
        git(self.path, "reset", "-q", "--hard", "HEAD")
        git(self.path, "clean", "-fdq")

    def _file(self, work: dict) -> Path:
        return self.path / "works" / work["client"] / f"{work['topic']}-{work['id'][:12]}.json"

    def put(self, work: dict, now: dt.datetime) -> None:
        work["updated_at"] = stamp(now)
        p = self._file(work)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes((json.dumps(work, ensure_ascii=False, indent=1, sort_keys=True) + "\n").encode())

    def works(self, client: str | None = None) -> list[dict]:
        """Все работы. Поврежденный файл останавливает запуск: без него не видно, что уже оплачено."""
        out = []
        for p in sorted((self.path / "works").glob("*/*.json")):
            try:
                w = json.loads(p.read_text(encoding="utf-8"))
                ok = w["schema"] == SCHEMA and w["phase"] in PHASES and self._file(w) == p and isinstance(w["steps"], list)
            except (ValueError, KeyError, TypeError):
                ok = False
            if not ok:
                raise StateError("файл журнала поврежден")
            if client is None or w["client"] == client:
                out.append(w)
        return out
