"""Поддельный GitHub REST для тестов канала «репозиторий сайта» (решение 131): httpx.MockTransport, состояние в памяти.

Моделирует то, чем пользуется адаптер: репозиторий, ветки (файлы и коммиты сверх ветки по умолчанию), contents,
compare, PR (создание, список по head, номер, коммиты, файлы), историю пути в ветке по умолчанию, коммиты и их PR,
а для пачек объединения страниц Git Data API: файлы, деревья и коммиты без ветки.
Настоящих репозиториев и имен клиентов здесь нет (решение 83).
"""
import base64
import hashlib
import itertools
import json
import re
from datetime import datetime, timedelta, timezone
from urllib.parse import unquote

import httpx

from echo_api.publishing.github_repo import blob_sha

REPO = "acme-web/site"
TOKEN = "github_pat_" + "A1" * 20


class FakeGitHub:
    def __init__(self, repo=REPO, default="main"):
        self.repo = repo
        self.full_name = repo
        self.default = default
        self.archived = False
        self.repo_id, self.owner_id = 7001, 5001  # номера репозитория и аккаунта (gh_guard сверяет по ним)
        self._n = itertools.count(1)
        main_sha = self._sha()
        self.branches = {default: {"head": main_sha, "files": {}, "commits": []}}
        self.history = {}  # путь -> коммиты ветки по умолчанию, новые первыми
        self.commit_files = {}  # sha коммита -> {путь: blob}
        self.commit_pulls = {}  # sha коммита -> [номера PR]
        self.prs = {}  # номер -> PR
        self.fail = []  # (метод, регулярное выражение пути, код): ответ без обращения к состоянию
        self.fail_after = []  # то же, но запрос исполняется, а ответ заменяется (GitHub принял, ответ потерян)
        self.calls = []
        self.expiration = None
        self.tree_truncated = False  # ответ дерева с truncated (очень большой репозиторий)
        # автослияние (Issue #755): mergeable в ответе PR (None: GitHub еще считает), способы слияния репозитория,
        # код отказа PUT .../merge (405 правила ветки, 403 нет права), принятые слияния (номер, способ, тело)
        self.mergeable = True
        # время слияния, если merge его не назвал: сутки назад, постоянная дата устаревает по сроку проверки слияния
        self.merged_at = (datetime.now(timezone.utc) - timedelta(days=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
        self.mergeable_state = "clean"  # clean, blocked, behind, unstable, dirty, unknown, None
        self.protected = False  # защита ветки по умолчанию (GET branches/<ветка>)
        self.rules = []  # правила наборов для ветки по умолчанию (GET rules/branches/<ветка>)
        self.rules_refuse = None  # (код, тело) вместо правил: отказ GitHub в GET rules/branches/<ветка>
        self.branch_json = None  # ответ GET branches/<ветка по умолчанию> целиком (снятый с настоящего GitHub)
        self.rulesets = {}  # номер набора -> current_user_can_bypass в ответе GET rulesets/<номер> (нет: 404)
        self.repo_flags = {}
        self.merge_refuse = None
        self.merges = []
        self.on_request = None
        self.modes = {}  # путь -> режим файла, если он не обычный (симлинк, исполняемый, подмодуль)
        self.blobs = {}  # содержимое по blob SHA: из истории GitHub файл отдается и после удаления
        self.trees = {}  # sha дерева -> {путь: содержимое}
        self.loose = {}  # sha коммита без ветки -> (файлы, коммит)

    # ---------- служебное ----------
    def _sha(self):
        return hashlib.sha1(b"commit-%d" % next(self._n)).hexdigest()

    def transport(self):
        return httpx.MockTransport(self.handle)

    def pr_payload(self, pr):
        br = self.branches.get(pr["head"])
        return {"number": pr["number"], "state": pr["state"], "merged_at": pr["merged_at"],
                "head": {"ref": pr["head"], "repo": {"full_name": self.full_name},
                         "sha": br["head"] if br else None},
                "base": {"ref": pr["base"]}, "mergeable": self.mergeable if pr["state"] == "open" else None,
                "mergeable_state": self.mergeable_state if pr["state"] == "open" else "unknown"}

    def commit_payload(self, c):
        return {"sha": c["sha"], "commit": {"message": c["message"]}}

    def writes(self):
        return [c for c in self.calls if c[0] in ("POST", "PUT", "PATCH", "DELETE")]

    # ---------- действия владельца сайта ----------
    def foreign_file(self, path, data: bytes, branch=None, message="правка владельца"):
        self._commit(branch or self.default, path, data, message)

    def commit(self, branch, path, data: bytes, message):
        """Коммит в ветку (создается от ветки по умолчанию, если ее нет): соавтор с копией метки и т.п."""
        if branch not in self.branches:
            main = self.branches[self.default]
            self.branches[branch] = {"head": main["head"], "files": dict(main["files"]), "commits": []}
        return self._commit(branch, path, data, message)

    def owner_edit(self, number, path, data: bytes):
        """Владелец поправил файл в PR своим коммитом (без метки)."""
        self._commit(self.prs[number]["head"], path, data, "правка владельца сайта")

    def merge(self, number, at=None):
        pr = self.prs[number]
        br = self.branches[pr["head"]]
        main = self.branches[self.default]
        for c in pr["commits"]:
            for path in c["files"]:
                if path in br["files"]:
                    main["files"][path] = br["files"][path]
                else:
                    main["files"].pop(path, None)
                self.history.setdefault(path, []).insert(0, c)
            self.commit_pulls.setdefault(c["sha"], []).append(number)
        main["head"] = self._sha()
        pr["state"], pr["merged_at"] = "closed", at or self.merged_at

    def close(self, number):
        self.prs[number]["state"] = "closed"

    def _commit(self, branch, path, data, message):
        br = self.branches[branch]
        br["files"][path] = data
        self.blobs[blob_sha(data)] = data
        sha = self._sha()
        c = {"sha": sha, "message": message, "files": [path]}
        self.commit_files[sha] = {path: blob_sha(data)}
        if branch == self.default:
            self.history.setdefault(path, []).insert(0, c)
        else:
            br["commits"].append(c)
        br["head"] = sha
        return c

    # ---------- обработчик ----------
    def handle(self, request: httpx.Request) -> httpx.Response:
        response = self._handle(request)
        path = unquote(request.url.raw_path.decode().split("?")[0])
        for m, rx, code in self.fail_after:
            if m == request.method and re.search(rx, path):
                return httpx.Response(code, json={"message": "lost"})
        return response

    def _git_data(self, method, rest, body):
        m = re.fullmatch(r"/git/blobs/([0-9a-f]{40})", rest)
        if m and method == "GET":
            data = self.blobs.get(m.group(1))
            if data is None:
                return httpx.Response(404, json={"message": "Not Found"})
            return httpx.Response(200, json={"sha": m.group(1), "encoding": "base64",
                                             "content": base64.encodebytes(data).decode()})
        if rest == "/git/blobs" and method == "POST":
            data = base64.b64decode(body["content"])
            self.blobs[blob_sha(data)] = data
            return httpx.Response(201, json={"sha": blob_sha(data)})
        m = re.fullmatch(r"/git/commits/([0-9a-f]{40})", rest)
        if m and method == "GET":
            br = next((b for b in self.branches.values() if b["head"] == m.group(1)), None)
            if br is None:
                return httpx.Response(404, json={"message": "Not Found"})
            tree = self._sha()
            self.trees[tree] = dict(br["files"])
            return httpx.Response(200, json={"sha": m.group(1), "tree": {"sha": tree}})
        if rest == "/git/trees" and method == "POST":
            files = dict(self.trees[body["base_tree"]])
            for e in body["tree"]:
                if e["sha"] is None and e["path"] not in files or e["sha"] is not None and e["sha"] not in self.blobs:
                    return httpx.Response(422, json={"message": "GitRPC::BadObjectState"})
                if e["sha"] is None:
                    del files[e["path"]]
                else:
                    files[e["path"]] = self.blobs[e["sha"]]
            tree = self._sha()
            self.trees[tree] = files
            return httpx.Response(201, json={"sha": tree})
        if rest == "/git/commits" and method == "POST":
            files, was = self.trees[body["tree"]], self.branches[self.default]["files"]
            sha = self._sha()
            changed = sorted(p for p in {*files, *was} if files.get(p) != was.get(p))
            self.loose[sha] = files, {"sha": sha, "message": body["message"], "files": changed}
            return httpx.Response(201, json={"sha": sha})
        return None

    def _handle(self, request: httpx.Request) -> httpx.Response:
        method = request.method
        path = request.url.raw_path.decode().split("?")[0]
        self.calls.append((method, path))
        if self.on_request is not None:  # тест вмешивается между запросами адаптера (гонка с кабинетом или импортом)
            self.on_request(method, unquote(path))
        for m, rx, code in self.fail:
            if m == method and re.search(rx, unquote(path)):
                return httpx.Response(code, json={"message": "fail"})
        prefix = "/repos/" + self.repo
        if not path.lower().startswith(prefix.lower()):
            return httpx.Response(404, json={"message": "Not Found"})
        rest = path[len(prefix):]
        params = dict(request.url.params)
        body = json.loads(request.content) if request.content else None
        headers = {}
        if self.expiration:
            headers["github-authentication-token-expiration"] = self.expiration
        if rest == "" and method == "GET":
            return httpx.Response(200, json={"id": self.repo_id, "owner": {"id": self.owner_id},
                                             "full_name": self.full_name, "default_branch": self.default,
                                             "archived": self.archived, **self.repo_flags}, headers=headers)
        m = re.fullmatch(r"/branches/(.+)", rest)
        if m and method == "GET":
            name = unquote(m.group(1))
            if name not in self.branches:
                return httpx.Response(404, json={})
            if self.branch_json is not None and name == self.default:
                return httpx.Response(200, json=self.branch_json)
            # как настоящий GitHub: protected учитывает и наборы правил, классическую защиту отличает protection.enabled
            classic = self.protected if name == self.default else False
            ruled = bool(self.rules) if name == self.default else False
            return httpx.Response(200, json={"name": name, "protected": classic or ruled,
                                             "protection": {"enabled": classic, "required_status_checks": {
                                                 "enforcement_level": "everyone" if classic else "off",
                                                 "contexts": [], "checks": []}}})
        m = re.fullmatch(r"/rules/branches/(.+)", rest)
        if m and method == "GET" and self.rules_refuse is not None:
            return httpx.Response(self.rules_refuse[0], json=self.rules_refuse[1])
        if m and method == "GET":  # постранично, как GitHub: per_page по умолчанию 30, максимум 100, ссылка Link
            rules = self.rules if unquote(m.group(1)) == self.default else []
            per, page = min(int(params.get("per_page", 30)), 100), int(params.get("page", 1))
            chunk = rules[(page - 1) * per: page * per]
            more = {"link": '<https://api.github.com/x?page=%d>; rel="next"' % (page + 1)} \
                if len(rules) > page * per else {}
            return httpx.Response(200, json=chunk, headers=more)
        m = re.fullmatch(r"/rulesets/([0-9]+)", rest)
        if m and method == "GET":
            rid = int(m.group(1))
            if rid not in self.rulesets:
                return httpx.Response(404, json={"message": "Not Found"})
            body = {"id": rid, "enforcement": "active"}
            if self.rulesets[rid] is not None:
                body["current_user_can_bypass"] = self.rulesets[rid]
            return httpx.Response(200, json=body)
        m = re.fullmatch(r"/git/ref/heads/(.+)", rest)
        if m and method == "GET":
            name = unquote(m.group(1))
            if name not in self.branches:
                return httpx.Response(404, json={"message": "Not Found"})
            return httpx.Response(200, json={"object": {"sha": self.branches[name]["head"]}})
        m = re.fullmatch(r"/git/trees/(.+)", rest)
        if m and method == "GET":  # дерево ветки (предложение формата, этап 4а): только файлы
            ref = unquote(m.group(1))
            br = self.branches.get(ref) or next((b for b in self.branches.values() if b["head"] == ref), None)
            if br is None:
                return httpx.Response(404, json={"message": "Not Found"})
            files = br["files"]
            return httpx.Response(200, json={"tree": [{"path": p, "size": len(files[p]), "sha": blob_sha(files[p]),
                                                       "type": "commit" if self.modes.get(p) == "160000" else "blob",
                                                       "mode": self.modes.get(p, "100644")}
                                                      for p in sorted(files)],
                                             "truncated": self.tree_truncated})
        if rest.startswith("/git/") and (done := self._git_data(method, rest, body)) is not None:
            return done
        if rest == "/git/refs" and method == "POST":
            name = body["ref"][len("refs/heads/"):]
            if name in self.branches:
                return httpx.Response(422, json={"message": "Reference already exists"})
            main = self.branches[self.default]
            files, commits = main["files"], []
            if body["sha"] in self.loose:
                files, commit = self.loose[body["sha"]]
                commits = [commit]
            self.branches[name] = {"head": body["sha"], "files": dict(files), "commits": commits}
            return httpx.Response(201, json={"ref": body["ref"]})
        m = re.fullmatch(r"/contents/(.*)", rest)
        if m:
            target = unquote(m.group(1))
            if method == "GET":
                ref = params.get("ref", self.default)
                br = self.branches.get(ref) or next((b for b in self.branches.values() if b["head"] == ref), None)
                if br is None:
                    return httpx.Response(404, json={})
                if target in br["files"]:
                    data = br["files"][target]
                    return httpx.Response(200, json={"type": "file", "path": target, "sha": blob_sha(data),
                                                     "encoding": "base64",
                                                     "content": base64.b64encode(data).decode()})
                listing = [{"type": "file", "path": p} for p in br["files"] if p.startswith(target.rstrip("/") + "/")]
                if listing or target in ("", "src/content/blog"):
                    return httpx.Response(200, json=listing)
                return httpx.Response(404, json={})
            if method == "PUT":
                br = self.branches[body["branch"]]
                if target in br["files"] and body.get("sha") != blob_sha(br["files"][target]):
                    return httpx.Response(409, json={"message": "sha mismatch"})
                data = base64.b64decode(body["content"])
                self._commit(body["branch"], target, data, body["message"])
                return httpx.Response(201, json={"content": {"sha": blob_sha(data)}})
        m = re.fullmatch(r"/compare/(.+)\.\.\.(.+)", rest)
        if m and method == "GET":
            br = self.branches.get(unquote(m.group(2)))
            if br is None:
                return httpx.Response(404, json={})
            commits = br["commits"]
            files = sorted({p for c in commits for p in c["files"]})
            return httpx.Response(200, json={"ahead_by": len(commits),
                                             "commits": [self.commit_payload(c) for c in commits],
                                             "files": [{"filename": p} for p in files]})
        if rest == "/pulls" and method == "POST":
            head = body["head"]
            if any(p["head"] == head and p["state"] == "open" for p in self.prs.values()):
                return httpx.Response(422, json={"message": "A pull request already exists"})
            number = len(self.prs) + 1
            self.prs[number] = {"number": number, "head": head, "base": body["base"], "state": "open",
                                "merged_at": None, "title": body["title"], "body": body["body"],
                                "commits": self.branches[head]["commits"]}  # тот же список: ветку могут удалить
            return httpx.Response(201, json={"number": number})
        if rest == "/pulls" and method == "GET":
            out = list(self.prs.values())
            if "head" in params:
                ref = params["head"].split(":", 1)[1]
                out = [p for p in out if p["head"] == ref]
            return httpx.Response(200, json=[self.pr_payload(p) for p in out])
        m = re.fullmatch(r"/pulls/(\d+)(/commits|/files)?", rest)
        if m and method == "GET":
            pr = self.prs.get(int(m.group(1)))
            if pr is None:
                return httpx.Response(404, json={})
            commits = pr["commits"]
            if m.group(2) == "/commits":
                return httpx.Response(200, json=[self.commit_payload(c) for c in commits])
            if m.group(2) == "/files":
                files = sorted({p for c in commits for p in c["files"]})
                there = self.branches.get(pr["head"], {"files": {}})["files"]
                return httpx.Response(200, json=[
                    {"filename": p, "status": "modified", "sha": blob_sha(there[p])} if p in there else
                    {"filename": p, "status": "removed", "sha": "0" * 40} for p in files])
            return httpx.Response(200, json=self.pr_payload(pr))
        if m and method == "PATCH":  # закрытие своего PR без слияния (настройка сайта, Issue #1207)
            pr = self.prs.get(int(m.group(1)))
            if pr is None:
                return httpx.Response(404, json={})
            pr["state"] = body["state"]
            return httpx.Response(200, json=self.pr_payload(pr))
        m = re.fullmatch(r"/git/refs/heads/(.+)", rest)
        if m and method == "DELETE":
            return httpx.Response(204 if self.branches.pop(unquote(m.group(1)), None) else 422)
        m = re.fullmatch(r"/pulls/(\d+)/merge", rest)
        if m and method == "PUT":
            pr = self.prs.get(int(m.group(1)))
            if pr is None:
                return httpx.Response(404, json={})
            if self.merge_refuse:
                return httpx.Response(self.merge_refuse, json={"message": "refused"})
            if pr["state"] != "open":
                return httpx.Response(405, json={"message": "Pull Request is not mergeable"})
            if body.get("sha") != self.branches[pr["head"]]["head"]:
                return httpx.Response(409, json={"message": "Head branch was modified"})
            self.merges.append((pr["number"], body.get("merge_method"), body))
            self.merge(pr["number"])
            return httpx.Response(200, json={"merged": True, "sha": self.branches[self.default]["head"]})
        if rest == "/commits" and method == "GET":
            return httpx.Response(200, json=[self.commit_payload(c) for c in self.history.get(params.get("path"), [])])
        m = re.fullmatch(r"/commits/([0-9a-f]{40})(/pulls)?", rest)
        if m and method == "GET":
            if m.group(2):
                return httpx.Response(200, json=[self.pr_payload(self.prs[n])
                                                 for n in self.commit_pulls.get(m.group(1), [])])
            files = self.commit_files.get(m.group(1), {})
            return httpx.Response(200, json={"files": [{"filename": p, "sha": s} for p, s in files.items()]})
        return httpx.Response(404, json={"message": "Not Found (fake)"})
