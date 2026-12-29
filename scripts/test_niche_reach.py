"""Замер ниши (Issue #2060): список каналов, запрос серверу, снимок, показ помощнику. Без сети."""
import contextlib
import copy
import datetime as dt
import hashlib
import io
import json
import subprocess
import tempfile
import unittest
from pathlib import Path

import niche_reach as nr
import wordstat_keys as wk

TODAY = dt.date(2027, 1, 12)
SOURCES = "telegram kotly_msk\nvk kotly.rf\n"
SHA = hashlib.sha256(SOURCES.encode()).hexdigest()
POST = {"url": "https://t.me/kotly_msk/5", "platform": "telegram", "name": "kotly_msk", "date": "2027-01-02", "views": 9000, "times": 9,
        "title": "Почему котел шумит по ночам", "text": "Три причины"}
WALL = {**POST, "url": "https://vk.com/wall-7_60", "platform": "vk", "name": "kotly.rf", "times": 22, "text": ""}
SOURCE = {"platform": "telegram", "name": "kotly_msk", "status": "ok", "posts": 60, "median": 1000, "hits": 1}
FORM = {"posts": 60, "hits": 20, "signs": {k: [10, 3, 3.0, 2.0] for k in nr.SIGNS}}
ITEM = {"slug": "firma", "date": "2027-01-12", "sources": [SOURCE, {**SOURCE, "platform": "vk", "name": "kotly.rf"}],
        "posts": [WALL, POST], "forms": {"telegram": FORM}}
ANSWER = {"schema": 1, "items": [ITEM], "counts": {"clients": 1, "sources": 2, "read_ok": 2, "posts": 2}}


def answer(**over):
    return {**ANSWER, "items": [{**copy.deepcopy(ITEM), **over}]}


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.repo = self.root / "repo"
        self.git("init", "-q", "--bare", "-b", "main", str(self.root / "origin.git"), cwd=self.root)
        self.git("clone", "-q", str(self.root / "origin.git"), str(self.repo), cwd=self.root)
        self.client("firma")
        self.commit()
        self.dir = self.repo / "content/firma"

    def git(self, *args, cwd=None):
        return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", "-c", "commit.gpgsign=false", *args],
                              cwd=cwd or self.repo, check=True, capture_output=True, text=True).stdout

    def write(self, rel, text):
        path = self.repo / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    def client(self, slug, sources=SOURCES, brief="Услуги\nКотлы\n"):
        self.write(f"content/{slug}/brief-public.md", brief)
        if sources is not None:
            self.write(f"content/{slug}/reach/sources.txt", sources)

    def commit(self):
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "x")
        self.git("push", "-q", "origin", "HEAD:main")

    def snapshot(self, name="2027-01-12", slug="firma", **over):
        body = {"schema": 1, "sources_sha": SHA, **{k: v for k, v in ITEM.items() if k != "slug"}, **over}
        self.write(f"content/{slug}/reach/{name}.json", json.dumps(body, ensure_ascii=False))

    def run_main(self, *args):
        with contextlib.redirect_stdout(io.StringIO()) as out:
            return nr.main(list(map(str, args))), out.getvalue()


