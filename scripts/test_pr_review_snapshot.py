"""Проверки снимка PR для сводки: только GET, формат для pr_review_summary, сбои чтения."""
import json
import unittest

import pr_review_snapshot as snap
import pr_review_summary as summary
import review_gate as gate

REPO = "example/project"
HEAD = "a" * 40
BASE = "c" * 40


def verdict(role, session, cid):
    return {"id": cid, "user": {"login": "bogdan0dzuba", "type": "User"}, "author_association": "OWNER",
            "created_at": "2026-12-19T10:00:00Z",
            "body": "Проверка | head %s | роль: «%s» | вердикт: APPROVED\nsession=%s" % (HEAD, role, session)}


def world(**over):
    pr = {"number": 7, "head": {"sha": HEAD}, "base": {"ref": "main"}, "state": "open", "draft": False, "mergeable": True,
          "changed_files": 1, "commits": 1, "comments": 2, "body": "Уровень приемки: полный"}
    data = {
        "repos/%s/pulls/7" % REPO: pr,
        "repos/%s/pulls/7/files" % REPO: [{"filename": "scripts/x.py", "status": "added"}],
        "repos/%s/pulls/7/commits" % REPO: [{"sha": HEAD, "commit": {"message": "x"}}],
        "repos/%s/issues/7/comments" % REPO: [verdict("сломай", "session_11111111", 1), verdict("документы", "session_22222222", 2)],
        "repos/%s/branches/main" % REPO: {"commit": {"sha": BASE}},
        "repos/%s/compare/%s...%s" % (REPO, BASE, HEAD): {"merge_base_commit": {"sha": BASE}},
        "repos/%s/rules/branches/main" % REPO: [{"type": "required_status_checks", "parameters": {
            "required_status_checks": [{"context": "backend"}, {"context": "check"}, {"context": "Приемка"}]}}],
        "repos/%s/commits/%s/check-runs" % (REPO, HEAD): {"check_runs": [
            {"name": "backend", "head_sha": HEAD, "status": "completed", "conclusion": "success"},
            {"name": "check", "head_sha": HEAD, "status": "completed", "conclusion": "success"},
            {"name": "check", "head_sha": HEAD, "status": "completed", "conclusion": "skipped"}]},
        "repos/%s/commits/%s/status" % (REPO, HEAD): {"statuses": [{"context": "Приемка", "state": "success"}]},
        "repos/%s/pulls" % REPO: [{"number": 7}],
    }
    data.update(over)
    return data


class Runner:
    def __init__(self, data):
        self.data, self.calls = data, []

    def __call__(self, args):
        self.calls.append(args)
        path = args[6]  # gh api -X GET -H <Accept> <path> [-f имя=значение ...]
        if path not in self.data:
            raise gate.ApiError("404 " + path)
        value = self.data[path]
        if "page=1" not in args and any(a.startswith("page=") for a in args):  # вторая и дальше страницы пусты
            value = [] if isinstance(value, list) else {k: [] for k in value}
        return json.dumps(value)


def collect(data, numbers=(7,)):
    runner = Runner(data)
    api = snap.ReadOnlyApi(REPO, runner)
    return {"repo": REPO, "pull_requests": [snap.snapshot_pr(api, n) for n in numbers]}, runner


class SnapshotTests(unittest.TestCase):
    def test_only_get_and_no_write_methods(self):
        _, runner = collect(world())
        self.assertTrue(runner.calls)
        for args in runner.calls:
            self.assertEqual(args[:4], ["gh", "api", "-X", "GET"])
            self.assertNotIn("POST", args)
            self.assertNotIn("PATCH", args)
            self.assertFalse(any(a in ("--input", "-F", "--field", "--method") for a in args), args)
        for name in ("post", "patch", "put", "delete", "request"):
            self.assertFalse(hasattr(snap.ReadOnlyApi, name), name)

    def test_snapshot_feeds_summary(self):
        data, _ = collect(world())
        item = data["pull_requests"][0]
        self.assertEqual(item["required_checks"], ["backend", "check", "Приемка"])
        self.assertEqual(item["current_head_sha"], HEAD)
        self.assertEqual(item["merge_base_sha"], BASE)
        out = summary.render(data)
        self.assertIn("пробелов не найдено", out)

    def test_failing_duplicate_and_pending_status(self):
        runs = {"check_runs": [
            {"name": "backend", "head_sha": HEAD, "status": "in_progress", "conclusion": None},
            {"name": "check", "head_sha": HEAD, "status": "completed", "conclusion": "success"},
            {"name": "check", "head_sha": HEAD, "status": "completed", "conclusion": "failure"}]}
        data, _ = collect(world(**{"repos/%s/commits/%s/check-runs" % (REPO, HEAD): runs,
                                   "repos/%s/commits/%s/status" % (REPO, HEAD): {"statuses": [
                                       {"context": "Приемка", "state": "pending"}]}}))
        out = summary.render(data)
        self.assertIn("проверка backend: in_progress", out)
        self.assertIn("проверка check: failure (2 с этим именем, сверить вручную)", out)
        self.assertIn("проверка Приемка: pending", out)
        self.assertNotIn("пробелов не найдено", out)

    def test_read_failures_are_reported(self):
        broken = world()
        del broken["repos/%s/issues/7/comments" % REPO]
        del broken["repos/%s/rules/branches/main" % REPO]
        data, _ = collect(broken)
        out = summary.render(data)
        self.assertIn("неполные данные файлов, коммитов или комментариев", out)
        self.assertIn("нет списка обязательных проверок", out)
        self.assertIn("снимок: 404", out)
        data, _ = collect(world(), numbers=(8,))
        self.assertIn("нет данных PR: 404", summary.render(data))

    def test_head_changed_during_snapshot(self):
        class Moving(Runner):
            seen = 0

            def __call__(self, args):
                if args[6] == "repos/%s/pulls/7" % REPO:
                    self.seen += 1
                    if self.seen > 1:
                        return json.dumps({"head": {"sha": "b" * 40}})
                return super().__call__(args)
        api = snap.ReadOnlyApi(REPO, Moving(world()))
        out = summary.render({"repo": REPO, "pull_requests": [snap.snapshot_pr(api, 7)]})
        self.assertIn("снимок устарел: текущий head " + "b" * 40, out)

    def test_mergeable_from_second_read(self):
        class Lazy(Runner):
            seen = 0

            def __call__(self, args):
                if args[6] == "repos/%s/pulls/7" % REPO:
                    self.seen += 1
                    pr = dict(self.data[args[6]], mergeable=None if self.seen == 1 else False)
                    return json.dumps(pr)
                return super().__call__(args)
        api = snap.ReadOnlyApi(REPO, Lazy(world()))
        item = snap.snapshot_pr(api, 7)
        self.assertIs(item["pr"]["mergeable"], False)
        self.assertIn("конфликт с базой", summary.render({"repo": REPO, "pull_requests": [item]}))

    def test_open_numbers(self):
        api = snap.ReadOnlyApi(REPO, Runner(world()))
        self.assertEqual(snap.open_numbers(api), [7])


if __name__ == "__main__":
    unittest.main()
