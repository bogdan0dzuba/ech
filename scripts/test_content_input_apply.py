"""Сторона раннера канала входа в ech-content (PR 829, scripts/content_input_apply.py): на настоящем git.

Проверяется: манифест по файлам репозитория (sha256; отметка плана или manual; ссылки отвергаются); разбор ответа сервера
строго (схема, счетчики, имена файлов, публичный клиент, отметка плана); запись только трех имен в `content/<slug>/`, по
одному коммиту на клиента, граница клиента `check_content_range.py` проходит; повтор того же ответа ничего не меняет;
ссылки и грязная рабочая копия отвергаются; в журнал идут только счетчики и фиксированные слова.
"""
import contextlib
import datetime as dt
import hashlib
import io
import json
import os
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

import content_input_apply as cia

HERE = Path(__file__).resolve().parent
H64 = "a" * 64
PLAN = "# slug\tprimary_query\n# plan_sha=%s\nteme\tзапрос\n" % H64


def git(cwd, *args, check=True):
    return subprocess.run(["git", "-C", str(cwd), "-c", "user.name=t", "-c", "user.email=t@example.invalid",
                           "-c", "commit.gpgsign=false", *args], capture_output=True, text=True, check=check)


def resp(*items, counts=None):
    return {"schema": 1, "counts": counts if counts is not None else {"items": len(items)},
            "items": [{"slug": s, "files": f} for s, f in items]}


