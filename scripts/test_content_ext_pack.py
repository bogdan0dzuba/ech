"""Упаковка статей ech-content для сервера и workflow доставки (решение 83, Issue 348)."""
import contextlib
import io
import json
import os
import re
import subprocess
import sys
import tarfile
import tempfile
import time
import unittest
from pathlib import Path

import check_public_content as cpc
import content_ext_pack as pack

HERE = Path(__file__).resolve().parent
REPO = HERE.parent
WORKFLOW = REPO / ".github" / "workflows" / "content-deliver.yml"
ECHO_CTL = REPO / "ops" / "echo-ctl"
SERVER_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}/[0-9]{4}-[0-9]{2}(/channels)?/[A-Za-z0-9._-]{1,150}\.md$")  # check_content_tree
CT = "1765700000"
LISTS = ("manifest.sha256", "reuse.list")   # списки в корне архива, в каталоге коммита не остаются


def write(root: Path, rel: str, text: str = "---\ntitle: x\n---\nтекст\n") -> Path:
    p = root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")
    return p


def run(root: Path, out: Path):
    return subprocess.run([sys.executable, "-I", str(HERE / "content_ext_pack.py"), str(root), str(out), CT],
                          capture_output=True, text=True)


class Pack(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name) / "ext"
        self.out = Path(self.tmp.name) / "a.tgz"
        write(self.root, "content/kuhni/2026-12/01-kak-vybrat.md")
        write(self.root, "content/kuhni/2026-12/channels/01-kak-vybrat.tg.md")
        write(self.root, "content/okna/2027-01/02-ramy.md")

    def tearDown(self):
        self.tmp.cleanup()

    def names(self):
        with tarfile.open(self.out) as t:
            return [m.name for m in t.getmembers() if m.isfile() and m.name not in LISTS]

    def test_selects_articles_of_external_clients_only(self):
        write(self.root, "content/echo-ai/2026-12/01-x.md")          # публичный клиент: его несет релиз кода
        write(self.root, "content/kuhni/brief-public.md")            # бриф, цены, план на сервер этим путем не идут
        write(self.root, "content/kuhni/prices.md")
        write(self.root, "content/kuhni/plan.tsv")
        write(self.root, "content/kuhni/2026-12/a/b.md")             # лишняя вложенность
        write(self.root, "content/Kuhni/2026-12/01-x.md")            # заглавная
        write(self.root, "content/kuhni/2026-12/bad name.md")        # пробел
        write(self.root, "content/kuhni/2026-12/x.txt")
        write(self.root, "content/quality.toml")
        write(self.root, "content/.github/2026-12/x.md")
        write(self.root, "README.md")
        r = run(self.root, self.out)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(sorted(self.names()), ["content/kuhni/2026-12/01-kak-vybrat.md",
                                                "content/kuhni/2026-12/channels/01-kak-vybrat.tg.md",
                                                "content/okna/2027-01/02-ramy.md"])
        for n in self.names():  # тот же шаблон, что проверяет сервер
            self.assertRegex(n[len("content/"):], SERVER_RE)

    def test_topic_sets_of_external_clients_are_packed(self):
        write(self.root, "content/kuhni/topics/2026-12-17.json", "{}")
        write(self.root, "content/kuhni/topics/2026-12-18.json", "{}")
        write(self.root, "content/echo-ai/topics/2026-12-17.json", "{}")   # публичный клиент: наборы идут вручную
        write(self.root, "content/kuhni/topics/2026-12-17.md", "x")
        write(self.root, "content/kuhni/topics/2026-12.json", "{}")
        write(self.root, "content/kuhni/topics/2026-12-17.json.bak", "{}")
        write(self.root, "content/kuhni/topics/sub/2026-12-17.json", "{}")
        write(self.root, "content/kuhni/Topics/2026-12-17.json", "{}")
        r = run(self.root, self.out)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual([n for n in sorted(self.names()) if "/topics/" in n],
                         ["content/kuhni/topics/2026-12-17.json", "content/kuhni/topics/2026-12-18.json"])

    def test_only_topic_sets_still_make_an_archive(self):
        for f in list(self.root.glob("content/*/2*")):
            import shutil
            shutil.rmtree(f)
        write(self.root, "content/kuhni/topics/2026-12-17.json", "{}")
        r = run(self.root, self.out)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertTrue(r.stdout.startswith("файлов: 1, "), r.stdout)
        self.assertEqual(self.names(), ["content/kuhni/topics/2026-12-17.json"])

    def topic_set(self, slug="kuhni", *, demand=None, snapshot="top\tкухни на заказ\t900\n", head="# checked_at=2026-12-16\n# region=Россия\n",
                  listed="kuhni auto\n", reason=""):
        """Набор из двух тем, снимок и список клиентов с замером."""
        topics = [{"cluster": "Кухни", "query": q, "intent": "покупка", "asset": "таблица размеров кухонь", "reason": reason}
                  for q in ("кухня на заказ", "ремонт кухни")]
        if demand is not None:
            topics[1]["demand"] = demand
        body = {"source": "model", "generator": "тред", "brief_sha": "a" * 64, "topics": topics}
        self.topic_rel = f"content/{slug}/topics/2026-12-17.json"
        raw = json.dumps(body, ensure_ascii=False, indent=1)
        write(self.root, self.topic_rel, raw)
        write(self.root, f"content/{slug}/wordstat/2026-12-16.tsv", head + snapshot)
        write(self.root, "wordstat-clients.txt", listed)
        return raw

    def packed(self, *flags):
        r = subprocess.run([sys.executable, "-I", str(HERE / "content_ext_pack.py"), str(self.root), str(self.out), CT, *flags],
                           capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        with tarfile.open(self.out) as tar:
            return tar.extractfile(self.topic_rel).read().decode("utf-8"), r.stdout

    def test_demand_comes_from_the_snapshot(self):
        self.topic_set()
        text, out = self.packed("--demand")
        first, second = json.loads(text)["topics"]
        self.assertEqual((first["demand"]["count"], first["demand"]["checked_at"]), (900, "2026-12-16"))
        self.assertNotIn("demand", second)
        self.assertIn("тем с числом спроса 1 из 2", out)
        self.assertNotIn("кухн", out)
        self.assertNotIn("kuhni", out)

    def test_stopped_client_keeps_the_numbers_already_paid(self):
        self.topic_set(listed="* auto\n")
        write(self.root, "content/kuhni/brief-public.md", "Бриф\n")
        write(self.root, "content/kuhni/improve-tasks.json", '{"schema": 1, "tasks": [], "service_off": true}')
        self.assertIn("тем с числом спроса 1 из 2", self.packed("--demand")[1])

    def test_shared_line_gives_numbers_to_every_client_with_a_brief(self):
        for listed, brief, n in (("* auto\n", "Бриф\n", 1), ("* auto\n", "", 0), ("* auto\nkuhni off\n", "Бриф\n", 0)):
            with self.subTest(listed=listed, brief=brief):
                self.topic_set(listed=listed)
                write(self.root, "content/kuhni/brief-public.md", brief)
                self.assertIn(f"тем с числом спроса {n} из 2", self.packed("--demand")[1])

    def test_numbers_go_only_to_a_release_that_hides_them_from_the_client(self):
        """Признак, который ищет доставка, есть в коде сервера: переименование молча оставило бы наборы без чисел."""
        mark = "def hide_demand"
        self.assertIn(f"grep -q '{mark}' /opt/echo/current/api/echo_api/strategy.py", WORKFLOW.read_text(encoding="utf-8"))
        self.assertIn(mark + "(", (REPO / "app/echo_api/strategy.py").read_text(encoding="utf-8"))

    def test_number_written_by_the_author_never_leaves(self):
        """Число модели не доходит до сервера ни с замером, ни без него, ни до выката нового сервера."""
        for listed in ("kuhni auto\n", "", "не по формату !\n"):
            for flags in ((), ("--demand",)):
                with self.subTest(listed=listed, flags=flags):
                    self.topic_set(demand={"count": 777777}, listed=listed)
                    self.assertNotIn("777777", self.packed(*flags)[0])

    def test_without_flag_or_permission_the_set_is_untouched(self):
        for listed, flags in (("kuhni auto\n", ()), ("drugoy auto\n", ("--demand",)), ("", ("--demand",))):
            with self.subTest(listed=listed, flags=flags):
                raw = self.topic_set(listed=listed)
                self.assertEqual(self.packed(*flags)[0], raw)

    def test_bad_snapshot_does_not_reject_the_set(self):
        for head in ("", "# checked_at=2126-12-16\n", "# checked_at=16.12.2026\n"):
            with self.subTest(head=head):
                raw = self.topic_set(head=head)
                self.assertEqual(self.packed("--demand")[0], raw)

    def test_broken_sets_go_to_the_server_as_is(self):
        self.topic_set()
        for raw in ("не json", "[]", '{"topics": 5}', '{"topics": [5]}', '{"topics": [{"query": 5}]}'):
            with self.subTest(raw=raw):
                write(self.root, self.topic_rel, raw)
                self.assertEqual(self.packed("--demand")[0], raw)

    def test_large_set_does_not_stop_everyone(self):
        """Перезапись не раздувает файл выше предела доставки, а набор больше предела сервера уходит ему как есть."""
        api = Path(__file__).resolve().parents[1] / "app/echo_api"
        self.assertIn("\nMAX_BYTES = 256 * 1024\n", (api / "strategy.py").read_text(encoding="utf-8"))
        self.assertIn("\nMAX_FILE = st.MAX_BYTES * 2 ", (api / "publishing/topic_sets.py").read_text(encoding="utf-8"))
        self.assertEqual(pack.MAX_TOPICS_FILE, 512 * 1024)
        self.topic_set(demand={})
        body = json.loads((self.root / self.topic_rel).read_text(encoding="utf-8"))
        body["note"] = "я" * (pack.MAX_TOPICS_FILE // 2 - 2000)
        write(self.root, self.topic_rel, json.dumps(body, ensure_ascii=False, separators=(",", ":")))
        before = (self.root / self.topic_rel).stat().st_size
        self.assertLess(before, pack.MAX_TOPICS_FILE)
        self.assertLess(len(self.packed("--demand")[0].encode()), before + 1000)
        raw = json.dumps({**body, "note": "я" * (pack.MAX_TOPICS_FILE // 2)}, ensure_ascii=False)
        write(self.root, self.topic_rel, raw)
        self.assertEqual(self.packed("--demand")[0], raw)

    def test_size_limit_counts_what_is_sent(self):
        self.topic_set(demand={})
        text, out = self.packed("--demand")
        self.assertNotEqual(len(text.encode()), (self.root / self.topic_rel).stat().st_size)
        with tarfile.open(self.out) as tar:
            sent = sum(m.size for m in tar if m.isfile() and m.name not in LISTS)
        self.assertIn(", байт: %d," % sent, out.split("\n")[0])

    def test_hash_is_taken_from_what_is_sent(self):
        """Манифест и сверка с сервером (Issue 893) считаются по набору с числами: второй раз он не едет, без чисел едет снова."""
        import hashlib
        self.topic_set(demand={})
        self.assertIn('"demand"', self.packed("--demand")[0])
        with tarfile.open(self.out) as tar:
            sent = tar.extractfile(self.topic_rel).read()
            manifest = tar.extractfile("manifest.sha256").read().decode()
        line = f"{hashlib.sha256(sent).hexdigest()}  {self.topic_rel}\n"
        self.assertIn(line, manifest)
        have = Path(self.tmp.name) / "have.txt"
        have.write_text(line, encoding="utf-8")
        for flags, travels in (((str(have), "--demand"), False), ((str(have),), True)):
            r = subprocess.run([sys.executable, "-I", str(HERE / "content_ext_pack.py"), str(self.root), str(self.out), CT, *flags],
                               capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertEqual(self.topic_rel in self.names(), travels, flags)

    def test_lone_surrogate_does_not_stop_everyone(self):
        self.topic_set(demand={})
        path = self.root / self.topic_rel
        path.write_text(path.read_text(encoding="utf-8").replace('"тред"', '"\\ud800"'), encoding="utf-8")
        self.assertEqual(json.loads(self.packed("--demand")[0])["generator"], "")

    def test_topic_set_symlink_is_not_packed(self):
        write(self.root, "content/kuhni/outside.json", "{}")
        (self.root / "content/kuhni/topics").mkdir()
        (self.root / "content/kuhni/topics/2026-12-17.json").symlink_to(self.root / "content/kuhni/outside.json")
        r = run(self.root, self.out)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual([n for n in self.names() if "topics" in n], [])

    def test_media_of_external_clients_are_packed(self):
        """Картинки статьи (Issue 806, решение 888): <основа>.media/<имя> внешнего клиента идут тем же архивом."""
        for rel in ("content/kuhni/2026-12/01-kak-vybrat.media/hero.png", "content/kuhni/2026-12/01-kak-vybrat.media/a-1.webp",
                    "content/kuhni/2026-12/01-kak-vybrat.media/b.jpg", "content/kuhni/2026-12/01-kak-vybrat.media/c.jpeg"):
            write(self.root, rel, "PNG")
        # не идут: публичный клиент, имя не по NAME_RE, вложенность, другой формат, каталог не .media, канал
        write(self.root, "content/echo-ai/2026-12/01-x.media/hero.png", "PNG")
        write(self.root, "content/kuhni/2026-12/01-kak-vybrat.media/Hero.png", "PNG")
        write(self.root, "content/kuhni/2026-12/01-kak-vybrat.media/h.svg", "PNG")
        write(self.root, "content/kuhni/2026-12/01-kak-vybrat.media/h.gif", "PNG")
        write(self.root, "content/kuhni/2026-12/01-kak-vybrat.media/sub/h.png", "PNG")
        write(self.root, "content/kuhni/2026-12/01-kak-vybrat.media/-h.png", "PNG")
        write(self.root, "content/kuhni/2026-12/pics/h.png", "PNG")
        write(self.root, "content/kuhni/2026-12/channels/01-kak-vybrat.media/h.png", "PNG")
        write(self.root, "content/kuhni/01-kak-vybrat.media/h.png", "PNG")
        r = run(self.root, self.out)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(sorted(n for n in self.names() if ".media/" in n),
                         ["content/kuhni/2026-12/01-kak-vybrat.media/a-1.webp", "content/kuhni/2026-12/01-kak-vybrat.media/b.jpg",
                          "content/kuhni/2026-12/01-kak-vybrat.media/c.jpeg", "content/kuhni/2026-12/01-kak-vybrat.media/hero.png"])

    def test_media_symlink_is_not_packed_and_media_dir_symlink_is_not_followed(self):
        write(self.root, "content/kuhni/2026-12/01-kak-vybrat.media/hero.png", "PNG")
        os.symlink("/etc/passwd", self.root / "content/kuhni/2026-12/01-kak-vybrat.media/link.png")
        outside = Path(self.tmp.name) / "outside"
        write(outside, "evil.png", "PNG")
        os.symlink(outside, self.root / "content/kuhni/2026-12/02-b.media")
        r = run(self.root, self.out)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual([n for n in self.names() if ".media/" in n], ["content/kuhni/2026-12/01-kak-vybrat.media/hero.png"])

    def test_media_only_changes_size_limit_per_file(self):
        write(self.root, "content/kuhni/2026-12/01-kak-vybrat.media/big.png", "x" * (1024 * 1024 + 1))
        r = run(self.root, self.out)
        self.assertEqual(r.returncode, 1)
        self.assertNotIn("kuhni", r.stderr)

    def test_warning_when_archive_is_over_70_percent_of_limit_with_numbers_only(self):
        """Issue 893: запас предела виден заранее, а не красным запуском; в журнале только числа, без имен."""
        from contextlib import redirect_stdout
        old = pack.MAX_TOTAL
        total = sum(len(p.read_bytes()) for p in self.root.rglob("*.md"))

        def run_main(limit):
            pack.MAX_TOTAL = limit
            buf = io.StringIO()
            try:
                with redirect_stdout(buf):
                    rc = pack.main(["x", str(self.root), str(self.out), CT])
            finally:
                pack.MAX_TOTAL = old
            return rc, buf.getvalue()

        rc, out = run_main(int(total / 0.8))           # занято 80%: предупреждение, архив пишется
        lines = out.strip().splitlines()
        self.assertEqual(rc, 0)
        self.assertRegex(lines[0], r"^файлов: 3, байт: [0-9]+, пропущено .md не по шаблону: 0$")  # workflow сверяет префикс
        self.assertEqual(len(lines), 3)
        self.assertRegex(lines[1], r"^::warning::снимок доставки занял больше 70% предела: байт [0-9]+ из [0-9]+ \(Issue 893\)$")
        self.assertNotIn("kuhni", out)
        rc, out = run_main(int(total / 0.6))           # занято 60%: предупреждения нет
        self.assertEqual((rc, len(out.strip().splitlines())), (0, 2))
        rc, out = run_main(total)                      # ровно предел: еще не превышен, предупреждение есть
        self.assertEqual((rc, len(out.strip().splitlines())), (0, 3))

    def test_name_with_trailing_newline_is_skipped(self):
        # в Python `$` совпадает перед последним \n, сервер (bash =~) такое имя отвергает и останавливает весь каталог
        write(self.root, "content/kuhni/2026-12/02-bad.md\n")
        write(self.root, "content/kuhni/2026-12/Плохое.md")
        r = run(self.root, self.out)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(len(self.names()), 3)
        self.assertTrue(all("\n" not in n for n in self.names()))
        self.assertIn("пропущено .md не по шаблону: 2", r.stdout)

    def test_limits_count_directories_like_server(self):
        import contextlib
        old = pack.MAX_ENTRIES
        try:
            pack.MAX_ENTRIES = 3 + 4   # 3 файла и 5 каталогов (kuhni, kuhni/2026-12, kuhni/2026-12/channels, okna, okna/2027-01)
            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(pack.main(["p", str(self.root), str(self.out), CT]), 1)
            pack.MAX_ENTRIES = 3 + 5
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(pack.main(["p", str(self.root), str(self.out), CT]), 0)
        finally:
            pack.MAX_ENTRIES = old
        self.assertEqual(pack.entries(["content/a/2026-12/x.md", "content/a/2026-12/channels/y.md"]),
                         ["content/a", "content/a/2026-12", "content/a/2026-12/channels"])

    def test_symlinks_are_not_followed(self):
        secret = Path(self.tmp.name) / "secret.md"
        secret.write_text("СЕКРЕТ РАННЕРА", encoding="utf-8")
        (self.root / "content/kuhni/2026-12/03-link.md").symlink_to(secret)
        outside = Path(self.tmp.name) / "outside/2026-12"
        outside.mkdir(parents=True)
        write(outside.parent, "2026-12/04-y.md")
        (self.root / "content/linked").symlink_to(outside.parent)
        (self.root / "content/kuhni/2027-02").symlink_to(outside)
        r = run(self.root, self.out)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(len(self.names()), 3)
        with tarfile.open(self.out) as t:
            for m in t.getmembers():
                self.assertTrue(m.isfile() or m.isdir(), m.name)
                if m.isfile():
                    self.assertNotIn("СЕКРЕТ", t.extractfile(m).read().decode())

    def test_output_has_counts_only(self):
        r = run(self.root, self.out)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertRegex(r.stdout, r"^файлов: 3, байт: [0-9]+, пропущено \.md не по шаблону: 0\nв архиве файлов: 3, байт: [0-9]+; уже на сервере: 0\n$")
        self.assertEqual(r.stderr, "")

    def test_deterministic_and_normalized(self):
        self.assertEqual(run(self.root, self.out).returncode, 0)
        first = self.out.read_bytes()
        for p in self.root.rglob("*.md"):
            os.utime(p, (1, 1))
            p.chmod(0o600)
        self.assertEqual(run(self.root, self.out).returncode, 0)
        self.assertEqual(self.out.read_bytes(), first)
        with tarfile.open(fileobj=io.BytesIO(first)) as t:
            for m in t.getmembers():
                self.assertEqual((m.uid, m.gid, m.uname, m.gname, m.mtime), (0, 0, "", "", int(CT)))
                self.assertEqual(m.mode, 0o755 if m.isdir() else 0o644)
                self.assertTrue(m.name == "content" or m.name.startswith("content/") or m.name in LISTS)
                self.assertNotIn("..", m.name.split("/"))

    def test_limits_fail_without_names(self):
        write(self.root, "content/kuhni/2026-12/09-big.md", "x" * (pack.MAX_FILE + 1))
        r = run(self.root, self.out)
        self.assertEqual(r.returncode, 1)
        self.assertFalse(self.out.exists())
        self.assertNotIn("kuhni", r.stdout + r.stderr)
        self.assertNotIn("09-big", r.stdout + r.stderr)

    def test_no_files_gives_archive_with_empty_content(self):
        # пустой снимок тоже доставляется: импорт снимает статьи клиентов, у которых файлов не осталось (Issue #619)
        empty = Path(self.tmp.name) / "empty"
        write(empty, "content/echo-ai/2026-12/01-x.md")
        for root in (empty, Path(self.tmp.name) / "nothing"):
            self.out.unlink(missing_ok=True)
            r = run(root, self.out)
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertTrue(r.stdout.startswith("файлов: 0, "))
            with tarfile.open(fileobj=io.BytesIO(self.out.read_bytes())) as t:
                self.assertEqual([(m.name, m.isdir(), m.size) for m in t.getmembers()],
                                 [("content", True, 0), ("manifest.sha256", False, 0), ("reuse.list", False, 0)])

    def test_unexpected_error_hides_path(self):
        import contextlib
        err = io.StringIO()
        orig = pack.main
        pack.main = lambda argv: (_ for _ in ()).throw(OSError(2, "нет файла", "/x/content/kuhni/2026-12/01-tajna.md"))
        try:
            with contextlib.redirect_stderr(err), contextlib.redirect_stdout(io.StringIO()):
                rc = pack.safe_main(["p", "a", "b", CT])
        finally:
            pack.main = orig
        self.assertEqual(rc, 3)
        self.assertNotIn("kuhni", err.getvalue())
        self.assertNotIn("Traceback", err.getvalue())

    def test_bad_call(self):
        for args in ([], ["a", "b"], [str(self.root), str(self.out), "0"], [str(self.root), str(self.out), "12ab"]):
            r = subprocess.run([sys.executable, "-I", str(HERE / "content_ext_pack.py"), *args], capture_output=True, text=True)
            self.assertEqual(r.returncode, 2, args)


class OnlyNew(unittest.TestCase):
    """Issue 893: едут только новые и измененные файлы, на сервере собирается полный снимок. Шаги «упаковка» и «загрузка»
    выполняются прямо из workflow, ssh подменен: команда идет локально, /opt/echo/content-ext это временный каталог."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        t = Path(self.tmp.name)
        self.src, self.ext, self.bin = t / "content-repo", t / "content-ext", t / "bin"
        for d in (self.src, self.ext, self.bin):
            d.mkdir()
        self.git("init", "-q", "-b", "main")
        self.git("config", "uploadpack.allowAnySHA1InWant", "true")
        ssh = self.bin / "ssh"
        ssh.write_text('#!/usr/bin/env bash\nc=${!#}\n[ -n "${SSH_FAIL:-}" ] && [[ $c == *"$SSH_FAIL"* ]] && drop=1\n'
                       'EXT_ROOT="$FAKE_EXT" bash -c "${c//\\/opt\\/echo\\/content-ext/$FAKE_EXT}"; rc=$?\n'
                       '[ -z "${drop:-}" ] || exit 255; exit "$rc"\n')
        ssh.chmod(0o755)

    def git(self, *args):
        return subprocess.run(["git", "-C", str(self.src), "-c", "user.name=t", "-c", "user.email=t@example.invalid",
                               "-c", "commit.gpgsign=false", *args], capture_output=True, text=True, check=True).stdout.strip()

    def put(self, rel, data: bytes):
        p = self.src / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)

    def commit(self):
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "c")
        return self.git("rev-parse", "HEAD")

    def fake_df(self, free):
        p = self.bin / "df"
        p.write_text(f"#!/bin/sh\necho Avail\necho {free}\n")
        p.chmod(0o755)

    def deliver(self, tip, fail=""):
        """Возвращает (код, вывод обоих шагов, имена файлов в архиве)."""
        text = WORKFLOW.read_text(encoding="utf-8")
        temp = Path(tempfile.mkdtemp(dir=self.tmp.name))
        env = {**os.environ, "PATH": f"{self.bin}{os.pathsep}{os.environ['PATH']}", "FAKE_EXT": str(self.ext), "SSH_FAIL": fail,
               "TIP": tip, "CONTENT_REPO": "test/content-repo", "RUNNER_TEMP": str(temp), "SSH_OPTS": "-o BatchMode=yes",
               "GITHUB_STEP_SUMMARY": str(temp / "summary"), "GITHUB_OUTPUT": str(temp / "output"), "CHUNK_TRIES": "1",
               "GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": f"url.{self.src}.insteadOf",
               "GIT_CONFIG_VALUE_0": "git@github.com:test/content-repo.git"}
        log = ""
        for step in ("Взять коммит и собрать архив", "Загрузить на сервер"):
            body = text.split("      - name: " + step)[1].split("\n      - name:")[0].split("        run: |\n")[1]
            body = "\n".join(l[10:] for l in body.splitlines())
            r = subprocess.run(["bash", "-eo", "pipefail", "-c", body], cwd=REPO, env=env, capture_output=True, text=True)
            log += r.stdout + r.stderr
            if r.returncode:
                break
            out = dict(l.split("=", 1) for l in (temp / "output").read_text().splitlines())
            env.update(BASE=out["base"], BYTES=out["bytes"])
        arc, names = temp / "content-ext.tgz", []
        if arc.exists():
            with tarfile.open(arc) as t:
                names = [m.name for m in t.getmembers() if m.isfile() and m.name not in LISTS]
        return r.returncode, log, names

    def tree(self, sha):
        d = self.ext / sha
        return {p.relative_to(d).as_posix(): p.read_bytes() for p in d.rglob("*") if p.is_file()}

    A, B = "content/kuhni/2026-12/01-a", "content/okna/2026-12/01-a"

    def first(self):
        for stem in (self.A, self.B):
            self.put(stem + ".md", b"text\n")
            self.put(stem + ".media/hero.png", b"PNG-" + stem.encode())
        tip = self.commit()
        rc, log, names = self.deliver(tip)
        self.assertEqual(rc, 0, log)
        self.assertEqual(len(names), 4)
        return tip

    def test_second_delivery_carries_only_new_and_changed(self):
        one = self.first()
        self.put(self.A + ".media/hero.png", b"NEW")                  # изменена на месте
        self.put("content/kuhni/2026-12/02-b.md", b"new\n")
        self.git("rm", "-q", self.B + ".md", self.B + ".media/hero.png")   # удалена: в новый снимок не попадает
        self.put("content/okna/2026-12/03-c.md", b"text\n")
        two = self.commit()
        rc, log, names = self.deliver(two)
        self.assertEqual(rc, 0, log)
        self.assertEqual(sorted(names), [self.A + ".media/hero.png", "content/kuhni/2026-12/02-b.md", "content/okna/2026-12/03-c.md"])
        self.assertEqual(self.tree(two), {self.A + ".md": b"text\n", self.A + ".media/hero.png": b"NEW",
                                          "content/kuhni/2026-12/02-b.md": b"new\n", "content/okna/2026-12/03-c.md": b"text\n"})
        self.assertEqual(self.tree(one)[self.A + ".media/hero.png"], b"PNG-" + self.A.encode())   # готовый каталог не изменен
        self.assertEqual((self.ext / one / (self.A + ".md")).stat().st_ino, (self.ext / two / (self.A + ".md")).stat().st_ino)
        self.assertEqual(sorted(p.name for p in self.ext.iterdir()), sorted([one, two]))
        for word in ("kuhni", "okna", "hero", "01-a", "02-b"):       # журнал публичный
            self.assertNotIn(word, log)

    def test_same_picture_of_another_client_is_not_taken(self):
        self.first()
        self.put("content/dveri/2026-12/01-a.media/hero.png", b"PNG-" + self.A.encode())   # те же байты, что у kuhni
        rc, log, names = self.deliver(self.commit())
        self.assertEqual((rc, names), (0, ["content/dveri/2026-12/01-a.media/hero.png"]), log)

    def test_damaged_server_file_is_sent_again(self):
        one = self.first()
        (self.ext / one / (self.A + ".media/hero.png")).write_bytes(b"BROKEN")
        self.put("README.md", b"x")
        two = self.commit()
        rc, log, names = self.deliver(two)
        self.assertEqual((rc, names), (0, [self.A + ".media/hero.png"]), log)
        self.assertEqual(self.tree(two)[self.A + ".media/hero.png"], b"PNG-" + self.A.encode())

    def test_no_list_from_server_sends_everything(self):
        self.first()
        self.put("README.md", b"x")
        two = self.commit()
        rc, log, names = self.deliver(two, fail="-- have")
        self.assertEqual((rc, len(names)), (0, 4), log)
        self.assertEqual(len(self.tree(two)), 4)

    def test_disk_without_room_stops_before_upload(self):
        self.put(self.A + ".md", b"text\n")
        tip = self.commit()
        self.fake_df(2147483648 + 2 * 5 - 1)
        rc, log, _ = self.deliver(tip)
        self.assertEqual(rc, 1, log)
        self.assertIn("мало места на диске", log)
        self.assertEqual(list(self.ext.iterdir()), [])
        self.fake_df(2147483648 + 2 * 5)
        rc, log, _ = self.deliver(tip)
        self.assertEqual(rc, 0, log)

    def test_abandoned_uploads_are_removed_before_space_check(self):
        tip = "c" * 40
        keep, old, fresh, ready = tip + ".up-" + "1" * 12, "d" * 40 + ".up-" + "2" * 12, "e" * 40 + ".tmp", "f" * 40
        for n in (keep, old, fresh, ready):
            (self.ext / n).mkdir()
            if n != fresh:
                os.utime(self.ext / n, (1, 1))
        r = self.build("space", "1", keep)
        self.assertEqual(r.returncode, 0, r.stdout)
        self.assertEqual(sorted(p.name for p in self.ext.iterdir()), sorted([keep, fresh, ready]))

    @unittest.skipUnless(os.getuid() == 0, "смена владельца и группы только от root")
    def test_foreign_owner_or_group_file_is_sent_again(self):
        """Ссылку на чужой файл сделать нельзя (fs.protected_hardlinks), а чужая группа закрыла бы его от импорта."""
        one = self.first()
        os.chown(self.ext / one / (self.A + ".md"), 12345, -1)
        os.chown(self.ext / one / (self.B + ".md"), -1, 12345)
        self.put("README.md", b"x")
        two = self.commit()
        rc, log, names = self.deliver(two)
        self.assertEqual((rc, sorted(names)), (0, [self.A + ".md", self.B + ".md"]), log)
        for f in (self.A, self.B):
            st = (self.ext / two / (f + ".md")).stat()
            self.assertEqual((st.st_uid, st.st_gid), (0, self.ext.stat().st_gid))

    def start(self, *args, **env):
        with open(HERE / "content-repo" / "ext-remote.sh", encoding="utf-8") as fh:
            return subprocess.Popen(["bash", "-s", "--", *args], stdin=fh, env={**os.environ, "EXT_ROOT": str(self.ext), **env},
                                    stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)

    def build(self, *args, **env):
        p = self.start(*args, **env)
        out, err = p.communicate(timeout=60)
        return subprocess.CompletedProcess(args, p.returncode, out, err)

    def upload(self, tip, files):
        """Загруженный целиком архив коммита без прошлого каталога; возвращает (хэш архива, каталог загрузки)."""
        import hashlib
        import io as _io
        buf = _io.BytesIO()
        manifest = "".join(f"{hashlib.sha256(d).hexdigest()}  {n}\n" for n, d in files.items()).encode()
        with tarfile.open(fileobj=buf, mode="w:gz") as t:
            for n, data in {**files, "manifest.sha256": manifest, "reuse.list": b""}.items():
                i = tarfile.TarInfo(n)
                i.size = len(data)
                t.addfile(i, _io.BytesIO(data))
        full = hashlib.sha256(buf.getvalue()).hexdigest()
        up = self.ext / f"{tip}.up-{full[:12]}"
        up.mkdir()
        (up / "p.0000").write_bytes(buf.getvalue())
        return full, up

    FILES = {"content/kuhni/2026-12/01-a.md": b"one\n", "content/kuhni/2026-12/02-b.md": b"two\n"}

    def test_two_builds_of_one_commit_do_not_spoil_each_other(self):
        """Issue 1459: первая сборка осталась на сервере после обрыва SSH, вторая началась между ее сверкой и переносом.
        Без блокировки вторая удаляла .tmp первой, и готовым становился неполный каталог."""
        tip, mark = "c" * 40, Path(self.tmp.name)
        full, up = self.upload(tip, self.FILES)
        real = {c: subprocess.run(["bash", "-c", f"command -v {c}"], capture_output=True, text=True).stdout.strip()
                for c in ("sha256sum", "tar")}
        wait = 'for _ in $(seq %d); do [ -e "$MARK/%s" ] && break; sleep 0.05; done\n'
        for name, body in {
            # первая: сверка прошла, перенос ждет, пока вторая возьмется за каталог (или секунду: с блокировкой не возьмется)
            "sha256sum": f'{real["sha256sum"]} "$@"; rc=$?\nif [ "$1" = -c ] && [ "$WHO" = 1 ]; then : > "$MARK/checked"\n'
                         + wait % (20, "second") + 'fi\nexit $rc\n',
            # вторая: дошла до распаковки в пустой .tmp, ждет переноса первой
            "tar": f'if [ "$WHO" = 2 ]; then : > "$MARK/second"\n' + wait % (40, "moved") + f'fi\nexec {real["tar"]} "$@"\n',
        }.items():
            (self.bin / name).write_text("#!/bin/bash\n" + body)
            (self.bin / name).chmod(0o755)
        env = {"MARK": str(mark), "PATH": f"{self.bin}{os.pathsep}{os.environ['PATH']}"}
        one = self.start("build", tip, "none", full, WHO="1", **env)
        for _ in range(200):
            if (mark / "checked").exists():
                break
            time.sleep(0.05)
        two = self.start("build", tip, "none", full, WHO="2", **env)
        out1 = one.communicate(timeout=60)
        (mark / "moved").touch()
        out2 = two.communicate(timeout=60)
        self.assertEqual((one.returncode, two.returncode), (0, 0), (out1, out2))
        self.assertEqual(self.tree(tip), self.FILES)
        self.assertIn("каталог уже собран другим запуском", out2[0])
        self.assertEqual([p.name for p in self.ext.iterdir()], [tip])

    def test_build_after_interrupted_one(self):
        """Остаток .tmp прерванной сборки того же коммита не попадает в готовый каталог и не мешает."""
        tip = "c" * 40
        full, up = self.upload(tip, self.FILES)
        left = self.ext / (tip + ".tmp") / "content/kuhni/2026-12"
        left.mkdir(parents=True)
        (left / "99-old.md").write_bytes(b"old")
        r = self.build("build", tip, "none", full)
        self.assertEqual(r.returncode, 0, r.stdout)
        self.assertEqual(self.tree(tip), self.FILES)
        self.assertEqual([p.name for p in self.ext.iterdir()], [tip])

    def test_build_does_not_replace_ready_directory_or_wait_forever(self):
        import fcntl
        tip = "c" * 40
        full, up = self.upload(tip, self.FILES)
        ready = self.ext / tip / "content"   # готовый каталог из другого архива (reimport): молча не подходит и не меняется
        ready.mkdir(parents=True)
        (ready / "x.md").write_bytes(b"other")
        r = self.build("build", tip, "none", full)
        self.assertEqual((r.returncode, self.tree(tip), up.exists()), (1, {"content/x.md": b"other"}, True), r.stdout)
        other = "d" * 40
        full, up = self.upload(other, self.FILES)
        fd = os.open(self.ext, os.O_RDONLY)
        self.addCleanup(os.close, fd)
        fcntl.flock(fd, fcntl.LOCK_EX)
        r = self.build("build", other, "none", full, EXT_LOCK_WAIT="0")
        self.assertEqual((r.returncode, (self.ext / other).exists(), up.exists()), (1, False, True), r.stdout)
        self.assertIn("другая сборка еще идет", r.stdout)

    def test_build_refuses_what_does_not_match_the_list(self):
        import hashlib
        import io as _io
        base, tip = "b" * 40, "c" * 40
        good = hashlib.sha256(b"x").hexdigest()
        f, g = "content/kuhni/2026-12/01-a.md", "content/kuhni/2026-12/02-b.md"

        def attempt(manifest, reuse, files, base_bytes=b"x"):
            import shutil
            shutil.rmtree(self.ext)
            (self.ext / base / f).parent.mkdir(parents=True)
            (self.ext / base / f).write_bytes(base_bytes)
            buf = _io.BytesIO()
            with tarfile.open(fileobj=buf, mode="w:gz") as t:
                for d in ("content", "content/kuhni", "content/kuhni/2026-12"):
                    i = tarfile.TarInfo(d)
                    i.type, i.mode = tarfile.DIRTYPE, 0o755
                    t.addfile(i)
                for n, data in {**files, "manifest.sha256": manifest, "reuse.list": reuse}.items():
                    i = tarfile.TarInfo(n)
                    i.size = len(data)
                    t.addfile(i, _io.BytesIO(data))
            full = hashlib.sha256(buf.getvalue()).hexdigest()
            up = self.ext / f"{tip}.up-{full[:12]}"
            up.mkdir()
            (up / "p.0000").write_bytes(buf.getvalue())
            r = self.build("build", tip, base, full)
            self.assertNotIn("kuhni", r.stdout + r.stderr)
            self.assertEqual(r.returncode == 0, (self.ext / tip).exists())
            return r.returncode
        line, reuse = f"{good}  {f}\n".encode(), f"{f}\n".encode()
        self.assertEqual(attempt(line, reuse, {}), 0)
        self.assertEqual(attempt(line, reuse, {}, base_bytes=b"y"), 1)          # файл изменился после списка
        self.assertEqual(attempt(line, f"{g}\n".encode(), {}), 1)              # файла в прошлом каталоге нет
        self.assertEqual(attempt(line, reuse, {g: b"x"}), 1)                    # лишний файл, которого нет в списке
        self.assertEqual(attempt(line + f"{good}  {g}\n".encode(), reuse, {}), 1)   # файла не хватает
        self.assertEqual(attempt(b"", b"", {}), 0)                              # пустой снимок (Issue 619)

    def test_bad_arguments(self):
        for args in ([], ["rm"], ["space", "-1"], ["space", "1"], ["space", "1", "../x"], ["build", "c" * 40, "../x", "d" * 64],
                     ["build", "x", "none", "d" * 64], ["build", "c" * 40, "none", "d"]):
            self.assertEqual(self.build(*args).returncode, 1, args)


class Boundary(unittest.TestCase):
    def test_public_clients_same_in_echo_ctl(self):
        m = re.search(r'^PUBLIC_CLIENTS="([a-z0-9 -]*)"', ECHO_CTL.read_text(encoding="utf-8"), re.M)
        self.assertIsNotNone(m)
        self.assertEqual(set(m.group(1).split()), set(cpc.PUBLIC_CLIENTS))
        self.assertIs(pack.PUBLIC_CLIENTS, cpc.PUBLIC_CLIENTS)

    def test_limits_same_as_server_ext(self):
        ctl = ECHO_CTL.read_text(encoding="utf-8")
        m = re.search(r"^EXT_MAX_ENTRIES=([0-9]+) EXT_MAX_BYTES=([0-9]+)$", ctl, re.M)
        self.assertIsNotNone(m)
        self.assertEqual((int(m.group(1)), int(m.group(2))), (pack.MAX_ENTRIES, pack.MAX_TOTAL))
        self.assertNotIn('printf "%d", s', ctl)   # %d у части версий awk обрезает сумму на 2^31-1: предел 2 ГБ не сработал бы
        self.assertIn("-size +1024k", ctl)
        self.assertEqual(pack.MAX_FILE, 1024 * 1024)

    def test_same_file_pattern_as_server(self):
        ctl = ECHO_CTL.read_text(encoding="utf-8")
        m = re.search(r'f\) if \[\[ "\$rel" =~ \^(.+?)\$ \]\]; then :', ctl)
        self.assertIsNotNone(m)
        self.assertEqual("^content/" + m.group(1).replace("[a-z0-9][a-z0-9-]{0,63}", "([a-z0-9][a-z0-9-]{0,63})", 1) + "$",
                         pack.FILE_RE.pattern)

    def test_same_topics_pattern_as_server(self):
        """Наборы тем (З5): шаблон файла и каталога у сервера только при CT_TOPICS=1 и тот же, что у упаковки."""
        ctl = ECHO_CTL.read_text(encoding="utf-8")
        m = re.search(r'elif \[\[ \$\{CT_TOPICS:-\} == 1 && "\$rel" =~ \^(\[a-z0-9\]\[a-z0-9-\]\{0,63\}/topics/.+?)\$ \]\]; then :', ctl)
        self.assertIsNotNone(m)
        self.assertEqual("^content/" + m.group(1).replace("[a-z0-9][a-z0-9-]{0,63}", "([a-z0-9][a-z0-9-]{0,63})", 1) + "$",
                         pack.TOPICS_RE.pattern)
        self.assertIn('elif [[ ${CT_TOPICS:-} == 1 && "$rel" =~ ^[a-z0-9][a-z0-9-]{0,63}/topics$ ]]; then :', ctl)
        # релиз кода (content-import) наборов тем не принимает: флаг только в снимке ech-content
        code = [l for l in ctl.splitlines() if not l.lstrip().startswith("#")]
        self.assertEqual(sum("CT_TOPICS=1" in l and "=~" not in l for l in code), 1)
        self.assertIn("CT_MAX_BYTES=$EXT_MAX_BYTES CT_TOPICS=1", ctl)

    def test_same_improve_pattern_as_server(self):
        """Новые заголовки (docs/PAGE-IMPROVE.md): тот же шаблон у сервера, упаковки и проверки перед слиянием."""
        ctl = ECHO_CTL.read_text(encoding="utf-8")
        m = re.search(r'elif \[\[ \$\{CT_TOPICS:-\} == 1 && "\$rel" =~ \^(\[a-z0-9\]\[a-z0-9-\]\{0,63\}/improve/.+?)\$ \]\]; then :', ctl)
        self.assertIsNotNone(m)
        self.assertEqual("^content/" + m.group(1).replace("[a-z0-9][a-z0-9-]{0,63}", "([a-z0-9][a-z0-9-]{0,63})", 1) + "$",
                         pack.IMPROVE_RE.pattern)
        self.assertIn('elif [[ ${CT_TOPICS:-} == 1 && "$rel" =~ ^[a-z0-9][a-z0-9-]{0,63}/improve$ ]]; then :', ctl)

    def test_improve_goes_only_to_a_server_that_knows_it(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for rel in ("content/kuhni/improve/2026-12-24.json", "content/kuhni/improve/2026-12-24-2.json",
                        "content/kuhni/improve/2026-12-24-0.json", "content/kuhni/improve/notes.json",
                        "content/kuhni/improve/x/2026-12-24.json", "content/kuhni/improve-tasks.json"):
                (root / rel).parent.mkdir(parents=True, exist_ok=True)
                (root / rel).write_text("{}", encoding="utf-8")
            self.assertEqual(pack.select(root), ([], 0))
            self.assertEqual(pack.select(root, improve=True)[0], ["content/kuhni/improve/2026-12-24-2.json",
                                                                  "content/kuhni/improve/2026-12-24.json"])
            for flags, n in (([], 0), (["--demand"], 0), (["--improve"], 2), (["--demand", "--improve"], 2)):
                out = io.StringIO()
                with contextlib.redirect_stdout(out):
                    self.assertEqual(pack.main(["x", tmp, str(root / "a.tgz"), "1798000000", *flags]), 0)
                self.assertIn("файлов: %d," % n, out.getvalue())


class ServerMedia(unittest.TestCase):
    """Картинки (решение 888): шаблон файла и каталога у сервера только при CT_MEDIA=1 и тот же, что у упаковки."""
    def test_same_media_pattern_as_server(self):
        ctl = ECHO_CTL.read_text(encoding="utf-8")
        m = re.search(r'elif \[\[ \$\{CT_MEDIA:-\} == 1 && "\$rel" =~ \^(\[a-z0-9\]\[a-z0-9-\]\{0,63\}/\[0-9\]\{4\}-\[0-9\]\{2\}/.+?\.\(webp\|jpg\|jpeg\|png\))\$ \]\]; then :', ctl)
        self.assertIsNotNone(m)
        server = "^content/" + m.group(1).replace("[a-z0-9][a-z0-9-]{0,63}", "([a-z0-9][a-z0-9-]{0,63})", 1) + "$"
        self.assertEqual(server.replace("(webp|jpg|jpeg|png)", "(?:webp|jpg|jpeg|png)"), pack.MEDIA_RE.pattern)
        d = re.search(r'elif \[\[ \$\{CT_MEDIA:-\} == 1 && "\$rel" =~ \^(\[a-z0-9\]\[a-z0-9-\]\{0,63\}/\[0-9\]\{4\}-\[0-9\]\{2\}/\[A-Za-z0-9._-\]\{1,150\}\\\.media)\$ \]\]; then :', ctl)
        self.assertIsNotNone(d)

    def test_media_only_in_ext_snapshot(self):
        ctl = ECHO_CTL.read_text(encoding="utf-8")
        code = [l for l in ctl.splitlines() if not l.lstrip().startswith("#")]
        self.assertEqual(sum("CT_MEDIA=1" in l and "=~" not in l for l in code), 1)
        self.assertIn("CT_TOPICS=1 CT_MEDIA=1", ctl)
        self.assertRegex(ctl, r"(?m)^CT_MEDIA=0 ")

    def test_name_pattern_same_as_media_module(self):
        sys.path.insert(0, str(REPO / "app"))
        from echo_api.publishing import media
        pat = pack.MEDIA_RE.pattern
        self.assertIn(media.NAME_RE.pattern, pat)


class Workflow(unittest.TestCase):
    def setUp(self):
        self.text = WORKFLOW.read_text(encoding="utf-8")
        self.code = "\n".join(l for l in self.text.splitlines() if not l.lstrip().startswith("#"))

    def test_main_only_production_serial(self):
        self.assertIn("if: ${{ github.ref == 'refs/heads/main' }}", self.code)
        self.assertIn("environment: production", self.code)
        self.assertRegex(self.code, r"concurrency:\n  group: content-deliver\n  cancel-in-progress: false")
        self.assertIn("permissions:\n  contents: read", self.code)
        self.assertNotIn("pull_request", self.code)

    def test_no_artifacts_no_persisted_credentials(self):
        self.assertNotIn("upload-artifact", self.code)
        self.assertNotIn("cache", self.code)
        self.assertEqual(self.code.count("uses: actions/checkout@"), 1)  # ech-content берется git с ключом, не через checkout
        self.assertIn("persist-credentials: false", self.code)

    def test_secrets_only_in_env_and_known_hosts_pinned(self):
        for line in self.code.splitlines():
            if "secrets." in line:
                self.assertRegex(line.strip(), r"^[A-Z_]+: \$\{\{ secrets\.[A-Z_]+ \}\}$")
        self.assertIn("StrictHostKeyChecking=yes", self.code)
        self.assertNotIn("ssh-keyscan", self.code)
        self.assertNotIn("StrictHostKeyChecking=no", self.code)
        hosts = (HERE / "content-repo" / "github-known-hosts").read_text(encoding="utf-8").split()
        self.assertEqual(hosts[:2], ["github.com", "ssh-ed25519"])

    def test_no_expression_in_run(self):
        # значения из выражений идут в run только через env (выражение в тексте run подставляется до запуска оболочки)
        in_run = False
        for line in self.code.splitlines():
            s = line.strip()
            if s.startswith("run: |"):
                in_run = True
                continue
            if in_run and re.match(r"^\s{0,8}- (name|uses|id|if|env):", line):
                in_run = False
            if in_run:
                self.assertNotIn("${{", line, line)

    def test_git_quiet_and_origin_checked(self):
        self.assertIn("fetch -q --depth=1 --no-tags", self.code)
        self.assertIn('rev-parse FETCH_HEAD)" != "$TIP"', self.code)
        self.assertGreaterEqual(self.code.count("git ls-remote"), 2)  # вершина в начале и прямо перед импортом
        self.assertIn('if [ "$now" != "$TIP" ]', self.code)
        self.assertNotIn("git log -1 --format=%s", self.code)
        self.assertNotIn("set -x", self.code)

    def test_server_calls(self):
        self.assertIn("echo-ctl content-ext-prepare", self.code)
        self.assertIn("echo-ctl content-import-ext $TIP $CT", self.code)
        self.assertIn("ops/upload-chunks.sh", self.code)
        self.assertIn("/opt/echo/content-ext/$TIP", self.code)
        self.assertIn("python3 -I scripts/content_ext_pack.py", self.code)
        # stderr упаковки (трассировка с путем) в публичный журнал не идет
        self.assertRegex(self.code, r'content_ext_pack\.py "\$RUNNER_TEMP/ext" "\$RUNNER_TEMP/content-ext\.tgz" "\$ct" "\$have" "\$\{demand\[@\]\}" "\$\{improve\[@\]\}" 2>/dev/null\)')

    def test_reimport_packs_again(self):
        """reimport собирает каталог вершины заново: без файлов из нее самой, прежний каталог убирается перед сборкой."""
        have = self.code.index('if [ "$REIMPORT" = true ]; then : > "$have"')
        self.assertRegex(self.code[have:], r'^[^\n]+\n +elif ssh \$SSH_OPTS echo "bash -s -- have"')
        self.assertIn('if [ "$REIMPORT" != true ] && ssh $SSH_OPTS echo "test -d $d"; then', self.code)
        i = self.code.index('if [ "$REIMPORT" = true ]; then ssh $SSH_OPTS echo "rm -rf -- $d 2>/dev/null"')
        self.assertLess(self.code.index("ops/upload-chunks.sh"), i)
        self.assertLess(i, self.code.index('"bash -s -- build $TIP $BASE $full"'))

    def test_demand_is_asked_from_the_current_release(self):
        """Признак, по которому доставка узнает новый сервер, есть в коде сервера."""
        import re as _re
        sign = _re.search(r"grep -q '([^']+)' /opt/echo/current/api/echo_api/strategy\.py", self.code).group(1)
        self.assertIn(sign, (REPO / "app/echo_api/strategy.py").read_text(encoding="utf-8"))

    def test_old_dirs_removed_also_without_files(self):
        self.assertIn("if: ${{ !cancelled() && steps.upload.outcome == 'success' }}", self.code)
        # files == '0' без outcome пропущенного или упавшего pack истинно (пустое == '0'): очистка шла без ssh-алиаса и стирала каталог вершины
        self.assertNotIn("(steps.pack.outputs.files == '0' ||", self.code)
        self.assertNotIn("success() &&", self.code)  # при коде 3 запуск красный, а очистка нужна (иначе каталоги копятся)

    def test_empty_snapshot_is_uploaded_and_imported(self):
        # Issue #619: без внешних статей импорт все равно идет, иначе статьи клиента, у которого удалили все файлы, выходят
        self.assertNotIn("steps.pack.outputs.files == '1'", self.code)
        self.assertIn("id: upload\n        if: ${{ steps.pack.outcome == 'success' }}", self.code)
        self.assertIn("id: import\n        if: ${{ steps.upload.outcome == 'success' }}", self.code)
        # file_removed в итоге: предупреждение даже при коде 0 (коммит «удалить все» снимает согласование всех клиентов)
        self.assertIn('if [[ "$summary" =~ file_removed\\ ([0-9]+) ]] && (( BASH_REMATCH[1] > 0 )); then', self.code)
        self.assertIn('echo "::warning::Импорт снял или отказал статьям', self.code)

    def test_purge_input(self):
        self.assertIn("PURGE: ${{ inputs.purge || false }}", self.code)
        self.assertIn('if [ "$PURGE" = true ]; then', self.code)
        # purge не зависит от ключа ech-content (его могли отозвать при заявке на удаление)
        self.assertIn('if [ "$PURGE" = true ]; then echo "configured=0" >> "$GITHUB_OUTPUT"; exit 0; fi', self.code)
        self.assertIn("if: ${{ steps.tip.outputs.configured == '1' || inputs.purge }}", self.code)
        self.assertIn("-exec rm -rf -- {} + 2>/dev/null ||", self.code)
        self.assertIn("exec 2>/dev/null", self.code)
        self.assertIn('ssh $SSH_OPTS echo "sudo -n /opt/echo/bin/echo-ctl content-ext-prepare" >/dev/null 2>&1', self.code)
        self.assertIn("[0-9a-f]{40}(\\.tmp|\\.up-[0-9a-f]{12})?", self.code)
        self.assertNotIn("tail -n +4", self.code)


def _actions_eq(a, b):
    """Нестрогое равенство выражений GitHub Actions: разные типы приводятся к числу, null -> 0, нечисловая строка -> NaN."""
    if a is None or b is None or not (isinstance(a, str) and isinstance(b, str)):
        def num(v):
            if v is None:
                return 0.0
            try:
                return float(v)
            except ValueError:
                return float("nan")
        return num(a) == num(b)
    return a.lower() == b.lower()


def _eval_expr(expr, steps, cancelled=False):
    """Минимальный вычислитель выражений if и env: steps.X.outcome|outputs.Y, == 'c', &&, ||, !cancelled(). Отсутствующее значение None."""
    def get(m):
        step, kind, name = m.group(1), m.group(2), m.group(3)
        st = steps.get(step, {})
        return repr(st.get("outcome") if kind == "outcome" else st.get("outputs", {}).get(name))
    py = re.sub(r"steps\.(\w+)\.(outcome|outputs)(?:\.(\w+))?", get, expr.strip())
    py = re.sub(r"(None|'[^']*') == ('[^']*')", r"_eq(\1, \2)", py)
    py = py.replace("!cancelled()", repr(not cancelled)).replace("&&", " and ").replace("||", " or ")
    return eval(py, {"_eq": _actions_eq})  # noqa: S307 (выражения берутся из workflow репозитория)


class CleanupStep(unittest.TestCase):
    """Регрессия Issue 546: очистка каталогов не идет без успешного pack или upload (пустое == '0' в Actions истинно)."""

    def setUp(self):
        text = WORKFLOW.read_text(encoding="utf-8")
        i = text.index("- name: Оставить только каталог вершины")
        self.step = text[i:]
        self.cond = re.search(r"^\s+if: \$\{\{ (.+) \}\}$", self.step, re.M).group(1)
        self.keep = re.search(r"^\s+KEEP: \$\{\{ (.+) \}\}$", self.step, re.M).group(1)
        self.script = re.search(r"<<'REMOTE'\n(.*?)\n\s*REMOTE\n", self.step, re.S).group(1)

    TIP = "a" * 40

    def decide(self, steps):
        run = _eval_expr(self.cond, steps)
        return bool(run), (_eval_expr(self.keep, steps) if run else None)

    def test_evaluator_models_empty_equals_zero(self):
        # без этого допущения тест ничего не доказывает: старое условие должно давать «истина» на пропущенном pack
        old = "!cancelled() && (steps.pack.outputs.files == '0' || steps.upload.outcome == 'success')"
        skipped = {"pack": {"outcome": "skipped"}, "upload": {"outcome": "skipped"}}
        self.assertTrue(_eval_expr(old, skipped))
        self.assertFalse(_eval_expr(self.cond, skipped))

    def test_scenarios(self):
        tip = {"outputs": {"sha": self.TIP, "configured": "1"}}
        cases = [
            # (сценарий, шаги, очистка идет, KEEP)
            ("ключ не задан: pack и upload пропущены", {"tip": {"outputs": {"configured": "0"}}, "pack": {"outcome": "skipped"}, "upload": {"outcome": "skipped"}}, False, None),
            ("без изменений: коммит уже импортирован", {"tip": tip, "pack": {"outcome": "skipped"}, "upload": {"outcome": "skipped"}}, False, None),
            ("pack упал, output пуст", {"tip": tip, "pack": {"outcome": "failure"}, "upload": {"outcome": "skipped"}}, False, None),
            ("pack упал, output files пустая строка", {"tip": tip, "pack": {"outcome": "failure", "outputs": {"files": ""}}, "upload": {"outcome": "skipped"}}, False, None),
            ("в коммите нет внешних статей: пустой снимок загружен", {"tip": tip, "pack": {"outcome": "success", "outputs": {"files": "0"}}, "upload": {"outcome": "success"}}, True, self.TIP),
            ("статьи загружены", {"tip": tip, "pack": {"outcome": "success", "outputs": {"files": "1"}}, "upload": {"outcome": "success"}}, True, self.TIP),
            ("загрузка упала", {"tip": tip, "pack": {"outcome": "success", "outputs": {"files": "1"}}, "upload": {"outcome": "failure"}}, False, None),
        ]
        for name, steps, run, keep in cases:
            with self.subTest(name):
                self.assertEqual(self.decide(steps), (run, keep))
        # отмена запуска очистку не запускает
        steps = cases[5][1]
        self.assertFalse(_eval_expr(self.cond, steps, cancelled=True))

    def run_remote(self, keep, make):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d) / "content-ext"
            root.mkdir()
            make(root)
            script = self.script.replace("cd /opt/echo/content-ext", f"cd {root}")
            r = subprocess.run(["bash", "-s", keep], input=script, text=True, capture_output=True, check=False)
            return r, sorted(p.name for p in root.iterdir())

    def test_remote_keeps_tip_directory(self):
        old, other = "b" * 40, "c" * 40

        def make(root):
            for n in (self.TIP, old, other):
                (root / n).mkdir()
                (root / n / "x").write_text("t")
            (root / ("d" * 40 + ".tmp")).mkdir()  # свежий недокачанный каталог не трогаем
            stale = root / ("e" * 40 + ".tmp")
            stale.mkdir()
            os.utime(stale, (1, 1))
        r, left = self.run_remote(self.TIP, make)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(left, sorted([self.TIP, "d" * 40 + ".tmp"]))
        self.assertIn("каталогов коммитов на сервере: 1", r.stdout)

    def test_remote_none_removes_all_commit_directories(self):
        def make(root):
            for n in (self.TIP, "b" * 40):
                (root / n).mkdir()
        r, left = self.run_remote("none", make)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(left, [])


class RulesStep(unittest.TestCase):
    """Шаг «Правила статей и граница клиента» (Issue #618) выполняется как есть, на настоящем git: закрытый репозиторий
    подменяет локальный каталог через url.insteadOf, зависимости и правила берутся из этого checkout."""

    BRIEF = "# Облачный бриф acme\nchannels: site\ndomain: acme.example\n"
    GOOD = ("---\ntitle: x\ndate: 2026-12-30\nstatus: draft\n---\nтекст\n")  # нет полей карточки: блокирующие нарушения

    @staticmethod
    def script():
        text = WORKFLOW.read_text(encoding="utf-8")
        block = text.split("      - name: Правила статей и граница клиента")[1].split("\n      - name:")[0]
        body = block.split("        run: |\n")[1]
        return "\n".join(l[10:] if l.startswith(" " * 10) else l for l in body.splitlines()) + "\n"

    def git(self, *args):
        return subprocess.run(["git", "-C", str(self.src), "-c", "user.name=t", "-c", "user.email=t@example.invalid",
                               "-c", "commit.gpgsign=false", *args], capture_output=True, text=True, check=True).stdout.strip()

    def commit(self, msg="c"):
        self.git("add", "-A")
        self.git("commit", "-q", "-m", msg)
        return self.git("rev-parse", "HEAD")

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.src = Path(self.tmp.name) / "content-repo"
        self.src.mkdir()
        self.git("init", "-q", "-b", "main")
        self.git("config", "uploadpack.allowAnySHA1InWant", "true")
        write(self.src, "content/acme/brief-public.md", self.BRIEF)
        write(self.src, "content/acme/2026-12/01-old.md", self.GOOD)   # давний дефект: был до прошлого импорта
        self.last = self.commit("base")

    def run_step(self, tip, last, reimport="false"):
        temp = Path(self.tmp.name) / "runner"
        temp.mkdir(exist_ok=True)
        summary = Path(self.tmp.name) / "summary.md"
        env = {**os.environ, "TIP": tip, "LAST": last, "REIMPORT": reimport, "CONTENT_REPO": "test/content-repo",
               "RUNNER_TEMP": str(temp), "GITHUB_STEP_SUMMARY": str(summary),
               "PATH": str(Path(sys.executable).parent) + os.pathsep + os.environ["PATH"],  # python3 тот же, что у тестов (snowballstemmer)
               "GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": f"url.{self.src}.insteadOf",
               "GIT_CONFIG_VALUE_0": "git@github.com:test/content-repo.git"}
        r = subprocess.run(["bash", "-c", self.script()], cwd=REPO, env=env, capture_output=True, text=True)
        return r, (summary.read_text(encoding="utf-8") if summary.exists() else "")

    def test_old_defect_before_last_is_not_rechecked_new_clean_commit_passes(self):
        write(self.src, "README.md", "x\n")
        tip = self.commit()
        r, summary = self.run_step(tip, self.last)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("от прошлого импортированного коммита", r.stdout)
        self.assertIn("блокирующих 0", r.stdout)
        self.assertIn("нарушений 0", summary)

    def test_new_article_without_card_blocks_delivery_with_counters_only(self):
        write(self.src, "content/acme/2026-12/02-new-secret-name.md", self.GOOD)
        tip = self.commit()
        r, summary = self.run_step(tip, self.last)
        out = r.stdout + r.stderr + summary
        self.assertEqual(r.returncode, 1, out)
        self.assertRegex(r.stdout, r"блокирующих [1-9]\d*")
        self.assertIn("не доставлен", r.stdout)
        for secret in ("new-secret-name", "acme", "02-new", "card-field"):  # журнал публичный: ни имен, ни текста замечаний
            self.assertNotIn(secret, out)

    def test_client_border_violation_blocks_even_if_articles_pass(self):
        os.symlink("../../x", self.src / "content/acme/2026-12/02-link.md")
        tip = self.commit()
        r, _ = self.run_step(tip, self.last)
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("нарушений 1", r.stdout)
        self.assertNotIn("02-link", r.stdout + r.stderr)

    def test_reimport_and_unknown_last_check_whole_tree(self):
        write(self.src, "README.md", "x\n")
        tip = self.commit()
        r, _ = self.run_step(tip, self.last, reimport="true")     # после восстановления базы: все дерево, давний дефект виден
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("все дерево", r.stdout)
        r, _ = self.run_step(tip, "f" * 40)                       # прошлый коммит не предок (история переписана)
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("все дерево", r.stdout)
        r, _ = self.run_step(tip, "")                             # первого импорта еще не было
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)

    def test_same_commit_as_last_has_nothing_to_check(self):
        r, _ = self.run_step(self.last, self.last)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def test_checker_crash_is_closed_not_green(self):
        write(self.src, "README.md", "x\n")
        tip = self.commit()
        env_bad = self.script().replace("scripts/check_articles.py", "scripts/no_such_checker.py")
        temp = Path(self.tmp.name) / "runner2"
        temp.mkdir()
        env = {**os.environ, "TIP": tip, "LAST": self.last, "REIMPORT": "false", "CONTENT_REPO": "test/content-repo",
               "RUNNER_TEMP": str(temp), "GITHUB_STEP_SUMMARY": str(Path(self.tmp.name) / "s.md"),
               "PATH": str(Path(sys.executable).parent) + os.pathsep + os.environ["PATH"],
               "GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": f"url.{self.src}.insteadOf",
               "GIT_CONFIG_VALUE_0": "git@github.com:test/content-repo.git"}
        r = subprocess.run(["bash", "-c", env_bad], cwd=REPO, env=env, capture_output=True, text=True)
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("не завершилась", r.stdout)

    def test_step_is_before_pack_and_pack_needs_success(self):
        text = WORKFLOW.read_text(encoding="utf-8")
        self.assertLess(text.index("id: mark"), text.index("id: rules"))
        self.assertLess(text.index("id: rules"), text.index("id: pack"))
        self.assertLess(text.index("python -m pip install --require-hashes -r scripts/requirements-articles.txt"), text.index("id: rules"))
        code = "\n".join(l for l in text.splitlines() if not l.lstrip().startswith("#"))
        self.assertNotIn("continue-on-error", code)   # красный шаг останавливает упаковку, загрузку и импорт
        pack = code.split("id: pack")[1].split("- name:")[0]
        self.assertIn("steps.mark.outputs.run == '1'", pack)
        self.assertNotIn("always()", code)
        self.assertIn('echo "last=$last" >> "$GITHUB_OUTPUT"', code)


if __name__ == "__main__":
    unittest.main()