class SourcesTests(Base):
    def test_names_only(self):
        good, errors = nr.parse_sources("Telegram  Kotly_MSK\n\n# замер=2027-01-12\nvk club12\nvk kotly.rf\n")
        self.assertEqual((good, errors), ([("telegram", "kotly_msk"), ("vk", "club12"), ("vk", "kotly.rf")], []))
        for bad in ("telegram https://t.me/x", "telegram @kotly", "telegram abc", "vk id123", "vk a/b", "dzen kotly", "kotly", "# заметка", "telegram"):
            got = nr.parse_sources("vk kotly\n" + bad + "\n")
            self.assertEqual((got[0], len(got[1])), ([("vk", "kotly")], 1), bad)
        self.assertEqual(len(nr.parse_sources("vk kotly\nVK Kotly\n")[1]), 1)
        self.assertEqual(nr.parse_sources("\n")[1], ["нет ни одного канала"])
        many = [f"telegram kanal{n}" for n in range(nr.MAX_SOURCES + 1)]
        self.assertEqual(nr.parse_sources("\n".join(many[:-1]))[1], [])
        self.assertEqual(len(nr.parse_sources("\n".join(many))[1]), 1)
        self.assertEqual(nr.parse_sources("vk kotly\n".ljust(nr.MAX_TEXT))[1], [])
        self.assertEqual(nr.parse_sources("vk kotly\n".ljust(nr.MAX_TEXT + 1))[0], [])

    def test_check_before_the_commit(self):
        few = "каналов: Telegram 1, ВКонтакте 1 (мало: поискать еще)\n"
        self.assertEqual(self.run_main("check", "--dir", self.dir), (0, few))
        enough = "".join(f"telegram kanal{n}\n" for n in range(5)) + "vk aa\nvk bb\nvk cc\n"
        self.write("content/firma/reach/sources.txt", enough)
        self.assertEqual(self.run_main("check", "--dir", self.dir), (0, "каналов: Telegram 5, ВКонтакте 3\n"))
        self.write("content/firma/reach/sources.txt", SOURCES)
        self.snapshot("2026-10-01")
        code, out = self.run_main("check", "--dir", self.dir)
        self.assertEqual((code, "# замер=" in out), (1, True))  # тот же список второй раз сервер не прочитает
        self.write("content/firma/reach/sources.txt", "telegram @x\n")
        self.assertEqual(self.run_main("check", "--dir", self.dir)[0], 1)
        (self.dir / "reach/sources.txt").unlink()
        self.assertEqual(self.run_main("check", "--dir", self.dir), (1, "::error::нет файла reach/sources.txt\n"))


class RequestTests(Base):
    def request(self):
        return nr.build_request(self.repo)

    def test_only_unmeasured_clients_with_a_brief(self):
        self.client("bez-spiska", None)
        self.client("bez-brifa", brief="")
        self.client("s-oshibkoi", "telegram @x\n")
        self.client("ogromnyi", "\n" * 20_000)
        self.client("ne-tekst")
        (self.repo / "content/ne-tekst/reach/sources.txt").write_bytes(b"\xff")
        self.client("gotov")
        self.snapshot("2026-10-01", "gotov")
        self.client("ostanovlen")
        self.write("content/ostanovlen/improve-tasks.json", '{"schema": 1, "tasks": [], "service_off": true}')
        body, counts = self.request()
        self.assertEqual(body, {"schema": 1, "items": [{"slug": "firma", "sources": [["telegram", "kotly_msk"], ["vk", "kotly.rf"]]}]})
        self.assertEqual(counts, {"done": 1, "no_sources": 1, "bad_sources": 3, "waiting": 0})

    def test_same_channels_again_need_a_new_order(self):
        self.snapshot("2026-10-01")
        self.assertEqual(self.request()[0]["items"], [])
        self.write("content/firma/reach/sources.txt", SOURCES + "# замер=2027-01-12\n")
        self.assertEqual(len(self.request()[0]["items"]), 1)

    def test_links_are_not_followed(self):
        for part in ("reach/sources.txt", "reach"):
            self.client("ssylka", None)
            target = self.repo / "content/ssylka" / part
            target.parent.mkdir(exist_ok=True)
            target.symlink_to(self.dir / part)
            self.assertEqual([i["slug"] for i in self.request()[0]["items"]], ["firma"], part)
            target.unlink()
            if part != "reach":
                target.parent.rmdir()

        other = self.root / "other"
        other.mkdir()
        (other / "content").symlink_to(self.repo / "content")
        self.assertEqual(nr.build_request(other)[0]["items"], [])
        self.snapshot()
        (self.repo / "content/ssylka/reach").symlink_to(self.dir / "reach")
        self.assertEqual(nr.snapshots(self.repo / "content/ssylka"), [])
        (self.dir / "reach/2027-01-13.json").symlink_to(self.dir / "reach/2027-01-12.json")
        (self.dir / "reach/2027-01-14.json").mkdir()
        self.assertEqual([p.name for p in nr.snapshots(self.dir)], ["2027-01-12.json"])

    def test_limit_of_a_run_and_order(self):
        """Первыми те, кого не мерили, затем самые давние; кто не влез, ждет, и меньший список за ним проходит."""
        (self.dir / "reach/sources.txt").unlink()
        big = "".join(f"telegram kanal{n}\n" for n in range(24))
        for slug, day in (("a", "2026-12-20"), ("b", "2026-11-20"), ("c", None), ("d", None)):
            self.client(slug, big)
            if day:
                self.snapshot(day, slug)
        self.client("e", "vk kotly\n")
        self.snapshot("2026-12-25", "e")
        body, counts = self.request()
        self.assertEqual(([i["slug"] for i in body["items"]], counts["waiting"]), (["c", "d", "e"], 2))

    def test_command_prints_counters_only(self):
        out = self.root / "ask.json"
        self.assertEqual(self.run_main("request", "--repo", self.repo, "--out", out), (0, "клиентов к замеру 1, каналов 2; уже замерены 0, "
                         "списка нет 0, список с ошибкой 0, ждут запуска 0\n"))
        self.assertEqual(out.read_text(encoding="utf-8"), '{"items":[{"slug":"firma","sources":[["telegram","kotly_msk"],["vk","kotly.rf"]]}],"schema":1}\n')

    def test_empty_repository(self):
        self.assertEqual(nr.build_request(self.root)[0]["items"], [])


