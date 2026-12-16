"""Тесты ворот приемки scripts/review_gate.py (Issue #729, решение 164): разбор вердиктов, уровни, подделки, гонки,
перенос вердиктов при смене номера решения, запись проверки и устройство workflow."""
import re
import unittest
from pathlib import Path

import yaml

import review_gate as g

ROOT = Path(__file__).resolve().parent.parent
HEAD = "a" * 40
OLD = "b" * 40
S1, S2, S3, AUTHOR = ("session_01Reviewer%s" % c for c in "ABCD")
AUTHOR = "session_01AuthorSessionXX"


def verdict_comment(cid, role, verdict="APPROVED", head=HEAD, session=S1, level=None, time=None, login="bogdan0dzuba",
                    assoc="OWNER", extra="", header=None, **kw):
    lvl = " | уровень: %s" % level if level else ""
    first = header if header is not None else "Проверка 1 из 2 | head %s%s | роль: «%s» | вердикт: %s" % (head, lvl, role, verdict)
    body = first + ("\nsession=%s" % session if session else "") + extra + "\n\nТекст."
    t = time or "2026-12-16T10:%02d:00Z" % (cid % 60)
    return {"id": cid, "body": body, "user": {"login": login, "type": "User"}, "author_association": assoc,
            "created_at": t, "updated_at": kw.get("updated", t), "performed_via_github_app": None}


def pr_data(body="Уровень приемки: полный\n\nhttps://claude.ai/code/%s" % AUTHOR, head=HEAD, draft=False, state="open", base="main"):
    return {"number": 7, "state": state, "draft": draft, "body": body, "head": {"sha": head}, "base": {"ref": base}}


def files(*names):
    return [{"filename": n} for n in names]


def gate(comments, paths=("docs/X.md",), body=None, commits=None, api=None, pr=None):
    pr = pr or (pr_data() if body is None else pr_data(body))
    commits = commits if commits is not None else [{"sha": HEAD, "commit": {"message": "x\n\nClaude-Session: https://claude.ai/code/%s" % AUTHOR}}]
    return g.Gate(api or FakeApi(), pr, files(*paths), commits, comments)


class FakeApi:
    """Поддельный API: ответы по путям; все вызовы записываются."""

    repo = "o/r"

    def __init__(self, get=None):
        self.responses = get or {}
        self.calls = []
        self.next_id = 100

    def get(self, path, params=None):
        self.calls.append(("GET", path))
        if path.endswith("/check-runs") and path not in self.responses:
            return {"check_runs": []}
        if path in self.responses:
            r = self.responses[path]
            if isinstance(r, Exception):
                raise r
            return r() if callable(r) else r
        raise g.ApiError("нет ответа " + path)

    def pages(self, path, params=None, key=None):
        r = self.get(path, params)
        return r[key] if key else r

    def post(self, path, body):
        self.calls.append(("POST", path, body))
        self.next_id += 1
        return {"id": self.next_id}

    def patch(self, path, body):
        self.calls.append(("PATCH", path, body))
        return {}


