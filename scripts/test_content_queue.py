"""Очередь работы запусков по состоянию ech-content (З8, решение 948, scripts/content_queue.py): без сети, git локальный."""
import hashlib
import io
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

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
    RESEARCH = False  # разбор чужих материалов проверяет класс Research, остальным он не мешает

    def setUp(self):
        if not self.RESEARCH:
            off = patch.object(cq, "want_research", return_value=False)
            off.start()
            self.addCleanup(off.stop)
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

    def topics(self, slug, sha, name="2026-12-18", queries=()):
        body = {"source": "model", "brief_sha": sha, "topics": [{"query": q} for q in queries]}
        self.put(f"content/{slug}/topics/{name}.json", json.dumps(body))

    def days_ago(self, days):
        return time.strftime("%Y-%m-%d", time.gmtime(self.now - days * 86400))

    def plan(self, slug, rows, marked=True):
        head = "# slug\tquery\n" + (cq.MARK_PREFIX + "abc\n" if marked else "")
        self.put(f"content/{slug}/plan.tsv", head + "\n".join(rows) + "\n")

    def branch(self, name, age_h=1.0):
        """Ветка origin с вершиной возрастом age_h часов от self.now (пустой коммит поверх HEAD)."""
        ts = int(self.now - age_h * 3600)
        env = {**GIT_ENV, "GIT_AUTHOR_DATE": f"{ts} +0000", "GIT_COMMITTER_DATE": f"{ts} +0000"}
        sha = subprocess.run(["git", "-C", str(self.repo), "commit-tree", "HEAD^{tree}", "-p", "HEAD", "-m", name],
                             check=True, env=env, capture_output=True, text=True).stdout.strip()
        self.git("update-ref", f"refs/remotes/origin/{name}", sha)

    def work_branch(self, name, files, age_h=1.0, parent="HEAD"):
        """Ветка origin с изменением файлов поверх parent (работа автора), HEAD не меняется."""
        ts = int(self.now - age_h * 3600)
        env = {**GIT_ENV, "GIT_AUTHOR_DATE": f"{ts} +0000", "GIT_COMMITTER_DATE": f"{ts} +0000",
               "GIT_INDEX_FILE": str(self.repo / ".git" / "tmp-index")}
        run = lambda *a, **k: subprocess.run(["git", "-C", str(self.repo), *a], check=True, env=env,
                                             capture_output=True, text=True, **k).stdout.strip()
        run("read-tree", parent)
        for rel, body in files.items():
            blob = run("hash-object", "-w", "--stdin", input=body)
            run("update-index", "--add", "--cacheinfo", f"100644,{blob},{rel}")
        sha = run("commit-tree", run("write-tree"), "-p", parent, "-m", name)
        self.git("update-ref", f"refs/remotes/origin/{name}", sha)

    def stamp(self, age_h):
        return time.strftime("%Y%m%dT%H%M%SZ", time.gmtime(int(self.now - age_h * 3600)))

    @property
    def now(self):
        return self.t + 10 * 86400

    def run_queue(self, prs=(), **kw):
        return cq.build(self.repo, list(prs), now=self.now, **kw)

    def one(self, res, slug="kuhni"):
        return next(i for i in res["clients"] if i["slug"] == slug)


