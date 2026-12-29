"""Ключи клиента из Вордстата (Issue #769): запрос, снимок, отбор ключей к теме. Без сети."""
import datetime as dt
import hashlib
import io
import json
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

import content_ext_pack as pack
import content_queue as cq
import generate_articles as ga
import wordstat_keys as wk

sys.path[:0] = [str(Path(__file__).resolve().parents[1] / d) for d in ("api", "app")]
from echo_api import strategy as st  # noqa: E402
from seo import integrations_check as ic  # noqa: E402

TODAY = dt.date(2026, 12, 22)
SEEDS = "# region=Москва\nбаза компаний\nпоиск клиентов\n"


def answer(slug, seeds, region="213", date="2026-12-22", stop=None, top=(("база компаний москва", 700), ("база компаний", 900))):
    return {"schema": 1, "stop": stop, "counts": {"paid": len(seeds)}, "items": [{
        "slug": slug, "region": region, "answers": [
            {"seed": s, "date": date, "total": 1000 if n == 0 else None, "top": [list(x) for x in top], "similar": [["список фирм", 40]]}
            for n, s in enumerate(seeds)]}]}


GOOD = answer("client-a", ["база компаний", "поиск клиентов"])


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

    def test_same_seeds_file_is_paid_once_forever(self):
        """once это один замер: снимок любой давности, в том числе не последний, закрывает свой файл фраз."""
        wk.apply(self.repo, GOOD, dt.date(2024, 1, 1))
        self.assertEqual((self.request()[0]["items"], self.request()[1]["done"]), ([], 1))
        again = SEEDS + "# замер=2026-12-22\n"
        self.write("content/client-a/wordstat/seeds.txt", again)
        self.assertEqual(self.request()[0]["items"][0]["seeds"], ["база компаний", "поиск клиентов"])
        wk.apply(self.repo, GOOD, TODAY)
        self.assertEqual(self.request()[0]["items"], [])
        self.write("content/client-a/wordstat/seeds.txt", SEEDS)
        self.assertEqual(self.request()[0]["items"], [])

    def test_symlinks_and_public_clients_are_not_measured(self):
        seeds = self.repo / "content/client-a/wordstat/seeds.txt"
        (self.root / "s.txt").write_text(SEEDS, encoding="utf-8")
        seeds.unlink()
        seeds.symlink_to(self.root / "s.txt")
        self.assertEqual(self.request()[0]["items"], [])
        for bad in (sorted(wk.PUBLIC_CLIENTS)[0] + " auto\n", "client-a always\n", "client-a once\nclient-a auto\n", "Client once\n",
                    "* once\n", "* off\n", "*\n", "* auto\n* auto\n"):
            self.write("wordstat-clients.txt", bad)
            with self.assertRaises(wk.Refuse):
                self.request()

    def test_run_limit_leaves_client_for_next_run(self):
        self.write("wordstat-clients.txt", "client-a auto\nclient-b auto\nclient-c auto\n")
        for slug in "abc":
            self.write(f"content/client-{slug}/wordstat/seeds.txt", "".join(f"фраза {slug}{n}\n" for n in range(25)))
        body, counts = self.request()
        self.assertEqual(([i["slug"] for i in body["items"]], counts["waiting"]), (["client-a", "client-b"], 1))

    def test_seed_rules(self):
        for text in ("", "# region=Марс\nраз\n", "раз\nраз\n", "звонить 79991234567\n", "а б в г д е ж з\n", "\"фраза\"\n",
                     "купить -бу\n", "купить +в москве\n", "-бу\n", "# регион=Москва\nраз два\n", "#раз\nраз два\n", "# замер=завтра\nраз два\n",
                     "".join(f"фраза {n}\n" for n in range(31))):
            self.assertTrue(wk.parse_seeds(text)[2], text)
        self.assertEqual(wk.parse_seeds("  Учет  Ёлок \nc++ для бизнес-задач 1.5\n"), ("Россия", ["учет елок", "c++ для бизнес-задач 1.5"], []))