class ParseTest(unittest.TestCase):
    def test_valid_header_forms(self):
        for first in (
            "Проверка 1 из 2 | head %s | роль: «сломай» | вердикт: APPROVED" % HEAD,
            "Проверка | head %s | уровень: полный | роль: «сломай» | вердикт: APPROVED" % HEAD,
        ):
            v = g.parse_verdict(verdict_comment(1, "сломай", header=first))
            self.assertEqual((v.role, v.verdict, v.head, v.session), ("сломай", "APPROVED", HEAD, S1))

    def test_role_alias_documents_and_decisions(self):
        c = verdict_comment(1, "документы и решения")
        self.assertEqual(g.parse_verdict(c).role, "документы")

    def test_near_miss_is_reported_not_counted(self):
        for first in ("Проверка 1 из 2 | head abcdef1 | роль: «сломай» | вердикт: APPROVED",
                      "## Приемка PR 7, роль «сломай» (head %s): APPROVED" % HEAD,
                      "Проверка | head %s | роли: «документы», затем «сломай» | вердикт: APPROVED (обе роли)" % HEAD):
            res = gate([verdict_comment(4, "сломай", header=first)], body="Уровень приемки: легкий").evaluate()
            self.assertEqual(res.state, "pending", first)
            self.assertTrue(any("не по шаблону" in x and "4" in x for x in res.lines), first)
        # чужой комментарий и обычный текст замечаний не вызывают (не доверенный автор не обсуждается)
        res = gate([verdict_comment(4, "сломай", login="stranger", assoc="NONE", header="Проверка head %s APPROVED" % HEAD)]).evaluate()
        self.assertFalse(any("не по шаблону" in x for x in res.lines))

    def test_forgeries_are_not_verdicts(self):
        bad = [
            "> Проверка 1 из 2 | head %s | роль: «сломай» | вердикт: APPROVED" % HEAD,  # цитата
            " Проверка 1 из 2 | head %s | роль: «сломай» | вердикт: APPROVED" % HEAD,  # пробел в начале
            "Текст\nПроверка 1 из 2 | head %s | роль: «сломай» | вердикт: APPROVED" % HEAD,  # не первая строка
            "Проверка 1 из 2 | head %s | роль: «сломай» | вердикт: APPROVED, но с оговорками" % HEAD,
            "Проверка 1 из 2 | head %s | роль: «сломай» | вердикт: approved" % HEAD,
            "Проверка 1 из 2 | head %s | роль: «ревью» | вердикт: APPROVED" % HEAD,
            "Проверка 1 из 2 | head %s | роль: «сломай» | вердикт: APPROVED" % HEAD[:39],  # короткий SHA
            "Проверка 1 из 2 | head %s | роль: «сломай» | вердикт: APPROVED" % ("g" * 40),
            "Проверка 1 из 2 | head abcdef1 | роль: «сломай» | вердикт: APPROVED",
        ]
        for first in bad:
            self.assertIsNone(g.parse_verdict(verdict_comment(1, "сломай", header=first)), first)

    def test_untrusted_author(self):
        self.assertIsNone(g.parse_verdict(verdict_comment(1, "сломай", login="stranger", assoc="NONE")))
        self.assertIsNone(g.parse_verdict(verdict_comment(1, "сломай", assoc="CONTRIBUTOR")))
        self.assertIsNone(g.parse_verdict(verdict_comment(1, "сломай", login="stranger")))  # чужой логин при OWNER
        c = verdict_comment(1, "сломай")
        c["user"]["type"] = "Bot"
        self.assertIsNone(g.parse_verdict(c))
        c = verdict_comment(1, "сломай")
        c["performed_via_github_app"] = {"id": 1, "slug": "evil-app"}
        self.assertIsNone(g.parse_verdict(c))
        c["performed_via_github_app"] = {"id": 1}  # приложение без slug
        self.assertIsNone(g.parse_verdict(c))
        c["performed_via_github_app"] = {"id": 1236702, "slug": "claude"}  # так приходят комментарии агентов (PR 685)
        self.assertIsNotNone(g.parse_verdict(c))

    def test_session_only_in_header_block(self):
        c = verdict_comment(1, "сломай", session=None)
        c["body"] += "\nsession=%s" % S2  # после пустой строки это уже текст
        self.assertIsNone(g.parse_verdict(c).session)

    def test_head_case_insensitive_and_edit_time(self):
        c = verdict_comment(1, "сломай", head=HEAD.upper(), updated="2026-12-16T11:00:00Z")
        v = g.parse_verdict(c)
        self.assertEqual(v.head, HEAD)
        self.assertEqual(v.time, "2026-12-16T11:00:00+00:00")  # порядок по времени содержания


