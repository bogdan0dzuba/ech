"""Тесты scripts/roadmap_status.py: python3 -I -m unittest discover -s scripts -p 'test_roadmap_status.py'
Без сети: снимок GitHub подставляется словарем."""
import copy
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
import unittest.mock
import urllib.error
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
    return {"status_issue": 316, "blocks": [{"id": "B1", "title": "Блок", "summary": "", "items": list(items)}]}


def snap(prs=None, marked=None, anc=None):
    return {"generated_at": "2026-12-14T09:00:00+00:00", "main_sha": SHA_B, "deployed": {"sha": SHA_A, "source": "health"},
            "prs": prs or {}, "marked": marked or {}, "ancestors": anc or {}, "runs": {}}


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

    def test_open_pr_found_only_by_explicit_mark(self):
        s = snap(prs={"9": opened()}, marked={"X": [9]})
        r = R.derive(item("X", issues=[77]), s)
        self.assertEqual((r["level"], r["open_prs"]), ("code_ready", [9]))
        # тот же PR без разметки (упоминание Issue в описании) пункт не двигает
        self.assertEqual(R.derive(item("X", issues=[77]), snap(prs={"9": opened()}))["level"], "planned")

    def test_cap_limits_disabled_code_with_reason(self):
        s = snap(prs={"5": merged("m1")}, anc={"m1": {"deployed": True}})
        r = R.derive(item("X", prs=[5], cap={"level": "accepted", "reason": "таймер выключен"}), s)
        self.assertEqual(r["level"], "accepted")
        self.assertTrue(any("таймер выключен" in w for w in r["warnings"]))

    def test_merged_app_deployed_only_if_ancestor_of_release(self):
        s = snap(prs={"5": merged("m1")}, anc={"m1": {"deployed": True, "sysupdate": False}})
        self.assertEqual(R.derive(item("X", prs=[5]), s)["level"], "deployed")
        s = snap(prs={"5": merged("m1")}, anc={"m1": {"deployed": False, "sysupdate": True}})
        self.assertEqual(R.derive(item("X", prs=[5]), s)["level"], "accepted")
        # ops: применено sysupdate, но код приложения из того же PR еще не в релизе
        self.assertEqual(R.derive(item("X", kind="ops", prs=[5]), s)["level"], "accepted")
        s = snap(prs={"5": merged("m1")}, anc={"m1": {"deployed": True, "sysupdate": True}})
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
        self.assertIn("нет данных о PR #404", R.derive(item("X", prs=[404]), snap())["warnings"][0])

    def test_missing_pr_keeps_item_low_even_with_deployed_and_verified(self):
        man = {"level": "verified", "evidence": "запуск 1", "sha": SHA_A}
        s = snap(prs={"5": merged("m1")}, anc={"m1": {"deployed": True, "v:" + SHA_A: True}})
        r = R.derive(item("X", prs=[5, 404], manual=man), s)
        self.assertEqual(r["level"], "in_progress")
        self.assertTrue(any("#404" in w for w in r["warnings"]))

    def test_code_ready_needs_all_open_prs_green(self):
        for other in (opened("failure"), opened("pending"), opened("success", draft=True), opened("none")):
            s = snap(prs={"5": opened("success"), "6": other})
            self.assertEqual(R.derive(item("X", prs=[5, 6]), s)["level"], "in_progress", other)
        s = snap(prs={"5": opened("success"), "6": opened("success")})
        self.assertEqual(R.derive(item("X", prs=[5, 6]), s)["level"], "code_ready")

    def test_verified_applies_only_on_deployed_code(self):
        man = {"level": "verified", "evidence": "запуск 1", "sha": SHA_A}
        s = snap(prs={"5": merged("m1")}, anc={"m1": {"deployed": True, "v:" + SHA_A: True}})
        self.assertEqual(R.derive(item("X", prs=[5], manual=man), s)["level"], "verified")
        s = snap(prs={"5": merged("m1"), "6": merged("m2")}, anc={"m1": {"deployed": True}, "m2": {"deployed": False}})
        r = R.derive(item("X", prs=[5, 6], manual=man), s)
        self.assertEqual(r["level"], "accepted")
        self.assertTrue(any("не применена" in w for w in r["warnings"]))

    def test_verified_goes_stale_after_new_code(self):
        man = {"level": "verified", "evidence": "запуск 1", "sha": SHA_A}
        s = snap(prs={"5": merged("m1"), "6": merged("m2")},
                 anc={"m1": {"deployed": True, "v:" + SHA_A: True}, "m2": {"deployed": True, "v:" + SHA_A: False}})
        r = R.derive(item("X", prs=[5, 6], manual=man), s)
        self.assertEqual(r["level"], "deployed")
        self.assertTrue(any("устарела" in w for w in r["warnings"]))

    def test_verified_not_applied_when_disabled_by_cap(self):
        man = {"level": "verified", "evidence": "запуск 1", "sha": SHA_A}
        s = snap(prs={"5": merged("m1")}, anc={"m1": {"deployed": True, "v:" + SHA_A: True}})
        r = R.derive(item("X", prs=[5], manual=man, cap={"level": "accepted", "reason": "выключено"}), s)
        self.assertEqual(r["level"], "accepted")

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


