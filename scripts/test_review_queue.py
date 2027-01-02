"""Очередь приемки (scripts/review_queue.py): недостающие роли, заявки, кто может взять, гонка двух приемщиков."""
import contextlib
import datetime as dt
import io
import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import pr_review_snapshot as snap
import review_gate as gate
import review_queue as Q

REPO = "example/project"
CONTENT, CONTENT_CHECK = "bogdan0dzuba/ech-content", "Карточки и допуск статей"
HEAD, OLD = "a" * 40, "b" * 40
NOW = dt.datetime(2026, 12, 29, 12, 0, tzinfo=dt.timezone.utc)
ONE, TWO, AUTHOR = "session_11111111", "session_22222222", "session_99999999"


def comment(cid, body, minutes_ago=5, login="bogdan0dzuba"):
    at = (NOW - dt.timedelta(minutes=minutes_ago)).strftime("%Y-%m-%dT%H:%M:%SZ")
    return {"id": cid, "user": {"login": login, "type": "User"}, "author_association": "OWNER", "created_at": at, "body": body}


def verdict(cid, role, session, result="APPROVED", head=HEAD):
    return comment(cid, "Проверка | head %s | роль: «%s» | вердикт: %s\nsession=%s" % (head, role, result, session))


def claim(cid, role, session, minutes_ago=5, head=HEAD, login="bogdan0dzuba"):
    return comment(cid, "Беру приемку | head %s | роль: «%s»\nsession=%s" % (head, role, session), minutes_ago, login)


class World:
    """Поддельный GitHub: PR задаются списком, заявки из --take попадают в комментарии."""

    def __init__(self):
        self.repo, self.checks = REPO, Q.REQUIRED
        self.prs, self.posts, self.before_post, self.lag = {}, [], None, False
        self.reruns, self.rules, self.extra = [], None, []

    def add(self, number, comments=(), pushed="2026-12-29T11:40:00Z", files=("scripts/x.py",), conclusion="success", **pr):
        self.prs[number] = dict(
            pr={"number": number, "title": "PR %d" % number, "head": {"sha": HEAD, "ref": "claude/x"}, "base": {"ref": "main"},
                "draft": False, "mergeable": True, "auto_merge": {"merge_method": "squash"}, "created_at": "2026-12-29T11:00:00Z", "changed_files": len(files),
                "body": "Уровень приемки: легкий\nhttps://claude.ai/code/" + AUTHOR, **pr},
            files=[{"filename": f, "status": "modified"} for f in files],
            commits=[{"sha": HEAD, "parents": [{}], "commit": {"message": "x", "committer": {"date": pushed}}}],
            comments=list(comments), conclusion=conclusion)
        return self

    def __call__(self, args):
        if "POST" in args:
            number = int(args[4].split("/")[4])
            if self.before_post:
                hook, self.before_post = self.before_post, None
                hook(number)
            cid = 1000 + len(self.posts)
            self.posts.append(number)
            if not self.lag:
                self.prs[number]["comments"].append(comment(cid, args[-1][len("body="):], 0))
            return json.dumps({"id": cid})
        path = args[6][len("repos/%s/" % self.repo):]
        if "page=1" not in args and any(a.startswith("page=") for a in args):
            return json.dumps([])
        if path == "pulls":
            return json.dumps([{"number": n} for n in self.prs])
        parts = path.split("/")
        if parts[0] == "rules" and self.rules:
            return json.dumps([{"type": "required_status_checks", "parameters": {
                "required_status_checks": [{"context": n} for n in self.rules]}}])
        if parts[0] == "commits":
            state = {p["conclusion"] for p in self.prs.values()}.pop()
            return json.dumps({"check_runs": [] if state == "нет" else [
                {"id": 10, "name": n, "head_sha": HEAD, "status": "completed" if state else "in_progress", "conclusion": state}
                for n in self.checks] + self.reruns + self.extra}
                              if parts[2] == "check-runs" else {"statuses": []})
        if parts[0] in ("pulls", "issues"):
            return json.dumps(self.prs[int(parts[1])][parts[2] if len(parts) > 2 else "pr"])
        raise gate.ApiError("404 " + path)

    def items(self):
        return {i.number: i for i in Q.read_queue(snap.ReadOnlyApi(self.repo, self), NOW)}

    def take(self, role, session):
        api = snap.ReadOnlyApi(self.repo, self)
        return Q.take(api, Q.read_queue(api, NOW), role, session, lambda: NOW)


