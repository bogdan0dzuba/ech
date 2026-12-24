"""Пачка объединений страниц одним PR в репозиторий сайта (Issue #1359, этап 3, docs/PAGE-MERGE.md, раздел 4).

Статья и правка страницы меняют один файл, здесь их несколько: слабые страницы удаляются, в сильные дописывается раздел,
в файл переадресаций строки. Чтобы сайт не собрался на половине, все идет одним коммитом (Git Data API) в своей ветке
`echo/merge-<метка>`. Границы те же: в ветку по умолчанию только слиянием своего PR с общими проверками
(RepoChannel._merge_checked), и только если список файлов и версия каждого ровно те, что записаны в пачке.
"""
import base64
import os
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from .base import ReconcileError, Rejected
from .github_repo import (
    PR_MERGED,
    SHA_RE,
    MergeResult,
    RepoChannel,
    _has_mark,
    _parse_time,
    _pr_state,
    blob_sha,
    mark_line,
)
from .page_repo import PageRepoError, _guarded

MAX_FILES = 100  # файлов в одном PR: столько GitHub отдает одной страницей
MAX_READ = 1024 * 1024


@dataclass(frozen=True)
class Tree:
    """Обычные файлы ветки по умолчанию: путь -> blob SHA. other: пути симлинков, исполняемых файлов и подмодулей."""
    commit: str
    files: Mapping[str, str]
    other: frozenset[str] = frozenset()

    def odd(self, path: str) -> bool:
        """Путь занят не обычным файлом (или лежит внутри занятого): читать его как пустой и писать туда нельзя."""
        parts = path.split("/")
        up = ["/".join(parts[:n]) for n in range(1, len(parts))]
        return path in self.other or any(p in self.other or p in self.files for p in up)


@dataclass(frozen=True)
class Change:
    """Что пачка делает с файлом: версия до и после, None: файла нет. data: содержимое, если его еще нет в git."""
    path: str
    before: str | None
    after: str | None
    data: bytes | None = None


def branch_of(mark: str) -> str:
    return "echo/merge-" + mark