class SharedLineTests(Base):
    """Общая строка `* auto` (#1773): новый клиент попадает в замер сам."""

    def setUp(self):
        super().setUp()
        self.write("wordstat-clients.txt", "client-a auto\n* auto\nstopped off\n")
        for slug in ("client-a", "new", "stopped"):
            self.write(f"content/{slug}/brief-public.md", "Бриф\n")
            self.write(f"content/{slug}/wordstat/seeds.txt", SEEDS)

    def slugs(self, today=TODAY):
        return [i["slug"] for i in wk.build_request(self.repo, today)[0]["items"]]

    def mode(self, slug, today=TODAY):
        return wk.order_mode(self.repo / "content" / slug, today)

    def test_new_client_needs_no_line_of_its_own(self):
        public = sorted(wk.PUBLIC_CLIENTS)[0]
        for slug, brief in (("empty", ""), (public, "Бриф\n"), ("Bad_Name", "Бриф\n")):
            self.write(f"content/{slug}/brief-public.md", brief)
            self.write(f"content/{slug}/wordstat/seeds.txt", SEEDS)
        self.write("content/nobrief/wordstat/seeds.txt", SEEDS)
        (self.repo / "content/link").symlink_to(self.repo / "content/new")
        self.assertEqual(wk.allowed(self.repo), {"client-a": "auto", "new": "*"})
        self.assertEqual(self.slugs(), ["client-a", "new"])
        self.assertEqual([self.mode(s) for s in ("client-a", "new", "stopped", "nobrief", "empty")],
                         ["order", "order", "no", "no", "no"])

    def test_without_shared_line_nothing_changes_for_others(self):
        self.write("wordstat-clients.txt", "client-a auto\nnew once\n")
        self.assertEqual((wk.allowed(self.repo), self.mode("new")), ({"client-a": "auto", "new": "once"}, "no"))
        (self.repo / "wordstat-clients.txt").unlink()
        self.assertEqual((wk.allowed(self.repo), self.mode("new")), ({}, "no"))

    def test_shared_client_pays_once_in_four_weeks_whatever_the_seeds(self):
        """Новый файл фраз или строка `# замер=` не обходят предел: деньги месяца общие. Своя строка снимает его."""
        for slug in ("new", "client-a"):
            wk.apply(self.repo, answer(slug, ["база компаний", "поиск клиентов"]), TODAY)
            self.write(f"content/{slug}/wordstat/seeds.txt", "# region=Москва\nдругая фраза\n# замер=2026-12-23\n")
        day27, day28 = TODAY + dt.timedelta(days=27), TODAY + dt.timedelta(days=28)
        self.assertEqual((self.slugs(day27), self.mode("new", day27)), (["client-a"], "fresh"))
        self.assertEqual(wk.build_request(self.repo, day27)[1]["recent"], 1)
        self.assertEqual((self.slugs(day28), self.mode("new", day28)), (["client-a", "new"], "order"))
        self.write("content/new/wordstat/%s.tsv" % day28, "# seeds_sha=0\ntop\tа\t1\n")  # срок считается от последнего снимка
        self.assertEqual(self.slugs(day28 + dt.timedelta(days=1)), ["client-a"])

    def test_empty_snapshot_is_paid_too(self):
        """Яндекс не вернул чисел: темы по брифу, а новый файл фраз раньше срока оплачивает только клиент со своей строкой."""
        for slug in ("new", "client-a"):
            data = answer(slug, ["база компаний", "поиск клиентов"], top=())
            for a in data["items"][0]["answers"]:
                a.update(total=None, similar=[])
            wk.apply(self.repo, data, TODAY)
            self.write(f"content/{slug}/wordstat/seeds.txt", "другая фраза\n")
        self.assertEqual((self.mode("new"), self.mode("client-a"), self.slugs()), ("no", "order", ["client-a"]))
        later = TODAY + dt.timedelta(days=28)
        self.assertEqual((self.mode("new", later), self.slugs(later)), ("order", ["client-a", "new"]))

    def test_client_without_snapshot_goes_first(self):
        self.write("content/client-a/wordstat/2026-01-01.tsv", "# seeds_sha=0\ntop\tа\t1\n")
        for slug in ("client-a", "new"):
            self.write(f"content/{slug}/wordstat/seeds.txt", "".join(f"фраза {n}\n" for n in range(30)))
        with mock.patch.object(wk, "RUN_SEEDS", 30):
            self.assertEqual(self.slugs(), ["new"])

    def test_client_removed_during_the_measurement_gets_no_snapshot(self):
        self.commit()
        self.git("rm", "-rq", "content/new")
        self.commit()
        self.assertEqual(wk.apply(self.repo, answer("new", ["база компаний", "поиск клиентов"]), TODAY)["written"], 0)
        self.assertFalse((self.repo / "content/new").exists())

    def test_command_prints_one_word(self):
        for slug, word in (("new", "order"), ("stopped", "no")):
            with redirect_stdout(io.StringIO()) as out:
                self.assertEqual(wk.main(["mode", "--dir", str(self.repo / "content" / slug)]), 0)
            self.assertEqual(out.getvalue(), word + "\n")


