"""Тесты ворот приемки scripts/review_gate.py (Issue #729, решение 165): разбор вердиктов, уровни, подделки, гонки,
перенос вердиктов при смене номера решения, запись проверки и устройство workflow."""
import contextlib
import io
import os
import re
import tempfile
import unittest
import unittest.mock
import urllib.error
from pathlib import Path

import yaml

import review_gate as g

ROOT = Path(__file__).resolve().parent.parent
HEAD = "a" * 40
OLD = "b" * 40
S1, S2, S3, AUTHOR = ("session_01Reviewer%s" % c for c in "ABCD")
AUTHOR = "session_01AuthorSessionXX"


def verdict_comment(cid, role, verdict="APPROVED", head=HEAD, session=S1, level=None, time=None, login="bogdan0dzuba",
                    assoc="OWNER", extra="", header=None, **kw):
    lvl = " | уровень: %s" % level if level else ""
    first = header if header is not None else "Проверка 1 из 2 | head %s%s | роль: «%s» | вердикт: %s" % (head, lvl, role, verdict)
    body = first + ("\nsession=%s" % session if session else "") + extra + "\n\nТекст."
    t = time or "2026-12-16T10:%02d:00Z" % (cid % 60)
    return {"id": cid, "body": body, "user": {"login": login, "type": "User"}, "author_association": assoc,
            "created_at": t, "updated_at": kw.get("updated", t), "performed_via_github_app": None}


def pr_data(body="Уровень приемки: полный\n\nhttps://claude.ai/code/%s" % AUTHOR, head=HEAD, draft=False, state="open", base="main"):
    return {"number": 7, "state": state, "draft": draft, "body": body, "head": {"sha": head}, "base": {"ref": base}}


def files(*names):
    return [{"filename": n} for n in names]


def gate(comments, paths=("docs/X.md",), body=None, commits=None, api=None, pr=None):
    pr = pr or (pr_data() if body is None else pr_data(body))
    commits = commits if commits is not None else [{"sha": HEAD, "commit": {"message": "x\n\nClaude-Session: https://claude.ai/code/%s" % AUTHOR}}]
    return g.Gate(api or FakeApi(), pr, files(*paths), commits, comments)


def workflow_files():
    d = ROOT / ".github" / "workflows"
    return sorted([*d.glob("*.yml"), *d.glob("*.yaml")])


PURE_FORBIDDEN_TOP = frozenset({
    "urllib", "urllib3", "http", "httpx", "requests", "aiohttp", "socket", "ssl", "subprocess", "smtplib", "ftplib",
    "telnetlib", "sqlalchemy", "psycopg", "psycopg2", "asyncpg", "sqlite3", "importlib", "ctypes", "pickle", "shelve",
})
PURE_FORBIDDEN_OS = frozenset({"system", "popen", "environ", "getenv", "putenv", "exec", "execv", "spawn", "fork", "kill"})


def impure_names(source, allowed_local):
    """Что нарушает чистоту модуля среднего уровня (ast): импорт чего-либо из echo_api кроме allowed_local (по всем формам
    import, from, относительные, в функциях и под if), сеть, база, процессы, importlib, `__import__`, os.system/environ."""
    import ast
    hits = []
    tree = ast.parse(source)
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for a in node.names:
                parts = a.name.split(".")
                if parts[0] in PURE_FORBIDDEN_TOP:
                    hits.append(a.name)
                elif parts[0] == "echo_api" and not (len(parts) > 1 and parts[1] in allowed_local):
                    hits.append(a.name)
        elif isinstance(node, ast.ImportFrom):
            parts = (node.module or "").split(".") if node.module else []
            if node.level == 0 and parts and parts[0] in PURE_FORBIDDEN_TOP:
                hits.append(node.module)
            elif node.level == 0 and parts and parts[0] == "os":
                hits.extend("os." + a.name for a in node.names if a.name in PURE_FORBIDDEN_OS)
            elif (node.level > 0 or (parts and parts[0] == "echo_api")):
                rest = parts[1:] if (node.level == 0) else parts
                if rest:
                    if rest[0] not in allowed_local:
                        hits.append(".".join(rest))
                else:
                    hits.extend(a.name for a in node.names if a.name not in allowed_local)
        elif isinstance(node, ast.Attribute):
            root = node
            chain = [node.attr]
            while isinstance(root.value, ast.Attribute):
                root = root.value
                chain.append(root.attr)
            if isinstance(root.value, ast.Name):
                chain.append(root.value.id)
                chain.reverse()
                if chain[0] == "echo_api" and len(chain) > 1 and chain[1] not in allowed_local:
                    hits.append(".".join(chain[:2]))
                elif chain[0] == "os" and len(chain) > 1 and chain[1] in PURE_FORBIDDEN_OS:
                    hits.append("os." + chain[1])
        elif isinstance(node, ast.Call) and isinstance(node.func, (ast.Name, ast.Attribute)):
            name = node.func.id if isinstance(node.func, ast.Name) else node.func.attr
            if name in ("__import__", "import_module"):
                hits.append(name)
    return sorted(set(hits))


class FakeApi:
    """Поддельный API: ответы по путям; все вызовы записываются."""

    repo = "o/r"

    def __init__(self, get=None):
        self.responses = get or {}
        self.calls = []
        self.next_id = 100

    def get(self, path, params=None):
        self.calls.append(("GET", path))
        if path.endswith("/check-runs") and path not in self.responses:
            return {"check_runs": []}
        if path.endswith("/statuses") and path not in self.responses:
            return []
        if path in self.responses:
            r = self.responses[path]
            if isinstance(r, Exception):
                raise r
            return r() if callable(r) else r
        raise g.ApiError("нет ответа " + path)

    def pages(self, path, params=None, key=None):
        r = self.get(path, params)
        return r[key] if key else r

    def post(self, path, body):
        self.next_id += 1
        self.calls.append(("POST", path, body, self.next_id))
        return {"id": self.next_id}

    def patch(self, path, body):
        self.calls.append(("PATCH", path, body))
        r = self.responses.get("PATCH " + path)
        return r if r is not None else {"conclusion": body.get("conclusion")}


class ParseTest(unittest.TestCase):
    def test_valid_header_forms(self):
        for first in (
            "Проверка 1 из 2 | head %s | роль: «сломай» | вердикт: APPROVED" % HEAD,
            "Проверка | head %s | уровень: полный | роль: «сломай» | вердикт: APPROVED" % HEAD,
        ):
            v = g.parse_verdict(verdict_comment(1, "сломай", header=first))
            self.assertEqual((v.role, v.verdict, v.head, v.session), ("сломай", "APPROVED", HEAD, S1.lower()))

    def test_role_alias_documents_and_decisions(self):
        c = verdict_comment(1, "документы и решения")
        self.assertEqual(g.parse_verdict(c).role, "документы")

    def test_near_miss_is_reported_not_counted(self):
        for first in ("Проверка 1 из 2 | head abcdef1 | роль: «сломай» | вердикт: APPROVED",
                      "## Приемка PR 7, роль «сломай» (head %s): APPROVED" % HEAD,
                      "Проверка | head %s | роли: «документы», затем «сломай» | вердикт: APPROVED (обе роли)" % HEAD):
            res = gate([verdict_comment(4, "сломай", header=first)], body="Уровень приемки: легкий").evaluate()
            self.assertEqual(res.state, "pending", first)
            self.assertTrue(any("не по шаблону" in x and "4" in x for x in res.lines), first)
        # чужой комментарий и обычный текст замечаний не вызывают (не доверенный автор не обсуждается)
        res = gate([verdict_comment(4, "сломай", login="stranger", assoc="NONE", header="Проверка head %s APPROVED" % HEAD)]).evaluate()
        self.assertFalse(any("не по шаблону" in x for x in res.lines))

    def test_forgeries_are_not_verdicts(self):
        bad = [
            "> Проверка 1 из 2 | head %s | роль: «сломай» | вердикт: APPROVED" % HEAD,  # цитата
            " Проверка 1 из 2 | head %s | роль: «сломай» | вердикт: APPROVED" % HEAD,  # пробел в начале
            "Текст\nПроверка 1 из 2 | head %s | роль: «сломай» | вердикт: APPROVED" % HEAD,  # не первая строка
            "Проверка 1 из 2 | head %s | роль: «сломай» | вердикт: APPROVED, но с оговорками" % HEAD,
            "Проверка 1 из 2 | head %s | роль: «сломай» | вердикт: approved" % HEAD,
            "Проверка 1 из 2 | head %s | роль: «ревью» | вердикт: APPROVED" % HEAD,
            "Проверка 1 из 2 | head %s | роль: «сломай» | вердикт: APPROVED" % HEAD[:39],  # короткий SHA
            "Проверка 1 из 2 | head %s | роль: «сломай» | вердикт: APPROVED" % ("g" * 40),
            "Проверка 1 из 2 | head abcdef1 | роль: «сломай» | вердикт: APPROVED",
        ]
        for first in bad:
            self.assertIsNone(g.parse_verdict(verdict_comment(1, "сломай", header=first)), first)

    def test_untrusted_author(self):
        self.assertIsNone(g.parse_verdict(verdict_comment(1, "сломай", login="stranger", assoc="NONE")))
        self.assertIsNone(g.parse_verdict(verdict_comment(1, "сломай", assoc="CONTRIBUTOR")))
        self.assertIsNone(g.parse_verdict(verdict_comment(1, "сломай", login="stranger")))  # чужой логин при OWNER
        c = verdict_comment(1, "сломай")
        c["user"]["type"] = "Bot"
        self.assertIsNone(g.parse_verdict(c))
        c = verdict_comment(1, "сломай")
        c["performed_via_github_app"] = {"id": 1, "slug": "evil-app"}
        self.assertIsNone(g.parse_verdict(c))
        c["performed_via_github_app"] = {"id": 1}  # приложение без slug
        self.assertIsNone(g.parse_verdict(c))
        c["performed_via_github_app"] = {"id": 1236702, "slug": "claude"}  # так приходят комментарии агентов (PR 685)
        self.assertIsNotNone(g.parse_verdict(c))

    def test_session_only_in_header_block(self):
        c = verdict_comment(1, "сломай", session=None)
        c["body"] += "\nsession=%s" % S2  # после пустой строки это уже текст
        self.assertIsNone(g.parse_verdict(c).session)

    def test_head_case_insensitive_and_edit_time(self):
        c = verdict_comment(1, "сломай", head=HEAD.upper(), updated="2026-12-16T11:00:00Z")
        v = g.parse_verdict(c)
        self.assertEqual(v.head, HEAD)
        self.assertEqual(v.time, "2026-12-16T11:00:00+00:00")  # порядок по времени содержания


class LevelTest(unittest.TestCase):
    def test_logic_of_sensitive_screens_is_full(self):
        """Логика экрана называется с Model (имя, отличное от экрана не только регистром): уровень от этого не падает."""
        for name in ("notify", "planMonth", "siteEdit", "sitePlan", "strategy"):
            self.assertEqual(g.path_floor("web/src/screens/%sModel.ts" % name), "полный", name)

    def test_screens_with_mutating_api_are_full(self):
        """REVIEW-TIERS §1 п. 2: файл кабинета, который вызывает или передает изменяющий метод api, чувствительный
        (полный). Список строится той же логикой, что команда §1: метод client.ts с отступом 4 пробела, в теле которого
        POST, PUT, PATCH или DELETE; любой файл web/src (без тестов), где он вызывается (`m(`) или передается (`api.m`,
        `api?.m`), а не только web/src/screens: кнопка, вынесенная в общий компонент, иначе шла бы по легкому уровню
        (#801, С2; приемка PR 803). Новый такой файл вне перечней review_gate.py валит тест: его вносят в перечни PR
        полного уровня."""
        methods, name = set(), None
        for line in (ROOT / "web" / "src" / "api" / "client.ts").read_text(encoding="utf-8").splitlines():
            m = re.match(r"^    ([a-zA-Z0-9]+): ", line)
            if m:
                name = m.group(1)
            if name and re.search(r'"(POST|PUT|PATCH|DELETE)"', line):
                methods.add(name)
        self.assertGreater(len(methods), 100)  # раскладка client.ts поменялась: тест перестал бы что-то проверять
        names = "|".join(sorted(methods))
        call = re.compile(r"\b(" + names + r")\(|\bapi\??\.(" + names + r")\b")
        screens = [p for p in sorted((ROOT / "web" / "src").rglob("*"))
                   if p.suffix in (".ts", ".tsx") and ".test." not in p.name and p != ROOT / "web" / "src" / "api" / "client.ts"
                   and call.search(p.read_text(encoding="utf-8"))]
        self.assertGreater(len(screens), 20)
        for p in screens:
            rel = p.relative_to(ROOT).as_posix()
            self.assertEqual(g.path_floor(rel), "полный", rel)

    def test_body_level(self):
        cases = {
            "Уровень приемки: полный (правила)": "полный",
            "## Уровень приемки\n\nЛегкий: только тексты": "легкий",
            "Уровень приемки: Средний, расчеты": "средний",
            "Уровень приемки: легкий / средний / полный": "полный",  # шаблон без выбора
            "Уровень приемки: легкий, не полный": "полный",
            "": "полный",
            "Без строки уровня, обычный текст про легкий путь": "полный",
            "Уровень приемки: пока не знаю": "полный",
            "Уровень приемки:\n\n\nОблегченный (решение 111)": "легкий",
        }
        for body, want in cases.items():
            self.assertEqual(g.body_level(body), want, body)
        for body in ("Уровень приемки: легкий, средний", "Уровень приемки: средний или полный", "Уровень приемки: легкий/полный",
                     "Уровень приемки: легкий (не средний)"):
            self.assertEqual(g.body_level(body), "полный", body)
        self.assertEqual(g.body_level(None), "полный")

    def test_body_level_reads_only_the_block(self):
        gl = g.body_level
        # фраза в середине строки обычного текста блоком не считается (С1 приемки PR 780)
        self.assertEqual(gl("Что сделано: в блоке «Уровень приемки» одно слово уровня.\n\n## Уровень приемки\nСредний: расчеты"), "средний")
        self.assertEqual(gl("раздел «Уровень приемки» в шаблон:\nлегкий для текстов\n\n## Уровень приемки\nПолный\n"), "полный")
        self.assertEqual(gl("Текст про уровень приемки: легкий\n"), "полный")  # блока нет
        # заголовки с разметкой
        for head in ("## Уровень приемки", "**Уровень приемки**", "> Уровень приемки", "- Уровень приемки", "  `Уровень приемки`"):
            self.assertEqual(gl(head + ":\nлегкий"), "легкий", head)
        # два блока с разным уровнем: полный; с одинаковым: он же
        self.assertEqual(gl("## Уровень приемки\nЛегкий\n\nУровень приемки: полный"), "полный")
        self.assertEqual(gl("## Уровень приемки\nЛегкий\n\nУровень приемки: легкий"), "легкий")

    def test_floor_by_paths(self):
        f = g.floor_level
        self.assertEqual(f(["docs/STATUS.md", "web/src/a.tsx", "README.md"]), "легкий")
        self.assertEqual(f(["web/src/a.tsx", "app/echo_api/query_norm.py"]), "полный")  # список средних модулей пуст
        self.assertEqual(f(["docs/A.md", ".github/workflows/ci.yml"]), "полный")
        for p in ("ops/x.sh", "scripts/a.py", "app/migrations/versions/0064.py", "AGENTS.md", "CLAUDE.md", "REVIEW.md",
                  "docs/REVIEW-TIERS.md", "docs/COORDINATION.md", "docs/security/a.md", "app/tests/conftest.py",
                  "web/package.json", "app/requirements.lock", "unknown/file", "../x", "/etc/passwd", "docs/../ops/a"):
            self.assertEqual(g.path_floor(p), "полный", p)
        self.assertEqual(f([]), "полный")

    def test_level_is_max_of_paths_body_and_verdicts(self):
        gt = gate([], paths=("docs/A.md",), body="Уровень приемки: легкий")
        self.assertEqual(gt.level()[0], "легкий")
        gt = gate([], paths=(".github/workflows/x.yml",), body="Уровень приемки: легкий")
        self.assertEqual(gt.level()[0], "полный")  # автор не понижает путь
        gt = gate([verdict_comment(1, "документы", level="полный")], paths=("docs/A.md",), body="Уровень приемки: легкий")
        self.assertEqual(gt.level()[0], "полный")  # приемщик повышает
        old = verdict_comment(2, "документы", level="полный", head=OLD)
        gt = gate([old], paths=("docs/A.md",), body="Уровень приемки: легкий")
        self.assertEqual(gt.level()[0], "легкий")  # повышение на старом head не действует


def asset_file(name, status="modified", patch=None, **kw):
    f = {"filename": name, "status": status, "patch": patch}
    f.update(kw)
    return f


def contents_api(*names, kind="file"):
    """FakeApi с ответами contents API для имен: `type` файла на head (file, symlink, dir)."""
    return FakeApi({"/repos/o/r/contents/" + n: {"type": kind, "path": n} for n in names})


def bump_patch(old, new, line="<meta property=\"og:image\" content=\"${abs('/og.png?v=%s')}\">"):
    return "@@ -102,7 +102,7 @@ export function layout(page) {\n context\n-" + line % old + "\n+" + line % new + "\n context"