class LevelTest(unittest.TestCase):
    def test_body_level(self):
        cases = {
            "Уровень приемки: полный (правила)": "полный",
            "## Уровень приемки\n\nЛегкий: только тексты": "легкий",
            "Уровень приемки: Средний, расчеты": "средний",
            "Уровень приемки: легкий / средний / полный": "полный",  # шаблон без выбора
            "Уровень приемки: легкий, не полный": "полный",
            "": "полный",
            "Без строки уровня, обычный текст про легкий путь": "полный",
            "Уровень приемки: пока не знаю": "полный",
            "Уровень приемки:\n\n\nОблегченный (решение 111)": "легкий",
        }
        for body, want in cases.items():
            self.assertEqual(g.body_level(body), want, body)
        for body in ("Уровень приемки: легкий, средний", "Уровень приемки: средний или полный", "Уровень приемки: легкий/полный",
                     "Уровень приемки: легкий (не средний)"):
            self.assertEqual(g.body_level(body), "полный", body)
        self.assertEqual(g.body_level(None), "полный")

    def test_floor_by_paths(self):
        f = g.floor_level
        self.assertEqual(f(["docs/STATUS.md", "web/src/a.tsx", "README.md"]), "легкий")
        self.assertEqual(f(["web/src/a.tsx", "app/echo_api/x.py"]), "средний")
        self.assertEqual(f(["docs/A.md", ".github/workflows/ci.yml"]), "полный")
        for p in ("ops/x.sh", "scripts/a.py", "app/migrations/versions/0064.py", "AGENTS.md", "CLAUDE.md",
                  "docs/REVIEW-TIERS.md", "docs/COORDINATION.md", "docs/security/a.md", "app/tests/conftest.py",
                  "web/package.json", "app/requirements.lock", "unknown/file", "../x", "/etc/passwd", "docs/../ops/a"):
            self.assertEqual(g.path_floor(p), "полный", p)
        self.assertEqual(f([]), "полный")

    def test_level_is_max_of_paths_body_and_verdicts(self):
        gt = gate([], paths=("docs/A.md",), body="Уровень приемки: легкий")
        self.assertEqual(gt.level()[0], "легкий")
        gt = gate([], paths=(".github/workflows/x.yml",), body="Уровень приемки: легкий")
        self.assertEqual(gt.level()[0], "полный")  # автор не понижает путь
        gt = gate([verdict_comment(1, "документы", level="полный")], paths=("docs/A.md",), body="Уровень приемки: легкий")
        self.assertEqual(gt.level()[0], "полный")  # приемщик повышает
        old = verdict_comment(2, "документы", level="полный", head=OLD)
        gt = gate([old], paths=("docs/A.md",), body="Уровень приемки: легкий")
        self.assertEqual(gt.level()[0], "легкий")  # повышение на старом head не действует


