"""Очередь работы тредов по состоянию ech-content (З8, scripts/content_queue.py): без сети, git локальный."""
import hashlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

import content_queue as cq

APP = Path(__file__).resolve().parents[1] / "app"
BRIEF = "# Бриф\n\nКомпания делает кухни на заказ.\n"
CARD = "обучение\tтаблица размеров кухонных модулей и порядок замера\tновая\tнет\tнет данных\tнет"
ROW = "kuhnya-razmery\tкухня на заказ размеры\t" + CARD
ROW2 = "kuhnya-zamer\tзамер кухни\t" + CARD
ARTICLE = ("---\ntitle: Кухня на заказ\nslug: kuhnya-razmery\ndate: 2027-01-10\n---\n\nТекст.\n")
GIT_ENV = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.invalid",
           "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.invalid"}


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.repo = Path(self.tmp.name)
        self.t = 1_700_000_000
        self.git("init", "-q")

    def tearDown(self):
        self.tmp.cleanup()

    def git(self, *args):
        env = {**GIT_ENV, "GIT_AUTHOR_DATE": f"{self.t} +0000", "GIT_COMMITTER_DATE": f"{self.t} +0000"}
        subprocess.run(["git", "-C", str(self.repo), *args], check=True, env=env, capture_output=True)

    def put(self, rel, text):
        p = self.repo / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")
        return p

    def commit(self, msg="c"):
        self.t += 100
        self.git("add", "-A")
        self.git("commit", "-q", "-m", msg)

    def client(self, slug="kuhni", brief=BRIEF, pages=True):
        self.put(f"content/{slug}/brief-public.md", brief)
        if pages:
            self.put(f"content/{slug}/site-pages.tsv", "https://kuhni.example/\tГлавная\tКухни\n")
        return hashlib.sha256(brief.encode("utf-8")).hexdigest()

    def topics(self, slug, sha, name="2026-12-18"):
        self.put(f"content/{slug}/topics/{name}.json", json.dumps({"source": "model", "brief_sha": sha, "topics": []}))

    def plan(self, slug, rows, marked=True):
        head = "# slug\tquery\n" + (cq.MARK_PREFIX + "abc\n" if marked else "")
        self.put(f"content/{slug}/plan.tsv", head + "\n".join(rows) + "\n")

    def run_queue(self, branches=()):
        return cq.build(self.repo, list(branches))

    def one(self, res, slug="kuhni"):
        return next(i for i in res["clients"] if i["slug"] == slug)


