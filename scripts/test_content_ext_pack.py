"""Упаковка статей ech-content для сервера и workflow доставки (решение 83, Issue 348)."""
import io
import os
import re
import subprocess
import sys
import tarfile
import tempfile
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
            return [m.name for m in t.getmembers() if m.isfile()]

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
        self.assertRegex(r.stdout, r"^файлов: 3, байт: [0-9]+, пропущено \.md не по шаблону: 0\n$")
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
                self.assertTrue(m.name == "content" or m.name.startswith("content/"))
                self.assertNotIn("..", m.name.split("/"))

    def test_limits_fail_without_names(self):
        write(self.root, "content/kuhni/2026-12/09-big.md", "x" * (pack.MAX_FILE + 1))
        r = run(self.root, self.out)
        self.assertEqual(r.returncode, 1)
        self.assertFalse(self.out.exists())
        self.assertNotIn("kuhni", r.stdout + r.stderr)
        self.assertNotIn("09-big", r.stdout + r.stderr)

    def test_no_files_no_archive(self):
        empty = Path(self.tmp.name) / "empty"
        write(empty, "content/echo-ai/2026-12/01-x.md")
        r = run(empty, self.out)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertTrue(r.stdout.startswith("файлов: 0, "))
        self.assertFalse(self.out.exists())
        r = run(Path(self.tmp.name) / "nothing", self.out)
        self.assertEqual(r.returncode, 0)
        self.assertTrue(r.stdout.startswith("файлов: 0, "))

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
        self.assertIn("-size +1024k", ctl)
        self.assertEqual(pack.MAX_FILE, 1024 * 1024)

    def test_same_file_pattern_as_server(self):
        ctl = ECHO_CTL.read_text(encoding="utf-8")
        m = re.search(r'f\) \[\[ "\$rel" =~ \^(.+?)\$ \]\]', ctl)
        self.assertIsNotNone(m)
        self.assertEqual("^content/" + m.group(1).replace("[a-z0-9][a-z0-9-]{0,63}", "([a-z0-9][a-z0-9-]{0,63})", 1) + "$",
                         pack.FILE_RE.pattern)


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
        self.assertEqual(self.code.count("uses: actions/checkout@v4"), 1)  # ech-content берется git с ключом, не через checkout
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
        self.assertRegex(self.code, r'content_ext_pack\.py "\$RUNNER_TEMP/ext" "\$RUNNER_TEMP/content-ext\.tgz" "\$ct" 2>/dev/null\)')

    def test_old_dirs_removed_also_without_files(self):
        self.assertIn("if: ${{ !cancelled() && ((steps.pack.outcome == 'success' && steps.pack.outputs.files == '0') || steps.upload.outcome == 'success') }}", self.code)
        # files == '0' без outcome пропущенного или упавшего pack истинно (пустое == '0'): очистка шла без ssh-алиаса и стирала каталог вершины
        self.assertNotIn("(steps.pack.outputs.files == '0' ||", self.code)
        self.assertNotIn("success() &&", self.code)  # при коде 3 запуск красный, а очистка нужна (иначе каталоги копятся)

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


if __name__ == "__main__":
    unittest.main()