class StandTests(Base):
    """Новый клиент от брифа до набора тем с числом спроса, без строки со своим именем (#1773). Код настоящий: очередь, запрос,
    замер на сервере с журналом расходов, запись снимка, проверка набора, упаковка доставки. Поддельный только ответ Яндекса."""

    def measure(self, cap=None):
        """Работа wordstat-keys.yml: request, замер, deliver. Возвращает ответ сервера."""
        request, reply = self.root / "request.json", self.root / "answer.json"
        with redirect_stdout(io.StringIO()):
            self.assertEqual(wk.main(["request", "--repo", str(self.repo), "--out", str(request)]), 0)
        now = [dt.datetime.now(dt.timezone.utc).replace(day=10, hour=1)]

        def client(ledger, folder, key):
            def clock():
                now[0] += dt.timedelta(seconds=13)
                return now[0]

            def yandex(url, params, _key):
                self.asked.append(params["phrase"])
                return {"totalCount": "50", "results": [{"phrase": params["phrase"] + " цена", "count": "40"}]}
            return real(ledger, folder, key, transport=yandex, clock=clock)

        real, out = ic.wordstat.WordstatClient, io.StringIO()
        with mock.patch.object(ic, "STATE", self.root / "state"), mock.patch.object(ic.time, "sleep"), \
                mock.patch.object(ic, "secret", return_value="fake"), mock.patch.object(ic.wordstat, "WordstatClient", client), \
                mock.patch.object(ic.spend_guard, "RUB_CAP_MILLI", cap or ic.spend_guard.RUB_CAP_MILLI), \
                mock.patch.object(ic.sys, "stdin", mock.Mock(buffer=io.BytesIO(request.read_bytes()))), redirect_stdout(out):
            self.assertEqual(ic.main(["wordstat-keys"]), 0)
        reply.write_text(out.getvalue(), encoding="utf-8")
        with redirect_stdout(io.StringIO()):
            self.assertEqual(wk.main(["deliver", "--repo", str(self.repo), "--json", str(reply)]), 0)
        return json.loads(out.getvalue())

    def setUp(self):
        super().setUp()
        self.asked = []
        self.today = dt.datetime.now(dt.timezone.utc).date()
        self.git("rm", "-rq", "content")
        self.write("wordstat-clients.txt", "* auto\n")
        brief = "# Бриф\n\nУслуги и товары: ремонт кофемашин, аренда кофемашин.\n"
        self.sha = hashlib.sha256(brief.encode()).hexdigest()
        for slug, pages in (("young", ""), ("old", "https://old.example/remont\tРемонт\tРемонт кофемашин\n")):
            self.write(f"content/{slug}/brief-public.md", brief)
            self.write(f"content/{slug}/site-pages.tsv", pages)
        self.commit()

    def seeds(self, slug, *phrases):
        cdir = self.repo / "content" / slug
        self.assertEqual(wk.order_mode(cdir, self.today), "order")
        self.write(f"content/{slug}/wordstat/seeds.txt", "\n".join(phrases) + "\n")
        self.commit()

    def topic_set(self, slug):
        """Набор по снимку, если он есть: проверка набора и упаковка доставки. Возвращает числа спроса."""
        body = {"source": "model", "generator": "стенд", "brief_sha": self.sha, "topics": [
            {"cluster": "Ремонт кофемашин", "query": q, "intent": "покупка", "asset": "цены из брифа: таблица ремонта кофемашин",
             "reason": "услуга из брифа"} for q in (f"ремонт кофемашин {slug}", "аренда кофемашин: что проверить")]}
        rel = f"content/{slug}/topics/{self.today}.json"
        self.write(rel, json.dumps(body, ensure_ascii=False))
        st.validate_topic_set(body, self.today)
        data, _, total = pack.topic_set_bytes(self.repo, rel, pack.measured_slugs(self.repo))
        self.assertEqual(total, 2)
        return [(t.get("demand") or {}).get("count") for t in json.loads(data)["topics"]]

    def test_both_kinds_of_sites_reach_the_topic_set(self):
        with mock.patch.object(cq, "want_research", return_value=False):  # разбор чужих материалов идет раньше и сам по себе
            queue = cq.build(self.repo, [])
        self.assertEqual({c["slug"]: c["action"] for c in queue["clients"]}, {"old": "topics", "young": "topics"})
        for n, slug in enumerate(("young", "old"), 1):
            self.seeds(slug, f"ремонт кофемашин {slug}", "аренда кофемашин")
            counts = self.measure()["counts"]
            # общая фраза второго клиента уже оплачена; расход накапливается и виден в сводке запуска
            self.assertEqual((counts["paid"], counts["spent_kopecks"]), ((2, 4), (1, 6))[n - 1])
            self.assertEqual(wk.order_mode(self.repo / "content" / slug, self.today), "fresh")
            self.assertEqual(self.topic_set(slug), [50, 50])

    def test_spent_month_leaves_topics_without_numbers_and_the_order_stands(self):
        self.seeds("young", "ремонт кофемашин young", "аренда кофемашин")
        data = self.measure(cap=20)
        self.assertEqual((len(self.asked), data["stop"], data["items"]), (1, "Исчерпан общий бюджет месяца", []))
        self.assertEqual(self.topic_set("young"), [None, None])  # темы по анкете
        self.assertIsNone(self.measure()["stop"])  # деньги появились: тот же заказ дозамерен, оплаченное не платим снова
        self.assertEqual((len(self.asked), self.topic_set("young")), (2, [50, 50]))


