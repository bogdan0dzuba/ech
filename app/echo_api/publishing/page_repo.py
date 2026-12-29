"""Правка вышедшей страницы сайта через его репозиторий (Issue #1359, docs/PAGE-EDIT.md).

Канал статей (`github_repo.RepoChannel`) умеет только добавлять новый файл. Здесь второй случай: файл уже есть в ветке по
умолчанию, и в нем меняются одно или два значения шапки или добавляется ссылка в тексте. Границы те же: пишем один файл внутри каталога формата, только
в свою ветку (`echo/edit-<метка>`), в ветку по умолчанию только слиянием своего PR с общими проверками (`merge_own`).
Метка коммитов случайная и хранится в строке правки: секрет публикатора сюда не передается (решения 74, 1906), а
подделка метки ничего не дает, потому что перед слиянием сверяется blob SHA файла.
"""
import base64
import os
from dataclasses import dataclass
from datetime import datetime

from .base import ReconcileError, Rejected, Unknown
from .github_repo import (
    PR_MERGED,
    AccessProblem,
    MergeResult,
    RepoChannel,
    _Limited,
    _parse_time,
    _pr_state,
    _slug_ok,
    _Transport,
    blob_sha,
    mark_line,
)

ABSENT = ""  # вместо blob прежней версии: файла в ветке по умолчанию быть не должно (новый файл)


class PageRepoError(Exception):
    """code: короткий код для кабинета. transient: можно повторить (сеть, лимит GitHub), исход записи решит повтор."""

    def __init__(self, code: str, transient: bool = False):
        super().__init__(code)
        self.code, self.transient = code, transient


@dataclass(frozen=True)
class PageFile:
    path: str
    blob: str
    data: bytes


@dataclass(frozen=True)
class PullState:
    state: str  # open, merged, closed
    merged_at: datetime | None = None
    file: PageFile | None = None  # для merged: файл в ветке по умолчанию сейчас (None: файла нет)


def branch_of(mark: str) -> str:
    return "echo/edit-" + mark


def _guarded(fn):
    """Сбои GitHub в коды: сеть и лимит временные, доступ и отказ нет."""
    def run(self, *args, **kw):
        self._gh.restart_budget()
        try:
            return fn(self, *args, **kw)
        except (_Transport, Unknown):  # создан ли PR, покажет повтор: он ищет свой PR по ветке
            raise PageRepoError("github_unavailable", transient=True) from None
        except _Limited:
            raise PageRepoError("github_limited", transient=True) from None
        except AccessProblem as e:
            self._access_problem(e.reason)
            raise PageRepoError(e.reason) from None
        except Rejected:
            raise PageRepoError("github_refused") from None
    return run