class Queue(Base):
    def test_empty_repo(self):
        self.assertEqual(self.run_queue(), {"clients": [], "next": None, "tasks": [], "hard_topics": [], "stuck": [], "expired": [],
                                            "needs_specialist": [], "plan_error": [], "no_services": [], "tips": {}})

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
        self.branch("topics/kuhni/2026-12-18")
        i = self.one(self.run_queue(["topics/kuhni/2026-12-18"]))
        self.assertEqual((i["action"], i["branch"]), ("merge_topics", "topics/kuhni/2026-12-18"))

    def test_plan_branch_is_human_transfer_never_merged_or_closed(self):
        # приемка «документы» п. 1: PR переноса входа plan/ не закрывается и не сливается очередью
        self.client()
        self.commit()
        self.branch("plan/kuhni/2026-12-18", age_h=50)
        i = self.one(self.run_queue(["plan/kuhni/2026-12-18"]))
        self.assertEqual((i["action"], i["reason"]), (None, "plan_pr_open"))
        self.assertIsNone(self.run_queue(["plan/kuhni/2026-12-18"])["next"])

    def test_plan_branch_without_pr_does_not_hold_topics(self):
        # приемки на 1fee323: слитая или брошенная plan/ без PR не держит набор тем навсегда
        self.client()
        self.commit()
        self.branch("plan/kuhni/2026-12-18", age_h=50)
        i = self.one(self.run_queue())
        self.assertEqual(i["action"], "topics")

    def test_merged_gen_branch_is_removed_not_rejected(self):
        # приемки на 1fee323 п. 1: ветка, оставшаяся после squash-слияния, не отказ и не захват
        self.client()
        self.plan("kuhni", [ROW, ROW2])
        self.commit()
        base = subprocess.run(["git", "-C", str(self.repo), "rev-parse", "HEAD"], check=True, capture_output=True,
                              text=True).stdout.strip()
        self.put("content/kuhni/2027-01/01-kuhnya-razmery.md", ARTICLE)  # squash: тот же файл в main
        self.commit()
        for age in (0.5, cq.ABANDON_H + 1):
            self.work_branch("gen/kuhni/2026-12-18-1", {"content/kuhni/2027-01/01-kuhnya-razmery.md": ARTICLE},
                             age_h=age, parent=base)
            i = self.one(self.run_queue())
            self.assertEqual((i["action"], i["branch"], i["code"]), ("cleanup", "gen/kuhni/2026-12-18-1", "merged"))

    def test_merged_branch_cleaned_before_new_claim_check(self):
        # слитая старая ветка рядом с новым захватом: снимается слитая, а не новый захват
        self.client()
        self.plan("kuhni", [ROW, ROW2])
        self.commit()
        self.work_branch("gen/kuhni/2026-12-18-1", {"content/kuhni/2027-01/01-kuhnya-razmery.md": ARTICLE}, 30)
        self.put("content/kuhni/2027-01/01-kuhnya-razmery.md", ARTICLE)
        self.commit()
        self.branch("gen/kuhni/2026-12-19-1", age_h=0.1)
        i = self.one(self.run_queue())
        self.assertEqual((i["branch"], i["code"]), ("gen/kuhni/2026-12-18-1", "merged"))

    def test_merged_topics_branch_is_removed(self):
        sha = self.client()
        self.commit()
        body = json.dumps({"source": "model", "brief_sha": sha, "topics": []})
        self.work_branch("topics/kuhni/2026-12-18", {"content/kuhni/topics/2026-12-18.json": body}, age_h=2)
        self.put("content/kuhni/topics/2026-12-18.json", body)
        self.commit()
        i = self.one(self.run_queue())
        self.assertEqual((i["action"], i["code"]), ("cleanup", "merged"))

    def test_unmerged_work_without_pr_is_abandoned_not_merged(self):
        self.client()
        self.plan("kuhni", [ROW, ROW2])
        self.commit()
        self.work_branch("gen/kuhni/2026-12-18-1", {"content/kuhni/2027-01/01-kuhnya-razmery.md": ARTICLE},
                         age_h=cq.ABANDON_H + 1)
        i = self.one(self.run_queue())
        self.assertEqual((i["action"], i["code"]), ("cleanup", "abandoned"))
        self.work_branch("gen/kuhni/2026-12-18-1", {"content/kuhni/2027-01/01-kuhnya-razmery.md": ARTICLE}, 1)
        self.assertEqual(self.one(self.run_queue())["reason"], "in_progress")

    def test_conflicting_branch_is_not_merged(self):
        self.client()
        self.plan("kuhni", [ROW, ROW2])
        self.commit()
        self.work_branch("gen/kuhni/2026-12-18-1", {"content/kuhni/2027-01/01-kuhnya-razmery.md": ARTICLE + "x"},
                         age_h=cq.ABANDON_H + 1)
        self.put("content/kuhni/2027-01/01-kuhnya-razmery.md", ARTICLE)
        self.commit()
        self.assertEqual(self.one(self.run_queue())["code"], "abandoned")

    def test_same_day_rejections_count_by_stamp(self):
        # приемки на 1fee323 п. 2: отказы одной ветки за день различаются временем в имени и все считаются
        self.client()
        self.commit()
        for n in range(cq.MAX_REJECTS):
            self.branch(f"rejected/topics/kuhni/{self.stamp(n + 1)}-2026-12-18", age_h=0.5)
        self.assertEqual(self.one(self.run_queue())["reason"], "stuck")

    def test_expired_rejections_listed_for_deletion(self):
        # срок хранения rejected/ (тексты клиента вне main): старше REJECT_DAYS уходят в expired и не считаются
        self.client()
        self.commit()
        old = f"rejected/gen/kuhni/{self.stamp(cq.REJECT_DAYS * 24 + 1)}-2026-12-01-1"
        self.branch(old, age_h=1)  # вершина свежая, срок считается по времени отказа в имени
        self.work_branch(f"rejected/gen/kuhni/{self.stamp(1)}-2026-12-18-1", {"content/kuhni/x.md": "x"}, age_h=1)
        res = self.run_queue()
        self.assertEqual(res["expired"], [old])
        self.assertEqual(self.one(res)["rejected"], {"gen": 1})
        self.assertIn("expired: " + old, cq.text(res))

    def test_moved_branch_is_only_deleted_and_not_moved_again(self):
        self.client()
        self.commit()
        b = "topics/kuhni/2026-12-18"
        self.work_branch(b, {"content/kuhni/topics/2026-12-18.json": "{}"}, age_h=7)
        self.assertEqual(self.run_queue()["next"]["code"], "abandoned")
        self.git("update-ref", f"refs/remotes/origin/rejected/topics/kuhni/{self.stamp(1)}-2026-12-18",
                 f"refs/remotes/origin/{b}")
        for prs in ((), (b,)):
            nxt = self.run_queue(prs)["next"]
            self.assertEqual((nxt["action"], nxt["code"], nxt["branch"]), ("cleanup", "moved", b))

    def test_same_commit_rejected_for_other_client_or_kind_is_not_moved(self):
        for slug in ("kuhni", "shkafy"):
            self.client(slug)
        self.commit()
        b = "topics/kuhni/2026-12-18"
        self.branch(b, age_h=7)
        for other in ("topics/shkafy", "gen/kuhni"):
            self.git("update-ref", f"refs/remotes/origin/rejected/{other}/{self.stamp(1)}-2026-12-18",
                     f"refs/remotes/origin/{b}")
        self.assertEqual(self.run_queue()["next"]["code"], "abandoned")

    def test_branch_that_cannot_be_deleted_does_not_hold_other_clients(self):
        for slug in ("kuhni", "shkafy"):
            self.client(slug)
        self.commit()
        b = "topics/kuhni/2026-12-18"
        self.branch(b, age_h=7)
        self.assertEqual(self.run_queue()["next"]["branch"], b)
        res = cq.build(self.repo, [], now=self.now, skip=(b,))
        self.assertEqual((res["next"]["slug"], res["next"]["action"]), ("shkafy", "topics"))
        self.assertEqual((self.one(res)["action"], self.one(res)["reason"]), (None, "delete_failed"))

    def test_tips_name_the_commit_the_decision_was_made_on(self):
        self.client()
        self.commit()
        old, claim = f"rejected/topics/kuhni/{self.stamp(8 * 24)}-2026-12-18", "gen/kuhni/2026-12-18-1"
        self.branch(old)
        self.branch(claim, age_h=7)
        self.branch("gen/drugoy/2026-12-18-1")
        sha = lambda b: subprocess.run(["git", "-C", str(self.repo), "rev-parse", f"refs/remotes/origin/{b}"], check=True,
                                       capture_output=True, text=True).stdout.strip()
        res = self.run_queue()
        self.assertEqual((res["next"]["action"], res["expired"]), ("cleanup", [old]))
        self.assertEqual(res["tips"], {old: sha(old), claim: sha(claim)})
        self.assertIn(f"tip: {claim} {sha(claim)}", cq.text(res))

    def test_topics_branch_without_pr_is_claim_in_progress(self):
        self.client()
        self.commit()
        self.branch("topics/kuhni/2026-12-18", age_h=1)
        i = self.one(self.run_queue())
        self.assertEqual((i["action"], i["reason"]), (None, "in_progress"))

    def test_abandoned_claim_is_cleaned_up(self):
        self.client()
        self.commit()
        self.branch("topics/kuhni/2026-12-18", age_h=cq.ABANDON_H + 1)
        i = self.one(self.run_queue())
        self.assertEqual((i["action"], i["branch"]), ("cleanup", "topics/kuhni/2026-12-18"))

    def test_other_clients_branch_does_not_block(self):
        self.client()
        self.commit()
        self.branch("topics/drugoi/2026-12-18")
        self.branch("gen/drugoi/2026-12-18-1")
        self.assertEqual(self.one(self.run_queue(["topics/drugoi/2026-12-18"]))["action"], "topics")

    def test_plan_with_pending_topics_asks_for_articles(self):
        self.topics("kuhni", self.client())
        self.plan("kuhni", [ROW, ROW2])
        self.commit()
        i = self.one(self.run_queue())
        self.assertEqual((i["action"], i["plan_topics"], i["pending"], i["marked"]), ("articles", 2, 2, True))

    def test_index_hold_stops_new_work_but_not_started_one(self):
        self.topics("kuhni", self.client())
        self.plan("kuhni", [ROW, ROW2])
        self.commit()
        pages = self.repo / "content/kuhni/site-pages.tsv"
        pages.write_text(cq.HOLD_MARK + "\n" + pages.read_text(encoding="utf-8"), encoding="utf-8")
        self.commit()
        i = self.one(self.run_queue())
        self.assertEqual((i["action"], i["reason"], i["pending"]), (None, "index_hold", 2))
        self.branch("gen/kuhni/2026-12-18-1")
        self.assertEqual(self.one(self.run_queue(["gen/kuhni/2026-12-18-1"]))["action"], "review")

    def test_unreadable_pages_do_not_break_the_queue(self):
        self.client()
        (self.repo / "content/kuhni/site-pages.tsv").write_bytes("https://a.ru/\tКухни\n".encode("cp1251"))
        self.commit()
        self.assertEqual(self.one(self.run_queue())["action"], "topics")

    def test_written_topic_is_not_pending(self):
        self.client()
        self.plan("kuhni", [ROW, ROW2])
        self.put("content/kuhni/2027-01/01-kuhnya-razmery.md", ARTICLE)
        self.commit()
        self.assertEqual(self.one(self.run_queue())["pending"], 1)

    def test_plan_done(self):
        self.topics("kuhni", self.client(), "2023-01-01", ["кухня на заказ размеры", "фасады для кухни"])
        self.plan("kuhni", [ROW])
        self.put("content/kuhni/2027-01/01-kuhnya-razmery.md", ARTICLE)
        self.commit()
        i = self.one(self.run_queue())
        self.assertEqual((i["action"], i["reason"]), (None, "plan_done"))
        self.assertEqual(i["needs_specialist"], 0)
        self.assertEqual(self.run_queue()["needs_specialist"], [])

    def written_plan(self, *sets, brief=BRIEF):
        """Клиент с планом из одной темы, по которой статья уже есть; sets: (дней назад, запросы набора)."""
        self.client(brief=brief)
        self.plan("kuhni", [ROW])
        self.put("content/kuhni/2027-01/01-kuhnya-razmery.md",
                 ARTICLE.replace("slug:", "primary_query: монтаж кухни\nslug:", 1))
        self.commit()
        sha = hashlib.sha256(brief.encode("utf-8")).hexdigest()
        self.t += 100  # self.now считается от последнего коммита
        for days, queries in sets:
            self.topics("kuhni", sha, self.days_ago(days), queries)
        self.t -= 100
        if sets:
            self.commit()
        return self.one(self.run_queue())

    def test_written_plan_without_topic_set_asks_for_next_set(self):
        i = self.written_plan()
        self.assertEqual((i["action"], i["reason"], i["plan"]), ("topics", None, "ok"))

    def test_used_up_old_set_asks_for_next_set(self):
        """Темы набора в плане (в другой словоформе) и темы статей свободными не считаются."""
        i = self.written_plan((28, ["размеры кухни на заказ", "монтаж кухни"]))
        self.assertEqual(i["action"], "topics")

    def test_next_set_not_more_often_than_limit(self):
        i = self.written_plan((27, ["кухня на заказ размеры"]))
        self.assertEqual((i["action"], i["reason"]), (None, "plan_done"))

    def test_free_topics_in_latest_set_are_enough(self):
        i = self.written_plan((60, ["кухня на заказ размеры"]), (40, ["фасады для кухни"]))
        self.assertEqual((i["action"], i["reason"]), (None, "plan_done"))
        self.assertEqual(self.one(self.run_queue())["topic_set"], True)

    def test_free_topics_of_older_set_do_not_count(self):
        i = self.written_plan((60, ["фасады для кухни"]), (40, ["кухня на заказ размеры"]))
        self.assertEqual(i["action"], "topics")

    def test_unusable_free_topics_do_not_block_next_set_forever(self):
        """Свободная тема есть, но сервер ее не берет: план давно не меняется, набору 28 дней или больше."""
        self.written_plan((28, ["кухня на заказ размеры", "фасады для кухни"]))
        self.assertEqual(self.one(self.run_queue())["reason"], "plan_done")
        for days, action in ((17.9, None), (18.1, "topics")):  # план записан за 10 дней до self.now
            res = cq.build(self.repo, [], now=int(self.now + days * 86400))
            self.assertEqual(self.one(res)["action"], action, days)

    def test_foreign_broken_and_future_sets_do_not_count(self):
        i = self.written_plan((40, ["кухня на заказ размеры"]))
        self.assertEqual(i["action"], "topics")
        self.topics("kuhni", "0" * 64, self.days_ago(5), ["фасады для кухни"])  # другой бриф
        self.put(f"content/kuhni/topics/{self.days_ago(4)}.json", "{")
        self.put(f"content/kuhni/topics/{self.days_ago(3)}.json", "[]")
        sha = hashlib.sha256(BRIEF.encode("utf-8")).hexdigest()
        self.topics("kuhni", sha, self.days_ago(-300), ["фасады для кухни"])  # опечатка в годе
        self.topics("kuhni", sha, "nabor", ["фасады для кухни"])
        self.assertEqual(self.one(self.run_queue())["action"], "topics")

    def test_next_set_respects_human_transfer_and_reject_limit(self):
        self.written_plan()
        self.branch("plan/kuhni/2026-12-18")
        self.assertEqual(self.one(self.run_queue(["plan/kuhni/2026-12-18"]))["reason"], "plan_pr_open")
        for n in range(3):
            self.branch(f"rejected/topics/kuhni/{self.stamp(5 + n)}-2026-12-18")
        self.assertEqual(self.one(self.run_queue())["reason"], "stuck")

    def test_ymyl_topic_without_specialist_is_not_pending(self):
        self.client()
        self.plan("kuhni", [ROW.replace("\tнет данных\tнет", "\tнет данных\tфинансы")])
        self.commit()
        res = self.run_queue()
        i = self.one(res)
        self.assertEqual((i["action"], i["pending"], i["needs_specialist"], i["reason"]),
                         (None, 0, 1, "needs_specialist"))
        self.assertEqual(res["needs_specialist"], ["kuhni"])
        self.assertEqual(res["stuck"], [])
        self.assertIsNone(res["next"])

    def test_written_ymyl_topic_does_not_need_specialist(self):
        self.topics("kuhni", self.client(), "2023-01-01", ["фасады для кухни"])
        self.plan("kuhni", [ROW.replace("\tнет данных\tнет", "\tнет данных\tфинансы")])
        self.put("content/kuhni/2027-01/01-kuhnya-razmery.md", ARTICLE)
        self.commit()
        res = self.run_queue()
        i = self.one(res)
        self.assertEqual((i["reason"], i["pending"], i["needs_specialist"]), ("plan_done", 0, 0))
        self.assertEqual(res["needs_specialist"], [])

    def test_ymyl_with_specialist_is_available(self):
        self.client(brief=BRIEF + "\n## Опыт компании\nСпециалист: финансовый аналитик\n")
        self.plan("kuhni", [ROW.replace("\tнет данных\tнет", "\tнет данных\tфинансы")])
        self.commit()
        res = self.run_queue()
        i = self.one(res)
        self.assertEqual((i["action"], i["pending"], i["needs_specialist"]), ("articles", 1, 0))
        self.assertEqual(res["needs_specialist"], [])

    def test_mixed_plan_keeps_available_work_and_reports_specialist(self):
        self.client()
        self.plan("kuhni", [ROW, ROW2.replace("\tнет данных\tнет", "\tнет данных\tфинансы")])
        self.commit()
        res = self.run_queue()
        i = self.one(res)
        self.assertEqual((i["action"], i["pending"], i["needs_specialist"]), ("articles", 1, 1))
        self.assertEqual(res["needs_specialist"], ["kuhni"])
        self.assertEqual(res["stuck"], [])
        self.assertEqual(res["next"]["slug"], "kuhni")

    def test_specialist_is_local_to_one_client_and_not_in_output(self):
        row = ROW.replace("\tнет данных\tнет", "\tнет данных\tфинансы")
        self.client()
        self.client("other", brief=BRIEF + "\nСпециалист: финансовый аналитик\n")
        for slug in ("kuhni", "other"):
            self.plan(slug, [row])
        self.commit()
        res = self.run_queue()
        self.assertEqual(res["needs_specialist"], ["kuhni"])
        self.assertEqual(res["next"]["slug"], "other")
        self.assertIn("needs_specialist=1", cq.text(res))
        for output in (cq.text(res), json.dumps(res, ensure_ascii=False)):
            for private in ("финансовый аналитик", "кухня на заказ размеры", "финансы"):
                self.assertNotIn(private, output)

    def test_specialist_and_plan_error_marks_survive_open_branch(self):
        # приемка PR 1088, З1: на время проверки PR отметка «нужен человек» не исчезает, выбор работы прежний
        self.client()
        self.plan("kuhni", [ROW, ROW2.replace("\tнет данных\tнет", "\tнет данных\tфинансы")])
        self.client("bad")
        self.plan("bad", ["Bad Slug\tзапрос\t" + CARD])
        self.commit()
        self.branch("gen/kuhni/2026-12-18-1")
        self.branch("gen/bad/2026-12-18-1")
        for prs, reason in ((["gen/kuhni/2026-12-18-1", "gen/bad/2026-12-18-1"], None), ([], "in_progress")):
            with self.subTest(prs=prs):
                res = self.run_queue(prs)
                self.assertEqual((res["needs_specialist"], res["plan_error"], res["stuck"]), (["kuhni"], ["bad"], []))
                for slug in ("kuhni", "bad"):
                    i = self.one(res, slug)
                    self.assertEqual((i["action"], i["reason"]), ("review" if prs else None, reason))
                self.assertIn("needs_specialist: kuhni\nplan_error: bad", cq.text(res))

    def test_open_gen_pr_means_review_first(self):
        self.client()
        self.plan("kuhni", [ROW, ROW2])
        self.commit()
        self.branch("gen/kuhni/2026-12-18-1")
        i = self.one(self.run_queue(["gen/kuhni/2026-12-18-1"]))
        self.assertEqual((i["action"], i["branch"]), ("review", "gen/kuhni/2026-12-18-1"))

    def test_claim_without_pr_blocks_second_author(self):
        # приемка «сломай» п. 2: второй запуск не берет те же темы, пока ветка первого жива
        self.client()
        self.plan("kuhni", [ROW, ROW2])
        self.commit()
        self.assertEqual(self.one(self.run_queue())["action"], "articles")
        self.branch("gen/kuhni/2026-12-18-1", age_h=0.1)
        i = self.one(self.run_queue())
        self.assertEqual((i["action"], i["reason"]), (None, "in_progress"))
        self.assertIsNone(self.run_queue()["next"])

    def test_two_claims_second_is_cleaned(self):
        self.client()
        self.plan("kuhni", [ROW])
        self.commit()
        self.branch("gen/kuhni/2026-12-18-1", age_h=0.1)
        self.branch("gen/kuhni/2026-12-18-2", age_h=0.1)
        i = self.one(self.run_queue())
        self.assertEqual((i["action"], i["branch"]), ("cleanup", "gen/kuhni/2026-12-18-2"))

    def test_pr_without_verdict_too_long_is_stuck_and_others_proceed(self):
        # приемка «сломай» п. 1: зависший PR одного клиента не держит остальных
        self.client("a-client")
        self.plan("a-client", [ROW])
        self.client("b-client")
        self.commit()
        self.branch("gen/a-client/2026-12-18-1", age_h=cq.STUCK_H + 1)
        res = self.run_queue(["gen/a-client/2026-12-18-1"])
        self.assertEqual(self.one(res, "a-client")["reason"], "stuck")
        self.assertEqual(res["stuck"], ["a-client"])
        self.assertEqual((res["next"]["action"], res["next"]["slug"]), ("topics", "b-client"))

    def test_rejected_attempts_limit_takes_client_out(self):
        self.client()
        self.commit()
        for n in range(cq.MAX_REJECTS - 1):
            self.branch(f"rejected/topics/kuhni/2026-12-1{n}", age_h=2)
        self.assertEqual(self.one(self.run_queue())["action"], "topics")
        self.branch("rejected/topics/kuhni/2026-12-19", age_h=2)
        i = self.one(self.run_queue())
        self.assertEqual((i["action"], i["reason"]), (None, "stuck"))

    def test_old_rejections_do_not_count(self):
        self.client()
        self.commit()
        for n in range(cq.MAX_REJECTS):
            self.branch(f"rejected/topics/kuhni/old-{n}", age_h=cq.REJECT_DAYS * 24 + 1)
        self.assertEqual(self.one(self.run_queue())["action"], "topics")

    def no_services(self, slug="kuhni", age_h=1.0):
        name = f"rejected/topics/{slug}/{self.stamp(age_h)}-no_services-2026-12-18"
        self.branch(name, age_h=age_h)
        return name

    def test_failed_topic_set_does_not_overtake_articles(self):
        self.client("a-empty")
        self.client("b-articles")
        self.plan("b-articles", [ROW])
        self.commit()
        self.assertEqual(self.run_queue()["next"]["slug"], "a-empty")
        self.branch(f"rejected/topics/a-empty/{self.stamp(1)}-2026-12-18")
        self.assertEqual(self.run_queue()["next"]["slug"], "b-articles")
        # общий круг: у клиента со статьями работа была позже, очередь доходит и до повтора
        self.branch(f"rejected/gen/b-articles/{self.stamp(0.5)}-2026-12-18-1")
        self.assertEqual((self.run_queue()["next"]["slug"], self.run_queue()["next"]["action"]), ("a-empty", "topics"))

    def test_rejected_articles_do_not_lower_topic_set(self):
        self.client("a-topics")
        self.client("b-articles")
        self.plan("b-articles", [ROW])
        self.commit()
        self.branch(f"rejected/gen/a-topics/{self.stamp(1)}-2026-12-18-1")
        self.assertEqual(self.run_queue()["next"]["slug"], "a-topics")

    def test_no_services_holds_topics_until_brief_changes(self):
        self.client()
        self.commit()
        mark = self.no_services(age_h=1)
        res = self.run_queue()
        self.assertEqual((res["next"], self.one(res)["reason"], res["no_services"]), (None, "no_services", ["kuhni"]))
        self.assertIn("no_services: kuhni", cq.text(res))
        self.git("update-ref", "-d", f"refs/remotes/origin/{mark}")
        old = self.no_services(age_h=60 * 24)  # срок rejected/ вышел, отметка держится
        res = self.run_queue()
        self.assertEqual((res["next"], res["expired"], res["no_services"]), (None, [], ["kuhni"]))
        self.client(brief=BRIEF + "\nУслуга: замер.\n")
        self.commit()
        res = self.run_queue()
        self.assertEqual((res["next"]["action"], res["expired"], res["no_services"]), ("topics", [old], []))
        self.assertIn(old, res["tips"])

    def test_no_services_branch_with_files_expires(self):
        # тексты клиента вне main дольше срока не хранятся, даже под именем отметки
        self.client()
        self.commit()
        old = f"rejected/topics/kuhni/{self.stamp(8 * 24)}-no_services-2026-12-18"
        self.work_branch(old, {"content/kuhni/topics/2026-12-18.json": "{}"})
        self.assertEqual(self.run_queue()["expired"], [old])

    def test_no_services_branch_with_reverted_files_expires(self):
        self.client()
        self.commit()
        old = f"rejected/topics/kuhni/{self.stamp(8 * 24)}-no_services-2026-12-18"
        self.work_branch(old, {"content/kuhni/topics/2026-12-18.json": "{}"})
        self.git("update-ref", "refs/tmp/with-file", f"refs/remotes/origin/{old}")
        sha = subprocess.run(["git", "-C", str(self.repo), "commit-tree", "HEAD^{tree}", "-p", "refs/tmp/with-file",
                              "-m", "откат"], check=True, env=GIT_ENV, capture_output=True, text=True).stdout.strip()
        self.git("update-ref", f"refs/remotes/origin/{old}", sha)
        self.assertEqual(self.run_queue()["expired"], [old])

    def test_topic_rejections_of_old_brief_do_not_count(self):
        self.client()
        self.commit()
        self.no_services()
        for n in range(cq.MAX_REJECTS):
            self.branch(f"rejected/topics/kuhni/{self.stamp(n + 2)}-2026-12-18")
        self.client(brief=BRIEF + "\nУслуга: замер.\n")
        self.commit()
        i = self.one(self.run_queue())
        self.assertEqual((i["action"], i["reason"], i["rejected"]), ("topics", None, {}))

    def test_rejection_that_touched_brief_still_counts(self):
        # приемка «сломай»: правка брифа в самой ветке не должна обходить предел отказов
        self.client()
        self.commit()
        for n in range(cq.MAX_REJECTS):
            self.work_branch(f"rejected/topics/kuhni/{self.stamp(n + 1)}-2026-12-18",
                             {"content/kuhni/brief-public.md": BRIEF + " "})
        self.assertEqual(self.one(self.run_queue())["reason"], "stuck")

    def test_no_services_survives_new_pages_and_later_rejections(self):
        self.client()
        self.commit()
        self.no_services(age_h=5)
        for n in range(cq.MAX_REJECTS):
            self.branch(f"rejected/topics/kuhni/{self.stamp(n + 1)}-topics_failed-x")
        self.put("content/kuhni/site-pages.tsv", "https://kuhni.example/novaya\tНовая\tНовая\n")
        self.commit()
        res = self.run_queue()
        self.assertEqual((self.one(res)["reason"], res["no_services"]), ("no_services", ["kuhni"]))

    def test_article_rejections_count_after_brief_change(self):
        self.client()
        self.plan("kuhni", [ROW])
        self.commit()
        for n in range(cq.MAX_REJECTS):
            self.work_branch(f"rejected/gen/kuhni/{self.stamp(n + 1)}-2026-12-18-1", {"content/kuhni/x.md": "x"})
        self.client(brief=BRIEF + "\nУслуга: замер.\n")
        self.plan("kuhni", [ROW, ROW2])
        self.commit()
        self.assertEqual(self.one(self.run_queue())["reason"], "stuck")

    def test_no_services_leaves_list_when_set_exists(self):
        sha = self.client()
        self.commit()
        self.no_services()
        self.topics("kuhni", sha)
        self.commit()
        res = self.run_queue()
        self.assertEqual((self.one(res)["reason"], res["no_services"]), ("waiting_plan", []))

    def test_no_services_is_listed_while_it_holds_next_set(self):
        # приемка «документы», Д3: набор по брифу есть, план написан, следующий набор держит отметка: человек это видит
        self.written_plan((28, ["размеры кухни на заказ", "монтаж кухни"]))
        self.no_services()
        res = self.run_queue()
        self.assertEqual((self.one(res)["reason"], res["no_services"]), ("no_services", ["kuhni"]))

    def test_set_for_old_brief_does_not_hide_no_services(self):
        self.client()
        self.plan("kuhni", [ROW])
        self.topics("kuhni", "0" * 64)
        self.commit()
        self.no_services()
        res = self.run_queue()
        self.assertEqual((self.one(res)["action"], res["no_services"]), ("articles", ["kuhni"]))

    def test_no_services_of_removed_client_expires(self):
        self.client()
        self.client("shkafy")
        self.commit()
        old = self.no_services(age_h=8 * 24)
        self.git("rm", "-rq", "content/kuhni")
        self.commit()
        res = self.run_queue()
        self.assertEqual((res["expired"], res["no_services"]), ([old], []))

    def test_no_services_keeps_existing_plan_and_other_kinds(self):
        self.client()
        self.plan("kuhni", [ROW])
        self.client("shkafy")
        self.commit()
        self.no_services()
        self.branch(f"rejected/gen/shkafy/{self.stamp(1)}-no_services-1")  # отметка только у вида topics
        res = self.run_queue()
        self.assertEqual((self.one(res)["action"], self.one(res, "shkafy")["action"]), ("articles", "topics"))
        self.assertEqual(res["no_services"], ["kuhni"])

    def test_article_rejections_limit(self):
        self.client()
        self.plan("kuhni", [ROW])
        self.commit()
        for n in range(cq.MAX_REJECTS):
            self.work_branch(f"rejected/gen/kuhni/2026-12-18-{n}", {f"content/kuhni/x{n}.md": "x"}, age_h=1)
        self.assertEqual(self.one(self.run_queue())["reason"], "stuck")

    def test_partial_rejections_do_not_take_client_out(self):
        self.client()
        self.plan("kuhni", [ROW])
        self.commit()
        for n in range(cq.MAX_REJECTS):
            self.branch(f"rejected/gen/kuhni/{self.stamp(n + 1)}-partial-{n}-2026-12-18-1", age_h=1)
        self.assertEqual(self.one(self.run_queue())["action"], "articles")

    def hard_topic(self, times, age_h=1.0, name="partial-7-x"):
        path = "content/kuhni/2027-01/07-kuhnya-razmery.md"
        for n in range(times):
            self.work_branch(f"rejected/gen/kuhni/{self.stamp(age_h + n)}-{name}", {path: ARTICLE + str(n)}, age_h=age_h)

    def test_topic_rejected_too_often_is_skipped_and_others_go_on(self):
        self.client()
        self.plan("kuhni", [ROW, ROW2])
        self.commit()
        self.hard_topic(cq.MAX_REJECTS - 1)
        self.assertEqual(self.one(self.run_queue())["skip_topics"], [])
        self.hard_topic(cq.MAX_REJECTS)
        i = self.one(self.run_queue())
        self.assertEqual((i["action"], i["skip_topics"]), ("articles", ["kuhnya-razmery"]))
        self.assertEqual(self.run_queue()["hard_topics"], ["kuhni"])

    def test_model_is_opus_after_two_rejections_of_topic(self):
        self.client()
        self.plan("kuhni", [ROW, ROW2])
        self.commit()
        self.assertEqual(self.one(self.run_queue())["model"], "sonnet")
        self.hard_topic(1)
        self.assertEqual(self.one(self.run_queue())["model"], "sonnet")
        self.hard_topic(cq.OPUS_AFTER)
        res = self.run_queue()
        self.assertEqual(self.one(res)["model"], "opus")
        self.assertIn("model=opus", cq.text(res))
        self.hard_topic(cq.MAX_REJECTS)  # тема пропускается: остальные снова пишет Sonnet
        self.assertEqual(self.one(self.run_queue())["model"], "sonnet")

    def test_model_looks_only_at_topics_of_this_run(self):
        self.client()
        rows = [ROW.replace("kuhnya-razmery", f"tema-{i}").replace("кухня на заказ", f"тема{i}") for i in range(cq.RUN_TOPICS)]
        self.plan("kuhni", [*rows, ROW])
        self.commit()
        self.hard_topic(cq.OPUS_AFTER)
        self.assertEqual(self.one(self.run_queue())["model"], "sonnet")
        self.plan("kuhni", [*rows[1:], ROW])
        self.commit()
        self.assertEqual(self.one(self.run_queue())["model"], "opus")

    def test_model_is_opus_for_sensitive_update_and_calculation(self):
        asset = ROW.split("\t")[3]
        for row in (ROW.replace("\tнет данных\tнет", "\tнет данных\tфинансы"), ROW.replace("\tновая\t", "\tобновление kuhni\t"),
                    ROW.replace(asset, "Расчет стоимости по шагам")):
            with self.subTest(row=row):
                self.assertNotEqual(row, ROW)
                self.client(brief=BRIEF + "\nСпециалист: финансовый аналитик\n")
                self.plan("kuhni", [row])
                self.commit()
                self.assertEqual(self.one(self.run_queue())["model"], "opus")

    def test_whole_rejections_also_count_for_topic(self):
        self.client()
        self.plan("kuhni", [ROW, ROW2])
        self.commit()
        self.hard_topic(1, name="2026-12-18-1")
        self.hard_topic(cq.MAX_REJECTS - 1, age_h=5)
        self.assertEqual(self.one(self.run_queue())["skip_topics"], ["kuhnya-razmery"])

    def only_hard(self, *sets):
        """Одна тема плана написана, вторая трижды не прошла проверку; sets: (дней назад, запросы набора)."""
        self.client()
        self.plan("kuhni", [ROW, ROW2])
        self.put("content/kuhni/2027-01/01-kuhnya-zamer.md", ARTICLE.replace("kuhnya-razmery", "kuhnya-zamer"))
        self.t += 100
        for days, queries in sets:
            self.topics("kuhni", hashlib.sha256(BRIEF.encode("utf-8")).hexdigest(), self.days_ago(days), queries)
        self.t -= 100
        self.commit()
        self.hard_topic(cq.MAX_REJECTS, name="2026-12-18-1")  # отказ всему PR, а не части статей
        return self.run_queue()

    def test_plan_without_a_single_article_is_stuck(self):
        """Не прошла ни одна тема плана: дело не в теме, новый набор не поможет."""
        self.client()
        self.plan("kuhni", [ROW])
        self.commit()
        self.hard_topic(cq.MAX_REJECTS)
        res = self.run_queue()
        self.assertEqual((self.one(res)["action"], res["stuck"]), (None, ["kuhni"]))
        self.assertEqual((self.one(res)["skip_topics"], res["hard_topics"]), (["kuhnya-razmery"], []))

    def test_only_hard_topics_left_asks_for_next_set(self):
        res = self.only_hard((8, ["кухня на заказ размеры"]))
        i = self.one(res)
        self.assertEqual((i["action"], i["reason"], res["stuck"]), ("topics", None, []))
        self.assertEqual((i["skip_topics"], res["hard_topics"]), (["kuhnya-razmery"], ["kuhni"]))

    def test_only_hard_topics_left_without_any_set(self):
        self.assertEqual(self.one(self.only_hard())["action"], "topics")

    def test_only_hard_topics_left_set_has_free_topics(self):
        """Следующий план сервер соберет из прежнего набора: новый не нужен, пока не вышел обычный срок."""
        res = self.only_hard((8, ["кухня на заказ размеры", "фасады для кухни"]))
        self.assertEqual((self.one(res)["reason"], res["stuck"], res["hard_topics"]), ("plan_done", [], ["kuhni"]))

    def test_only_hard_topics_left_new_set_is_not_repeated(self):
        self.assertEqual(self.one(self.only_hard((6, ["кухня на заказ размеры"])))["reason"], "plan_done")

    def test_hard_topics_and_failed_set_need_a_human(self):
        self.only_hard()
        for n in range(cq.MAX_REJECTS):
            self.branch(f"rejected/topics/kuhni/{self.stamp(5 + n)}-2026-12-18")
        res = self.run_queue()
        self.assertEqual((res["stuck"], res["hard_topics"]), (["kuhni"], []))

    def test_rejections_of_previous_plan_do_not_hold_the_next_one(self):
        self.only_hard()
        self.t = int(self.now - 1800)  # новый план пришел после отказов
        now = self.t + 3600
        self.plan("kuhni", [ROW, "kuhnya-ruchki\tручки для кухни\t" + CARD])
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "plan")
        i = self.one(cq.build(self.repo, [], now=now))
        self.assertEqual((i["action"], i["skip_topics"]), ("articles", ["kuhnya-razmery"]))

    def test_hard_topics_listed_while_pr_is_open(self):
        self.client()
        self.plan("kuhni", [ROW, ROW2])
        self.commit()
        self.hard_topic(cq.MAX_REJECTS)
        self.branch("gen/kuhni/2026-12-18-1", age_h=1)
        res = self.run_queue(["gen/kuhni/2026-12-18-1"])
        self.assertEqual((self.one(res)["action"], res["hard_topics"]), ("review", ["kuhni"]))
        self.plan("kuhni", [ROW])  # других тем не осталось: отметка не должна мигать
        self.commit()
        self.assertEqual(self.run_queue(["gen/kuhni/2026-12-18-1"])["hard_topics"], ["kuhni"])

    def test_old_topic_rejections_do_not_count(self):
        self.client()
        self.plan("kuhni", [ROW])
        self.commit()
        self.hard_topic(cq.MAX_REJECTS, age_h=cq.REJECT_DAYS * 24 + 1)
        self.assertEqual(self.one(self.run_queue())["action"], "articles")

    def test_foreign_files_in_rejected_branch_do_not_count(self):
        self.client()
        self.plan("kuhni", [ROW])
        self.commit()
        for n in range(cq.MAX_REJECTS):
            self.work_branch(f"rejected/gen/kuhni/{self.stamp(n + 1)}-partial-1-x",
                             {"content/drugoy/2027-01/07-kuhnya-razmery.md": ARTICLE})
        self.assertEqual(self.one(self.run_queue())["skip_topics"], [])

    def test_tasks_of_one_run(self):
        for n in range(cq.TASKS + 3):
            self.client(f"art-{n:02}")
            self.plan(f"art-{n:02}", [ROW])
        for n in range(3):
            self.client(f"top-{n}")
        self.commit()
        tasks = self.run_queue()["tasks"]
        self.assertEqual(len(tasks), cq.TASKS)
        self.assertEqual(len({t["slug"] for t in tasks}), cq.TASKS)
        self.assertEqual([t["action"] for t in tasks], ["topics"] + ["articles"] * (cq.TASKS - 1))

    def test_cleanup_goes_alone_and_whole(self):
        for slug in ("a-art", "b-old", "c-old"):
            self.client(slug)
            self.plan(slug, [ROW])
        self.commit()
        for slug in ("b-old", "c-old"):
            self.branch(f"gen/{slug}/2026-12-18-1", age_h=cq.ABANDON_H + 1)
        self.assertEqual([(t["action"], t["slug"]) for t in self.run_queue()["tasks"]],
                         [("cleanup", "b-old"), ("cleanup", "c-old")])
        again = cq.build(self.repo, [], now=self.now, cleanup=False)["tasks"]
        self.assertEqual([(t["action"], t["slug"]) for t in again], [("articles", "a-art")])
        buf = io.StringIO()
        with redirect_stdout(buf):
            cq.main(["--repo", str(self.repo), "--json", "--no-cleanup"])
        self.assertNotIn("cleanup", [t["action"] for t in json.loads(buf.getvalue())["tasks"]])

    def test_broken_runs_have_their_own_limit(self):
        self.client()
        self.plan("kuhni", [ROW])
        self.commit()
        for n in range(cq.MAX_BREAKS - 1):
            self.branch(f"rejected/gen/kuhni/{self.stamp(n + 1)}-2026-12-18-1", age_h=1)
        self.assertEqual(self.one(self.run_queue())["action"], "articles")
        self.branch(f"rejected/gen/kuhni/{self.stamp(20)}-2026-12-18-1", age_h=1)
        self.assertEqual(self.one(self.run_queue())["reason"], "stuck")

    def test_partial_tip_is_not_moved_work(self):
        # вершина с принятыми статьями лежит в partial: открытый PR с ней снимать нельзя, в нем пройденные статьи
        self.client()
        self.plan("kuhni", [ROW])
        self.commit()
        self.branch("gen/kuhni/2026-12-18-1", age_h=1)
        self.git("update-ref", f"refs/remotes/origin/rejected/gen/kuhni/{self.stamp(1)}-partial-5-2026-12-18-1",
                 "refs/remotes/origin/gen/kuhni/2026-12-18-1")
        self.assertEqual(self.one(self.run_queue(["gen/kuhni/2026-12-18-1"]))["action"], "review")

    def test_leftover_of_trimmed_pr_is_only_removed(self):
        self.client()
        self.plan("kuhni", [ROW, ROW2])
        self.commit()
        ref = "gen/kuhni/2026-12-18-1"
        files = {f"content/kuhni/2027-01/0{n}-x{n}.md": ARTICLE for n in (7, 8)}
        self.work_branch(ref, files, age_h=1)
        tip = f"refs/remotes/origin/{ref}"
        self.git("update-ref", f"refs/remotes/origin/rejected/gen/kuhni/{self.stamp(1)}-partial-5-2026-12-18-1", tip)
        reviewed = f"refs/remotes/origin/rejected/gen/kuhni/{self.stamp(1)}-partial-5-2026-12-18-1"
        self.work_branch(ref, {"content/kuhni/2027-01/09-x9.md": ARTICLE}, age_h=1, parent=tip)
        self.assertEqual(self.one(self.run_queue())["reason"], "in_progress")  # новое поверх проверенного не терять
        self.work_branch("tmp", dict([next(iter(files.items()))]), age_h=1)
        tree = subprocess.run(["git", "-C", str(self.repo), "commit-tree", "refs/remotes/origin/tmp^{tree}", "-p", reviewed,
                               "-m", "Убраны"], check=True, env=GIT_ENV, capture_output=True, text=True).stdout.strip()
        self.git("update-ref", tip, tree)
        self.assertEqual(self.one(self.run_queue([ref]))["action"], "review")
        i = self.one(self.run_queue())
        self.assertEqual((i["action"], i["code"]), ("cleanup", "moved"))

    def test_round_robin_least_recent_first(self):
        # приемка «сломай»: один клиент с длинным планом не держит остальных
        self.client("a-busy")
        self.plan("a-busy", [ROW, ROW2])
        self.client("b-quiet")
        self.plan("b-quiet", [ROW, ROW2])
        self.commit()
        self.branch("rejected/gen/a-busy/2026-12-18-1", age_h=0.5)  # у a недавно была работа
        self.assertEqual(self.run_queue()["next"]["slug"], "b-quiet")

    def test_plan_older_than_brief_is_stale(self):
        self.client()
        self.plan("kuhni", [ROW])
        self.commit()
        self.client(brief=BRIEF + "\nНовый факт.\n")
        self.commit()
        i = self.one(self.run_queue())
        self.assertEqual(i["plan"], "stale")
        self.assertEqual(i["action"], "topics")  # набора по новому брифу нет: новый план начинается с него

    def test_brief_after_plan_same_second_or_backdated_is_stale(self):
        self.client()
        self.plan("kuhni", [ROW])
        self.commit()
        previous = self.t
        for offset in (0, -3600):
            with self.subTest(offset=offset):
                self.t = previous + offset - 100  # commit() прибавляет 100 секунд
                self.topics("kuhni", self.client(brief=BRIEF + str(offset)))
                self.commit()
                result = self.run_queue()
                self.assertEqual(self.one(result)["reason"], "plan_stale")
                self.assertIsNone(result["next"])

    def test_brief_returned_to_plan_version_makes_plan_current(self):
        # приемки PR 1089 и 1090, З1: бриф А с планом, бриф Б, снова А. Сервер план не перевыдаст, отметка та же
        self.topics("kuhni", self.client())
        self.plan("kuhni", [ROW])
        self.commit()
        self.topics("kuhni", self.client(brief=BRIEF + "\nДругая версия.\n"), name="2026-12-19")
        self.commit()
        self.assertEqual(self.one(self.run_queue())["reason"], "plan_stale")
        self.client()
        self.commit()
        self.assertEqual(self.one(self.run_queue())["action"], "articles")

    def test_order_follows_first_parent_chain(self):
        # решение: порядок задает первая родительская цепочка main, а не коммиты внутри влитой ветки
        self.topics("kuhni", self.client(brief=BRIEF + "\nПрежний факт.\n"))
        self.plan("kuhni", [ROW])
        self.commit()
        main = subprocess.run(["git", "-C", str(self.repo), "branch", "--show-current"], check=True,
                              capture_output=True, text=True).stdout.strip()
        self.git("checkout", "-q", "-b", "side")
        self.plan("kuhni", [ROW, ROW2])
        self.commit()
        self.topics("kuhni", self.client(), name="2026-12-19")
        self.commit()
        self.git("checkout", "-q", main)
        self.put("content/kuhni/note.txt", "main ушел вперед")
        self.commit()
        self.t += 100
        self.git("merge", "-q", "--no-ff", "-m", "слияние брифа и плана вместе", "side")
        self.assertEqual(self.one(self.run_queue())["action"], "articles")

    def test_deeply_nested_topic_set_does_not_stop_queue(self):
        self.client("bad")
        self.put("content/bad/topics/2026-12-18.json", "[" * 200_000)
        self.client("other")
        self.commit()
        res = self.run_queue()
        self.assertEqual([i["action"] for i in res["clients"]], ["topics", "topics"])

    def test_plan_after_brief_with_older_clock_is_current(self):
        self.client()
        self.commit()
        self.t -= 3600
        self.plan("kuhni", [ROW])
        self.commit()
        self.assertEqual(self.one(self.run_queue())["action"], "articles")

    def test_bad_brief_does_not_stop_other_clients(self):
        for slug, raw in (("empty", b"  \n"), ("bad", b"\xff")):
            self.client(slug)
            self.plan(slug, [ROW])
            (self.repo / "content" / slug / "brief-public.md").write_bytes(raw)
        self.client("other")
        self.commit()
        result = self.run_queue()
        self.assertEqual(result["next"]["slug"], "other")
        for slug in ("empty", "bad"):
            self.assertEqual(self.one(result, slug)["reason"], "no_input")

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
        res = self.run_queue()
        i = self.one(res)
        self.assertEqual((i["action"], i["reason"], i["plan"]), (None, "plan_error", "error"))
        self.assertEqual(res["plan_error"], ["kuhni"])  # человек видит остановку в Issue очереди

    def test_order_review_merge_topics_articles(self):
        self.client("a-articles")
        self.plan("a-articles", [ROW])
        self.client("b-topics")
        self.client("c-review")
        self.plan("c-review", [ROW])
        self.client("d-merge")
        self.commit()
        self.branch("gen/c-review/2026-12-18-1")
        self.branch("topics/d-merge/2026-12-18")
        res = self.run_queue(["gen/c-review/2026-12-18-1", "topics/d-merge/2026-12-18"])
        self.assertEqual(res["next"]["slug"], "c-review")
        res = self.run_queue(["topics/d-merge/2026-12-18"])
        self.assertEqual(res["next"]["slug"], "d-merge")
        self.git("update-ref", "-d", "refs/remotes/origin/gen/c-review/2026-12-18-1")
        self.git("update-ref", "-d", "refs/remotes/origin/topics/d-merge/2026-12-18")
        self.assertEqual(self.run_queue()["next"]["slug"], "b-topics")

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
        self.assertNotIn("Новый факт", out)
        for secret in ("кухни на заказ", "кухня на заказ размеры", "таблица размеров"):
            self.assertNotIn(secret, out)
        self.assertEqual(json.loads(out)["next"]["action"], "articles")

    def test_without_git_history_plan_is_not_dispatched(self):
        self.client()
        self.plan("kuhni", [ROW])  # не закоммичено: времени коммита нет
        result = self.run_queue()
        self.assertEqual(self.one(result)["reason"], "plan_error")
        self.assertIsNone(result["next"])

    def test_shallow_clone_does_not_authorize_old_plan(self):
        self.client()
        self.plan("kuhni", [ROW])
        self.commit()
        self.client(brief=BRIEF + "Новые сведения")
        self.commit()
        with tempfile.TemporaryDirectory() as dest:
            self.git("clone", "--depth", "1", self.repo.as_uri(), dest)
            result = cq.build(Path(dest), [], now=self.now)
            self.assertEqual(self.one(result)["reason"], "plan_error")
            self.assertIsNone(result["next"])

    def test_unreadable_or_incomplete_plan_does_not_stop_other_clients(self):
        for slug, raw in (("bad", b"\xff"), ("empty", b"# slug\n"), ("short", b"slug\tquery\n")):
            self.client(slug)
            self.plan(slug, [ROW])
            (self.repo / "content" / slug / "plan.tsv").write_bytes(raw)
        self.client("other")
        self.commit()
        result = self.run_queue()
        self.assertEqual(result["next"]["slug"], "other")
        for slug in ("bad", "empty", "short"):
            self.assertEqual(self.one(result, slug)["reason"], "plan_error")

    def test_uncommitted_brief_does_not_authorize_old_plan(self):
        self.client()
        self.plan("kuhni", [ROW])
        self.commit()
        self.client(brief=BRIEF + "Новые сведения")
        self.assertEqual(self.one(self.run_queue())["reason"], "plan_error")


