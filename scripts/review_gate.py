#!/usr/bin/env python3
"""Ворота приемки (Issue #729, решение 164, docs/REVIEW-TIERS.md раздел 8).

Читает комментарии PR в строгом формате вердикта (docs/COORDINATION.md §3) и ставит на head SHA PR проверку
«Приемка» (check run): зеленая, когда на этом SHA набраны вердикты по уровню приемки. Ничего не сливает и не
читает код PR: только API GitHub (комментарии, список файлов, коммиты). Запускается из .github/workflows/review-gate.yml
по событиям workflow_run (CI PR завершен) и issue_comment, определение workflow берется из main, не из PR.

Что это и чем не является. Ворота проверяют форму: на текущем head есть вердикты нужных ролей от разных сессий,
сессии не из сессий автора, нет более нового отрицательного вердикта, уровень не ниже, чем следует из путей файлов.
Ворота не доказывают независимость: все комментарии пишет одна учетная запись, как и раньше. Они убирают ручную
сверку правил У1-У7 и случайные ошибки (вердикт на старом SHA, одна роль из двух), а не злонамеренного участника.

Запуск: python3 -I scripts/review_gate.py (окружение Actions: GITHUB_TOKEN, GITHUB_REPOSITORY, GITHUB_EVENT_NAME,
GITHUB_EVENT_PATH, GITHUB_RUN_ID, GITHUB_SERVER_URL; для ручного запуска вход pr в INPUT_PR).
Код 0: расчет выполнен (результат в check run, красная проверка это тоже успешный расчет), 1: сбой расчета.
"""
from __future__ import annotations

import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field

CHECK_NAME = "Приемка"
ACTIONS_APP_ID = 15368  # приложение GitHub Actions: так записан источник обязательных проверок в ruleset main
# Кто может писать вердикты. До отдельной учетной записи агентов (docs/DEPLOY-SECURITY.md, раздел Б) это владелец
# репозитория, под ним работают и агенты. Комментарий чужого пользователя публичного репозитория не засчитывается.
TRUSTED_LOGINS = frozenset({"bogdan0dzuba"})
TRUSTED_ASSOCIATIONS = frozenset({"OWNER", "MEMBER", "COLLABORATOR"})
# Комментарии агентов приходят от имени пользователя через приложение GitHub «Claude» (user-to-server); отметка
# performed_via_github_app у них slug=claude (проверено на PR 685). Комментарий другого приложения не засчитывается.
TRUSTED_APP_SLUGS = frozenset({"claude"})
ROLES = ("сломай", "документы")
CARRY_ROLE = "координатор"  # перенос вердиктов на head, где изменился только номер решения (У4, раздел 8.5)
LEVELS = ("легкий", "средний", "полный")
RANK = {name: i for i, name in enumerate(LEVELS)}
APPROVED, CHANGES, INCOMPLETE = "APPROVED", "CHANGES REQUESTED", "INCOMPLETE"
MAX_CARRY_DEPTH = 4
MAX_CARRY_FILES = 100
MAX_PAGES = 30

SHA = r"[0-9a-fA-F]{40}"
HEADER = re.compile(
    r"^Проверка(?: (\d+) из (\d+))? \| head (" + SHA + r")(?: \| уровень: (легкий|средний|полный))?"
    r" \| роль: «(сломай|документы|документы и решения|координатор)» \| вердикт: (APPROVED|CHANGES REQUESTED|INCOMPLETE)[ \t]*$"
)
SESSION_LINE = re.compile(r"^session=(session_[0-9A-Za-z]{8,})(?![0-9A-Za-z])")
CARRY_LINE = re.compile(r"^перенос=(" + SHA + r")[ \t]*$")
NUMBER_LINE = re.compile(r"^номер=(\d{3})->(\d{3})[ \t]*$")
SESSION_URL = re.compile(r"claude\.ai/code/(session_[0-9A-Za-z]{8,})")