class ApplyTests(Base):
    CDIR = "content/client-a"

    def apply(self, data=GOOD, today=TODAY):
        return wk.apply(self.repo, data, today)

    def names(self):
        return [p.name for p in wk.snapshots(self.repo / self.CDIR)]

    def test_snapshot_commit_per_client_and_public_output_has_no_names(self):
        path = self.root / "a.json"
        path.write_text(json.dumps(GOOD), encoding="utf-8")
        with redirect_stdout(io.StringIO()) as out:
            self.assertEqual(wk.main(["deliver", "--repo", str(self.repo), "--json", str(path)]), 0)
        self.assertEqual(out.getvalue(), "снимков записано 1, из них без чисел 0; пропущено, фразы изменились 0; сервер: paid=2\n")
        self.assertEqual(self.git("show", "--name-only", "--format=").split(), [f"{self.CDIR}/wordstat/{self.names()[0]}"])
        head, rows = wk.client_rows(self.repo / self.CDIR)
        self.assertEqual((head["region"], head["checked_at"]), ("Москва", "2026-12-22"))
        self.assertEqual(rows, [("total", "база компаний", 1000), ("top", "база компаний москва", 700),
                                ("top", "база компаний", 900), ("similar", "список фирм", 40)])

    def test_name_is_day_of_writing_and_head_is_oldest_answer(self):
        """Ответ из памяти сервера старше снимка: новый снимок все равно последний, а шапка называет старую дату."""
        data = answer("client-a", ["база компаний", "поиск клиентов"], date="2026-12-20")
        data["items"][0]["answers"][0]["date"] = "2026-12-02"
        self.apply(today=dt.date(2026, 12, 21))
        for _ in range(11):
            self.apply(data)
        self.assertEqual(self.names(), ["2026-12-21.tsv", "2026-12-22.tsv"] + [f"2026-12-22-{n}.tsv" for n in range(2, 12)])
        self.assertEqual(wk.client_rows(self.repo / self.CDIR)[0]["checked_at"], "2026-12-02")

    def test_bad_answer_is_refused(self):
        for data in (answer("../x", ["раз"]), answer("client-a", ["база компаний", "поиск клиентов"], region="999"), [], {}):
            with self.assertRaises(wk.Refuse):
                self.apply(data)

    def test_changed_client_is_skipped_and_others_are_written(self):
        """Клиент не из списка, другие фразы и другой регион не роняют снимок соседа."""
        self.write("content/client-c/wordstat/seeds.txt", SEEDS)
        self.write("content/client-b/wordstat/seeds.txt", SEEDS)
        seeds = ["база компаний", "поиск клиентов"]
        for other in (answer("client-c", seeds), answer("client-b", seeds[:1]), answer("client-b", seeds, region="225")):
            got = self.apply({**GOOD, "items": other["items"] + GOOD["items"]})
            self.assertEqual(got, {"written": 1, "changed": 1, "empty": 0})
        for slug in "bc":
            self.assertEqual(wk.snapshots(self.repo / f"content/client-{slug}"), [])
        self.assertEqual(len(self.names()), 3)

    def test_empty_answer_closes_seeds_and_keeps_old_keys(self):
        """Яндекс не дал чисел: файл фраз закрыт, в каждый запуск не идет, ключи берутся из прежнего снимка."""
        self.apply(today=dt.date(2026, 11, 1))
        self.write(f"{self.CDIR}/wordstat/seeds.txt", SEEDS + "# замер=2026-12-22\n")
        empty = answer("client-a", ["база компаний", "поиск клиентов"], top=())
        for a in empty["items"][0]["answers"]:
            a.update(total=None, similar=[])
        self.assertEqual(self.apply(empty), {"written": 1, "changed": 0, "empty": 1})
        self.assertEqual(wk.build_request(self.repo, TODAY)[1]["done"], 1)
        self.assertEqual(len(wk.client_rows(self.repo / self.CDIR)[1]), 4)

    def test_control_characters_and_phones_do_not_reach_snapshot(self):
        self.apply(answer("client-a", ["база компаний", "поиск клиентов"],
                          top=(("один\tдва\nтри", 5), ("фирма 79991234567", 9), ("# seeds_sha=0", 3))))
        _, rows = wk.client_rows(self.repo / self.CDIR)
        self.assertEqual([r[1] for r in rows if r[0] == "top"], ["один два три"])

    def test_big_snapshot_drops_rarest(self):
        with mock.patch.object(wk, "MAX_FILE", 600):
            self.apply(answer("client-a", ["база компаний", "поиск клиентов"], top=[(f"запрос номер {n}", n) for n in range(100)]))
        path = wk.snapshots(self.repo / self.CDIR)[0]
        rows = [r for r in wk.read_snapshot(path)[1] if r[0] == "top"]
        self.assertLessEqual(path.stat().st_size, 600)
        self.assertEqual(rows, [("top", f"запрос номер {n}", n) for n in range(100 - len(rows), 100)])
        self.assertTrue(rows)