class Improve(Base):
    """Новые заголовки вышедших страниц (docs/PAGE-IMPROVE.md, раздел 3)."""

    def tasks(self, *ids, slug="kuhni"):
        self.put(f"content/{slug}/improve-tasks.json", json.dumps({"schema": 1, "tasks": [{"id": i} for i in ids]}))

    def answers(self, name, *ids, slug="kuhni"):
        self.put(f"content/{slug}/improve/{name}.json", json.dumps({"schema": 1, "answers": [{"id": i} for i in ids]}))

    def action(self, prs=(), slug="kuhni"):
        item = self.one(self.run_queue(prs), slug)
        return item["action"], item["reason"], item.get("code")

    def writing(self):
        self.client()
        self.plan("kuhni", [ROW])

    def test_open_task_goes_before_articles_once_a_day(self):
        self.writing()
        self.tasks("a", "b")
        self.commit()
        self.assertEqual(self.action(), ("improve", None, None))
        self.t += 10 * 86400
        self.answers("2023-11-24", "a")
        self.commit()
        self.t -= 10 * 86400  # now = этот коммит: с последних заголовков дня еще не прошло
        self.assertEqual(self.action()[0], "articles")
        self.t += 21 * 3600
        self.assertEqual(self.action()[0], "improve")

    def test_all_answered_or_no_tasks(self):
        self.writing()
        self.tasks("a", "b")
        self.answers("2023-11-14", "a")
        self.answers("2023-11-14-2", "b")
        self.commit()
        self.assertEqual(self.action()[0], "articles")
        self.tasks()
        self.commit()
        self.assertEqual(self.action()[0], "articles")

    def test_broken_files_do_not_stop_the_queue(self):
        self.writing()
        for text in ("{", "[]", '{"schema": 1, "tasks": [1]}', '{"schema": 1, "tasks": {"a": 1}}'):
            self.put("content/kuhni/improve-tasks.json", text)
            self.commit()
            self.assertEqual(self.action()[0], "articles", text)
        self.tasks("a")
        self.put("content/kuhni/improve/2023-11-14.json", "{")
        self.commit()
        self.assertEqual(self.action()[0], "improve")

    def test_published_pages_do_not_wait_for_the_brief_or_the_index(self):
        self.client(pages=False)
        self.tasks("a")
        self.commit()
        self.assertEqual(self.action(), ("improve", None, None))
        self.put("content/kuhni/site-pages.tsv", cq.HOLD_MARK + "\nhttps://kuhni.example/\tГлавная\tКухни\n")
        self.commit()
        self.assertEqual(self.action()[0], "improve")

    def test_pull_request_is_checked_and_never_blocks_the_client(self):
        self.writing()
        self.tasks("a")
        self.commit()
        name = "improve/kuhni/2023-11-24"
        self.work_branch(name, {"content/kuhni/improve/2023-11-24.json": "{}"})
        self.assertEqual(self.action(), (None, "in_progress", None))
        self.assertEqual(self.action([name]), ("merge_improve", None, None))
        self.work_branch(name, {"content/kuhni/improve/2023-11-24.json": "{}"}, age_h=cq.STUCK_H + 1)
        self.assertEqual(self.action([name]), ("cleanup", None, "abandoned"))
        self.assertEqual(self.run_queue([name])["stuck"], [])

    def test_three_failures_give_way_to_articles(self):
        self.writing()
        self.tasks("a")
        self.commit()
        for n in range(cq.MAX_REJECTS):
            self.assertEqual(self.action()[0], "improve")
            self.work_branch(f"rejected/improve/kuhni/{self.stamp(0)}-x{n}",
                             {f"content/kuhni/improve/2023-11-2{n}.json": "{}"})
            self.assertEqual(self.action()[0], "articles")  # неудачная попытка тоже занимает место: раз в день
            self.t += (cq.IMPROVE_EVERY_H + 1) * 3600
        self.assertEqual(self.action()[0], "articles")
        self.assertEqual(self.run_queue()["stuck"], [])
        self.t += (cq.REJECT_DAYS + 1) * 86400
        res = self.run_queue()
        self.assertEqual((self.one(res)["action"], len(res["expired"])), ("improve", cq.MAX_REJECTS))

    def test_branch_that_was_not_deleted_does_not_hold_articles(self):
        self.writing()
        self.tasks("a")
        self.commit()
        name = "improve/kuhni/2023-11-24"
        self.work_branch(name, {"content/kuhni/improve/2023-11-24.json": "{}"}, age_h=cq.STUCK_H + 1)
        self.assertEqual(self.action(), ("cleanup", None, "abandoned"))
        item = self.one(self.run_queue(skip=(name,)))
        self.assertEqual((item["action"], item["reason"]), ("articles", None))

    def test_article_author_does_not_see_titles(self):
        self.writing()
        self.tasks("a")
        self.commit()
        cdir = self.repo / "content" / "kuhni"
        self.assertEqual(cq.client_item(self.repo, cdir, {}, self.now)["action"], "improve")
        item = cq.client_item(self.repo, cdir, {}, self.now, improve=False)
        self.assertEqual((item["action"], item["plan"]), ("articles", "ok"))

    def test_tasks_from_the_server_do_not_move_the_client_back(self):
        """Сервер сам обновляет задания хоть каждый час: очередь клиента от этого не отодвигается."""
        for slug in ("a", "b"):
            self.client(slug)
            self.plan(slug, [ROW])
            self.commit()
        self.tasks(slug="a")
        self.commit()
        self.assertEqual([i["slug"] for i in self.run_queue()["tasks"]], ["a", "b"])

    def test_other_clients_are_served_in_turn(self):
        """Заголовки идут в общем круге со статьями: раньше тот, у кого дольше ничего не было."""
        self.client("a")
        self.plan("a", [ROW])
        self.commit()
        self.client("b")
        self.tasks("x", slug="b")
        self.commit()
        self.assertEqual([(i["slug"], i["action"]) for i in self.run_queue()["tasks"]], [("a", "articles"), ("b", "improve")])