# Путь -> нижняя граница уровня (REVIEW-TIERS раздел 2). Граница только повышает уровень: легкий и средний уровень
# по существу изменения назначает автор и подтверждает приемщик, пути этого не знают. Любой путь вне перечней: полный.
FULL_FILES = frozenset({
    "AGENTS.md", "CLAUDE.md", "docs/COORDINATOR.md", "docs/COORDINATION.md", "docs/REVIEW-TIERS.md",
    "docs/DEPLOY-SECURITY.md", "app/pyproject.toml", "app/requirements.in", "app/requirements.lock",
})
FULL_PREFIXES = (".github/", "ops/", "scripts/", "app/migrations/", "docs/security/", "deploy-gate/")
FULL_BASENAMES = frozenset({"conftest.py", "package.json", "package-lock.json", "requirements.txt"})
MEDIUM_PREFIXES = ("app/", "web/", "content/", "site/")
LIGHT_PREFIXES = ("docs/", "web/src/")


def _t(value: str) -> str:
    return value.replace("Z", "+00:00")


def path_floor(path: str) -> str:
    """Нижняя граница уровня для одного пути."""
    if not path or path.startswith("/") or ".." in path.split("/"):
        return "полный"
    base = path.rsplit("/", 1)[-1]
    if path in FULL_FILES or base in FULL_BASENAMES or path.startswith(FULL_PREFIXES):
        return "полный"
    if path.startswith(LIGHT_PREFIXES) or ("/" not in path and path.endswith(".md")):
        return "легкий"
    if path.startswith(MEDIUM_PREFIXES):
        return "средний"
    return "полный"


def floor_level(paths: list[str]) -> str:
    """Нижняя граница по всем файлам PR; пустой список (список файлов не получен) это полный."""
    if not paths:
        return "полный"
    return max((path_floor(p) for p in paths), key=RANK.__getitem__)


_LEVEL_WORDS = {
    "легкий": "легкий", "легкая": "легкий", "легкого": "легкий", "облегченный": "легкий", "облегченного": "легкий",
    "средний": "средний", "средняя": "средний", "среднего": "средний",
    "полный": "полный", "полная": "полный", "полного": "полный",
}


def _levels_in(text: str) -> set[str]:
    return {_LEVEL_WORDS[w] for w in re.findall(r"[а-я]+", text.lower()) if w in _LEVEL_WORDS}


def body_level(body: str | None) -> str:
    """Уровень из строки «Уровень приемки» описания PR (в той же строке или в первой непустой следующей). Нет строки,
    два уровня сразу (шаблон «легкий / средний / полный») или непонятно: полный. Первое упоминание решает."""
    lines = (body or "").replace("\r", "").split("\n")
    for i, line in enumerate(lines):
        pos = line.lower().find("уровень приемки")
        if pos < 0:
            continue
        rest = line[pos + len("уровень приемки"):]
        if not _levels_in(rest):
            rest = next((x for x in lines[i + 1:i + 6] if x.strip()), "")
        found = _levels_in(rest)
        return next(iter(found)) if len(found) == 1 else "полный"
    return "полный"


@dataclass(frozen=True)
class Verdict:
    cid: int
    time: str  # время содержания комментария: updated_at (правка меняет время, порядок идет по нему)
    head: str
    role: str
    verdict: str
    level: str | None
    session: str | None
    carry_from: str | None = None
    number: tuple[int, int] | None = None

    @property
    def order(self) -> tuple:
        # при равном времени отрицательный вердикт считается более поздним
        return (self.time, 1 if self.verdict == CHANGES else 0, self.cid)


def is_trusted(comment: dict) -> bool:
    """Автор комментария: доверенная учетная запись (логин и связь с репозиторием), пользователь, не чужое приложение."""
    user = comment.get("user") or {}
    app = comment.get("performed_via_github_app")
    return (user.get("login") in TRUSTED_LOGINS and comment.get("author_association") in TRUSTED_ASSOCIATIONS
            and user.get("type") in (None, "User") and (app is None or app.get("slug") in TRUSTED_APP_SLUGS))


NEAR_MISS = re.compile(r"(?i)\bhead\b.*\b(APPROVED|CHANGES REQUESTED|INCOMPLETE|ПРИНЯТО)\b|\b(APPROVED|CHANGES REQUESTED|INCOMPLETE)\b.*\bhead\b")


