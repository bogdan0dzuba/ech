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

    def test_service_page_gets_no_post_where_selling_is_not_allowed(self):
        """Страница услуги или под отрасль вся о продаже (docs/STRATEGY.md, разделы 5а и 5б): в Telegram о ней писать нечего."""
        day = TODAY + dt.timedelta(days=1)
        for name, query in (("01-a", "Расчёт кухни"), ("02-b", "как выбрать кухню")):
            self.put(f"{day:%Y-%m}/{name}.md", f"---\ntitle: Т\ndate: {day}\nstatus: published\nprimary_query: {query}\n---\nТекст\n")
        self.put(f"{day:%Y-%m}/03-c.md", f"---\ntitle: Т\ndate: {day}\nstatus: published\nprimary_query: столы\nservice: Столы\n---\nТекст\n")
        self.put(f"{day:%Y-%m}/04-d.md", f"---\ntitle: Т\ndate: {day}\nstatus: published\nprimary_query: кухни для кафе\nsegment: Кафе\n---\nТекст\n")
        self.put(f"{day:%Y-%m}/05-e.md", f"---\ntitle: Т\ndate: {day}\nstatus: published\nprimary_query: уход за столом\nsegment: \n---\nТекст\n")
        self.put("topics/2026-12-20.json", json.dumps({"topics": [{"query": "расчет  кухни", "service": "Кухни"}, {"query": "как выбрать кухню"}]}))
        for n, broken in enumerate(("{", "[]", '{"topics": [1]}', '{"topics": null}')):
            self.put(f"topics/2026-12-2{n + 1}.json", broken)
        self.assertEqual([(t["article"][-7:], t["channel"]) for t in self.tasks()], [("01-a.md", "vk"), ("02-b.md", "tg"), ("02-b.md", "vk"), ("03-c.md", "vk"), ("04-d.md", "vk"), ("05-e.md", "tg"), ("05-e.md", "vk")])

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

    def ten(self, mark):
        for n in range(1, 11):
            self.art(f"{n:02d}-a", n)
        self.put("site-pages.tsv", mark + "\n# url\ttitle\th1\nhttps://acme.example/\tГ\tГ\n")
        got = self.tasks()
        return {net: [t["format"] for t in got if t["channel"] == net] for net in sp.NETWORKS}

    def test_server_verdict_shifts_the_share_but_drops_nothing(self):
        used = self.ten("# new_articles=index_share_hold\n# post_long=tg\n# note\n" + sp.POSTS_MARK + "tg:chek:more,tg:primer:less")
        self.assertGreaterEqual(used["tg"].count("chek"), 4)
        self.assertLessEqual(used["tg"].count("primer"), 1)
        self.assertEqual(set(ca.POST_FORMATS) - {"primer"}, set(used["tg"]) - {"primer"})
        for tg, vk in zip(used["tg"], used["vk"], strict=True):
            self.assertNotEqual(tg, vk)

    def test_unknown_verdict_is_ignored(self):
        plain = self.ten("# url")
        for mark in ("tg:chek:best", "tg:roman:more", "tg", "", "ok:chek:more", ":::,,"):
            self.assertEqual(self.ten(sp.POSTS_MARK + mark), plain, mark)
        self.assertEqual(self.ten("https://a.example/\tА\tА\n" * 3 + sp.POSTS_MARK + "tg:chek:more"), plain)  # отметка только сверху

    def test_new_verdict_works_after_long_history(self):
        for n in range(1, 41):
            month = self.art(f"{n:02d}-old", -n)
            self.post(month, f"{n:02d}-old", "tg", "chek" if n > 15 else list(ca.POST_FORMATS)[n % 5])
        self.assertGreaterEqual(self.ten(sp.POSTS_MARK + "tg:chek:more")["tg"].count("chek"), 4)

    def test_weak_format_goes_half_as_often(self):
        self.assertEqual(self.ten("# url")["tg"].count("primer"), 2)
        self.assertEqual(self.ten(sp.POSTS_MARK + "tg:primer:less")["tg"].count("primer"), 1)

    def test_no_format_ever_disappears(self):
        for n in range(1, 31):
            self.post(self.art(f"{n:02d}-old", n - 40), f"{n:02d}-old", "tg", list(ca.POST_FORMATS)[n % 4])
        absent = list(ca.POST_FORMATS)[4]
        mark = ",".join(f"tg:{f}:{'less' if f == absent else 'more'}" for f in ca.POST_FORMATS)
        self.assertEqual(self.ten(sp.POSTS_MARK + mark)["tg"][0], absent)

    def test_equal_recent_share_prefers_the_format_rarer_in_all_history(self):
        formats = list(ca.POST_FORMATS)
        for n, kind in enumerate(formats[:1] * 5 + formats * 3):
            self.post(self.art(f"{n:02d}-old", n - 30), f"{n:02d}-old", "tg", kind)
        self.assertNotEqual(self.ten("# url")["tg"][0], formats[0])

    def test_mark_is_the_same_as_on_the_server(self):
        src = (Path(__file__).resolve().parents[1] / "app/echo_api/generation_input.py").read_text(encoding="utf-8")
        self.assertIn(f'FORMATS_MARK = "{sp.POSTS_MARK}"', src)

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

    def test_task_says_where_the_post_sells(self):
        self.brief("tg, vk")
        self.art("01-a")
        self.assertEqual({t["channel"]: t["sells"] for t in self.tasks()}, {"tg": False, "vk": True})

    def test_mark_is_the_one_the_server_writes(self):
        src = (Path(__file__).parent.parent / "app/echo_api/generation_input.py").read_text(encoding="utf-8")
        self.assertIn(f'LONG_MARK = "{sp.LONG_MARK}"', src)

    def test_broken_date_is_skipped(self):
        self.put("2026-12/01-a.md", "---\ntitle: Т\ndate: завтра\nstatus: published\n---\nТекст\n")
        self.assertEqual(self.tasks(), [])

    def test_cover_choice_starts_with_unseen_and_draws_the_server_picture(self):
        for n, scene in enumerate(["truck", "lens"], 1):
            month = self.art(f"0{n}-a{n}", n)
            self.put(f"{month}/channels/0{n}-a{n}.tg.md", f"---\narticle: 0{n}-a{n}\nchannel: tg\nformat: chek\ncover: {scene}\n"
                                                         "cover_text: Кому верить?\n---\nПост {{article_url}}\n")
        self.assertEqual(list(sp.cover_choice(self.dir))[-2:], ["truck", "lens"])
        post, out = self.dir / month / "channels" / "02-a2.tg.md", self.dir / "x.png"
        self.assertEqual(sp.main(["cover", "--dir", str(self.dir), "--post", str(post), "--out", str(out)]), 0)
        self.assertEqual(out.read_bytes(), ca.covers_module().render("lens: Кому верить?", "a2"))
        for bad in (["--post", str(post)], ["--post", str(self.dir / "no.md"), "--out", str(out)]):
            self.assertEqual(sp.main(["cover", "--dir", str(self.dir), *bad]), 2)

    def test_command_prints_json(self):
        self.art("01-a")
        out = io.StringIO()
        with redirect_stdout(out):
            self.assertEqual(sp.main(["open", "--dir", str(self.dir), "--today", "2026-12-28"]), 0)
        self.assertEqual(json.loads(out.getvalue()), self.tasks())
        self.assertEqual(sp.main(["open", "--dir", str(self.dir / "net")]), 2)


if __name__ == "__main__":
    unittest.main()
