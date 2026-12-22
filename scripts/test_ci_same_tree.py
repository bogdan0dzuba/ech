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


PULL, COMMIT = "commits/%s/pulls?per_page=100" % SHA, "commits/%s" % SHA
RUNS = "actions/workflows/ci.yml/runs?head_sha=%s&event=pull_request&per_page=100" % HEAD
ARTS, JOBS_OF = "actions/runs/%d/artifacts?name=ci-tree-" + TREE, "actions/runs/%d/jobs?per_page=100"


def jobs_ok():
    jobs = [{"name": n, "conclusion": "success"} for n in c.FULL] + [{"name": c.OPTIONAL[0], "conclusion": "skipped"}]
    return {"total_count": len(jobs), "jobs": jobs}


def world():
    """Ответы API в верном случае; ключ это путь целиком, с параметрами, после repos/o/r/."""
    return {
        PULL: [{"number": 7, "merged_at": "x", "merge_commit_sha": SHA, "head": {"sha": HEAD, "repo": {"full_name": REPO}},
                "base": {"ref": "main", "repo": {"full_name": REPO}}}],
        COMMIT: {"commit": {"tree": {"sha": TREE}}, "parents": [{"sha": BASE}]},
        RUNS: {"workflow_runs": [
            {"id": 5, "run_number": 5, "head_sha": HEAD, "event": "pull_request", "head_repository": {"full_name": REPO}, "status": "completed",
             "conclusion": "success", "created_at": "2026-12-22T13:00:00Z", "run_started_at": "2026-12-22T13:00:00Z", "html_url": "u"}]},
        ARTS % 5: {"artifacts": [{"name": "ci-tree-" + TREE, "expired": False, "workflow_run": {"id": 5}}]},
        JOBS_OF % 5: jobs_ok(),
    }


def ask(w, sha=SHA):
    return c.tested(lambda path: w[path[len("repos/%s/" % REPO):]], REPO, sha, NOW)


class SameTreeTest(unittest.TestCase):
    def test_same_tree_with_full_ci(self):
        self.assertTrue(ask(world())[0])

    def check(self, change):
        w = copy.deepcopy(world())
        change(w)
        ok, why = ask(w)
        self.assertFalse(ok, why)

    def test_any_difference_means_full_run(self):
        run = lambda w: w[RUNS]["workflow_runs"][0]  # noqa: E731
        art = lambda w: w[ARTS % 5]["artifacts"]  # noqa: E731
        for change in (
            lambda w: w[COMMIT]["parents"].append({"sha": HEAD}),
            lambda w: w.update({PULL: []}),
            lambda w: w[PULL].append(copy.deepcopy(w[PULL][0])),
            lambda w: w[PULL][0].update(merged_at=None),
            lambda w: w[PULL][0].update(merge_commit_sha=HEAD),
            lambda w: w[PULL][0]["base"].update(ref="claude/x"),
            lambda w: w[PULL][0]["base"]["repo"].update(full_name="x/r"),
            lambda w: w[PULL][0]["head"].update(repo={"full_name": "x/r"}),
            lambda w: w[PULL][0]["head"].update(repo=None),
            lambda w: w[RUNS].update(workflow_runs=[]),
            lambda w: run(w).update(conclusion="failure"),
            lambda w: run(w).update(status="in_progress"),
            lambda w: run(w).update(event="push"),
            lambda w: run(w).update(head_sha=SHA),
            lambda w: run(w)["head_repository"].update(full_name="x/r"),
            # повтор старого запуска обновляет run_started_at, возраст считается от создания
            lambda w: run(w).update(created_at="2026-12-21T13:00:00Z"),
            # запуск проверял другое дерево: main сдвинулся, у PR была другая база или на том же head открыт другой PR
            lambda w: art(w).clear(),
            lambda w: art(w)[0].update(name="ci-tree-" + "e" * 40),
            lambda w: art(w)[0].update(expired=True),
            lambda w: art(w)[0].update(workflow_run={"id": 4}),
            lambda w: w[JOBS_OF % 5].update(total_count=99),
        ):
            self.check(change)
        self.assertFalse(ask(world(), SHA[:12])[0])

    def test_latest_run_decides(self):
        """На head два запуска (повторное открытие PR, второй PR на том же head): решает последний, со своими заданиями."""
        w = world()
        first = w[RUNS]["workflow_runs"][0]
        w[RUNS]["workflow_runs"].append(dict(first, id=6, run_number=6))
        w[ARTS % 6] = {"artifacts": [dict(w[ARTS % 5]["artifacts"][0], workflow_run={"id": 6})]}
        w[JOBS_OF % 6] = jobs_ok()
        self.assertTrue(ask(w)[0])
        for broken in (lambda w: w[RUNS]["workflow_runs"][1].update(conclusion="failure"), lambda w: w[ARTS % 6]["artifacts"].clear(),
                       lambda w: w[JOBS_OF % 6]["jobs"][3].update(conclusion="skipped")):
            v = copy.deepcopy(w)
            broken(v)
            self.assertFalse(ask(v)[0])
            v[RUNS]["workflow_runs"].reverse()
            self.assertFalse(ask(v)[0])

    def test_every_job_must_have_run(self):
        """PR только с документами пропускал тесты: main после него проверяется полностью."""
        for i in range(len(c.FULL)):
            for conclusion in ("skipped", "failure", "cancelled", None):
                self.check(lambda w: w[JOBS_OF % 5]["jobs"][i].update(conclusion=conclusion))

            def drop(w):
                w[JOBS_OF % 5]["jobs"].pop(i)
                w[JOBS_OF % 5]["total_count"] -= 1
            self.check(drop)

            def twice(w):
                w[JOBS_OF % 5]["jobs"].append(dict(w[JOBS_OF % 5]["jobs"][i]))
                w[JOBS_OF % 5]["total_count"] += 1
            self.check(twice)
        self.check(lambda w: w[JOBS_OF % 5]["jobs"][-1].update(conclusion="failure"))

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
        # имя артефакта: дерево коммита, который выгрузил этот запуск PR
        tree = next(s for s in ch["steps"] if s.get("id") == "tree")
        self.assertEqual(tree["if"], "${{ github.event_name == 'pull_request' }}")
        self.assertIn("git rev-parse --verify 'HEAD^{tree}'", tree["run"])
        up = next(s for s in ch["steps"] if s.get("uses", "").startswith("actions/upload-artifact"))
        self.assertEqual(up["with"]["name"], c.ARTIFACT + "${{ steps.tree.outputs.tree }}")
        self.assertTrue(up["with"]["overwrite"] and up["continue-on-error"] and tree["continue-on-error"])
        self.assertNotIn("ref", next(s for s in ch["steps"] if s.get("uses", "").startswith("actions/checkout")).get("with", {}))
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