def parse_verdict(comment: dict) -> Verdict | None:
    """Вердикт из комментария или None. Только первая строка по строгому шаблону (цитата `> Проверка` не подходит),
    только доверенный автор."""
    if not is_trusted(comment):
        return None
    body = comment.get("body") or ""
    lines = body.replace("\r", "").split("\n")
    m = HEADER.match(lines[0])
    if not m:
        return None
    session = carry = number = None
    for line in lines[1:12]:
        if not line.strip():
            break
        if (s := SESSION_LINE.match(line)) and session is None:
            session = s.group(1)
        elif (c := CARRY_LINE.match(line)) and carry is None:
            carry = c.group(1).lower()
        elif (n := NUMBER_LINE.match(line)) and number is None:
            number = (int(n.group(1)), int(n.group(2)))
    return Verdict(
        cid=int(comment["id"]), time=_t(str(comment.get("updated_at") or comment.get("created_at") or "")),
        head=m.group(3).lower(), role="документы" if m.group(5) == "документы и решения" else m.group(5), verdict=m.group(6), level=m.group(4), session=session,
        carry_from=carry, number=number,
    )


def author_sessions(pr: dict, commits: list[dict]) -> set[str]:
    """Сессии автора: ссылки claude.ai/code/session_... в описании PR и в сообщениях его коммитов (трейлер Claude-Session).
    Упоминание чужой сессии в тексте без такой ссылки автором ее не делает."""
    texts = [pr.get("body") or ""] + [((c.get("commit") or {}).get("message") or "") for c in commits]
    return {s for t in texts for s in SESSION_URL.findall(t)}


# ---------------------------------------------------------------- API

class ApiError(Exception):
    pass


class Api:
    def __init__(self, token: str, base: str = "https://api.github.com", repo: str = ""):
        self.token, self.base, self.repo = token, base.rstrip("/"), repo

    def request(self, method: str, path: str, params: dict | None = None, body: dict | None = None):
        url = self.base + path + ("?" + urllib.parse.urlencode(params) if params else "")
        data = json.dumps(body).encode() if body is not None else None
        last: Exception | None = None
        for attempt in range(4):
            req = urllib.request.Request(url, data=data, method=method, headers={
                "Authorization": "Bearer " + self.token, "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": "2022-11-28", "User-Agent": "echo-review-gate",
                **({"Content-Type": "application/json"} if data is not None else {}),
            })
            try:
                with urllib.request.urlopen(req, timeout=30) as resp:
                    raw = resp.read()
                    return (json.loads(raw) if raw else None), resp.headers
            except urllib.error.HTTPError as e:
                if e.code < 500 and e.code != 429:
                    raise ApiError("%s %s: HTTP %d" % (method, path, e.code)) from None
                last = ApiError("%s %s: HTTP %d" % (method, path, e.code))
            except (urllib.error.URLError, TimeoutError, OSError) as e:
                last = ApiError("%s %s: %s" % (method, path, type(e).__name__))
            time.sleep(2 ** attempt)
        raise last or ApiError("%s %s" % (method, path))

    def get(self, path: str, params: dict | None = None):
        return self.request("GET", path, params)[0]

    def pages(self, path: str, params: dict | None = None, key: str | None = None) -> list:
        """Все страницы списка (по 100). key: поле с массивом в ответе-объекте. Больше MAX_PAGES страниц это ошибка:
        обрезанный список вердиктов или файлов недопустим."""
        out: list = []
        for page in range(1, MAX_PAGES + 1):
            data = self.get(path, {**(params or {}), "per_page": 100, "page": page})
            chunk = data[key] if key else data
            out.extend(chunk)
            if len(chunk) < 100:
                return out
        raise ApiError("%s: больше %d страниц" % (path, MAX_PAGES))

    def post(self, path: str, body: dict):
        return self.request("POST", path, body=body)[0]

    def patch(self, path: str, body: dict):
        return self.request("PATCH", path, body=body)[0]


# ---------------------------------------------------------------- расчет

@dataclass
class Result:
    state: str  # success | failure | pending
    title: str
    lines: list[str] = field(default_factory=list)


@dataclass
class Role:
    verdict: str  # APPROVED или CHANGES REQUESTED: последний решающий вердикт роли
    session: str | None
    order: tuple
    via: str  # "прямой" или «перенос с <sha7>»