class Scenarios(unittest.TestCase):
    def test_dependency_on_other_scenario_is_error(self):
        for a, b in ((None, "auto"), ("manual", "auto"), ("auto", "manual")):
            d = data(item("X", scenario=b), item("Y", depends=["X"], **({"scenario": a} if a else {})))
            self.assertTrue(any("недопустима" in e for e in R.validate(d)), (a, b))
        ok = data(item("B1.1"), item("B1.2", depends=["B1.1"], scenario="auto"), item("B1.3", depends=["B1.2"], scenario="auto"))
        self.assertEqual(R.validate(ok), [])

    def test_scenario_not_string_is_error_not_crash(self):
        for v in (["manual"], 5, {"a": 1}):
            self.assertTrue(any("scenario" in e for e in R.validate(data(item("A", scenario=v)))))

    def test_repository_closure_manual_needs_no_auto_item(self):
        d = R.load_items(str(ROOT / "docs/roadmap/items.json"))
        self.assertEqual(R.validate(d), [])
        by = {i["id"]: i for i in R.all_items(d)}

        def closure(n, seen):
            for x in by[n].get("depends", []):
                if x not in seen:
                    seen.add(x)
                    closure(x, seen)
            return seen
        for n, it in by.items():
            if it.get("gate") == "first" and it.get("scenario") != "auto":
                self.assertFalse({x for x in closure(n, set()) if by[x].get("scenario") == "auto"}, n)
        for n, it in by.items():  # cap не должен ссылаться на пункт другого сценария
            if it.get("scenario") != "auto" and it.get("cap"):
                for x in ("B7.6", "B7.4", "B13.6"):
                    self.assertNotIn(x, it["cap"]["reason"], n)

    def test_manual_scenario_completes_on_snapshot_without_wordpress(self):
        d = R.load_items(str(ROOT / "docs/roadmap/items.json"))
        res = R.compute(d, snap())
        st = res["status"]
        auto = {i["id"] for i in R.all_items(d) if i.get("scenario") == "auto"}
        by = {i["id"]: i for i in R.all_items(d)}
        # все не auto пункты рубежа first, кроме ждущих владельца или требующих внешних шагов, не упираются в auto
        for i, it in by.items():
            if it["gate"] == "first" and it.get("scenario") != "auto":
                self.assertFalse(set(it.get("depends", [])) & auto, i)

    def test_critical_path_counted_per_scenario(self):
        d = data(item("C", size=1), item("M", size=0.5, depends=["C"], scenario="manual"),
                 item("W", size=3, depends=["C"], scenario="auto"),
                 item("E", size=1, depends=["M", "W"]))
        m = R.compute(d, snap())["milestones"]["first"]["scenarios"]
        self.assertEqual(m["manual"]["critical"], ["C", "M", "E"])
        self.assertEqual(m["auto"]["critical"], ["C", "W", "E"])
        self.assertEqual((m["manual"]["critical_days"], m["auto"]["critical_days"]), (2.5, 5))

    def test_manual_reachable_when_auto_branch_not_done(self):
        d = data(item("W", size=3, scenario="auto"), item("M", size=1, kind="ci", prs=[1], scenario="manual"),
                 item("E", depends=["M"]))
        m = R.compute(d, snap(prs={"1": merged("m")}))["milestones"]["first"]["scenarios"]
        self.assertEqual(m["manual"]["critical"], ["E"])
        self.assertNotIn("W", m["manual"]["critical"])

    def test_unknown_scenario_rejected(self):
        d = data(item("A", scenario="xyz"))
        self.assertTrue(any("scenario" in e for e in R.validate(d)))

    def test_repository_map_manual_scenario_reachable_without_wordpress(self):
        d = R.load_items(str(ROOT / "docs/roadmap/items.json"))
        res = R.compute(d, snap())
        sc = res["milestones"]["first"]["scenarios"]
        wp = {"B7.4", "B7.6", "B13.6", "B12.7"}
        self.assertFalse(wp & set(sc["manual"]["critical"]))
        by = {i["id"]: i for i in R.all_items(d)}
        # С решения 134 (кабинет услуги, блок B14) самый длинный путь ручного сценария может идти
        # через экраны кабинета, а не через ручной выпуск. Ветки ручного выпуска B12.6 при этом
        # и автоматического B12.7 остаются в своих сценариях и в рубеже «первый клиент»;
        # путь ручного сценария без WordPress проверен выше.
        self.assertEqual((by["B12.6"]["gate"], by["B12.6"].get("scenario")), ("first", "manual"))
        self.assertEqual((by["B12.7"]["gate"], by["B12.7"].get("scenario")), ("first", "auto"))
        self.assertIn("B7.5", by["B12.6"]["depends"])
        self.assertNotIn("B7.4", by["B12.3"]["depends"])
        self.assertIn("B12.4", by["B12.5"]["depends"])

    def test_b12_4_precedes_b12_5_in_every_scenario_path(self):
        d = R.load_items(str(ROOT / "docs/roadmap/items.json"))
        sc = R.compute(d, snap())["milestones"]["first"]["scenarios"]
        for name in ("manual", "auto"):
            crit = sc[name]["critical"]
            if "B12.5" in crit and "B12.4" in crit:
                self.assertLess(crit.index("B12.4"), crit.index("B12.5"))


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
        d = data(item("B1.1", kind="ci", prs=[1]))
        with tempfile.TemporaryDirectory() as t:
            ip, sp, op = (os.path.join(t, n) for n in ("i.json", "s.json", "o.md"))
            Path(ip).write_text(json.dumps(d), encoding="utf-8")
            Path(sp).write_text(json.dumps(snap(prs={"1": merged("m")})), encoding="utf-8")
            self.assertEqual(R.main(["--items", ip, "--snapshot", sp, "--out", op]), 0)
            self.assertIn("**85%**", Path(op).read_text(encoding="utf-8"))


