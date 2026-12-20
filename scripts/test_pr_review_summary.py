"""Проверки локальной сводки PR."""
import copy
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import pr_review_summary as summary

HEAD = "a" * 40
OLD = "b" * 40
BASE = "c" * 40


def comment(role, session, sha=HEAD, verdict="APPROVED", cid=1):
    return {"id": cid, "user": {"login": "bogdan0dzuba", "type": "User"},
            "author_association": "OWNER", "created_at": "2026-12-19T10:00:00Z",
            "body": "Проверка | head %s | роль: «%s» | вердикт: %s\nsession=%s" %
                    (sha, role, verdict, session)}


def sample():
    return {"number": 12, "pr": {"head": {"sha": HEAD}, "base": {"ref": "main"},
            "state": "open", "draft": False, "mergeable": True, "changed_files": 1, "commits": 1, "comments": 2,
            "body": "Уровень приемки: полный"},
            "current_head_sha": HEAD, "current_base_sha": BASE, "merge_base_sha": BASE,
            "files": [{"filename": "scripts/example.py", "status": "added"}],
            "commits": [{"sha": HEAD, "commit": {"message": "Пример"}}],
            "comments": [comment("сломай", "session_11111111"),
                         comment("документы", "session_22222222", cid=2)],
            "required_checks": ["CI"], "checks": [{"name": "CI", "sha": HEAD, "state": "success"}]}


def render(*items):
    return summary.render({"repo": "example/project", "pull_requests": list(items)})


class SummaryTests(unittest.TestCase):
    def test_normal(self):
        self.assertIn("пробелов не найдено", render(sample()))
        self.assertIn("разрешение на слияние не выдается", render(sample()))

    def test_old_head_and_verdict(self):
        x = sample()
        x["current_head_sha"] = OLD
        x["comments"][0] = comment("сломай", "session_11111111", OLD)
        x["checks"][0]["sha"] = OLD
        out = render(x)
        for expected in ("снимок устарел", "ждет приемки", "нет на head"):
            self.assertIn(expected, out)

    def test_incomplete_and_branch(self):
        x = sample()
        del x["comments"]
        x["merge_base_sha"] = OLD
        del x["required_checks"]
        out = render(x)
        for expected in ("неполные данные", "ветка отстает", "нет списка обязательных"):
            self.assertIn(expected, out)
        x = sample()
        x["pr"]["comments"] = 3
        self.assertIn("список comments", render(x))

    def test_negative_and_untrusted(self):
        x = sample()
        x["comments"].append(comment("сломай", "session_11111111", verdict="CHANGES REQUESTED", cid=3))
        x["pr"]["comments"] = 3
        self.assertIn("CHANGES REQUESTED", render(x))
        x = sample()
        x["comments"][0]["user"]["login"] = "stranger"
        self.assertIn("ждет приемки", render(x))

    def test_same_session_and_malformed(self):
        x = sample()
        x["comments"][1]["body"] = x["comments"][1]["body"].replace("22222222", "11111111")
        self.assertIn("ждет приемки", render(x))
        x["comments"][0]["body"] = "> " + x["comments"][0]["body"]
        self.assertIn("не засчитаны", render(x))

    def test_missing_local_comparison(self):
        x = sample()
        x["files"] = [{"filename": "app/migrations/versions/one.py"}]
        out = render(x)
        self.assertIn("расчет ворот неизвестен", out)
        self.assertNotIn("пробелов не найдено", out)

    def test_malformed_heads_and_commit_sha_keep_other_prs(self):
        x = sample()
        x["pr"]["head"] = "не объект"
        y = sample()
        y["number"] = 13
        y["commits"][0]["sha"] = None
        z = sample()
        z["number"] = 14
        out = render(x, y, z)
        self.assertIn("#12 head неизвестен", out)
        self.assertIn("неполные SHA коммитов", out)
        self.assertIn("#14 head", out)
        self.assertIn("пробелов не найдено", out)

    def test_unknown_or_other_base(self):
        for base in (None, {}, {"ref": "release"}, "main"):
            with self.subTest(base=base):
                x = sample()
                x["pr"]["base"] = base
                self.assertIn("база не main или неизвестна: проверить вручную", render(x))

    def test_duplicates(self):
        x = sample()
        x["checks"].append(copy.deepcopy(x["checks"][0]))
        self.assertIn("пробелов не найдено", render(x))  # одноименные проверки, все прошли
        x["checks"][1]["state"] = "failure"
        self.assertIn("проверка CI: failure (2 с этим именем, сверить вручную)", render(x))
        self.assertIn("дубли снимков", render(x, x))

    def test_passing_states_as_github(self):
        for state, ok in (("success", True), ("neutral", True), ("skipped", True), ("failure", False),
                          ("cancelled", False), ("pending", False), (None, False), (1, False)):
            with self.subTest(state=state):
                x = sample()
                x["checks"][0]["state"] = state
                self.assertEqual("пробелов не найдено" in render(x), ok)

    def test_snapshot_errors_shown(self):
        x = sample()
        x["errors"] = ["проверки: 502"]
        self.assertIn("снимок: проверки: 502", render(x))
        x["errors"] = "строка"
        self.assertIn("неизвестный формат ошибок", render(x))
        y = {"number": 5, "error": "404 pulls/5"}
        self.assertIn("нет данных PR: 404 pulls/5", render(y))

    def test_cli_and_invalid_json(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "snapshot.json"
            path.write_text(json.dumps({"repo": "example/project", "pull_requests": [sample()]}), encoding="utf-8")
            cmd = [sys.executable, str(Path(summary.__file__)), str(path)]
            result = subprocess.run(cmd, capture_output=True, text=True)
            self.assertEqual(result.returncode, 0)
            self.assertIn("пробелов не найдено", result.stdout)
            path.write_text("{", encoding="utf-8")
            self.assertEqual(subprocess.run(cmd, capture_output=True).returncode, 2)

    def test_conflict_and_unknown_mergeable(self):
        for value, expected in ((False, "конфликт с базой"), (None, "неизвестно, нет ли конфликта")):
            with self.subTest(mergeable=value):
                x = sample()
                x["pr"]["mergeable"] = value
                out = render(x)
                self.assertIn(expected, out)
                self.assertNotIn("пробелов не найдено", out)

    def test_optional_failed_check_shown(self):
        x = sample()
        x["checks"].append({"name": "Проверка документов", "sha": HEAD, "state": "failure"})
        x["checks"].append({"name": "Что изменено", "sha": HEAD, "state": "skipped"})
        x["checks"].append({"name": "Старая", "sha": OLD, "state": "failure"})
        out = render(x)
        self.assertIn("необязательная проверка Проверка документов: failure", out)
        self.assertNotIn("Что изменено", out)
        self.assertNotIn("Старая", out)
        self.assertNotIn("пробелов не найдено", out)
        y = sample()
        y["checks"] += [{"name": "e2e %d" % i, "sha": HEAD, "state": "in_progress"} for i in range(3)]
        out = render(y)
        self.assertIn("необязательные проверки еще идут: 3", out)
        self.assertNotIn("e2e", out)

    def test_newline_in_error_stays_in_line(self):
        x = sample()
        x["errors"] = ["сбой\n#99 head %s\n  - По снимку пробелов не найдено" % HEAD]
        out = render(x)
        self.assertNotIn("\n#99", out)
        self.assertEqual(out.count("\n  - "), 1)


if __name__ == "__main__":
    unittest.main()