@unittest.skipUnless(shutil.which("git"), "нужен git")
class Apply(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.repo = Path(self.tmp.name) / "r"
        self.repo.mkdir()
        git(self.repo, "init", "-q", "-b", "main")
        (self.repo / "README.md").write_text("x\n", encoding="utf-8")
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "-m", "base")
        self.base = git(self.repo, "rev-parse", "HEAD").stdout.strip()

    def put(self, rel, text):
        p = self.repo / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")
        return p

    def run_cli(self, *args):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc = cia.main(list(args))
        return rc, out.getvalue()

    def apply_json(self, data):
        f = Path(self.tmp.name) / "resp.json"
        f.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        return self.run_cli("apply", "--repo", str(self.repo), "--json", str(f))

    def test_file_the_server_cannot_take_back_is_not_put(self):
        """Прежний echo-ctl не знает имени: задания отдаются релизом, но отозвать их было бы нечем."""
        f = Path(self.tmp.name) / "resp.json"
        f.write_text(json.dumps({"schema": 1, "counts": {}, "items": [{"slug": "shop-ru", "files": {
            "site-pages.tsv": "# нет\n", "improve-tasks.json": "{}\n"}}]}), encoding="utf-8")
        args = ("apply", "--repo", str(self.repo), "--json", str(f))
        self.assertEqual(self.run_cli(*args, "--without", "improve-tasks.json")[0], 0)
        self.assertEqual([p.name for p in (self.repo / "content/shop-ru").iterdir()], ["site-pages.tsv"])
        self.assertEqual(self.run_cli(*args)[0], 0)
        self.assertTrue((self.repo / "content/shop-ru/improve-tasks.json").is_file())

    # ---------- манифест ----------

    def test_manifest_lists_known_files_with_hash_and_plan_mark(self):
        self.put("content/shop-ru/brief-public.md", "бриф\n")
        self.put("content/shop-ru/site-pages.tsv", "# нет\n")
        self.put("content/shop-ru/plan.tsv", PLAN)
        self.put("content/hand-ru/plan.tsv", "# slug\nx\ty\n")                  # без отметки: ручной
        self.put("content/twice-ru/plan.tsv", PLAN + "# plan_sha=%s\n" % ("b" * 64))  # две отметки: ручной
        self.put("content/shop-ru/2026-12/01-a.md", "статья\n")                  # статьи в манифест не идут
        self.put("content/shop-ru/prices.md", "цены\n")
        self.put("content/Bad_Name/brief-public.md", "x\n")                      # не имя клиента сервера
        out = Path(self.tmp.name) / "m.tsv"
        rc, log = self.run_cli("manifest", "--repo", str(self.repo), "--out", str(out))
        self.assertEqual(rc, 0)
        lines = out.read_text(encoding="utf-8").splitlines()
        sha = lambda s: hashlib.sha256(s.encode("utf-8")).hexdigest()  # noqa: E731
        self.assertEqual(lines, [
            "hand-ru\tplan.tsv\tmanual",
            "shop-ru\tbrief-public.md\t" + sha("бриф\n"),
            "shop-ru\tsite-pages.tsv\t" + sha("# нет\n"),
            "shop-ru\tplan.tsv\t" + H64,
            "twice-ru\tplan.tsv\tmanual",
        ])
        self.assertEqual(log, "манифест: строк 5\n")
        self.assertNotIn("shop", log)

    def test_manifest_empty_repo(self):
        out = Path(self.tmp.name) / "m.tsv"
        self.assertEqual(self.run_cli("manifest", "--repo", str(self.repo), "--out", str(out))[0], 0)
        self.assertEqual(out.read_text(encoding="utf-8"), "")

    def test_manifest_refuses_symlinks(self):
        (self.repo / "content" / "a-ru").mkdir(parents=True)
        os.symlink("/etc/passwd", self.repo / "content" / "a-ru" / "brief-public.md")
        out = Path(self.tmp.name) / "m.tsv"
        rc, log = self.run_cli("manifest", "--repo", str(self.repo), "--out", str(out))
        self.assertEqual(rc, 1)
        self.assertNotIn("a-ru", log)
        self.assertNotIn("passwd", log)

    def test_manifest_limit(self):
        for i in range(cia.MAX_MANIFEST_LINES // 3 + 1):
            for name in cia.FILES:
                self.put("content/c%d/%s" % (i, name), "x\n")
        with self.assertRaises(cia.Refuse):
            cia.build_manifest(self.repo)

    # ---------- ответ сервера ----------

    def test_apply_writes_only_named_files_one_commit_per_client(self):
        data = resp(("shop-ru", {"brief-public.md": "бриф\n", "site-pages.tsv": "# нет\n", "plan.tsv": PLAN}),
                    ("kuhni-ru", {"brief-public.md": "другой бриф\n"}),
                    counts={"items": 2, "blocked_no_site": 1})
        rc, log = self.apply_json(data)
        self.assertEqual(rc, 0, log)
        self.assertEqual((self.repo / "content/shop-ru/plan.tsv").read_text(encoding="utf-8"), PLAN)
        self.assertEqual((self.repo / "content/kuhni-ru/brief-public.md").read_text(encoding="utf-8"), "другой бриф\n")
        commits = git(self.repo, "log", "--format=%an|%ae|%s", self.base + "..HEAD").stdout.splitlines()
        self.assertEqual(len(commits), 2)
        self.assertTrue(all(c.startswith("Echo AI content-input|content-input@users.noreply.github.com|") for c in commits))
        # по одному клиенту в коммите
        for sha in git(self.repo, "rev-list", self.base + "..HEAD").stdout.split():
            names = git(self.repo, "diff-tree", "--no-commit-id", "--name-only", "-r", sha).stdout.split()
            self.assertEqual(len({n.split("/")[1] for n in names}), 1)
        self.assertEqual(git(self.repo, "status", "--porcelain").stdout, "")
        self.assertIn("клиентов в ответе: 2; файлов записано: 4; без изменений: 0; коммитов: 2", log)
        self.assertIn("счетчики сервера: blocked_no_site=1, items=2", log)
        for secret in ("shop", "kuhni", "бриф", "plan.tsv"):
            self.assertNotIn(secret, log)
        # граница клиента закрытого репозитория принимает результат
        r = subprocess.run(["python3", "-I", str(HERE / "check_content_range.py"), "--repo", str(self.repo),
                            "--base", self.base, "--counts-only"], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def test_client_error_turns_the_workflow_red_after_the_rest_is_published(self):
        """Строка счетчиков и условие в content-input.yml говорят об одном; шаг стоит после пуша остальных клиентов."""
        flow = (ECH / ".github" / "workflows" / "content-input.yml").read_text(encoding="utf-8")
        pattern = re.search(r"grep -qE '([^']*client_error=)'", flow).group(1)
        for counts, red in (({"client_error": 1}, True), ({"blocked": 2, "client_error": 1, "items": 1}, True),
                            ({"blocked": 2, "improve_error": 1}, False), ({"not_client_error": 1}, False)):
            src = Path(self.tmp.name) / "in.json"
            src.write_text(json.dumps(resp(counts=counts)), encoding="utf-8")
            rc, log = self.run_cli("apply", "--repo", str(self.repo), "--json", str(src))
            found = subprocess.run(["grep", "-qE", pattern], input=log, text=True).returncode == 0
            self.assertEqual((rc, found), (0, red), counts)
        self.assertLess(flow.index("content_input_apply.py publish"), flow.index("steps.apply.outputs.client_error == '1'"))

    def test_manifest_after_apply_matches_what_server_would_skip(self):
        files = {"brief-public.md": "бриф\n", "site-pages.tsv": "# нет\n", "plan.tsv": PLAN}
        self.assertEqual(self.apply_json(resp(("shop-ru", files)))[0], 0)
        m = cia.build_manifest(self.repo).splitlines()
        self.assertIn("shop-ru\tplan.tsv\t" + H64, m)
        self.assertIn("shop-ru\tbrief-public.md\t" + hashlib.sha256("бриф\n".encode()).hexdigest(), m)

    def test_repeat_of_same_response_changes_nothing(self):
        data = resp(("shop-ru", {"brief-public.md": "бриф\n"}))
        self.assertEqual(self.apply_json(data)[0], 0)
        head = git(self.repo, "rev-parse", "HEAD").stdout
        rc, log = self.apply_json(data)
        self.assertEqual(rc, 0)
        self.assertEqual(git(self.repo, "rev-parse", "HEAD").stdout, head)
        self.assertIn("файлов записано: 0; без изменений: 1; коммитов: 0", log)

    def test_changed_file_gets_new_commit(self):
        self.assertEqual(self.apply_json(resp(("shop-ru", {"brief-public.md": "один\n"})))[0], 0)
        self.assertEqual(self.apply_json(resp(("shop-ru", {"brief-public.md": "два\n"})))[0], 0)
        self.assertEqual(len(git(self.repo, "log", "--format=%H", self.base + "..HEAD").stdout.split()), 2)
        self.assertEqual((self.repo / "content/shop-ru/brief-public.md").read_text(encoding="utf-8"), "два\n")

    def test_other_files_of_client_are_untouched(self):
        self.put("content/shop-ru/2026-12/01-a.md", "статья\n")
        self.put("content/shop-ru/prices.md", "цены\n")
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "-m", "articles")
        self.assertEqual(self.apply_json(resp(("shop-ru", {"brief-public.md": "бриф\n"})))[0], 0)
        self.assertEqual((self.repo / "content/shop-ru/2026-12/01-a.md").read_text(encoding="utf-8"), "статья\n")
        self.assertEqual((self.repo / "content/shop-ru/prices.md").read_text(encoding="utf-8"), "цены\n")

    BAD = {
        "схема": lambda: {**resp(("a-ru", {"brief-public.md": "x\n"})), "schema": 2},
        "лишний ключ": lambda: {**resp(("a-ru", {"brief-public.md": "x\n"})), "extra": 1},
        "счетчик не число": lambda: resp(("a-ru", {"brief-public.md": "x\n"}), counts={"items": "1"}),
        "счетчик логический": lambda: resp(("a-ru", {"brief-public.md": "x\n"}), counts={"items": True}),
        "имя счетчика": lambda: resp(("a-ru", {"brief-public.md": "x\n"}), counts={"A b": 1}),
        "slug с путем": lambda: resp(("../x", {"brief-public.md": "x\n"})),
        "slug заглавный": lambda: resp(("Shop", {"brief-public.md": "x\n"})),
        "публичный клиент": lambda: resp(("echo-ai", {"brief-public.md": "x\n"})),
        "повтор клиента": lambda: resp(("a-ru", {"brief-public.md": "x\n"}), ("a-ru", {"plan.tsv": PLAN})),
        "чужое имя файла": lambda: resp(("a-ru", {"prices.md": "x\n"})),
        "путь вместо имени": lambda: resp(("a-ru", {"../brief-public.md": "x\n"})),
        "статья в ответе": lambda: resp(("a-ru", {"2026-12/01-a.md": "x\n"})),
        "пустой набор": lambda: resp(("a-ru", {})),
        "пустой файл": lambda: resp(("a-ru", {"brief-public.md": ""})),
        "файл не строка": lambda: resp(("a-ru", {"brief-public.md": 5})),
        "NUL в файле": lambda: resp(("a-ru", {"brief-public.md": "a\x00b"})),
        "plan без отметки": lambda: resp(("a-ru", {"plan.tsv": "# slug\nx\n"})),
        "plan с двумя отметками": lambda: resp(("a-ru", {"plan.tsv": PLAN + "# plan_sha=%s\n" % H64})),
        "элемент не словарь": lambda: {"schema": 1, "counts": {}, "items": ["a-ru"]},
        "items не список": lambda: {"schema": 1, "counts": {}, "items": {}},
    }

    def test_bad_responses_are_refused_before_any_write(self):
        for title, make in self.BAD.items():
            with self.subTest(title):
                rc, log = self.apply_json(make())
                self.assertEqual(rc, 1, title)
                self.assertTrue(log.startswith("::error::"), log)
                self.assertNotIn("a-ru", log)
                self.assertFalse((self.repo / "content").exists(), title)
                self.assertEqual(git(self.repo, "rev-parse", "HEAD").stdout.strip(), self.base)

    def test_client_with_too_big_file_is_skipped_others_are_written(self):
        big = "я" * (cia.MAX_FILE_BYTES // 2 + 1)
        rc, log = self.apply_json(resp(("a-ru", {"brief-public.md": big}), ("b-ru", {"brief-public.md": "x\n"})))
        self.assertEqual(rc, 0, log)
        self.assertIn("пропущено по размеру: 1", log)
        self.assertNotIn("a-ru", log)
        self.assertFalse((self.repo / "content/a-ru").exists())
        self.assertTrue((self.repo / "content/b-ru/brief-public.md").is_file())

    def test_not_json_and_too_big_are_refused(self):
        f = Path(self.tmp.name) / "r.json"
        f.write_text("не json", encoding="utf-8")
        self.assertEqual(self.run_cli("apply", "--repo", str(self.repo), "--json", str(f))[0], 1)
        f.write_bytes(b"\xff\xfe")
        self.assertEqual(self.run_cli("apply", "--repo", str(self.repo), "--json", str(f))[0], 1)
        f.write_bytes(b" " * (cia.MAX_JSON_BYTES + 1))
        self.assertEqual(self.run_cli("apply", "--repo", str(self.repo), "--json", str(f))[0], 1)
        self.assertEqual(self.run_cli("apply", "--repo", str(self.repo), "--json", str(f) + ".нет")[0], 1)

    def test_dirty_work_tree_is_refused(self):
        self.put("stray.txt", "x\n")
        rc, log = self.apply_json(resp(("a-ru", {"brief-public.md": "x\n"})))
        self.assertEqual(rc, 1)
        self.assertFalse((self.repo / "content").exists())

    def test_symlinked_target_and_dirs_are_refused(self):
        outside = Path(self.tmp.name) / "outside"
        outside.mkdir()
        (self.repo / "content" / "a-ru").mkdir(parents=True)
        os.symlink(outside / "x", self.repo / "content" / "a-ru" / "brief-public.md")
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "-m", "link")
        rc, _ = self.apply_json(resp(("a-ru", {"brief-public.md": "x\n"})))
        self.assertEqual(rc, 1)
        self.assertFalse((outside / "x").exists())
        shutil.rmtree(self.repo / "content")
        os.symlink(outside, self.repo / "content")
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "-m", "dirlink")
        rc, _ = self.apply_json(resp(("b-ru", {"brief-public.md": "x\n"})))
        self.assertEqual(rc, 1)
        self.assertEqual(list(outside.iterdir()), [])

    def test_no_temp_files_left(self):
        self.assertEqual(self.apply_json(resp(("a-ru", {"brief-public.md": "x\n"})))[0], 0)
        self.assertEqual(sorted(p.name for p in (self.repo / "content/a-ru").iterdir()), ["brief-public.md"])

    def test_last_layer_before_the_repository(self):
        """Решение 1853: даже если сервер ошибся, в файл фраз не попадет ссылка, домен, число или чужая таблица."""
        head, ok = cia.PHRASES_HEAD, "замер окон\nseo для магазина\nпресс-форма\n"
        for good in (head + ok, cia.PHRASES_EMPTY):
            self.assertTrue(cia.phrases_clean(good), good)
        for bad in ("shop.ru", "https://shop.ru", "замер 24", "окна\t50", "Иван", "a@b.ru", "@shop", "shop", "", "# x",
                    "а б в г д е ж", "окна ", "окна\r"):
            self.assertFalse(cia.phrases_clean(head + ok + bad + "\n"), bad)
        for bad in (ok, head, head + ok.rstrip("\n"), "", head + ok * 40):
            self.assertFalse(cia.phrases_clean(bad), bad)
        self.assertTrue(cia.phrases_clean(head + "а" * 100 + "\n"))
        self.assertFalse(cia.phrases_clean(head + "а" * 101 + "\n"))
        name = cia.PHRASES
        rc, out = self.apply_json(resp(("a-ru", {name: head + ok})))
        self.assertEqual((rc, (self.repo / "content/a-ru" / name).read_text(encoding="utf-8")), (0, head + ok))
        rc, out = self.apply_json(resp(("a-ru", {name: head + "shop.ru\n", "brief-public.md": "x\n"})))
        self.assertEqual(rc, 0)
        self.assertEqual((self.repo / "content/a-ru" / name).read_text(encoding="utf-8"), cia.PHRASES_EMPTY)
        self.assertTrue((self.repo / "content/a-ru/brief-public.md").exists())
        self.assertIn("отклонен последней проверкой, клиентов: 1", out)
        self.assertNotIn("shop.ru", out)

    def test_files_equal_server_constants(self):
        """Имена, отметка и пределы совпадают с серверным модулем (тот же тест в app/tests/test_content_input.py)."""
        src = (HERE.parent / "app" / "echo_api" / "content_input.py").read_text(encoding="utf-8")
        self.assertIn('FILES = ("brief-public.md", "site-pages.tsv", "plan.tsv", queries_export.NAME, IMPROVE, phrases_export.NAME)', src)
        self.assertIn('IMPROVE = "improve-tasks.json"', src)
        self.assertIn('MARK_PREFIX = "# plan_sha="', src)
        self.assertIn("MAX_LINES = %d" % cia.MAX_MANIFEST_LINES, src)
        self.assertIn('SLUG_RE = re.compile(r"[a-z0-9][a-z0-9-]{0,63}")', src)
        self.assertEqual(cia.FILES, ("brief-public.md", "site-pages.tsv", "plan.tsv", "queries-yandex.tsv",
                                     "improve-tasks.json", "topic-phrases.txt"))
        self.assertIn('NAME = "topic-phrases.txt"', (HERE.parent / "app/echo_api/phrases_export.py").read_text(encoding="utf-8"))