class Queue(Base):
    def test_empty_repo(self):
        self.assertEqual(self.run_queue(), {"clients": [], "next": None})

    def test_no_input_until_both_files(self):
        self.client(pages=False)
        self.commit()
        i = self.one(self.run_queue())
        self.assertEqual((i["action"], i["reason"]), (None, "no_input"))

    def test_input_without_topic_set_asks_for_topics(self):
        self.client()
        self.commit()
        res = self.run_queue()
        self.assertEqual(self.one(res)["action"], "topics")
        self.assertEqual(res["next"]["slug"], "kuhni")

    def test_topic_set_for_old_brief_does_not_count(self):
        old = self.client()
        self.topics("kuhni", old)
        self.commit()
        self.client(brief=BRIEF + "\nНовый факт.\n")
        self.commit()
        self.assertEqual(self.one(self.run_queue())["action"], "topics")

    def test_unparsable_topic_set_does_not_count(self):
        self.client()
        self.put("content/kuhni/topics/2026-12-18.json", "{not json")
        self.commit()
        self.assertEqual(self.one(self.run_queue())["action"], "topics")

    def test_current_topic_set_waits_for_plan(self):
        self.topics("kuhni", self.client())
        self.commit()
        i = self.one(self.run_queue())
        self.assertEqual((i["action"], i["reason"]), (None, "waiting_plan"))

    def test_open_topics_pr_means_merge_not_second_author(self):
        self.client()
        self.commit()
        for branch in ("topics/kuhni/2026-12-18", "plan/kuhni/2026-12-18"):
            i = self.one(self.run_queue([branch]))
            self.assertEqual((i["action"], i["reason"]), ("merge_topics", None))

    def test_topics_pr_open_after_set_merged_is_ignored(self):
        self.topics("kuhni", self.client())
        self.commit()
        i = self.one(self.run_queue(["topics/kuhni/2026-12-18"]))
        self.assertEqual((i["action"], i["reason"]), (None, "waiting_plan"))

    def test_other_clients_branch_does_not_block(self):
        self.client()
        self.commit()
        self.assertEqual(self.one(self.run_queue(["topics/drugoi/2026-12-18"]))["action"], "topics")

    def test_plan_with_pending_topics_asks_for_articles(self):
        self.topics("kuhni", self.client())
        self.plan("kuhni", [ROW, ROW2])
        self.commit()
        i = self.one(self.run_queue())
        self.assertEqual((i["action"], i["plan_topics"], i["pending"], i["marked"]), ("articles", 2, 2, True))

    def test_written_topic_is_not_pending(self):
        self.client()
        self.plan("kuhni", [ROW, ROW2])
        self.put("content/kuhni/2027-01/01-kuhnya-razmery.md", ARTICLE)
        self.commit()
        self.assertEqual(self.one(self.run_queue())["pending"], 1)

    def test_plan_done(self):
        self.client()
        self.plan("kuhni", [ROW])
        self.put("content/kuhni/2027-01/01-kuhnya-razmery.md", ARTICLE)
        self.commit()
        i = self.one(self.run_queue())
        self.assertEqual((i["action"], i["reason"]), (None, "plan_done"))

    def test_ymyl_topic_without_specialist_is_not_pending(self):
        self.client()
        self.plan("kuhni", [ROW.replace("\tнет данных\tнет", "\tнет данных\tфинансы")])
        self.commit()
        i = self.one(self.run_queue())
        self.assertEqual((i["pending"], i["reason"]), (0, "plan_done"))

    def test_open_gen_pr_means_review_first(self):
        self.client()
        self.plan("kuhni", [ROW, ROW2])
        self.commit()
        i = self.one(self.run_queue(["gen/kuhni/2026-12-18-1"]))
        self.assertEqual(i["action"], "review")

    def test_plan_older_than_brief_is_stale(self):
        self.client()
        self.plan("kuhni", [ROW])
        self.commit()
        self.client(brief=BRIEF + "\nНовый факт.\n")
        self.commit()
        i = self.one(self.run_queue())
        self.assertEqual(i["plan"], "stale")
        self.assertEqual(i["action"], "topics")  # набора по новому брифу нет: новый план начинается с него

    def test_stale_plan_with_new_topics_waits(self):
        self.client()
        self.plan("kuhni", [ROW])
        self.commit()
        self.topics("kuhni", self.client(brief=BRIEF + "\nНовый факт.\n"))
        self.commit()
        i = self.one(self.run_queue())
        self.assertEqual((i["action"], i["reason"]), (None, "plan_stale"))

    def test_brief_and_plan_in_one_commit_are_current(self):
        self.client()
        self.plan("kuhni", [ROW])
        self.commit()
        self.assertEqual(self.one(self.run_queue())["plan"], "ok")

    def test_broken_plan_is_error_not_crash(self):
        self.topics("kuhni", self.client())
        self.plan("kuhni", ["Bad Slug\tзапрос\t" + CARD])
        self.commit()
        i = self.one(self.run_queue())
        self.assertEqual((i["action"], i["reason"], i["plan"]), (None, "plan_error", "error"))

    def test_order_review_merge_topics_articles(self):
        self.client("a-articles")
        self.plan("a-articles", [ROW])
        self.client("b-topics")
        self.client("c-review")
        self.plan("c-review", [ROW])
        self.client("d-merge")
        self.commit()
        res = self.run_queue(["gen/c-review/2026-12-18-1", "topics/d-merge/2026-12-18"])
        self.assertEqual([res["next"]["slug"]], ["c-review"])
        res = self.run_queue(["topics/d-merge/2026-12-18"])
        self.assertEqual(res["next"]["slug"], "d-merge")
        res = self.run_queue()
        self.assertEqual(res["next"]["slug"], "b-topics")
        res = cq.build(self.repo, ["topics/b-topics/x"])
        self.assertEqual((res["next"]["slug"], res["next"]["action"]), ("b-topics", "merge_topics"))

    def test_symlinks_and_bad_names_skipped(self):
        self.client()
        (self.repo / "content" / "Bad_Name").mkdir()
        (self.repo / "content" / "link").symlink_to(self.repo / "content" / "kuhni")
        self.commit()
        self.assertEqual([i["slug"] for i in self.run_queue()["clients"]], ["kuhni"])

    def test_output_has_no_client_text(self):
        self.topics("kuhni", self.client())
        self.plan("kuhni", [ROW])
        self.commit()
        buf = io.StringIO()
        with redirect_stdout(buf):
            cq.main(["--repo", str(self.repo), "--json"])
        out = buf.getvalue()
        for secret in ("кухни на заказ", "кухня на заказ размеры", "таблица размеров"):
            self.assertNotIn(secret, out)
        self.assertEqual(json.loads(out)["next"]["action"], "articles")

    def test_without_git_history_plan_not_stale(self):
        self.client()
        self.plan("kuhni", [ROW])  # не закоммичено: времени коммита нет
        self.assertEqual(self.one(self.run_queue())["plan"], "ok")


class Contract(unittest.TestCase):
    def test_mark_prefix_matches_server(self):
        src = (APP / "echo_api" / "content_input.py").read_text(encoding="utf-8")
        self.assertIn(f'MARK_PREFIX = "{cq.MARK_PREFIX}"', src)


if __name__ == "__main__":
    sys.exit(unittest.main())