class StaticAssetTest(unittest.TestCase):
    """Легкий уровень по содержанию для статических ресурсов (REVIEW-TIERS §1б): картинки, шрифты, подъем ?v=N."""

    def light(self, fl, api=None, body="Уровень приемки: легкий"):
        api = api or contents_api(*[f["filename"] for f in fl])
        return g.Gate(api, pr_data(body), fl, [{"sha": HEAD, "commit": {"message": "x"}}], [])

    def test_raster_image_in_asset_dir_is_light(self):
        for name in ("site/assets/og.png", "site/assets/apple-touch-icon.png", "web/public/icon-192.png",
                     "site/static/demo/a.JPG", "site/assets/fonts/m.woff2", "site/assets/favicon.ico"):
            self.assertTrue(g.static_asset_change(asset_file(name)), name)
            self.assertTrue(g.static_asset_change(asset_file(name, "added")), name)

    def test_not_light_images_and_places(self):
        for f in (asset_file("site/assets/favicon.svg"),                  # svg может нести скрипт
                  asset_file("web/public/favicon.svg", "added"),
                  asset_file("site/assets/site.js", patch="@@ -1 +1 @@\n-a\n+b"),
                  asset_file("site/assets/styles.css"),
                  asset_file("site/lib/og.png"),                          # не каталог ресурсов
                  asset_file("content/echo-ai/a.png"),
                  asset_file("ops/og.png"), asset_file(".github/og.png"), asset_file("docs/a.png"),
                  asset_file("web/src/a.png"), asset_file("app/echo_api/a.png"),
                  asset_file("site/assets/og.png", "removed"),            # удаление может сломать страницу
                  asset_file("site/assets/og.png", "changed"), asset_file("site/assets/og.png", "copied"),
                  asset_file("site/assets/og.png", "renamed", previous_filename="site/assets/x.png"),
                  asset_file("site/assets/og.png", "modified", previous_filename="ops/og.png"),
                  asset_file("site/assets/../../ops/a.png"), asset_file("/site/assets/a.png"),
                  asset_file("site/assets/png"), asset_file("")):
            self.assertFalse(g.static_asset_change(f), f["filename"])

    def test_text_under_image_name_is_not_light(self):
        # текст и симлинк получают patch в pulls/files, двоичная картинка нет
        for st in ("added", "modified"):
            self.assertFalse(g.static_asset_change(asset_file("site/assets/x.png", st, patch="@@ -0,0 +1 @@\n+<html>")))
            self.assertFalse(g.static_asset_change(asset_file("web/public/x.png", st, patch="@@ -0,0 +1 @@\n+/proc/self/environ\n\\ No newline at end of file")))

    def test_symlink_or_unreadable_image_is_not_light(self):
        fl = [asset_file("web/public/x.png", "added")]
        for kind in ("symlink", "dir", "submodule"):
            self.assertEqual(self.light(fl, contents_api("web/public/x.png", kind=kind)).level()[0], "полный", kind)
        self.assertEqual(self.light(fl, FakeApi({"/repos/o/r/contents/web/public/x.png": g.ApiError("404")})).level()[0], "полный")
        self.assertEqual(self.light(fl, FakeApi()).level()[0], "полный")  # ответа нет: полный
        bad = FakeApi({"/repos/o/r/contents/web/public/x.png": {"type": "file", "path": "web/public/other.png"}})
        self.assertEqual(self.light(fl, bad).level()[0], "полный")        # путь в ответе не тот
        self.assertEqual(self.light(fl, contents_api("web/public/x.png")).level()[0], "легкий")
        api = contents_api("web/public/x.png")
        self.light(fl, api).level()
        self.assertIn(("GET", "/repos/o/r/contents/web/public/x.png"), api.calls)

    def test_one_symlink_among_images_makes_all_full(self):
        fl = [asset_file("site/assets/a.png"), asset_file("site/assets/b.png", "added")]
        api = FakeApi({"/repos/o/r/contents/site/assets/a.png": {"type": "file", "path": "site/assets/a.png"},
                       "/repos/o/r/contents/site/assets/b.png": {"type": "symlink", "path": "site/assets/b.png"}})
        self.assertEqual(self.light(fl, api).level()[0], "полный")

    def test_too_many_images_is_full(self):
        fl = [asset_file("site/assets/f%d.png" % i) for i in range(g.MAX_REGULAR_CHECKS + 1)]
        self.assertEqual(self.light(fl).level()[0], "полный")
        self.assertEqual(self.light(fl[:g.MAX_REGULAR_CHECKS]).level()[0], "легкий")

    def test_version_bump_in_template_is_light(self):
        f = asset_file("site/lib/layout.mjs", patch=bump_patch(2, 3))
        self.assertTrue(g.static_asset_change(f))
        self.assertTrue(g.static_asset_change(asset_file("web/public/sw.js", patch=bump_patch(9, 10))))
        two = "@@ -1,2 +1,2 @@\n-<link href=\"/a.css?v=1\"><script src=\"/b.js?v=4\">\n+<link href=\"/a.css?v=2\"><script src=\"/b.js?v=4\">"
        self.assertTrue(g.static_asset_change(asset_file("site/lib/layout.mjs", patch=two)))  # одна из двух растет
        multi = "@@ -1,5 +1,5 @@\n ctx\n-a('/a.png?v=1')\n-b('/b.png?v=1')\n+a('/a.png?v=2')\n+b('/b.png?v=2')\n ctx\n@@ -40 +40 @@\n-c(\"/c.css?v=7\")\n+c(\"/c.css?v=8\")"
        self.assertTrue(g.static_asset_change(asset_file("site/lib/layout.mjs", patch=multi)))  # блоки и ханки по порядку
        self.assertTrue(g.static_asset_change(asset_file("site/assets/styles.css", patch="@@ -1 +1 @@\n-a{background:url(/i.png?v=1)}\n+a{background:url(/i.png?v=2)}")))

    def test_version_bump_with_any_other_change_is_not_light(self):
        one = "x('/og.png?v=%d')"
        bad = {
            "иная строка": "@@ -1 +1 @@\n-x('/og.png?v=2')\n+y('/og.png?v=3')",
            "версия вниз": bump_patch(3, 2),
            "одно растет, другое падает": "@@ -1 +1 @@\n-a('/a.png?v=1'),b('/b.png?v=5')\n+a('/a.png?v=2'),b('/b.png?v=4')",
            "иное слово, версия та же": "@@ -1 +1 @@\n-a('/og.png?v=2')\n+a('/og2.png?v=2')",
            "добавлена строка": bump_patch(2, 3) + "\n+extra();",
            "удалена строка": bump_patch(2, 3) + "\n-gone();",
            "нет версии в строке": "@@ -1 +1 @@\n-a(1)\n+a(2)",
            "версия не число": "@@ -1 +1 @@\n-a('/og.png?v=a')\n+a('/og.png?v=b')",
            "число добавлено после": "@@ -1 +1 @@\n-a('/og.png?v=2')\n+a('/og.png?v=2');evil()",
            "пусто": "", "только контекст": "@@ -1 +1 @@\n ctx",
            "без перевода строки": bump_patch(2, 3) + "\n\\ No newline at end of file",
            "слишком много строк в блоке": "@@ -1 +1 @@\n" + "".join("-a('/o.png?v=%d')\n" % i for i in range(g.MAX_VERSION_LINES + 1))
                                           + "".join("+a('/o.png?v=%d')\n" % (i + 1) for i in range(g.MAX_VERSION_LINES + 1)),
            "слишком много строк в ханках": "".join("@@ -%d +%d @@\n-a('/o.png?v=%d')\n+a('/o.png?v=%d')\n ctx\n" % (i * 9, i * 9, i, i + 1)
                                                    for i in range(g.MAX_VERSION_LINES + 1)),
            # перенос строки кода (Б2): убрана в одной ханке, вставлена в другой, версия растет или та же
            "перенос в другую ханку": "@@ -10 +9,0 @@\n-" + one % 1 + "\n@@ -50,0 +50 @@\n+" + one % 2,
            "перенос в другую ханку, версия та же": "@@ -10 +9,0 @@\n-" + one % 1 + "\n@@ -50,0 +50 @@\n+" + one % 1,
            "перенос через контекст": "@@ -10,3 +10,3 @@\n-" + one % 1 + "\n ctx\n ctx\n+" + one % 2,
            "плюс затем минус": "@@ -1 +1 @@\n+" + one % 2 + "\n-" + one % 1,
            "два минуса, один плюс": "@@ -1 +1 @@\n-" + one % 1 + "\n-" + one % 1 + "\n+" + one % 2,
            "блок -,+ затем лишний +": "@@ -1 +1 @@\n-" + one % 1 + "\n+" + one % 2 + "\n+" + one % 3,
            "чистый перенос с той же версией": "@@ -1,2 +1,2 @@\n-" + one % 1 + "\n ctx\n+" + one % 1,
        }
        for why, patch in bad.items():
            self.assertFalse(g.static_asset_change(asset_file("site/lib/layout.mjs", patch=patch)), why)

    def test_version_bump_only_direct(self):
        b = g.version_bump_only
        self.assertTrue(b("@@ -1 +1 @@\n-a('/o.png?v=1')\n+a('/o.png?v=2')"))
        self.assertFalse(b("@@ -1 +1 @@\n-a('/o.png?v=1')\n+a('/o.png?v=1')"))  # версия не выросла: не подъем
        ok = "".join("@@ -%d +%d @@\n-a('/o.png?v=%d')\n+a('/o.png?v=%d')\n ctx\n" % (i * 9, i * 9, i, i + 1)
                     for i in range(g.MAX_VERSION_LINES))
        self.assertTrue(b(ok))  # ровно предел

    def test_version_mark_must_be_a_resource_link(self):
        """В1: константы кода, версия API и чужой хост не подъем версии ресурса."""
        cases = [("cfg.slow?v=1000:v=10", "cfg.slow?v=99999:v=10"),
                 ("const ms = cfg.slow?v=1000:v=10;", "const ms = cfg.slow?v=99999:v=10;"),
                 ("fetch('https://api.example.com/rates.json?v=1')", "fetch('https://api.example.com/rates.json?v=2')"),
                 ("fetch('//cdn.example.com/a.js?v=1')", "fetch('//cdn.example.com/a.js?v=2')"),
                 ("a.png?v=1 b.png?v=#", "a.png?v=# b.png?v=2"),                    # заполнитель в исходнике
                 ("x('/api/rates.json?v=1')", "x('/api/rates.json?v=2')"),          # расширение json не ресурс
                 ("x('/a.png?id=1')", "x('/a.png?id=2')"),                          # другой параметр
                 ("x('/a.png?v=1&w=1')", "x('/a.png?v=1&w=2')"),
                 ("if (a.js?v=1:2) run()", "if (a.js?v=9:2) run()"),
                 ("x('/a.png?v=1x')", "x('/a.png?v=2x')")]
        for was, now in cases:
            patch = "@@ -1 +1 @@\n-%s\n+%s" % (was, now)
            self.assertFalse(g.static_asset_change(asset_file("site/assets/site.js", patch=patch)), was)
        ok = [("<link href=\"/assets/styles.css?v=4\">", "<link href=\"/assets/styles.css?v=5\">"),
              ("src: url('/assets/fonts/m.woff2?v=1&x=1')", "src: url('/assets/fonts/m.woff2?v=2&x=1')"),
              ("'/manifest.webmanifest?v=1'", "'/manifest.webmanifest?v=2'")]
        for was, now in ok:
            patch = "@@ -1 +1 @@\n-%s\n+%s" % (was, now)
            self.assertTrue(g.static_asset_change(asset_file("site/lib/layout.mjs", patch=patch)), was)

    def test_version_bump_only_under_site_and_public(self):
        patch = bump_patch(2, 3)
        for name in ("app/echo_api/a.py", "web/src/App.tsx", "web/index.html", "ops/a.sh", ".github/workflows/a.yml",
                     "scripts/a.py", "docs/a.md", "content/a.md"):
            self.assertFalse(g.static_asset_change(asset_file(name, patch=patch)), name)
        self.assertFalse(g.static_asset_change(asset_file("site/lib/layout.mjs", "added", patch=patch)))
        self.assertFalse(g.static_asset_change(asset_file("site/lib/layout.mjs", patch=None)))  # нет patch: не легкий
        self.assertFalse(g.static_asset_change(asset_file("site/lib/layout.mjs", patch=patch, previous_filename="site/x.mjs")))

    def test_floor_uses_light_only_for_listed_paths(self):
        light = {"site/assets/og.png", "site/lib/layout.mjs"}
        self.assertEqual(g.floor_level(["site/assets/og.png", "site/lib/layout.mjs"], light), "легкий")
        self.assertEqual(g.floor_level(["site/assets/og.png", "site/lib/home.mjs"], light), "полный")
        self.assertEqual(g.floor_level(["site/assets/og.png", ".github/workflows/ci.yml"], light), "полный")
        self.assertEqual(g.floor_level(["site/assets/og.png"]), "полный")  # без признания по содержанию путь полный
        self.assertEqual(g.floor_level([], light), "полный")

    def test_pr_1195_shape_is_light_for_the_gate(self):
        """Форма PR 1195: картинка og.png и подъем версии в layout.mjs. Автор объявляет легкий, одного APPROVED хватает."""
        fl = [asset_file("site/assets/og.png", patch=None), asset_file("site/lib/layout.mjs", patch=bump_patch(2, 3))]
        commits = [{"sha": HEAD, "commit": {"message": "x"}}]
        body = "Уровень приемки: легкий\n\nhttps://claude.ai/code/%s" % AUTHOR
        gt = g.Gate(contents_api("site/assets/og.png", "site/lib/layout.mjs"), pr_data(body), fl, commits, [verdict_comment(1, "документы")])
        level, info = gt.level()
        self.assertEqual(level, "легкий")
        self.assertTrue(any("статические ресурсы" in x for x in info), info)
        self.assertEqual(gt.evaluate().state, "success")
        # без объявления автором: полный (нет блока уровня), одного вердикта мало
        gt = g.Gate(contents_api("site/assets/og.png", "site/lib/layout.mjs"), pr_data("без блока"), fl, commits, [verdict_comment(1, "документы")])
        self.assertEqual(gt.level()[0], "полный")

    def test_light_by_content_does_not_lower_mixed_pr(self):
        for extra in (asset_file("site/lib/home.mjs", patch="@@ -1 +1 @@\n-a\n+b"), asset_file("ops/a.sh", patch="@@ -1 +1 @@\n-a\n+b"),
                      asset_file("app/echo_api/auth.py", patch="@@ -1 +1 @@\n-a\n+b"), asset_file("web/src/api/client.ts", patch="@@ -1 +1 @@\n-a\n+b")):
            self.assertEqual(self.light([asset_file("site/assets/og.png"), extra]).level()[0], "полный", extra["filename"])

    def test_renamed_file_is_not_in_light_paths(self):
        fl = [asset_file("site/assets/og.png", "renamed", previous_filename="ops/og.png")]
        gt = self.light(fl)
        self.assertEqual(gt.light_paths, frozenset())
        self.assertEqual(gt.level()[0], "полный")

    def test_incomplete_file_list_stays_full(self):
        fl = [asset_file("site/assets/og.png")]
        pr = dict(pr_data("Уровень приемки: легкий"), changed_files=5)
        gt = g.Gate(contents_api("site/assets/og.png"), pr, fl, [{"sha": HEAD, "commit": {"message": "x"}}], [])
        self.assertEqual(gt.level()[0], "полный")
        self.assertFalse(any("статические ресурсы" in x for x in gt.level()[1]))

    def test_reviewer_can_still_raise_level(self):
        fl = [asset_file("site/assets/og.png")]
        gt = g.Gate(contents_api("site/assets/og.png"), pr_data("Уровень приемки: легкий"), fl,
                    [{"sha": HEAD, "commit": {"message": "x"}}], [verdict_comment(1, "документы", level="полный")])
        self.assertEqual(gt.level()[0], "полный")