class EvaluateTest(unittest.TestCase):
    def ev(self, comments, **kw):
        return gate(comments, **kw).evaluate()

    def both(self, s1=S1, s2=S2, **kw):
        return [verdict_comment(1, "документы", session=s1, **kw), verdict_comment(2, "сломай", session=s2, **kw)]

    def test_no_verdicts_is_pending(self):
        self.assertEqual(self.ev([]).state, "pending")

    def test_full_needs_both_roles_and_two_sessions(self):
        self.assertEqual(self.ev(self.both()).state, "success")
        self.assertEqual(self.ev(self.both(s2=S1)).state, "pending")  # одна сессия на обе роли
        self.assertEqual(self.ev([verdict_comment(1, "документы")]).state, "pending")  # одна роль из двух
        self.assertEqual(self.ev([verdict_comment(1, "сломай"), verdict_comment(2, "сломай", session=S2)]).state, "pending")

    def test_old_head_does_not_count(self):
        self.assertEqual(self.ev(self.both(head=OLD)).state, "pending")
        c = self.both()
        c[1] = verdict_comment(2, "сломай", session=S2, head=OLD)
        self.assertEqual(self.ev(c).state, "pending")

    def test_negative_after_positive_blocks_negative_before_does_not(self):
        c = self.both() + [verdict_comment(3, "сломай", "CHANGES REQUESTED", session=S3, time="2026-12-16T12:00:00Z")]
        self.assertEqual(self.ev(c).state, "failure")
        c = [verdict_comment(3, "сломай", "CHANGES REQUESTED", session=S3, time="2026-12-16T09:00:00Z")] + self.both()
        self.assertEqual(self.ev(c).state, "success")  # потом принято той же ролью
        c = [verdict_comment(1, "документы"), verdict_comment(2, "сломай", "CHANGES REQUESTED", session=S2)]
        self.assertEqual(self.ev(c).state, "failure")

    def test_equal_time_negative_wins(self):
        t = "2026-12-16T12:00:00Z"
        c = [verdict_comment(1, "сломай", time=t), verdict_comment(2, "сломай", "CHANGES REQUESTED", session=S3, time=t),
             verdict_comment(3, "документы", session=S2)]
        self.assertEqual(self.ev(c).state, "failure")
        c = [verdict_comment(5, "сломай", "CHANGES REQUESTED", session=S3, time=t), verdict_comment(1, "сломай", time=t),
             verdict_comment(3, "документы", session=S2)]
        self.assertEqual(self.ev(c).state, "failure")

    def test_equal_time_negative_wins_regardless_of_comment_id(self):
        t = "2026-12-16T12:00:00Z"
        c = [verdict_comment(9, "сломай", time=t), verdict_comment(2, "сломай", "CHANGES REQUESTED", session=S3, time=t),
             verdict_comment(3, "документы", session=S2)]
        self.assertEqual(self.ev(c).state, "failure")

    def test_incomplete_does_not_count_and_does_not_cancel_approval(self):
        c = [verdict_comment(1, "документы"), verdict_comment(2, "сломай", "INCOMPLETE", session=S2)]
        self.assertEqual(self.ev(c).state, "pending")
        c = self.both() + [verdict_comment(3, "сломай", "INCOMPLETE", session=S3, time="2026-12-16T12:00:00Z")]
        self.assertEqual(self.ev(c).state, "success")

    def test_edited_negative_orders_by_edit_time(self):
        # отрицательный вердикт, исправленный на APPROVED, считается по времени правки
        c = self.both() + [verdict_comment(3, "сломай", "APPROVED", session=S3, time="2026-12-16T08:00:00Z",
                                           updated="2026-12-16T13:00:00Z")]
        self.assertEqual(self.ev(c).state, "success")

    def test_light_and_medium(self):
        body = "Уровень приемки: легкий"
        self.assertEqual(self.ev([verdict_comment(1, "документы")], body=body).state, "success")
        self.assertEqual(self.ev([], body=body).state, "pending")
        bad = [verdict_comment(1, "документы"), verdict_comment(2, "сломай", "CHANGES REQUESTED", session=S2)]
        self.assertEqual(self.ev(bad, body=body).state, "failure")
        body = "Уровень приемки: средний"
        paths = ("app/echo_api/x.py",)
        self.assertEqual(self.ev([verdict_comment(1, "документы")], body=body, paths=paths).state, "pending")
        self.assertEqual(self.ev(self.both(s2=S1), body=body, paths=paths).state, "success")  # одна сессия допустима
        # автор заявил легкий для кода app: уровень не ниже среднего, одной роли мало
        self.assertEqual(self.ev([verdict_comment(1, "документы")], body="Уровень приемки: легкий", paths=paths).state, "pending")

    def test_untrusted_comment_does_not_count(self):
        c = self.both()
        c.append(verdict_comment(9, "сломай", session=S3, login="stranger", assoc="NONE"))
        self.assertEqual(self.ev(c[:1] + c[2:]).state, "pending")

    def test_author_session_is_not_a_reviewer(self):
        c = [verdict_comment(1, "документы", session=AUTHOR), verdict_comment(2, "сломай", session=S2)]
        res = self.ev(c)
        self.assertEqual(res.state, "pending")
        self.assertTrue(any("самоприемка" in x for x in res.lines))
        # то же при упоминании сессии автора в сообщении коммита (трейлер)
        self.assertEqual(self.ev(self.both(s1=AUTHOR)).state, "pending")

    def test_session_mention_without_url_is_not_author(self):
        gt = gate(self.both(), body="Уровень приемки: полный\nПриемка была в %s" % S1)
        self.assertEqual(gt.evaluate().state, "success")

    def test_verdict_without_session_is_ignored(self):
        c = [verdict_comment(1, "документы", session=None), verdict_comment(2, "сломай")]
        self.assertEqual(self.ev(c).state, "pending")

    def test_title_mentions_missing(self):
        res = self.ev(self.both(s2=S1))
        self.assertIn("двух разных сессий", res.title)
        self.assertIn(HEAD[:7], res.title)