class OwnCache(unittest.TestCase):
    """Память ответов у каждого теста своя: настоящий файл приемщика тесты не трогают."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        patch = mock.patch.object(Q, "CACHE", Path(folder.name) / "нет" / "queue.json")
        patch.start()
        self.addCleanup(patch.stop)


class Memory(OwnCache):
    ASK = ["gh", "api", "-X", "GET", "repos/%s/pulls" % REPO]

    def setUp(self):
        super().setUp()
        self.body, self.asked, self.code = '[{"n": 1}]', [], 0
        patch = mock.patch.object(Q.subprocess, "run", self.github)
        patch.start()
        self.addCleanup(patch.stop)

    def github(self, args, **kw):
        tag, self.asked = '"%s"' % hash(self.body), [*self.asked, args]
        if self.code:
            return subprocess.CompletedProcess(args, 1, "HTTP/1.1 %d X\r\n\r\n{}" % self.code, "gh: API rate limit exceeded")
        if "If-None-Match: " + tag in args:
            return subprocess.CompletedProcess(args, 1, "HTTP/1.1 304 Not Modified\nEtag: %s\r\n\r\n" % tag, "gh: HTTP 304")
        return subprocess.CompletedProcess(args, 0, ("HTTP/1.1 200 OK\nEtag: %s\r\n\r\n" % tag if "-i" in args else "") + self.body, "")

    def told(self):
        """Назвал ли последний запрос прежний ETag."""
        return any(a.startswith("If-None-Match") for a in self.asked[-1])

    def test_unchanged_answer_comes_from_memory_and_changed_from_github(self):
        m = Q.Remembered()
        self.assertEqual((m(self.ASK), self.told()), (self.body, False))
        self.assertEqual((m(self.ASK), self.told()), (self.body, True))
        self.body = '[{"n": 2}]'
        self.assertEqual((m(self.ASK), self.told()), ('[{"n": 2}]', True))
        self.assertEqual(m(self.ASK), '[{"n": 2}]')
        self.assertFalse(m([*self.ASK, "-f", "page=2"]) and self.told())  # другой запрос, другая память
        self.assertEqual(len(self.asked), 5)  # GitHub спрошен каждый раз

    def test_memory_outlives_the_command_and_drops_the_unused(self):
        first, other = Q.Remembered(), [*self.ASK, "-f", "page=2"]
        first(self.ASK), first(other), first.save(complete=True)
        second = Q.Remembered()
        self.assertEqual((second(self.ASK), self.told()), (self.body, True))
        second.save(complete=True)
        third = Q.Remembered()
        self.assertEqual((third(self.ASK), self.told()), (self.body, True))  # ответ 304 тоже остается в памяти
        third(other)
        self.assertFalse(self.told())
        self.assertEqual([f.name for f in Q.CACHE.parent.iterdir()], [Q.CACHE.name])

    def test_broken_file_means_full_reading(self):
        Q.CACHE.parent.mkdir()
        for text in ("{", "[]", "", "[1, 2]", '{"a": 1}', '{"a": ["t"]}'):
            Q.CACHE.write_text(text, encoding="utf-8")
            with self.subTest(text):
                self.assertEqual((Q.Remembered()(self.ASK), self.told()), (self.body, False))
        with mock.patch.object(Q, "CACHE", Path("/dev/null/нельзя")):
            Q.Remembered().save(complete=True)

    def test_interrupted_round_keeps_the_former_answers(self):
        first, other = Q.Remembered(), [*self.ASK, "-f", "page=2"]
        first(self.ASK), first.save(complete=True)
        second = Q.Remembered()
        second(other), second.save(complete=False)
        third = Q.Remembered()
        for ask in (self.ASK, other):
            self.assertEqual((third(ask), self.told()), (self.body, True))

    def test_torn_answer_is_not_remembered(self):
        self.body, m = '[{"n": ', Q.Remembered()
        m(self.ASK), m(self.ASK)
        self.assertFalse(self.told())

    def test_failure_is_not_an_answer(self):
        m = Q.Remembered()
        m(self.ASK)
        self.code = 403
        with self.assertRaisesRegex(gate.ApiError, "rate limit"):
            m(self.ASK)

    def test_claim_is_sent_as_is(self):
        post, m = ["gh", "api", "-X", "POST", "repos/x/issues/1/comments", "-f", "body=x"], Q.Remembered()
        self.assertEqual(m(post), self.body)
        self.assertEqual((self.asked, m.used), ([post], {}))


class Queue(OwnCache):
    def test_missing_roles_follow_the_gate(self):
        w = World().add(1).add(2, [verdict(1, "сломай", ONE)]).add(3, [verdict(1, "сломай", ONE), verdict(2, "документы", TWO)])
        w.add(4, [verdict(1, "сломай", ONE, head=OLD)]).add(5, files=("docs/STATUS.md",))
        w.add(6, [verdict(1, "сломай", ONE)], files=("docs/STATUS.md",)).add(7, [verdict(1, "сломай", ONE, "INCOMPLETE")])
        need = {n: i.need for n, i in w.items().items()}
        both = ["сломай", "документы"]
        self.assertEqual(need, {1: both, 2: ["документы"], 3: [], 4: both, 5: ["документы"], 6: [], 7: both})

    def test_author_turn_is_not_offered(self):
        for name, w in {"отказ": World().add(1, [verdict(1, "сломай", ONE, "CHANGES REQUESTED")]),
                        "черновик": World().add(1, draft=True), "конфликт": World().add(1, mergeable=False),
                        "красные": World().add(1, conclusion="failure")}.items():
            with self.subTest(name):
                self.assertIn(name, w.items()[1].author)
                self.assertIsNone(w.take("документы", TWO))
                self.assertEqual(w.posts, [])

    def test_claim_holds_role_until_expiry_or_new_head(self):
        cases = {"живая": (claim(1, "сломай", ONE), True), "старая": (claim(1, "сломай", ONE, Q.CLAIM_MINUTES), False),
                 "другой head": (claim(1, "сломай", ONE, head=OLD), False),
                 "чужой автор": (claim(1, "сломай", ONE, login="someone"), False),
                 "без сессии": (comment(1, "Беру приемку | head %s | роль: «сломай»" % HEAD), False)}
        for name, (c, held) in cases.items():
            with self.subTest(name):
                item = World().add(1, [c]).items()[1]
                self.assertEqual("сломай" in item.claims, held)
                self.assertIn("документы", item.free())

    def test_claim_is_not_a_verdict(self):
        self.assertIsNone(gate.parse_verdict(claim(1, "сломай", ONE)))
        calc = gate.Gate(None, World().add(1).prs[1]["pr"], [], [], [claim(1, "сломай", ONE)])
        self.assertEqual((calc.verdicts, calc.notes), ([], []))

    def test_take_oldest_and_own_rechecks_first(self):
        w = World().add(1, pushed="2026-12-29T11:50:00Z").add(2, pushed="2026-12-29T11:20:00Z")
        self.assertEqual(w.take("сломай", ONE).number, 2)
        self.assertEqual(w.take("сломай", TWO).number, 1)
        self.assertIsNone(w.take("сломай", "session_33333333"))
        w = World().add(1, [verdict(1, "сломай", ONE, "CHANGES REQUESTED", OLD)], "2026-12-29T11:50:00Z")
        w.add(2, pushed="2026-12-29T11:20:00Z")
        self.assertEqual(w.take("сломай", ONE).number, 1)

    def test_author_and_other_role_cannot_take(self):
        self.assertIsNone(World().add(1).take("сломай", AUTHOR))
        self.assertIsNone(World().add(1, [verdict(1, "документы", ONE)]).take("сломай", ONE))
        self.assertIsNone(World().add(1, [verdict(1, "документы", ONE, head=OLD)]).take("сломай", ONE))
        self.assertIsNone(World().add(1, [claim(1, "документы", ONE)]).take("сломай", ONE))
        self.assertEqual(World().add(1, [verdict(1, "документы", ONE)]).take("сломай", TWO).number, 1)

    def test_repeat_returns_the_same_pr(self):
        w = World().add(1, pushed="2026-12-29T11:20:00Z").add(2)
        self.assertEqual([w.take("сломай", ONE).number for _ in range(2)], [1, 1])
        self.assertEqual(w.posts, [1])
        w.prs[1]["comments"].append(verdict(2000, "сломай", ONE))
        self.assertEqual(w.take("сломай", ONE).number, 2)

    def test_two_reviewers_at_once_first_comment_wins(self):
        w = World().add(1, pushed="2026-12-29T11:20:00Z").add(2)
        w.before_post = lambda n: w.prs[n]["comments"].append(claim(500, "сломай", TWO, 0))
        self.assertEqual(w.take("сломай", ONE).number, 2)
        self.assertEqual(w.posts, [1, 2])

    def test_verdict_that_came_first_beats_the_claim(self):
        w = World().add(1, pushed="2026-12-29T11:20:00Z").add(2)
        w.before_post = lambda n: w.prs[n]["comments"].append(verdict(500, "сломай", TWO))
        self.assertEqual(w.take("сломай", ONE).number, 2)

    def test_unreadable_pr_is_named_not_hidden(self):
        w = World().add(1).add(2)
        del w.prs[2]["files"]
        text = Q.render(list(w.items().values()), NOW)
        self.assertIn("Не прочитаны", text)
        self.assertIn("#2", text)
        self.assertEqual(w.take("сломай", ONE).number, 1)

    def test_needed_reviewers_and_render(self):
        self.assertEqual([Q.reviewers_needed(n) for n in (0, 1, 3, 4, 9)], [0, 1, 1, 2, 3])
        w = World()
        for n in range(1, 5):
            w.add(n, [claim(1, "сломай", ONE)] if n == 1 else [])
        text = Q.render(list(w.items().values()), NOW)
        self.assertIn("«сломай»: ждут 4, из них свободны 3; приемщиков нужно 2", text)
        self.assertIn("#2 20 мин, уровень «полный», свободен", text)

    def running(self, *extra):
        """PR 1: обязательной проверки «новая» еще нет, идет часть другого задания. Так GitHub показывает задание, которое ждет другие."""
        w = World().add(1)
        w.rules = ["check", "новая"]
        w.extra = [{"id": 20 + i, "name": name, "head_sha": HEAD, "status": "completed" if state else "in_progress", "conclusion": state}
                   for i, (name, state) in enumerate([("backend: часть 1 из 8", None), *extra])]
        return w

    def test_running_checks_do_not_hold_the_reviewer(self):
        for name, w in {"все идут": World().add(1, conclusion=None), "часть идет": self.running(),
                        "часть пропущена": self.running(("backend: типы", "skipped"))}.items():
            with self.subTest(name):
                item = w.items()[1]
                self.assertEqual((item.running, item.waits, item.author), (True, "", ""))
                text = Q.render([item], NOW)
                self.assertIn("приемщиков нужно 1", text)
                self.assertIn("свободен, проверки идут", text)
                self.assertEqual(w.take("сломай", ONE).number, 1)
        self.assertNotIn("проверки идут", Q.render(list(World().add(1).items().values()), NOW))

    def test_early_red_or_cancelled_part_holds_the_running_pr(self):
        for state in ("failure", "timed_out", "cancelled"):
            with self.subTest(state):
                w = self.running(("backend: часть 2 из 8", state))
                self.assertIn("новая", w.items()[1].waits)
                self.assertIsNone(w.take("сломай", ONE))
                self.assertEqual(w.posts, [])

    def test_optional_check_does_not_make_the_pr_running(self):
        w = self.running()
        w.rules = ["check"]
        self.assertEqual((w.items()[1].running, w.items()[1].waits), (False, ""))

    def test_red_check_ends_the_waiting_at_once(self):
        w = World().add(1, conclusion="failure")
        w.rules = ["check", "новая"]
        self.assertEqual(Q.checks_line(snap.ReadOnlyApi(REPO, w), 1)[1], False)

    def test_new_head_during_the_claim_drops_it(self):
        w = World().add(1)

        def push(n):
            w.prs[n]["pr"]["head"]["sha"] = OLD
            w.prs[n]["commits"][0]["sha"] = OLD
        w.before_post = push
        self.assertIsNone(w.take("сломай", ONE))

    def test_accepted_pr_with_running_checks_needs_no_reviewer(self):
        w = World().add(1, [verdict(1, "сломай", ONE), verdict(2, "документы", TWO)], conclusion=None)
        self.assertEqual((w.items()[1].running, w.items()[1].waits[:9]), (False, "проверки:"))

    def test_green_pr_goes_before_older_running_one(self):
        made = dt.datetime(2026, 12, 29, 11, tzinfo=dt.timezone.utc)
        old = Q.Item(1, "x", HEAD, "полный", made, ["сломай"], running=True, by_role={"сломай": {ONE.lower()}})
        new = Q.Item(2, "x", HEAD, "полный", made + dt.timedelta(minutes=30), ["сломай"])
        with mock.patch.object(Q, "post_claim", side_effect=lambda _, number, body: posts.append(number) or number), \
                mock.patch.object(Q, "read_item", side_effect=lambda _, number, now: Q.Item(
                    number, "x", need=["сломай"], comments={number}, claims={"сломай": Q.Claim(number, "сломай", ONE, NOW)})):
            posts = []
            self.assertEqual(Q.take(None, [old, new], "сломай", ONE, lambda: NOW).number, 2)
            self.assertEqual(Q.take(None, [old], "сломай", ONE, lambda: NOW).number, 1)
        self.assertEqual(posts, [2, 1])

    def test_claimed_pr_stays_while_checks_change_and_goes_back_when_red(self):
        w = World().add(1, conclusion=None).add(2, conclusion=None)
        self.assertEqual(w.take("сломай", ONE).number, 1)
        for state, number in (("нет", 1), ("success", 1), ("failure", None)):  # «нет»: одно задание кончилось, другое не началось
            with self.subTest(state):
                for pr in w.prs.values():
                    pr["conclusion"] = state
                self.assertEqual(getattr(w.take("сломай", ONE), "number", None), number)
        self.assertEqual(w.posts, [1])

    def test_claimed_pr_is_dropped_when_checks_are_cancelled(self):
        w = self.running(("backend: типы", "cancelled"))
        w.prs[1]["comments"].append(claim(1, "сломай", ONE))
        self.assertIsNone(w.take("сломай", ONE))
        w = World().add(1, conclusion=None)
        w.before_post = lambda n: w.prs[n].update(conclusion="cancelled")
        self.assertIsNone(w.take("сломай", ONE))

    def test_optional_red_check_does_not_hold_a_green_pr(self):
        w = World().add(1)
        w.extra = [{"id": 30, "name": "Проверка документов", "head_sha": HEAD, "status": "completed", "conclusion": "failure"}]
        self.assertEqual(w.take("сломай", ONE).number, 1)
        self.assertEqual(w.take("сломай", ONE).number, 1)

    def test_checks_that_stop_during_the_claim_do_not_scatter_claims(self):
        w = World().add(1, conclusion=None).add(2, conclusion=None)
        w.before_post = lambda n: [pr.update(conclusion="нет") for pr in w.prs.values()]
        self.assertEqual(w.take("сломай", ONE).number, 1)
        self.assertEqual(w.posts, [1])

    def test_checks_command_waits_for_the_end(self):
        step = Q.WAIT_STEP
        for states, wait, slept, line in (
                (["success"], "9", 0, "проверки зеленые"), ([None, "нет", "success"], "9", 2, "проверки зеленые"),
                ([None, "failure"], "9", 1, "проверки красные: backend"), (["cancelled"], "9", 0, "не закончены: backend"),
                ([None, "cancelled"], "9", 1, "уже упало или отменено: backend"), ([None] * 9, "4", 2, "не закончены: backend"),
                ([None], "0", 0, "не закончены: backend")):
            with self.subTest(states=states, wait=wait):
                w, out, clock, naps = World().add(1, conclusion=states[0]), io.StringIO(), [0.0], []

                def nap(sec, w=w, clock=clock, naps=naps, states=states):
                    naps.append(sec)
                    clock[0] += sec
                    w.prs[1]["conclusion"] = states[len(naps)]
                with mock.patch.object(Q.snapshot, "ReadOnlyApi", return_value=snap.ReadOnlyApi(REPO, w)), \
                        mock.patch.object(Q, "time", mock.Mock(sleep=nap, monotonic=lambda clock=clock: clock[0])), \
                        contextlib.redirect_stdout(out):
                    self.assertEqual(Q.main(["--checks", "1", "--wait", wait]), 0)
                self.assertEqual(naps, [step] * slept)
                self.assertIn(line, out.getvalue())
                self.assertEqual("упало" in out.getvalue(), states[-1] in ("cancelled",))
                self.assertNotIn("head сменился", out.getvalue())
                self.assertIn("#1 head " + HEAD, out.getvalue())
                self.assertEqual(w.posts, [])

    def test_checks_command_reports_a_new_head_during_the_wait(self):
        out, naps, clock = io.StringIO(), [], [0.0]
        lines = [("#1 head %s, обязательные проверки не закончены: backend" % sha, True) for sha in (HEAD, "f" * 40)]

        def nap(sec):
            naps.append(sec)
            clock[0] += sec
        with mock.patch.object(Q, "checks_line", side_effect=lines), \
                mock.patch.object(Q, "time", mock.Mock(sleep=nap, monotonic=lambda: clock[0])), contextlib.redirect_stdout(out):
            self.assertEqual(Q.main(["--checks", "1", "--wait", "9"]), 0)
        self.assertEqual(len(naps), 1)  # новый head: не ждет дальше, сразу говорит
        self.assertIn("head сменился (был %s)" % HEAD, out.getvalue())

    def test_reviewer_is_told_that_checks_are_running(self):
        for state, told in ((None, True), ("нет", True), ("success", False)):
            with self.subTest(state):
                w, out = World().add(1, [claim(1, "сломай", ONE)], conclusion=state), io.StringIO()
                with mock.patch.object(Q.snapshot, "ReadOnlyApi", return_value=snap.ReadOnlyApi(REPO, w)), \
                        contextlib.redirect_stdout(out), mock.patch.object(Q, "CLAIM_MINUTES", 10 ** 9):
                    self.assertEqual(Q.main(["--take", "сломай", "--session", ONE]), 0)
                self.assertEqual("--checks 1 --wait 9" in out.getvalue(), told)

    def test_unfinished_checks_wait_without_reviewer(self):
        for state in ("нет", "cancelled"):
            with self.subTest(state):
                w = World().add(1, conclusion=state)
                self.assertIn("backend", w.items()[1].waits)
                self.assertIn("приемщиков нужно 0", Q.render(list(w.items().values()), NOW))
                self.assertIsNone(w.take("сломай", ONE))
                self.assertEqual(w.posts, [])

    def test_last_run_of_a_check_decides(self):
        run = {"name": "check", "head_sha": HEAD, "status": "completed"}
        for first, last, need in (("failure", "success", 1), ("success", "failure", 0)):
            for order in (1, -1):  # порядок в ответе GitHub не важен
                with self.subTest(last=last, order=order):
                    w = World().add(1)
                    w.reruns = [{**run, "id": 11, "conclusion": first}, {**run, "id": 12, "conclusion": last}][::order]
                    item = w.items()[1]
                    self.assertEqual((bool(item.author), bool(w.take("сломай", ONE))), (not need, bool(need)))

    def test_required_checks_come_from_main_rules(self):
        w = World().add(1)
        w.rules = ["backend", "новая", "Приемка"]
        self.assertEqual(w.items()[1].waits, "проверки: новая")

    def test_articles_repo_has_its_own_check(self):
        for checks, need in (((CONTENT_CHECK,), True), (Q.REQUIRED, False)):
            with self.subTest(checks):
                w = World().add(1)
                w.repo, w.checks = CONTENT, checks
                self.assertEqual(w.items()[1].waits, "" if need else "проверки: " + CONTENT_CHECK)
                self.assertEqual(bool(w.take("документы", ONE)), need)
        w = World().add(1)  # в ech эта проверка обязательные не заменяет
        w.checks = (CONTENT_CHECK,)
        self.assertIn("backend", w.items()[1].waits)

    def test_accepted_articles_repo_pr_waits_for_its_author(self):
        for repo, text in ((CONTENT, "сливает автор"), (REPO, "узнать у автора")):
            with self.subTest(repo):
                w = World().add(1, [verdict(2, "документы", ONE), verdict(3, "сломай", TWO)], auto_merge=None)
                w.repo, w.checks = repo, (CONTENT_CHECK,) if repo == CONTENT else Q.REQUIRED
                self.assertIn(text, w.items()[1].waits)

    def test_articles_queue_reviews_its_own_branches(self):
        for ref, repo, ours in (("gen/a/2027-01-02-1", CONTENT, False), ("topics/a/2027-01-02", CONTENT, False),
                                ("improve/a/2027-01-02", CONTENT, False), ("seeds/a/2027-01-02", CONTENT, False),
                                ("rejected/gen/a/1", CONTENT, False), ("claude/gen/x", CONTENT, True),
                                ("plan/a/2027-01-02", CONTENT, True), ("gen/a/2027-01-02-1", REPO, True)):
            with self.subTest(ref=ref, repo=repo):
                w = World().add(1, head={"sha": HEAD, "ref": ref})
                w.repo, w.checks = repo, (CONTENT_CHECK,) if repo == CONTENT else Q.REQUIRED
                text = Q.render(list(w.items().values()), NOW)
                self.assertEqual("#1 ветка очереди статей" in text, not ours)
                self.assertEqual(bool(w.take("документы", ONE)), ours)
                self.assertEqual(w.posts, [1] if ours else [])

    def test_incomplete_frees_the_role_for_another_session(self):
        w = World().add(1, [claim(1, "сломай", ONE), verdict(2, "сломай", ONE, "INCOMPLETE")])
        self.assertIsNone(w.take("сломай", ONE))
        self.assertEqual(w.posts, [])
        self.assertEqual(w.take("сломай", TWO).number, 1)
        self.assertEqual(World().add(1, [verdict(2, "сломай", ONE, "INCOMPLETE", OLD)]).take("сломай", ONE).number, 1)

    def test_own_claim_is_not_returned_when_author_must_act(self):
        for change in ({"mergeable": False}, {"draft": True}):
            with self.subTest(change):
                self.assertIsNone(World().add(1, [claim(1, "сломай", ONE)], **change).take("сломай", ONE))

    def test_change_during_the_claim_gives_the_turn_back(self):
        for change in ({"mergeable": False}, "refusal"):
            with self.subTest(change):
                w = World().add(1)

                def hook(n, change=change):
                    if change == "refusal":
                        w.prs[n]["comments"].append(verdict(500, "документы", TWO, "CHANGES REQUESTED"))
                    else:
                        w.prs[n]["pr"].update(change)
                w.before_post = hook
                self.assertIsNone(w.take("сломай", ONE))

    def test_medium_level_is_one_review(self):
        body = "Уровень приемки: средний\nhttps://claude.ai/code/" + AUTHOR
        w = World().add(1, files=("web/src/screens/Plan.tsx",), body=body)
        item = w.items()[1]
        self.assertEqual((item.level, item.need), ("средний", ["документы"]))
        self.assertIsNone(w.take("сломай", ONE))
        w.prs[1]["comments"].append(verdict(1, "документы", ONE))
        self.assertEqual(w.take("сломай", ONE).number, 1)

    def test_roles_present_but_gate_not_green_is_shown(self):
        item = World().add(1, [verdict(1, "сломай", ONE), verdict(2, "документы", ONE)]).items()[1]
        self.assertEqual(item.need, [])
        self.assertIn("двух разных сессий", item.waits)
        self.assertIn("#1 роли есть", Q.render([item], NOW))
        self.assertEqual(World().add(1, [verdict(1, "сломай", ONE), verdict(2, "документы", TWO)]).items()[1].waits, "")

    def test_not_full_skips_full_level(self):
        for files, lines in ((("scripts/x.py",), "нет"), (("docs/STATUS.md",), "Взят #1")):
            with self.subTest(files):
                w, out = World().add(1, files=files), io.StringIO()
                api = snap.ReadOnlyApi(REPO, w)
                with mock.patch.object(Q.snapshot, "ReadOnlyApi", return_value=api), contextlib.redirect_stdout(out), \
                        mock.patch.object(Q, "CLAIM_MINUTES", 10 ** 9):
                    self.assertEqual(Q.main(["--take", "документы", "--session", ONE, "--not-full"]), 0)
                self.assertIn(lines, out.getvalue())

    def test_wait_takes_the_pr_that_appears(self):
        for wait, slept, line in (("0", [], "Свободных PR"), ("9", [Q.WAIT_STEP] * 2, "Взят #2"), ("3", [Q.WAIT_STEP], "Свободных PR")):
            with self.subTest(wait):
                w, out, clock, naps = World().add(1, draft=True), io.StringIO(), [0.0], []

                def nap(sec, w=w, clock=clock, naps=naps):
                    naps.append(sec)
                    clock[0] += sec
                    if len(naps) == 2:
                        w.add(2)
                with mock.patch.object(Q.snapshot, "ReadOnlyApi", return_value=snap.ReadOnlyApi(REPO, w)), \
                        mock.patch.object(Q, "time", mock.Mock(sleep=nap, monotonic=lambda clock=clock: clock[0])), \
                        mock.patch.object(Q, "CLAIM_MINUTES", 10 ** 9), contextlib.redirect_stdout(out):
                    Q.main(["--take", "сломай", "--session", ONE, "--wait", wait])
                self.assertEqual(naps, slept)
                self.assertIn(line, out.getvalue())

    def test_one_failure_does_not_stop_waiting(self):
        got = Q.Item(5, "x", HEAD, "полный")
        for wait, steps, code in (("9", [gate.ApiError("502"), got], 0), ("0", [gate.ApiError("502")], 2),
                                  ("9", [Q.subprocess.TimeoutExpired("gh", 1), got], 0)):
            with self.subTest(wait=wait, steps=steps), mock.patch.object(Q, "read_queue", return_value=[]), \
                    mock.patch.object(Q, "take", side_effect=steps), mock.patch.object(Q.time, "sleep"), \
                    contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(Q.main(["--take", "сломай", "--session", ONE, "--wait", wait]), code)

    def test_accepted_pr_without_auto_merge_is_shown(self):
        done = [verdict(1, "сломай", ONE), verdict(2, "документы", TWO)]
        self.assertIn("автослияние выключено", World().add(1, done, auto_merge=None).items()[1].waits)
        self.assertEqual(World().add(1, done).items()[1].waits, "")
        self.assertEqual(World().add(1, auto_merge=None).items()[1].waits, "")  # приемщик ему еще нужен
        self.assertIn("узнать у автора", World().add(1, done, auto_merge=None).items()[1].waits)
        with mock.patch.object(gate.Gate, "stale_migrations", return_value=None):  # такому PR автослияние включает координатор
            waits = World().add(1, done, auto_merge=None, files=("scripts/x.py", "app/migrations/versions/0200_x.py")).items()[1].waits
        self.assertIn("автослияние включает координатор", waits)
        self.assertNotIn("узнать у автора", waits)

    def test_empty_answer_names_unread_pr(self):
        w, out = World().add(1).add(2, [verdict(1, "документы", ONE)], files=("docs/STATUS.md",)), io.StringIO()  # второй прочитан и принят
        del w.prs[1]["files"]
        with mock.patch.object(Q.snapshot, "ReadOnlyApi", return_value=snap.ReadOnlyApi(REPO, w)), contextlib.redirect_stdout(out):
            self.assertEqual(Q.main(["--take", "сломай", "--session", ONE, "--not-full"]), 0)
        self.assertIn("#1 не прочитан", out.getvalue())
        self.assertNotIn("#2", out.getvalue())

    def test_spent_limit_is_named_instead_of_no_free_pr(self):
        w, out, err = World().add(1).add(2), io.StringIO(), io.StringIO()
        saved = mock.patch.object(Q.Remembered, "save", autospec=True).start()
        self.addCleanup(mock.patch.stopall)

        def github(args):
            if args[6].endswith("/files"):
                raise gate.ApiError("gh api: код 1: gh: API rate limit exceeded for user ID 1")
            return w(args)
        with mock.patch.object(Q.snapshot, "ReadOnlyApi", return_value=snap.ReadOnlyApi(REPO, github)), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            self.assertEqual(Q.main(["--take", "сломай", "--session", ONE]), 2)
        self.assertIn("rate limit", err.getvalue())
        saved.assert_called_once_with(mock.ANY, complete=False)  # прочитанное до сбоя второй раз не покупаем
        self.assertEqual(out.getvalue(), "")

    def test_command_remembers_between_runs(self):
        with mock.patch.object(Q, "read_queue", side_effect=lambda api, now: api.runner.used.update(a=["t", "b"]) or []), \
                contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(Q.main([]), 0)
        self.assertEqual(Q.Remembered().known, {"a": ["t", "b"]})

    def test_late_comment_list_does_not_scatter_claims(self):
        w = World().add(1).add(2)
        w.lag = True
        with mock.patch.object(Q.time, "sleep"), self.assertRaises(gate.ApiError):
            w.take("сломай", ONE)
        self.assertEqual(w.posts, [1])

    def test_plain_run_only_reads(self):
        w = World().add(1)
        w.items()
        self.assertEqual(w.posts, [])


if __name__ == "__main__":
    unittest.main()
