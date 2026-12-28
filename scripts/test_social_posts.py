"""Задания на посты для соцсетей (scripts/social_posts.py, docs/SOCIAL-POSTS.md)."""
import datetime as dt
import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

import check_articles as ca
import social_posts as sp

TODAY = dt.date(2026, 12, 28)


class Tasks(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name) / "content" / "acme"
        self.brief("site, tg, vk")

    def put(self, rel, text):
        p = self.dir / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")

    def brief(self, channels):
        self.put("brief-public.md", f"# Бриф\nchannels: {channels}\ndomain: acme.example\n")

    def art(self, name, days=1, status="published"):
        day = TODAY + dt.timedelta(days=days)
        self.put(f"{day:%Y-%m}/{name}.md", f"---\ntitle: Т\ndate: {day}\nstatus: {status}\n---\nТекст\n")
        return f"{day:%Y-%m}"

    def post(self, month, name, net, kind):
        self.put(f"{month}/channels/{name}.{net}.md", f"---\narticle: {name}\nchannel: {net}\nformat: {kind}\n---\nПост {{{{article_url}}}}\n")

    def tasks(self):
        return sp.open_tasks(self.dir, TODAY)

    def test_each_article_gets_a_post_for_each_network_in_different_formats(self):
        month = self.art("01-a")
        got = self.tasks()
        self.assertEqual([(t["article"], t["file"], t["date"], t["channel"]) for t in got],
                         [(f"{month}/01-a.md", f"{month}/channels/01-a.{net}.md", "2026-12-29", net) for net in ("tg", "vk")])
        self.assertNotEqual(got[0]["format"], got[1]["format"])
        for t in got:
            self.assertEqual({t["format"], *t["spare"]}, set(ca.POST_FORMATS))
            self.assertEqual(t["what"], ca.POST_FORMATS[t["format"]])

    def test_only_networks_of_the_brief(self):
        self.art("01-a")
        for channels, nets in [("site, vk", ["vk"]), ("site", []), ("site, dzen", [])]:
            self.brief(channels)
            self.assertEqual([t["channel"] for t in self.tasks()], nets, channels)

    def test_only_accepted_articles_of_the_next_days(self):
        for name, days, status in [("01-today", 0, "published"), ("02-far", sp.AHEAD + 1, "published"), ("03-draft", 2, "draft"),
                                   ("04-last", sp.AHEAD, "published"), ("05-old", -3, "published")]:
            self.art(name, days, status)
        self.assertEqual({t["article"].split("/")[1] for t in self.tasks()}, {"04-last.md"})

    def test_written_post_is_not_asked_again_and_counts_in_rotation(self):
        month = self.art("01-a")
        self.art("02-b", 2)
        first = next(iter(ca.POST_FORMATS))
        self.post(month, "01-a", "tg", first)
        got = [(t["article"].split("/")[1], t["channel"]) for t in self.tasks()]
        self.assertEqual(got, [("01-a.md", "vk"), ("02-b.md", "tg"), ("02-b.md", "vk")])
        self.assertNotEqual(next(t for t in self.tasks() if t["channel"] == "tg")["format"], first)

    def test_formats_are_spread_evenly(self):
        for n in range(1, 11):
            self.art(f"{n:02d}-a", n)
        got = self.tasks()
        for net in sp.NETWORKS:
            used = [t["format"] for t in got if t["channel"] == net]
            self.assertEqual({used.count(f) for f in ca.POST_FORMATS}, {2}, net)

    def test_due_only_when_the_nearest_article_is_close(self):
        self.art("01-a", sp.SOON + 1)
        self.assertFalse(sp.due(self.dir, TODAY))
        self.art("02-b", sp.SOON)
        self.assertTrue(sp.due(self.dir, TODAY))

    def test_long_telegram_post_only_when_dzen_takes_it(self):
        self.art("01-a")
        for pages, tg in [(None, [200, 1000]), ("# url\n", [200, 1000]), (sp.LONG_MARK + "\n# url\n", [1800, 2900]),
                          ("# new_articles=index_share_hold\n" + sp.LONG_MARK + "\n# url\n", [1800, 2900])]:
            if pages:
                self.put("site-pages.tsv", pages)
            self.assertEqual({t["channel"]: t["length"] for t in self.tasks()}, {"tg": tg, "vk": [200, 1500]}, pages)

    def test_mark_is_the_one_the_server_writes(self):
        src = (Path(__file__).parent.parent / "app/echo_api/generation_input.py").read_text(encoding="utf-8")
        self.assertIn(f'LONG_MARK = "{sp.LONG_MARK}"', src)

    def test_broken_date_is_skipped(self):
        self.put("2026-12/01-a.md", "---\ntitle: Т\ndate: завтра\nstatus: published\n---\nТекст\n")
        self.assertEqual(self.tasks(), [])

    def test_command_prints_json(self):
        self.art("01-a")
        out = io.StringIO()
        with redirect_stdout(out):
            self.assertEqual(sp.main(["open", "--dir", str(self.dir), "--today", "2026-12-28"]), 0)
        self.assertEqual(json.loads(out.getvalue()), self.tasks())
        self.assertEqual(sp.main(["open", "--dir", str(self.dir / "net")]), 2)


if __name__ == "__main__":
    unittest.main()
