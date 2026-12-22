"""CI main пропускает повтор тестов, только если то же дерево прошло полный CI своего PR (scripts/ci_same_tree.py)."""
import copy
import datetime as dt
import itertools
import os
import tempfile
import unittest
from pathlib import Path

import yaml

import ci_same_tree as c

ROOT = Path(__file__).resolve().parent.parent
JOBS = yaml.safe_load((ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8"))["jobs"]
REPO, SHA, HEAD, BASE, TREE = "o/r", "a" * 40, "b" * 40, "c" * 40, "d" * 40
NOW = dt.datetime(2026, 12, 22, 14, 0, tzinfo=dt.timezone.utc)


def world():
    """Ответы API в верном случае; ключ это начало пути после repos/o/r/."""
    jobs = [{"name": n, "conclusion": "success"} for n in c.FULL] + [{"name": c.OPTIONAL[0], "conclusion": "skipped"}]
    return {
        "commits/%s/pulls" % SHA: [{"number": 7, "merged_at": "x", "merge_commit_sha": SHA, "head": {"sha": HEAD, "repo": {"full_name": REPO}},
                                    "base": {"ref": "main", "repo": {"full_name": REPO}}}],
        "commits/%s" % SHA: {"commit": {"tree": {"sha": TREE}}, "parents": [{"sha": BASE}]},
        "commits/%s" % HEAD: {"commit": {"tree": {"sha": TREE}}, "parents": []},
        "compare/": {"status": "ahead", "merge_base_commit": {"sha": BASE}},
        "issues/7/events": [{"event": "assigned"}],
        "actions/workflows/ci.yml/runs": {"workflow_runs": [
            {"id": 5, "run_number": 5, "head_sha": HEAD, "event": "pull_request", "head_repository": {"full_name": REPO}, "status": "completed",
             "conclusion": "success", "run_started_at": "2026-12-22T13:00:00Z", "html_url": "u"}]},
        "actions/runs/5/jobs": {"total_count": len(jobs), "jobs": jobs},
    }


def ask(w):
    def api(path):
        rest = path[len("repos/%s/" % REPO):]
        for key in sorted(w, key=len, reverse=True):
            if rest.startswith(key):
                return w[key]
        raise RuntimeError(path)
    return c.tested(api, REPO, SHA, NOW)


class SameTreeTest(unittest.TestCase):
    def test_same_tree_with_full_ci(self):
        self.assertTrue(ask(world())[0])

    def check(self, change):
        w = copy.deepcopy(world())
        change(w)
        ok, why = ask(w)
        self.assertFalse(ok, why)

    def test_any_difference_means_full_run(self):
        pr, runs = "commits/%s/pulls" % SHA, "actions/workflows/ci.yml/runs"
        run = lambda w: w[runs]["workflow_runs"][0]  # noqa: E731
        for change in (
            lambda w: w["commits/%s" % HEAD]["commit"]["tree"].update(sha="e" * 40),
            lambda w: w["commits/%s" % SHA]["parents"].append({"sha": HEAD}),
            lambda w: w.update({pr: []}),
            lambda w: w[pr].append(copy.deepcopy(w[pr][0])),
            lambda w: w[pr][0].update(merged_at=None),
            lambda w: w[pr][0].update(merge_commit_sha=HEAD),
            lambda w: w[pr][0]["base"].update(ref="claude/x"),
            lambda w: w[pr][0]["base"]["repo"].update(full_name="x/r"),
            lambda w: w[pr][0]["head"].update(repo={"full_name": "x/r"}),
            lambda w: w[pr][0]["head"].update(repo=None),
            lambda w: w["compare/"].update(status="diverged"),
            lambda w: w["compare/"].update(merge_base_commit={"sha": "f" * 40}),
            lambda w: w["issues/7/events"].append({"event": "base_ref_changed"}),
            lambda w: w["issues/7/events"].extend([{"event": "x"}] * 99),
            lambda w: w[runs].update(workflow_runs=[]),
            lambda w: run(w).update(conclusion="failure"),
            lambda w: run(w).update(status="in_progress"),
            lambda w: run(w).update(event="push"),
            lambda w: run(w).update(head_sha=SHA),
            lambda w: run(w)["head_repository"].update(full_name="x/r"),
            lambda w: run(w).update(run_started_at="2026-12-21T13:00:00Z"),
            # последний запуск на том же head не прошел: прежний зеленый не считается
            lambda w: w[runs]["workflow_runs"].append(dict(run(w), run_number=6, conclusion="failure")),
            lambda w: w["actions/runs/5/jobs"].update(total_count=99),
        ):
            self.check(change)

    def test_every_job_must_have_run(self):
        """PR только с документами пропускал тесты: main после него проверяется полностью."""
        for i in range(len(c.FULL)):
            for conclusion in ("skipped", "failure", "cancelled", None):
                self.check(lambda w: w["actions/runs/5/jobs"]["jobs"][i].update(conclusion=conclusion))

            def drop(w):
                w["actions/runs/5/jobs"]["jobs"].pop(i)
                w["actions/runs/5/jobs"]["total_count"] -= 1
            self.check(drop)
        self.check(lambda w: w["actions/runs/5/jobs"]["jobs"][-1].update(conclusion="failure"))

    def test_api_failure_means_full_run(self):
        def broken(path):
            raise OSError("нет сети")
        for api in (broken, lambda path: {}, lambda path: [], lambda path: None):
            with tempfile.NamedTemporaryFile("r", encoding="utf-8") as out:
                os.environ.update(GITHUB_REPOSITORY=REPO, GITHUB_OUTPUT=out.name)
                self.assertEqual(c.main([SHA], api), 0)
                self.assertEqual(out.read(), "tested=false\n")

    def test_job_list_matches_workflow(self):
        """Новое задание ci.yml обязано попасть в FULL, иначе пропуск перестанет срабатывать, а убранное останется в списке."""
        names = []
        for key, job in JOBS.items():
            name, m = job.get("name", key), (job.get("strategy") or {}).get("matrix") or {}
            for combo in itertools.product(*m.values()):
                n = name
                for k, v in zip(m, combo):
                    n = n.replace("${{ matrix.%s }}" % k, str(v))
                names.append(n)
        self.assertEqual(sorted(names), sorted(c.FULL + c.OPTIONAL))

    def test_workflow_wiring(self):
        ch = JOBS["changes"]
        step = next(s for s in ch["steps"] if s.get("id") == "same")
        self.assertEqual(step["if"], "${{ github.event_name == 'push' && github.ref == 'refs/heads/main' }}")
        self.assertTrue(step["continue-on-error"])
        self.assertIn('scripts/ci_same_tree.py "$GITHUB_SHA"', step["run"])
        self.assertEqual(set(ch["permissions"].values()), {"read"})
        self.assertEqual(ch["outputs"]["code"], "${{ steps.same.outputs.tested == 'true' && 'false' || steps.diff.outputs.code }}")
        self.assertEqual(ch["outputs"]["tested"], "${{ steps.same.outputs.tested }}")

    def test_frontend_runs_empty_instead_of_skipped(self):
        """Выкат требует success от frontend: при tested=true задание идет, но без шагов, кроме объяснения."""
        fe = JOBS["frontend"]
        self.assertIn("needs.changes.outputs.tested == 'true'", fe["if"])
        self.assertEqual(fe["steps"][0]["if"], "${{ needs.changes.outputs.tested == 'true' }}")
        for s in fe["steps"][1:]:
            self.assertEqual(s["if"], "${{ needs.changes.outputs.tested != 'true' }}", s)
        for name, job in JOBS.items():
            if name not in ("changes", "frontend"):
                self.assertNotIn("tested", yaml.safe_dump(job, allow_unicode=True), name)


if __name__ == "__main__":
    unittest.main()
