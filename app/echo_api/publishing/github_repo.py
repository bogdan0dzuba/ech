"""Канал «репозиторий сайта» на GitHub (решение 131, docs/SITE-REPO.md, разделы 2, 4 и 13).

Адаптер кладет согласованную статью файлом в свою ветку раунда (`echo/<slug>`, после закрытого PR и решения человека
`echo/<slug>-r<N>`) репозитория сайта клиента и открывает PR в ветку по умолчанию. Сливает владелец сайта; публикатор
держит строку в состоянии `awaiting` и через `follow` узнает, слит ли PR (после слияния он проверяет живой адрес).

Границы (держит код, а не только инструкция клиенту):
- запросы только к `https://api.github.com` (хост зашит), без перехода по редиректам и без переменных окружения
  (`trust_env=False`: `.netrc` и прокси не подменяют авторизацию); 301 и 307 значат, что репозиторий перенесли;
- пишется только файл статьи внутри каталога формата и только в ветку раунда; в ветку по умолчанию не пишем, ветки
  и файлы не удаляем, PR не сливаем и не закрываем;
- свои коммиты узнаются по метке `Echo-Mark: <HMAC>` (секрет ECHO_MARKER_SECRET, как маркер WordPress), сырых id
  клиента и статьи в репозитории клиента нет; ветка и PR считаются нашими, только если все их коммиты сверх базы с
  нашей меткой и меняется ровно наш путь;
- адрес статьи занят (файл с тем же или соседним именем, живая страница по адресу): отказ `slug_taken`;
- ответы GitHub в причины не копируются (только код и короткий тип), токен не попадает в исключения и repr.

Повтор без дублей: каждый шаг сначала читает состояние, GitHub не дает второй открытый PR из той же ветки в ту же базу.
Сбой до запроса на создание PR это NotSent (PR клиент не видел); обрыв или 5xx на создании PR это Unknown.
"""
import base64
import hashlib
import hmac
import re
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from urllib.parse import quote

import httpx

from echo_api import gh_guard

from . import live_page, page_call
from .base import (
    AMBIGUOUS,
    FOUND,
    MAX_SLUG,
    NOT_FOUND,
    NotSent,
    Outgoing,
    Published,
    Reconciled,
    ReconcileError,
    Rejected,
    Unknown,
)
from .repo_format import MAX_FILE_BYTES, FormatError, RepoFormat

API = "https://api.github.com"
ADDRESS_RETRY = 15 * 60  # секунд до повтора, если сайт не ответил на проверку адреса новой статьи
API_VERSION = "2022-11-28"
USER_AGENT = "EchoAI-Publisher/1.0 (+https://echo-ai.tech/)"
REPO_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9-]{0,38}/[A-Za-z0-9._-]{1,100}$")
TOKEN_RE = re.compile(r"^github_pat_[A-Za-z0-9_]{20,255}$")
# ключ установки GitHub App (этап 5, echo_api.github_app): ghs_ и 36 знаков или новый вид ghs_<APPID>_<JWT> переменной длины
INSTALL_TOKEN_RE = re.compile(r"^ghs_[A-Za-z0-9._-]{16,4000}$")
SHA_RE = re.compile(r"^[0-9a-f]{40}$")
AWAITING = "awaiting"  # Published.remote_status: PR открыт или слит, страницы еще нет (публикатор -> состояние awaiting)
REQUEST_TIMEOUT = 20.0
CALL_BUDGET = 100.0  # секунд на один вызов адаптера (контракт: до 2 минут)
MAX_PR_COMMITS = 20
MAX_OPEN_PRS = 3  # одновременно открытых PR на клиента: сверх него строки ждут (SITE-REPO.md, раздел 4)
PR_OPEN, PR_MERGED, PR_CLOSED = "open", "merged", "closed"
MOVED = (301, 302, 307, 308)
# живая проверка адреса до первого PR раунда: только «страницы нет» разрешает занять адрес
LIVE_FREE = "not_found"
LIVE_UNKNOWN = "not_ready"
LIVE_REDIRECT = "mismatch"


def valid_repo(repo: str) -> bool:
    name = (repo or "").split("/")[-1]
    return bool(REPO_RE.match(repo or "")) and name not in (".", "..") and not name.lower().endswith(".git")


def repo_target(repo: str, directory: str) -> str:
    """Назначение строки публикации: платформа, репозиторий (GitHub не различает регистр) и каталог статей."""
    return "repo:github:%s/%s" % (repo.lower(), directory)


def branch_for(slug: str, repo_round: int) -> str:
    return "echo/%s" % slug if not repo_round else "echo/%s-r%d" % (slug, repo_round)


def mark_for(secret: bytes, key: str, repo_round: int) -> str:
    """Метка статьи: первые 32 знака hex HMAC-SHA256 (подделать без секрета нельзя, id клиента и статьи не видны)."""
    return hmac.new(secret, ("repo|%s|%d" % (key, repo_round)).encode(), hashlib.sha256).hexdigest()[:32]


def mark_line(mark: str) -> str:
    return "Echo-Mark: %s" % mark


def blob_sha(data: bytes) -> str:
    """SHA объекта blob git для содержимого файла (то же значение, что поле sha в ответах contents)."""
    return hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()


class _Transport(Exception):
    """Сбой связи с GitHub. sent: запрос мог дойти (обрыв после отправки, таймаут чтения)."""

    def __init__(self, sent: bool):
        super().__init__("network")
        self.sent = sent


class _Limited(Exception):
    def __init__(self, retry_after: int | None):
        super().__init__("rate_limited")
        self.retry_after = retry_after


class AccessProblem(Rejected):
    """Отказ из-за доступа (токен, права, перенос репозитория): строка failed, доступ клиента needs_action."""

    def __init__(self, reason: str, where: str):
        super().__init__("repo: %s (%s)" % (reason, where))
        self.reason = reason


@dataclass(frozen=True)
class _Resp:
    status: int
    data: object
    headers: httpx.Headers


@dataclass(frozen=True)
class AccessReport:
    """Итог проверки доступа чтением (кабинет): problem None, если годится."""
    problem: str | None
    base_branch: str | None = None
    expires_at: datetime | None = None