class CarryTest(unittest.TestCase):
    """Перенос вердиктов на head, где изменился только номер решения (У4): один коммит поверх прежнего head."""

    def api(self, patch="@@ -1 +1 @@\n-решение 164, дата\n+решение 165, дата", name="docs/DECISIONS.md", parents=(OLD,),
            status="modified", extra=None):
        f = {"filename": name, "status": status}
        if patch is not None:
            f["patch"] = patch
        return FakeApi({
            "/repos/o/r/commits/%s" % HEAD: {"parents": [{"sha": p} for p in parents]},
            "/repos/o/r/compare/%s...%s" % (OLD, HEAD): {"files": [f] + (extra or [])},
        })

    def comments(self, number="164->165", carry=OLD, session=S3, old=True, verdict="APPROVED"):
        c = []
        if old:
            c += [verdict_comment(1, "документы", head=OLD, session=S1), verdict_comment(2, "сломай", head=OLD, session=S2)]
        c.append(verdict_comment(5, "координатор", verdict, head=HEAD, session=session, time="2026-12-16T15:00:00Z",
                                 extra="\nперенос=%s\nномер=%s" % (carry, number)))
        return c

    def gate(self, comments, api, **kw):
        commits = [{"sha": OLD, "commit": {"message": "a"}},
                   {"sha": HEAD, "commit": {"message": "b\nhttps://claude.ai/code/%s" % AUTHOR}}]
        return gate(comments, api=api, commits=commits, **kw)

    def state(self, comments, api, **kw):
        res = self.gate(comments, api, **kw).evaluate()
        return res.state, res

    def test_number_only_delta_carries(self):
        st, res = self.state(self.comments(), self.api())
        self.assertEqual(st, "success", res.lines)
        self.assertTrue(any("перенос с bbbbbbb" in x for x in res.lines))

    def test_other_change_denies(self):
        for patch in (
            "@@ -1 +1 @@\n-решение 164, дата\n+решение 165, другая дата",   # кроме числа изменен текст
            "@@ -1 +1 @@\n-решение 164, дата\n+решение 166, дата",           # другое число
            "@@ -1 +1 @@\n-решение 164, дата\n+решение 164, дата",           # число не изменилось
            "@@ -1 +1,2 @@\n-решение 164\n+решение 165\n+новая строка",     # добавлена строка
            "@@ -1,2 +1 @@\n-решение 164\n-старая строка\n+решение 165",     # удалена строка
            "@@ -1 +1 @@\n-текст без номера\n+текст без номера иначе",
        ):
            st, _ = self.state(self.comments(), self.api(patch=patch))
            self.assertEqual(st, "pending", patch)

    def test_number_outside_decision_line_denies(self):
        st, res = self.state(self.comments(), self.api(patch="@@ -1 +1 @@\n-лимит 164 секунды\n+лимит 165 секунды", name="docs/CABINET.md"))
        self.assertEqual(st, "pending")
        self.assertTrue(any("вне строки о решении" in x or "число вне" in x for x in res.lines))
        st, _ = self.state(self.comments(), self.api(patch="@@ -1 +1 @@\n-лимит 164 секунды\n+лимит 165 секунды"))
        self.assertEqual(st, "success")  # в docs/DECISIONS.md любая строка списка решений

    def test_code_and_non_docs_deny(self):
        for name in ("scripts/a.py", "app/echo_api/x.md.py", "web/src/a.tsx", "docs/a.txt", "x/y.md"):
            st, _ = self.state(self.comments(), self.api(name=name, patch="@@ -1 +1 @@\n-решение 164\n+решение 165"))
            self.assertEqual(st, "pending", name)

    def test_merge_or_two_commits_deny(self):
        for parents in ((OLD, "c" * 40), ("c" * 40,), ()):
            self.assertEqual(self.state(self.comments(), self.api(parents=parents))[0], "pending", parents)

    def test_not_modified_or_no_patch_deny(self):
        for status in ("renamed", "added", "removed"):
            self.assertEqual(self.state(self.comments(), self.api(status=status))[0], "pending", status)
        self.assertEqual(self.state(self.comments(), self.api(patch=None))[0], "pending")

    def test_bad_inputs_deny(self):
        for number in ("164->164", "16->17", "1640->1650", "164-165", "a->b"):
            self.assertEqual(self.state(self.comments(number=number), self.api())[0], "pending", number)
        self.assertEqual(self.state(self.comments(carry="c" * 40), self.api())[0], "pending")  # не коммит PR
        self.assertEqual(self.state(self.comments(session=AUTHOR), self.api())[0], "pending")  # сессия автора
        self.assertEqual(self.state(self.comments(old=False), self.api())[0], "pending")      # переносить нечего
        self.assertEqual(self.state(self.comments(verdict="CHANGES REQUESTED"), self.api())[0], "pending")

    def test_api_failure_denies(self):
        self.assertEqual(self.state(self.comments(), FakeApi())[0], "pending")

    def test_carry_error_direct_guards(self):
        gt = self.gate(self.comments(), self.api())
        self.assertIsNone(gt.carry_error(OLD, HEAD, (164, 165)))
        for args in ((OLD, HEAD, (1640, 1650)), (OLD, HEAD, (99, 100)), (OLD, HEAD, (164, 164)), (OLD, OLD, (164, 165)),
                     ("c" * 40, HEAD, (164, 165)), (OLD, "c" * 40, (164, 165))):
            self.assertIsNotNone(gt.carry_error(*args), args)

    def test_negative_at_new_head_after_carry_blocks(self):
        c = self.comments() + [verdict_comment(6, "сломай", "CHANGES REQUESTED", session=S3, time="2026-12-16T16:00:00Z")]
        self.assertEqual(self.state(c, self.api())[0], "failure")

    def test_carried_sessions_stay_distinct_for_full(self):
        c = self.comments()
        c[1] = verdict_comment(2, "сломай", head=OLD, session=S1)  # обе роли на прежнем head от одной сессии
        self.assertEqual(self.state(c, self.api())[0], "pending")

    def test_negative_at_old_head_is_not_carried(self):
        c = self.comments()
        c.append(verdict_comment(3, "сломай", "CHANGES REQUESTED", head=OLD, session=S3, time="2026-12-16T14:00:00Z"))
        self.assertEqual(self.state(c, self.api())[0], "pending")  # роль «сломай» без вердикта на новом head