class Gate:
    """Расчет по данным одного PR. Данные берутся один раз; запросы сравнения для переноса идут через api."""

    def __init__(self, api: Api, pr: dict, files: list[dict], commits: list[dict], comments: list[dict]):
        self.api, self.pr = api, pr
        self.head = pr["head"]["sha"].lower()
        self.paths = sorted({p for f in files for p in (f.get("filename"), f.get("previous_filename")) if p})
        # API отдает не больше 3000 файлов: если список короче числа файлов PR, часть путей не видна, уровень полный
        self.files_complete = len(files) == pr.get("changed_files", len(files))
        self.commit_shas = {c["sha"].lower() for c in commits}
        self.author = author_sessions(pr, commits)
        verdicts = [v for v in (parse_verdict(c) for c in comments) if v]
        self.notes: list[str] = []
        near = [c["id"] for c in comments if is_trusted(c) and parse_verdict(c) is None
                and NEAR_MISS.search((c.get("body") or "").split("\n", 1)[0][:400])]
        if near:
            self.notes.append("похожи на вердикт, но первая строка не по шаблону COORDINATION §3 (полный SHA, роль, вердикт), "
                              "не засчитаны: комментарии %s" % ", ".join(str(i) for i in near[-5:]))
        self.verdicts = []
        for v in verdicts:
            if not v.session:
                self.notes.append("вердикт %d без session=: не засчитан" % v.cid)
            elif v.session in self.author:
                self.notes.append("вердикт %d от сессии автора PR: не засчитан (самоприемка запрещена)" % v.cid)
            else:
                self.verdicts.append(v)

    # --- уровень
    def level(self) -> tuple[str, list[str]]:
        floor = floor_level(self.paths) if self.files_complete else "полный"
        declared = body_level(self.pr.get("body"))
        raised = [v.level for v in self.verdicts if v.head == self.head and v.level]
        level = max([floor, declared] + raised, key=RANK.__getitem__)
        info = ["уровень «%s» (по путям файлов не ниже «%s»%s, в описании PR «%s»%s)" % (
            level, floor, "" if self.files_complete else ": список файлов неполон", declared,
            ", приемщики: " + ", ".join(sorted(set(raised))) if raised else "")]
        return level, info

    # --- роли на SHA
    def roles_at(self, sha: str, depth: int = 0) -> dict[str, Role]:
        events: dict[str, list[Role]] = {r: [] for r in ROLES}
        for v in self.verdicts:
            if v.head == sha and v.role in ROLES and v.verdict in (APPROVED, CHANGES):
                events[v.role].append(Role(v.verdict, v.session, v.order, "прямой"))
        if depth < MAX_CARRY_DEPTH:
            for v in self.verdicts:
                if v.head == sha and v.role == CARRY_ROLE and v.verdict == APPROVED and v.carry_from and v.number:
                    why = self.carry_error(v.carry_from, sha, v.number)
                    if why:
                        self.notes.append("перенос %d не принят: %s" % (v.cid, why))
                        continue
                    for role, base in self.roles_at(v.carry_from, depth + 1).items():
                        if base.verdict == APPROVED:
                            events[role].append(Role(APPROVED, base.session, (v.time, 0, v.cid),
                                                     "перенос с %s" % v.carry_from[:7]))
        return {r: max(e, key=lambda x: x.order) for r, e in events.items() if e}

    # --- перенос вердиктов (У4, REVIEW-TIERS раздел 6): новый head это один коммит поверх прежнего, только номер решения
    def carry_error(self, old: str, new: str, number: tuple[int, int]) -> str | None:
        """Причина отказа в переносе или None. Условия У4: один коммит без слияния поверх принятого SHA, только
        измененные документы .md, в каждой измененной строке заменено только число OLD на NEW (строка о решении)."""
        a, b = number
        if old not in self.commit_shas or new not in self.commit_shas or old == new:
            return "перенос не между коммитами этого PR"
        if not (100 <= a <= 999 and 100 <= b <= 999 and a != b):
            return "номер решения должен быть трехзначным и разным"
        try:
            commit = self.api.get("/repos/%s/commits/%s" % (self.api.repo, new))
            if [p["sha"].lower() for p in commit.get("parents", [])] != [old]:
                return "head не единственный коммит поверх прежнего head (слияние main проверяет сессия приемки)"
            files = self.api.pages("/repos/%s/compare/%s...%s" % (self.api.repo, old, new), key="files")
        except (ApiError, KeyError, TypeError) as e:
            return "данные коммита не получены: %s" % type(e).__name__
        if not files or len(files) > MAX_CARRY_FILES:
            return "файлов 0 или больше %d" % MAX_CARRY_FILES
        pat = re.compile(r"(?<![0-9A-Za-z_])%d(?![0-9A-Za-z_])" % a)
        for f in files:
            name = f.get("filename", "")
            if f.get("status") != "modified" or "patch" not in f or f.get("previous_filename"):
                return "%s: не просто измененный файл с patch" % name
            if not (name.endswith(".md") and (name.startswith("docs/") or "/" not in name)):
                return "%s: не документ .md" % name
            lines = f["patch"].split("\n")
            gone = [x[1:] for x in lines if x.startswith("-")]
            came = [x[1:] for x in lines if x.startswith("+")]
            if len(gone) != len(came) or not gone:
                return "%s: добавлены или удалены строки" % name
            for was, now in zip(gone, came):
                if not pat.search(was) or pat.sub(str(b), was) != now:
                    return "%s: изменилось не только число %d -> %d" % (name, a, b)
                if not (name == "docs/DECISIONS.md" or "решени" in was.lower()):
                    return "%s: число вне строки о решении" % name
        return None

    # --- итог
    def evaluate(self) -> Result:
        level, info = self.level()
        roles = self.roles_at(self.head)
        lines = list(info)
        for r in ROLES:
            x = roles.get(r)
            lines.append("роль «%s»: %s" % (r, "нет вердикта на этом head" if not x else "%s (%s, %s)" % (
                x.verdict, x.session, x.via)))
        negative = [r for r in ROLES if r in roles and roles[r].verdict == CHANGES]
        approved = {r: roles[r] for r in ROLES if r in roles and roles[r].verdict == APPROVED}
        lines.extend(self.notes)
        if negative:
            return Result("failure", "есть CHANGES REQUESTED: роль «%s»" % "», «".join(negative), lines)
        if level == "легкий":
            ok, need = bool(approved), "нужен один APPROVED (любая роль) на head %s" % self.head[:7]
        elif level == "средний":
            ok, need = len(approved) == 2, "нужны APPROVED ролей «сломай» и «документы» (допустима одна сессия) на head %s" % self.head[:7]
        else:
            ok = len(approved) == 2 and len({x.session for x in approved.values()}) == 2
            need = "нужны APPROVED ролей «сломай» и «документы» от двух разных сессий на head %s" % self.head[:7]
        if ok:
            return Result("success", "приемка набрана: уровень «%s»" % level, lines)
        return Result("pending", "ждет приемки: " + need, lines)