class MergeRepo(RepoChannel):
    trust_no_rules_plan = True  # разрешение владельца: сливаем, если «GitHub не видит препятствий»

    def __init__(self, client, fmt, *, on_access_problem=None, app_rules: bool = False):
        super().__init__(client, fmt, marker_secret=os.urandom(32), on_access_problem=on_access_problem,
                         app_rules=app_rules)

    @_guarded
    def tree(self) -> Tree:
        return self._tree(*self._base())

    def _tree(self, branch: str, commit: str) -> Tree:
        r = self._gh.call("GET", self._gh.repo_path("/git/trees/" + commit), params={"recursive": "1"})
        self._raise_for(r, "tree")
        if not isinstance(r.data, dict) or r.data.get("truncated") is not False:
            raise PageRepoError("repo_too_big")
        rows = [e for e in r.data.get("tree") or () if e.get("type") != "tree"]
        plain = {e["path"]: e["sha"] for e in rows if e.get("type") == "blob" and e.get("mode") == "100644"}
        return Tree(commit, plain, frozenset(e["path"] for e in rows if e["path"] not in plain))

    @_guarded
    def blob(self, sha: str) -> bytes:
        r = self._gh.call("GET", self._gh.repo_path("/git/blobs/" + sha))
        self._raise_for(r, "blob")
        try:
            data = base64.b64decode((r.data.get("content") if isinstance(r.data, dict) else None) or "")
        except ValueError:
            data = b""
        if len(data) > MAX_READ or blob_sha(data) != sha:
            raise PageRepoError("file_unsupported")
        return data

    @_guarded
    def resume(self, *, mark: str, changes: list[Change], title: str, body: str) -> int | None:
        """Номер PR этой пачки: уже открытого или нового из готовой ветки (прошлый проход оборвался). None: ветки нет."""
        branch, paths = branch_of(mark), self._paths(changes)
        found = self._find_pr(branch, paths, mark)
        if found is not None:
            return found[1]
        base = self._base()[0]
        if not self._branch_exists(branch):
            return None
        self._branch_ours(branch, base, paths, mark)
        return self._create_pr(title, "%s\n\n%s\n" % (body, mark_line(mark)), branch, base, paths, mark)

    @_guarded
    def commit(self, *, mark: str, commit: str, changes: list[Change], title: str) -> None:
        """Ветка пачки с одним коммитом поверх commit. Дальше resume открывает PR."""
        self._commit(branch_of(mark), commit, changes, title, mark)

    def _commit(self, branch: str, commit: str, changes: list[Change], title: str, mark: str) -> None:
        def post(suffix: str, body: dict) -> str:
            r = self._gh.call("POST", self._gh.repo_path(suffix), body=body)
            self._raise_for(r, "write")
            sha = r.data.get("sha") if isinstance(r.data, dict) else None
            if not isinstance(sha, str) or not SHA_RE.match(sha):
                raise Rejected("repo: запись не принята")
            return sha

        for c in changes:
            if c.data is not None and post("/git/blobs", {"content": base64.b64encode(c.data).decode("ascii"),
                                                          "encoding": "base64"}) != c.after:
                raise Rejected("repo: файл записан не так")
        r = self._gh.call("GET", self._gh.repo_path("/git/commits/" + commit))
        self._raise_for(r, "commit")
        root = ((r.data or {}).get("tree") or {}).get("sha") if isinstance(r.data, dict) else None
        if not isinstance(root, str) or not SHA_RE.match(root):
            raise Rejected("repo: дерево коммита не читается")  # без base_tree коммит стер бы остальные файлы
        tree = post("/git/trees", {"base_tree": root, "tree": [
            {"path": c.path, "mode": "100644", "type": "blob", "sha": c.after} for c in changes]})
        made = post("/git/commits", {"message": "%s\n\n%s\n" % (title, mark_line(mark)), "tree": tree,
                                     "parents": [commit]})
        ref = self._gh.call("POST", self._gh.repo_path("/git/refs"), body={"ref": "refs/heads/" + branch, "sha": made})
        if ref.status == 422:  # ветка уже есть (повтор) или имя занято: решит _branch_ours
            if not self._branch_exists(branch):
                raise Rejected("repo: branch_namespace")
        else:
            self._raise_for(ref, "branch")

    @staticmethod
    def _paths(changes) -> Any:
        return sorted(c.path for c in changes)

    # общий код сверяет «ровно наш файл», здесь это список файлов
    def _branch_ours(self, branch: str, base_branch: str, path: Any, mark: str) -> None:
        r = self._gh.call("GET", self._gh.repo_path("/compare/%s...%s" % (base_branch, branch)))
        self._raise_for(r, "compare")
        commits = r.data.get("commits") if isinstance(r.data, dict) else None
        files = r.data.get("files") if isinstance(r.data, dict) else None
        if not isinstance(commits, list) or len(commits) != 1 or not _has_mark(commits[0], mark) \
                or sorted(f.get("filename") for f in files or ()) != path:
            raise Rejected("repo: branch_conflict")

    def _pr_ours(self, number: int, path: Any, mark: str) -> bool:
        return any(_has_mark(cm, mark) for cm in self._pr_commits(number)) and sorted(self._files(number)) == path

    def _our_blob(self, number: int, path: Any, mark: str) -> str:
        return ""

    def _files(self, number: int) -> dict[str, str | None]:
        """Файлы PR: путь -> версия в вершине, None: удален. Переименование GitHub показывает одной записью: раскладываем."""
        r = self._gh.call("GET", self._gh.repo_path("/pulls/%d/files" % number), params={"per_page": MAX_FILES})
        self._raise_for(r, "pr_files")
        out: dict[str, str | None] = {}
        for f in r.data if isinstance(r.data, list) else ():
            out[f.get("filename")] = None if f.get("status") == "removed" else f.get("sha")
            if f.get("status") == "renamed":
                out[f.get("previous_filename")] = None
        return out

    @_guarded
    def pull(self, number: int, mark: str) -> tuple[str, datetime | None]:
        """(open|merged|closed, когда слит)."""
        r = self._gh.call("GET", self._gh.repo_path("/pulls/%d" % number))
        self._raise_for(r, "pull")
        pr = r.data if isinstance(r.data, dict) else {}
        if (pr.get("head") or {}).get("ref") != branch_of(mark):
            raise PageRepoError("github_refused")
        state = _pr_state(pr)
        return state, _parse_time(pr.get("merged_at")) if state == PR_MERGED else None

    @_guarded
    def find(self, mark: str, changes: list[Change]) -> int | None:
        found = self._find_pr(branch_of(mark), self._paths(changes), mark)
        return None if found is None else found[1]

    @_guarded
    def withdraw(self, number: int, mark: str) -> None:
        """Закрыть свой открытый PR без слияния."""
        path = self._gh.repo_path("/pulls/%d" % number)
        r = self._gh.call("GET", path)
        self._raise_for(r, "pull")
        pr = r.data if isinstance(r.data, dict) else {}
        if (pr.get("head") or {}).get("ref") == branch_of(mark) and pr.get("state") == "open":
            self._raise_for(self._gh.call("PATCH", path, body={"state": "closed"}), "close")

    def merge_batch(self, number: int, *, mark: str, changes: list[Change], title: str, allowed, stands,
                    lost) -> MergeResult:
        """Слить свой PR: в нем ровно эти файлы этих версий, а в ветке по умолчанию каждый из них прежний.
        stands(дерево): остальные нужные пачке файлы на месте. lost(): код, почему живой сайт сливать не дает, или None;
        спрашиваем последним, когда GitHub уже готов слить: это долго."""
        want, stop = {c.path: c.after for c in changes}, []

        def same_base(branch: str) -> bool:
            there = self._tree(*self._base())
            return stands(there) and all(there.files.get(c.path) == c.before and not there.odd(c.path) for c in changes)

        def last() -> bool:
            code = lost()
            self._gh.restart_budget()  # сайт могли читать дольше, чем отведено на GitHub
            if code is None and not same_base(""):
                code = "base_changed"  # пока читали сайт, ветка ушла вперед
            if code is not None:
                stop.append(code)
            return code is None and allowed()

        try:
            res = self._merge_checked(number, branch_of(mark), mark, title, last,
                                      lambda head: self._files(number) == want, same_base)
            return MergeResult(False, stop[0]) if stop else res
        except ReconcileError:
            raise PageRepoError("github_unavailable", transient=True) from None