class ServiceOff(Base):
    """Клиента не обслуживаем: сервер пишет `service_off` в improve-tasks.json (#1856)."""

    def off(self, value=True):
        self.put("content/kuhni/improve-tasks.json", json.dumps({"schema": 1, "tasks": [], "service_off": value} if value else
                                                               {"schema": 1, "tasks": []}))
        self.commit()

    def test_stopped_client_gets_nothing_until_resumed(self):
        sha = self.client()
        self.plan("kuhni", [ROW, ROW2])  # статьи по плану
        self.client("novyi")  # и соседу, которому нужен набор тем
        self.commit()
        self.assertEqual({t["slug"] for t in self.run_queue()["tasks"]}, {"kuhni", "novyi"})
        self.off()
        res = self.run_queue()
        self.assertEqual([t["slug"] for t in res["tasks"]], ["novyi"])
        self.assertEqual((self.one(res)["action"], self.one(res)["reason"]), (None, "service_off"))
        self.off(False)
        self.assertEqual({t["slug"] for t in self.run_queue()["tasks"]}, {"kuhni", "novyi"})
        self.assertTrue(sha)

    def test_no_human_marks_and_only_merged_branch_is_removed(self):
        self.client()
        self.plan("kuhni", [ROW])
        self.off()
        self.work_branch("gen/kuhni/a", {"content/kuhni/2026-12/a.md": "x\n"}, age_h=30)
        res = self.run_queue(prs=["gen/kuhni/a"])  # старый PR: не проверяем и человека не зовем
        self.assertEqual((res["tasks"], res["stuck"], res["no_services"], self.one(res)["reason"]),
                         ([], [], [], "service_off"))
        self.branch("topics/kuhni/done", age_h=30)  # пустой захват без PR не слит: ждет возвращения клиента
        self.assertEqual(self.run_queue()["tasks"], [])
        self.work_branch("improve/kuhni/done", {"content/kuhni/2026-12/b.md": "y\n"})
        self.put("content/kuhni/2026-12/b.md", "y\n")
        self.commit()
        self.assertEqual([(t["action"], t["code"], t["branch"]) for t in self.run_queue()["tasks"]],
                         [("cleanup", "merged", "improve/kuhni/done")])
        self.assertEqual(self.run_queue(skip=("improve/kuhni/done",))["tasks"], [])

    def test_stopped_client_is_in_no_list_for_people(self):
        self.client()
        self.put("content/kuhni/plan.tsv", "# без карточек\n")  # ошибка плана: обычно зовет человека
        self.commit()
        self.branch("rejected/topics/kuhni/20231114T000000Z-no_services-a", age_h=30)
        self.work_branch("gen/kuhni/a", {"content/kuhni/2026-12/a.md": "x\n"})
        res = self.run_queue(prs=["gen/kuhni/a"])
        self.assertEqual((res["plan_error"], res["no_services"]), (["kuhni"], ["kuhni"]))
        self.off()
        res = self.run_queue(prs=["gen/kuhni/a"])
        self.assertEqual((res["plan_error"], res["no_services"]), ([], []))

    def test_broken_flag_file_keeps_serving(self):
        self.client()
        self.plan("kuhni", [ROW])
        for text in ("", "[]", "{", json.dumps({"service_off": "yes"})):
            self.put("content/kuhni/improve-tasks.json", text)
            self.commit()
            self.assertEqual([t["action"] for t in self.run_queue()["tasks"]], ["articles"], text)