class PageRepo(RepoChannel):
    """Репозиторий сайта для правок страниц. Доступ и формат те же, что у статей (repo_access)."""

    def __init__(self, client, fmt, *, on_access_problem=None, app_rules: bool = False):
        super().__init__(client, fmt, marker_secret=os.urandom(32), on_access_problem=on_access_problem,
                         app_rules=app_rules, trust_no_rules_plan=True)  # разрешение владельца: не сливаем при защите, «которая мешает слиянию»

    @_guarded
    def read(self, slug: str) -> PageFile:
        """Файл страницы в ветке по умолчанию. Соседних имен (`{slug}.mdx`, `{slug}/index.md`) быть не должно: тогда
        непонятно, какой из них страница. У .mdx правится только шапка (page_edit), и только если она обычная, между ---."""
        if not _slug_ok(slug):
            raise PageRepoError("not_in_format")
        base, _ = self._base()
        found = [(p, c) for p in self._fmt.neighbors(slug) if (c := self._contents(p, base)) is not None]
        if not found:
            raise PageRepoError("file_not_found")
        if len(found) > 1:
            raise PageRepoError("file_ambiguous")
        path, current = found[0]
        if not path.endswith((".md", ".mdx")):
            raise PageRepoError("file_unsupported")
        return _file(path, current)

    @_guarded
    def look(self, path: str) -> tuple[str, bool]:
        """(blob файла в ветке по умолчанию или ABSENT, есть ли каталог, в котором он лежит)."""
        base, _ = self._base()
        current = self._contents(path, base)
        if current is None:
            return ABSENT, self._contents(path.rsplit("/", 1)[0], base) == {"type": "other"}  # у каталога ответ это список
        if current.get("type") != "file" or not isinstance(current.get("sha"), str):
            raise PageRepoError("file_unsupported")
        return current["sha"], True

    @_guarded
    def propose(self, *, mark: str, path: str, before_blob: str, data: bytes, title: str, body: str) -> tuple[int, str]:
        """Ветка правки, один файл, один PR: (номер, open|merged|closed). Повтор после обрыва продолжает с того же
        места и второго PR не создает. stale: файл в ветке по умолчанию уже не тот, что в предпросмотре. before_blob
        ABSENT: файл новый."""
        branch = branch_of(mark)
        found = self._find_pr(branch, path, mark)
        if found is not None:
            return found[1], found[0]
        base, base_sha = self._base()
        current = self._contents(path, base)
        if (ABSENT if current is None else current.get("sha")) != before_blob:
            raise PageRepoError("stale")
        self._ensure_branch(branch, base, base_sha, path, mark)
        self._put_file(title, branch, path, data, mark, before=before_blob or None)
        return self._create_pr(title, "%s\n\n%s\n" % (body, mark_line(mark)), branch, base, path, mark), "open"

    @_guarded
    def refresh(self, *, mark: str, path: str, before_blob: str, data: bytes, title: str) -> bool:
        """Новое содержимое в ветку своего открытого PR. False: в ней уже не наш файл, PR ведет владелец."""
        try:
            self._put_file(title, branch_of(mark), path, data, mark, before=before_blob)
        except AccessProblem:
            raise
        except Rejected:
            return False
        return True

    @_guarded
    def pull(self, number: int, mark: str, path: str) -> PullState:
        """Состояние PR правки, для слитого еще и файл в ветке по умолчанию."""
        r = self._gh.call("GET", self._gh.repo_path("/pulls/%d" % number))
        self._raise_for(r, "pull")
        pr = r.data if isinstance(r.data, dict) else {}
        if (pr.get("head") or {}).get("ref") != branch_of(mark):
            raise PageRepoError("github_refused")
        state = _pr_state(pr)
        if state != PR_MERGED:
            return PullState(state)
        base, _ = self._base()
        current = self._contents(path, base)
        return PullState(state, _parse_time(pr.get("merged_at")), _file(path, current) if current else None)

    @_guarded
    def find(self, mark: str, path: str) -> tuple[int, str] | None:
        """Свой PR этой правки, если он успел появиться (ответ на создание потерялся): (номер, open|merged|closed)."""
        found = self._find_pr(branch_of(mark), path, mark)
        return None if found is None else (found[1], found[0])

    @_guarded
    def withdraw(self, number: int, mark: str) -> None:
        """Закрыть свой открытый PR без слияния: файл в ветке по умолчанию уже другой, правку согласуют заново."""
        path = self._gh.repo_path("/pulls/%d" % number)
        r = self._gh.call("GET", path)
        self._raise_for(r, "pull")
        pr = r.data if isinstance(r.data, dict) else {}
        if (pr.get("head") or {}).get("ref") == branch_of(mark) and pr.get("state") == "open":
            self._raise_for(self._gh.call("PATCH", path, body={"state": "closed"}), "close")

    def merge_edit(self, number: int, *, mark: str, path: str, before_blob: str, after_blob: str, title: str,
                   allowed) -> MergeResult:
        """Слить свой PR: общие проверки канала статей и файл в ветке по умолчанию прежней версии. PageRepoError."""
        try:
            return self.merge_own(number, branch_of(mark), path, mark, after_blob, title, allowed, base_blob=before_blob)
        except ReconcileError:  # сеть, доступ (уже отмечен) или чужой PR: состояние покажет следующая проверка
            raise PageRepoError("github_unavailable", transient=True) from None


def _file(path: str, current: dict) -> PageFile:
    """Ответ contents как файл. Симлинк GitHub отдает содержимым цели с чужим путем: такой файл не правим."""
    try:
        data = base64.b64decode(current.get("content") or "")
    except ValueError:
        data = b""
    if current.get("type") != "file" or current.get("path", path) != path or current.get("sha") != blob_sha(data):
        raise PageRepoError("file_unsupported")  # не файл, больше 1 МБ (содержимого в ответе нет) или не читается
    return PageFile(path, current["sha"], data)
