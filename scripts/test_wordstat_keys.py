"""Ключи клиента из Вордстата (Issue #769): запрос, снимок, отбор ключей к теме. Без сети."""
import datetime as dt
import io
import json
import subprocess
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

import generate_articles as ga
import wordstat_keys as wk

TODAY = dt.date(2026, 12, 22)
SEEDS = "# region=Москва\nбаза компаний\nпоиск клиентов\n"


def answer(slug, seeds, region="213", date="2026-12-22", stop=None, top=(("база компаний москва", 700), ("база компаний", 900))):
    return {"schema": 1, "stop": stop, "counts": {"paid": len(seeds)}, "items": [{
        "slug": slug, "region": region, "answers": [
            {"seed": s, "date": date, "total": 1000 if n == 0 else None, "top": [list(x) for x in top], "similar": [["список фирм", 40]]}
            for n, s in enumerate(seeds)]}]}


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.repo = self.root / "repo"
        self.git("init", "-q", "--bare", "-b", "main", str(self.root / "origin.git"), cwd=self.root)
        self.git("clone", "-q", str(self.root / "origin.git"), str(self.repo), cwd=self.root)
        self.write("wordstat-clients.txt", "# кому\nclient-a auto\nclient-b once\n")
        self.write("content/client-a/wordstat/seeds.txt", SEEDS)
        self.commit()

    def git(self, *args, cwd=None):
        return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", "-c", "commit.gpgsign=false", *args],
                              cwd=cwd or self.repo, check=True, capture_output=True, text=True).stdout

    def write(self, rel, text, repo=None):
        path = (repo or self.repo) / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    def commit(self, repo=None):
        self.git("add", "-A", cwd=repo)
        self.git("commit", "-q", "-m", "x", cwd=repo)
        self.git("push", "-q", "origin", "HEAD:main", cwd=repo)


class RequestTests(Base):
    def request(self, today=TODAY):
        return wk.build_request(self.repo, today)

    def test_only_allowed_clients_with_good_seeds(self):
        self.write("content/client-c/wordstat/seeds.txt", SEEDS)  # нет в списке разрешенных
        self.write("content/client-b/wordstat/seeds.txt", "!оператор\n")
        body, counts = self.request()
        self.assertEqual(body["items"], [{"slug": "client-a", "region": "213", "seeds": ["база компаний", "поиск клиентов"]}])
        self.assertEqual(counts["bad_seeds"], 1)

    def test_no_list_means_nobody(self):
        (self.repo / "wordstat-clients.txt").unlink()
        self.assertEqual(self.request()[0]["items"], [])

    def test_same_seeds_are_not_paid_again_until_28_days(self):
        wk.apply(self.repo, answer("client-a", ["база компаний", "поиск клиентов"]))
        self.assertEqual(self.request()[1]["fresh"], 1)
        self.assertEqual(self.request(TODAY + dt.timedelta(days=27))[0]["items"], [])
        self.assertEqual(len(self.request(TODAY + dt.timedelta(days=28))[0]["items"]), 1)
        self.write("content/client-a/wordstat/seeds.txt", SEEDS + "новая фраза\n")
        self.assertEqual(len(self.request()[0]["items"]), 1)

    def test_run_limit_leaves_client_for_next_run(self):
        self.write("wordstat-clients.txt", "client-a auto\nclient-b auto\nclient-c auto\n")
        for slug in "abc":
            self.write(f"content/client-{slug}/wordstat/seeds.txt", "".join(f"фраза {slug}{n}\n" for n in range(25)))
        body, counts = self.request()
        self.assertEqual(([i["slug"] for i in body["items"]], counts["waiting"]), (["client-a", "client-b"], 1))

    def test_seed_rules(self):
        for text in ("", "# region=Марс\nраз\n", "раз\nраз\n", "звонить 79991234567\n", "а б в г д е ж з\n", "\"фраза\"\n",
                     "".join(f"фраза {n}\n" for n in range(31))):
            self.assertTrue(wk.parse_seeds(text)[2], text)
        self.assertEqual(wk.parse_seeds("  Учет  Ёлок \n"), ("Россия", ["учет елок"], []))


