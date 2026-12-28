"""Разбор свежих чужих материалов до слияния (Issue #1772, docs/TOPIC-RESEARCH.md)."""
import contextlib
import copy
import io
import json
import re
import tempfile
import unittest
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import check_articles as ca
import check_research as cr
import check_topic_set as cts

ROOT = Path(__file__).resolve().parents[1]
TODAY = date(2027, 1, 12)
NAME = "research/2027-01.json"
TITLE = "Сколько стоит ремонт котла зимой и почему мастера называют разные цены"
MATERIAL = {"url": "https://dzen.ru/a/abc", "platform": "dzen", "date": "2026-12-20", "date_seen": "23 дня назад", "title": TITLE, "approach": "цена",
            "views": "нет данных", "views_seen": None, "gap": "нет разбора счета по строкам"}
ANGLE = {"question": "Что входит в счет за ремонт котла", "approach": "цена", "gap": "никто не показывает счет по строкам", "from": [1]}
BODY = {"schema": 1, "date": "2027-01-12", "generator": "Opus 5.6", "materials": [MATERIAL], "angles": [ANGLE]}
MARK = "Разбор 2027-01 (1 материал, угол 1): счета по строкам нет ни у кого"


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name) / "content" / "firma"
        self.dir.mkdir(parents=True)

    def put(self, body, rel=NAME):
        p = self.dir / rel
        p.parent.mkdir(exist_ok=True)
        p.write_text(body if isinstance(body, str) else json.dumps(body), encoding="utf-8")

    def codes(self, body, rel=NAME, today=TODAY):
        self.put(body, rel)
        return [c for _, c in cr.check(self.dir, rel, today)]

    def material(self, **over):
        return self.codes({**BODY, "materials": [{**MATERIAL, **over}]})

    def angle(self, **over):
        return self.codes({**BODY, "angles": [{**ANGLE, **over}]})