class Posts(Base):
    """Посты для соцсетей к принятым статьям (docs/SOCIAL-POSTS.md)."""

    def writing(self, days=2):
        self.client(brief=BRIEF + "channels: site, tg\n")
        self.plan("kuhni", [ROW, ROW2])
        self.commit()
        self.put("content/kuhni/2023-11/01-kuhnya.md",
                 f"---\ntitle: Кухня\ndate: {self.days_ago(-days)}\nstatus: published\n---\nТекст\n")
        self.commit()
        self.t += (cq.IMPROVE_EVERY_H + 1) * 3600

    def action(self, prs=(), **kw):
        item = self.one(self.run_queue(prs, **kw))
        return item["action"], item["reason"]

    def reject(self, tail):
        self.work_branch(f"rejected/gen/kuhni/{tail}", {"content/kuhni/2023-11/channels/01-kuhnya.tg.md": "x"}, age_h=0)

    def test_article_without_a_post_goes_before_new_articles(self):
        self.writing()
        self.assertEqual(self.action(), ("posts", None))
        self.put("content/kuhni/2023-11/channels/01-kuhnya.tg.md", "---\narticle: 01-kuhnya\nchannel: tg\nformat: chek\n---\nП\n")
        self.commit()
        self.assertEqual(self.action(), ("articles", None))

    def test_batch_without_one_network_does_not_hold_articles(self):
        """Пост ВКонтакте пропущен как бесполезный: следующая попытка через сутки, а не каждый запуск."""
        self.client(brief=BRIEF + "channels: site, tg, vk\n")
        self.plan("kuhni", [ROW, ROW2])
        self.commit()
        self.put("content/kuhni/2023-11/01-kuhnya.md", f"---\ntitle: К\ndate: {self.days_ago(-3)}\nstatus: published\n---\nТ\n")
        self.t += 10 * 86400
        self.put("content/kuhni/2023-11/channels/01-kuhnya.tg.md", "---\narticle: 01-kuhnya\nchannel: tg\nformat: chek\n---\nП\n")
        self.commit()
        self.t -= 10 * 86400  # now = этот коммит
        self.assertEqual(self.action(), ("articles", None))
        self.t += (cq.IMPROVE_EVERY_H + 1) * 3600
        self.assertEqual(self.action(), ("posts", None))

    def test_far_article_waits(self):
        self.writing(days=8)
        self.assertEqual(self.action(), ("articles", None))

    def test_pull_request_is_reviewed_like_articles_but_never_gets_stuck(self):
        self.writing()
        name, files = "gen/kuhni/posts-2023-11-16", {"content/kuhni/2023-11/channels/01-kuhnya.tg.md": "x"}
        self.work_branch(name, files)
        self.assertEqual(self.action(), (None, "in_progress"))
        self.assertEqual(self.action([name]), ("review", None))
        self.work_branch(name, files, age_h=cq.STUCK_H + 1)
        self.assertEqual(self.action([name]), ("cleanup", None))
        self.assertEqual(self.run_queue([name])["stuck"], [])

    def test_failures_do_not_count_against_articles(self):
        self.writing()
        for n in range(cq.MAX_REJECTS):
            self.assertEqual(self.action(), ("posts", None))
            self.reject(f"posts-2023-11-16-x{n}")
            self.assertEqual(self.action(), ("articles", None))  # повтор не раньше чем через сутки
            self.t += (cq.IMPROVE_EVERY_H + 1) * 3600
            self.put("content/kuhni/2023-11/01-kuhnya.md",
                     f"---\ntitle: Кухня\ndate: {self.days_ago(-2)}\nstatus: published\n---\nТекст\n")
            self.commit()
        self.assertEqual(self.action(), ("articles", None))
        self.assertEqual(self.run_queue()["stuck"], [])

    def test_partly_merged_posts_are_not_a_failure(self):
        self.writing(days=3)
        for n in range(cq.MAX_REJECTS):
            self.reject(f"partial-1-posts-2023-11-16-x{n}")
        self.t += (cq.IMPROVE_EVERY_H + 1) * 3600
        self.assertEqual(self.action(), ("posts", None))

    def test_article_author_does_not_see_posts(self):
        self.writing()
        item = cq.client_item(self.repo, self.repo / "content" / "kuhni", {}, self.now, improve=False)
        self.assertEqual(item["action"], "articles")


