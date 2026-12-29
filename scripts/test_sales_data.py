"""Заказ и результат платных данных для отчета продаж (решение 1621): пути, вид ответа, запись в main. Без сети."""
import io
import json
import subprocess
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

import sales_data as sd
import wordstat_keys as wk

N = "2026-12-24-1"
DATA = {"schema": 1, "order": N, "stop": [], "wordstat": [{"key": "фраза", "state": "done", "total": 9, "top": []}],
        "serp": [{"key": "39 фраза", "state": "wait"}], "gen": []}


class SalesDataTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.repo = self.root / "repo"
        self.git("init", "-q", "--bare", "-b", "main", str(self.root / "origin.git"))
        self.git("clone", "-q", str(self.root / "origin.git"), str(self.repo))
        self.order = self.repo / "sales" / N / "order.json"
        self.order.parent.mkdir(parents=True)
        self.order.write_text('{"schema": 1, "domain": "shop-a.example"}', encoding="utf-8")
        self.commit()

    def git(self, *args, cwd=None):
        return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "commit.gpgsign=false", *args],
                              cwd=cwd or self.root, check=True, capture_output=True, text=True).stdout

    def commit(self):
        self.git("add", "-A", cwd=self.repo)
        self.git("commit", "-q", "-m", "x", cwd=self.repo)
        self.git("push", "-q", "origin", "HEAD:main", cwd=self.repo)

    def run_main(self, cmd, flag, path, order=N):
        out = io.StringIO()
        with redirect_stdout(out):
            code = sd.main([cmd, "--repo", str(self.repo), "--order", order, flag, str(path)])
        return code, out.getvalue()

    def test_request_adds_number_and_prints_no_domain(self):
        path = self.root / "request.json"
        code, out = self.run_main("request", "--out", path)
        self.assertEqual((code, out), (0, "заказ принят\n"))
        self.assertEqual(json.loads(path.read_text(encoding="utf-8")), {"schema": 1, "domain": "shop-a.example", "order": N})

    def test_bad_orders(self):
        for order in ("../sales", "2026-12-24-0", "2026-12-25-1", N + "\n"):
            with self.subTest(order=order), self.assertRaises(wk.Refuse):
                sd.request(self.repo, order)
        for text in ("{", "[]", '{"order": "2026-12-24-2"}'):
            self.order.write_text(text, encoding="utf-8")
            with self.subTest(text=text), self.assertRaises(wk.Refuse):
                sd.request(self.repo, N)
        self.order.unlink()
        self.order.symlink_to("/etc/passwd")
        with self.assertRaises(wk.Refuse):
            sd.request(self.repo, N)

    def test_deliver_writes_once_on_fresh_main(self):
        other = self.root / "other"
        self.git("clone", "-q", str(self.root / "origin.git"), str(other))
        (other / "new.txt").write_text("чужая правка", encoding="utf-8")
        self.git("add", "-A", cwd=other)
        self.git("commit", "-q", "-m", "чужое", cwd=other)
        self.git("push", "-q", "origin", "HEAD:main", cwd=other)
        path = self.root / "answer.json"
        path.write_text(json.dumps(DATA), encoding="utf-8")
        self.assertEqual(self.run_main("deliver", "--json", path), (0, "записано, фразы 1 из 1, выдача 0 из 1, вопросы 0 из 0\n"))
        self.assertIn("без изменений", self.run_main("deliver", "--json", path)[1])
        files = self.git("ls-tree", "-r", "--name-only", "main", cwd=self.root / "origin.git").split()
        self.assertEqual(files, ["new.txt", f"sales/{N}/data.json", f"sales/{N}/order.json"])

    def test_compare_takes_key_from_environment_and_writes_its_own_file(self):
        path = self.root / "request.json"
        args = ["request", "--repo", str(self.repo), "--order", N, "--out", str(path), "--compare"]
        out = io.StringIO()
        with redirect_stdout(out), mock.patch.dict(sd.os.environ, {"YANDEX_AI_API_KEY": ""}):
            self.assertEqual(sd.main(args), 1)
        self.assertFalse(path.exists())
        with redirect_stdout(out), mock.patch.dict(sd.os.environ, {"YANDEX_AI_API_KEY": "тайна\n"}):
            self.assertEqual(sd.main(args), 0)
        self.assertNotIn("тайна", out.getvalue())
        self.assertEqual(json.loads(path.read_text(encoding="utf-8")),
                         {"order": {"schema": 1, "domain": "shop-a.example", "order": N}, "key": "тайна"})
        data = {"schema": 1, "order": N, "stop": [], "spent": 5, "error": "", "compare": [{"key": "вопрос", "state": "done"}]}
        self.assertEqual(sd.deliver(self.repo, data, N, compare=True), "записано, ответы 1 из 1")
        files = self.git("ls-tree", "-r", "--name-only", "main", cwd=self.root / "origin.git").split()
        self.assertEqual(files, [f"sales/{N}/compare.json", f"sales/{N}/order.json"])
        for bad, compare in ((data, False), (DATA, True)):
            with self.subTest(compare=compare), self.assertRaises(wk.Refuse):
                sd.deliver(self.repo, bad, N, compare=compare)

    def test_stop_is_saved_and_red(self):
        path = self.root / "answer.json"
        path.write_text(json.dumps(dict(DATA, stop=["Предел"])), encoding="utf-8")
        code, out = self.run_main("deliver", "--json", path)
        self.assertEqual((code, out.splitlines()[-1]), (1, "::error::Остановка: Предел"))
        self.assertIn(f"sales/{N}/data.json", self.git("ls-tree", "-r", "--name-only", "main", cwd=self.root / "origin.git"))

    def test_removed_order_is_not_restored(self):
        self.git("rm", "-rq", "sales", cwd=self.repo)
        self.commit()
        with self.assertRaises(wk.Refuse):
            sd.deliver(self.repo, DATA, N)

    def test_masked_result_is_not_collected_again(self):
        """Люди в результате скрыты метками вручную: повтор вернул бы имена и телефоны в ech-content."""
        texts = [json.dumps({"gen": [{"text": t}]}, ensure_ascii=a) for a in (False, True)
                 for t in ("Звоните: ЛИЧНОЕ1", "Врачи:\nИМЯ1", "_ИМЯ2_")]
        for name, text in [(n, t) for n in ("data.json", "compare.json") for t in texts]:
            path = self.order.with_name(name)
            path.write_text(text, encoding="utf-8")
            self.commit()
            code, out = self.run_main("request", "--out", self.root / "request.json")
            self.assertEqual((code, "скрыт метками" in out), (1, True))
            self.assertFalse((self.root / "request.json").exists())
            with self.assertRaises(wk.Refuse):
                sd.deliver(self.repo, DATA, N)
            self.assertEqual(path.read_text(encoding="utf-8"), text)
            path.write_bytes('{"gen": [{"text": "Личное дело №1"}]}'.encode() + b"\xff")  # испорченный файл не мешает
            self.commit()
            self.assertEqual(self.run_main("request", "--out", self.root / "request.json")[0], 0)
            (self.root / "request.json").unlink()

    def test_bad_answers(self):
        for data in ([], {}, dict(DATA, extra=1), dict(DATA, order="2026-12-24-2"), dict(DATA, stop=[1]), dict(DATA, gen=[{"key": "x"}]),
                     dict(DATA, serp=[{"key": "x", "state": "?"}]), dict(DATA, serp=None)):
            with self.subTest(data=data), self.assertRaises(wk.Refuse):
                sd.check(data, N)


if __name__ == "__main__":
    unittest.main()