@dataclass(frozen=True)
class FollowResult:
    """state: open, merged, closed. Для merged: files_ok (PR меняет ровно наш путь), base_blob (blob SHA файла статьи
    в ветке по умолчанию, None: файла там нет)."""
    state: str
    merged_at: datetime | None = None
    files_ok: bool = True
    base_blob: str | None = None
    base_title: str = ""  # заголовок и фрагмент первого абзаца из слитого файла (для проверки правки владельца)
    base_fragment: str = ""
    path: str = ""  # путь файла статьи в репозитории (для очереди выкладки repo_blob_approval, решение 895, часть 5в)


@dataclass(frozen=True)
class MergeResult:
    """Итог автослияния (Issue #755). merged: GitHub слил PR. Иначе code: not_open (PR уже не открыт, решает follow),
    edited (в PR не только наши коммиты с меткой или не только наш файл, сменили базу: сливать не нам), pending
    (GitHub еще считает, можно ли слить), conflict, sha_changed (вершина сменилась между чтением и слиянием), refused
    (отказ GitHub или PR не готов к слиянию: mergeable_state не clean), forbidden (у ключа нет права слить), no_method
    (в репозитории выключены все способы слияния), protected (у ветки по умолчанию есть защита или правила: ключ
    администратора слил бы в обход обязательных проверок и одобрения, поэтому не сливаем вовсе), not_allowed (согласие
    выключили или строку остановили, пока шли проверки PR), base_changed (правка вышедшей страницы: файл в ветке по
    умолчанию уже не тот, для которого ее согласовали)."""
    merged: bool
    code: str = ""


class GitHubClient:
    """Тонкий клиент REST. Токен хранится только в заголовке клиента httpx; repr его не показывает."""

    def __init__(self, token: str, repo: str, *, transport=None, clock=time.monotonic, budget: float = CALL_BUDGET):
        if not (TOKEN_RE.match(token or "") or INSTALL_TOKEN_RE.match(token or "")):
            raise ValueError("token: ожидается fine-grained token GitHub или ключ установки приложения")
        if not valid_repo(repo):
            raise ValueError("repo: ожидается owner/name")
        self.repo = repo
        self._clock = clock
        self._budget = budget
        self._deadline = clock() + budget
        self._http = httpx.Client(base_url=API, timeout=REQUEST_TIMEOUT, follow_redirects=False, trust_env=False,
                                  transport=transport,
                                  headers={"Authorization": "Bearer " + token, "Accept": "application/vnd.github+json",
                                           "X-GitHub-Api-Version": API_VERSION, "User-Agent": USER_AGENT})

    def __repr__(self) -> str:
        return "GitHubClient(%s)" % self.repo

    def restart_budget(self) -> None:
        self._deadline = self._clock() + self._budget

    def close(self) -> None:
        self._http.close()

    def repo_path(self, suffix: str = "") -> str:
        owner, name = self.repo.split("/")
        return "/repos/%s/%s%s" % (quote(owner, safe=""), quote(name, safe=""), suffix)

    def call(self, method: str, path: str, *, params=None, body=None) -> _Resp:
        left = self._deadline - self._clock()
        if left <= 0:
            raise _Transport(sent=False)  # время вызова вышло до отправки
        try:
            r = self._http.request(method, path, params=params, json=body,
                                   timeout=min(REQUEST_TIMEOUT, max(1.0, left)))
        except (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout):
            raise _Transport(sent=False) from None
        except httpx.HTTPError:
            raise _Transport(sent=True) from None
        if r.status_code == 429 or (r.status_code == 403 and (r.headers.get("x-ratelimit-remaining") == "0"
                                                              or r.headers.get("retry-after"))):
            raise _Limited(_retry_after(r.headers))
        try:
            data = r.json() if r.content else None
        except ValueError:
            data = None
        return _Resp(r.status_code, data, r.headers)


def _retry_after(headers) -> int | None:
    try:
        if headers.get("retry-after"):
            return max(1, min(3600, int(headers["retry-after"])))
        if headers.get("x-ratelimit-reset"):
            return max(1, min(3600, int(headers["x-ratelimit-reset"]) - int(time.time())))
    except ValueError:
        pass
    return None


def _parse_time(value) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        moment = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return moment if moment.tzinfo else moment.replace(tzinfo=UTC)


def token_expiration(headers) -> datetime | None:
    """Заголовок `github-authentication-token-expiration` (например `2027-12-16 10:00:00 +0300`); нет: срока нет."""
    raw = (headers.get("github-authentication-token-expiration") or "").strip()
    for fmt in ("%Y-%m-%d %H:%M:%S %z", "%Y-%m-%d %H:%M:%S UTC"):
        try:
            moment = datetime.strptime(raw, fmt)
            return moment if moment.tzinfo else moment.replace(tzinfo=UTC)
        except ValueError:
            continue
    return None


def check_access(client: GitHubClient, directory: str) -> AccessReport:
    """Проверка доступа только чтением (SITE-REPO.md, раздел 2): репозиторий виден и не архивный, каталог статей
    (или корень, пока формата нет) и PR читаются. Запись заранее не проверяется: это изменение репозитория клиента."""
    try:
        r = client.call("GET", client.repo_path())
        if r.status == 401:
            return AccessReport("token_invalid")
        if r.status in MOVED:
            return AccessReport("repo_moved")
        if r.status in (403, 404):
            return AccessReport("repo_not_found")
        if r.status != 200 or not isinstance(r.data, dict) or not isinstance(r.data.get("default_branch"), str):
            return AccessReport("unexpected")
        if (r.data.get("full_name") or "").lower() != client.repo.lower():
            return AccessReport("repo_moved")
        guard = gh_guard.of_repo(r.data)  # репозиторий продукта Echo AI (решение 895, (1)): не привязываем
        if guard is not None:
            return AccessReport(guard)
        expires = token_expiration(r.headers)
        if r.data.get("archived") or r.data.get("disabled"):
            return AccessReport("archived")
        branch = r.data["default_branch"]
        c = client.call("GET", client.repo_path("/contents/" + quote(directory)), params={"ref": branch})
        if c.status != 200 or not isinstance(c.data, list):
            return AccessReport("contents_unreadable")
        p = client.call("GET", client.repo_path("/pulls"), params={"state": "all", "per_page": 1})
        if p.status != 200:
            return AccessReport("pulls_unreadable")
        return AccessReport(None, base_branch=branch[:100], expires_at=expires)
    except (_Transport, _Limited):
        return AccessReport("network")