class Check(Base):
    def test_good_and_honest_nothing(self):
        self.assertEqual(self.codes(BODY), [])
        self.assertEqual(self.codes({**BODY, "materials": [], "angles": []}), [])

    def test_views_only_with_their_line(self):
        for views, seen in ((12000, "12 тыс. просмотров"), (12345, "12 345 просмотров · 3 дня назад"), (1200, "1,2K views"), (1200, "Просмотры: 1,2 тыс."), (900, "👁 900"),
                            (800, "800 просмотров"), (1500000, "1,5 млн показов")):
            self.assertEqual(self.material(views=views, views_seen=seen), [], seen)
        for views, seen in ((12000, None), (12000, "много просмотров"), (12000, "12 просмотров"), (True, "1 просмотр"), (12, "12 декабря"), (12, "12 декабря, 500 просмотров"), (12000, "12 тыс. подписчиков"),
                            (-5, "5"), (-5, "-5"), ("12 тыс.", "12 тыс."), (None, None), (12000, 12000)):
            self.assertEqual(self.material(views=views, views_seen=seen), ["views_without_source"], (views, seen))
        self.assertEqual(self.material(views_seen="12 тыс."), ["bad_views"])

    def test_material_refusals(self):
        for over, code in (({"url": "https://dzen.ru.evil.com/a"}, "bad_platform"), ({"url": "http://dzen.ru/a"}, "bad_platform"),
                           ({"url": "https://dzen.ru/"}, "bad_platform"), ({"url": "https://vc.ru/ai/1"}, "bad_platform"),
                           ({"url": 5}, "bad_platform"), ({"url": "https:///a"}, "bad_platform"),
                           ({"url": "https://evil.com/a", "platform": None}, "bad_platform"), ({"title": 5}, "empty_text"), ({"url": "https://[dzen.ru/a"}, "bad_platform"),
                           ({"date": None}, "not_fresh"), ({"date": "2027-01-13"}, "not_fresh"),
                           ({"date": "2026-07-15"}, "not_fresh"), ({"approach": "шок"}, "bad_approach"),
                           ({"title": " "}, "empty_text"), ({"title": "я" * 201}, "bad_text"), ({"title": "а\nб"}, "bad_text"),
                           ({"title": "Звоните +7 912 345-67-89"}, "pii"), ({"gap": "нет ответа, что 30% счета это выезд"}, "foreign_number"),
                           ({"note": 1}, "bad_fields"), ({"date": "2026-06"}, "not_fresh"),
                           ({"date": "2027-02"}, "not_fresh"), ({"date": "2026-13"}, "not_fresh"), ({"date_seen": None}, "date_without_source"),
                           ({"title": "плохой \ud800 знак"}, "bad_text")):
            self.assertEqual(self.material(**over), [code], over)
        for day in ("2026-07-16", "2026-07", "2027-01"):
            self.assertEqual(self.material(date=day), [], day)
        self.assertEqual(self.material(url="https://t.me/remont/55", platform="telegram"), [])
        twice = {**MATERIAL, "url": MATERIAL["url"] + "/?utm=1"}
        self.assertEqual(self.codes({**BODY, "materials": [MATERIAL, twice]}), ["repeated"])
        self.assertEqual(self.codes({**BODY, "materials": [MATERIAL, {**twice, "title": "Другой пост"}]}), [])

    def test_angle_is_our_words_without_foreign_facts(self):
        for over, code in (({"question": "Почему мастера называют разные цены и сколько стоит ремонт котла зимой"}, "foreign_title"),
                           ({"gap": TITLE}, "foreign_title"), ({"question": "Почему счет вырос на 30 процентов"}, "foreign_number"),
                           ({"gap": "подробно у t.me/remont"}, "foreign_link"), ({"gap": "смотри dzen.ru/a"}, "foreign_link"),
                           ({"gap": "есть у @remont"}, "foreign_link"), ({"question": "Выезд мастера 2000 рублей"}, "foreign_number"), ({"from": []}, "bad_source"),
                           ({"from": [2]}, "bad_source"), ({"from": [0]}, "bad_source"), ({"from": 5}, "bad_source"), ({"from": [True]}, "bad_source"),
                           ({"approach": None}, "bad_approach"), ({"question": ""}, "empty_text"), ({"url": "x"}, "bad_fields")):
            self.assertEqual(self.angle(**over), [code], over)
        self.assertEqual(self.angle(question="Что изменится в счете за ремонт котла в 2027 году"), [])

    def test_wrong_file(self):
        for body in ("{", "[]", "5", {**BODY, "generator": 5}, {**BODY, "materials": 5}, {**BODY, "angles": {}}, "[" * 100000, {**BODY, "schema": 2}, {**BODY, "extra": 1}, {**BODY, "angles": [5]},
                     json.dumps(BODY, ensure_ascii=False) + " " * cr.MAX_BYTES):
            self.assertEqual(self.codes(body), ["bad_json"], str(body)[:40])
        self.assertEqual([c for _, c in cr.check(self.dir, "research/2027-02.json", TODAY)], ["bad_json"])
        self.put(BODY, "real.json")
        (self.dir / "research/2027-03.json").symlink_to(self.dir / "real.json")
        self.assertEqual([c for _, c in cr.check(self.dir, "research/2027-03.json", TODAY)], ["bad_json"])
        self.assertEqual(self.codes(BODY, "research/2027-13.json"), ["bad_name"])
        self.assertEqual(self.codes(BODY, "research/2027-02.json"), ["bad_date"])
        self.assertEqual(self.codes({**BODY, "date": None}), ["bad_date"])
        self.assertEqual(self.codes(BODY, today=date(2027, 1, 15)), ["bad_date"])
        self.assertEqual(self.codes(BODY, today=date(2027, 1, 10)), ["bad_date"])
        self.assertEqual(self.codes({**BODY, "angles": []}), ["bad_count"])
        self.assertEqual(self.codes({**BODY, "materials": []}), ["bad_count"])
        self.assertEqual(self.codes({**BODY, "angles": [ANGLE] * 9}), ["bad_count"])
        many = [{**MATERIAL, "url": f"https://dzen.ru/a/{n}"} for n in range(16)]
        self.assertEqual(self.codes({**BODY, "materials": many}), ["bad_count"])
        self.assertEqual(self.codes({**BODY, "materials": many[:15]}), [])
        self.assertEqual(self.codes({**BODY, "angles": [ANGLE] * 8}), [])