class ApiTest(unittest.TestCase):
    def test_pages_are_all_read_and_too_many_is_an_error(self):
        api = g.Api("t", repo="o/r")
        calls = []

        def fake_get(path, params=None):
            calls.append(params["page"])
            return [1] * 100 if params["page"] < 3 else [1] * 7
        api.get = fake_get
        self.assertEqual(len(api.pages("/x")), 207)
        self.assertEqual(calls, [1, 2, 3])
        api.get = lambda path, params=None: [1] * 100  # бесконечный список
        with self.assertRaises(g.ApiError):
            api.pages("/x")

    def test_key_pages_for_compare(self):
        api = g.Api("t", repo="o/r")
        api.get = lambda path, params=None: {"files": [1, 2]}
        self.assertEqual(api.pages("/x", key="files"), [1, 2])


class RunTest(unittest.TestCase):
    def setup_api(self, comments, head=HEAD, pr=None, files_=("docs/X.md",), later_head=None):
        pr = pr or pr_data(head=head)
        seq = [pr, pr_data(head=later_head or head)]
        api = FakeApi({
            "/repos/o/r/pulls/7": lambda: seq.pop(0) if len(seq) > 1 else seq[0],
            "/repos/o/r/pulls/7/files": files(*files_),
            "/repos/o/r/pulls/7/commits": [{"sha": head, "commit": {"message": "x"}}],
            "/repos/o/r/issues/7/comments": comments,
        })
        return api

    def run_pr(self, api):
        rep = g.Reporter(api, "https://example/run/1")
        return g.evaluate_pr(api, 7, "main", rep)

    def test_begin_in_progress_then_success(self):
        api = self.setup_api([verdict_comment(1, "документы"), verdict_comment(2, "сломай", session=S2)])
        self.run_pr(api)
        kinds = [c[0] for c in api.calls if c[0] != "GET"]
        self.assertEqual(kinds, ["POST", "PATCH"])
        post, patch = [c for c in api.calls if c[0] != "GET"]
        self.assertEqual(post[2]["name"], "Приемка")
        self.assertEqual(post[2]["status"], "in_progress")
        self.assertEqual(post[2]["head_sha"], HEAD)
        self.assertEqual((patch[2]["status"], patch[2]["conclusion"]), ("completed", "success"))

    def test_pending_stays_in_progress_without_conclusion(self):
        api = self.setup_api([])
        self.run_pr(api)
        patch = [c for c in api.calls if c[0] == "PATCH"][0]
        self.assertEqual(patch[2]["status"], "in_progress")
        self.assertNotIn("conclusion", patch[2])

    def test_failure_conclusion(self):
        api = self.setup_api([verdict_comment(1, "сломай", "CHANGES REQUESTED")])
        self.run_pr(api)
        patch = [c for c in api.calls if c[0] == "PATCH"][0]
        self.assertEqual(patch[2]["conclusion"], "failure")

    def test_head_changed_during_calculation_writes_nothing_final(self):
        api = self.setup_api([verdict_comment(1, "документы"), verdict_comment(2, "сломай", session=S2)], later_head="c" * 40)
        out = self.run_pr(api)
        self.assertIn("сменился", out)
        self.assertEqual([c for c in api.calls if c[0] == "PATCH"], [])

    def test_api_failure_marks_check_failed_and_raises(self):
        api = self.setup_api([])
        api.responses["/repos/o/r/issues/7/comments"] = g.ApiError("down")
        with self.assertRaises(g.ApiError):
            self.run_pr(api)
        patch = [c for c in api.calls if c[0] == "PATCH"][0]
        self.assertEqual(patch[2]["conclusion"], "failure")

    def test_draft_is_evaluated_normally_with_a_note(self):
        api = self.setup_api([verdict_comment(1, "документы"), verdict_comment(2, "сломай", session=S2)], pr=pr_data(draft=True))
        self.run_pr(api)
        patch = [c for c in api.calls if c[0] == "PATCH"][0]
        self.assertEqual(patch[2]["conclusion"], "success")  # слияние черновика невозможно и без ворот
        self.assertIn("черновике", patch[2]["output"]["summary"])

    def test_reuses_unfinished_check_run_and_creates_new_after_finished(self):
        key = "/repos/o/r/commits/%s/check-runs" % HEAD
        api = self.setup_api([])
        api.responses[key] = {"check_runs": [{"id": 55, "name": "Приемка", "status": "in_progress", "app": {"id": 15368}}]}
        self.run_pr(api)
        self.assertEqual([c for c in api.calls if c[0] == "POST"], [])
        self.assertIn("/check-runs/55", [c for c in api.calls if c[0] == "PATCH"][0][1])
        for run in ({"id": 55, "name": "Приемка", "status": "completed", "app": {"id": 15368}},  # завершенную не трогаем
                    {"id": 55, "name": "Приемка", "status": "in_progress", "app": {"id": 1}},      # чужое приложение
                    {"id": 55, "name": "Другая", "status": "in_progress", "app": {"id": 15368}}):
            api = self.setup_api([])
            api.responses[key] = {"check_runs": [run]}
            self.run_pr(api)
            self.assertEqual(len([c for c in api.calls if c[0] == "POST"]), 1, run)

    def test_truncated_file_list_means_full_level(self):
        pr = pr_data(body="Уровень приемки: легкий")
        pr["changed_files"] = 3001
        gt = gate([verdict_comment(1, "документы")], paths=("docs/A.md",), pr=pr)
        self.assertEqual(gt.level()[0], "полный")
        pr["changed_files"] = 1
        self.assertEqual(gate([verdict_comment(1, "документы")], paths=("docs/A.md",), pr=pr).level()[0], "легкий")

    def test_foreign_base_and_closed(self):
        for pr in (pr_data(base="other"), pr_data(state="closed")):
            api = self.setup_api([], pr=pr)
            self.assertIn("пропуск", self.run_pr(api))
            self.assertEqual([c for c in api.calls if c[0] != "GET"], [])

    def test_target_prs_by_event(self):
        api = FakeApi({"/repos/o/r/commits/%s/pulls" % HEAD: [
            {"number": 7, "state": "open", "head": {"sha": HEAD}, "base": {"ref": "main"}},
            {"number": 8, "state": "open", "head": {"sha": OLD}, "base": {"ref": "main"}},   # другой head
            {"number": 9, "state": "closed", "head": {"sha": HEAD}, "base": {"ref": "main"}},
            {"number": 10, "state": "open", "head": {"sha": HEAD}, "base": {"ref": "dev"}},
        ], "/repos/o/r/pulls": [{"number": 3}, {"number": 4}]})
        t = g.target_prs
        self.assertEqual(t(api, "issue_comment", {"issue": {"number": 5, "pull_request": {}}}, "main", ""), [5])
        self.assertEqual(t(api, "issue_comment", {"issue": {"number": 5}}, "main", ""), [])
        run = {"workflow_run": {"head_sha": HEAD.upper(), "event": "pull_request"}}
        self.assertEqual(t(api, "workflow_run", run, "main", ""), [7])
        self.assertEqual(t(api, "workflow_run", {"workflow_run": {"head_sha": HEAD, "event": "push"}}, "main", ""), [])
        self.assertEqual(t(api, "workflow_run", {"workflow_run": {"head_sha": "x; rm -rf", "event": "pull_request"}}, "main", ""), [])
        self.assertEqual(t(api, "workflow_dispatch", {}, "main", "12"), [12])
        self.assertEqual(t(api, "workflow_dispatch", {}, "main", ""), [3, 4])
        self.assertEqual(t(api, "push", {}, "main", ""), [])


