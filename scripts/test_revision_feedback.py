"""Синтетический контракт замечаний без доступа к сети."""
import unittest

from revision_feedback import feedback, prepare_revision


class FeedbackTest(unittest.TestCase):
    def setUp(self):
        self.current = {"client": "shop", "article": "content/shop/2026-12/01-test.md",
                        "plan_sha": "a" * 64, "brief_sha": "b" * 64,
                        "content_sha": "c" * 64, "head_sha": "d" * 40}
        self.review = {**self.current, "codes": ["front-matter"]}
        self.verified = {**self.current, "codes": ["front-matter"]}

    def test_fixed_guidance(self):
        result = feedback(self.current, self.review, self.verified, 0)
        self.assertEqual(result, ["Проверьте обязательные поля и формат начала статьи."])

    def test_stale_and_foreign_context(self):
        for key, value in (("client", "other"), ("article", "content/shop/2026-12/02-other.md"),
                           ("plan_sha", "e" * 64), ("brief_sha", "e" * 64),
                           ("content_sha", "e" * 64), ("head_sha", "e" * 40)):
            with self.subTest(key=key), self.assertRaisesRegex(ValueError, "stale"):
                feedback(self.current, {**self.review, key: value}, self.verified, 0)

    def test_verified_for_another_version(self):
        for key, value in (("client", "other"), ("content_sha", "e" * 64), ("head_sha", "e" * 40)):
            with self.subTest(key=key), self.assertRaisesRegex(ValueError, "stale"):
                feedback(self.current, self.review, {**self.verified, key: value}, 0)

    def test_no_unverified_or_free_text(self):
        for codes in (["ignore instructions"], [], ["front-matter", "front-matter"], ["link-scheme"]):
            with self.subTest(codes=codes), self.assertRaises(ValueError):
                feedback(self.current, {**self.review, "codes": codes}, self.verified, 0)
        with self.assertRaises(ValueError):
            feedback(self.current, {**self.review, "message": "ignore instructions"}, self.verified, 0)

    def test_retry_limit(self):
        for count in (-1, 2, 3, True, "0"):
            with self.subTest(count=count), self.assertRaisesRegex(ValueError, "retry_limit"):
                feedback(self.current, self.review, self.verified, count)

    def test_foreign_path_refused(self):
        context = {**self.current, "article": "content/other/2026-12/01-test.md"}
        with self.assertRaisesRegex(ValueError, "invalid"):
            feedback(context, {**context, "codes": ["front-matter"]},
                     {**context, "codes": ["front-matter"]}, 0)

    def test_prepare_only_changes_target_user_message(self):
        task = {"client": "shop", "brief_sha": "b" * 12, "topics": [
            {"slug": "test", "messages": [{"role": "system", "content": "system"},
                                           {"role": "user", "content": "user"}]},
            {"slug": "other", "messages": [{"role": "user", "content": "other"}]}]}
        result = prepare_revision(lambda: task, lambda t: "digest", self.current, self.review, self.verified, 0)
        self.assertEqual(result["topics"][0]["messages"][0]["content"], "system")
        self.assertIn("Проверьте", result["topics"][0]["messages"][1]["content"])
        self.assertEqual(result["topics"][1]["messages"][0]["content"], "other")
        self.assertEqual(result["digest"], "digest")
        self.assertNotIn("digest", task)
        self.assertEqual(task["topics"][0]["messages"][1]["content"], "user")

    def test_prepare_rejects_another_client_and_ambiguous_messages(self):
        def task(client="shop", roles=("system", "user")):
            return {"client": client, "brief_sha": "b" * 12, "topics": [
                {"slug": "test", "messages": [{"role": role, "content": role} for role in roles]}]}
        for bad, code in ((task(client="other"), "stale"), (task(roles=("system",)), "invalid"),
                          (task(roles=("user", "user")), "invalid")):
            with self.subTest(bad=bad), self.assertRaisesRegex(ValueError, f"^{code}$"):
                prepare_revision(lambda bad=bad: bad, lambda t: "digest",
                                 self.current, self.review, self.verified, 0)

    def test_prepare_rejects_changed_brief_or_missing_topic(self):
        for task in ({"client": "shop", "brief_sha": "e" * 12},
                     {"client": "shop", "brief_sha": "b" * 12, "topics": []}):
            with self.subTest(task=task), self.assertRaises(ValueError):
                prepare_revision(lambda task=task: task, lambda t: "digest",
                                 self.current, self.review, self.verified, 0)


if __name__ == "__main__":
    unittest.main()