def revoke_token(token: str, *, transport=None) -> bool:
    """Отзыв токена в GitHub (`POST /credentials/revoke`, без авторизации): True, если GitHub принял запрос.
    Отзыв необратим, GitHub уведомляет владельца токена. Поведение на живом токене не проверено (SITE-REPO.md, раздел 2)."""
    if not TOKEN_RE.match(token or ""):
        return False
    try:
        with httpx.Client(base_url=API, timeout=REQUEST_TIMEOUT, follow_redirects=False, trust_env=False,
                          transport=transport, headers={"Accept": "application/vnd.github+json",
                                                        "X-GitHub-Api-Version": API_VERSION,
                                                        "User-Agent": USER_AGENT}) as http:
            r = http.post("/credentials/revoke", json={"credentials": [token]})
    except httpx.HTTPError:
        return False
    return r.status_code in (200, 202)


RULES_PAGE = 100  # правил ветки на одной странице GET rules/branches (максимум GitHub)
# тело 403 на GET rules/branches у закрытого репозитория на бесплатном тарифе (Issue #755): правила ветки там не действуют
NO_RULES_PLAN = "Upgrade to GitHub Pro or make this repository public to enable this feature."

class RepoChannel:
    """Канал `site` для сайта из репозитория (контракт ChannelAdapter, решение 47). Состояние не хранит."""

    platform = "repo"
    channel = "site"
    auto_reconcile = True  # шаги повторяемы и находят свой PR по метке: сверка не дает дублей
    max_open = MAX_OPEN_PRS

    def __init__(self, client: GitHubClient, fmt: RepoFormat, *, marker_secret: bytes, live_check=None,
                 on_access_problem=None, auto_merge: bool = False, app_rules: bool = False,
                 trust_no_rules_plan: bool = False):
        """live_check(url) -> ok | not_found | not_ready | mismatch (live_page.check без заголовка): до первого PR раунда
        адрес статьи должен быть свободен. on_access_problem(reason): доступ клиента в needs_action (LiveSource).
        app_rules: доступ через приложение GitHub (решение 1024): правила наборов, которые приложение не обходит,
        автослиянию не мешают (_app_rules_enforced); у ключа клиента (администратор) по-прежнему мешает любое правило.
        trust_no_rules_plan: 403 о бесплатном тарифе не защита (_base_protected). У статей только при согласии с текстом,
        где это сказано (repo_access.merge_unenforced): прежний обещал не сливать и при настроенной, но не действующей."""
        if not isinstance(marker_secret, bytes) or len(marker_secret) < 32:
            raise ValueError("marker_secret: ECHO_MARKER_SECRET не короче 32 байт")
        self._gh = client
        self._fmt = fmt
        self._repo = client.repo
        self._secret = marker_secret
        self._live = live_check
        self._on_access = on_access_problem or (lambda reason: None)
        self.auto_merge = auto_merge  # клиент разрешил автослияние (снимок при открытии; публикатор перечитывает)
        self._app_rules = app_rules
        self._trust_no_rules_plan = trust_no_rules_plan
        self._rule_methods = None  # способы слияния, которые разрешают наборы правил ветки (None: без ограничения)
        self._repo_data = None  # ответ GET репозитория из последнего _base (способы слияния)

    def target(self) -> str:
        return repo_target(self._repo, self._fmt.dir)

    # ---------- автослияние по согласию клиента (Issue #755) ----------
    def merge(self, item: Outgoing, external_id: str, expected_blob: str, allowed=None) -> MergeResult:
        """Слить свой открытый PR статьи: только если в нем одни наши коммиты с меткой раунда, ровно наш файл и база это
        ветка по умолчанию; слияние с `sha` прочитанной вершины (правка владельца между чтением и слиянием дает
        sha_changed, а не слияние чужого) и только если файл статьи в вершине PR тот, что записали мы (expected_blob,
        blob SHA из строки публикации): метку коммита владелец видит и может повторить, содержимое файла нет. Решать,
        можно ли сливать (согласие, пауза, срок), должен вызывающий; allowed() он может передать для последней проверки
        перед самим слиянием. Ветку по умолчанию с защитой или правилами (rulesets) не сливаем: GitHub дает
        администратору репозитория слить через API в обход обязательных проверок и одобрения. И сливаем только PR в
        состоянии mergeable_state clean (blocked, behind, unstable, draft: отказ; unknown: GitHub еще считает).
        Сбой сети или доступа: ReconcileError (как у follow)."""
        if not re.fullmatch(r"[1-9][0-9]{0,9}", external_id or ""):
            raise ReconcileError("repo: номер PR в строке не годится")
        if not _slug_ok(item.slug):
            raise ReconcileError("repo: slug")
        return self.merge_own(int(external_id), branch_for(item.slug, item.repo_round), self._fmt.path(item.slug),
                              mark_for(self._secret, item.key, item.repo_round), expected_blob,
                              _one_line(item.title)[:200] or item.slug, allowed)

    def _same_base(self, path: str, base_branch: str, blob: str) -> bool:
        there = self._contents(path, base_branch)
        return blob == "" if there is None else there.get("sha") == blob

    def merge_own(self, number: int, branch: str, path: str, mark: str, expected_blob: str, title: str, allowed=None,
                  base_blob: str | None = None) -> MergeResult:
        """Проверки и слияние своего PR с одним файлом: статья (merge) и правка вышедшей страницы (page_repo, Issue
        #1359). base_blob: файл в ветке по умолчанию обязан быть этой версии (правка страницы согласована для нее; пусто:
        файла там быть не должно), иначе base_changed."""
        def ours(head_sha: str) -> bool:
            if self._pr_files(number) != [path]:
                return False
            current = self._contents(path, head_sha)
            return bool(SHA_RE.match(expected_blob or "") and current and current.get("sha") == expected_blob)

        return self._merge_checked(number, branch, mark, title, allowed, ours, None if base_blob is None else (
            lambda base_branch: self._same_base(path, base_branch, base_blob)))

    def _merge_checked(self, number: int, branch: str, mark: str, title: str, allowed, ours, same_base) -> MergeResult:
        """Общие проверки и слияние. ours(вершина): в PR ровно согласованные файлы. same_base(ветка) или None: файлы в
        ветке по умолчанию те, для которых согласовано."""
        self._gh.restart_budget()
        try:
            base_branch, _ = self._base()
            repo = self._repo_data or {}
            r = self._gh.call("GET", self._gh.repo_path("/pulls/%d" % number))
            self._raise_for(r, "pull")
            pr = r.data if isinstance(r.data, dict) else {}
            head = pr.get("head") or {}
            if head.get("ref") != branch or ((head.get("repo") or {}).get("full_name") or "").lower() != self._repo.lower():
                raise ReconcileError("repo: PR под этим номером из другой ветки")
            if _pr_state(pr) != PR_OPEN:
                return MergeResult(False, "not_open")
            head_sha = head.get("sha")
            if not isinstance(head_sha, str) or not SHA_RE.match(head_sha):
                raise ReconcileError("repo: вершина PR не читается")
            if (pr.get("base") or {}).get("ref") != base_branch:
                return MergeResult(False, "edited")
            commits = self._pr_commits(number)
            if (not commits or len(commits) >= MAX_PR_COMMITS or not all(_has_mark(cm, mark) for cm in commits)
                    or (commits[-1] or {}).get("sha") != head_sha):
                return MergeResult(False, "edited")  # владелец добавил свой коммит: сливает он сам
            if not ours(head_sha):
                return MergeResult(False, "edited")  # в вершине не наш текст
            if same_base is not None and not same_base(base_branch):
                return MergeResult(False, "base_changed")  # раньше защиты и конфликта: сливать этот PR уже незачем никому
            if self._base_protected(base_branch):
                return MergeResult(False, "protected")
            mergeable, state = pr.get("mergeable"), pr.get("mergeable_state")
            if mergeable is None or state in (None, "unknown"):
                return MergeResult(False, "pending")
            if mergeable is not True or state == "dirty":
                return MergeResult(False, "conflict")
            if state != "clean" or pr.get("draft") is True:
                return MergeResult(False, "refused")  # blocked (проверки, одобрение), behind, unstable, draft
            method = next((m for m, key in (("merge", "allow_merge_commit"), ("squash", "allow_squash_merge"),
                                            ("rebase", "allow_rebase_merge"))
                           if repo.get(key) is not False and (self._rule_methods is None or m in self._rule_methods)),
                          None)
            if method is None:
                return MergeResult(False, "no_method")
            body = {"sha": head_sha, "merge_method": method}
            if method == "squash":  # одним коммитом: метка раунда остается в истории ветки по умолчанию (сверка)
                body["commit_title"] = title
                body["commit_message"] = mark_line(mark)
            # последним чтением: между ним и слиянием остается только один запрос
            if same_base is not None and not same_base(base_branch):
                return MergeResult(False, "base_changed")
            if allowed is not None and not allowed():
                return MergeResult(False, "not_allowed")
            m = self._gh.call("PUT", self._gh.repo_path("/pulls/%d/merge" % number), body=body)
            if m.status == 200 and isinstance(m.data, dict) and m.data.get("merged") is True:
                return MergeResult(True)
            if m.status == 409:
                return MergeResult(False, "sha_changed")
            if m.status in (405, 422):
                return MergeResult(False, "refused")  # правила ветки, проверки, одобрение, «не сливается»
            if m.status == 403:
                return MergeResult(False, "forbidden")  # нет права слить: доступ к остальному не ломаем
            self._raise_for(m, "merge")
            raise ReconcileError("repo: слияние: неожиданный ответ GitHub %d" % m.status)
        except (_Transport, _Limited):
            raise ReconcileError("repo: GitHub недоступен") from None
        except AccessProblem as e:
            self._access_problem(e.reason)
            raise ReconcileError("repo: доступ (%s)" % e.reason) from None
        except Rejected as e:
            raise ReconcileError(str(e)[:200]) from None

    def ready(self) -> str:
        return ""

    def close(self) -> None:
        self._gh.close()

    def page_url(self, slug: str) -> str:
        return self._fmt.page_url(slug)

    # ---------- публикация ----------
    def publish(self, item: Outgoing) -> Published:
        if item.channel != "site":
            raise Rejected("repo: канал не site")
        if not _slug_ok(item.slug):  # из slug строятся путь и ветка: только латиница, цифры и дефисы
            raise Rejected("repo: slug")
        if self._fmt.body == "markdown" and item.markdown_mismatch:  # текст в базе изменен мимо импорта
            raise Rejected("repo: markdown_hash_mismatch")
        # пустой текст остается пустым: формат его отвергнет, а одна подпись статьей не станет
        markdown = item.markdown + page_call.as_markdown(item.call) if item.markdown.strip() else item.markdown
        try:
            data = self._fmt.render(slug=item.slug, title=item.title, description=item.description,
                                    when=_day(item.published_on), html=item.body + page_call.as_html(item.call),
                                    markdown=markdown,
                                    segment=item.segment, service=item.service)
        except FormatError as e:
            raise Rejected("repo: " + e.code) from None
        mark = mark_for(self._secret, item.key, item.repo_round)
        branch = branch_for(item.slug, item.repo_round)
        path = self._fmt.path(item.slug)
        self._gh.restart_budget()
        stage = "read"
        try:
            found = self._find_pr(branch, path, mark)
            if found is not None:
                return self._result(item, found, path, mark)
            base_branch, base_sha = self._base()
            merged = self._merged_in_base(item, base_branch, path, mark)
            if merged is not None:
                return self._result(item, merged, path, mark)
            if not self._branch_exists(branch):
                self._address_free(item)
            self._ensure_branch(branch, base_branch, base_sha, path, mark)
            self._ensure_file(item, branch, path, data, mark)
            stage = "pr"
            number = self._open_pr(item, branch, base_branch, path, mark)
            return Published(str(number), self._fmt.page_url(item.slug), AWAITING, revision=blob_sha(data))
        except AccessProblem as e:
            self._access_problem(e.reason)
            raise
        except _Limited as e:
            raise NotSent("repo: rate_limited", retry_after=e.retry_after) from None
        except _Transport as e:
            if stage == "pr" and e.sent:
                raise Unknown("repo: обрыв при создании PR") from None
            raise NotSent("repo: network") from None

    def _access_problem(self, reason: str) -> None:
        try:
            self._on_access(reason)
        except Exception:  # noqa: BLE001 - отметка вторична: отказ строки уже записывает публикатор
            pass

    def _result(self, item: Outgoing, found, path: str, mark: str) -> Published:
        state, number, revision = found
        if state == PR_CLOSED:
            raise Rejected("repo: pr_closed")
        return Published(str(number), self._fmt.page_url(item.slug), AWAITING, revision=revision or "")

    def _base(self) -> tuple[str, str]:
        r = self._gh.call("GET", self._gh.repo_path())
        self._raise_for(r, "repo")
        data = r.data if isinstance(r.data, dict) else {}
        self._repo_data = data
        if (data.get("full_name") or "").lower() != self._repo.lower():
            raise AccessProblem("repo_moved", "repo")
        guard = gh_guard.of_repo(data)  # перед каждой записью: список охраны мог измениться после подключения
        if guard is not None:
            raise AccessProblem(guard, "repo")
        branch = data.get("default_branch")
        if not isinstance(branch, str) or not branch:
            raise Rejected("repo: нет ветки по умолчанию")
        if data.get("archived") or data.get("disabled"):
            raise AccessProblem("archived", "repo")
        ref = self._gh.call("GET", self._gh.repo_path("/git/ref/heads/" + _segments(branch)))
        self._raise_for(ref, "base")
        sha = ((ref.data or {}).get("object") or {}).get("sha") if isinstance(ref.data, dict) else None
        if not isinstance(sha, str) or not SHA_RE.match(sha):
            raise Rejected("repo: ветка по умолчанию не читается")
        return branch, sha

    # правила наборов (rulesets), которые слиянию PR не мешают и обойти их нечего: остальные (в том числе новые типы)
    # считаем защитой
    _HARMLESS_RULES = frozenset({"deletion", "non_fast_forward", "creation"})
    # правила, которые GitHub сам применяет к слиянию от приложения, если приложение их не обходит (решение 1024)
    _APP_ENFORCED_RULES = frozenset({"required_status_checks", "pull_request"})
    MAX_RULESETS = 10  # больше наборов на ветке: не читаем, считаем защитой
    # параметры правил, которые мы знаем: значение None не проверяется (GitHub применяет его сам, одобрения не требует),
    # иначе допустимо только это значение. Неизвестный параметр (GitHub добавил новый): защита
    _CHECKS_PARAMS = {"required_status_checks": None, "strict_required_status_checks_policy": None,
                      "do_not_enforce_on_create": None}
    _PR_PARAMS = {"required_approving_review_count": 0, "require_code_owner_review": False,
                  "require_last_push_approval": False, "require_extra_approval_for_unattributed_changes": False,
                  "required_reviewers": [], "dismiss_stale_reviews_on_push": None,
                  "required_review_thread_resolution": None, "dismissal_restriction": None,
                  "automatic_copilot_code_review_enabled": None, "allowed_merge_methods": None}
    _METHODS = frozenset({"merge", "squash", "rebase"})

    def _base_protected(self, branch: str) -> bool:
        """Есть ли у ветки защита (branch protection) или правила наборов, которые мешают автослиянию. Отказ в чтении:
        считаем, что есть (сбой GitHub 5xx: попытка позже, не остановка). Классическая защита (`protected: true`) мешает
        всегда: ее подробности и список обхода без права Administration не прочитать. GitHub ставит `protected: true` и
        ветке только с наборами правил (описание API: «branch protections or rulesets»), классическую защиту отличает
        `protection.enabled`: `protected: true` при `protection.enabled: false` значит «только наборы», читаем правила
        (решение 1024 (1)); нет поля `protection` или оно не false: защита. Один отказ в чтении правил не защита, и
        только при trust_no_rules_plan: у закрытого репозитория на бесплатном тарифе GitHub отвечает 403
        NO_RULES_PLAN, наборы там не действуют. Верим ему при точном тексте и `protected` ровно false; `protection.enabled`
        при этом бывает true: возможно, защита настроена, но не применяется (docs/SITE-REPO.md, раздел 4а)."""
        self._rule_methods = None
        r = self._gh.call("GET", self._gh.repo_path("/branches/" + _segments(branch)))
        if r.status >= 500:
            raise _Transport(sent=True)
        if r.status != 200 or not isinstance(r.data, dict):
            return True
        protection = r.data.get("protection")
        classic = not (isinstance(protection, dict) and protection.get("enabled") is False)
        if r.data.get("protected") is not False and classic:
            return True
        # правила постраничные (по умолчанию 30): одна страница максимального размера; полная страница или ссылка на
        # следующую значит, что прочитано не все (набор с обходом мог остаться дальше): считаем защитой
        rules = self._gh.call("GET", self._gh.repo_path("/rules/branches/" + _segments(branch)),
                              params={"per_page": RULES_PAGE})
        if rules.status >= 500:
            raise _Transport(sent=True)
        if (self._trust_no_rules_plan and rules.status == 403 and r.data.get("protected") is False
                and isinstance(rules.data, dict) and rules.data.get("message") == NO_RULES_PLAN):
            return False
        if (rules.status != 200 or not isinstance(rules.data, list) or len(rules.data) >= RULES_PAGE
                or 'rel="next"' in (rules.headers.get("link") or "")):
            return True
        if all(isinstance(x, dict) and x.get("type") in self._HARMLESS_RULES for x in rules.data):
            return False
        return not (self._app_rules and self._app_rules_enforced(rules.data))

    def _app_rules_enforced(self, rules: list) -> bool:
        """Только доступ через приложение (решение 1024, SITE-REPO-ISOLATION, раздел 4). Ключ приложения не
        администратор: правила наборов GitHub применяет к его слиянию, если приложение не в списке обхода. True, если
        каждое правило безвредно или из совместимых (обязательные проверки; запрос на слияние без обязательных
        одобрений, параметры по _params_ok), а каждый набор с такими правилами отвечает этому
        ключу `current_user_can_bypass: never`. Иначе (другое правило, `always`, `pull_requests_only`, `exempt`, нет
        поля, отказ в чтении набора, больше MAX_RULESETS наборов) False: сливает владелец. mergeable_state clean
        проверяет вызывающий: пока проверки не прошли, GitHub отвечает blocked."""
        ids = set()
        for x in rules:
            kind = x.get("type") if isinstance(x, dict) else None
            if kind in self._HARMLESS_RULES:
                continue
            if kind not in self._APP_ENFORCED_RULES:
                return False
            if not self._params_ok(kind, x.get("parameters")):
                return False
            rid = x.get("ruleset_id")
            if type(rid) is not int or rid <= 0:
                return False
            ids.add(rid)
        if len(ids) > self.MAX_RULESETS or (self._rule_methods is not None and not self._rule_methods):
            return False
        for rid in sorted(ids):
            r = self._gh.call("GET", self._gh.repo_path("/rulesets/%d" % rid))
            if r.status >= 500:
                raise _Transport(sent=True)
            if r.status != 200 or not isinstance(r.data, dict) or r.data.get("current_user_can_bypass") != "never":
                return False
        return True

    def _params_ok(self, kind: str, p) -> bool:
        """Параметры совместимого правила (решение 1024 (2)): каждый ключ известен; где задано значение, оно ровно такое
        (0 обязательных одобрений, без одобрения владельцев кода, последнего пуша, лишнего одобрения «неатрибутированных»
        правок, без обязательных проверяющих по путям); обязательные параметры есть. allowed_merge_methods сужает выбор
        способа слияния (пересечение по всем правилам)."""
        known = self._CHECKS_PARAMS if kind == "required_status_checks" else self._PR_PARAMS
        if not isinstance(p, dict):
            return False
        for key, value in p.items():
            if key not in known:
                return False
            want = known[key]
            if want is not None and (type(value) is not type(want) or value != want):
                return False
        if kind == "pull_request":
            if any(k not in p for k in ("required_approving_review_count", "require_code_owner_review",
                                        "require_last_push_approval")):
                return False
            methods = p.get("allowed_merge_methods")
            if methods is not None:
                if not isinstance(methods, list) or not all(m in self._METHODS for m in methods):
                    return False
                allowed = frozenset(methods)
                self._rule_methods = allowed if self._rule_methods is None else self._rule_methods & allowed
        return True

    def _contents(self, path: str, ref: str) -> dict | None:
        r = self._gh.call("GET", self._gh.repo_path("/contents/" + quote(path)), params={"ref": ref})
        if r.status == 404:
            return None
        self._raise_for(r, "contents")
        if not isinstance(r.data, dict) or r.data.get("type") != "file":
            return {"type": "other"}
        return r.data

    def _merged_in_base(self, item: Outgoing, base_branch: str, path: str, mark: str):
        """Файл статьи или соседнее имя уже в ветке по умолчанию. Свой слитый (метка в истории пути): (merged, номер PR,
        blob). Чужой: slug_taken. Нет: None."""
        for candidate in self._fmt.neighbors(item.slug):
            current = self._contents(candidate, base_branch)
            if current is None:
                continue
            if candidate != path or current.get("type") != "file":
                raise Rejected("repo: slug_taken")
            hist = self._gh.call("GET", self._gh.repo_path("/commits"),
                                 params={"path": path, "sha": base_branch, "per_page": MAX_PR_COMMITS})
            self._raise_for(hist, "history")
            ours = [c for c in (hist.data if isinstance(hist.data, list) else []) if _has_mark(c, mark)]
            if not ours:
                raise Rejected("repo: slug_taken")
            pulls = self._gh.call("GET", self._gh.repo_path("/commits/%s/pulls" % ours[0].get("sha", "")))
            self._raise_for(pulls, "commit_pulls")
            for pr in pulls.data if isinstance(pulls.data, list) else []:
                if isinstance(pr, dict) and pr.get("merged_at") and isinstance(pr.get("number"), int):
                    return (PR_MERGED, pr["number"], self._our_blob(pr["number"], path, mark))
            raise Rejected("repo: slug_taken_own_without_pr")
        return None

    def _address_free(self, item: Outgoing) -> None:
        """Перед первым PR раунда адрес статьи на сайте должен отвечать 404 или 410: иначе его уже отдает другая страница."""
        if self._live is None:
            return
        try:
            result = self._live(self._fmt.page_url(item.slug))
        except Exception:  # noqa: BLE001 - проверка не прошла: занять адрес нельзя, попробуем позже
            result = LIVE_UNKNOWN
        if result == LIVE_FREE:
            return
        if result == LIVE_UNKNOWN:  # сайт не ответил или ответил не 200 и не 404: не занято и не свободно, ждем
            raise NotSent("repo: адрес статьи не проверен (сайт не ответил)", retry_after=ADDRESS_RETRY)
        if result == LIVE_REDIRECT:  # без заголовка mismatch значит только переход на другую страницу
            raise Rejected("repo: slug_taken (адрес перенаправляет на другую страницу, например главную: сайт не "
                           "отвечает 404 на несуществующий адрес)")
        # 200 по адресу новой статьи: там уже есть страница или сайт отвечает 200 на любой адрес (тогда живая проверка
        # «нет страницы» у него невозможна); решает человек, оповещение называет причину
        raise Rejected("repo: slug_taken (адрес уже отвечает 200: страница есть или сайт отвечает 200 на любой адрес)")

    def _branch_exists(self, branch: str) -> bool:
        r = self._gh.call("GET", self._gh.repo_path("/git/ref/heads/" + _segments(branch)))
        if r.status == 404:
            return False
        self._raise_for(r, "branch")
        return True

    def _ensure_branch(self, branch: str, base_branch: str, base_sha: str, path: str, mark: str) -> None:
        if not self._branch_exists(branch):
            c = self._gh.call("POST", self._gh.repo_path("/git/refs"),
                              body={"ref": "refs/heads/" + branch, "sha": base_sha})
            if c.status == 201:
                return
            if c.status == 422:
                if not self._branch_exists(branch):  # ветки нет, а создать нельзя: конфликт имен ссылок (ветка echo)
                    raise Rejected("repo: branch_namespace")
            else:
                self._raise_for(c, "branch")
                return
        self._branch_ours(branch, base_branch, path, mark)

    def _branch_ours(self, branch: str, base_branch: str, path: str, mark: str) -> None:
        """Ветка годится, если сверх базы в ней только наши коммиты (метка) и они меняют ровно наш путь."""
        r = self._gh.call("GET", self._gh.repo_path("/compare/%s...%s" % (_segments(base_branch), _segments(branch))))
        self._raise_for(r, "compare")
        if not isinstance(r.data, dict):
            raise Rejected("repo: сравнение веток не читается")
        ahead = r.data.get("ahead_by")
        if ahead == 0:
            return
        commits = r.data.get("commits") or []
        files = [f.get("filename") for f in (r.data.get("files") or []) if isinstance(f, dict)]
        if not isinstance(ahead, int) or ahead > MAX_PR_COMMITS or len(commits) != ahead \
                or not all(_has_mark(cm, mark) for cm in commits) or files != [path]:
            raise Rejected("repo: branch_conflict")

    def _ensure_file(self, item: Outgoing, branch: str, path: str, data: bytes, mark: str) -> None:
        self._put_file("Статья: %s" % _one_line(item.title)[:200], branch, path, data, mark)

    def _put_file(self, message: str, branch: str, path: str, data: bytes, mark: str, before: str | None = None) -> None:
        """before: версия файла, поверх которой можно писать (правка страницы); другая: branch_conflict."""
        current = self._contents(path, branch)
        if current is not None and current.get("type") != "file":
            raise Rejected("repo: путь статьи занят не файлом")
        if current is not None and current.get("sha") == blob_sha(data):
            return
        if before is not None and (current is None or current.get("sha") != before):
            raise Rejected("repo: branch_conflict")
        body = {"message": "%s\n\n%s\n" % (message, mark_line(mark)),
                "content": base64.b64encode(data).decode("ascii"), "branch": branch}
        if current is not None:
            body["sha"] = current.get("sha")
        r = self._gh.call("PUT", self._gh.repo_path("/contents/" + quote(path)), body=body)
        self._raise_for(r, "write")

    def _open_pr(self, item: Outgoing, branch: str, base_branch: str, path: str, mark: str) -> int:
        title = _one_line(item.title)[:200]
        body = ("Echo AI предлагает статью «%s».\n\n"
                "Файл: `%s`. Адрес после выкладки сайта: %s\n\n"
                "Слейте PR, если статья подходит. Если нет, закройте PR без слияния: Echo AI не будет публиковать ее "
                "повторно без решения человека. Поля в начале файла проверит сборка сайта: если она упала, напишите "
                "нам.\n\n%s\n" % (title, path, self._fmt.page_url(item.slug), mark_line(mark)))
        return self._create_pr("Статья: %s" % title, body, branch, base_branch, path, mark)

    def _create_pr(self, title: str, body: str, branch: str, base_branch: str, path: str, mark: str) -> int:
        r = self._gh.call("POST", self._gh.repo_path("/pulls"),
                          body={"title": title, "head": branch, "base": base_branch, "body": body,
                                "maintainer_can_modify": True})
        if r.status == 201 and isinstance(r.data, dict) and isinstance(r.data.get("number"), int):
            return r.data["number"]
        if r.status == 422:  # PR из этой ветки уже есть (параллельный вызов) или изменений нет
            found = self._find_pr(branch, path, mark)
            if found is not None and found[0] == PR_OPEN:
                return found[1]
            raise Rejected("repo: pr_unprocessable")
        if r.status >= 500:
            raise _Transport(sent=True)
        self._raise_for(r, "pr")
        raise Unknown("repo: неразобранный ответ при создании PR")

    # ---------- поиск своего PR ----------
    def _find_pr(self, branch: str, path: str, mark: str):
        """(open|merged|closed, номер, blob) своего PR из ветки раунда или None. Открытый важнее слитого, слитый важнее
        закрытого. PR из ветки раунда, который не наш (нет метки или меняет не только наш путь): branch_conflict."""
        owner = self._repo.split("/")[0]
        r = self._gh.call("GET", self._gh.repo_path("/pulls"),
                          params={"head": "%s:%s" % (owner, branch), "state": "all", "per_page": 20})
        self._raise_for(r, "pulls")
        if not isinstance(r.data, list):
            raise Rejected("repo: список PR не читается")
        best = None
        rank = {PR_OPEN: 0, PR_MERGED: 1, PR_CLOSED: 2}
        for pr in r.data:
            if not isinstance(pr, dict) or not isinstance(pr.get("number"), int):
                continue
            head = pr.get("head") or {}
            if head.get("ref") != branch or ((head.get("repo") or {}).get("full_name") or "").lower() != self._repo.lower():
                continue
            if not self._pr_ours(pr["number"], path, mark):
                raise Rejected("repo: branch_conflict")
            state = _pr_state(pr)
            if best is None or rank[state] < rank[best[0]]:
                best = (state, pr["number"])
        if best is None:
            return None
        return best + (self._our_blob(best[1], path, mark),)

    def _pr_commits(self, number: int) -> list:
        r = self._gh.call("GET", self._gh.repo_path("/pulls/%d/commits" % number), params={"per_page": MAX_PR_COMMITS})
        self._raise_for(r, "pr_commits")
        return r.data if isinstance(r.data, list) else []

    def _pr_files(self, number: int) -> list[str]:
        r = self._gh.call("GET", self._gh.repo_path("/pulls/%d/files" % number), params={"per_page": 30})
        self._raise_for(r, "pr_files")
        return [f.get("filename") for f in (r.data if isinstance(r.data, list) else []) if isinstance(f, dict)]

    def _pr_ours(self, number: int, path: str, mark: str) -> bool:
        return any(_has_mark(cm, mark) for cm in self._pr_commits(number)) and self._pr_files(number) == [path]

    def _our_blob(self, number: int, path: str, mark: str) -> str:
        """blob SHA файла статьи в последнем нашем коммите PR (правки владельца после него не учитываются)."""
        ours = [cm for cm in self._pr_commits(number) if _has_mark(cm, mark)]
        if not ours or not isinstance(ours[-1].get("sha"), str):
            return ""
        r = self._gh.call("GET", self._gh.repo_path("/commits/%s" % ours[-1]["sha"]))
        self._raise_for(r, "commit")
        for f in (r.data.get("files") or []) if isinstance(r.data, dict) else []:
            if isinstance(f, dict) and f.get("filename") == path and isinstance(f.get("sha"), str):
                return f["sha"]
        return ""

    # ---------- сверка и слежение ----------
    def reconcile(self, item: Outgoing, *, attempt_started_at, now) -> Reconciled:
        """Только чтение. Свой PR открыт или слит: found с awaiting; закрыт или чужой: ambiguous; нет: not_found."""
        mark = mark_for(self._secret, item.key, item.repo_round)
        branch = branch_for(item.slug, item.repo_round)
        path = self._fmt.path(item.slug)
        self._gh.restart_budget()
        try:
            found = self._find_pr(branch, path, mark)
            if found is None:
                base_branch, _ = self._base()
                found = self._merged_in_base(item, base_branch, path, mark)
        except (_Transport, _Limited):
            raise ReconcileError("repo: сверка не удалась (сеть)") from None
        except AccessProblem as e:
            # как у follow и merge: доступ клиента в needs_action (охрана репозитория продукта, перенос, отзыв ключа;
            # приемка «сломай» PR 944, п. 1), строка остается неясной до решения человека
            self._access_problem(e.reason)
            return Reconciled(AMBIGUOUS, detail=str(e)[:200])
        except Rejected as e:
            return Reconciled(AMBIGUOUS, detail=str(e)[:200])
        if found is None:
            return Reconciled(NOT_FOUND)
        if found[0] == PR_CLOSED:
            return Reconciled(AMBIGUOUS, detail="repo: pr_closed")
        return Reconciled(FOUND, Published(str(found[1]), self._fmt.page_url(item.slug), AWAITING,
                                           revision=found[2] or ""))

    def follow(self, item: Outgoing, external_id: str) -> FollowResult:
        """Состояние своего PR по номеру из строки публикации. Сбой или PR под этим номером не из ветки раунда:
        ReconcileError (строка остается, решает счетчик сбоев)."""
        if not re.fullmatch(r"[1-9][0-9]{0,9}", external_id or ""):
            raise ReconcileError("repo: номер PR в строке не годится")
        if not _slug_ok(item.slug):
            raise ReconcileError("repo: slug")
        path = self._fmt.path(item.slug)
        self._gh.restart_budget()
        try:
            r = self._gh.call("GET", self._gh.repo_path("/pulls/%s" % external_id))
            if r.status in MOVED or r.status in (401, 403, 404):
                reason = "repo_moved" if r.status in MOVED else ("token_invalid" if r.status == 401 else "forbidden")
                self._access_problem(reason)
                raise ReconcileError("repo: PR не читается (%d)" % r.status)
            if r.status != 200 or not isinstance(r.data, dict):
                raise ReconcileError("repo: PR не читается (%d)" % r.status)
            head = r.data.get("head") or {}
            if head.get("ref") != branch_for(item.slug, item.repo_round):
                raise ReconcileError("repo: PR под этим номером из другой ветки")
            state = _pr_state(r.data)
            if state != PR_MERGED:
                return FollowResult(state)
            base_ref = (r.data.get("base") or {}).get("ref")
            files_ok = self._pr_files(int(external_id)) == [path]
            current = self._contents(path, base_ref) if isinstance(base_ref, str) else None
            blob = current.get("sha") if current and current.get("type") == "file" else None
            title, fragment = self._read_back(current)
            return FollowResult(state, _parse_time(r.data.get("merged_at")), files_ok, blob, title, fragment, path)
        except (_Transport, _Limited):
            raise ReconcileError("repo: GitHub недоступен") from None
        except AccessProblem as e:
            self._access_problem(e.reason)
            raise ReconcileError("repo: доступ (%s)" % e.reason) from None
        except Rejected as e:
            raise ReconcileError(str(e)[:200]) from None

    def _read_back(self, current: dict | None) -> tuple[str, str]:
        """Заголовок и фрагмент из слитого файла (ответ contents несет base64 для файлов до 1 МБ). Нет: пустые."""
        if not current or current.get("type") != "file" or current.get("encoding") != "base64":
            return "", ""
        try:
            data = base64.b64decode(str(current.get("content") or ""), validate=False)
        except (ValueError, TypeError):
            return "", ""
        if not data or len(data) > MAX_FILE_BYTES:
            return "", ""
        title, body = self._fmt.read_back(data)
        return title[:300], live_page.fragment_of(self._fmt.body_html(body))

    # ---------- ответы ----------
    @staticmethod
    def _raise_for(r: _Resp, where: str) -> None:
        if 200 <= r.status < 300:
            return
        if r.status in MOVED:
            raise AccessProblem("repo_moved", where)
        if r.status == 401:
            raise AccessProblem("token_invalid", where)
        if r.status in (403, 404):
            raise AccessProblem("forbidden", where)
        if r.status == 409:
            raise Rejected("repo: conflict (%s)" % where)  # пустой репозиторий или конфликт sha файла
        if r.status >= 500:
            raise _Transport(sent=True)
        raise Rejected("repo: GitHub %d (%s)" % (r.status, where))


def _slug_ok(slug: str) -> bool:
    return isinstance(slug, str) and len(slug) <= MAX_SLUG and re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", slug) is not None


def _segments(ref: str) -> str:
    """Имя ветки в пути API: каждая часть кодируется отдельно, косые черты остаются разделителями."""
    return "/".join(quote(part, safe="") for part in ref.split("/"))


def _pr_state(pr: dict) -> str:
    if pr.get("merged_at"):
        return PR_MERGED
    return PR_OPEN if pr.get("state") == "open" else PR_CLOSED


def _has_mark(commit, mark: str) -> bool:
    msg = ((commit or {}).get("commit") or {}).get("message") if isinstance(commit, dict) else None
    return isinstance(msg, str) and mark_line(mark) in [line.strip() for line in msg.splitlines()]


def _one_line(value: str) -> str:
    return " ".join((value or "").split())


def _day(value: str) -> datetime:
    try:
        return datetime.fromisoformat(value).replace(tzinfo=UTC)
    except (TypeError, ValueError):
        return datetime.now(UTC)