class DeliverTests(Base):
    def apply(self, data=ANSWER, today=TODAY):
        return nr.apply(self.repo, data, today)

    def names(self):
        return [p.name for p in nr.snapshots(self.dir)]

    def test_commit_reaches_main_and_the_log_has_no_names(self):
        path = self.root / "a.json"
        path.write_text(json.dumps(ANSWER), encoding="utf-8")
        code, out = self.run_main("deliver", "--repo", self.repo, "--json", path)
        self.assertEqual((code, out), (0, "снимков записано 1; пропущено: список изменился 0, каналы не ответили 0; сервер: clients=1, posts=2, read_ok=2, sources=2\n"))
        name = self.names()[0]
        self.assertEqual(self.git("show", "--name-only", "--format=%an", "main", cwd=self.root / "origin.git").split("\n"),
                         ["Echo AI niche-reach", "", f"content/firma/reach/{name}", ""])
        body = nr.load(self.dir / "reach" / name)
        self.assertEqual((body["posts"], body["sources_sha"], body["schema"]), ([WALL, POST], SHA, 1))
        self.assertEqual(nr.build_request(self.repo)[1]["done"], 1)

    def test_second_snapshot_of_a_day_does_not_replace_the_first(self):
        self.snapshot("2026-12-01-5")
        for _ in range(11):
            self.apply()
        self.assertEqual(self.names(), ["2026-12-01-5.json", "2027-01-12.json"] + [f"2027-01-12-{n}.json" for n in range(2, 12)])

    def test_snapshot_is_not_written_through_a_link(self):
        (self.dir / "reach/2027-01-12.json").symlink_to(self.root / "chuzhoi")
        with self.assertRaises(FileExistsError):
            self.apply()
        self.assertFalse((self.root / "chuzhoi").exists())

    def test_changed_order_is_skipped_and_the_neighbour_is_written(self):
        self.client("sosed", "vk drugoi\n")
        self.client("bez-spiska", None)
        self.client("ostanovlen")
        self.write("content/ostanovlen/improve-tasks.json", '{"service_off": true}')
        both = {**ANSWER, "items": [{**ITEM, "slug": s} for s in ("sosed", "bez-spiska", "uhodil", "ostanovlen", "firma")]}
        self.assertEqual(self.apply(both), {"written": 1, "changed": 4, "failed": 0})
        self.assertEqual(self.names(), ["2027-01-12.json"])

    def test_silent_network_leaves_the_order_open(self):
        def got(*statuses):
            return answer(sources=[{**s, "status": x} for s, x in zip(ITEM["sources"], statuses)], posts=[])
        for statuses in (("no_data", "no_data"), ("no_data", "no_key"), ("no_data", "closed")):
            self.assertEqual(self.apply(got(*statuses)), {"written": 0, "changed": 0, "failed": 1}, statuses)
        for statuses in (("no_key", "closed"), ("no_data", "ok"), ("no_data", "few")):  # есть что показать либо повтор даст то же
            self.assertEqual(self.apply(got(*statuses))["written"], 1, statuses)

    def test_answer_of_a_wrong_kind_is_refused_whole(self):
        def post(**over):
            return answer(posts=[{**POST, **over}])

        def source(**over):
            return answer(sources=[{**SOURCE, **over}, ITEM["sources"][1]])

        def form(row=None, **over):
            return answer(forms={"telegram": {**FORM, "signs": {**FORM["signs"], "photo": row or [1, 1, 1, 1]}, **over}})
        bad = [[], {}, {**ANSWER, "schema": 2}, {**ANSWER, "extra": 1}, {**ANSWER, "counts": {"Фирма": 1}}, {**ANSWER, "counts": {"x": -1}},
               answer(slug="../x"), answer(date="вчера"), answer(sources=[], posts=[]), answer(sources=[SOURCE, SOURCE], posts=[]), answer(note=1),
               source(status="?"), answer(sources=[{**SOURCE, "name": "https://x"}], posts=[]), source(median=None), source(platform="dzen"), source(members=1),
               post(url="https://evil.com/kotly_msk/5"), post(url="https://t.me/drugoi/5"), post(url="https://t.me/kotly_msk/5?x=1"),
               post(name="drugoi", url="https://t.me/drugoi/5"), post(title="а\nб"), post(title=" "), post(title="я" * 162), post(text="я" * 242),
               post(text="\u2028"), post(text=None), post(views=None), post(times=0), post(times=2.5), post(date="2027-13-01"), post(note=1), post(views=-1), post(views=True),
               answer(posts=[POST] * 41), answer(forms={"dzen": FORM}), form(signs={}), form(posts=-1), form(hits=-1), form(note=1),
               form([1, 1, 1]), form([-1, 1, 1, 1]), form([1, -1, 1, 1]), form([1, 1, float("nan"), 0]), form([1, 1, True, 1])]
        for data in bad:
            with self.assertRaises(wk.Refuse, msg=str(data)[:200]):
                self.apply(data)
        self.assertEqual(self.names(), [])
        self.assertEqual(self.apply(answer(posts=[POST] * 40, forms=form()["items"][0]["forms"]))["written"], 1)

    def test_broken_answer_file_prints_no_details(self):
        path = self.root / "a.json"
        path.write_text('{"Фирма', encoding="utf-8")
        code, out = self.run_main("deliver", "--repo", self.repo, "--json", path)
        self.assertEqual((code, "Фирма" in out), (1, False))