class DeliverTests(Base):
    def setUp(self):
        super().setUp()
        self.other = self.root / "other"
        self.git("clone", "-q", str(self.root / "origin.git"), str(self.other), cwd=self.root)

    def main_files(self):
        return self.git("ls-tree", "-r", "--name-only", "main", cwd=self.root / "origin.git").split()

    def test_moved_main_is_kept(self):
        self.write("README.md", "x", repo=self.other)
        self.commit(repo=self.other)
        self.assertEqual(wk.deliver(self.repo, GOOD, TODAY)["written"], 1)
        self.assertLessEqual({"README.md", "content/client-a/wordstat/2026-12-22.tsv"}, set(self.main_files()))

    def test_push_race_is_rebuilt_from_new_main(self):
        """main сдвинулся между чтением и отправкой, и клиента в нем уже нет: первый коммит со снимком не уходит."""
        real, raced = wk.git, []

        def git(repo, *args, **kw):
            if args[0] == "push" and not raced:
                raced.append(1)
                self.git("rm", "-rq", "content/client-a", cwd=self.other)
                self.git("commit", "-q", "--amend", "-m", "чистая история", cwd=self.other)
                self.git("push", "-qf", "origin", "HEAD:main", cwd=self.other)
            return real(repo, *args, **kw)
        with mock.patch.object(wk, "git", git):
            self.assertEqual(wk.deliver(self.repo, GOOD, TODAY), {"written": 0, "changed": 1, "empty": 0})
        self.assertEqual((raced, self.main_files()), ([1], ["wordstat-clients.txt"]))
        self.assertEqual(self.git("rev-list", "--count", "main", cwd=self.root / "origin.git").strip(), "1")

    def test_rewritten_history_does_not_return(self):
        self.write("content/client-b/old.md", "удаленное", repo=self.other)
        self.commit(repo=self.other)
        self.git("pull", "-q", "origin", "main")
        self.git("reset", "-q", "--hard", "HEAD~1", cwd=self.other)
        self.git("push", "-qf", "origin", "HEAD:main", cwd=self.other)
        wk.deliver(self.repo, GOOD, TODAY)
        self.assertNotIn("content/client-b/old.md", self.git("log", "--name-only", "--format=", "main", cwd=self.root / "origin.git"))

    def test_push_refused_three_times_is_an_error(self):
        hook = self.root / "origin.git/hooks/pre-receive"
        hook.write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
        hook.chmod(0o755)
        with self.assertRaises(wk.Refuse):
            wk.deliver(self.repo, GOOD, TODAY)