# ---------------------------------------------------------------- отчет в check run

class Reporter:
    def __init__(self, api: Api, run_url: str):
        self.api, self.run_url = api, run_url

    def _body(self, sha, **kw):
        return {"name": CHECK_NAME, "head_sha": sha, "details_url": self.run_url, **kw}

    def begin(self, sha: str) -> int:
        """Сначала проверка in_progress: любая позже сорвавшаяся запись не оставит старый зеленый результат. Завершенную
        проверку обратно в in_progress API не переводит (патч молча игнорируется, проверено), поэтому после завершенной
        создается новая (последней считается созданная позже: filter=latest); незавершенная переиспользуется."""
        found = self.api.get("/repos/%s/commits/%s/check-runs" % (self.api.repo, sha), {
            "check_name": CHECK_NAME, "filter": "latest", "app_id": ACTIONS_APP_ID}) or {}
        for r in found.get("check_runs", []):
            if r.get("name") == CHECK_NAME and r.get("status") == "in_progress" and (r.get("app") or {}).get("id") == ACTIONS_APP_ID:
                return int(r["id"])
        run = self.api.post("/repos/%s/check-runs" % self.api.repo, self._body(
            sha, status="in_progress", output={"title": "пересчет", "summary": "Ворота приемки пересчитывают вердикты."}))
        return int(run["id"])

    def finish(self, run_id: int, res: Result) -> None:
        summary = "\n".join("- " + x for x in res.lines)[:60000]
        summary += ("\n\nВорота проверяют форму вердиктов, а не независимость: все комментарии пишет одна учетная"
                    " запись (docs/REVIEW-TIERS.md, раздел 8).")
        out = {"title": res.title[:250], "summary": summary}
        if res.state == "pending":
            self.api.patch("/repos/%s/check-runs/%d" % (self.api.repo, run_id), {"status": "in_progress", "output": out})
        else:
            self.api.patch("/repos/%s/check-runs/%d" % (self.api.repo, run_id), {
                "status": "completed", "conclusion": res.state, "output": out})


