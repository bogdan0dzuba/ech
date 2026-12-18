"""Разбор отказа ключа ech-content (scripts/content-repo/key-diagnose.sh): виды ключа, ответы GitHub и то, что в публичный журнал
не уходит ни закрытый ключ, ни текст ответа ssh, ни имя репозитория из приветствия GitHub."""
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
SCRIPT = HERE / "content-repo" / "key-diagnose.sh"
REPO = "bogdan0dzuba/ech-content"


@unittest.skipUnless(shutil.which("ssh-keygen"), "нет ssh-keygen")
class KeyDiagnose(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp)
        subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", "secretcomment", "-f", str(self.tmp / "k")], check=True)
        self.key = (self.tmp / "k").read_text()
        self.kh = self.tmp / "kh"
        self.kh.write_text((HERE / "content-repo" / "github-known-hosts").read_text())
        self.stub = self.tmp / "stub"
        self.stub.mkdir()

    def run_with(self, text: str, ssh_answer: str | None = "git@github.com: Permission denied (publickey).", mark: str | None = None) -> str:
        f = self.tmp / "case"
        f.write_text(text)
        f.chmod(0o600)
        args = []
        if mark is not None:
            (self.tmp / "mark").write_text(mark + "\n")
            args = [str(self.tmp / "mark")]
        env = dict(os.environ)
        if ssh_answer is not None:
            s = self.stub / "ssh"
            s.write_text("#!/bin/sh\ncat >&2 <<'E'\n" + ssh_answer + "\nE\nexit 1\n")
            s.chmod(0o755)
            env["PATH"] = f"{self.stub}:{env['PATH']}"
        out = subprocess.run(["bash", str(SCRIPT), str(f), str(self.kh), REPO, *args], capture_output=True, text=True, env=env, timeout=60)
        self.assertEqual(out.returncode, 0)
        self.assertEqual(out.stderr, "")
        body = out.stdout
        for line in body.splitlines():
            self.assertTrue(line.startswith("разбор ключа: "), line)
        # ни строки закрытого ключа, ни комментария ключа, ни ответа ssh
        for secret_line in self.key.splitlines()[1:-1]:
            self.assertNotIn(secret_line, body)
        self.assertNotIn("secretcomment", body)
        # отпечаток ключа в публичный журнал не идет (docs/COORDINATION.md, раздел 4а)
        self.assertNotIn("SHA256", body)
        fp = subprocess.run(["ssh-keygen", "-l", "-E", "sha256", "-f", str(self.tmp / "k.pub")], capture_output=True, text=True).stdout.split()[1]
        self.assertNotIn(fp.split(":", 1)[1][:12], body)
        if ssh_answer:
            self.assertNotIn(ssh_answer, body)
        return body

    def test_good_key_accepted_for_this_repo(self):
        body = self.run_with(self.key, f"Hi {REPO}! You've successfully authenticated, but GitHub does not provide shell access.")
        self.assertIn("вид: закрытый OpenSSH", body)
        self.assertIn("читается: да", body)
        self.assertIn("лишние символы: нет", body)
        self.assertIn("относится к этому репозиторию", body)

    def test_key_of_other_repo(self):
        body = self.run_with(self.key, "Hi bogdan0dzuba/ech! You've successfully authenticated, but GitHub does not provide shell access.")
        self.assertIn("ДРУГОМУ репозиторию", body)
        self.assertNotIn("bogdan0dzuba/ech!", body)

    def test_key_rejected(self):
        self.assertIn("ключ отвергнут", self.run_with(self.key))

    def test_host_key(self):
        self.assertIn("ключ узла github.com не совпал", self.run_with(self.key, "Host key verification failed."))

    def test_crlf_is_unreadable_and_named(self):
        body = self.run_with(self.key.replace("\n", "\r\n"))
        self.assertIn("лишние символы: есть в файле ключа", body)
        self.assertIn("читается: нет", body)

    def test_trailing_blanks_named_not_one_line(self):
        body = self.run_with(self.key.replace("\n", " \n"))
        self.assertIn("лишние символы: есть в файле ключа", body)
        self.assertIn("с лишними символами в первой строке", body)
        self.assertNotIn("одной строкой", body)

    def test_mark_from_workflow(self):
        self.assertIn("лишние символы: были в секрете", self.run_with(self.key, mark="cleaned=1 wrapped=0"))
        body = self.run_with(self.key, mark="cleaned=0 wrapped=0")
        self.assertIn("лишние символы: нет", body)
        self.assertNotIn("работа собрала ключ заново", body)
        self.assertIn("работа собрала ключ заново", self.run_with(self.key, mark="cleaned=0 wrapped=1"))

    def test_body_only_named(self):
        body_only = "\n".join(self.key.splitlines()[1:-1]) + "\n"
        self.assertIn("тело ключа OpenSSH без строки", self.run_with(body_only))

    def test_connection_reset(self):
        self.assertIn("нет соединения", self.run_with(self.key, "kex_exchange_identification: read: Connection reset by peer"))

    def write(self, raw: str) -> tuple[str, str]:
        d = Path(tempfile.mkdtemp(dir=self.tmp))
        out = subprocess.run(["bash", str(HERE / "content-repo" / "key-write.sh"), str(d)], env={**os.environ, "KEY_TEXT": raw},
                             capture_output=True, text=True, timeout=30)
        self.assertEqual((out.returncode, out.stdout, out.stderr), (0, "", ""))
        self.assertEqual(oct((d / "key").stat().st_mode & 0o777), "0o600")
        readable = subprocess.run(["ssh-keygen", "-y", "-P", "", "-f", str(d / "key")], capture_output=True).returncode == 0
        self.assertTrue(readable, raw[:20])
        return (d / "key").read_text(), (d / "cleaned").read_text().strip()

    def test_workflows_use_key_write(self):
        for wf, var in (("content-deliver.yml", "CONTENT_REPO_KEY"), ("content-input.yml", "CONTENT_WRITE_KEY")):
            text = (HERE.parent / ".github" / "workflows" / wf).read_text()
            self.assertIn('KEY_TEXT="$%s" bash scripts/content-repo/key-write.sh "$RUNNER_TEMP/ck"' % var, text)
            self.assertIn('key-diagnose.sh "$RUNNER_TEMP/ck/key" "$RUNNER_TEMP/ck/known_hosts" "$CONTENT_REPO" "$RUNNER_TEMP/ck/cleaned"', text)

    def test_write_correct_key_unchanged(self):
        # секрет GitHub обычно без перевода строки в конце: printf добавляет его, ключ совпадает с файлом ssh-keygen
        key, mark = self.write(self.key.rstrip("\n"))
        self.assertEqual((key, mark), (self.key, "cleaned=0 wrapped=0"))
        # перевод строки в конце секрета очисткой не считается
        self.assertEqual(self.write(self.key + "\n"), (self.key, "cleaned=0 wrapped=0"))

    def test_write_cleans_crlf_blanks_and_empty_lines(self):
        key, mark = self.write("\r\n" + self.key.replace("\n", " \r\n") + "\n\n")
        self.assertEqual((key, mark), (self.key, "cleaned=1 wrapped=0"))

    def test_write_wraps_body_only(self):
        # так были вставлены оба секрета 18.12.2026: 5 строк тела без BEGIN/END
        lines = self.key.splitlines()
        key, mark = self.write("\n".join(lines[1:-1]))
        self.assertEqual((key, mark), (self.key, "cleaned=0 wrapped=1"))

    def test_write_wraps_body_in_one_line(self):
        lines = self.key.splitlines()
        key, mark = self.write(" ".join(lines[1:-1]))
        self.assertEqual(mark, "cleaned=0 wrapped=1")  # пробелы внутри убирает дооформление, не очистка
        self.assertEqual(key.splitlines()[0], lines[0])

    def test_write_wraps_body_with_end_line(self):
        lines = self.key.splitlines()
        self.assertEqual(self.write("\n".join(lines[1:])), (self.key, "cleaned=0 wrapped=1"))

    def test_write_wraps_whole_key_in_one_line(self):
        key, mark = self.write(self.key.replace("\n", " ").strip())
        self.assertEqual((key, mark), (self.key, "cleaned=0 wrapped=1"))

    def test_write_keeps_blank_line_of_encrypted_pem(self):
        # зашифрованный PEM старого формата: пустая строка после DEK-Info обязательна, разбор должен назвать пароль, а не порчу
        subprocess.run(["ssh-keygen", "-q", "-t", "rsa", "-b", "2048", "-m", "PEM", "-N", "pwpwpw", "-C", "x", "-f", str(self.tmp / "pe")], check=True)
        raw = (self.tmp / "pe").read_text()
        self.assertIn("\n\n", raw)
        d = Path(tempfile.mkdtemp(dir=self.tmp))
        subprocess.run(["bash", str(HERE / "content-repo" / "key-write.sh"), str(d)], env={**os.environ, "KEY_TEXT": "\n" + raw + "\n\n"}, check=True)
        self.assertEqual((d / "key").read_text(), raw)
        self.assertIn("ключ с паролем", self.run_with((d / "key").read_text()))

    def test_write_does_not_wrap_other_text(self):
        d = Path(tempfile.mkdtemp(dir=self.tmp))
        for raw in ((self.tmp / "k.pub").read_text(), "b3BlbnNzaC1rZXktdjE notbase64!", "ghp_x"):
            subprocess.run(["bash", str(HERE / "content-repo" / "key-write.sh"), str(d)], env={**os.environ, "KEY_TEXT": raw}, check=True)
            self.assertIn("wrapped=0", (d / "cleaned").read_text())

    def test_public_part_instead_of_private(self):
        body = self.run_with((self.tmp / "k.pub").read_text())
        self.assertIn("ОТКРЫТАЯ часть вместо закрытой", body)
        self.assertIn("читается: нет", body)

    def test_one_line(self):
        self.assertIn("одной строкой", self.run_with(self.key.replace("\n", " ")))

    def test_passphrase(self):
        subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "pw", "-C", "x", "-f", str(self.tmp / "p")], check=True)
        self.assertIn("ключ с паролем", self.run_with((self.tmp / "p").read_text()))



if __name__ == "__main__":
    unittest.main()