class RelatedTests(unittest.TestCase):
    ROWS = [("top", "собрать базу компаний", 300), ("top", "собрать базу компании москва", 500), ("top", "база компаний b2b", 90),
            ("top", "компании", 90000), ("top", "база отдыха компаний недорого рядом", 800), ("similar", "купить гараж", 999999)]

    def test_close_queries_without_word_forms_and_foreign(self):
        self.assertEqual(wk.related("Как собрать базу компаний b2b", self.ROWS),
                         [("собрать базу компании москва", 500), ("база компаний b2b", 90)])

    def test_common_words_do_not_make_topics_close(self):
        rows = [("top", "как продвигать сайт в яндексе", 343)]
        self.assertEqual(wk.related("Google Search Console или Яндекс Вебмастер для российского сайта", rows), [])

    def test_two_common_words_are_required(self):
        """Одно общее слово это еще не тема, даже когда оно и весь запрос, и половина темы."""
        self.assertEqual(wk.related("Аудит сайта", [("top", "аудит", 900), ("top", "аудит сайта", 5)]), [("аудит сайта", 5)])

    def test_similar_is_not_a_key_even_when_close(self):
        self.assertEqual(wk.related("Как проверить микроразметку сайта", [("similar", "проверить сайт", 449184),
                                                                         ("top", "проверить микроразметку сайта", 79)]),
                         [("проверить микроразметку сайта", 79)])

    def test_top_is_sorted_and_deduplicated(self):
        self.assertEqual(wk.top(self.ROWS, 100, 2), [("компании", 90000), ("база отдыха компаний недорого рядом", 800)])

    def test_hyphen_is_a_space_but_the_city_stays_a_city(self):
        rows = [("top", "контент план для магазина", 40)]
        self.assertEqual(wk.related("контент-план магазина", rows), [("контент план для магазина", 40)])
        self.assertEqual(wk.asked("аудит сайта санкт-петербург", [("top", "аудит сайта", 7)]), 7)


class DemandTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.cdir = Path(tmp.name) / "client-a"
        (self.cdir / "wordstat").mkdir(parents=True)

    def snap(self, name, *rows, region="Россия"):
        head = f"# checked_at={'2026-12-22' if name > '2026-12-20' else name[:10]}\n# region={region}\n"
        (self.cdir / "wordstat" / name).write_text(head + "".join("%s\t%s\t%d\n" % r for r in rows), encoding="utf-8")

    def counts(self, *queries):
        return [d and d["count"] for d in wk.demands(self.cdir, list(queries))]

    def test_number_belongs_to_the_same_query_only(self):
        self.snap("2026-12-22.tsv", ("total", "ремонт котлов", 5000), ("top", "ремонт котла", 4000), ("top", "контент план", 30),
                  ("top", "цена ремонта котлов", 70), ("top", "дверь без ручки", 9), ("similar", "чистка котлов", 99))
        self.assertEqual(self.counts("Ремонт котлов", "котлы ремонт", "контент-план"), [5000, 5000, 30])
        # город, «цена», предлог и лишнее слово это другой запрос; похожие запросы Яндекса не его слова
        self.assertEqual(self.counts("Ремонт котлов: с чего начать", "Котлы: ремонт котлов"), [5000, None])
        self.assertEqual(wk.demands(self.cdir, ["контент-план: пример"])[0]["phrase"], "контент план")
        self.assertEqual(self.counts("ремонт котлов москва", "стоимость ремонта котлов", "дверь с ручкой", "ремонт котлов своими руками",
                                     "чистка котлов", "?"), [None] * 6)

    def test_latest_snapshot_with_numbers_and_its_hash(self):
        import hashlib
        self.snap("2026-11-01.tsv", ("top", "ремонт котлов", 1))
        self.snap("2026-12-22.tsv", ("top", "ремонт котлов", 0))
        self.snap("2026-12-23.tsv")
        data = (self.cdir / "wordstat/2026-12-22.tsv").read_bytes()
        self.assertEqual(wk.demands(self.cdir, ["ремонт котлов"]), [{
            "count": 0, "phrase": "ремонт котлов", "month": "2026-12", "region": "Россия", "checked_at": "2026-12-22", "source": "wordstat",
            "snapshot": "content/client-a/wordstat/2026-12-22.tsv@sha256:" + hashlib.sha256(data).hexdigest()}])

    def test_other_fresh_snapshots_are_not_lost(self):
        """29.12: замер по отраслям стал последним, и у остальных тем числа пропали бы (#1879)."""
        self.snap("2026-11-01.tsv", ("top", "замена труб", 7))
        self.snap("2026-12-05.tsv", ("top", "ремонт котла", 900), ("top", "чистка котлов", 40), ("top", "замена насоса", 6))
        self.snap("2026-12-22.tsv", ("top", "ремонт котлов", 300), ("similar", "замена насоса", 5))
        self.assertEqual(self.counts("ремонт котлов", "чистка котлов", "замена насоса", "замена труб"), [300, 40, 6, None])
        old = wk.demands(self.cdir, ["чистка котлов"])[0]
        self.assertEqual((old["checked_at"], old["snapshot"].split("@")[0]), ("2026-12-05", "content/client-a/wordstat/2026-12-05.tsv"))
        head, rows = wk.client_rows(self.cdir)
        self.assertEqual((head["checked_at"], [r for r in rows if r[1] == "замена насоса"]),
                         ("2026-12-22", [("similar", "замена насоса", 5), ("top", "замена насоса", 6)]))
        self.assertEqual(wk.last_snapshot(self.cdir)[0].name, "2026-12-22.tsv")

    def test_age_border_and_other_region(self):
        self.snap("2026-12-22.tsv", ("top", "ремонт котлов", 300))
        for name, region, found in (("2026-11-24.tsv", "Россия", None), ("2026-11-25.tsv", "Россия", 7), ("2026-11-25.tsv", "Москва", None)):
            with self.subTest(name=name, region=region):
                self.snap(name, ("top", "замена труб", 7), region=region)
                self.assertEqual(self.counts("замена труб"), [found])
                (self.cdir / "wordstat" / name).unlink()

    def test_words_that_only_look_alike(self):
        self.snap("2026-12-22.tsv", ("top", "шкаф купе", 900), ("top", "курсы c", 50), ("top", "котлы", 8000))
        self.assertEqual(self.counts("купить шкаф", "курсы c++", "Котлы: как выбрать"), [None] * 3)

    def test_no_snapshot(self):
        self.assertEqual(self.counts("ремонт котлов"), [None])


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

    def test_segment_page_gets_no_queries_of_other_industries(self):
        rows = [("top", "продвижение сайта магазина", 80), ("top", "продвижение сайта юристов", 90), ("top", "продвижение сайта", 900),
                ("top", "продвижение сайта частной клиники", 20)]
        with tempfile.TemporaryDirectory() as tmp:
            cdir = Path(tmp)
            (cdir / "wordstat").mkdir()
            (cdir / "wordstat/2026-12-22.tsv").write_text("".join("%s\t%s\t%d\n" % r for r in rows), encoding="utf-8")
            topic = "\t".join(("k", "продвижение сайта клиники") + self.TOPIC[2:])
            (cdir / "plan.tsv").write_text(topic + "\t\tклиники\n", encoding="utf-8")
            self.assertEqual(ga.load_plan(cdir)[0][0].keys, ["продвижение сайта частной клиники", "продвижение сайта"])
            (cdir / "plan.tsv").write_text(topic + "\n", encoding="utf-8")
            self.assertEqual(len(ga.load_plan(cdir)[0][0].keys), 4)

    def test_plan_itself_carries_keys_for_hourly_author(self):
        """author_cycle.py берет темы из load_plan и строит задание сам."""
        with tempfile.TemporaryDirectory() as tmp:
            cdir = Path(tmp)
            (cdir / "wordstat").mkdir()
            (cdir / "plan.tsv").write_text("\t".join(("baza", "Как собрать базу компаний") + self.TOPIC[2:]) + "\n", encoding="utf-8")
            self.assertEqual(ga.load_plan(cdir)[0][0].keys, [])
            (cdir / "wordstat/2026-12-22.tsv").write_text("top\tсобрать базу компаний\t10\n", encoding="utf-8")
            self.assertEqual(ga.load_plan(cdir)[0][0].keys, ["собрать базу компаний"])