class WorkflowTest(unittest.TestCase):
    """Устройство workflow: определение из main, без кода PR, без секретов, права минимальны."""

    @classmethod
    def setUpClass(cls):
        text = (ROOT / ".github" / "workflows" / "review-gate.yml").read_text(encoding="utf-8")
        cls.text = text
        cls.doc = yaml.safe_load(text)

    def test_triggers_exclude_pull_request_events(self):
        on = self.doc.get("on", self.doc.get(True))
        self.assertEqual(set(on), {"workflow_run", "issue_comment", "workflow_dispatch"})
        self.assertEqual(on["workflow_run"]["workflows"], ["Проверка приложения"])
        ci = yaml.safe_load((ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8"))
        self.assertEqual(ci["name"], "Проверка приложения")  # имя, по которому ворота ждут CI

    def test_least_privilege_and_no_pr_code(self):
        self.assertEqual(self.doc["permissions"], {})
        job = self.doc["jobs"]["gate"]
        self.assertEqual(job["permissions"], {"contents": "read", "pull-requests": "read", "issues": "read", "checks": "write"})
        for step in job["steps"]:
            if "uses" in step:
                self.assertEqual(step["with"]["ref"], "${{ github.event.repository.default_branch }}")
                self.assertEqual(step["with"]["persist-credentials"], False)
        exprs = [e for e in re.findall(r"\$\{\{(.*?)\}\}", self.text, re.S) if "secrets" in e.lower()]
        self.assertEqual([e.strip() for e in exprs], ["secrets.GITHUB_TOKEN"])  # других секретов в выражениях нет
        self.assertNotIn("github.event.comment", self.text)  # текст комментария никуда не подставляется
        self.assertNotIn("head_ref", self.text)
        self.assertNotIn("head_branch", self.text)
        self.assertNotIn("pull_request_target", self.doc.get("on", self.doc.get(True)))

    def test_run_uses_isolated_python_and_script_from_main(self):
        step = self.doc["jobs"]["gate"]["steps"][-1]
        self.assertEqual(step["run"], "python3 -I scripts/review_gate.py")
        self.assertEqual(set(step["env"]), {"GITHUB_TOKEN", "INPUT_PR"})

    def test_no_other_workflow_can_write_the_check(self):
        """Любое задание приложения GitHub Actions с именем «Приемка» или запись check-runs из чужого workflow подменили
        бы проверку: такого в других workflow нет (ограниченная защита: меняется только PR с полным уровнем)."""
        for path in sorted((ROOT / ".github" / "workflows").glob("*.yml")):
            if path.name == "review-gate.yml":
                continue
            text = path.read_text(encoding="utf-8")
            self.assertNotIn("check-runs", text, path.name)
            self.assertNotIn("review_gate", text.replace("test_review_gate", ""), path.name)
            for job_id, job in yaml.safe_load(text).get("jobs", {}).items():
                for name in (job_id, str(job.get("name", ""))):
                    self.assertNotEqual(name.strip().casefold(), g.CHECK_NAME.casefold(), "%s: %s" % (path.name, job_id))

    def test_job_name_is_not_the_check_name(self):
        # проверка «Приемка» создается скриптом; задание с таким же именем подменило бы ее
        self.assertNotEqual(self.doc["jobs"]["gate"]["name"], g.CHECK_NAME)
        self.assertNotEqual(self.doc["name"], g.CHECK_NAME)

    def test_job_filters(self):
        cond = self.doc["jobs"]["gate"]["if"]
        self.assertIn("github.event.issue.pull_request", cond)
        self.assertIn("github.event.workflow_run.event == 'pull_request'", cond)

    def test_concurrency_serializes_per_pr_without_cancel(self):
        c = self.doc["concurrency"]
        self.assertFalse(c["cancel-in-progress"])
        self.assertIn("github.event.issue.number", c["group"])
        self.assertIn("github.event.workflow_run.head_sha", c["group"])


if __name__ == "__main__":
    unittest.main()