import test_check_articles as tca  # noqa: E402  фикстуры настоящих правил статей

ECH = HERE.parent
NO_PRICE_BRIEF = tca.BRIEF.replace(
    "- Рынок: от 7 500 руб за 30 статей, 35-60 тыс руб за 40 статей. Рост показов 46%, страниц 32.\n", "- Рынок: цены по запросу.\n")
PAGES = "# url\ttitle\th1\nhttps://beta.example/\tБета\tБета\n"


def upcoming_article():
    """Статья с ценой, которая еще не вышла.

    Правила запускаются отдельным процессом и берут дату по Москве с часов, поэтому дата выхода и дата проверки
    источника считаются от сегодня: с постоянной датой статья однажды станет вышедшей и цена перестанет блокировать."""
    today = (dt.datetime.now(dt.timezone.utc) + dt.timedelta(hours=3)).date()
    body = re.sub(r"проверено \d{2}\.\d{2}\.\d{4}", "проверено %s" % today.strftime("%d.%m.%Y"), tca.GOOD_BODY)
    return tca.article(tca.card(date=(today + dt.timedelta(days=30)).isoformat(), status="published"), body)


@unittest.skipUnless(shutil.which("git"), "нужен git")
class Publish(unittest.TestCase):
    """Проверка и пуш по клиентам настоящими правилами статей и границей клиента (приемка PR 829, С1 и С2)."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.remote = root / "remote.git"
        subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(self.remote)], check=True)
        self.seed = root / "seed"
        subprocess.run(["git", "clone", "-q", str(self.remote), str(self.seed)], check=True, capture_output=True)
        # acme: бриф с ценой и вышедшая статья с этой ценой (дата в будущем: правила ее перепроверяют)
        self.put(self.seed, "content/acme/brief-public.md", tca.BRIEF)
        self.put(self.seed, "content/acme/2026-12/01-seo-price.md", upcoming_article())
        git(self.seed, "add", "-A")
        git(self.seed, "commit", "-q", "-m", "base")
        git(self.seed, "push", "-q", "origin", "HEAD:main")
        self.chan = root / "chan"
        subprocess.run(["git", "clone", "-q", str(self.remote), str(self.chan)], check=True, capture_output=True)
        self.base = git(self.chan, "rev-parse", "HEAD").stdout.strip()

    @staticmethod
    def put(repo, rel, text):
        p = repo / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")

    def remote_has(self, rel):
        return git(self.remote, "cat-file", "-e", "main:" + rel, check=False).returncode == 0

    def remote_text(self, rel):
        return git(self.remote, "show", "main:" + rel).stdout

    def apply_two(self):
        data = resp(("acme", {"brief-public.md": NO_PRICE_BRIEF}),
                    ("beta", {"brief-public.md": tca.BRIEF.replace("acme", "beta"), "site-pages.tsv": PAGES}))
        res = cia.apply(self.chan, data)
        self.assertEqual(res["commits"], 2)

    def test_blocked_client_does_not_stop_the_others(self):
        """С1: у acme убрали цену из брифа, а статья с ценой лежит в репозитории: acme не уходит, beta уходит."""
        self.apply_two()
        res = cia.publish(self.chan, ECH, self.base)
        self.assertEqual((res["accepted"], res["rules_blocked"], res["pushed"]), (1, 1, 1))
        self.assertTrue(self.remote_has("content/beta/brief-public.md"))
        self.assertTrue(self.remote_has("content/beta/site-pages.tsv"))
        self.assertEqual(self.remote_text("content/acme/brief-public.md"), tca.BRIEF)  # прежний бриф на месте

    def test_withdrawn_queries_go_out_when_the_brief_is_blocked(self):
        cia.apply(self.chan, resp(("acme", {"brief-public.md": NO_PRICE_BRIEF, "queries-yandex.tsv": "# withdrawn=1\n"})))
        res = cia.publish(self.chan, ECH, self.base)
        self.assertEqual((res["rules_blocked"], res["pushed"]), (1, 1))
        self.assertEqual(self.remote_text("content/acme/queries-yandex.tsv"), "# withdrawn=1\n")
        self.assertEqual(self.remote_text("content/acme/brief-public.md"), tca.BRIEF)

    def test_main_exit_code_is_red_only_when_a_client_is_blocked(self):
        self.apply_two()
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc = cia.main(["publish", "--repo", str(self.chan), "--ech", str(ECH), "--base", self.base])
        self.assertEqual(rc, 1)
        self.assertIn("rules_blocked) 1", out.getvalue())
        self.assertNotIn("acme", out.getvalue())
        self.assertNotIn("beta", out.getvalue())

    def test_all_clean_pushes_everything_and_exit_zero(self):
        cia.apply(self.chan, resp(("beta", {"brief-public.md": tca.BRIEF.replace("acme", "beta"), "site-pages.tsv": PAGES})))
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc = cia.main(["publish", "--repo", str(self.chan), "--ech", str(ECH), "--base", self.base])
        self.assertEqual(rc, 0, out.getvalue())
        self.assertTrue(self.remote_has("content/beta/brief-public.md"))

    def test_main_moved_during_run_is_rechecked_on_new_tip(self):
        """С2: пока шла проверка, тред слил статью с ценой из старого брифа. Новый бриф отдельно чист, вместе с чужой
        статьей нарушает правила: после отказа пуша проверка идет заново и такой коммит в main не попадает."""
        subprocess.run(["git", "-C", str(self.seed), "rm", "-q", "-r", "content/acme/2026-12"], check=True)
        git(self.seed, "commit", "-q", "-m", "без статьи")
        git(self.seed, "push", "-q", "origin", "HEAD:main")
        git(self.chan, "pull", "-q", "--ff-only", "origin", "main")
        base = git(self.chan, "rev-parse", "HEAD").stdout.strip()
        cia.apply(self.chan, resp(("acme", {"brief-public.md": NO_PRICE_BRIEF})))
        calls = []

        def racing(ech, repo, before):
            ok = cia.run_rules(ech, repo, before)
            calls.append(ok)
            if len(calls) == 1:  # слияние PR треда между проверкой и пушем
                self.put(self.seed, "content/acme/2026-12/01-seo-price.md", upcoming_article())
                git(self.seed, "add", "-A")
                git(self.seed, "commit", "-q", "-m", "статья треда")
                git(self.seed, "push", "-q", "origin", "HEAD:main")
            return ok

        res = cia.publish(self.chan, ECH, base, rules=racing)
        self.assertEqual(calls, [True, False])  # вторая проверка на новой вершине нашла нарушение
        self.assertEqual((res["pushed"], res["rules_blocked"], res["attempts"]), (0, 1, 2))
        self.assertTrue(self.remote_has("content/acme/2026-12/01-seo-price.md"))
        self.assertNotIn("цены по запросу", self.remote_text("content/acme/brief-public.md"))

    def test_main_moved_but_still_clean_is_pushed_after_recheck(self):
        cia.apply(self.chan, resp(("beta", {"brief-public.md": tca.BRIEF.replace("acme", "beta"), "site-pages.tsv": PAGES})))
        seen = []

        def racing(ech, repo, before):
            seen.append(before)
            if len(seen) == 1:
                self.put(self.seed, "content/other/note.txt", "x\n")  # чужой коммит, не затрагивающий beta
                git(self.seed, "add", "-A")
                git(self.seed, "commit", "-q", "-m", "чужой")
                git(self.seed, "push", "-q", "origin", "HEAD:main")
            return True

        res = cia.publish(self.chan, ECH, self.base, rules=racing)
        self.assertEqual((res["pushed"], res["attempts"]), (1, 2))
        self.assertEqual(len(seen), 2)
        self.assertTrue(self.remote_has("content/beta/brief-public.md") and self.remote_has("content/other/note.txt"))

    def test_new_brief_during_push_defers_only_its_pending_plan(self):
        """Сервер отдал только план. Пока проверяли ответ, из второй копии обновили бриф."""
        cia.apply(self.chan, resp(("acme", {"plan.tsv": PLAN}),
                                  ("beta", {"brief-public.md": tca.BRIEF.replace("acme", "beta")})))
        new_brief = tca.BRIEF + "\nНовая редакция.\n"
        calls = []

        def racing(ech, repo, before):
            calls.append(cia.run_rules(ech, repo, before))
            if len(calls) == 1:
                self.put(self.seed, "content/acme/brief-public.md", new_brief)
                git(self.seed, "add", "-A")
                git(self.seed, "commit", "-q", "-m", "обновлен бриф")
                git(self.seed, "push", "-q", "origin", "HEAD:main")
            return calls[-1]

        res = cia.publish(self.chan, ECH, self.base, rules=racing)
        self.assertEqual((res["attempts"], res["conflict"], res["pushed"]), (2, 1, 1))
        self.assertEqual(calls, [True, True, True])
        self.assertEqual(self.remote_text("content/acme/brief-public.md"), new_brief)
        self.assertFalse(self.remote_has("content/acme/plan.tsv"))
        self.assertTrue(self.remote_has("content/beta/brief-public.md"))

    def test_independent_lines_in_plan_do_not_mix_with_new_marker(self):
        path = "content/acme/plan.tsv"
        plan = PLAN + "".join("t%d\tтема %d\n" % (i, i) for i in range(12))
        self.put(self.seed, path, plan)
        git(self.seed, "add", "-A")
        git(self.seed, "commit", "-q", "-m", "исходный план")
        git(self.seed, "push", "-q", "origin", "HEAD:main")
        git(self.chan, "pull", "-q", "--ff-only", "origin", "main")
        base = git(self.chan, "rev-parse", "HEAD").stdout.strip()
        cia.apply(self.chan, resp(("acme", {"plan.tsv": plan.replace(H64, "b" * 64)})))
        edited = plan.replace("тема 11", "ручная правка")
        self.put(self.seed, path, edited)
        git(self.seed, "add", "-A")
        git(self.seed, "commit", "-q", "-m", "правка в конце файла")
        git(self.seed, "push", "-q", "origin", "HEAD:main")
        res = cia.publish(self.chan, ECH, base, rules=lambda *a: True)
        self.assertEqual((res["conflict"], res["pushed"]), (1, 0))
        self.assertEqual(self.remote_text(path), edited)

    def test_new_site_pages_defer_pending_plan(self):
        cia.apply(self.chan, resp(("acme", {"plan.tsv": PLAN})))
        self.put(self.seed, "content/acme/site-pages.tsv", PAGES.replace("beta", "acme"))
        git(self.seed, "add", "-A")
        git(self.seed, "commit", "-q", "-m", "появились страницы")
        git(self.seed, "push", "-q", "origin", "HEAD:main")
        res = cia.publish(self.chan, ECH, self.base, rules=lambda *a: True)
        self.assertEqual((res["conflict"], res["pushed"]), (1, 0))
        self.assertFalse(self.remote_has("content/acme/plan.tsv"))

    def test_mixed_input_commit_refused_before_push(self):
        self.put(self.chan, "content/acme/plan.tsv", PLAN)
        self.put(self.chan, "content/beta/plan.tsv", PLAN)
        git(self.chan, "add", "-A")
        git(self.chan, "commit", "-q", "-m", "смешанный коммит")
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc = cia.main(["publish", "--repo", str(self.chan), "--ech", str(ECH), "--base", self.base])
        self.assertEqual(rc, 1)
        self.assertNotIn("acme", out.getvalue())
        self.assertNotIn("beta", out.getvalue())
        self.assertEqual(git(self.remote, "rev-parse", "main").stdout.strip(), self.base)

    def test_deletion_conflicts_and_new_export_can_proceed(self):
        cia.apply(self.chan, resp(("acme", {"plan.tsv": PLAN})))
        git(self.seed, "rm", "-q", "content/acme/brief-public.md")
        git(self.seed, "commit", "-q", "-m", "удален бриф")
        git(self.seed, "push", "-q", "origin", "HEAD:main")
        res = cia.publish(self.chan, ECH, self.base, rules=lambda *a: True)
        self.assertEqual((res["conflict"], res["pushed"]), (1, 0))
        self.assertFalse(self.remote_has("content/acme/plan.tsv"))
        base = git(self.chan, "rev-parse", "HEAD").stdout.strip()
        fresh = PLAN.replace(H64, "c" * 64)
        cia.apply(self.chan, resp(("acme", {"brief-public.md": tca.BRIEF, "plan.tsv": fresh})))
        res = cia.publish(self.chan, ECH, base, rules=lambda *a: True)
        self.assertEqual((res["conflict"], res["pushed"]), (0, 1))
        self.assertEqual(self.remote_text("content/acme/plan.tsv"), fresh)

    def test_removed_client_folder_is_not_recreated(self):
        """Удаление данных клиента (приемка PR 1094, З2): выгрузка, начатая до удаления, папку не возвращает."""
        cia.apply(self.chan, resp(("acme", {"brief-public.md": NO_PRICE_BRIEF, "plan.tsv": PLAN}),
                                  ("beta", {"brief-public.md": tca.BRIEF.replace("acme", "beta")})))
        git(self.seed, "rm", "-rq", "content/acme")
        git(self.seed, "commit", "-q", "-m", "удален клиент")
        git(self.seed, "push", "-q", "origin", "HEAD:main")
        res = cia.publish(self.chan, ECH, self.base, rules=lambda *a: True)
        self.assertEqual((res["conflict"], res["accepted"], res["pushed"]), (1, 1, 1))
        self.assertFalse(self.remote_has("content/acme"))
        self.assertTrue(self.remote_has("content/beta/brief-public.md"))

    def test_conflict_with_human_edit_skips_only_that_client(self):
        cia.apply(self.chan, resp(("acme", {"brief-public.md": NO_PRICE_BRIEF}),
                                  ("beta", {"brief-public.md": tca.BRIEF.replace("acme", "beta")})))
        self.put(self.seed, "content/acme/brief-public.md", tca.BRIEF.replace("Рынок: от 7 500 руб", "Рынок: правка человека"))
        git(self.seed, "add", "-A")
        git(self.seed, "commit", "-q", "-m", "человек")
        git(self.seed, "push", "-q", "origin", "HEAD:main")
        res = cia.publish(self.chan, ECH, self.base, rules=lambda *a: True)
        self.assertEqual((res["conflict"], res["accepted"], res["pushed"]), (1, 1, 1))
        self.assertIn("правка человека", self.remote_text("content/acme/brief-public.md"))
        self.assertTrue(self.remote_has("content/beta/brief-public.md"))

    def test_already_present_files_are_not_a_conflict_and_push_nothing(self):
        cia.apply(self.chan, resp(("beta", {"brief-public.md": "x\n"})))
        self.put(self.seed, "content/beta/brief-public.md", "x\n")  # тот же файл уже положил человек
        git(self.seed, "add", "-A")
        git(self.seed, "commit", "-q", "-m", "то же")
        git(self.seed, "push", "-q", "origin", "HEAD:main")
        res = cia.publish(self.chan, ECH, self.base, rules=lambda *a: self.fail("проверять нечего"))
        self.assertEqual((res["conflict"], res["accepted"], res["pushed"]), (0, 0, 0))

    def test_time_budget_defers_rest_of_clients(self):
        cia.apply(self.chan, resp(("acme", {"brief-public.md": NO_PRICE_BRIEF}),
                                  ("beta", {"brief-public.md": tca.BRIEF.replace("acme", "beta")})))
        ticks = iter([0, 0, cia.RULES_BUDGET + 1, cia.RULES_BUDGET + 1, cia.RULES_BUDGET + 1])
        res = cia.publish(self.chan, ECH, self.base, rules=lambda *a: True, clock=lambda: next(ticks))
        self.assertEqual((res["accepted"], res["skipped_time"], res["pushed"]), (1, 1, 1))
        self.assertTrue(self.remote_has("content/acme/brief-public.md"))
        self.assertFalse(self.remote_has("content/beta/brief-public.md"))

    def test_push_refused_three_times_is_an_error(self):
        cia.apply(self.chan, resp(("beta", {"brief-public.md": "x\n"})))
        hook = self.remote / "hooks" / "pre-receive"
        hook.write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
        hook.chmod(0o755)
        with self.assertRaises(cia.Refuse):
            cia.publish(self.chan, ECH, self.base, rules=lambda *a: True)

    def test_incomplete_rules_run_is_an_error_not_a_silent_drop(self):
        cia.apply(self.chan, resp(("beta", {"brief-public.md": "x\n"})))

        def broken(ech, repo, before):
            raise cia.Refuse("проверка статей не завершилась")

        with self.assertRaises(cia.Refuse):
            cia.publish(self.chan, ECH, self.base, rules=broken)
        self.assertFalse(self.remote_has("content/beta/brief-public.md"))


if __name__ == "__main__":
    unittest.main()