class ReadTests(Base):
    def test_mode(self):
        self.assertEqual(nr.order_mode(self.dir, TODAY), "order")
        self.snapshot("2026-12-15")
        self.assertEqual(nr.order_mode(self.dir, TODAY), "order")  # 28 дней: пора снова
        self.snapshot("2026-12-16")
        self.assertEqual(nr.order_mode(self.dir, TODAY), "fresh")
        self.assertEqual(nr.order_mode(self.dir, dt.date(2026, 12, 1)), "order")  # снимок из будущего не снимок
        self.write("content/firma/improve-tasks.json", '{"service_off": true}')
        self.assertEqual(nr.order_mode(self.dir, TODAY), "no")
        self.write("content/firma/improve-tasks.json", "{}")
        self.client("firma", brief="")
        self.assertEqual(nr.order_mode(self.dir, TODAY), "no")
        self.assertIn(self.run_main("mode", "--dir", self.dir), [(0, "no\n")])

    def test_latest_skips_broken_files(self):
        self.snapshot("2027-01-10")
        self.snapshot("2027-01-09", posts=[POST])
        self.snapshot("2027-01-09-2")
        self.assertEqual(nr.latest(self.dir, TODAY)[0], "2027-01-10")
        whole = {"sources_sha": SHA, **{k: v for k, v in ITEM.items() if k != "slug"}}
        for broken in ("{", "[]", json.dumps({**ITEM, "schema": 1}), "[" * 100000, json.dumps({**whole, "schema": 2}),
                       json.dumps({**whole, "schema": 1, "sources": []})):
            self.write("content/firma/reach/2027-01-10.json", broken)
            self.assertEqual(nr.latest(self.dir, TODAY)[0], "2027-01-09-2", broken[:20])
        self.write("content/firma/reach/2027-02-30.json", "{}")
        self.assertEqual(nr.latest(self.dir, TODAY)[0], "2027-01-09-2")
        self.assertEqual(sorted(nr.titles(self.dir)), [POST["title"]] * 3)
        self.assertEqual((len(nr.posts(self.dir, "2027-01-09")), nr.posts(self.dir, "2027-01-10"), nr.posts(self.dir, None)), (1, [], []))

    def test_show_numbers_posts_for_the_helper(self):
        self.assertEqual(self.run_main("show", "--dir", self.dir), (0, "свежего снимка нет\n"))
        self.snapshot(posts=[WALL, POST, {**POST, "times": 3}])
        out = nr.show_lines(self.dir, TODAY)
        self.assertIn("Снимок 2027-01-12, записей выше обычного: 3.", out[0])
        self.assertEqual(out[2:5], [
            "1. в 22 раза больше обычного, просмотров 9000, ВКонтакте kotly.rf, 2027-01-02: Почему котел шумит по ночам",
            "2. в 9 раз больше обычного, просмотров 9000, Telegram kotly_msk, 2027-01-02: Почему котел шумит по ночам | Три причины",
            "3. в 3 раза больше обычного, просмотров 9000, Telegram kotly_msk, 2027-01-02: Почему котел шумит по ночам | Три причины"])
        self.assertEqual(len(out), 5)
        self.assertEqual([nr._times(n) for n in (2, 5, 11, 12, 21, 24, 112)],
                         ["в 2 раза", "в 5 раз", "в 11 раз", "в 12 раз", "в 21 раз", "в 24 раза", "в 112 раз"])

    def test_channels_of_the_last_snapshot_help_the_next_order(self):
        self.assertEqual(self.run_main("channels", "--dir", self.dir), (0, "снимков нет: список каналов составлять заново\n"))
        self.snapshot("2026-07-01", sources=[{**ITEM["sources"][1], "status": "closed", "hits": 0, "posts": 0, "median": 0}, SOURCE])
        self.assertEqual(nr.channel_lines(self.dir, TODAY), ["telegram kotly_msk: ok, записей 60, обычная 1000, выше обычного 1",
                                                             "vk kotly.rf: closed, записей 0, обычная 0, выше обычного 0"])
        self.assertEqual(nr.show_lines(self.dir, TODAY), ["свежего снимка нет"])

    def test_form_is_named_only_when_it_is_not_a_chance(self):
        none = ["надежных отличий нет: форму выбирать по правилам постов"]
        self.assertEqual(self.run_main("forms", "--dir", self.dir), (0, none[0] + "\n"))

        def lines(row, sign="list"):
            self.snapshot(forms={"telegram": {**FORM, "signs": {**{k: [0, 0, 0, 0] for k in nr.SIGNS}, sign: row}}})
            return nr.form_lines(self.dir, TODAY)
        self.assertEqual(lines([50, 24, 15.0, 9.0]), ["Telegram, список пунктов: набирает чаще (записей выше обычного 24, случайно было бы 15)"])
        self.assertEqual(lines([50, 5, 15.0, 9.0]), ["Telegram, список пунктов: набирает реже (записей выше обычного 5, случайно было бы 15)"])
        for quiet in ([50, 22, 15.0, 9.0], [50, 18, 15.0, 1.0], [20, 4, 1.0, 0.5], [50, 0, 4.0, 1.0], [50, 20, 15.0, 0]):
            self.assertEqual(lines(quiet), none, quiet)  # мала разница, мало записей или сравнить не с чем
        lines([50, 24, 15.0, 9.0])
        self.assertEqual([len(nr.form_lines(self.dir, TODAY + dt.timedelta(days=n))[0]) == len(none[0]) for n in (61, 62)], [False, True])


if __name__ == "__main__":
    unittest.main()