class Workflow(unittest.TestCase):
    def test_collect_job_can_read_issues(self):
        # без issues: read GitHub отдает в списке Issue только PR, и сводка пишет 0 открытых задач (Issue 316)
        text = (ROOT / ".github/workflows/roadmap.yml").read_text(encoding="utf-8")
        collect = text.split("\n  collect:\n")[1].split("\n  write:\n")[0]
        permissions = collect.split("\n    permissions:\n")[1].split("\n    outputs:\n")[0]
        # карту будит «Выкат» после каждой проверки main; запуск на push и прерванный сбор только тратили машины
        self.assertNotIn("\n  push:", text)
        self.assertIn('workflows: ["Выкат"', text)
        self.assertIn("\n  cancel-in-progress: false\n", text)
        self.assertIn("issues: read", [line.split("#")[0].strip() for line in permissions.splitlines()])


class Connect(unittest.TestCase):
    """Рубеж «можно начать подключать»: пометка connect в items.json (Issue 366)."""

    def test_connect_milestone_counts_only_marked_items(self):
        d = data(item("A", size=2, connect=True), item("B", size=1, depends=["A"]), item("C", size=1, gate="commercial", connect=True, depends=["A"]))
        res = R.compute(d, snap())
        c = res["connect"]
        self.assertEqual((c["count"], c["done"], c["agent_days"]), (2, 0, 3))
        self.assertEqual(c["critical"], ["A", "C"])
        # рубежи не зависят от пометки
        self.assertEqual(res["milestones"]["first"]["count"], 2)

    def test_connect_can_include_commercial_item_without_changing_its_gate(self):
        d = data(item("A", gate="commercial", connect=True))
        res = R.compute(d, snap())
        self.assertEqual(res["connect"]["count"], 1)
        self.assertEqual(res["milestones"]["first"]["count"], 0)

    def test_connect_scenarios_follow_item_scenario(self):
        d = data(item("A", connect=True), item("M", connect=True, scenario="manual", depends=["A"]),
                 item("W", connect=True, scenario="auto", depends=["A"]))
        sc = R.compute(d, snap())["connect"]["scenarios"]
        self.assertEqual((sc["manual"]["count"], sc["auto"]["count"]), (2, 2))
        self.assertEqual(sc["manual"]["critical"], ["A", "M"])
        self.assertEqual(sc["auto"]["critical"], ["A", "W"])

    def test_dependency_outside_connect_is_error(self):
        d = data(item("B1.1"), item("B1.2", connect=True, depends=["B1.1"]))
        self.assertTrue(any("B1.1" in e and "connect" in e for e in R.validate(d)))
        d = data(item("B1.1", connect=True), item("B1.2", connect=True, depends=["B1.1"]))
        self.assertEqual(R.validate(d), [])

    def test_flags_must_be_true_and_exclusive(self):
        self.assertTrue(R.validate(data(item("B1.1", connect=False))))
        self.assertTrue(R.validate(data(item("B1.1", connect="да"))))
        self.assertTrue(any("next_stage" in e for e in R.validate(data(item("B1.1", gate="commercial", connect=True, next_stage=True)))))

    def test_dependency_on_later_gate_is_error(self):
        d = data(item("B1.1", gate="commercial"), item("B1.2", gate="first", depends=["B1.1"]))
        self.assertTrue(any("B1.1" in e and "более позднему рубежу" in e for e in R.validate(d)))
        d = data(item("B1.1", gate="first"), item("B1.2", gate="commercial", depends=["B1.1"]), item("B1.3", gate="full", depends=["B1.2"]))
        self.assertEqual(R.validate(d), [])

    def test_repository_has_no_dependency_on_later_gate(self):
        d = R.load_items(str(ROOT / "docs/roadmap/items.json"))
        self.assertFalse([e for e in R.validate(d) if "более позднему рубежу" in e])

    def test_next_stage_not_allowed_in_gate_first(self):
        self.assertTrue(R.validate(data(item("B1.1", gate="first", next_stage=True))))
        self.assertEqual(R.validate(data(item("B1.1", gate="commercial", next_stage=True))), [])

    def test_render_shows_connect_row_and_path(self):
        d = data(item("A", connect=True, kind="ci", prs=[1]), item("B", connect=True, depends=["A"]))
        md = R.render(d, snap(prs={"1": merged("m")}), R.compute(d, snap(prs={"1": merged("m")})))
        self.assertIn("Можно начать подключать", md)
        self.assertIn("### Критический путь до «можно начать подключать»", md)
        self.assertIn("подключение", md)

    def test_render_without_connect_has_no_extra_sections(self):
        d = data(item("A"))
        md = R.render(d, snap(), R.compute(d, snap()))
        self.assertNotIn("Можно начать подключать", md)

    def test_repository_connect_set_is_closed_and_has_both_scenarios(self):
        d = R.load_items(str(ROOT / "docs/roadmap/items.json"))
        c = R.compute(d, snap())["connect"]
        self.assertGreater(c["count"], 0)
        by = {it["id"]: it for it in R.all_items(d)}
        # #36 и #35 перенесены в первый клиент (Issue 366)
        self.assertEqual((by["B5.5"]["gate"], by["B5.6"]["gate"]), ("first", "first"))
        for iid in ("B1.11", "B3.1", "B4.1", "B4.12", "B4.13", "B5.2", "B5.5", "B5.6", "B5.11", "B7.4", "B7.5", "B12.3", "B12.8"):
            self.assertTrue(by[iid].get("connect"), iid)
        # следующий этап не тянет ресурсы критического пути рубежа
        for iid in ("B4.9", "B7.11", "B7.12", "B7.13", "B11.2", "B11.3"):
            self.assertTrue(by[iid].get("next_stage") and not by[iid].get("connect"), iid)
        self.assertTrue(all(c["scenarios"][s]["count"] > 0 for s in R.SCENARIOS))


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

    def test_repository_requirements_match_map(self):
        d = R.load_items(str(ROOT / "docs/roadmap/items.json"))
        self.assertEqual(R.check_requirements(d, str(ROOT / "docs/REQUIREMENTS.md")), [])

    def test_requirements_gate_mismatch(self):
        d = data(item("B1.1", gate="first"), item("B1.2", gate="commercial"))
        head = "| ID | Требование | Источник | Блок | Рубеж | Задача / PR | Покрытие | Пункты карты |\n|---|---|---|---|---|---|---|---|\n"
        rows = [
            "| R01 | а | б | Б1 | первый клиент | - | код есть | B1.1 |",
            "| R02 | а | б | Б1 | первый клиент | - | код есть | B1.1, B1.2 |",
            "| R03 | а | б | Б1 | коммерческий запуск | - | код есть | B9.9 |",
            "| R04 | а | б | Б1 | первый клиент | - | код есть | правило |",
            "| R05 | а | б | Б1 | первый клиент | - | код есть |  |",
            "| R06 | а | б | Б1 | первый клиент | - | код есть |",
        ]
        with tempfile.TemporaryDirectory() as t:
            p = os.path.join(t, "r.md")
            Path(p).write_text(head + "\n".join(rows) + "\n", encoding="utf-8")
            errs = R.check_requirements(d, p)
        text = "\n".join(errs)
        self.assertEqual(len(errs), 4, text)
        self.assertIn("R02: рубеж требования", text)
        self.assertIn("R03: пункты B9.9", text)
        self.assertIn("R05: не указан", text)
        self.assertIn("R06: нет столбца", text)

    def test_cycle_detected(self):
        d = data(item("A", depends=["B"]), item("B", depends=["A"]))
        self.assertTrue(any("цикл" in e for e in R.validate(d)))

    def test_status_issue_and_cap_validated(self):
        d = data(item("A", cap={"level": "accepted"}), item("B1.x"))
        d["status_issue"] = "316"
        errs = "\n".join(R.validate(d))
        self.assertIn("status_issue", errs)
        self.assertIn("cap", errs)
        self.assertIn("id должен", errs)

    def test_verified_needs_sha(self):
        d = data(item("B1.1", manual={"level": "verified", "evidence": "запуск"}))
        self.assertTrue(any("sha" in e for e in R.validate(d)))