class Research(Base):
    """Разбор свежих чужих материалов раз в 28 дней (docs/TOPIC-RESEARCH.md)."""
    RESEARCH = True
    CLAIM = "topics/kuhni/research-2023-11-16"

    def article(self):
        self.plan("kuhni", [ROW, ROW2])

    def action(self, prs=(), **kw):
        item = self.one(self.run_queue(prs, **kw))
        return item["action"], item["reason"]

    def research(self, day, angles=1, slug="kuhni"):
        body = {"schema": 1, "date": day, "generator": "т", "materials": [{"title": "Т"}] * angles, "angles": [{"question": "В"}] * angles}
        self.put(f"content/{slug}/research/{day[:7]}.json", json.dumps(body))

    def test_goes_before_the_first_topic_set_and_once_in_28_days(self):
        self.client()
        self.commit()
        res = self.run_queue()
        self.assertEqual((res["tasks"][0]["slug"], res["tasks"][0]["action"]), ("kuhni", "research"))
        self.research(time.strftime("%Y-%m-%d", time.gmtime(self.t)), angles=0)  # ничего не нашли: набор идет дальше
        self.commit()
        self.assertEqual(self.action(), ("topics", None))
        done = self.t
        self.t = done + cq.RESEARCH_DAYS * 86400 - 10 * 86400 - 1  # now на секунду раньше срока
        self.assertEqual(self.action(), ("topics", None))
        self.t += 1
        self.assertEqual(self.action(), ("research", None))

    def test_file_of_this_month_is_not_asked_again(self):
        self.client()
        self.research(time.strftime("%Y-%m-%d", time.gmtime(self.t)))
        self.commit()
        with patch.object(cq, "RESEARCH_DAYS", 0):
            self.assertEqual(self.action(), ("topics", None))
            self.t += 30 * 86400
            self.assertEqual(self.action(), ("research", None))

    def test_other_client_is_not_affected(self):
        self.client()
        self.client("dveri")
        self.research(self.days_ago(1), slug="dveri")
        self.commit()
        got = {i["slug"]: i["action"] for i in self.run_queue()["tasks"]}
        self.assertEqual(got, {"kuhni": "research", "dveri": "topics"})

    def test_running_failed_or_hanging_attempt_holds_nothing(self):
        self.client()
        self.article()
        self.commit()
        self.assertEqual(self.action(), ("research", None))
        self.assertNotIn("model", self.one(self.run_queue()))  # это модель автора статей
        self.branch(self.CLAIM)
        self.assertEqual(self.action(), ("articles", None))
        files = {"content/kuhni/research/2023-11.json": "{}"}
        self.work_branch(self.CLAIM, files)
        self.assertEqual(self.action([self.CLAIM]), ("articles", None))  # PR сливает тот, кто его открыл
        self.work_branch(self.CLAIM, files, age_h=cq.STUCK_H + 1)
        item = self.one(self.run_queue([self.CLAIM]))
        self.assertEqual((item["action"], item["code"], item["branch"]), ("cleanup", "abandoned", self.CLAIM))
        self.assertEqual(self.action([self.CLAIM], skip=(self.CLAIM,)), ("articles", None))
        self.assertEqual(self.action([self.CLAIM], cleanup=False), ("articles", None))  # удаление не прошло: второй счет
        self.git("update-ref", "-d", "refs/remotes/origin/" + self.CLAIM)
        failed = f"rejected/topics/kuhni/{self.stamp(1)}-research-2023-11-16"
        self.work_branch(failed, files)
        self.assertEqual(self.action(), ("articles", None))
        self.t += cq.REJECT_DAYS * 86400
        res = self.run_queue()
        self.assertEqual((self.one(res)["action"], res["expired"]), ("research", [failed]))

    def test_failures_do_not_count_against_topic_sets(self):
        self.client()
        self.commit()
        for n in range(cq.MAX_REJECTS):
            self.branch(f"rejected/topics/kuhni/{self.stamp(n + 1)}-research-2023-11-1{n}")
        item = self.one(self.run_queue())
        self.assertEqual((item["action"], item["rejected"]), ("topics", {"research": cq.MAX_REJECTS}))
        self.assertEqual(cq.rank(item), cq.ORDER["topics"])

    def test_moved_and_merged_branches_are_only_removed(self):
        self.client()
        self.commit()
        files = {"content/kuhni/research/2023-11.json": "{}"}
        self.work_branch(self.CLAIM, files)
        self.work_branch(f"rejected/topics/kuhni/{self.stamp(1)}-research-2023-11-16", files)
        self.git("update-ref", f"refs/remotes/origin/rejected/topics/kuhni/{self.stamp(1)}-research-2023-11-16",
                 "refs/remotes/origin/" + self.CLAIM)
        self.assertEqual(self.one(self.run_queue())["code"], "moved")
        for rel, body in files.items():
            self.put(rel, body)
        self.commit()
        self.assertEqual(self.one(self.run_queue())["code"], "merged")

    def test_not_asked_when_new_topics_are_not_wanted(self):
        self.client()
        self.put("content/kuhni/site-pages.tsv", cq.HOLD_MARK + "\n")
        self.commit()
        self.assertEqual(self.action(), (None, "index_hold"))
        self.client()
        self.commit()
        self.branch(f"rejected/topics/kuhni/{self.stamp(1)}-no_services-2023-11-16")
        self.assertEqual(self.action(), (None, "no_services"))

    def test_hourly_author_does_not_see_it(self):
        self.client()
        self.commit()
        item = cq.client_item(self.repo, self.repo / "content" / "kuhni", {}, self.now, improve=False)
        self.assertEqual(item["action"], "topics")

    def test_rank_is_that_of_topics_only_until_the_first_set(self):
        sha = self.client()
        self.commit()
        self.assertEqual(cq.rank(self.one(self.run_queue())), cq.ORDER["topics"])
        self.topics("kuhni", sha)
        self.commit()
        self.assertEqual(cq.rank(self.one(self.run_queue())), cq.ORDER["articles"])

    def test_client_that_needs_a_human_keeps_its_mark(self):
        self.client()
        self.article()
        self.commit()
        for n in range(cq.MAX_REJECTS):
            self.work_branch(f"rejected/gen/kuhni/{self.stamp(n + 1)}-x", {"content/kuhni/2023-11/01-kuhnya-razmery.md": ARTICLE})
        res = self.run_queue()
        self.assertEqual((self.one(res)["action"], res["stuck"]), (None, ["kuhni"]))

    def test_started_work_and_missing_input_come_first(self):
        self.client()
        self.client("dveri", pages=False)
        self.article()
        self.commit()
        self.branch("gen/kuhni/2023-11-16-1")
        res = self.run_queue()
        self.assertEqual([(i["action"], i["reason"]) for i in res["clients"]], [(None, "no_input"), (None, "in_progress")])

    def test_hard_topics_stay_listed(self):
        self.client()
        self.article()
        self.commit()
        with patch.object(cq, "hard_topics", return_value=["kuhnya-zamer"]):
            res = self.run_queue()
        self.assertEqual((self.one(res)["action"], res["hard_topics"]), ("research", ["kuhni"]))

    def test_new_research_brings_the_next_topic_set(self):
        sha = self.client()
        self.plan("kuhni", [ROW])
        self.put("content/kuhni/2023-11/01-kuhnya-razmery.md", ARTICLE)
        old, free = self.days_ago(29), [f"тема номер {n} кухни" for n in range(30)]
        self.topics("kuhni", sha, name=old, queries=free)
        self.commit()
        self.assertEqual(cq.need_next_set(self.repo, self.repo / "content/kuhni", sha, self.now), False)
        self.research(self.days_ago(12), angles=0)
        self.commit()
        self.assertEqual(self.action(), (None, "plan_done"))  # ничего не нашли: повода для набора нет
        self.research(self.days_ago(12))
        self.commit()
        self.assertEqual(self.action(), ("topics", None))
        (self.repo / f"content/kuhni/topics/{old}.json").unlink()
        self.topics("kuhni", sha, name=self.days_ago(27), queries=free)
        self.assertEqual(self.action(), (None, "plan_done"))  # набору меньше 28 дней
        (self.repo / f"content/kuhni/topics/{self.days_ago(27)}.json").unlink()
        self.topics("kuhni", sha, name=self.days_ago(28), queries=free)
        self.commit()  # набор пришел после разбора: вопросы в нем уже есть
        self.assertEqual(self.action(), (None, "plan_done"))
        self.put("content/kuhni/topics/" + self.days_ago(28) + ".json", (self.repo / f"content/kuhni/topics/{self.days_ago(28)}.json").read_text() + "\n")
        self.put(f"content/kuhni/research/{self.days_ago(12)[:7]}.json", (self.repo / f"content/kuhni/research/{self.days_ago(12)[:7]}.json").read_text() + "\n")
        self.commit()  # пришли вместе
        self.assertEqual(self.action(), (None, "plan_done"))


