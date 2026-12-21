"""Долговечный захват работы автора через отдельную ветку Git.

Без сети модели и без запуска расписания. Вызывающий хранит результаты отдельно.
При любой неопределенности захвата или платного вызова автоматический повтор запрещен.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import uuid
from dataclasses import dataclass
from pathlib import Path

SLUG = re.compile(r"[a-z0-9][a-z0-9-]{0,62}")
SHA = re.compile(r"[0-9a-f]{64}")
OID = re.compile(r"[0-9a-f]{40}")


class ClaimError(RuntimeError):
    """Захват или переход не подтвержден."""


class Busy(ClaimError):
    """Работа занята, завершена или требует сверки."""


class Unknown(ClaimError):
    """Исход операции с Git неизвестен. Нужна сверка."""


def work_digest(*, client_id: str, kind: str, brief_sha: str, plan_sha: str,
                topic_ids: list[str], revision_sha: str = "") -> str:
    """Идентификатор фиксированного задания. Идентификаторы тем должны быть стабильны."""
    if (not isinstance(client_id, str) or not client_id or kind not in ("topics", "articles", "revision")
            or not SHA.fullmatch(brief_sha) or (plan_sha and not SHA.fullmatch(plan_sha))
            or not topic_ids or any(not isinstance(x, str) or not x for x in topic_ids)
            or len(set(topic_ids)) != len(topic_ids)):
        raise ValueError("Некорректная идентичность задания")
    if kind != "topics" and not plan_sha:
        raise ValueError("Нужен хеш плана")
    # Одна статья на захват исключает пересечение двух пакетов разных размеров.
    if len(topic_ids) != 1:
        raise ValueError("Нужна одна тема или один набор тем")
    if (kind == "revision" and not SHA.fullmatch(revision_sha)) or (kind != "revision" and revision_sha):
        raise ValueError("Некорректный хеш исходной версии статьи")
    data = [1, client_id, kind, brief_sha, plan_sha, sorted(topic_ids), revision_sha]
    return hashlib.sha256(json.dumps(data, ensure_ascii=True, separators=(",", ":")).encode()).hexdigest()


@dataclass(frozen=True)
class Claim:
    slug: str
    work: str
    owner: str
    commit: str
    phase: str


class GitClaims:
    """Выделенный локальный Git-клон и именованный remote с правом записи refs."""
    def __init__(self, repo: Path, remote: str = "origin"):
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", remote):
            raise ValueError("Нужен именованный remote")
        self.repo = Path(repo)
        self.remote = remote

    def _run(self, *args: str, data: str | None = None, env=None) -> str:
        try:
            p = subprocess.run(["git", "-C", str(self.repo), *args], input=data, text=True,
                               capture_output=True, timeout=60, env=env, check=False)
        except (OSError, subprocess.SubprocessError) as exc:
            raise Unknown("Git не подтвердил операцию") from exc
        if p.returncode:
            # Не возвращаем stderr: он может содержать адрес remote или учетные данные.
            raise Unknown("Git не подтвердил операцию")
        return p.stdout.strip()

    @staticmethod
    def _ref(slug: str) -> str:
        if not SLUG.fullmatch(slug):
            raise ValueError("Некорректный slug")
        return "refs/heads/author-claims/" + slug

    def _tip(self, ref: str) -> str | None:
        out = self._run("ls-remote", "--refs", self.remote, ref)
        if not out:
            return None
        lines = out.splitlines()
        if len(lines) != 1:
            raise Unknown("Неоднозначный ответ Git")
        oid, _, name = lines[0].partition("\t")
        if name != ref or not OID.fullmatch(oid):
            raise Unknown("Некорректный ответ Git")
        return oid

    def _history(self, ref: str, expected: str) -> list[dict]:
        # Уникальная временная ссылка исключает пересечение параллельных fetch.
        local = "refs/echo-claim-read/" + uuid.uuid4().hex
        try:
            self._run("fetch", "--no-tags", self.remote, f"{ref}:{local}")
            if self._run("rev-parse", local) != expected:
                raise Busy("Ветка изменилась")
            out = self._run("rev-list", "--first-parent", "--max-count=10001", local)
            commits = out.splitlines()
            if not commits or len(commits) > 10000:
                raise Unknown("История требует ручной проверки")
            records = []
            for commit in commits:
                message = self._run("show", "-s", "--format=%B", commit)
                try:
                    record = json.loads(message)
                    if (record["schema"] != 1 or record["phase"] not in
                            ("claimed", "released", "started", "uncertain", "complete")
                            or not SHA.fullmatch(record["work"])
                            or not re.fullmatch(r"[0-9a-f]{32}", record["owner"])):
                        raise ValueError()
                except (ValueError, KeyError, TypeError):
                    raise Unknown("История захватов повреждена") from None
                records.append(record)
            return records
        finally:
            self._run("update-ref", "-d", local)

    def _write(self, slug: str, work: str, owner: str, phase: str, parent: str | None,
               result_sha: str | None = None) -> Claim:
        ref = self._ref(slug)
        record = dict(schema=1, work=work, owner=owner, phase=phase, event=uuid.uuid4().hex)
        if result_sha is not None:
            record["result_sha"] = result_sha
        tree = self._run("hash-object", "-t", "tree", "-w", "--stdin", data="")
        env = os.environ.copy()
        env.update(GIT_AUTHOR_NAME="Echo claim", GIT_AUTHOR_EMAIL="claim@localhost",
                   GIT_COMMITTER_NAME="Echo claim", GIT_COMMITTER_EMAIL="claim@localhost")
        args = ["commit-tree", tree]
        if parent:
            args += ["-p", parent]
        commit = self._run(*args, data=json.dumps(record, sort_keys=True) + "\n", env=env)
        # Обычный push допускает только fast-forward. У конкурентов разные коммиты.
        # Ни --force, ни удаление ссылки здесь не используются.
        self._run("push", "--porcelain", self.remote, f"{commit}:{ref}")
        return Claim(slug, work, owner, commit, phase)

    def acquire(self, slug: str, work: str) -> Claim:
        if not SHA.fullmatch(work):
            raise ValueError("Некорректный хеш задания")
        ref = self._ref(slug)
        tip = self._tip(ref)
        if tip:
            history = self._history(ref, tip)
            if history[0]["phase"] not in ("complete", "released"):
                raise Busy("Предыдущая работа требует завершения или сверки")
            # released возможен только до started, то есть до платного запроса. Все остальное повторно не берется.
            if any(r["work"] == work and r["phase"] not in ("claimed", "released") for r in history):
                raise Busy("Задание уже было захвачено")
        return self._write(slug, work, uuid.uuid4().hex, "claimed", tip)

    def transition(self, claim: Claim, phase: str, result_sha: str | None = None) -> Claim:
        allowed = {"claimed": ("started", "released"), "released": (), "started": ("uncertain", "complete"),
                   "uncertain": (), "complete": ()}
        if phase not in allowed.get(claim.phase, ()):
            raise ValueError("Недопустимый переход")
        if phase == "complete" and (not result_sha or not SHA.fullmatch(result_sha)):
            raise ValueError("Нужен хеш сохраненного результата")
        if phase != "complete" and result_sha is not None:
            raise ValueError("Лишний хеш результата")
        ref = self._ref(claim.slug)
        tip = self._tip(ref)
        if tip != claim.commit:
            raise Busy("Захват изменился")
        record = self._history(ref, tip)[0]
        if (record["owner"], record["work"], record["phase"]) != (claim.owner, claim.work, claim.phase):
            raise Busy("Захват принадлежит другой работе")
        return self._write(claim.slug, claim.work, claim.owner, phase, tip, result_sha)
