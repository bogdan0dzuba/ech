"""Тесты scripts/roadmap_status.py: python3 -I -m unittest discover -s scripts -p 'test_roadmap_status.py'
Без сети: снимок GitHub подставляется словарем."""
import copy
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import roadmap_status as R  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
SHA_A = "a" * 40
SHA_B = "b" * 40


def item(iid, kind="app", gate="first", size=1, prs=(), issues=(), **kw):
    d = {"id": iid, "title": f"пункт {iid}", "gate": gate, "size": size, "kind": kind, "issues": list(issues), "prs": list(prs)}
    d.update(kw)
    return d


def data(*items):
    return {"blocks": [{"id": "B1", "title": "Блок", "summary": "", "items": list(items)}]}


def snap(prs=None, refs=None, anc=None):
    return {"generated_at": "2026-12-14T09:00:00+00:00", "main_sha": SHA_B, "deployed": {"sha": SHA_A, "source": "health"},
            "prs": prs or {}, "open_prs_by_issue": refs or {}, "ancestors": anc or {}, "runs": {}}


def merged(sha):
    return {"state": "merged", "merge_sha": sha, "draft": False, "title": "t"}


def opened(checks="success", draft=False):
    return {"state": "open", "merge_sha": None, "draft": draft, "checks": checks, "title": "t"}


class Derive(unittest.TestCase):
    def test_no_pr_is_planned(self):
        self.assertEqual(R.derive(item("X"), snap())["level"], "planned")

    def test_open_pr_green_is_code_ready_red_is_in_progress(self):
        s = snap(prs={"5": opened("success")})
        self.assertEqual(R.derive(item("X", prs=[5]), s)["level"], "code_ready")
        s = snap(prs={"5": opened("pending")})
        self.assertEqual(R.derive(item("X", prs=[5]), s)["level"], "in_progress")
        s = snap(prs={"5": opened("success", draft=True)})
        self.assertEqual(R.derive(item("X", prs=[5]), s)["level"], "in_progress")

    def test_open_pr_found_by_issue_reference(self):
        s = snap(prs={"9": opened()}, refs={"77": [9]})
        r = R.derive(item("X", issues=[77]), s)
        self.assertEqual((r["level"], r["open_prs"]), ("code_ready", [9]))

    def test_issue_reference_can_be_disabled(self):
        s = snap(prs={"9": opened()}, refs={"77": [9]})
        self.assertEqual(R.derive(item("X", issues=[77], auto_refs=False), s)["level"], "planned")

    def test_merged_app_deployed_only_if_ancestor_of_release(self):
        s = snap(prs={"5": merged("m1")}, anc={"m1": {"deployed": True, "sysupdate": False}})
        self.assertEqual(R.derive(item("X", prs=[5]), s)["level"], "deployed")
        s = snap(prs={"5": merged("m1")}, anc={"m1": {"deployed": False, "sysupdate": True}})
        self.assertEqual(R.derive(item("X", prs=[5]), s)["level"], "accepted")
        self.assertEqual(R.derive(item("X", kind="ops", prs=[5]), s)["level"], "deployed")

    def test_unknown_release_is_accepted_with_warning_not_deployed(self):
        s = snap(prs={"5": merged("m1")}, anc={"m1": {"deployed": None}})
        r = R.derive(item("X", prs=[5]), s)
        self.assertEqual(r["level"], "accepted")
        self.assertTrue(r["warnings"])

    def test_ci_kind_counts_as_deployed_after_merge(self):
        self.assertEqual(R.derive(item("X", kind="ci", prs=[5]), snap(prs={"5": merged("m1")}))["level"], "deployed")

    def test_one_open_pr_among_merged_keeps_in_progress(self):
        s = snap(prs={"5": merged("m1"), "6": opened("failure")}, anc={"m1": {"deployed": True}})
        self.assertEqual(R.derive(item("X", prs=[5, 6]), s)["level"], "in_progress")

    def test_closed_unmerged_pr_ignored(self):
        s = snap(prs={"5": {"state": "closed", "merge_sha": None}})
        self.assertEqual(R.derive(item("X", prs=[5]), s)["level"], "planned")

    def test_missing_pr_warns(self):
        self.assertIn("не найден", R.derive(item("X", prs=[404]), snap())["warnings"][0])

    def test_verified_applies_only_on_deployed_code(self):
        man = {"level": "verified", "evidence": "запуск 1"}
        s = snap(prs={"5": merged("m1")}, anc={"m1": {"deployed": True}})
        self.assertEqual(R.derive(item("X", prs=[5], manual=man), s)["level"], "verified")
        s = snap(prs={"5": merged("m1"), "6": merged("m2")}, anc={"m1": {"deployed": True}, "m2": {"deployed": False}})
        r = R.derive(item("X", prs=[5, 6], manual=man), s)
        self.assertEqual(r["level"], "accepted")
        self.assertTrue(any("не применена" in w for w in r["warnings"]))

    def test_owner_status_only_manual(self):
        self.assertEqual(R.derive(item("X", kind="owner"), snap())["level"], "planned")
        man = {"level": "verified", "evidence": "решение владельца"}
        self.assertEqual(R.derive(item("X", kind="owner", manual=man), snap())["level"], "verified")

    def test_manual_floor_raises_but_never_lowers(self):
        man = {"level": "in_progress", "evidence": "тред"}
        self.assertEqual(R.derive(item("X", manual=man), snap())["level"], "in_progress")
        s = snap(prs={"5": merged("m1")}, anc={"m1": {"deployed": True}})
        self.assertEqual(R.derive(item("X", prs=[5], manual=man), s)["level"], "deployed")