class Contract(unittest.TestCase):
    def test_mark_prefix_matches_server(self):
        src = (APP / "echo_api" / "content_input.py").read_text(encoding="utf-8")
        self.assertIn(f'MARK_PREFIX = "{cq.MARK_PREFIX}"', src)

    def test_hold_mark_is_same_as_server(self):
        src = (Path(cq.__file__).resolve().parents[1] / "app/echo_api/generation_input.py").read_text(encoding="utf-8")
        self.assertIn(f'HOLD_MARK = "{cq.HOLD_MARK}"', src)


class SearchRulesInTasks(unittest.TestCase):
    """Правила из изменений Google и Яндекса есть в задании каждого действия, где пишут или проверяют текст (#2068)."""

    def test_every_writing_and_checking_action_gets_the_rules(self):
        doc = (Path(__file__).resolve().parents[1] / "docs" / "CONTENT-QUEUE-RUN.md").read_text(encoding="utf-8")
        blocks = {m.group(1): m.group(0) for m in
                  re.finditer(r"^- \*\*([a-z_]+)\.\*\*.*?(?=^- \*\*|^\*\*|^## )", doc, re.M | re.S)}
        for action in ("topics", "articles", "review", "improve", "merge_improve"):
            self.assertRegex(blocks[action], r"/tmp/search-(rules\.txt|updates)", action)
        # у автора то же старшинство (writer_messages): иначе факт с опорой отклоняли бы по правилу «только из брифа»
        self.assertIn("«Сверка фактов» важнее этих правил", blocks["review"])