class SiteQueries(unittest.TestCase):
    HEAD = "# queries_yandex=1\n# fetched=2026-12-20\n# запрос<TAB>показы\n"

    def found(self, text, today=TODAY):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / wk.SITE_FILE).write_text(text, encoding="utf-8")
            return wk.site_queries(Path(tmp), today)

    def test_first_page_is_left_out_and_forms_are_summed(self):
        fetched, _period, rows = self.found(self.HEAD + "база компаний\t100\t3\t30.0\nбазы компаний\t50\t0\t15.0\nпоиск клиентов\t900\t9\t10.0\n"
                                   "список фирм\t20\tнет данных\tнет данных\nремонт котла\t10\t1\t3.0\nремонт котлов\t300\t0\t30.0\n")
        self.assertEqual(fetched, "2026-12-20")
        self.assertEqual(rows, [("база компаний", 150, "25.0"), ("список фирм", 20, "нет данных")])

    def test_withdrawn_old_and_missing_are_refused(self):
        for text, today in (("# queries_yandex=1\n# withdrawn=1\n", TODAY), (self.HEAD, dt.date(2027, 2, 4))):
            with self.subTest(text=text), self.assertRaises(wk.Refuse):
                self.found(text, today)
        self.found(self.HEAD, dt.date(2027, 2, 3))
        with tempfile.TemporaryDirectory() as tmp, self.assertRaises(wk.Refuse):
            wk.site_queries(Path(tmp), TODAY)

    def test_command_prints_rows(self):
        with tempfile.TemporaryDirectory() as tmp:
            today = dt.datetime.now(dt.timezone.utc).date()
            (Path(tmp) / wk.SITE_FILE).write_text("# fetched=%s\n# period=2026-12-14..2026-12-20\nбаза компаний\t100\t3\t30.0\n" % today, encoding="utf-8")
            out = io.StringIO()
            with redirect_stdout(out):
                self.assertEqual(wk.main(["site", "--dir", tmp]), 0)
            self.assertIn("100\t30.0\tбаза компаний", out.getvalue())
            self.assertIn("период показов 2026-12-14..2026-12-20", out.getvalue())
            self.assertNotIn("28 дней", out.getvalue())


if __name__ == "__main__":
    unittest.main()
