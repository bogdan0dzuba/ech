"""Синтетический проход очереди от брифа до завершения статьи. Только локальный Git."""
import calendar
import json
import unittest

from test_content_queue import Base, ROW, ARTICLE
from content_queue import build


class QueueWalkthrough(Base):
    def test_topics_to_review_and_done(self):
        sha = self.client()
        self.commit("prepared brief")
        self.assertEqual(self.run_queue()["next"]["action"], "topics")

        topics_branch = "topics/kuhni/2026-12-18"
        topics_path = "content/kuhni/topics/2026-12-18.json"
        topics = json.dumps({"source": "model", "brief_sha": sha, "generator": "synthetic", "topics": [{"cluster": "Кухни", "query": "кухня на заказ размеры", "intent": "покупка", "asset": "таблица размеров кухонных модулей и порядок замера", "reason": "услуга из брифа"}]})
        self.work_branch(topics_branch, {topics_path: topics})
        self.assertEqual(self.run_queue([topics_branch])["next"]["action"], "merge_topics")
        self.put(topics_path, topics)
        self.commit("simulate topic squash")
        self.git("update-ref", "-d", "refs/remotes/origin/" + topics_branch)
        self.assertIsNone(self.run_queue()["next"])
        self.assertEqual(self.one(self.run_queue())["reason"], "waiting_plan")

        self.plan("kuhni", [ROW])
        self.commit("simulate client plan approval")
        self.assertEqual(self.run_queue()["next"]["action"], "articles")

        article_branch = "gen/kuhni/2026-12-18-1"
        article_path = "content/kuhni/2027-01/01-kuhnya-razmery.md"
        self.work_branch(article_branch, {article_path: ARTICLE})
        self.assertEqual(self.run_queue([article_branch])["next"]["action"], "review")
        self.put(article_path, ARTICLE)
        self.commit("simulate reviewed article squash")
        self.git("update-ref", "-d", "refs/remotes/origin/" + article_branch)
        result = build(self.repo, [], now=calendar.timegm((2026, 12, 20, 9, 0, 0)))  # набору два дня: новый не нужен
        self.assertIsNone(result["next"])
        self.assertEqual(self.one(result)["reason"], "plan_done")


if __name__ == "__main__":
    unittest.main()