if __name__ == "__main__":
    sys.exit(unittest.main())


class BranchReadFailure(unittest.TestCase):
    def test_git_failure_stops_queue(self):
        with patch.object(cq, "_git", return_value=None):
            with self.assertRaisesRegex(RuntimeError, "Не удалось прочитать ветки"):
                cq.branches(Path("."))

    def test_empty_refs_remain_empty(self):
        with patch.object(cq, "_git", return_value=""):
            self.assertEqual(cq.branches(Path(".")), [])


class MergeProbeFailure(unittest.TestCase):
    def test_merge_tree_failure_stops_queue(self):
        with patch.object(cq, "_git_merge_probe", side_effect=[(0, "abc"), RuntimeError("git failed")]), \
                patch.object(cq, "_git", return_value="changed"):
            with self.assertRaises(RuntimeError):
                cq.is_merged(Path("."), "branch")

    def test_conflict_and_unrelated_are_not_merged(self):
        with patch.object(cq, "_git_merge_probe", return_value=(1, "")):
            self.assertFalse(cq.is_merged(Path("."), "branch"))
        with patch.object(cq, "_git_merge_probe", side_effect=[(0, "abc"), (1, "conflict")]), \
                patch.object(cq, "_git", return_value="changed"):
            self.assertFalse(cq.is_merged(Path("."), "branch"))

    def test_diff_and_tree_read_failures_stop_queue(self):
        with patch.object(cq, "_git_merge_probe", return_value=(0, "abc")), patch.object(cq, "_git", return_value=None):
            with self.assertRaises(RuntimeError):
                cq.is_merged(Path("."), "branch")
        with patch.object(cq, "_git_merge_probe", side_effect=[(0, "abc"), (0, "tree")]), \
                patch.object(cq, "_git", side_effect=["changed", None]):
            with self.assertRaises(RuntimeError):
                cq.is_merged(Path("."), "branch")