class ForAuthors(Base):
    def topics(self, *topics, today=TODAY):
        full = [{"query": "Счет за ремонт котла по строкам", "asset": "", "reason": "", **t} for t in topics]
        errors, notes = cr.check_topics(self.dir, full, today)
        return [(i, f) for i, f, _ in errors], len(notes)

    def test_topic_marks_follow_the_last_file(self):
        self.assertEqual(self.topics({}), ([], 0))  # разбора нет, набор не ждет
        self.assertEqual(self.topics({"reason": MARK}), ([(1, "reason")], 0))
        self.put({**BODY, "date": "2026-12-05"}, "research/2026-12.json")
        self.put(BODY)
        self.assertEqual(self.topics({}), ([], 1))
        self.assertEqual(self.topics({}, {"reason": MARK}), ([], 0))
        for wrong in (MARK.replace("2027-01", "2026-12"), MARK.replace("(1 материал", "(9 материалов"),
                      MARK.replace("угол 1", "угол 2"), MARK.replace("угол 1", "угол 0"), "Разбор 2027-01: нет цен"):
            self.assertEqual(self.topics({"reason": wrong})[0], [(1, "reason")], wrong)
        for plain in ("Разборка старого гаража: спрос есть", "Разбор ошибок заказчиков"):
            self.assertEqual(self.topics({"reason": plain}), ([], 1), plain)
        self.assertEqual(self.topics({"query": TITLE}, {"asset": TITLE, "reason": MARK}), ([(1, "query"), (2, "asset")], 0))

    def test_foreign_title_after_the_source_of_value_is_seen(self):
        self.put(BODY)
        for start in ("Общая тема: ", "Данные компании: «замер занимает два рабочих дня и одну поездку мастера на объект»; "):
            self.assertEqual(self.topics({"asset": start + TITLE, "reason": MARK}), ([(1, "asset")], 0), start)
            self.assertEqual(self.topics({"asset": start + "таблица сроков", "reason": MARK}), ([], 0), start)

    def test_popular_query_may_match_a_title(self):
        self.put(BODY)
        topic = {"query": TITLE, "asset": "", "reason": ""}
        self.assertEqual(len(cr.check_topics(self.dir, [topic], TODAY)[0]), 1)
        self.assertEqual(cr.check_topics(self.dir, [topic], TODAY, asked=lambda q: q == TITLE)[0], [])
        self.assertEqual(len(cr.check_topics(self.dir, [{**topic, "query": "Котлы", "asset": TITLE}], TODAY, asked=lambda q: True)[0]), 1)

    def test_answer_may_repeat_its_own_query(self):
        key = "Почему мастера называют разные цены на ремонт котла"
        self.put(BODY)
        topic = {"query": key, "asset": TITLE, "reason": MARK}
        self.assertEqual(cr.check_topics(self.dir, [topic], TODAY, asked=lambda q: True)[0], [])

    def test_nothing_found_or_old_file_asks_for_nothing(self):
        self.put({**BODY, "materials": [], "angles": []})
        self.assertEqual(self.topics({}), ([], 0))
        self.assertEqual(self.topics({"reason": MARK})[0], [(1, "reason")])
        self.put(BODY)
        self.assertEqual(self.topics({}, today=TODAY + timedelta(days=62))[1], 1)
        self.assertEqual(self.topics({}, today=TODAY + timedelta(days=63))[1], 0)

    def test_empty_or_broken_month_does_not_hide_the_previous_one(self):
        self.put({**BODY, "date": "2026-12-05"}, "research/2026-12.json")
        for newest in ({**BODY, "materials": [], "angles": []}, "{"):
            self.put(newest)
            self.assertEqual(cr.show(self.dir, TODAY)["month"], "2026-12")
            self.assertEqual(self.topics({"reason": MARK.replace("2027-01", "2026-12")}), ([], 0))
        self.assertIsNone(cr.latest(self.dir, TODAY + timedelta(days=30)))

    def test_names_with_digits_are_not_foreign_facts(self):
        for fine in ("Как связать 1С и Битрикс24", "Зачем магазину поддержка 24/7", "Что требует 152-ФЗ от сайта", "Кому нужна 3D печать",
                     "Чем B2B продажи отличаются", "Когда нужен Node.js", "Что изменилось в 2026 году"):
            self.assertEqual(self.angle(question=fine), [], fine)
        for bad in ("Почему 1500 рублей", "Скидка 24 процента", "Почему 7 из 10 бросают", "Цена 15к", "Выросло в 3 раза", "Ждать 24/70"):
            self.assertEqual(self.angle(question=bad), ["foreign_number"], bad)

    def test_foreign_files_in_the_folder_are_not_reports(self):
        self.put(BODY)
        self.put({**BODY, "materials": [{**MATERIAL, "title": 5}]}, "research/2026-12.json")
        self.put({**BODY, "materials": [{**MATERIAL, "title": "Чужая заметка"}]}, "research/zametka.json")
        self.assertEqual(cr.latest(self.dir, TODAY)[0], "2027-01")
        self.assertEqual(cr.titles(self.dir), [TITLE])
        other = self.dir.parent / "drugaya"
        other.mkdir()
        (other / "research").symlink_to(self.dir / "research")
        self.assertEqual(cr.titles(other), [])

    def test_show_hides_foreign_titles_and_links(self):
        self.assertEqual(cr.show(self.dir, TODAY), {"month": None, "materials": 0, "angles": []})
        self.put(BODY)
        out = cr.show(self.dir, TODAY)
        self.assertEqual((out["month"], out["materials"], out["angles"][0]["n"], out["angles"][0]["question"]), ("2027-01", 1, 1, ANGLE["question"]))
        self.assertNotIn(TITLE, json.dumps(out, ensure_ascii=False))
        self.assertNotIn("dzen.ru", json.dumps(out))
        self.put("{")
        self.assertEqual(cr.show(self.dir, TODAY)["month"], None)

    def test_topic_set_command_uses_research(self):
        now = datetime.now(UTC).date()
        month = now.isoformat()[:7]
        (self.dir / "brief-public.md").write_text("Услуги и товары\nРемонт котлов\n", encoding="utf-8")
        self.put({**BODY, "date": now.isoformat(), "materials": [{**MATERIAL, "date": now.isoformat()}]}, f"research/{month}.json")
        import hashlib
        body = {"source": "model", "generator": "", "brief_sha": hashlib.sha256((self.dir / "brief-public.md").read_bytes()).hexdigest(),
                "topics": [{"cluster": "Ремонт", "query": "Счет за ремонт котла", "intent": "покупка", "asset": "Общая тема: таблица строк счета",
                            "reason": MARK.replace("2027-01", month)}]}

        def run(b):
            path = self.dir / "set.json"
            path.write_text(json.dumps(b, ensure_ascii=False), encoding="utf-8")
            with contextlib.redirect_stdout(io.StringIO()) as out:
                return cts.main(["--set", str(path), "--input", str(self.dir)]), out.getvalue()
        self.assertEqual(run(body)[0], 0, run(body)[1])
        bad = copy.deepcopy(body)
        bad["topics"][0]["query"] = TITLE
        self.assertEqual(run(bad)[0], 1)
        self.assertIn("заголовок чужого", run(bad)[1])
        self.assertEqual(run({**body, "topics": []})[0], 1)

    def test_new_text_does_not_take_a_foreign_title(self):
        self.put(BODY)
        self.put("{", "research/2026-12.json")  # испорченный файл не мешает
        self.put({"materials": [{"title": 5}]}, "research/2026-11.json")
        client = ca.Client(name="firma", dir=self.dir)

        def doc(rel, title, body, **meta):
            return ca.Doc(self.dir / (rel + ".md"), rel, {"title": title, **meta}, body, "")
        client.articles = [doc("a", "Счет за ремонт котла", "Текст\n\n## Что в счете\n"), doc("b", TITLE, "Текст"),
                           doc("c", "Свой", "Текст\n\n## " + TITLE), doc("old", TITLE, "Текст")]
        client.variants = [doc("p", "", "\n\n**" + TITLE + "**\n\nСовет"), doc("q", "", "**Проверьте счет**\n\n" + TITLE)]
        key = "Почему мастера называют разные цены"
        client.articles.append(doc("k", TITLE, "Текст", primary_query=key + " на ремонт котла"))  # заголовок из слов своего запроса
        client.variants.append(doc("kp", "", TITLE, article="k"))
        out = []
        ca.check_source_titles(client, {"a", "b", "c", "p", "q", "k", "kp"}, out)
        self.assertIn(TITLE[:80], out[0].message)
        self.assertEqual([(f.file, f.level, f.code) for f in out], [(x, "error", "source-title") for x in ("b", "c", "p")])

    def test_articles_check_looks_at_added_files_only(self):
        self.put(BODY)
        month = self.dir / "2027-01"
        month.mkdir()
        (month / "01-schet.md").write_text(f"---\ntitle: {TITLE}\n---\nТекст\n", encoding="utf-8")
        repo = self.dir.parents[1]
        rel = "content/firma/2027-01/01-schet.md"

        def codes(added):
            found = ca.run(repo / "content", changed={rel}, cfg=ca.load_config(ROOT / "content/quality.toml"), repo=repo, added=added)
            return [f.file for f in found if f.code == "source-title"]
        self.assertEqual((codes({rel}), codes(set()), codes(None)), ([rel], [], []))