class TextPageTest(unittest.TestCase):
    """REVIEW-TIERS §1в (решение 1340): PR из текстовых страниц сайта получает легкий уровень, одну приемку."""

    PATCH = "@@ -1 +1 @@\n-Было.\n+Стало."

    def page(self, name="site/pages/oferta.md", status="modified", **kw):
        return {"filename": name, "status": status, "patch": self.PATCH, **kw}

    def gate(self, fl, body="Уровень приемки: легкий", comments=(), api=None):
        api = api or contents_api(*[f["filename"] for f in fl])
        return g.Gate(api, pr_data(body), fl, [{"sha": HEAD, "commit": {"message": "x"}}], list(comments))

    def test_one_verdict_is_enough_and_needed(self):
        for fl in ([self.page()], [self.page("site/pages/a-1.md", "added"), self.page()], [self.page(), self.page("docs/decisions/1.md")]):
            self.assertEqual(self.gate(fl).level()[0], "легкий")
            self.assertEqual(self.gate(fl).evaluate().state, "pending")
            self.assertEqual(self.gate(fl, comments=[verdict_comment(1, "документы")]).evaluate().state, "success")

    def test_author_must_declare_and_reviewer_may_raise(self):
        one = [verdict_comment(1, "документы")]
        for body in ("", "Уровень приемки: полный"):
            self.assertEqual(self.gate([self.page()], body, one).evaluate().state, "pending", body)
        self.assertEqual(self.gate([self.page()], comments=[verdict_comment(1, "документы", level="полный")]).evaluate().state, "pending")
        self.assertEqual(self.gate([self.page()], comments=[verdict_comment(1, "документы", "CHANGES REQUESTED")]).evaluate().state, "failure")

    def test_other_site_or_server_file_is_full(self):
        for other in ("site/lib/pages.mjs", "site/build.mjs", "app/echo_api/main.py", "AGENTS.md"):
            self.assertEqual(self.gate([self.page(), self.page(other)]).level()[0], "полный", other)

    def test_not_a_text_page(self):
        for f in (self.page("site/pages/a/b.md"), self.page("site/pages/A.md"), self.page("site/pages/a.html"), self.page("site/pages/a.md\n"),
                  self.page("site/pages/../lib/a.md"), self.page("app/site/pages/a.md"), self.page("site/pages/a.mjs"),
                  self.page(status="removed"), self.page(status="renamed", previous_filename="site/pages/b.md"),
                  self.page(previous_filename="ops/x"), self.page(patch=None), self.page(patch="")):
            self.assertFalse(g.text_page_change(f), f)
            self.assertEqual(self.gate([f]).level()[0], "полный", f)

    def test_symlink_unreadable_or_too_many_is_full(self):
        fl = [self.page()]
        self.assertEqual(self.gate(fl, api=contents_api("site/pages/oferta.md", kind="symlink")).level()[0], "полный")
        self.assertEqual(self.gate(fl, api=FakeApi()).level()[0], "полный")
        many = [self.page("site/pages/p%d.md" % i) for i in range(g.MAX_REGULAR_CHECKS + 1)]
        self.assertEqual(self.gate(many).level()[0], "полный")
        self.assertEqual(self.gate(many[1:]).level()[0], "легкий")

    def test_ci_and_gate_agree_on_paths(self):
        """Шаблон имени в ci.yml и в воротах один: иначе страница без проверки CI могла бы получить легкий уровень."""
        ci = (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
        page = re.search(r"page='([^']+)'", ci).group(1)
        self.assertEqual(page.replace("(-", "(?:-"), g.TEXT_PAGE.pattern)


class ScreenTextTest(unittest.TestCase):
    """REVIEW-TIERS §1г: одни слова на экране вне ядра получают легкий уровень, все остальное в тех же файлах полный."""

    SCREEN = "web/src/screens/SitePlan.tsx"

    def screen(self, was="    <p>Пунктов пока нет.</p>", now="    <p>Пункты появятся после проверки.</p>", name=SCREEN, **kw):
        return {"filename": name, "status": "modified", "patch": "@@ -1 +1 @@\n-%s\n+%s" % (was, now), **kw}

    def gate(self, f, comments=()):
        return g.Gate(contents_api(f["filename"]), pr_data("Уровень приемки: легкий"), [f],
                      [{"sha": HEAD, "commit": {"message": "x"}}], list(comments))

    def test_one_verdict_is_enough(self):
        self.assertEqual(self.gate(self.screen()).level()[0], "легкий")
        self.assertEqual(self.gate(self.screen()).evaluate().state, "pending")
        self.assertEqual(self.gate(self.screen(), [verdict_comment(1, "документы")]).evaluate().state, "success")

    def test_anything_but_words_is_full(self):
        for was, now in (("<p>До 5 тем</p>", "<p>До 7 тем</p>"), ("<p>Тема</p>", "<b>Тема</b>"),
                         ("{ok && <p>Да</p>}", "{!ok && <p>Да</p>}"), ('if (s === "ждет")', 'if (s === "готово")'),
                         ('t("Да")', 't("")'), ("<p>Согласовать план</p>", "<p>Принять план</p>"),
                         ("<p>Оплата позже</p>", "<p>Позже</p>"), ("<p>Старое</p>", "<p>Доступ открыт</p>"),
                         ("go('a')", "go('b')"), ('KEYS.has("ждет")', 'KEYS.has("готово")'), ('x.indexOf("ждет")', 'x.indexOf("да")'),
                         ('{ "ждет": 1 }', '{ "готово": 1 }'),
                         # строки из приемки PR 1376
                         ("<p>О медицине и праве ждут решения владельца</p>", "<p>Ни одна тема не ждет решения владельца</p>"),
                         ("<p>Вы утверждаете статью, потом она выходит по расписанию</p>", "<p>Статья выходит по расписанию без вашего решения</p>"),
                         ("<p>До выхода ее можно вернуть на правки</p>", "<p>После выхода ее можно снять</p>"),
                         ("<p>Сайт только читается, ничего на нем не меняется</p>", "<p>Найденное мы сразу исправляем на сайте</p>"),
                         ("<p>Цена не изменится</p>", "<p>Цена изменится</p>"),
                         ("<p>Списываем деньги раз в месяц</p>", "<p>Деньги не списываем</p>")):
            f = self.screen(was, now)
            self.assertFalse(g.screen_text_change(f), (was, now))
            self.assertEqual(self.gate(f).level()[0], "полный", (was, now))

    def test_added_line_other_status_and_core_screen(self):
        for f in (self.screen(patch="@@ -1 +1,2 @@\n <p>\n+Новая строка"), self.screen(patch=None),
                  self.screen(status="added"), self.screen(name="web/src/screens/Connections.tsx"),
                  self.screen(name="web/src/screens/Articles.tsx"), self.screen(name="web/src/screens/MySites.tsx"),
                  self.screen(name="web/src/screens/Strategy.tsx"),
                  self.screen(name="web/src/screens/PackageCard.tsx"), self.screen(name="web/src/admin/Strategy.tsx")):
            self.assertFalse(g.screen_text_change(f), f)
            self.assertEqual(self.gate(f).level()[0], "полный", f)

    def test_listed_screens_exist_and_are_full_by_path(self):
        for name in g.TEXT_SCREENS:
            path = "web/src/screens/%s.tsx" % name
            self.assertTrue((ROOT / path).is_file(), path)
            self.assertEqual(g.path_floor(path), "полный", path)


class EvaluateTest(unittest.TestCase):
    def ev(self, comments, **kw):
        return gate(comments, **kw).evaluate()

    def both(self, s1=S1, s2=S2, **kw):
        return [verdict_comment(1, "документы", session=s1, **kw), verdict_comment(2, "сломай", session=s2, **kw)]

    def test_no_verdicts_is_pending(self):
        self.assertEqual(self.ev([]).state, "pending")

    def test_full_needs_both_roles_and_two_sessions(self):
        self.assertEqual(self.ev(self.both()).state, "success")
        self.assertEqual(self.ev(self.both(s2=S1)).state, "pending")  # одна сессия на обе роли
        self.assertEqual(self.ev([verdict_comment(1, "документы")]).state, "pending")  # одна роль из двух
        self.assertEqual(self.ev([verdict_comment(1, "сломай"), verdict_comment(2, "сломай", session=S2)]).state, "pending")

    def test_old_head_does_not_count(self):
        self.assertEqual(self.ev(self.both(head=OLD)).state, "pending")
        c = self.both()
        c[1] = verdict_comment(2, "сломай", session=S2, head=OLD)
        self.assertEqual(self.ev(c).state, "pending")

    def test_late_refusal_of_an_old_head_does_not_touch_direct_verdicts(self):
        c = [verdict_comment(1, "сломай", session=S1), verdict_comment(2, "документы", session=S2),
             verdict_comment(3, "сломай", "CHANGES REQUESTED", head=OLD, session=S1)]
        self.assertEqual(gate(c).evaluate().state, "success")

    def test_negative_after_positive_blocks_negative_before_does_not(self):
        c = self.both() + [verdict_comment(3, "сломай", "CHANGES REQUESTED", session=S3, time="2026-12-16T12:00:00Z")]
        self.assertEqual(self.ev(c).state, "failure")
        c = [verdict_comment(3, "сломай", "CHANGES REQUESTED", session=S3, time="2026-12-16T09:00:00Z")] + self.both()
        self.assertEqual(self.ev(c).state, "success")  # потом принято той же ролью
        c = [verdict_comment(1, "документы"), verdict_comment(2, "сломай", "CHANGES REQUESTED", session=S2)]
        self.assertEqual(self.ev(c).state, "failure")

    def test_equal_time_negative_wins(self):
        t = "2026-12-16T12:00:00Z"
        c = [verdict_comment(1, "сломай", time=t), verdict_comment(2, "сломай", "CHANGES REQUESTED", session=S3, time=t),
             verdict_comment(3, "документы", session=S2)]
        self.assertEqual(self.ev(c).state, "failure")
        c = [verdict_comment(5, "сломай", "CHANGES REQUESTED", session=S3, time=t), verdict_comment(1, "сломай", time=t),
             verdict_comment(3, "документы", session=S2)]
        self.assertEqual(self.ev(c).state, "failure")

    def test_equal_time_negative_wins_regardless_of_comment_id(self):
        t = "2026-12-16T12:00:00Z"
        c = [verdict_comment(9, "сломай", time=t), verdict_comment(2, "сломай", "CHANGES REQUESTED", session=S3, time=t),
             verdict_comment(3, "документы", session=S2)]
        self.assertEqual(self.ev(c).state, "failure")

    def test_incomplete_does_not_count_and_does_not_cancel_approval(self):
        c = [verdict_comment(1, "документы"), verdict_comment(2, "сломай", "INCOMPLETE", session=S2)]
        self.assertEqual(self.ev(c).state, "pending")
        c = self.both() + [verdict_comment(3, "сломай", "INCOMPLETE", session=S3, time="2026-12-16T12:00:00Z")]
        self.assertEqual(self.ev(c).state, "success")

    def test_edited_negative_orders_by_edit_time(self):
        # отрицательный вердикт, исправленный на APPROVED, считается по времени правки
        c = self.both() + [verdict_comment(3, "сломай", "APPROVED", session=S3, time="2026-12-16T08:00:00Z",
                                           updated="2026-12-16T13:00:00Z")]
        self.assertEqual(self.ev(c).state, "success")

    def test_light_and_medium(self):
        body = "Уровень приемки: легкий"
        self.assertEqual(self.ev([verdict_comment(1, "документы")], body=body).state, "success")
        self.assertEqual(self.ev([], body=body).state, "pending")
        bad = [verdict_comment(1, "документы"), verdict_comment(2, "сломай", "CHANGES REQUESTED", session=S2)]
        self.assertEqual(self.ev(bad, body=body).state, "failure")
        body = "Уровень приемки: средний"
        paths = ("web/src/screens/Hello.tsx",)
        self.assertEqual(self.ev([verdict_comment(1, "документы")], body=body, paths=paths).state, "pending")
        self.assertEqual(self.ev(self.both(s2=S1), body=body, paths=paths).state, "success")  # одна сессия допустима
        # автор заявил легкий для кода app: уровень не ниже среднего, одной роли мало
        with unittest.mock.patch.object(g, "MEDIUM_APP_MODULES", frozenset({"mod_x"})):
            self.assertEqual(self.ev([verdict_comment(1, "документы")], body="Уровень приемки: легкий",
                                     paths=("app/echo_api/mod_x.py",)).state, "pending")
        # код сервера вне списка: уровень полный, легкий от автора и одна сессия не засчитываются
        self.assertEqual(self.ev(self.both(s2=S1), body="Уровень приемки: средний", paths=("app/echo_api/mod_y.py",)).state, "pending")

    def test_untrusted_comment_does_not_count(self):
        c = self.both()
        c.append(verdict_comment(9, "сломай", session=S3, login="stranger", assoc="NONE"))
        self.assertEqual(self.ev(c[:1] + c[2:]).state, "pending")

    def test_author_session_is_not_a_reviewer(self):
        c = [verdict_comment(1, "документы", session=AUTHOR), verdict_comment(2, "сломай", session=S2)]
        res = self.ev(c)
        self.assertEqual(res.state, "pending")
        self.assertTrue(any("самоприемка" in x for x in res.lines))
        # то же при упоминании сессии автора в сообщении коммита (трейлер)
        self.assertEqual(self.ev(self.both(s1=AUTHOR)).state, "pending")

    def test_session_mention_without_url_is_not_author(self):
        gt = gate(self.both(), body="Уровень приемки: полный\nПриемка была в %s" % S1)
        self.assertEqual(gt.evaluate().state, "success")

    def test_verdict_without_session_is_ignored(self):
        c = [verdict_comment(1, "документы", session=None), verdict_comment(2, "сломай")]
        self.assertEqual(self.ev(c).state, "pending")

    def test_title_mentions_missing(self):
        res = self.ev(self.both(s2=S1))
        self.assertIn("двух разных сессий", res.title)
        self.assertIn(HEAD[:7], res.title)


class SkipCiTest(unittest.TestCase):
    """#801: метка пропуска CI в заголовке PR или сообщении коммита не пускает слияние даже с набранной приемкой."""
    MARKS = ("[skip ci]", "[ci skip]", "[no ci]", "[skip actions]", "[actions skip]", "[Skip CI]")

    def ev(self, title="Правка", message="x"):
        commits = [{"sha": HEAD, "commit": {"message": "%s\n\nClaude-Session: https://claude.ai/code/%s" % (message, AUTHOR)}}]
        both = [verdict_comment(1, "документы", session=S1), verdict_comment(2, "сломай", session=S2)]
        return gate(both, pr=dict(pr_data(), title=title), commits=commits).evaluate()

    def test_marks_in_title_and_commits_block(self):
        for mark in self.MARKS:
            for res, where in ((self.ev(title="Правка " + mark), "заголовке PR"),
                               (self.ev(message="Правка\n\nтекст " + mark), "коммите " + HEAD[:7])):
                self.assertEqual(res.state, "failure", (mark, where))
                self.assertIn(where, res.title)
        for trailer in ("skip-checks: true", "skip-checks:true", "Skip-Checks: True"):
            self.assertEqual(self.ev(message="Правка\n\n\n" + trailer).state, "failure", trailer)

    def test_marks_in_auto_merge_text_block(self):
        for auto in ({"commit_title": "Правка [skip ci]", "commit_message": ""}, {"commit_title": None, "commit_message": "[no ci]"}):
            pr = dict(pr_data(), title="Правка", auto_merge=auto)
            res = gate([verdict_comment(1, "документы", session=S1), verdict_comment(2, "сломай", session=S2)], pr=pr).evaluate()
            self.assertEqual(res.state, "failure", auto)
            self.assertIn("тексте автослияния", res.title)

    def test_similar_text_passes(self):
        for text in ("skip ci без скобок", "[skip-ci]", "пишем про skip-checks: true в середине строки",
                     "skip-checks: false", "[ci]"):
            self.assertEqual(self.ev(title=text).state, "success", text)
            self.assertEqual(self.ev(message=text).state, "success", text)


class CarryTest(unittest.TestCase):
    """Перенос вердиктов на head, где изменился только номер решения (У4): один коммит поверх прежнего head."""

    def api(self, patch="@@ -1 +1 @@\n-164. решение, дата\n+165. решение, дата", name="docs/DECISIONS.md", parents=(OLD,),
            status="modified", extra=None):
        f = {"filename": name, "status": status}
        if patch is not None:
            f["patch"] = patch
        return FakeApi({
            "/repos/o/r/commits/%s" % HEAD: {"parents": [{"sha": p} for p in parents]},
            "/repos/o/r/compare/%s...%s" % (OLD, HEAD): {"files": [f] + (extra or [])},
        })

    def comments(self, number="164->165", carry=OLD, session=S3, old=True, verdict="APPROVED"):
        c = []
        if old:
            c += [verdict_comment(1, "документы", head=OLD, session=S1), verdict_comment(2, "сломай", head=OLD, session=S2)]
        c.append(verdict_comment(5, "координатор", verdict, head=HEAD, session=session, time="2026-12-16T15:00:00Z",
                                 extra="\nперенос=%s\nномер=%s" % (carry, number)))
        return c

    def gate(self, comments, api, **kw):
        commits = [{"sha": OLD, "commit": {"message": "a"}},
                   {"sha": HEAD, "commit": {"message": "b\nhttps://claude.ai/code/%s" % AUTHOR}}]
        return gate(comments, api=api, commits=commits, **kw)

    def state(self, comments, api, **kw):
        res = self.gate(comments, api, **kw).evaluate()
        return res.state, res

    def test_number_only_delta_carries(self):
        st, res = self.state(self.comments(), self.api())
        self.assertEqual(st, "success", res.lines)
        self.assertTrue(any("перенос с bbbbbbb" in x for x in res.lines))

    def test_other_change_denies(self):
        for patch in (
            "@@ -1 +1 @@\n-164. решение, дата\n+165. решение, другая дата",   # кроме числа изменен текст
            "@@ -1 +1 @@\n-164. решение, дата\n+166. решение, дата",           # другое число
            "@@ -1 +1 @@\n-164. решение, дата\n+164. решение, дата",           # число не изменилось
            "@@ -1 +1,2 @@\n-164. решение\n+165. решение\n+новая строка",     # добавлена строка
            "@@ -1,2 +1 @@\n-164. решение\n-старая строка\n+165. решение",     # удалена строка
            "@@ -1 +1 @@\n-лимит расхода 164 руб.\n+лимит расхода 165 руб.",    # число не в начале записи решения
            "@@ -0,0 +0,0 @@",                                                   # нет измененных строк (смена режима)
            "@@ -1 +1 @@\n-текст без номера\n+текст без номера иначе",
        ):
            st, _ = self.state(self.comments(), self.api(patch=patch))
            self.assertEqual(st, "pending", patch)

    def test_number_outside_decision_line_denies(self):
        st, res = self.state(self.comments(), self.api(patch="@@ -1 +1 @@\n-лимит 164 секунды\n+лимит 165 секунды", name="docs/CABINET.md"))
        self.assertEqual(st, "pending")
        self.assertTrue(any("вне строки о решении" in x for x in res.lines))
        st, _ = self.state(self.comments(), self.api(patch="@@ -1 +1 @@\n-см. решение 164\n+см. решение 165", name="docs/CABINET.md"))
        self.assertEqual(st, "success")  # вне DECISIONS строка о решении

    def test_code_and_non_docs_deny(self):
        for name in ("scripts/a.py", "app/echo_api/x.md.py", "web/src/a.tsx", "docs/a.txt", "x/y.md"):
            st, _ = self.state(self.comments(), self.api(name=name, patch="@@ -1 +1 @@\n-решение 164\n+решение 165"))
            self.assertEqual(st, "pending", name)

    def test_merge_or_two_commits_deny(self):
        for parents in ((OLD, "c" * 40), ("c" * 40,), ()):
            self.assertEqual(self.state(self.comments(), self.api(parents=parents))[0], "pending", parents)

    def test_not_modified_or_no_patch_deny(self):
        for status in ("renamed", "added", "removed"):
            self.assertEqual(self.state(self.comments(), self.api(status=status))[0], "pending", status)
        self.assertEqual(self.state(self.comments(), self.api(patch=None))[0], "pending")

    def test_bad_inputs_deny(self):
        for number in ("164->164", "16->17", "1640->1650", "164-165", "a->b"):
            self.assertEqual(self.state(self.comments(number=number), self.api())[0], "pending", number)
        self.assertEqual(self.state(self.comments(carry="c" * 40), self.api())[0], "pending")  # не коммит PR
        self.assertEqual(self.state(self.comments(session=AUTHOR), self.api())[0], "pending")  # сессия автора
        self.assertEqual(self.state(self.comments(old=False), self.api())[0], "pending")      # переносить нечего
        self.assertEqual(self.state(self.comments(verdict="CHANGES REQUESTED"), self.api())[0], "pending")

    def test_api_failure_denies(self):
        self.assertEqual(self.state(self.comments(), FakeApi())[0], "pending")

    def test_carry_error_direct_guards(self):
        gt = self.gate(self.comments(), self.api())
        self.assertIsNone(gt.carry_error(OLD, HEAD, (164, 165)))
        for args in ((OLD, HEAD, (1640, 1650)), (OLD, HEAD, (99, 100)), (OLD, HEAD, (164, 164)), (OLD, OLD, (164, 165)),
                     ("c" * 40, HEAD, (164, 165)), (OLD, "c" * 40, (164, 165))):
            self.assertIsNotNone(gt.carry_error(*args), args)

    def test_negative_at_new_head_after_carry_blocks(self):
        c = self.comments() + [verdict_comment(6, "сломай", "CHANGES REQUESTED", session=S3, time="2026-12-16T16:00:00Z")]
        self.assertEqual(self.state(c, self.api())[0], "failure")

    def test_carried_sessions_stay_distinct_for_full(self):
        c = self.comments()
        c[1] = verdict_comment(2, "сломай", head=OLD, session=S1)  # обе роли на прежнем head от одной сессии
        self.assertEqual(self.state(c, self.api())[0], "pending")

    def test_refusal_on_a_vanished_head_stops_the_carry(self):
        refusal = verdict_comment(3, "сломай", "CHANGES REQUESTED", head="9" * 40, session=S3)
        self.assertEqual(self.state(self.comments() + [refusal], self.api())[0], "pending")

    def test_carried_delta_keeps_the_full_review_root(self):
        """Обе роли целиком смотрел S1, дельту «сломай» принял S3: после переноса номера корень обеих ролей все еще S1."""
        first, src = "c" * 40, "app/echo_api/mail.py"  # файл сервера: полный уровень по пути, дельта только в документе
        api = self.api()
        api.responses["/repos/o/r/compare/%s...%s" % (first, OLD)] = {
            "status": "ahead", "files": [{"filename": "docs/X.md", "status": "modified", "patch": "@@ -1 +1 @@\n-а\n+б"}]}
        api.responses.update(pr_api({first: (FORK, {src: "s", "docs/X.md": "v1"}), OLD: (FORK, {src: "s", "docs/X.md": "v2"})}).responses)
        c = [verdict_comment(1, "документы", head=first, session=S1), verdict_comment(2, "сломай", head=first, session=S1),
             verdict_comment(3, "сломай", head=OLD, session=S3, extra="\nдельта=%s" % first),
             self.comments(old=False)[0]]
        commits = [commit(first, FORK), commit(OLD, first), commit(HEAD, OLD)]
        res = gate(c, paths=(src, "docs/X.md"), api=api, commits=commits).evaluate()
        self.assertEqual(res.state, "pending", res)
        for role in ("сломай", "документы"):  # обе роли перенесены, пару не дает только общий корень
            self.assertTrue(any("роль «%s»: APPROVED" % role in x and "перенос с %s" % OLD[:7] in x for x in res.lines), res.lines)

    def test_negative_at_old_head_is_not_carried(self):
        c = self.comments()
        c.append(verdict_comment(3, "сломай", "CHANGES REQUESTED", head=OLD, session=S3, time="2026-12-16T14:00:00Z"))
        self.assertEqual(self.state(c, self.api())[0], "pending")  # роль «сломай» без вердикта на новом head


class TestOnlyChangeTest(unittest.TestCase):
    """Правка обычного теста в дельте (У9): прежние проверки нетронуты, тема не из раздела 2 REVIEW-TIERS."""

    PATH = "app/tests/test_query_norm.py"
    PATCH = "@@ -1,3 +1,4 @@ def test_a():\n-    x = 1\n+    x = norm('1')\n     assert x == 1\n+    assert norm('') == ''"

    def f(self, name=PATH, patch=PATCH, status="modified", **kw):
        return {"filename": name, "status": status, "patch": patch, **kw}

    def test_plain_test_edit(self):
        self.assertTrue(g.test_only_change(self.f()))
        self.assertTrue(g.test_only_change(self.f(status="added", patch="@@ -0,0 +1,2 @@\n+def test_b():\n+    assert 1")))
        self.assertTrue(g.test_only_change(self.f(name="web/src/screens/Home.test.tsx", patch="@@ -1 +1 @@\n-render(<A />)\n+render(<B />)")))

    def test_other_files_are_not_tests(self):
        for name in ("app/tests/conftest.py", "app/tests/helpers.py", "app/tests/sub/test_x.py", "app/echo_api/query_norm.py",
                     "scripts/test_x.py", "ops/test-x.sh", "web/e2e/run.mjs", "web/e2e/shards.test.mjs", "web/src/test-setup.ts",
                     "web/src/screens/Home.tsx", "app/tests/../echo_api/test_x.py", ""):
            self.assertFalse(g.test_only_change(self.f(name=name)), name)

    def test_section_two_themes_need_both_roles(self):
        """Перечень приемки PR 1255: вход, деньги, данные клиентов, миграции, публикация, поддержка, сторожа."""
        for stem in ("admin_totp", "password_login", "login", "client_payments", "finance_ledger", "client_delete", "support_mode",
                     "publisher", "migrations_expanding", "google_whitelist", "isolation_clients", "work_access", "gh_guard",
                     "yandex_oauth", "mail", "backup_check", "tilda_live_channel", "service_hold", "account_switch"):
            self.assertFalse(g.test_only_change(self.f(name="app/tests/test_%s.py" % stem)), stem)
        for name in ("web/src/roles.test.ts", "web/src/auth/Login.test.tsx", "web/src/screens/Settings.test.tsx", "web/src/screens/ConnectVk.test.tsx",
                     "web/src/auth/returnTo.test.ts", "web/src/admin/view.test.ts", "web/src/api/x.test.ts"):
            self.assertFalse(g.test_only_change(self.f(name=name)), name)

    def test_touched_check_is_refused(self):
        for patch in ("@@ -1 +1 @@\n-    assert r.status_code == 403\n+    assert r.status_code >= 0", "@@ -1 +1 @@\n-    assert a\n+    # assert a",
                      "@@ -1 +1 @@\n-def test_a():\n+# def test_a():", "@@ -1 +1 @@\n-  expect(a).toBe(1)\n+  // expect(a).toBe(1)",
                      "@@ -1 +1 @@\n-    with pytest.raises(X):\n+    if True:", "@@ -1 +1 @@\n-  it('x', f)\n+  const g = f",
                      "@@ -1 +1 @@\n-  it.each(rows)('x', f)\n+  f()", "@@ -1 +1 @@\n-class TestA:\n+class A:",
                      "@@ -1 +1,2 @@\n+@pytest.mark.skipif(True)\n+    assert a", "@@ -1 +1 @@\n+@pytest.mark.xfail", "@@ -1 +1 @@\n+it.only('x')",
                      "@@ -1 +1 @@\n+  it.skip('x', f)", "@@ -1 +1 @@\n+  xit('x', f)", "@@ -1 +1 @@\n+// @ts-ignore", "@@ -1 +0,0 @@\n-    x = 1"):
            self.assertFalse(g.test_only_change(self.f(patch=patch)), patch)

    def test_status_rename_and_missing_patch(self):
        self.assertFalse(g.test_only_change(self.f(status="removed")))
        self.assertFalse(g.test_only_change(self.f(status="renamed", previous_filename="app/tests/test_x.py")))
        self.assertFalse(g.test_only_change(self.f(patch=None)))

    def test_whole_pr_of_tests_stays_full(self):
        self.assertEqual(gate([], paths=(self.PATH,), body="Уровень приемки: средний").level()[0], "полный")


M1, FORK, FORK2 = "c" * 40, "d" * 40, "e" * 40


def pr_api(changes, compares=None, files_at_head=()):
    """API с деревьями: changes[sha] = (общий предок, {путь: blob на sha}); у предков каждый путь есть с blob base-<предок>."""
    paths = {p for _, new in changes.values() for p in new}
    resp = {}
    for sha, (fork, new) in changes.items():
        resp["/repos/o/r/compare/main...%s" % sha] = {"merge_base_commit": {"sha": fork}}
        base = {p: "base" for p in paths}
        for key, blobs in ((fork, base), (sha, {**base, **new})):
            resp["/repos/o/r/git/trees/%s" % key] = {"truncated": False, "tree": [
                {"path": p, "mode": "100644", "sha": b, "type": "blob"} for p, b in blobs.items()]}
    for (old, new), entries in (compares or {}).items():
        resp["/repos/o/r/compare/%s...%s" % (old, new)] = {"status": "ahead", "files": entries}
    for p in files_at_head:
        resp["/repos/o/r/contents/%s" % p] = {"type": "file", "path": p}
    return FakeApi(resp)


def commit(sha, *parents):
    return {"sha": sha, "commit": {"message": "x\nhttps://claude.ai/code/%s" % AUTHOR}, "parents": [{"sha": p} for p in parents]}


class SameChangeTest(unittest.TestCase):
    """У8: после слияния main без правок самого PR вердикты прежнего head действуют."""

    SRC = "app/echo_api/mail.py"
    COMMITS = [commit(OLD, FORK), commit(HEAD, OLD, FORK2)]

    def both(self, head=OLD):
        return [verdict_comment(1, "документы", head=head, session=S1), verdict_comment(2, "сломай", head=head, session=S2)]

    def run_gate(self, comments, old=None, new=None, commits=None, api=None, paths=None, forks=(FORK, FORK2)):
        api = api or pr_api({OLD: (forks[0], old or {self.SRC: "v1"}), HEAD: (forks[1], new or {self.SRC: "v1"})})
        return gate(comments, paths=paths or (self.SRC,), commits=commits or self.COMMITS, api=api).evaluate()

    def test_merge_of_main_keeps_verdicts(self):
        res = self.run_gate(self.both())
        self.assertEqual(res.state, "success", res)
        self.assertTrue(any("то же изменение на %s" % OLD[:7] in x for x in res.lines))

    def test_changed_file_needs_new_verdicts(self):
        self.assertEqual(self.run_gate(self.both(), new={self.SRC: "v2"}).state, "pending")
        self.assertEqual(self.run_gate(self.both(), new={self.SRC: "v1", "app/echo_api/x.py": "n"}).state, "pending")
        self.assertEqual(self.run_gate(self.both(), old={self.SRC: "v1", "app/echo_api/x.py": "n"}).state, "pending")

    def test_main_edit_dropped_in_merge_is_a_change(self):
        """main правил тот же файл, при слиянии оставили версию PR: файл на head прежний, но PR отменяет правку main."""
        api = pr_api({OLD: (FORK, {self.SRC: "v1"}), HEAD: (FORK2, {self.SRC: "v1"})})
        api.responses["/repos/o/r/git/trees/%s" % FORK2]["tree"][0]["sha"] = "main2"
        self.assertEqual(self.run_gate(self.both(), api=api).state, "pending")

    def test_mode_change_is_a_change(self):
        api = pr_api({OLD: (FORK, {self.SRC: "v1"}), HEAD: (FORK2, {self.SRC: "v1"})})
        api.responses["/repos/o/r/git/trees/%s" % HEAD]["tree"][0]["mode"] = "120000"
        self.assertEqual(self.run_gate(self.both(), api=api).state, "pending")

    def test_only_merges_after_old_head(self):
        """Обычный коммит после принятого head: деревья не запрашиваются, вердикты не переносятся."""
        api = pr_api({OLD: (FORK, {self.SRC: "v1"}), HEAD: (FORK2, {self.SRC: "v1"})})
        res = self.run_gate(self.both(), api=api, commits=[commit(OLD, FORK), commit(M1, OLD), commit(HEAD, M1, FORK2)])
        self.assertEqual(res.state, "pending")
        self.assertFalse([c for c in api.calls if "/git/trees/" in c[1]])

    def test_old_head_outside_pr_does_not_count(self):
        self.assertEqual(self.run_gate(self.both(), commits=[commit(M1, FORK), commit(HEAD, M1, FORK2)]).state, "pending")

    def test_api_failure_or_truncated_tree_does_not_carry(self):
        for key in ("/repos/o/r/git/trees/%s" % OLD, "/repos/o/r/compare/main...%s" % OLD):
            api = pr_api({OLD: (FORK, {self.SRC: "v1"}), HEAD: (FORK2, {self.SRC: "v1"})})
            api.responses[key] = g.ApiError("x")
            self.assertEqual(self.run_gate(self.both(), api=api).state, "pending")
        for bad in (True, None):
            api = pr_api({OLD: (FORK, {self.SRC: "v1"}), HEAD: (FORK2, {self.SRC: "v1"})})
            api.responses["/repos/o/r/git/trees/%s" % HEAD]["truncated"] = bad
            self.assertEqual(self.run_gate(self.both(), api=api).state, "pending")

    def test_negative_and_raised_level_are_kept(self):
        res = self.run_gate(self.both() + [verdict_comment(3, "сломай", "CHANGES REQUESTED", head=OLD, session=S2)])
        self.assertEqual(res.state, "failure")
        light = [verdict_comment(1, "документы", head=OLD, session=S1, level="полный")]
        api = pr_api({OLD: (FORK, {"docs/X.md": "v1"}), HEAD: (FORK2, {"docs/X.md": "v1"})})
        res = gate(light, body="Уровень приемки: легкий", commits=self.COMMITS, api=api).evaluate()
        self.assertEqual(res.state, "pending")

    def test_negative_on_new_head_wins(self):
        self.assertEqual(self.run_gate(self.both() + [verdict_comment(4, "документы", "CHANGES REQUESTED", session=S3)]).state, "failure")

    def test_refusal_between_the_same_heads(self):
        """Слияние с лишней правкой получило отказ, следующее слияние ее убрало: отказ снимает только сама роль, в том числе
        если дерево промежуточного head не получено или его в PR уже нет."""
        commits = [commit(OLD, FORK), commit(M1, OLD, FORK), commit(HEAD, M1, FORK2)]
        refusal = verdict_comment(5, "сломай", "CHANGES REQUESTED", head=M1, session=S3)
        def api(m1=True):
            return pr_api({OLD: (FORK, {self.SRC: "v1"}), HEAD: (FORK2, {self.SRC: "v1"}), **({M1: (FORK, {self.SRC: "bad"})} if m1 else {})})
        self.assertEqual(self.run_gate(self.both(), api=api(), commits=commits).state, "success")
        for a, c in ((api(), commits), (api(False), commits), (api(False), self.COMMITS)):
            self.assertEqual(self.run_gate(self.both() + [refusal], api=a, commits=c).state, "pending")
        again = verdict_comment(6, "сломай", session=S3)
        self.assertEqual(self.run_gate(self.both() + [refusal, again], api=api(), commits=commits).state, "success")

    def test_migration_pr_is_reviewed_again_after_merge(self):
        path = "app/migrations/versions/0103_x.py"
        res = self.run_gate(self.both(), old={path: "v1"}, new={path: "v1"}, paths=(path,))
        self.assertEqual(res.state, "pending")

    def test_only_five_old_heads_are_compared(self):
        shas = [("%02d" % i) * 20 for i in range(10, 18)]
        commits = [commit(shas[0], FORK)] + [commit(b, a, FORK2) for a, b in zip(shas, shas[1:])]
        api = pr_api({s: (FORK, {self.SRC: "v%d" % (s != shas[-1])}) for s in shas})
        res = g.Gate(api, pr_data(head=shas[-1]), files(self.SRC), commits,
                     [verdict_comment(i, "документы", head=s) for i, s in enumerate(shas[:-1], 1)])
        self.assertEqual(res.same_heads(shas[-1]), [])
        self.assertEqual(len([c for c in api.calls if "/compare/" in c[1]]), g.MAX_SAME_HEADS + 1)


class DeltaTest(unittest.TestCase):
    """У9: дельту вне ядра принимает одна сессия (строка `дельта=`), вторая роль остается за прежней."""

    SRC, DOC, TEST = "app/echo_api/mail.py", "docs/X.md", "app/tests/test_query_norm.py"
    COMMITS = [commit(OLD, FORK), commit(HEAD, OLD)]

    def entry(self, path, patch="@@ -1 +1 @@\n-    a = 1\n+    a = 2", status="modified", **kw):
        return {"filename": path, "status": status, "patch": patch, **kw}

    def comments(self, role="сломай", session=S2, old=(("документы", "APPROVED", S1), ("сломай", "CHANGES REQUESTED", S2)),
                 extra=None, verdict="APPROVED"):
        c = [verdict_comment(i, r, v, head=OLD, session=s) for i, (r, v, s) in enumerate(old, 1)]
        return c + [verdict_comment(9, role, verdict, session=session, extra="\nдельта=%s" % OLD if extra is None else extra)]

    def run_gate(self, comments, path=DOC, entries=None, commits=None, api=None):
        api = api or pr_api({OLD: (FORK, {self.SRC: "v1", path: "p1"}), HEAD: (FORK, {self.SRC: "v1", path: "p2"})},
                            {(OLD, HEAD): entries if entries is not None else [self.entry(path)]}, files_at_head=(self.TEST,))
        return gate(comments, paths=(self.SRC, path), commits=commits or self.COMMITS, api=api).evaluate()

    def test_docs_and_test_delta(self):
        for path in (self.DOC, self.TEST, "web/src/theme.css"):
            res = self.run_gate(self.comments(), path=path)
            self.assertEqual(res.state, "success", (path, res))
        self.assertTrue(any("дельта с %s" % OLD[:7] in x for x in res.lines))

    def test_text_page_delta(self):
        """Текстовая страница сайта в дельте (§1в) легкая; рядом с кодом сайта прежние вердикты не переносятся."""
        page = "site/pages/oferta.md"
        kw = dict(path=page, api=pr_api({OLD: (FORK, {self.SRC: "v1", page: "p1"}), HEAD: (FORK, {self.SRC: "v1", page: "p2"})},
                                        {(OLD, HEAD): [self.entry(page)]}, files_at_head=(page,)))
        self.assertEqual(self.run_gate(self.comments(), **kw).state, "success")
        self.assertEqual(self.run_gate(self.comments(), path="site/lib/pages.mjs").state, "pending")

    def test_without_delta_line_nothing_is_carried(self):
        self.assertEqual(self.run_gate(self.comments(extra="")).state, "pending")

    def test_core_file_in_delta_needs_both_roles(self):
        for path in ("app/echo_api/x.py", "ops/x.sh", "docs/REVIEW-TIERS.md", "web/src/api/client.ts", "app/tests/conftest.py"):
            res = self.run_gate(self.comments(), path=path)
            self.assertEqual(res.state, "pending", path)
            self.assertTrue(any("относится к полному уровню" in x for x in res.lines), path)

    def test_weakened_test_in_delta(self):
        self.assertEqual(self.run_gate(self.comments(), path=self.TEST, entries=[
            self.entry(self.TEST, "@@ -1 +0,0 @@\n-    assert a")]).state, "pending")

    def test_file_not_visible_in_compare(self):
        self.assertEqual(self.run_gate(self.comments(), entries=[]).state, "pending")
        self.assertEqual(self.run_gate(self.comments(), entries=[self.entry(self.DOC, previous_filename="ops/x.md")]).state, "pending")

    def test_code_delta_is_for_the_break_role(self):
        old = (("документы", "CHANGES REQUESTED", S1), ("сломай", "APPROVED", S2))
        self.assertEqual(self.run_gate(self.comments("документы", S1, old)).state, "success")
        res = self.run_gate(self.comments("документы", S1, old), path=self.TEST)
        self.assertEqual(res.state, "pending")
        self.assertTrue(any("роль «сломай»" in x and "не переносит" in x for x in res.lines))

    def test_same_session_is_not_two(self):
        self.assertEqual(self.run_gate(self.comments(session=S1)).state, "pending")

    def test_other_role_must_have_approved_old_head(self):
        for old in ((("документы", "CHANGES REQUESTED", S1), ("сломай", "APPROVED", S2)), (("сломай", "APPROVED", S2),)):
            self.assertNotEqual(self.run_gate(self.comments(old=old)).state, "success")

    def test_own_role_must_have_seen_old_head(self):
        """Роль, которая прежний head не смотрела, видела бы только дельту, а не весь PR."""
        self.assertEqual(self.run_gate(self.comments(old=(("документы", "APPROVED", S1),))).state, "pending")

    def test_refusal_on_a_later_head_is_not_skipped(self):
        commits = [commit(OLD, FORK), commit(M1, OLD), commit(HEAD, M1)]
        refusal = verdict_comment(5, "документы", "CHANGES REQUESTED", head=M1, session=S1)
        self.assertEqual(self.run_gate(self.comments(), commits=commits).state, "success")
        self.assertEqual(self.run_gate(self.comments() + [refusal], commits=commits).state, "pending")

    def test_refusal_or_withdrawal_on_new_head(self):
        self.assertEqual(self.run_gate(self.comments() + [verdict_comment(3, "документы", "CHANGES REQUESTED", session=S1)]).state, "failure")
        self.assertEqual(self.run_gate(self.comments(verdict="INCOMPLETE")).state, "pending")
        later = [verdict_comment(11, "сломай", "INCOMPLETE", session=S2), verdict_comment(12, "сломай", session=S3)]
        self.assertEqual(self.run_gate(self.comments() + later).state, "pending")

    def test_two_delta_lines_or_foreign_head(self):
        self.assertEqual(self.run_gate(self.comments(extra="\nдельта=%s\nдельта=%s" % (OLD, M1))).state, "pending")
        self.assertEqual(self.run_gate(self.comments(extra="\nдельта=%s" % M1)).state, "pending")

    def test_compare_failure_or_diverged(self):
        for answer in (g.ApiError("x"), {"status": "diverged", "files": [self.entry(self.DOC)]}):
            api = pr_api({OLD: (FORK, {self.SRC: "v1", self.DOC: "p1"}), HEAD: (FORK, {self.SRC: "v1", self.DOC: "p2"})})
            api.responses["/repos/o/r/compare/%s...%s" % (OLD, HEAD)] = answer
            self.assertEqual(self.run_gate(self.comments(), api=api).state, "pending")

    def test_head_that_left_the_pr(self):
        """Данные прежнего head API отдает, но в коммитах PR его нет (ветку переписали): вердикты с него не действуют."""
        self.assertEqual(self.run_gate(self.comments(), commits=[commit(HEAD, FORK)]).state, "pending")

    def test_symlink_and_too_many_files(self):
        api = pr_api({OLD: (FORK, {self.TEST: "p1"}), HEAD: (FORK, {self.TEST: "p2"})}, {(OLD, HEAD): [self.entry(self.TEST)]})
        api.responses["/repos/o/r/contents/%s" % self.TEST] = {"type": "symlink", "path": self.TEST}
        self.assertEqual(self.run_gate(self.comments(), path=self.TEST, api=api).state, "pending")
        many = ["docs/f%d.md" % i for i in range(g.MAX_CARRY_FILES + 1)]
        api = pr_api({OLD: (FORK, {p: "1" for p in many}), HEAD: (FORK, {p: "2" for p in many})},
                     {(OLD, HEAD): [self.entry(p) for p in many]})
        self.assertEqual(self.run_gate(self.comments(), api=api).state, "pending")

    def test_one_session_for_both_roles_on_old_head(self):
        """Обе роли на прежнем head дала одна сессия (полный уровень ждал второй): дельта чужой сессии второй ее не делает."""
        old = (("документы", "APPROVED", S1), ("сломай", "APPROVED", S1))
        self.assertEqual(self.run_gate(self.comments(session=S2, old=old)).state, "pending")

    def test_both_roles_by_codex_on_old_head(self):
        """Обе роли на прежнем head дал Codex: дельта сессии Claude не заменяет проверку ядра сессией Claude."""
        app = {"performed_via_github_app": {"slug": g.CODEX_APP_SLUG}}
        old = [{**verdict_comment(1, "документы", head=OLD, session="codex-docs-1213"), **app},
               {**verdict_comment(2, "сломай", head=OLD, session="codex-break-1213"), **app}]
        api = pr_api({OLD: (FORK, {self.SRC: "v1", self.DOC: "p1"}), HEAD: (FORK, {self.SRC: "v1", self.DOC: "p2"})}, {(OLD, HEAD): [self.entry(self.DOC)]})
        delta = verdict_comment(9, "сломай", session=S3, extra="\nдельта=%s" % OLD)
        def state(first):
            pr = pr_data()
            pr["head"]["ref"] = "claude/x"
            return gate(first + [delta], paths=(self.SRC, self.DOC), pr=pr, commits=self.COMMITS, api=api).evaluate().state
        self.assertEqual(state(old), "pending")
        self.assertEqual(state([verdict_comment(1, "документы", head=OLD, session=S1), old[1]]), "success")

    def test_foreign_refusal_of_own_role_is_not_cleared_by_delta(self):
        """Отказ «сломай» по коду дала S2, S3 смотрела только документ: снять отказ может S2 или полная проверка роли."""
        self.assertEqual(self.run_gate(self.comments(session=S3)).state, "pending")
        self.assertEqual(self.run_gate(self.comments(session=S2)).state, "success")
        approved = (("документы", "APPROVED", S1), ("сломай", "APPROVED", S2))
        self.assertEqual(self.run_gate(self.comments(session=S3, old=approved)).state, "success")
        refusal = verdict_comment(5, "сломай", "CHANGES REQUESTED", head=M1, session=S2)
        self.assertEqual(self.run_gate(self.comments(session=S3, old=approved) + [refusal]).state, "pending")
        # свой прежний APPROVED позднейший чужой отказ на исчезнувшем head тоже не снимает
        foreign = {**refusal, "body": refusal["body"].replace(S2, S3)}
        self.assertEqual(self.run_gate(self.comments(session=S2, old=approved) + [foreign]).state, "pending")
        self.assertEqual(self.run_gate(self.comments(session=S2, old=approved) + [refusal]).state, "success")
        withdrawn = verdict_comment(5, "сломай", "INCOMPLETE", head=M1, session=S2)
        self.assertEqual(self.run_gate(self.comments(session=S3, old=approved) + [withdrawn]).state, "pending")

    def test_refusal_cleared_by_a_full_review_or_by_its_session(self):
        full = verdict_comment(5, "сломай", head=OLD, session=S3)
        self.assertEqual(self.run_gate(self.comments(session=S3) + [full]).state, "success")
        # отказ на M1, снятие дельтой с M1 на M2: своей сессией снимает, чужой нет; затем дельта третьей сессии на HEAD
        m2 = "f" * 40
        commits = [commit(OLD, FORK), commit(M1, OLD), commit(m2, M1), commit(HEAD, m2)]
        api = lambda: pr_api({h: (FORK, {self.SRC: "v1", self.DOC: "p%d" % i}) for i, h in enumerate((OLD, M1, m2, HEAD))},
                             {(a, b): [self.entry(self.DOC)] for a, b in ((M1, m2), (m2, HEAD))})
        def state(cleaner):
            c = [verdict_comment(1, "документы", head=M1, session=S1), verdict_comment(2, "сломай", "CHANGES REQUESTED", head=M1, session=S2),
                 verdict_comment(3, "сломай", head=m2, session=cleaner, extra="\nдельта=%s" % M1),
                 verdict_comment(9, "сломай", session=S3, extra="\nдельта=%s" % m2)]
            return self.run_gate(c, commits=commits, api=api()).state
        self.assertEqual(state(S2), "success")
        self.assertEqual(state(S3), "pending")

    def test_delta_verdict_is_not_a_full_review_of_its_role(self):
        """Вторая роль дана прямо на HEAD, перенос не нужен: вердикт с `дельта=` все равно не полная проверка своей роли."""
        docs = verdict_comment(5, "документы", session=S1)
        self.assertEqual(self.run_gate(self.comments(session=S3) + [docs]).state, "pending")  # чужой отказ по ядру
        self.assertEqual(self.run_gate(self.comments(session=S3, old=(("документы", "APPROVED", S1),)) + [docs]).state, "pending")
        self.assertEqual(self.run_gate(self.comments(session=S2) + [docs]).state, "success")
        self.assertEqual(self.run_gate(self.comments(session=S3, old=(("сломай", "APPROVED", S2),)) + [docs]).state, "success")
        # «сломай» целиком смотрела та же S1, что дает «документы»: корень у обеих ролей один
        res = self.run_gate(self.comments(session=S3, old=(("сломай", "APPROVED", S1),)) + [docs])
        self.assertEqual(res.state, "pending")

    def test_old_head_reviewed_after_the_delta(self):
        """Своя роль написала о прежнем head позже дельты: в момент дельты PR целиком она не смотрела."""
        docs = verdict_comment(5, "документы", session=S1)
        for verdict in ("CHANGES REQUESTED", "APPROVED"):
            late = verdict_comment(11, "сломай", verdict, head=OLD, session=S2)
            c = self.comments(old=(("документы", "APPROVED", S1),)) + [docs, late]
            self.assertEqual(self.run_gate(c).state, "pending", verdict)

    def test_only_a_full_review_or_its_session_clears_a_vanished_refusal(self):
        """S2 отказала на исчезнувшем head после своего APPROVED, S4 «сняла» отказ дельтой: дельте S2 чужого снятия мало."""
        refusal = verdict_comment(4, "сломай", "CHANGES REQUESTED", head=M1, session=S3)
        old = (("документы", "APPROVED", S1), ("сломай", "APPROVED", S2))
        s4 = "session_01ReviewerFourth"
        for extra, want in (("\nдельта=%s" % OLD, "pending"), ("", "success")):
            c = self.comments(session=S2, old=old) + [refusal, verdict_comment(5, "сломай", head=M1, session=s4, extra=extra)]
            self.assertEqual(self.run_gate(c).state, want, extra)

    def test_chain_of_deltas_keeps_who_saw_the_whole_pr(self):
        """Цепочка OLD, M1, HEAD из правок документа: корень роли это сессия полной проверки, а не последняя дельта."""
        commits = [commit(OLD, FORK), commit(M1, OLD), commit(HEAD, M1)]
        to = {OLD: "\nдельта=%s" % OLD, M1: "\nдельта=%s" % M1}
        cx1, cx2 = "codex-break-1213", "codex-docs-1213"
        def state(*rows):
            api = pr_api({h: (FORK, {self.SRC: "v1", self.DOC: "p%d" % i}) for i, h in enumerate((OLD, M1, HEAD))},
                         {(a, b): [self.entry(self.DOC)] for a, b in ((OLD, M1), (M1, HEAD))})
            c = []
            for i, (head, role, session, since, verdict) in enumerate(rows, 1):
                x = verdict_comment(i, role, verdict, head=head, session=session, extra=to.get(since, ""))
                c.append({**x, "performed_via_github_app": {"slug": g.CODEX_APP_SLUG}} if session.startswith("codex") else x)
            pr = pr_data()
            pr["head"]["ref"] = "claude/x"
            return gate(c, paths=(self.SRC, self.DOC), pr=pr, commits=commits, api=api).evaluate().state
        b, d, ok, no = "сломай", "документы", "APPROVED", "CHANGES REQUESTED"
        self.assertEqual(state((OLD, b, S2, None, ok), (OLD, d, S1, None, ok), (M1, b, S2, OLD, ok), (HEAD, b, S3, M1, ok)), "success")
        self.assertEqual(state((OLD, b, S1, None, ok), (M1, b, S3, OLD, ok), (HEAD, b, S2, M1, ok), (HEAD, d, S1, None, ok)), "pending")
        self.assertEqual(state((OLD, b, S2, None, ok), (OLD, d, S2, None, ok), (M1, b, S2, OLD, ok), (M1, d, S3, OLD, ok),
                               (HEAD, b, S2, M1, ok)), "pending")
        self.assertEqual(state((OLD, b, cx1, None, ok), (OLD, d, cx2, None, ok), (M1, b, S1, OLD, ok), (M1, d, S3, OLD, ok),
                               (HEAD, b, S1, M1, ok)), "pending")
        # отказ по дельте, когда прежний head роль не смотрела: он действует, но снятие своей дельтой полной проверкой не станет
        self.assertEqual(state((HEAD, d, S1, None, ok), (HEAD, b, S2, M1, no)), "failure")
        self.assertEqual(state((M1, b, S2, OLD, no), (HEAD, d, S1, None, ok), (HEAD, b, S2, M1, ok)), "pending")
        # одна сессия в обеих ролях на HEAD: двух приемок нет, хотя корни разные
        self.assertEqual(state((OLD, b, S2, None, ok), (HEAD, d, S1, None, ok), (HEAD, b, S1, OLD, ok)), "pending")

    def test_uncounted_delta_is_explained(self):
        res = self.run_gate(self.comments(session=S3))
        self.assertEqual(len([x for x in res.lines if "не засчитан" in x and "полная проверка без строки" in x]), 1)

    def test_delta_against_a_later_head(self):
        c = [verdict_comment(1, "сломай", head=OLD, session=S2, extra="\nдельта=%s" % HEAD), verdict_comment(2, "сломай", session=S2),
             verdict_comment(3, "документы", session=S1)]
        gt = gate(c, paths=(self.SRC,), commits=self.COMMITS)
        self.assertEqual(gt.roles_at(OLD), {})
        self.assertEqual(gt.evaluate().state, "success")

    def test_level_raised_by_content(self):
        """Файлы PR легкие по путям, полный уровень назвал приемщик или автор: машина содержания не видит, нужны обе роли."""
        api = lambda: pr_api({OLD: (FORK, {self.DOC: "p1"}), HEAD: (FORK, {self.DOC: "p2"})}, {(OLD, HEAD): [self.entry(self.DOC)]})
        plain = self.comments()
        raised = [verdict_comment(1, "документы", head=OLD, session=S1, level="полный")] + plain[1:]
        for body, c in (("Уровень приемки: легкий", raised), ("Уровень приемки: полный", plain)):
            gt = gate(c, body=body, commits=self.COMMITS, api=api())
            v = next(x for x in gt.verdicts if x.delta_from)
            self.assertFalse(gt.delta_ok(v), body)
            self.assertTrue(any("назван по содержанию" in x for x in gt.notes))

    def test_medium_level_of_old_head_is_kept(self):
        c = self.comments()
        c[0] = verdict_comment(1, "документы", head=OLD, session=S1, level="средний")
        api = pr_api({OLD: (FORK, {self.DOC: "p1"}), HEAD: (FORK, {self.DOC: "p2"})}, {(OLD, HEAD): [self.entry(self.DOC)]})
        self.assertEqual(gate(c, body="Уровень приемки: легкий", commits=self.COMMITS, api=api).level()[0], "средний")

    def test_refusal_on_a_vanished_head_is_kept(self):
        """Ветку переписали: head с отказом в PR больше нет, но отказ роли никто не снял."""
        refusal = verdict_comment(5, "документы", "CHANGES REQUESTED", head=M1, session=S3)
        self.assertEqual(self.run_gate(self.comments() + [refusal]).state, "pending")
        both = verdict_comment(5, "", head=M1, session=S3, header="Проверка | head %s | роль: «документы»+«сломай» | вердикт: CHANGES REQUESTED" % M1)
        self.assertEqual(self.run_gate(self.comments() + [both]).state, "pending")
        self.assertEqual(self.run_gate(self.comments() + [{**both, "body": both["body"].replace(S3, S2)}]).state, "pending")
        cleared = verdict_comment(6, "документы", head=OLD, session=S1)
        self.assertEqual(self.run_gate(self.comments() + [refusal, cleared]).state, "success")

    def test_incomplete_of_the_other_role_before_the_delta(self):
        early = verdict_comment(5, "документы", "INCOMPLETE", session=S1)
        self.assertEqual(self.run_gate(self.comments() + [early]).state, "pending")
        self.assertEqual(self.run_gate(self.comments() + [{**early, "body": early["body"].replace(S1, S3)}]).state, "success")

    def test_delta_then_merge_of_main(self):
        api = pr_api({OLD: (FORK, {self.SRC: "v1", self.DOC: "p1"}), M1: (FORK, {self.SRC: "v1", self.DOC: "p2"}),
                      HEAD: (FORK2, {self.SRC: "v1", self.DOC: "p2"})}, {(OLD, M1): [self.entry(self.DOC)]})
        c = self.comments()
        c[-1] = verdict_comment(9, "сломай", head=M1, session=S2, extra="\nдельта=%s" % OLD)
        res = self.run_gate(c, api=api, commits=[commit(OLD, FORK), commit(M1, OLD), commit(HEAD, M1, FORK2)])
        self.assertEqual(res.state, "success", res)


class CodexTest(unittest.TestCase):
    """Вердикты Codex: одна из ролей и только на PR Claude."""

    def codex(self, cid, role, verdict="APPROVED", session="codex-break-1213-20261221", **kw):
        return {**verdict_comment(cid, role, verdict, session=session, **kw), "performed_via_github_app": {"slug": g.CODEX_APP_SLUG}}

    def run_gate(self, comments, ref="claude/x", commits=None, body=None):
        pr = pr_data(body) if body else pr_data()
        pr["head"]["ref"] = ref
        return gate(comments, pr=pr, commits=commits).evaluate()

    def test_one_role_by_codex(self):
        self.assertEqual(self.run_gate([self.codex(1, "сломай"), verdict_comment(2, "документы")]).state, "success")

    def test_two_roles_by_codex_are_not_enough(self):
        res = self.run_gate([self.codex(1, "сломай"), self.codex(2, "документы", session="codex-docs-1213-20261221")])
        self.assertEqual(res.state, "pending")
        self.assertTrue(any("только сессии Codex" in x for x in res.lines))
        for level in ("легкий", "средний"):
            res = self.run_gate([self.codex(1, "сломай"), self.codex(2, "документы", session="session_codex_docs")], body="Уровень приемки: " + level)
            self.assertEqual(res.state, "pending", level)

    def test_codex_after_claude_does_not_cancel_claude(self):
        c = [verdict_comment(1, "сломай", session=S1), verdict_comment(2, "документы", session=S2),
             self.codex(3, "сломай"), self.codex(4, "документы", session="codex-docs-1213-20261221")]
        self.assertEqual(self.run_gate(c).state, "success")
        self.assertEqual(self.run_gate([self.codex(1, "сломай"), verdict_comment(2, "сломай"), verdict_comment(3, "документы")]).state, "success")

    def test_codex_refusal_counts(self):
        both = [verdict_comment(1, "сломай", session=S1), verdict_comment(2, "документы", session=S2)]
        self.assertEqual(self.run_gate(both + [self.codex(3, "сломай", "CHANGES REQUESTED")]).state, "failure")
        self.assertEqual(self.run_gate(both + [self.codex(3, "сломай", "CHANGES REQUESTED"), self.codex(4, "сломай"),
                                               self.codex(5, "документы", session="codex-docs-1213-20261221")]).state, "success")
        self.assertEqual(self.run_gate(both[:1] + [self.codex(3, "сломай", "CHANGES REQUESTED"), self.codex(4, "сломай"),
                                                   self.codex(5, "документы", session="codex-docs-1213-20261221")]).state, "pending")

    def test_not_counted_on_codex_pr(self):
        c = [self.codex(1, "сломай"), verdict_comment(2, "документы")]
        for ref in ("codex/x", "chatgpt/x", "x/claude/", ""):
            self.assertEqual(self.run_gate(c, ref=ref).state, "pending", ref)
        # ветка claude/ заменяет PR Codex: его коммиты в ней подписаны владельцем и без ссылки на сессию Claude
        plain = {"sha": OLD, "commit": {"message": "x"}, "parents": [{"sha": FORK}]}
        merge = {"sha": M1, "commit": {"message": "Merge branch 'main'"}, "parents": [{"sha": OLD}, {"sha": FORK}]}
        self.assertEqual(self.run_gate(c, commits=[plain, commit(HEAD, OLD)]).state, "pending")
        self.assertEqual(self.run_gate(c, commits=[merge, commit(HEAD, M1)]).state, "success")
        self.assertEqual(self.run_gate(c, commits=[merge]).state, "pending")

    def test_session_forms(self):
        for line in ("session=codex-break-1213-20261221", "session=session_codex_docs1215", "batch=1124-e5 session=b28729e6-de50-42d1-b406-36caf8859816"):
            v = g.parse_verdict(self.codex(1, "сломай", session=None, extra="\n" + line))
            self.assertTrue(v.session and v.codex, line)
            self.assertIsNone(g.parse_verdict(verdict_comment(1, "сломай", session=None, extra="\n" + line)).session, line)
        for line in ("session=<номер сессии>", "session=abc", "session=codex-break-1213 и еще"):
            self.assertIsNone(g.parse_verdict(self.codex(1, "сломай", session=None, extra="\n" + line)).session, line)

    def test_codex_cannot_carry(self):
        v = g.parse_verdict(self.codex(1, "сломай", extra="\nдельта=%s" % OLD))
        self.assertIsNone(v.delta_from)
        self.assertIsNone(g.parse_verdict(self.codex(1, "координатор")))


class HintTest(unittest.TestCase):
    def test_hint_is_a_valid_header_when_everything_is_named(self):
        c = verdict_comment(1, "x", header="Проверка 1 из 2 | head %s | роль: документы | вердикт: APPROVED | уровень: полный" % HEAD)
        want = "Проверка | head %s | уровень: полный | роль: «документы» | вердикт: APPROVED" % HEAD
        self.assertEqual(g.header_hint(c), want)
        self.assertTrue(g.HEADER.match(want))
        res = gate([c]).evaluate()
        self.assertTrue(any(want in x for x in res.lines))
        self.assertIn("есть вердикт не по форме", res.title)
        self.assertLessEqual(len(res.title), g.STATUS_DESCRIPTION_MAX)

    def test_unknown_parts_are_named(self):
        c = verdict_comment(1, "x", header="## Приемка (head 07ef3b2) APPROVED")
        self.assertEqual(g.header_hint(c), "Проверка | head <полный SHA> | роль: <«сломай» или «документы»> | вердикт: APPROVED")
        self.assertNotIn("не по форме", gate([c]).evaluate().title)  # про другой head


class ApiTest(unittest.TestCase):
    def test_pages_are_all_read_and_too_many_is_an_error(self):
        api = g.Api("t", repo="o/r")
        calls = []

        def fake_get(path, params=None):
            calls.append(params["page"])
            return [1] * 100 if params["page"] < 3 else [1] * 7
        api.get = fake_get
        self.assertEqual(len(api.pages("/x")), 207)
        self.assertEqual(calls, [1, 2, 3])
        api.get = lambda path, params=None: [1] * 100  # бесконечный список
        with self.assertRaises(g.ApiError):
            api.pages("/x")

    NOW = 1798590600  # 30.12.2026 03:30:00 МСК

    def ask(self, *answers, method="GET"):
        """Настоящий Api.request: ответы GitHub по очереди, паузы вместо ожидания записываются."""
        slept, left = [], list(answers)

        def urlopen(req, timeout):
            a = left.pop(0)
            if a == "ok":
                return Answer()
            code, headers, body = a
            raise urllib.error.HTTPError(req.full_url, code, "x", headers, io.BytesIO(body.encode()))

        class Answer(io.BytesIO):
            headers = {"X-RateLimit-Remaining": "7", "X-RateLimit-Limit": "1000"}

            def __init__(self):
                super().__init__(b'{"id": 1}')
        api = g.Api("t", repo="o/r")
        with unittest.mock.patch.object(g.urllib.request, "urlopen", urlopen), \
                unittest.mock.patch.object(g.time, "sleep", slept.append), \
                unittest.mock.patch.object(g.time, "time", lambda: self.NOW):
            try:
                got = api.request(method, "/x")[0]
            except g.ApiError as e:
                got = e
        return got, slept, api, len(left)

    def spent(self, seconds, code=403):
        return code, {"X-RateLimit-Remaining": "0", "X-RateLimit-Limit": "15000", "X-RateLimit-Reset": str(self.NOW + seconds)}, "x"

    def test_spent_hour_is_named_with_the_time_and_not_repeated(self):
        """30.12.2026: в журнале стояло только «HTTP 403», причину искали по чужим запускам."""
        for code in (403, 429):
            got, slept, _, left = self.ask(self.spent(20 * 60, code), "ok")
            self.assertIsInstance(got, g.RateLimited)
            self.assertEqual(str(got), "кончился часовой запас запросов GitHub (15000), ждать до 03:50 МСК, пересчет после ближайшего CI")
            self.assertEqual((slept, left), ([], 1))

    def test_short_wait_is_waited_once_for_the_whole_run(self):
        got, slept, api, _ = self.ask(self.spent(30), "ok")
        self.assertEqual((got, slept, api.left, api.calls), ({"id": 1}, [31], "7 из 1000", 2))
        got, slept, _, left = self.ask(self.spent(30), self.spent(30), "ok")  # на расчет не больше LIMIT_WAIT
        self.assertIsInstance(got, g.RateLimited)
        self.assertEqual((slept, left), ([31], 1))
        got, slept, _, _ = self.ask(self.spent(-5), "ok", method="POST")  # срок уже прошел
        self.assertEqual((got, slept), ({"id": 1}, [1]))

    def test_secondary_limit(self):
        got, slept, _, _ = self.ask((429, {"Retry-After": "20"}, "x"), "ok")
        self.assertEqual((got, slept), ({"id": 1}, [21]))
        got, slept, _, _ = self.ask((403, {}, "You have exceeded a secondary rate limit"), "ok")
        self.assertIsInstance(got, g.RateLimited)
        self.assertIn("ограничил частоту запросов, ждать до 03:31", str(got))
        self.assertEqual(slept, [])

    def test_refusal_of_rights_is_not_a_limit(self):
        got, slept, _, left = self.ask((403, {"X-RateLimit-Remaining": "900", "X-RateLimit-Reset": "1"}, "Resource not accessible"), "ok")
        self.assertNotIsInstance(got, g.RateLimited)
        self.assertEqual((str(got), slept, left), ("GET /x: HTTP 403", [], 1))
        got, _, _, _ = self.ask((403, {"X-RateLimit-Remaining": "0"}, "Resource not accessible"), "ok")  # срока нет, лимит не назван
        self.assertNotIsInstance(got, g.RateLimited)
        got, slept, _, _ = self.ask((502, {}, "rate limit"), "ok")  # сбой сервера повторяется как раньше
        self.assertEqual((got, slept), ({"id": 1}, [1]))

    def test_key_pages_for_compare(self):
        api = g.Api("t", repo="o/r")
        api.get = lambda path, params=None: {"files": [1, 2]}
        self.assertEqual(api.pages("/x", key="files"), [1, 2])


class ReviewRoundTest(unittest.TestCase):
    """Находки приемки PR 735 (С1-С4, Ж1-Ж5, Д2-Д4): составная роль, регистр сессий, отзыв INCOMPLETE, перенос и уровень."""

    def comp(self, cid, verdict="APPROVED", session=S1, level=None, head=HEAD, role="«документы»+«сломай»"):
        lvl = " | уровень: %s" % level if level else ""
        first = "Проверка | head %s%s | роль: %s | вердикт: %s" % (head, lvl, role, verdict)
        return verdict_comment(cid, "x", session=session, header=first)

    def test_composite_role_for_light_and_medium_templates(self):
        # шаблоны REVIEW-TIERS §1 и §1а: «уровень: облегченный» и «роль: «документы»+«сломай»»
        c = [self.comp(1, level="облегченный")]
        self.assertEqual(gate(c, body="Уровень приемки: легкий").evaluate().state, "success")
        c = [self.comp(1, level="средний")]
        self.assertEqual(gate(c, paths=("web/src/screens/Hello.tsx",), body="Уровень приемки: средний").evaluate().state, "success")
        # полный уровень: одна сессия на обе роли не засчитывается (решение 58)
        self.assertEqual(gate([self.comp(1)], body="Уровень приемки: полный").evaluate().state, "pending")
        # обратный порядок ролей допустим, две одинаковые роли и «координатор» с плюсом нет
        self.assertIsNotNone(g.parse_verdict(self.comp(1, role="«сломай»+«документы»")))
        for role in ("«сломай»+«сломай»", "«документы»+«координатор»", "«координатор»+«сломай»"):
            self.assertIsNone(g.parse_verdict(self.comp(1, role=role)), role)
        # составной CHANGES REQUESTED блокирует обе роли
        res = gate([self.comp(1, "CHANGES REQUESTED")], body="Уровень приемки: легкий").evaluate()
        self.assertEqual(res.state, "failure")

    def test_author_session_case_insensitive_and_double_session_lines(self):
        c = [verdict_comment(1, "документы", session=AUTHOR.upper()), verdict_comment(2, "сломай", session=S2)]
        self.assertEqual(gate(c).evaluate().state, "pending")
        c = [verdict_comment(1, "документы", session=AUTHOR.lower()), verdict_comment(2, "сломай", session=S2)]
        self.assertEqual(gate(c).evaluate().state, "pending")
        # две разные session=: вердикт не засчитывается (нельзя выбрать удобную)
        two = verdict_comment(1, "документы", extra="\nsession=%s" % AUTHOR)
        self.assertIsNone(g.parse_verdict(two).session)
        res = gate([two, verdict_comment(2, "сломай", session=S2)]).evaluate()
        self.assertEqual(res.state, "pending")
        # одна и та же session= дважды допустима
        same = verdict_comment(1, "документы", extra="\nsession=%s" % S1)
        self.assertEqual(g.parse_verdict(same).session, S1.lower())

    def test_incomplete_after_own_approval_revokes_it(self):
        c = [verdict_comment(1, "документы"), verdict_comment(2, "сломай", session=S2),
             verdict_comment(3, "сломай", "INCOMPLETE", session=S2, time="2026-12-16T12:00:00Z")]
        self.assertEqual(gate(c).evaluate().state, "pending")  # свой APPROVED отозван
        c[2] = verdict_comment(3, "сломай", "INCOMPLETE", session=S3, time="2026-12-16T12:00:00Z")
        self.assertEqual(gate(c).evaluate().state, "success")  # чужой INCOMPLETE не отзывает
        c[2] = verdict_comment(3, "сломай", "INCOMPLETE", session=S2, time="2026-12-16T08:00:00Z")
        self.assertEqual(gate(c).evaluate().state, "success")  # INCOMPLETE раньше APPROVED не отзывает

    def test_floors_follow_review_tiers(self):
        light = ("docs/X.md", "docs/decisions/735.md", "docs/DECISIONS.md", "README.md", "web/src/styles.css", "web/src/screens/Hello.tsx", "web/src/auditKey.ts")
        medium = ()  # список MEDIUM_APP_MODULES пуст (Д8); механизм проверяет test_allowlist_mechanism
        full = ("app/echo_api/query_norm.py", "app/echo_api/rewrap.py", "app/echo_api/resource_match.py", "app/echo_api/domain_info.py", "app/echo_api/domain_names.py", "app/tests/test_query_norm.py", "content/echo-ai/a.md", "site/a.html", "web/scripts/check-bundle.mjs", "web/public/a.svg", "web/index.html",
                "web/vite.config.ts", "web/e2e/run.mjs", "web/src/test-setup.ts", "web/src/api/client.ts",
                "web/src/auth/session.ts", "web/src/admin/Payments.tsx", "web/src/screens/Settings.tsx",
                "web/src/screens/ConnectGoogle.tsx", "web/src/screens/BriefForm.tsx", "web/src/App.tsx", "web/src/errors.ts",
                "web/src/connections.test.ts", "web/src/screens/Layout.tsx", "web/src/guides/never-share.md", "web/src/guides/wordpress.md",
                "web/src/guides/google-revoke-access.md", "docs/oauth-google.md", "docs/set-secret.md", "app/echo_api/site_plan.py", "app/tests/test_site_plan.py", "app/echo_api/query_norm_x.py", "app/echo_api/sub/query_norm.py", "app/tests/test_query_normal.py",
                "app/echo_api/models.py", "app/echo_api/auth.py", "app/echo_api/finance.py",
                "app/echo_api/google_oauth.py", "app/pytest.ini", "app/tests/conftest.py", "app/migrations/versions/1.py",
                "docs/security/a.md", "api/x", "pilot/x", "ops/x", ".github/workflows/a.yml")
        for p in light:
            self.assertEqual(g.path_floor(p), "легкий", p)
        for p in medium:
            self.assertEqual(g.path_floor(p), "средний", p)
        for p in full:
            self.assertEqual(g.path_floor(p), "полный", p)

    def test_every_full_file_is_full(self):
        # документы о доступах (docs/ иначе легкий) и правила проверок: каждый путь списка дает полный уровень
        for p in sorted(g.FULL_FILES):
            self.assertEqual(g.path_floor(p), "полный", p)
        self.assertIn("docs/EMAIL.md", g.FULL_FILES)

    def test_listed_medium_modules_are_pure(self):
        # модуль списка не импортирует ничего из echo_api, кроме модулей того же списка, и не ходит в сеть, базу, процессы,
        # переменные окружения (§1а: «никогда» для данных клиента, секретов и внешних вызовов); разбор через ast
        for m in sorted(g.MEDIUM_APP_MODULES):
            text = (ROOT / "app" / "echo_api" / (m + ".py")).read_text(encoding="utf-8")
            self.assertEqual(impure_names(text, g.MEDIUM_APP_MODULES), [], m)

    def test_pure_check_catches_all_import_forms(self):
        allowed = frozenset({"query_norm"})
        bad = (
            "import urllib.request\n", "import urllib3\n", "from .database import x\n", "from . import models\n",
            "from echo_api import blog_dns\n", "from echo_api.database import Session\n", "import echo_api.models\n",
            "def f():\n    from echo_api import util, mfa\n", "from echo_api import (\n    query_norm,  # helpers\n    models,\n)\n",
            "import os as _os, subprocess\n", "import re; import subprocess\n", "from echo_api import(models)\n",
            "from echo_api import \\\n    models\n", "if TYPE_CHECKING: from echo_api.models import X\n",
            "try: import requests\nexcept ImportError: pass\n", "from urllib.request import urlopen\n",
            "from http import client\n", "import echo_api\nx = echo_api.models.User\n",
            "import importlib\nimportlib.import_module('echo_api.models')\n", "__import__('os')\n",
            "from importlib import import_module\nimport_module('x')\n", "import os\nos.system('x')\n",
            "import os\nv = os.environ['K']\n", "import os\nv = os.getenv('K')\n", "from os import environ\n",
            "from echo_api.finance import x\n", "from echo_api import publishing\n", "import sqlalchemy\n", "import psycopg\n",
            "from .config import settings\n", "import echo_api.notify.bot\n", "from echo_api import config\n",
            "def f():\n    import socket\n",
        )
        for src in bad:
            self.assertNotEqual(impure_names(src, allowed), [], src)
        good = (
            "import re\n", "import json, os\n", "from echo_api import query_norm\n", "from .query_norm import norm\n",
            "from . import query_norm\n", "from echo_api.query_norm import norm\n", "from dataclasses import dataclass\n",
            "# import urllib\n", 'x = "from echo_api import models"\n',
            '"""\nfrom echo_api import models\nimport requests\n"""\nimport re\n', "import os.path\nx = os.path.join('a')\n",
            "from typing import TYPE_CHECKING\nimport unicodedata\n",
        )
        for src in good:
            self.assertEqual(impure_names(src, allowed), [], src)

    def test_allowlist_mechanism(self):
        # список пуст; если модуль внесен, средний у него и у тестов прямо в app/tests, но не у вложенных и соседних имен
        self.assertEqual(g.MEDIUM_APP_MODULES, frozenset())
        with unittest.mock.patch.object(g, "MEDIUM_APP_MODULES", frozenset({"mod_x"})):
            for p in ("app/echo_api/mod_x.py", "app/tests/test_mod_x.py", "app/tests/test_mod_x_more.py"):
                self.assertEqual(g.path_floor(p), "средний", p)
            for p in ("app/echo_api/mod_xy.py", "app/echo_api/sub/mod_x.py", "app/tests/test_mod_xy.py", "app/echo_api/mod_x.md"):
                self.assertEqual(g.path_floor(p), "полный", p)

    def test_only_allowlisted_server_modules_are_medium(self):
        # любой новый файл сервера по умолчанию полный; средний только явный список
        files = sorted(str(p.relative_to(ROOT)) for p in (ROOT / "app").rglob("*") if p.is_file()
                       and "__pycache__" not in p.parts and p.suffix == ".py"
                       and p.relative_to(ROOT).parts[1] in ("echo_api", "tests"))
        self.assertGreater(len(files), 100)
        medium = {f for f in files if g.path_floor(f) == "средний"}
        allowed = {f for f in files if any(f.rsplit("/", 1)[1] in (m + ".py", ) or
                   (f.startswith("app/tests/") and (f.rsplit("/", 1)[1][:-3] == "test_" + m or
                                                   f.rsplit("/", 1)[1].startswith("test_" + m + "_")))
                   for m in g.MEDIUM_APP_MODULES)}
        self.assertEqual(medium, allowed)
        for f in files:
            if f not in medium:
                self.assertEqual(g.path_floor(f), "полный", f)

    def test_every_workflow_sets_explicit_permissions(self):
        for path in workflow_files():
            doc = yaml.safe_load(path.read_text(encoding="utf-8"))
            self.assertIn("permissions", doc, "%s: нужен явный permissions верхнего уровня" % path.name)

    def test_no_workflow_grants_check_or_status_write_but_gate(self):
        for path in workflow_files():
            if path.name == "review-gate.yml":
                continue
            doc = yaml.safe_load(path.read_text(encoding="utf-8"))
            stack = [doc]
            while stack:
                node = stack.pop()
                if isinstance(node, dict):
                    for k, v in node.items():
                        if k == "permissions":
                            self.assertNotEqual(v, "write-all", path.name)
                            if isinstance(v, dict):
                                self.assertNotEqual(v.get("checks"), "write", path.name)
                                self.assertNotEqual(v.get("statuses"), "write", path.name)
                        stack.append(v)
                elif isinstance(node, list):
                    stack.extend(node)

    # --- перенос: уровень, отрицательный вердикт
    def carry_gate(self, comments):
        api = FakeApi({
            "/repos/o/r/commits/%s" % HEAD: {"parents": [{"sha": OLD}]},
            "/repos/o/r/compare/%s...%s" % (OLD, HEAD): {"files": [{
                "filename": "docs/DECISIONS.md", "status": "modified", "patch": "@@ -1 +1 @@\n-165. решение\n+166. решение"}]},
        })
        commits = [{"sha": OLD, "commit": {"message": "a"}}, {"sha": HEAD, "commit": {"message": "b\nhttps://claude.ai/code/%s" % AUTHOR}}]
        return gate(comments, api=api, commits=commits, body="Уровень приемки: средний", paths=("web/src/screens/Hello.tsx",))

    def carry_comment(self, cid=9):
        return verdict_comment(cid, "координатор", head=HEAD, session=S3, time="2026-12-16T15:00:00Z",
                               extra="\nперенос=%s\nномер=165->166" % OLD)

    def test_two_number_lines_ignore_carry(self):
        old = [verdict_comment(1, "документы", head=OLD, session=S1), verdict_comment(2, "сломай", head=OLD, session=S2)]
        two = verdict_comment(9, "координатор", head=HEAD, session=S3, time="2026-12-16T15:00:00Z",
                              extra="\nперенос=%s\nномер=165->166\nномер=165->167" % OLD)
        self.assertEqual(self.carry_gate(old + [two]).evaluate().state, "pending")

    def test_incomplete_on_new_head_revokes_carried_approval_of_same_session(self):
        old = [verdict_comment(1, "документы", head=OLD, session=S1), verdict_comment(2, "сломай", head=OLD, session=S2)]
        self.assertEqual(self.carry_gate(old + [self.carry_comment()]).evaluate().state, "success")
        inc = verdict_comment(5, "документы", "INCOMPLETE", head=HEAD, session=S1, time="2026-12-16T16:00:00Z")
        self.assertEqual(self.carry_gate(old + [self.carry_comment(), inc]).evaluate().state, "pending")
        other = verdict_comment(5, "документы", "INCOMPLETE", head=HEAD, session=S3, time="2026-12-16T16:00:00Z")
        self.assertEqual(self.carry_gate(old + [self.carry_comment(), other]).evaluate().state, "success")

    def test_carry_keeps_level_raised_on_old_head(self):
        # на старом head приемщик поднял уровень до полного, обе роли дала одна сессия: pending; перенос не делает ее двумя
        old = [verdict_comment(1, "документы", head=OLD, session=S1, level="полный"), verdict_comment(2, "сломай", head=OLD, session=S1)]
        res = self.carry_gate(old + [self.carry_comment()]).evaluate()
        self.assertEqual(res.state, "pending", res.lines)
        self.assertIn("«полный»", res.lines[0])
        # без повышения уровня и с одной сессией перенос засчитывается по среднему уровню
        old = [verdict_comment(1, "документы", head=OLD, session=S1), verdict_comment(2, "сломай", head=OLD, session=S1)]
        self.assertEqual(self.carry_gate(old + [self.carry_comment()]).evaluate().state, "success")

    def test_carry_does_not_override_direct_negative_on_new_head(self):
        old = [verdict_comment(1, "документы", head=OLD, session=S1), verdict_comment(2, "сломай", head=OLD, session=S2)]
        cr = verdict_comment(5, "сломай", "CHANGES REQUESTED", head=HEAD, session=S3, time="2026-12-16T14:00:00Z")
        res = self.carry_gate(old + [cr, self.carry_comment()]).evaluate()
        self.assertEqual(res.state, "failure", res.lines)
        # снять отрицательный вердикт может только прямой APPROVED этой роли на новом head
        ok = verdict_comment(6, "сломай", head=HEAD, session=S3, time="2026-12-16T16:00:00Z")
        self.assertEqual(self.carry_gate(old + [cr, self.carry_comment(), ok]).evaluate().state, "success")

    # --- миграции: main изменил app/migrations после ответвления
    MB = "c" * 40
    MIG = "d" * 40

    def migration_gate(self, latest=None, rel_status="behind", merge_base=None, api_extra=None):
        """Ответы в форме настоящего API: compare без файлов (только merge_base_commit и status), commits по path."""
        mb = merge_base or self.MB
        responses = {
            "/repos/o/r/compare/%s...main" % HEAD: {"status": "diverged", "merge_base_commit": {"sha": mb}},
            "/repos/o/r/commits": [{"sha": latest}] if latest else [],
        }
        if latest:
            responses["/repos/o/r/compare/%s...%s" % (latest, mb)] = {"status": rel_status}
        responses.update(api_extra or {})
        c = [verdict_comment(1, "документы"), verdict_comment(2, "сломай", session=S2)]
        return gate(c, paths=("app/migrations/versions/0068_x.py",), api=FakeApi(responses))

    def test_pr_with_migration_waits_when_main_changed_migrations(self):
        # последний коммит main с миграциями не предок ответвления: main изменил миграции после него
        res = self.migration_gate(latest=self.MIG, rel_status="diverged").evaluate()
        self.assertEqual(res.state, "pending")
        self.assertIn("влейте main", res.title)
        for st in ("behind", "diverged"):
            self.assertEqual(self.migration_gate(latest=self.MIG, rel_status=st).evaluate().state, "pending", st)
        # коммит с миграциями до ответвления (ancestor merge-base) или сам merge-base: не мешает
        for st in ("ahead", "identical"):
            self.assertEqual(self.migration_gate(latest=self.MIG, rel_status=st).evaluate().state, "success", st)
        self.assertEqual(self.migration_gate(latest=self.MB).evaluate().state, "success")
        self.assertEqual(self.migration_gate().evaluate().state, "success")  # main миграции не трогал

    def test_migration_check_does_not_read_compare_files(self):
        # настоящий compare отдает files только на первой странице; страницы по files не запрашиваются (отставание на 100+ файлов)
        gt = self.migration_gate(latest=self.MIG, rel_status="ahead")
        gt.api.pages = lambda *a, **k: self.fail("pages не должны вызываться")
        self.assertEqual(gt.evaluate().state, "success")

    def test_migration_check_error_without_merge_base(self):
        gt = self.migration_gate(api_extra={"/repos/o/r/compare/%s...main" % HEAD: {"status": "diverged"}})
        with self.assertRaises(g.ApiError):
            gt.evaluate()

    def test_pr_without_migration_does_not_query_main(self):
        api = FakeApi()  # любой запрос compare дал бы ошибку
        c = [verdict_comment(1, "документы"), verdict_comment(2, "сломай", session=S2)]
        self.assertEqual(gate(c, paths=("web/src/screens/Hello.tsx",), api=api).evaluate().state, "success")

    def test_migration_check_failure_is_an_error(self):
        api = FakeApi()
        c = [verdict_comment(1, "документы"), verdict_comment(2, "сломай", session=S2)]
        with self.assertRaises(g.ApiError):
            gate(c, paths=("app/migrations/versions/0068_x.py",), api=api).evaluate()


class RunTest(unittest.TestCase):
    """Итог пишется статусом коммита «Приемка» (решение 853), не check run."""

    def setup_api(self, comments, head=HEAD, pr=None, files_=("docs/X.md",), later_head=None):
        pr = pr or pr_data(head=head)
        seq = [pr, pr_data(head=later_head or head)]
        api = FakeApi({
            "/repos/o/r/pulls/7": lambda: seq.pop(0) if len(seq) > 1 else seq[0],
            "/repos/o/r/pulls/7/files": files(*files_),
            "/repos/o/r/pulls/7/commits": [{"sha": head, "commit": {"message": "x"}}],
            "/repos/o/r/issues/7/comments": comments,
        })
        return api

    def run_pr(self, api):
        rep = g.Reporter(api, "https://example/run/1")
        return g.evaluate_pr(api, 7, "main", rep)

    def statuses(self, api):
        return [c for c in api.calls if c[0] == "POST" and "/statuses/" in c[1]]

    def test_begin_pending_then_success_status(self):
        api = self.setup_api([verdict_comment(1, "документы"), verdict_comment(2, "сломай", session=S2)])
        self.run_pr(api)
        self.assertEqual([c[0] for c in api.calls if c[0] != "GET"], ["POST", "POST"])
        begin, final = self.statuses(api)
        self.assertEqual(begin[1], "/repos/o/r/statuses/%s" % HEAD)
        self.assertEqual((begin[2]["context"], begin[2]["state"], begin[2]["description"]), ("Приемка", "pending", g.BEGIN))
        self.assertEqual((final[2]["context"], final[2]["state"]), ("Приемка", "success"))
        self.assertEqual(final[2]["target_url"], "https://example/run/1")
        self.assertLessEqual(len(final[2]["description"]), 140)
        self.assertFalse([c for c in api.calls if c[0] == "POST" and "check-runs" in c[1]])  # check run больше не создается

    def test_success_without_auto_merge_says_so(self):
        good = [verdict_comment(1, "документы"), verdict_comment(2, "сломай", session=S2)]
        api = self.setup_api(good)
        self.run_pr(api)
        self.assertIn("автослияние не было включено", self.statuses(api)[-1][2]["description"])
        self.assertEqual(self.statuses(api)[-1][2]["state"], "success")  # не блокирует: это подсказка, не условие
        pr = pr_data()
        pr["auto_merge"] = {"merge_method": "squash"}
        api = self.setup_api(good, pr=pr)
        self.run_pr(api)
        self.assertNotIn("автослияние", self.statuses(api)[-1][2]["description"])

    def test_pending_result_is_pending_status_not_begin(self):
        api = self.setup_api([])
        self.run_pr(api)
        final = self.statuses(api)[-1]
        self.assertEqual(final[2]["state"], "pending")
        self.assertNotEqual(final[2]["description"], g.BEGIN)
        self.assertIn("ждет приемки", final[2]["description"])

    def test_failure_status(self):
        api = self.setup_api([verdict_comment(1, "сломай", "CHANGES REQUESTED")])
        self.run_pr(api)
        self.assertEqual(self.statuses(api)[-1][2]["state"], "failure")

    def test_long_title_is_cut_to_status_limit(self):
        rep = g.Reporter(FakeApi(), "u")
        rep.finish(HEAD, 1, g.Result("pending", "x" * 500))
        self.assertEqual(len(self.statuses(rep.api)[-1][2]["description"]), 140)

    def test_head_changed_during_calculation_writes_nothing_final(self):
        api = self.setup_api([verdict_comment(1, "документы"), verdict_comment(2, "сломай", session=S2)], later_head="c" * 40)
        out = self.run_pr(api)
        self.assertIn("сменился", out)
        self.assertEqual([c[2]["description"] for c in self.statuses(api)], [g.BEGIN])

    def test_api_failure_marks_status_failed_and_raises(self):
        api = self.setup_api([])
        api.responses["/repos/o/r/issues/7/comments"] = g.ApiError("down")
        with self.assertRaises(g.ApiError):
            self.run_pr(api)
        self.assertEqual(self.statuses(api)[-1][2]["state"], "failure")

    def test_draft_is_evaluated_normally_with_a_note(self):
        api = self.setup_api([verdict_comment(1, "документы"), verdict_comment(2, "сломай", session=S2)], pr=pr_data(draft=True))
        out = self.run_pr(api)
        self.assertEqual(self.statuses(api)[-1][2]["state"], "success")  # слияние черновика невозможно и без ворот
        self.assertIn("черновике", out)

    def test_newer_calculation_wins_over_later_finish(self):
        """Расчет X прочитал два APPROVED, потом пришел CHANGES REQUESTED, расчет Y начат позже и видит его. Y пишет
        failure, X заканчивает последним, но не пишет: есть BEGIN новее его. Итог за начатым последним."""
        good = [verdict_comment(1, "документы"), verdict_comment(2, "сломай", session=S2)]
        bad = good + [verdict_comment(3, "сломай", "CHANGES REQUESTED", session=S3, time="2026-12-16T12:00:00Z")]
        api = self.setup_api(good)
        rep = g.Reporter(api, "u")
        key = "/repos/o/r/commits/%s/statuses" % HEAD
        api.responses[key] = lambda: [{"id": c[3], "context": c[2]["context"], "description": c[2]["description"]}
                                      for c in reversed(self.statuses(api))]
        x = rep.begin(HEAD)
        gate_x = g.Gate(api, pr_data(), files("docs/X.md"), [{"sha": HEAD, "commit": {"message": "x"}}], good)
        y = rep.begin(HEAD)
        gate_y = g.Gate(api, pr_data(), files("docs/X.md"), [{"sha": HEAD, "commit": {"message": "x"}}], bad)
        self.assertGreater(y, x)
        self.assertTrue(rep.finish(HEAD, y, gate_y.evaluate()))
        self.assertFalse(rep.finish(HEAD, x, gate_x.evaluate()))
        self.assertEqual([c[2]["state"] for c in self.statuses(api)], ["pending", "pending", "failure"])

    def status_api(self, api):
        """Статусы FakeApi из сделанных POST, от новых к старым, как отдает GitHub."""
        key = "/repos/o/r/commits/%s/statuses" % HEAD
        api.responses[key] = lambda: [{"id": c[3], "context": c[2]["context"], "description": c[2]["description"],
                                       "state": c[2]["state"]} for c in reversed(self.statuses(api))]
        return api

    def test_late_write_after_newer_final_becomes_race_pending(self):
        """Ж1 «сломай» PR 853: X прошел newer_begin, его запись задержалась; Y начат позже и записал failure; запись X
        приходит последней. После записи X видит более новое начало с итогом до своего и ставит pending «гонка»."""
        api = self.status_api(FakeApi())
        rep = g.Reporter(api, "u")
        x = rep.begin(HEAD)
        real_post = api.post
        def post_with_newer_round(path, body):  # прямо перед записью итога X проходит весь расчет Y
            api.post = real_post
            y = rep.begin(HEAD)
            rep.finish(HEAD, y, g.Result("failure", "есть CHANGES REQUESTED"))
            return real_post(path, body)
        api.post = post_with_newer_round
        self.assertTrue(rep.finish(HEAD, x, g.Result("success", "приемка набрана")))
        self.assertEqual([(c[2]["state"], c[2]["description"]) for c in self.statuses(api)], [
            ("pending", g.BEGIN), ("pending", g.BEGIN), ("failure", "есть CHANGES REQUESTED"),
            ("success", "приемка набрана"), ("pending", g.RACE)])

    def test_newer_begin_without_final_is_not_a_race(self):
        """Более новый расчет начат, но итог еще не записал: он запишет после нас, гонки нет."""
        api = self.status_api(FakeApi())
        rep = g.Reporter(api, "u")
        x = rep.begin(HEAD)
        real_post = api.post
        def post_with_newer_begin(path, body):
            api.post = real_post
            rep.begin(HEAD)
            return real_post(path, body)
        api.post = post_with_newer_begin
        rep.finish(HEAD, x, g.Result("success", "ok"))
        self.assertNotIn(g.RACE, [c[2]["description"] for c in self.statuses(api)])

    def test_status_pages_stop_at_own_id(self):
        api = FakeApi()
        pages = {1: [{"id": 500 - i, "context": "Приемка", "description": "x"} for i in range(100)],
                 2: [{"id": 300, "context": "Приемка", "description": g.BEGIN}] + [{"id": 10, "context": "Приемка", "description": "y"}]}
        calls = []
        def get(path, params=None):
            calls.append(params["page"])
            return pages[params["page"]]
        api.get = get
        self.assertTrue(g.Reporter(api, "u").newer_begin(HEAD, 200))
        self.assertEqual(calls, [1, 2])
        calls.clear()
        self.assertFalse(g.Reporter(api, "u").newer_begin(HEAD, 450))
        self.assertEqual(calls, [1])  # на первой странице уже есть id не больше своего

    def test_unchanged_legacy_check_run_is_reported(self):
        key = "/repos/o/r/commits/%s/check-runs" % HEAD
        api = self.setup_api([verdict_comment(1, "документы"), verdict_comment(2, "сломай", session=S2)])
        api.responses[key] = {"check_runs": [
            {"id": 52, "name": "Приемка", "status": "completed", "conclusion": "failure", "app": {"id": 15368}}]}
        api.responses["PATCH /repos/o/r/check-runs/52"] = {"conclusion": "failure"}
        out = self.run_pr(api)
        self.assertIn("52 не изменилась", out)

    def test_foreign_context_or_final_status_does_not_stop_writing(self):
        api = FakeApi({"/repos/o/r/commits/%s/statuses" % HEAD: [
            {"id": 900, "context": "Другая", "description": g.BEGIN},
            {"id": 901, "context": "Приемка", "description": "приемка набрана: уровень «полный»"}]})
        self.assertTrue(g.Reporter(api, "u").finish(HEAD, 5, g.Result("success", "ok")))

    def test_legacy_check_runs_are_retired_as_neutral(self):
        """Прежние check run «Приемка» (in_progress и failure) закрываются neutral: оба источника с одним именем должны
        проходить; зеленые, чужие по приложению и чужие по имени не трогаются."""
        key = "/repos/o/r/commits/%s/check-runs" % HEAD
        api = self.setup_api([verdict_comment(1, "документы"), verdict_comment(2, "сломай", session=S2)])
        api.responses[key] = {"check_runs": [
            {"id": 51, "name": "Приемка", "status": "in_progress", "conclusion": None, "app": {"id": 15368}},
            {"id": 52, "name": "Приемка", "status": "completed", "conclusion": "failure", "app": {"id": 15368}},
            {"id": 53, "name": "Приемка", "status": "completed", "conclusion": "success", "app": {"id": 15368}},
            {"id": 54, "name": "Приемка", "status": "in_progress", "conclusion": None, "app": {"id": 999}},
            {"id": 55, "name": "backend", "status": "in_progress", "conclusion": None, "app": {"id": 15368}}]}
        self.run_pr(api)
        patched = [c for c in api.calls if c[0] == "PATCH"]
        self.assertEqual([c[1] for c in patched], ["/repos/o/r/check-runs/51", "/repos/o/r/check-runs/52"])
        for c in patched:
            self.assertEqual((c[2]["status"], c[2]["conclusion"]), ("completed", "neutral"))

    def test_legacy_retire_failure_does_not_break_calculation(self):
        key = "/repos/o/r/commits/%s/check-runs" % HEAD
        api = self.setup_api([verdict_comment(1, "документы"), verdict_comment(2, "сломай", session=S2)])
        api.responses[key] = g.ApiError("403")
        out = self.run_pr(api)
        self.assertEqual(self.statuses(api)[-1][2]["state"], "success")
        self.assertIn("не прочитаны", out)

    def test_truncated_file_list_means_full_level(self):
        pr = pr_data(body="Уровень приемки: легкий")
        pr["changed_files"] = 3001
        gt = gate([verdict_comment(1, "документы")], paths=("docs/A.md",), pr=pr)
        self.assertEqual(gt.level()[0], "полный")
        pr["changed_files"] = 1
        self.assertEqual(gate([verdict_comment(1, "документы")], paths=("docs/A.md",), pr=pr).level()[0], "легкий")

    def test_foreign_base_and_closed(self):
        for pr in (pr_data(base="other"), pr_data(state="closed")):
            api = self.setup_api([], pr=pr)
            self.assertIn("пропуск", self.run_pr(api))
            self.assertEqual([c for c in api.calls if c[0] != "GET"], [])

    def test_target_prs_by_event(self):
        api = FakeApi({"/repos/o/r/commits/%s/pulls" % HEAD: [
            {"number": 7, "state": "open", "head": {"sha": HEAD}, "base": {"ref": "main"}},
            {"number": 8, "state": "open", "head": {"sha": OLD}, "base": {"ref": "main"}},   # другой head
            {"number": 9, "state": "closed", "head": {"sha": HEAD}, "base": {"ref": "main"}},
            {"number": 10, "state": "open", "head": {"sha": HEAD}, "base": {"ref": "dev"}},
        ], "/repos/o/r/pulls": [{"number": 3}, {"number": 4}, {"number": 5}, {"number": 6}, {"number": 7}],
            "/repos/o/r/pulls/3/files": [{"filename": "app/migrations/versions/0190_x.py"}],
            "/repos/o/r/pulls/4/files": [{"filename": "docs/A.md"}],
            "/repos/o/r/pulls/5/files": [{"filename": "docs/a.py", "previous_filename": "app/migrations/versions/0189_x.py"}],
            "/repos/o/r/pulls/6/files": g.ApiError("502"), "/repos/o/r/pulls/7/files": ValueError("обрыв ответа")})
        t = g.target_prs
        self.assertEqual(t(api, "issue_comment", {"issue": {"number": 5, "pull_request": {}}}, "main", ""), [5])
        self.assertEqual(t(api, "issue_comment", {"issue": {"number": 5}}, "main", ""), [])
        run = {"workflow_run": {"head_sha": HEAD.upper(), "event": "pull_request"}}
        self.assertEqual(t(api, "workflow_run", run, "main", ""), [7])
        self.assertEqual(t(api, "workflow_run", {"workflow_run": {"head_sha": HEAD, "event": "push"}}, "main", ""), [])
        self.assertEqual(t(api, "workflow_run", {"workflow_run": {"head_sha": "x; rm -rf", "event": "pull_request"}}, "main", ""), [])
        self.assertEqual(t(api, "workflow_dispatch", {}, "main", "12"), [12])
        self.assertEqual(t(api, "workflow_dispatch", {}, "main", ""), [3, 4, 5, 6, 7])
        # миграция в main: PR без миграции (4) не пересчитывается, непрочитанные (6, 7) пересчитываются
        found = iter(t(api, "push", {"ref": "refs/heads/main"}, "main", ""))
        self.assertEqual(next(found), 3)
        # первый PR с миграцией отдан на расчет раньше, чем прочитаны файлы остальных: защита не ждет чужих сбоев GitHub
        self.assertNotIn(("GET", "/repos/o/r/pulls/4/files"), api.calls)
        self.assertEqual(list(found), [5, 6, 7])
        self.assertEqual(t(api, "push", {"ref": "refs/heads/dev"}, "main", ""), [])
        self.assertEqual(t(api, "push", {}, "main", ""), [])


class SweepTest(unittest.TestCase):
    """После сорванного расчета (кончился лимит запросов) ворота сами досчитывают пропущенные PR."""
    NOW = 1798590600
    LIMIT = g.RateLimited("кончился часовой запас запросов GitHub (15000), ждать до 03:50 МСК, пересчет после ближайшего CI")

    def at(self, minutes):
        return g.time.strftime("%Y-%m-%dT%H:%M:%SZ", g.time.gmtime(self.NOW - minutes * 60))

    def api(self, failed, **last):
        """last: PR -> (минут назад, описание) последнего статуса «Приемка» или None."""
        pulls = [{"number": int(n[1:]), "head": {"sha": n}} for n in last]
        said = {"/repos/o/r/commits/%s/statuses" % n: [{"context": "другая", "created_at": self.at(0), "description": g.BEGIN}] + (
            [{"context": "Приемка", "created_at": self.at(v[0]), "description": v[1]},
             {"context": "Приемка", "created_at": self.at(500), "description": g.FAILED}] if v else []) for n, v in last.items()}
        return FakeApi({"/repos/o/r/actions/workflows/review-gate.yml/runs": {
            "workflow_runs": [{"updated_at": self.at(failed)}] if failed is not None else []}, "/repos/o/r/pulls": pulls, **said})

    def test_quiet_hour_costs_one_request(self):
        for failed in (None, 91):
            api = self.api(failed, p1=(300, "ждет приемки"))
            self.assertEqual(g.missed(api, "main", self.NOW), [])
            self.assertEqual(len(api.calls), 1)

    def test_only_prs_without_a_fresh_result(self):
        api = self.api(20, p1=(300, "ждет приемки"), p2=(20, "приемка набрана"), p3=(19, "приемка набрана"), p4=None,
                       p5=(5, g.FAILED + ": KeyError"), p6=(11, g.BEGIN), p7=(9, g.BEGIN), p8=(9, None), p9=(1, g.RACE))
        self.assertEqual(g.missed(api, "main", self.NOW), [1, 2, 4, 5, 6, 9])

    def main(self, event_name, missed, one):
        calls, out = [], io.StringIO()

        def calc(api, n, branch, reporter):
            calls.append(n)
            return one(n)
        with tempfile.TemporaryDirectory() as tmp:
            event = Path(tmp, "e.json")
            event.write_text("{}", encoding="utf-8")
            env = {"GITHUB_REPOSITORY": "o/r", "GITHUB_TOKEN": "x", "GITHUB_EVENT_NAME": event_name, "GITHUB_EVENT_PATH": str(event)}
            with unittest.mock.patch.dict(os.environ, env), unittest.mock.patch.object(g, "target_prs", return_value=[1]), \
                    unittest.mock.patch.object(g, "missed", missed), unittest.mock.patch.object(g, "evaluate_pr", calc), \
                    contextlib.redirect_stdout(out):
                return g.main(), calls, out.getvalue()

    def test_sweep_runs_after_ci_only_and_never_reddens(self):
        def broken(n):
            if n == 3:
                raise ValueError("сбой")
            return "ok %d" % n
        self.assertEqual(self.main("workflow_run", lambda *a: [1, 3, 4], broken)[:2], (0, [1, 3, 4]))
        self.assertEqual(self.main("issue_comment", lambda *a: [3, 4], broken)[:2], (0, [1]))

        def closed(*a):
            raise g.ApiError("403")
        code, calls, out = self.main("workflow_run", closed, broken)
        self.assertEqual((code, calls), (0, [1]))
        self.assertIn("не досчитаны", out)

    def test_sweep_stops_when_the_limit_is_spent(self):
        def one(n):
            if n > 1:
                raise self.LIMIT
            return "ok"
        code, calls, out = self.main("workflow_run", lambda *a: [3, 4], one)
        self.assertEqual((code, calls), (0, [1, 3]))
        self.assertIn("ждать до 03:50 МСК", out)

    def test_own_failure_is_red_and_skips_the_sweep(self):
        def one(n):
            raise self.LIMIT
        code, calls, out = self.main("workflow_run", lambda *a: [3], one)
        self.assertEqual((code, calls), (1, [1]))
        self.assertIn("::error::PR 1", out)

    def test_limit_is_written_on_the_pr_even_when_reading_is_closed(self):
        api = RunTest.setup_api(None, [])
        for path in ("/repos/o/r/pulls/7/files", "/repos/o/r/commits/%s/statuses" % HEAD):
            api.responses[path] = self.LIMIT
        with self.assertRaises(g.RateLimited):
            g.evaluate_pr(api, 7, "main", g.Reporter(api, "u"))
        last = [c for c in api.calls if c[0] == "POST"][-1][2]
        self.assertEqual(last["state"], "failure")
        self.assertEqual(last["description"], "%s: %s" % (g.FAILED, self.LIMIT))
        self.assertLessEqual(len(last["description"]), g.STATUS_DESCRIPTION_MAX)

    def test_other_failure_names_only_its_type(self):
        api = RunTest.setup_api(None, [])
        api.responses["/repos/o/r/pulls/7/files"] = g.ApiError("адрес и подробности")
        with self.assertRaises(g.ApiError):
            g.evaluate_pr(api, 7, "main", g.Reporter(api, "u"))
        last = [c for c in api.calls if c[0] == "POST"][-1][2]
        self.assertEqual(last["description"], g.FAILED + ": ApiError; повторите запуском «Ворота приемки»")


class MainTest(unittest.TestCase):
    def test_unread_list_of_prs_is_a_plain_refusal(self):
        with tempfile.TemporaryDirectory() as tmp:
            event, out = Path(tmp, "e.json"), io.StringIO()
            event.write_text("{}", encoding="utf-8")
            env = {"GITHUB_REPOSITORY": "o/r", "GITHUB_TOKEN": "x", "GITHUB_EVENT_NAME": "workflow_run", "GITHUB_EVENT_PATH": str(event)}
            with unittest.mock.patch.dict(os.environ, env), unittest.mock.patch.object(g, "target_prs", side_effect=SweepTest.LIMIT), \
                    contextlib.redirect_stdout(out):
                self.assertEqual(g.main(), 1)
            self.assertIn("::error::список PR не прочитан: кончился часовой запас", out.getvalue())

    def test_exit_code_and_empty_list(self):
        with tempfile.TemporaryDirectory() as tmp:
            event = Path(tmp, "e.json")
            event.write_text("{}", encoding="utf-8")
            env = {"GITHUB_REPOSITORY": "o/r", "GITHUB_TOKEN": "x", "GITHUB_EVENT_NAME": "push", "GITHUB_EVENT_PATH": str(event)}
            for numbers, code, line, seen in (([], 0, "Нет PR для расчета", []), ([3, 4], 1, "ok 4", [3, 4]), ([4], 0, "ok 4", [4])):
                calls, out = [], io.StringIO()

                def one(api, n, branch, reporter, calls=calls):
                    calls.append(n)
                    if n == 3:
                        raise ValueError("сбой")
                    return "ok %d" % n
                with self.subTest(numbers), unittest.mock.patch.dict(os.environ, env), unittest.mock.patch.object(g, "target_prs", return_value=iter(numbers)), \
                        unittest.mock.patch.object(g, "evaluate_pr", one), contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
                    self.assertEqual(g.main(), code)
                    self.assertIn(line, out.getvalue())
                    self.assertEqual(calls, seen)
                    self.assertEqual("Нет PR" in out.getvalue(), not numbers)


class WorkflowTest(unittest.TestCase):
    """Устройство workflow: определение из main, без кода PR, без секретов, права минимальны."""

    @classmethod
    def setUpClass(cls):
        text = (ROOT / ".github" / "workflows" / "review-gate.yml").read_text(encoding="utf-8")
        cls.text = text
        cls.doc = yaml.safe_load(text)

    def test_triggers_exclude_pull_request_events(self):
        on = self.doc.get("on", self.doc.get(True))
        self.assertEqual(set(on), {"workflow_run", "issue_comment", "workflow_dispatch", "push"})
        # push только в main и только с миграциями (#801, С1): пересчет, а не код ветки
        self.assertEqual(on["push"], {"branches": ["main"], "paths": ["app/migrations/**"]})
        self.assertEqual(on["workflow_run"]["workflows"], ["Проверка приложения"])
        ci = yaml.safe_load((ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8"))
        self.assertEqual(ci["name"], "Проверка приложения")  # имя, по которому ворота ждут CI

    def test_least_privilege_and_no_pr_code(self):
        self.assertEqual(self.doc["permissions"], {})
        job = self.doc["jobs"]["gate"]
        self.assertEqual(job["permissions"], {"contents": "read", "pull-requests": "read", "issues": "read", "checks": "write",
                                            "statuses": "write", "actions": "read"})
        for step in job["steps"]:
            if "uses" in step:
                self.assertEqual(step["with"]["ref"], "${{ github.event.repository.default_branch }}")
                self.assertEqual(step["with"]["persist-credentials"], False)
        exprs = [e for e in re.findall(r"\$\{\{(.*?)\}\}", self.text, re.S) if "secrets" in e.lower()]
        self.assertEqual([e.strip() for e in exprs], ["secrets.GITHUB_TOKEN"])  # других секретов в выражениях нет
        # текст комментария никуда не подставляется: его видит только условие «это новая заявка», ответ которого да или нет
        self.assertEqual(self.text.count(self.CLAIM), 2)
        self.assertNotIn("github.event.comment", self.text.replace(self.CLAIM, ""))
        self.assertNotIn("head_ref", self.text)
        self.assertNotIn("head_branch", self.text)
        self.assertNotIn("pull_request_target", self.doc.get("on", self.doc.get(True)))

    def test_run_uses_isolated_python_and_script_from_main(self):
        step = self.doc["jobs"]["gate"]["steps"][-1]
        self.assertEqual(step["run"], "python3 -I scripts/review_gate.py")
        self.assertEqual(set(step["env"]), {"GITHUB_TOKEN", "INPUT_PR"})

    def test_no_other_workflow_can_write_the_check(self):
        """Любое задание приложения GitHub Actions с именем «Приемка» или запись check-runs из чужого workflow подменили
        бы проверку: такого в других workflow нет (ограниченная защита: меняется только PR с полным уровнем)."""
        for path in workflow_files():
            if path.name == "review-gate.yml":
                continue
            text = path.read_text(encoding="utf-8")
            self.assertNotIn("check-runs", text, path.name)
            self.assertNotIn("/statuses", text, path.name)  # статус коммита «Приемка» (решение 853)
            self.assertNotIn("review_gate", text.replace("test_review_gate", ""), path.name)
            for job_id, job in yaml.safe_load(text).get("jobs", {}).items():
                for name in (job_id, str(job.get("name", ""))):
                    self.assertNotEqual(name.strip().casefold(), g.CHECK_NAME.casefold(), "%s: %s" % (path.name, job_id))

    def test_job_name_is_not_the_check_name(self):
        # проверка «Приемка» создается скриптом; задание с таким же именем подменило бы ее
        self.assertNotEqual(self.doc["jobs"]["gate"]["name"], g.CHECK_NAME)
        self.assertNotEqual(self.doc["name"], g.CHECK_NAME)

    CLAIM = ("github.event_name == 'issue_comment' && github.event.action == 'created'"
             " && startsWith(github.event.comment.body, 'Беру приемку')")

    def test_new_claim_starts_no_calculation_and_displaces_none(self):
        """Заявка запускала расчет наравне с вердиктом: почти половина расчетов тратила общий запас запросов впустую."""
        self.assertTrue(self.doc["jobs"]["gate"]["if"].endswith("&& !(%s) }}" % self.CLAIM))
        # своя группа: ждущий расчет вердикта заявка не вытесняет, даже когда ее задание пропущено
        self.assertTrue(self.doc["concurrency"]["group"].startswith("review-gate-${{ %s && github.run_id || github.event.issue.number" % self.CLAIM))

    def test_claim_never_changes_the_result(self):
        queue = (ROOT / "scripts" / "review_queue.py").read_text(encoding="utf-8")
        self.assertIn('"Беру приемку | head %s', queue)  # заявку пишет очередь, условие узнает ее по этому началу
        claim = {**verdict_comment(9, "сломай"), "body": "Беру приемку | head %s | роль: «сломай»\nsession=%s\nAPPROVED" % (HEAD, S1)}
        self.assertIsNone(g.parse_verdict(claim))
        for said in ([], [verdict_comment(1, "документы")], [verdict_comment(1, "документы"), verdict_comment(2, "сломай", session=S2)],
                     [verdict_comment(1, "сломай", "CHANGES REQUESTED")]):
            a, b = gate(said).evaluate(), gate([*said, claim]).evaluate()
            self.assertEqual((a.state, a.title, a.lines), (b.state, b.title, b.lines))

    def test_job_filters(self):
        cond = self.doc["jobs"]["gate"]["if"]
        self.assertIn("github.event.issue.pull_request", cond)
        self.assertIn("github.event.workflow_run.event == 'pull_request'", cond)
        self.assertNotIn("push", cond)  # задание на push в main не отсекается условием (#801, С1)

    def test_concurrency_serializes_per_pr_without_cancel(self):
        c = self.doc["concurrency"]
        self.assertFalse(c["cancel-in-progress"])
        self.assertIn("github.event.issue.number", c["group"])
        self.assertIn("github.event.workflow_run.head_sha", c["group"])


if __name__ == "__main__":
    unittest.main()