class ApplyTests(Base):
    def test_snapshot_commit_per_client_and_public_output_has_no_names(self):
        path = self.root / "a.json"
        path.write_text(json.dumps(answer("client-a", ["база компаний", "поиск клиентов"])), encoding="utf-8")
        with redirect_stdout(io.StringIO()) as out:
            self.assertEqual(wk.main(["apply", "--repo", str(self.repo), "--json", str(path)]), 0)
        self.assertEqual(out.getvalue(), "снимков записано: 1; сервер: paid=2\n")
        self.assertEqual(self.git("show", "--name-only", "--format=").split(), ["content/client-a/wordstat/2026-12-22.tsv"])
        head, rows = wk.client_rows(self.repo / "content/client-a")
        self.assertEqual((head["region"], head["checked_at"]), ("Москва", "2026-12-22"))
        self.assertEqual(rows, [("total", "база компаний", 1000), ("top", "база компаний москва", 700),
                                ("top", "база компаний", 900), ("similar", "список фирм", 40)])

    def test_second_snapshot_of_day_keeps_first(self):
        for _ in range(2):
            wk.apply(self.repo, answer("client-a", ["база компаний", "поиск клиентов"]))
        self.assertEqual([p.name for p in wk.snapshots(self.repo / "content/client-a")], ["2026-12-22.tsv", "2026-12-22-2.tsv"])

    def test_foreign_or_changed_answer_is_refused(self):
        for data in (answer("client-c", ["база компаний", "поиск клиентов"]), answer("client-a", ["база компаний"]),
                     answer("../x", ["раз"]), answer("client-a", ["база компаний", "поиск клиентов"], region="999"), [], {}):
            with self.assertRaises(wk.Refuse):
                wk.apply(self.repo, data)
        self.assertEqual(wk.snapshots(self.repo / "content/client-a"), [])

    def test_control_characters_and_phones_do_not_reach_snapshot(self):
        wk.apply(self.repo, answer("client-a", ["база компаний", "поиск клиентов"],
                                   top=(("один\tдва\nтри", 5), ("фирма 79991234567", 9), ("# seeds_sha=0", 3))))
        _, rows = wk.client_rows(self.repo / "content/client-a")
        self.assertEqual([r[1] for r in rows if r[0] == "top"], ["один два три"])

    def test_push_survives_moved_main(self):
        other = self.root / "other"
        self.git("clone", "-q", str(self.root / "origin.git"), str(other), cwd=self.root)
        wk.apply(self.repo, answer("client-a", ["база компаний", "поиск клиентов"]))
        self.write("README.md", "x", repo=other)
        self.commit(repo=other)
        wk.push(self.repo)
        names = self.git("ls-tree", "-r", "--name-only", "main", cwd=self.root / "origin.git")
        self.assertIn("README.md", names)
        self.assertIn("content/client-a/wordstat/2026-12-22.tsv", names)


class RelatedTests(unittest.TestCase):
    ROWS = [("top", "собрать базу компаний", 300), ("top", "собрать базу компании москва", 500), ("top", "база компаний b2b", 90),
            ("top", "компании", 90000), ("top", "база отдыха компаний недорого рядом", 800), ("similar", "купить гараж", 999999)]

    def test_close_queries_without_word_forms_and_foreign(self):
        self.assertEqual(wk.related("Как собрать базу компаний b2b", self.ROWS),
                         [("собрать базу компании москва", 500), ("база компаний b2b", 90)])

    def test_common_words_do_not_make_topics_close(self):
        rows = [("top", "как продвигать сайт в яндексе", 343)]
        self.assertEqual(wk.related("Google Search Console или Яндекс Вебмастер для российского сайта", rows), [])

    def test_top_is_sorted_and_deduplicated(self):
        self.assertEqual(wk.top(self.ROWS, 100, 2), [("компании", 90000), ("база отдыха компаний недорого рядом", 800)])


class WriterTests(unittest.TestCase):
    TOPIC = ("t", "база компаний", "обучение", "таблица отбора компаний", "новая", "нет", "нет данных", "нет")

    def test_keys_in_task_only_when_known(self):
        plain = ga.writer_messages("бриф", ga.Topic(*self.TOPIC), 50, 70, 160)[1]["content"]
        self.assertNotIn("ищут", plain)
        self.assertTrue(plain.endswith("\nНапиши статью."))
        text = ga.writer_messages("бриф", ga.Topic(*self.TOPIC, keys=["собрать базу компаний", "список фирм"]), 50, 70, 160)[1]["content"]
        self.assertIn("собрать базу компаний; список фирм.", text)

    def test_prepare_takes_keys_from_last_snapshot(self):
        with tempfile.TemporaryDirectory() as tmp:
            cdir = Path(tmp) / "content" / "client-a"
            (cdir / "wordstat").mkdir(parents=True)
            (cdir / "brief-public.md").write_text("# Бриф\n\nБазы компаний.\n", encoding="utf-8")
            (cdir / "plan.tsv").write_text("\t".join(("baza", "Как собрать базу компаний") + self.TOPIC[2:]) + "\n", encoding="utf-8")
            for day, phrase in (("2026-11-01", "старая база компаний собрать"), ("2026-12-22", "собрать базу компаний")):
                (cdir / "wordstat" / f"{day}.tsv").write_text(f"top\t{phrase}\t10\n", encoding="utf-8")
            task = ga.prepare(Path(tmp), "client-a", 1, Path(__file__).resolve().parents[1] / "content" / "quality.toml", today=TODAY)
        text = task["topics"][0]["messages"][1]["content"]
        self.assertIn("собрать базу компаний.", text)
        self.assertNotIn("старая", text)


if __name__ == "__main__":
    unittest.main()