class Command(Base):
    def run_main(self, *args):
        with contextlib.redirect_stdout(io.StringIO()) as out:
            return cr.main([args[0], "--dir", str(self.dir), *args[1:]]), out.getvalue()

    def test_output_has_codes_only(self):
        now = datetime.now(UTC).date()
        name = f"research/{now.isoformat()[:7]}.json"
        good = {**BODY, "date": now.isoformat(), "materials": [{**MATERIAL, "date": now.isoformat()}]}
        self.put(good, name)
        self.assertEqual(self.run_main("check", "--file", name), (0, "материалов: 1, углов: 1 (меньше обычного)\nзамечаний: 0\n"))
        for found, angles, few in ((10, 5, ""), (9, 5, " (меньше обычного)"), (10, 4, " (меньше обычного)")):
            materials = [{**good["materials"][0], "url": f"https://dzen.ru/a/{n}"} for n in range(found)]
            self.put({**good, "materials": materials, "angles": [ANGLE] * angles}, name)
            self.assertIn(f"материалов: {found}, углов: {angles}{few}\n", self.run_main("check", "--file", name)[1])
        self.put({**good, "angles": [{**ANGLE, "question": TITLE}]}, name)
        self.assertEqual(self.run_main("check", "--file", name), (1, "угол 1: foreign_title\nзамечаний: 1\n"))
        self.assertEqual(json.loads(self.run_main("show")[1])["materials"], 1)

    def test_documented_format_is_valid(self):
        text = (ROOT / "docs/TOPIC-RESEARCH.md").read_text(encoding="utf-8")
        body = json.loads(re.search(r"```json\n(.+?)```", text, re.S).group(1))
        self.assertEqual(self.codes(body, today=date.fromisoformat(body["date"])), [])
        for word in (*cr.APPROACHES, *cr.HOSTS, str(cr.FRESH_DAYS), cr.NO_VIEWS):
            self.assertIn(word, text)


if __name__ == "__main__":
    unittest.main()