def evaluate_pr(api: Api, number: int, default_branch: str, reporter: Reporter) -> str:
    """Один PR: пересчитать и записать. Возвращает строку для журнала."""
    pr = api.get("/repos/%s/pulls/%d" % (api.repo, number))
    if pr["state"] != "open" or pr["base"]["ref"] != default_branch:
        return "PR %d: не открыт или база не %s, пропуск" % (number, default_branch)
    head = pr["head"]["sha"].lower()
    run_id = reporter.begin(head)
    try:
        files = api.pages("/repos/%s/pulls/%d/files" % (api.repo, number))
        commits = api.pages("/repos/%s/pulls/%d/commits" % (api.repo, number))
        comments = api.pages("/repos/%s/issues/%d/comments" % (api.repo, number))
        res = Gate(api, pr, files, commits, comments).evaluate()
        if pr.get("draft"):  # слияние черновика невозможно и без ворот; пометка снимается пересчетом после готовности
            res.lines.append("PR в черновике: слияние невозможно, пока он не помечен готовым")
        again = api.get("/repos/%s/pulls/%d" % (api.repo, number))
        if again["head"]["sha"].lower() != head:
            return "PR %d: head сменился во время расчета, результат %s для %s не записан" % (number, res.state, head[:7])
        reporter.finish(run_id, res)
        return "PR %d head %s: %s, %s" % (number, head[:7], res.state, res.title)
    except Exception as e:  # любой сбой: красная проверка, а не старый зеленый результат
        try:
            reporter.finish(run_id, Result("failure", "сбой расчета ворот: %s" % type(e).__name__, [
                "расчет не выполнен, повторите комментарием или запуском workflow «Ворота приемки»"]))
        except Exception:
            pass
        raise


def target_prs(api: Api, event_name: str, event: dict, default_branch: str, manual: str) -> list[int]:
    if event_name == "issue_comment":
        issue = event.get("issue") or {}
        return [int(issue["number"])] if issue.get("pull_request") is not None else []
    if event_name == "workflow_run":
        run = event.get("workflow_run") or {}
        sha = str(run.get("head_sha", "")).lower()
        if run.get("event") != "pull_request" or not re.fullmatch(SHA, sha):
            return []
        prs = api.get("/repos/%s/commits/%s/pulls" % (api.repo, sha)) or []
        return [p["number"] for p in prs if p.get("state") == "open" and p["head"]["sha"].lower() == sha
                and p["base"]["ref"] == default_branch]
    if event_name == "workflow_dispatch":
        if manual.strip():
            return [int(manual)]
        return [p["number"] for p in api.pages("/repos/%s/pulls" % api.repo, {"state": "open", "base": default_branch})]
    return []


def main() -> int:
    repo = os.environ["GITHUB_REPOSITORY"]
    api = Api(os.environ["GITHUB_TOKEN"], os.environ.get("GITHUB_API_URL", "https://api.github.com"), repo)
    with open(os.environ["GITHUB_EVENT_PATH"], encoding="utf-8") as fh:
        event = json.load(fh)
    default_branch = (event.get("repository") or {}).get("default_branch") or "main"
    run_url = "%s/%s/actions/runs/%s" % (os.environ.get("GITHUB_SERVER_URL", "https://github.com"), repo,
                                         os.environ.get("GITHUB_RUN_ID", ""))
    manual = os.environ.get("INPUT_PR", "")
    if manual.strip() and not manual.strip().isdigit():
        print("вход pr должен быть числом", file=sys.stderr)
        return 1
    numbers = target_prs(api, os.environ["GITHUB_EVENT_NAME"], event, default_branch, manual)
    if not numbers:
        print("Нет PR для расчета")
        return 0
    failed = 0
    for n in numbers:
        try:
            print(evaluate_pr(api, n, default_branch, Reporter(api, run_url)))
        except Exception as e:
            failed += 1
            print("PR %d: сбой расчета: %s: %s" % (n, type(e).__name__, e), file=sys.stderr)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