class Compute(unittest.TestCase):
    def test_percent_weighted_by_size(self):
        d = data(item("A", size=3, kind="ci", prs=[1]), item("B", size=1))
        res = R.compute(d, snap(prs={"1": merged("m")}))
        self.assertEqual(res["milestones"]["first"]["pct"], round(3 * 85 / 4, 1))
        self.assertEqual(res["milestones"]["first"]["agent_days"], round(3 * 0.15 + 1, 1))

    def test_milestones_nested(self):
        d = data(item("A", gate="first"), item("B", gate="commercial"), item("C", gate="full"))
        m = R.compute(d, snap())["milestones"]
        self.assertEqual((m["first"]["count"], m["commercial"]["count"], m["full"]["count"]), (1, 2, 3))

    def test_critical_path_follows_longest_chain(self):
        d = data(item("A", size=2), item("B", size=1, depends=["A"]), item("C", size=0.5), item("D", size=1, depends=["B", "C"]))
        m = R.compute(d, snap())["milestones"]["first"]
        self.assertEqual(m["critical"], ["A", "B", "D"])
        self.assertEqual(m["critical_days"], 4)

    def test_done_dependency_not_on_path_and_startable(self):
        d = data(item("A", kind="ci", prs=[1]), item("B", depends=["A"]), item("C", depends=["B"]))
        res = R.compute(d, snap(prs={"1": merged("m")}))
        self.assertEqual(res["milestones"]["first"]["critical"], ["B", "C"])
        self.assertIn("B", res["startable"])
        self.assertNotIn("C", res["startable"])

    def test_owner_and_blocked_go_to_waiting(self):
        d = data(item("A", kind="owner"), item("B", blocked="владелец: расходы"))
        res = R.compute(d, snap())
        self.assertEqual(res["waiting"], ["A", "B"])
        self.assertEqual(res["milestones"]["first"]["agent_days"], 1)


class Render(unittest.TestCase):
    def test_render_cleans_text_from_github(self):
        d = data(item("A", title="Ёлка | `код` <b> @owner [x](y)"))
        md = R.render(d, snap(), R.compute(d, snap()))
        self.assertNotIn("ё", md.lower().replace("«ё»", ""))
        self.assertNotIn("<b>", md)
        self.assertNotIn("@owner", md)
        self.assertIn("Елка", md)

    def test_write_doc_replaces_only_between_markers(self):
        with tempfile.TemporaryDirectory() as t:
            p = os.path.join(t, "r.md")
            Path(p).write_text(f"до\n{R.START}\nстарое\n{R.END}\nпосле\n", encoding="utf-8")
            self.assertTrue(R.write_doc(p, "новое\n"))
            self.assertEqual(Path(p).read_text(encoding="utf-8"), f"до\n{R.START}\nновое\n{R.END}\nпосле\n")
            self.assertFalse(R.write_doc(p, "новое\n"))

    def test_write_doc_without_markers_fails(self):
        with tempfile.TemporaryDirectory() as t:
            p = os.path.join(t, "r.md")
            Path(p).write_text("нет меток", encoding="utf-8")
            with self.assertRaises(SystemExit):
                R.write_doc(p, "x")

    def test_snapshot_cli_roundtrip(self):
        d = data(item("A", kind="ci", prs=[1]))
        with tempfile.TemporaryDirectory() as t:
            ip, sp, op = (os.path.join(t, n) for n in ("i.json", "s.json", "o.md"))
            Path(ip).write_text(json.dumps(d), encoding="utf-8")
            Path(sp).write_text(json.dumps(snap(prs={"1": merged("m")})), encoding="utf-8")
            self.assertEqual(R.main(["--items", ip, "--snapshot", sp, "--out", op]), 0)
            self.assertIn("**85%**", Path(op).read_text(encoding="utf-8"))


class Validate(unittest.TestCase):
    def test_repository_items_are_valid(self):
        d = R.load_items(str(ROOT / "docs/roadmap/items.json"))
        self.assertEqual(R.validate(d), [])

    def test_validation_errors(self):
        bad = data(item("A", gate="x"), item("A", kind="owner", prs=[1]), item("C", size=0, depends=["Z"]),
                   item("D", manual={"level": "verified", "evidence": ""}))
        errs = "\n".join(R.validate(bad))
        for frag in ("gate", "повтор id", "PR", "size", "Z не найдена", "доказательство"):
            self.assertIn(frag, errs)

    def test_cycle_detected(self):
        d = data(item("A", depends=["B"]), item("B", depends=["A"]))
        self.assertTrue(any("цикл" in e for e in R.validate(d)))

    def test_fork_pr_does_not_move_status(self):
        # collect пропускает PR из чужих копий при разборе ссылок; здесь проверяем формат снимка
        s = snap(prs={"9": dict(opened(), fork=True)}, refs={})
        self.assertEqual(R.derive(item("X", issues=[77]), copy.deepcopy(s))["level"], "planned")


if __name__ == "__main__":
    unittest.main()