class FakeGH:
    """Подставной GitHub для collect: отвечает по префиксу пути и запоминает запросы."""
    def __init__(self, pulls, runs=None, jobs=None, extra_pulls=None):
        self.repo = "o/r"
        self.calls = []
        self.pulls = pulls
        self.runs = runs or {}
        self.jobs = jobs or {}
        self.extra_pulls = extra_pulls or {}

    def get(self, path):
        self.calls.append(path)
        if path.startswith("branches/main"):
            return {"commit": {"sha": SHA_B}}
        if path.startswith("commits/") and "/check-runs" not in path:
            sha = path.split("/")[1]
            if sha in getattr(self, "commit_dates", {}):
                return {"commit": {"committer": {"date": self.commit_dates[sha]}}}
            raise urllib.error.HTTPError(path, 404, "not found", None, None)
        if path.startswith("commits/"):
            return {"check_runs": [{"status": "completed", "conclusion": "success"}]}
        if path.startswith("actions/workflows/"):
            return {"workflow_runs": self.runs.get(path.split("/")[2], [])}
        if path.startswith("compare/"):
            return {"status": "ahead", "ahead_by": 0}
        if path.startswith("actions/runs/"):
            return {"jobs": self.jobs.get(int(path.split("/")[2]), [])}
        if path.startswith("pulls/"):
            n = int(path.split("/")[1])
            if n in self.extra_pulls:
                return self.extra_pulls[n]
            raise urllib.error.HTTPError(path, 404, "not found", None, None)
        raise AssertionError(path)

    def pages(self, path, limit=10, first=1):
        if path == R.PULLS and len(self.pulls) >= 100:  # длинный список отдается по страницам, как настоящий
            got = self.pulls[(first - 1) * 100:(first - 1 + limit) * 100]
            self.calls += [f"{path}#{first + i}" for i in range(-(-len(got) // 100) or 1)]
            return got
        self.calls.append(path)
        if path.startswith("pulls/") and path.endswith("/files"):
            return [{"filename": f} for f in getattr(self, "files", {}).get(int(path.split("/")[1]), [])]
        return self.pulls if path.startswith("pulls") else []


def pr(n, body="", state="open", base="main", repo="o/r", merged_at=None, sha="c" * 40):
    return {"number": n, "title": "t", "body": body, "state": state, "draft": False, "merged_at": merged_at,
            "merge_commit_sha": sha, "base": {"ref": base}, "head": {"sha": "h" * 40, "repo": {"full_name": repo}}}


class Collect(unittest.TestCase):
    def run_collect(self, pulls, runs=None, jobs=None, extra_pulls=None, items=None):
        gh = FakeGH(pulls, runs, jobs, extra_pulls)
        orig = R.fetch_health
        R.fetch_health = lambda url: None  # /health недоступен
        try:
            d = data(*(items or [item("B1.1", issues=[98]), item("B1.2")]))
            return R.collect(d, gh, None, "x"), gh
        finally:
            R.fetch_health = orig

    def test_issue_mention_does_not_mark_but_explicit_mark_does(self):
        s, _ = self.run_collect([pr(1, "Refs #98, закрывает #98"), pr(2, "Что сделано\nКарта: B1.1, B1.2\n")])
        self.assertEqual(s["marked"], {"B1.1": [2], "B1.2": [2]})

    def test_fork_and_non_main_base_ignored(self):
        s, _ = self.run_collect([pr(3, "Карта: B1.1", repo="evil/r"), pr(4, "Карта: B1.1", base="feature"),
                                 pr(5, "Карта: B1.1", state="closed", base="feature", merged_at="2026-12-14")])
        self.assertEqual(s["marked"], {})
        self.assertEqual(s["prs"]["5"]["state"], "closed")

    def test_without_health_release_is_unknown_not_last_deploy_run(self):
        runs = {"deploy.yml": [{"id": 1, "created_at": "2026-12-14T00:00:00Z", "conclusion": "success", "head_sha": SHA_B}]}
        s, _ = self.run_collect([pr(6, state="closed", merged_at="2026-12-14", sha=SHA_B)], runs)
        self.assertEqual(s["deployed"], {})
        d = data(item("B1.1", prs=[6]))
        self.assertEqual(R.derive(d["blocks"][0]["items"][0], s)["level"], "accepted")

    def test_sysupdate_counts_only_push_runs(self):
        _, gh = self.run_collect([])
        q = [c for c in gh.calls if c.startswith("actions/workflows/sysupdate.yml") and "status=success" in c]
        self.assertTrue(q and all("event=push" in c for c in q))

    def test_sysupdate_green_push_without_apply_step_is_not_evidence(self):
        run = {"id": 7, "created_at": "2026-12-14T00:00:00Z", "conclusion": "success", "head_sha": SHA_B}
        skipped = [{"steps": [{"name": "Установлен ли механизм на сервере", "conclusion": "success"},
                              {"name": R.SYSUPDATE_APPLY_STEP, "conclusion": "skipped"}]}]
        s, _ = self.run_collect([], {"sysupdate.yml": [run]}, {7: skipped})
        self.assertIsNone(s["runs"]["sysupdate.yml:success"])
        applied = [{"steps": [{"name": R.SYSUPDATE_APPLY_STEP, "conclusion": "success"}]}]
        s, _ = self.run_collect([], {"sysupdate.yml": [run]}, {7: applied})
        self.assertEqual(s["runs"]["sysupdate.yml:success"]["sha"], SHA_B)

    def test_listed_pr_outside_page_list_is_fetched_by_number(self):
        extra = {77: pr(77, state="closed", merged_at="2026-12-14", sha=SHA_A)}
        s, gh = self.run_collect([], extra_pulls=extra, items=[item("B1.1", prs=[77, 78])])
        self.assertEqual(s["prs"]["77"]["state"], "merged")
        self.assertNotIn("78", s["prs"])
        self.assertIn("pulls/78", gh.calls)

    def old_pulls(self, total):
        return [pr(n, "Карта: B1.2", state="closed", merged_at="2026-12-14T00:00:00Z", sha=SHA_A) for n in range(total, 0, -1)]

    def test_old_listed_prs_are_found_by_pages_not_one_by_one(self):
        """30.12.2026: 261 PR по одному на каждую сводку съели общий запас запросов, ворота приемки встали."""
        s, gh = self.run_collect(self.old_pulls(1350), items=[item("B1.1", prs=list(range(200, 351))), item("B1.2")])
        self.assertEqual([c for c in gh.calls if c.startswith("pulls/")], [])
        self.assertEqual([c for c in gh.calls if "#" in c], [f"{R.PULLS}#{i}" for i in range(1, 13)])  # 1350..351, 350..151
        self.assertEqual({s["prs"][str(n)]["merge_sha"] for n in range(200, 351)}, {SHA_A})
        # найденные так PR остаются только ссылками items.json: разметка «Карта:» и список влитых по ним не расширяются
        self.assertNotIn("199", s["prs"])
        self.assertEqual(min(s["marked"]["B1.2"]), 351)
        self.assertNotIn("merged_at", s["prs"]["350"])

    def test_search_stops_at_the_end_of_the_list(self):
        s, gh = self.run_collect(self.old_pulls(1050), items=[item("B1.1", prs=[7, 5000])])
        self.assertEqual(len([c for c in gh.calls if "#" in c]), 11)
        self.assertEqual([c for c in gh.calls if c.startswith("pulls/")], ["pulls/5000"])  # такого PR в списке нет
        self.assertIn("7", s["prs"])
        self.assertNotIn("5000", s["prs"])

    def test_no_extra_pages_without_need(self):
        lists = lambda gh: [c for c in gh.calls if c.startswith(R.PULLS)]  # noqa: E731
        _, gh = self.run_collect(self.old_pulls(1350), items=[item("B1.1", prs=[1000]), item("B1.2")])
        self.assertEqual(len(lists(gh)), 10)  # все PR уже в списке
        _, gh = self.run_collect(self.old_pulls(150), items=[item("B1.1", prs=[5000]), item("B1.2")])
        self.assertEqual(len(lists(gh)), 2)  # список кончился раньше, дальше искать негде
        with unittest.mock.patch.object(R, "MAX_PULL_PAGES", 11):
            _, gh = self.run_collect(self.old_pulls(1350), items=[item("B1.1", prs=[5]), item("B1.2")])
        self.assertEqual(len(lists(gh)), 11)

    def test_files_of_a_merge_come_from_local_history(self):
        with tempfile.TemporaryDirectory() as tmp:
            def git(*a):
                return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", "-c", "commit.gpgsign=false", *a],
                                      cwd=tmp, check=True, capture_output=True, text=True).stdout.strip()
            git("init", "-q")
            Path(tmp, "a.py").write_text("x = 1\n" * 30, encoding="utf-8")
            git("add", "."), git("commit", "-qm", "1")
            root = git("rev-parse", "HEAD")
            Path(tmp, "app").mkdir()
            git("mv", "a.py", "app/b.py")
            Path(tmp, "файл с пробелом.md").write_text("т", encoding="utf-8")
            git("add", "."), git("commit", "-qm", "2")
            sha, here = git("rev-parse", "HEAD"), os.getcwd()
            os.chdir(tmp)
            try:
                self.assertEqual(sorted(R.git_changed_files(sha)), ["app/b.py", "файл с пробелом.md"])  # новое имя, как в API
                self.assertIsNone(R.git_changed_files(root))  # родителя нет: спросить GitHub
                self.assertIsNone(R.git_changed_files("f" * 40))
                self.assertIsNone(R.git_changed_files("--output=x"))
                self.assertIsNone(R.git_changed_files(None))
            finally:
                os.chdir(here)

    def test_local_files_spare_the_request(self):
        man = {"level": "verified", "evidence": "запуск", "sha": SHA_A}
        gh = FakeGH([pr(331, state="closed", merged_at="2026-12-14T13:00:00Z", sha=SHA_B)])
        gh.commit_dates = {SHA_A: "2026-12-14T08:00:00Z"}
        with unittest.mock.patch.object(R, "fetch_health", lambda url: None), \
                unittest.mock.patch.object(R, "git_changed_files", lambda sha: ["docs/X.md", "app/x.py"] if sha == SHA_B else None):
            s = R.collect(data(item("B1.1", manual=man)), gh, None, "x")
        self.assertEqual(s["unmapped"], [{"number": 331, "merged_at": "2026-12-14T13:00:00Z", "areas": ["app/"]}])
        self.assertNotIn("pulls/331/files", gh.calls)

    def test_unmapped_code_merge_after_verification_is_listed(self):
        man = {"level": "verified", "evidence": "запуск", "sha": SHA_A}
        gh = FakeGH([pr(331, state="closed", merged_at="2026-12-14T13:00:00Z", sha=SHA_B),
                     pr(330, state="closed", merged_at="2026-12-14T12:00:00Z", sha=SHA_B),
                     pr(329, state="closed", merged_at="2026-12-14T11:00:00Z", sha=SHA_B),
                     pr(5, state="closed", merged_at="2026-12-14T10:00:00Z", sha=SHA_B),
                     pr(1, state="closed", merged_at="2026-12-01T00:00:00Z", sha=SHA_B)])
        gh.commit_dates = {SHA_A: "2026-12-14T08:00:00Z"}
        gh.files = {331: ["site/lib/how.mjs", "docs/X.md"], 330: ["docs/ROADMAP.md"], 329: ["app/x.py"], 1: ["app/y.py"]}
        d = data(item("B1.1", prs=[5], manual=man), item("B1.2", prs=[329]))
        orig = R.fetch_health
        R.fetch_health = lambda url: None
        try:
            s = R.collect(d, gh, None, "x")
        finally:
            R.fetch_health = orig
        self.assertEqual(s["unmapped"], [{"number": 331, "merged_at": "2026-12-14T13:00:00Z", "areas": ["site/"]}])
        self.assertIn("#331", R.render(d, s, R.compute(d, s)))

    def test_unmapped_unknown_when_verification_date_unreadable(self):
        man = {"level": "verified", "evidence": "запуск", "sha": SHA_A}
        gh = FakeGH([pr(331, state="closed", merged_at="2026-12-14T13:00:00Z", sha=SHA_B)])
        d = data(item("B1.1", manual=man))
        orig = R.fetch_health
        R.fetch_health = lambda url: None
        try:
            s = R.collect(d, gh, None, "x")
        finally:
            R.fetch_health = orig
        self.assertIsNone(s["unmapped"])
        self.assertIn("Влито вне карты\n\nPR", R.render(d, s, R.compute(d, s)))
        self.assertIn("- нет данных", R.render(d, s, R.compute(d, s)))

    def test_hidden_mark_in_comment_or_code_block_ignored(self):
        body = "<!--\nКарта: B1.1\n-->\n```\nКарта: B1.1\n```\nКарта: B1.2"
        s, _ = self.run_collect([pr(9, body=body)])
        self.assertEqual(s["marked"], {"B1.2": [9]})

    def test_invisible_marks_ignored(self):
        hidden = [
            '[x]: https://e.ru "\nКарта: B1.1\n"',
            '[a](https://e.ru "\nКарта: B1.1\n")',
            '<a title="\nКарта: B1.1\n">a</a>',
            '<?php\nКарта: B1.1\n?>',
            '<![CDATA[\nКарта: B1.1\n]]>',
            '    Карта: B1.1',
            '````\n```\nКарта: B1.1\n````',
            '~~~\nКарта: B1.1\n~~~',
            '`код\nКарта: B1.1\nкод`',
            '![\nКарта: B1.1\n](x.png)',
            '<!--\n```\nКарта: B1.1\n```',
        ]
        for body in hidden:
            self.assertEqual(R.MARK.findall(R.visible_text(body)), [], body)

    def test_visible_mark_survives_unclosed_comment_in_code_and_crlf(self):
        for body in ("Пишем `<!--` в тексте\n\nКарта: B1.1", "```\n<!--\n```\nКарта: B1.1", "Текст\r\nКарта: B1.1\r\n",
                     "<!--\n```\n-->\nКарта: B1.1", "<!-- ` -->\nКарта: B1.1\n`", "``` a`b\nКарта: B1.1",
                     "Пишем <!-- в тексте\n\nКарта: B1.1", "Знак \\` один\nКарта: B1.1\nи \\` второй"):
            self.assertEqual(R.MARK.findall(R.visible_text(body)), ["B1.1"], body)

    def test_long_hostile_body_is_fast(self):
        for body in ("\n" * 65536, "](" * 32768, "<a " * 21000, "` " * 32768, "[x]:" * 16000, "<a x=\"" * 9000, "a<!--" * 13000, "a<?" * 21000, "![" * 32768, "\n<!--" * 13000):
            start = time.monotonic()
            R.MARK.findall(R.visible_text(body))
            self.assertLess(time.monotonic() - start, 5, body[:10])

    def test_underscore_is_escaped_not_dropped(self):
        self.assertEqual(R.clean("GOOGLE_CLIENT_ID"), "GOOGLE\\_CLIENT\\_ID")

    def test_unmapped_with_one_unknown_date_still_lists_found(self):
        a = {"level": "verified", "evidence": "запуск", "sha": SHA_A}
        b = {"level": "verified", "evidence": "запуск", "sha": SHA_B}
        gh = FakeGH([pr(331, state="closed", merged_at="2026-12-14T13:00:00Z", sha="c" * 40)])
        gh.commit_dates = {SHA_A: "2026-12-14T08:00:00Z"}
        gh.files = {331: ["app/x.py"]}
        d = data(item("B1.1", manual=a), item("B1.2", manual=b))
        orig = R.fetch_health
        R.fetch_health = lambda url: None
        try:
            s = R.collect(d, gh, None, "x")
        finally:
            R.fetch_health = orig
        md = R.render(d, s, R.compute(d, s))
        self.assertIn("#331", md)
        self.assertIn(f"дата проверки {SHA_B[:7]} неизвестна", md)

    def test_token_never_sent_to_absolute_url(self):
        with self.assertRaises(ValueError):
            R.GitHub("o/r", "t").get("https://evil.example/x")


if __name__ == "__main__":
    unittest.main()
