"""Проверка набора тем тредом (Issue #516, check_topic_set.py): те же отказы, что у сервера, и замечания правил."""
import hashlib
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import check_topic_set as cts  # noqa: E402

BRIEF = "# Облачный бриф\n\ndomain: shop.ru\n\n## Услуги\nДиваны и кровати\n".encode()
SHA = hashlib.sha256(BRIEF).hexdigest()
PAGES = [("https://shop.ru/divany", "Диваны с доставкой по Москве", "Диваны с доставкой")]


def topic(query, asset="Общая тема: таблица размеров", intent="покупка", **extra):
    return {"cluster": "Мебель", "query": query, "intent": intent, "asset": asset, "reason": "услуга из брифа", **extra}


def body(*topics, source="model", sha=SHA):
    return json.dumps({"source": source, "generator": "тред", "brief_sha": sha, "topics": list(topics)},
                      ensure_ascii=False).encode()


class Check(unittest.TestCase):
    def run_check(self, raw, brief=BRIEF, pages=PAGES, manual=False, articles=()):
        return cts.check(raw, brief, list(pages), manual, list(articles))

    def test_good_set_passes(self):
        errors, notes, clean = self.run_check(body(topic("кухонный уголок"), topic("шкаф купе на заказ")))
        self.assertEqual(errors, [])
        self.assertEqual(notes, [])
        self.assertEqual(len(clean["topics"]), 2)

    def test_server_validator_refusals_are_errors(self):
        cases = [
            (b"{", "JSON"),
            (body(topic("x", intent="продажа")), "намерение"),
            (body(topic("кухонный уголок", demand={"count": 1})), "спрос"),
            (body(), "нет тем"),
            (b'{"source": "model", "extra": 1}', "формат"),
            (body(topic("")), "обязательно"),
            (body(topic("а" * 201)), "длиннее"),
        ]
        for raw, word in cases:
            errors, _, _ = self.run_check(raw)
            self.assertEqual(len(errors), 1, raw)
            self.assertIn(word, errors[0][2], raw)

    def test_page_links_are_checked(self):
        for home in ("https://shop.ru", "https://shop.ru/en/", "https://shop.ru/index.php"):
            notes = self.run_check(body(topic("кухонный уголок", pages=[home])))[1]
            self.assertIn("главную страницу", notes[0][2], home)
        url = PAGES[0][0]
        errors, notes, _ = self.run_check(body(topic("кухонный уголок", pages=[url])))
        self.assertEqual((errors, notes), ([], []))
        errors, notes, _ = self.run_check(body(topic("кухонный уголок", pages=[url, "https://shop.ru/net"]),
                                               {**topic("шкаф купе на заказ", pages=[url]), "cluster": "Шкафы"}))
        self.assertEqual((errors, [(n, f) for n, f, _ in notes]), ([], [(1, "pages"), (1, "pages"), (2, "pages")]))
        self.assertEqual(self.run_check(body(topic("кухонный уголок", pages=["divany"])))[0][0][1], "pages")

    def test_service_named_only_on_home_is_a_new_topic_as_on_server(self):
        title = "Мебель на заказ: кухонный уголок, шкаф, диваны"
        for url, notes_count in (("https://shop.ru/", 0), ("https://shop.ru/uslugi", 1)):
            errors, notes, _ = self.run_check(body(topic("кухонный уголок")), pages=[(url, title, "")])
            self.assertEqual((errors, len(notes)), ([], notes_count), url)

    def test_segment_page_needs_proven_demand(self):
        t = topic("диваны для гостиниц", segment="гостиницы")

        def codes(rows, *topics, **kw):
            errors, notes, _ = cts.check(body(*(topics or (t,)), **kw), BRIEF, list(PAGES), True, [], rows)
            return [(n, f) for n, f, _ in errors], notes

        self.assertEqual(codes([("top", "диван для гостиницы", 10)]), ([], []))  # словоформа та же
        self.assertEqual(codes([("total", "диваны для гостиниц", 40)])[0], [])
        for rows in ([], [("top", "диван для гостиницы", 9)], [("similar", "диван для гостиницы", 500)],
                     [("top", "диван для гостиницы с доставкой", 500)], [("top", "диваны", 9000)]):
            self.assertEqual(codes(rows)[0], [(1, "segment")], rows)
        # обычной теме снимок не нужен
        self.assertEqual(codes([], topic("диваны для гостиниц"))[0], [])
        # ручной набор несет число со снимком сам
        demand = {"count": 40, "month": "2026-11", "region": "", "checked_at": "2026-12-01", "source": "wordstat",
                  "snapshot": "wordstat/a.tsv@sha256:" + "b" * 64}
        self.assertEqual(codes([], {**t, "demand": demand}, source="manual")[0], [])
        self.assertEqual(codes([], {**t, "demand": {**demand, "count": 9}}, source="manual")[0], [(1, "segment")])

    def test_segment_with_pii_or_foreign_words(self):
        rows = [("top", "диваны для гостиниц", 50), ("top", "диваны гостиниц ivan example com", 50)]
        for t in (topic("диваны для гостиниц", segment="загородные гостиницы"),
                  topic("диваны гостиниц ivan example com", segment="гостиницы ivan@example.com")):
            errors, _, _ = cts.check(body(t), BRIEF, list(PAGES), False, [], rows)
            self.assertIn("segment", [f for _, f, _ in errors], t)

    def test_service_is_named_as_in_the_brief(self):
        brief = "# Облачный бриф\n\n## Услуги и товары\n\n1. Диваны на заказ.\n2. Ремонт мебели (выезд).\n".encode()

        def run(*topics):
            raw = body(*topics, sha=hashlib.sha256(brief).hexdigest())
            errors, notes, clean = self.run_check(raw, brief=brief)
            return [(n, f) for n, f, _ in errors], [(n, f) for n, f, _ in notes + cts.no_services(clean, brief)]

        self.assertEqual(run(topic("ремонт мебели цена", service="Ремонт мебели (выезд)")), ([], []))
        self.assertEqual(run(topic("ремонт мебели цена", service="ремонт мебели")), ([], []))
        for name in ("Ремонт кресел", "емонт мебели", "Мебель Ремонт"):
            self.assertEqual(run(topic("ремонт мебели цена", service=name))[0], [(1, "service")], name)
        self.assertEqual(run(topic("ремонт мебели цена")), ([], [(None, "service")]))  # напоминание, а не отказ
        # статья о той же услуге странице не мешает, а своя страница услуги видна и по названию
        self.assertEqual(run(topic("ремонт мебели цена", service="ремонт мебели"), topic("ремонт мебели на дому"))[1], [])
        self.assertEqual(run(topic("оттоманки цена", service="Диваны"))[1], [(1, "service")])
        clean = self.run_check(body(topic("кухонный уголок")))[2]
        self.assertEqual(cts.no_services(clean, BRIEF), [])  # раздела услуг в брифе нет: напоминать не о чем
        self.assertEqual(cts.no_services(clean, None), [])

    def test_segment_note_when_brief_is_about_the_same_ymyl(self):
        brief = "# Облачный бриф\n\n## Услуги и товары\n\nМебель для клиник\n".encode()
        raw = body(topic("мебель для клиник", segment="клиники"), sha=hashlib.sha256(brief).hexdigest())
        rows = [("top", "мебель для клиники", 50)]
        errors, notes, _ = cts.check(raw, brief, list(PAGES), False, [], rows)
        self.assertEqual((errors, [n for n, _, _ in notes]), ([], [1]))
        self.assertEqual(cts.check(body(topic("мебель для клиник", segment="клиники")), BRIEF, list(PAGES), False, [], rows)[:2], ([], []))

    def test_segment_notes_follow_server_rules(self):
        rows = [("top", q, 50) for q in ("срочная доставка диванов гостиницам", "срочная доставка диванов школам",
                                         "мебель для клиник врачей")]
        errors, notes, _ = cts.check(body(topic("срочная доставка диванов гостиницам", segment="гостиницы"),
                                          topic("срочная доставка диванов школам", segment="школы"),
                                          topic("мебель для клиник врачей", segment="клиники")), BRIEF, list(PAGES), False, [], rows)
        self.assertEqual(errors, [])
        self.assertEqual([n for n, _, _ in notes], [3])  # разные отрасли не близки; два слова медицины остановит CI
        self.assertIn("медицина", notes[0][2])
        _, notes, _ = cts.check(body(topic("срочная доставка диванов гостиницам", segment="гостиницы")), BRIEF,
                                [("https://shop.ru/hotel", "Гостиницам: доставка мебели в номера", "")], False, [], rows)
        self.assertIn("https://shop.ru/hotel", notes[0][2])

    def test_too_large_body(self):
        errors, _, _ = self.run_check(b" " * (512 * 1024 + 1))
        self.assertIn("КБ", errors[0][2])

    def test_brief_sha_must_match_file(self):
        errors, _, _ = self.run_check(body(topic("кухонный уголок"), sha="f" * 64))
        self.assertEqual([e[1] for e in errors], ["brief_sha"])
        errors, _, _ = self.run_check(body(topic("кухонный уголок")), brief=None)
        self.assertIn("brief-public.md", errors[0][2])

    def test_manual_source_needs_flag(self):
        raw = body(topic("кухонный уголок"), source="manual")
        self.assertEqual([e[1] for e in self.run_check(raw)[0]], ["source"])
        self.assertEqual(self.run_check(raw, manual=True)[0], [])

    def test_pii_in_query_or_asset_is_error(self):
        for t in (topic("кухонный уголок звоните +7 912 345-67-89"), topic("кухонный уголок", asset="Общая тема: пишите ivan@example.org")):
            errors, _, _ = self.run_check(body(t))
            self.assertEqual(len(errors), 1)
            self.assertIn("персональные", errors[0][2])

    def test_ranking_of_companies_is_refused(self):
        for text in ("лучшие агентства продвижения", "лучшее агентство продвижения в нейросетях", "рейтинг SEO агентств",
                     "Топ-10 компаний по ремонту", "топ10 компаний", "топ 3 компании", "топ агентства недвижимости", "10 лучших seo-компаний",
                     "рейтинг веб-студий", "рейтинг сео агентств", "рейтинг надёжных фирм", "лучшие московские студии дизайна",
                     "топ интернет-магазинов мебели", "лучшие кузнечные мастерские", "лучшая веб-студия рядом", "лучшее кадровое агентство",
                     "лучший детский центр", "лучшая школа танцев", "рейтинг автосервисов", "рейтинг стоматологий", "рейтинг кафе",
                     "рейтинг турфирм", "лучшие автошколы",
                     "лучшие мастера по ремонту", "лучший юрист по разводам", "рейтинг юристов", "топовые студии дизайна",
                     "строительные компании рейтинг", "стоматологии казани рейтинг 2026", "агентства недвижимости москвы топ",
                     "компании по ремонту лучшие"):
            errors, _, _ = self.run_check(body(topic(text)))
            self.assertEqual([(n, f) for n, f, _ in errors], [(1, "query")], text)
            self.assertIn("как выбрать", errors[0][2])
        errors, _, _ = self.run_check(body(topic("отзывы об агентстве", asset="Общая тема: рейтинг агентств по отзывам")))
        self.assertEqual([(n, f) for n, f, _ in errors], [(1, "asset")])
        errors, notes, _ = self.run_check(body(topic("рейтинг агентств"), source="manual"), manual=True)
        self.assertEqual((errors, [(n, f) for n, f, _ in notes]), ([], [(1, "query")]))

    def test_list_of_makers_is_only_a_note(self):
        """Мастер по котлам в рейтинге котлов не участник, а завод котлов участник: решает автор набора."""
        for text in ("рейтинг производителей газовых котлов", "топ 5 сервисов рассылки", "лучшие бренды красок", "рейтинг мебельных фабрик"):
            errors, notes, _ = self.run_check(body(topic(text)))
            self.assertEqual((errors, [(n, f) for n, f, _ in notes]), ([], [(1, "query")]), text)
            self.assertIn("клиент сам один из них", notes[0][2])

    def test_ordinary_topics_are_not_rankings(self):
        for text in ("сервис лучше агентства", "вывести сайт компании в топ-10", "продвижение сайтов в топ Яндекса компания", "сайт в топ 10 компаний",
                     "место в рейтинге лучших агентств", "рейтинг компании в Яндекс Картах", "рейтинг магазина на Ozon", "рейтинг врача",
                     "лучшая база компаний", "лучшие блоги компаний", "топ-менеджеры компаний", "лучшее решение сервиса",
                     "подборка компаний по ОКВЭД", "подобрать компании по лучшим действующим клиентам", "сравнение сервисов проверки позиций",
                     "лучшие фасады для кухни", "лучшие школьные рюкзаки", "лучшие фирменные рецепты", "лучшие студийные микрофоны",
                     "рейтинг школьников", "обзор лэптоп брендов", "маникюр у топ-мастера", "топ-мастер в салоне", "лучший мастер-класс",
                     "как выбрать лучшее агентство", "лучшие агентства москвы, как выбрать", "можно ли верить рейтингам компаний",
                     "компании рейтинг в картах", "материалы «лучших производителей» и «лучшие мастера»"):
            self.assertIsNone(cts.ranking(text), text)

    def test_notes_predict_server_rules(self):
        raw = body(topic("кухонный уголок"), topic("кухонный уголок цена"), topic("диваны с доставкой"),
                   topic("стул", asset=""), topic("и в на"))
        errors, notes, _ = self.run_check(raw, pages=PAGES)
        self.assertEqual(errors, [])
        by = {(n, f): text for n, f, text in notes}
        self.assertIn("повторяет тему 1", by[(2, "query")])
        self.assertIn("https://shop.ru/divany", by[(3, "query")])
        self.assertIn("актива", by[(4, "asset")])
        self.assertIn("значимых слов", by[(5, "query")])

    def test_source_of_value_is_required_and_checked(self):
        brief = BRIEF + "\n## Опыт компании\n\nПеретянули 40 диванов за год\n".encode()
        sha = hashlib.sha256(brief).hexdigest()
        own = topic("кухонный уголок", asset="Данные компании: «перетянули 40 диванов»; что чинили чаще")
        made_up = topic("шкаф купе на заказ", asset="Данные компании: «перетянули 90 диванов»; что чинили чаще")
        errors, _, _ = self.run_check(body(own, made_up, topic("пуф", asset="таблица размеров"), sha=sha), brief=brief)
        self.assertEqual([(n, f) for n, f, _ in errors], [(2, "asset"), (3, "asset")])
        # набор сотрудника решает человек
        self.assertEqual(self.run_check(body(made_up, source="manual", sha=sha), brief=brief, manual=True)[0], [])

    def test_former_topic_may_keep_asset_without_source(self):
        """Прежний набор переиздается с теми же темами (Issue #2146): прощается только дословное совпадение query и asset."""
        old = topic("кухонный уголок", asset="таблица размеров уголков")
        made_up = topic("пуф", asset="Данные компании: «перетянули 90 диванов»; что чинили чаще")
        former = [[topic("стул", asset="таблица размеров стульев")], [old, made_up]]

        def check(t):
            errors, notes, _ = cts.check(body(t), BRIEF, list(PAGES), former=former)
            return [(n, f) for n, f, _ in errors], [text for _, f, text in notes if f == "asset"]

        errors, notes = check({**old, "pages": [], "reason": "переиздание"})
        self.assertEqual(errors, [])
        self.assertIn("без источника ценности: 1,", notes[0])
        for changed in ({**old, "query": "кухонный уголок угловой"}, {**old, "query": "Кухонный уголок"},
                        {**old, "asset": "таблица размеров уголков и цен"}, {**old, "asset": "таблица размеров уголков "},
                        {**old, "asset": "таблица размеров стульев"}):
            with self.subTest(changed=changed):
                self.assertEqual(check(changed), ([(1, "asset")], []))
        # источник назван: слова сверяются с брифом и у прежней темы
        self.assertEqual(check(made_up), ([(1, "asset")], []))

    def test_no_pages_is_one_general_note(self):
        _, notes, _ = self.run_check(body(topic("кухонный уголок")), pages=())
        self.assertEqual(len(notes), 1)
        self.assertIsNone(notes[0][0])
        self.assertIn("нужна проверка", notes[0][2])

    def test_short_asset_and_own_article(self):
        raw = body(topic("кухонный уголок", asset="схема"), topic("шкаф купе на заказ"))
        _, notes, _ = self.run_check(raw, articles=[("2026-12/01-shkaf.md", "Шкаф купе на заказ: таблица размеров")])
        by = {(n, f): text for n, f, text in notes}
        self.assertIn("короче 10", by[(1, "asset")])
        self.assertIn("2026-12/01-shkaf.md", by[(2, "query")])

    def test_read_articles_takes_titles_of_month_dirs_only(self):
        with tempfile.TemporaryDirectory() as d:
            c = Path(d)
            (c / "2026-12" / "channels").mkdir(parents=True)
            (c / "topics").mkdir()
            (c / "2026-12" / "01-a.md").write_text('---\ntitle: "Шкаф купе: размеры"\ndate: 2026-12-20\n---\nтекст\n', encoding="utf-8")
            (c / "2026-12" / "02-b.md").write_text("без front matter\n", encoding="utf-8")
            (c / "2026-12" / "channels" / "01-a.vc.md").write_text("---\ntitle: Вариант\n---\n", encoding="utf-8")
            (c / "topics" / "x.md").write_text("---\ntitle: Не статья\n---\n", encoding="utf-8")
            self.assertEqual(cts.read_articles(c), [("2026-12/01-a.md", "Шкаф купе: размеры")])
            self.assertEqual(cts.read_articles(c / "none"), [])

    def test_read_pages_skips_comments(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "site-pages.tsv"
            p.write_text("# url\ttitle\th1\nhttps://a.ru/x\tA\tB\n\nhttps://a.ru/y\n", encoding="utf-8")
            self.assertEqual(cts.read_pages(p), [("https://a.ru/x", "A", "B"), ("https://a.ru/y", "", "")])
            self.assertEqual(cts.read_pages(Path(d) / "none.tsv"), [])


class Returns(unittest.TestCase):
    """Выводы о прежних статьях и страницах доходят до нового набора (Issue #2067)."""

    def returns(self, *topics, pages=PAGES, former=(), **found):
        raw = body(*topics)
        clean = cts.check(raw, BRIEF, list(pages))[2]
        errors, notes = cts.returns(raw, clean, list(pages), [list(names) for names in former], **found)
        return [f for _, f, _ in errors], [text for _, _, text in notes]

    def test_author_answers_about_own_pages(self):
        t = topic("кухонный уголок")
        self.assertEqual(self.returns(t), (["pages"], []))
        self.assertEqual(self.returns(t, topic("шкаф купе на заказ", pages=None)), (["pages"], []))
        for value in ([], [PAGES[0][0]]):  # «таких страниц нет» это тоже ответ, хватает одной темы
            self.assertEqual(self.returns(t, topic("шкаф купе на заказ", pages=value)), ([], []), value)
        for pages in ((), [("https://shop.ru/", "Мебель", "")]):  # привязывать нечего
            self.assertEqual(self.returns(t, pages=pages), ([], []))

    def test_page_people_already_find_needs_a_topic(self):
        first, second = PAGES[0][0], "https://shop.ru/krovati"
        for named, left in (([first], [second]), ([second, "http://www.shop.ru/divany/"], []), ([], [first, second])):
            errors, notes = self.returns(topic("шкаф купе на заказ"), topic("кухонный уголок", pages=named), found=[first, second])
            self.assertEqual((errors, len(notes)), ([], len(left) > 0), named)
            self.assertEqual([url for url in (first, second) if url in "".join(notes)], left)

    def test_one_address_written_differently_is_one_page(self):
        for one, other in (("https://a.ru/%d0%b0", "https://A.ru:443/%D0%B0/"), ("https://a.ru/а", "http://www.a.ru/%D0%B0?x=1#y"),
                           ("https://окна.рф/x", "https://xn--80atjc.xn--p1ai/x")):
            self.assertEqual(self.returns(topic("кухонный уголок", pages=[one]), found=[other]), ([], []), other)
        self.assertEqual(len(self.returns(topic("кухонный уголок", pages=["https://a.ru/X"]), found=["https://a.ru/x"])[1]), 1)

    def test_wordpress_page_number_is_a_page_and_not_the_main_one(self):
        one, two = "https://a.ru/?p=5&utm_source=x", "https://a.ru/?p=7"
        t = topic("кухонный уголок", pages=[one])
        self.assertEqual([two in n for n in self.returns(t, found=["https://a.ru/?p=5", two])[1]], [True])
        self.assertEqual(self.returns(topic("кухонный уголок"), pages=[(one, "Диваны", "")])[0], ["pages"])
        notes = cts.check(body(t), BRIEF, [(one, "Диваны", "")])[1]
        self.assertEqual([n for n in notes if n[1] == "pages"], [])

    def test_mark_of_found_pages_is_the_servers(self):
        src = (HERE.parent / "app/echo_api/generation_input.py").read_text(encoding="utf-8")
        self.assertIn(f'\nFOUND_MARK = "{cts.FOUND_MARK}"\n', src)
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "site-pages.tsv"
            self.assertEqual(cts.read_found(p), [])
            p.write_text("# new_articles=index_share_hold\n" + cts.FOUND_MARK + "https://a.ru/x\n# url\ttitle\th1\nhttps://a.ru/x\tA\tB\n",
                         encoding="utf-8")
            self.assertEqual((cts.read_found(p), cts.read_pages(p)), (["https://a.ru/x"], [("https://a.ru/x", "A", "B")]))

    def test_groups_of_the_former_set_keep_their_names(self):
        new = [{**topic(q, pages=[]), "cluster": c} for q, c in (
            ("кухонный уголок", "Подготовка экспертных статей"), ("шкаф купе на заказ", "Продвижение на картах"),
            ("стол письменный", "Продвижение в соцсетях"))]
        self.assertEqual(self.returns(*new, former=[["продвижения на карте", "Цены"]]), ([], []))
        errors, notes = self.returns(*new, former=[["Экспертные статьи", "Продвижение", "Разработка сайтов", "Карты", "Продвижение на карте"]])
        self.assertEqual((errors, len(notes)), ([], 4))
        self.assertIn("«Экспертные статьи»: сервер сочтет ее продолжением «Подготовка экспертных статей»", notes[0])
        self.assertIn("«Продвижение»: подходит сразу к нескольким («Продвижение на картах», «Продвижение в соцсетях»)", notes[1])
        self.assertIn("«Разработка сайтов»: в новом наборе не нашлась", notes[2])
        self.assertIn("«Карты»: в новом наборе не нашлась", notes[3])  # рядом стояла «Продвижение на карте»: это другая группа
        apart = ["Экспертные статьи", "Подготовка экспертных статей"]  # рядом стояли раньше: сервер помнит все наборы
        self.assertIn("в новом наборе не нашлась", self.returns(*new, former=[["Экспертные статьи"], ["Цены"], apart])[1][0])

    def test_former_set_is_the_last_one_before_today(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertEqual(cts.former_sets(Path(d), b""), [])
            sets = Path(d) / "topics"
            sets.mkdir()
            new = body({**topic("кухонный уголок"), "cluster": "Новая"})
            for name, raw in (("2026-11-01", body({**topic("стол"), "cluster": "Давняя"})),
                              ("2026-12-01", body(topic("стул"), topic("диван"))), ("2026-12-02", b"{"),
                              ("2026-12-03", b'{"topics": [1]}'), ("2026-12-04", body({**topic("шкаф"), "cluster": None})),
                              ("2026-12-05", body({**topic("шкаф"), "asset": 5})), ("2026-12-06", body({**topic("шкаф"), "asset": []})),
                              ("2026-12-27", new), ("2026-12-28", new + b" "),
                              ("notes", new + b"  ")):
                (sets / (name + ".json")).write_bytes(raw)
            sets = [[(t["query"], t["cluster"]) for t in topics] for topics in cts.former_sets(Path(d), new, "2026-12-28")]
            self.assertEqual(sets, [[("стул", "Мебель"), ("диван", "Мебель")], [("стол", "Давняя")]])
            self.assertEqual([t["cluster"] for t in cts.former_sets(Path(d), new, "2026-12-29")[0]], ["Новая"])

    def test_what_works_must_grow_and_what_does_not_must_shrink(self):
        """Автору сказано, какие статьи у клиента находят чаще: набор, где их не стало больше, без ответа не пройдет незаметно."""
        def said(works, new, old):
            return [text for _n, _f, text in cts.leaning(works, [topic(q, intent=i) for q, i in new],
                                                          [topic(q, intent=i) for q, i in old])]
        price, plain, compare = ("цена шкафа", "обучение"), ("шкаф купе", "обучение"), ("шкаф или стеллаж", "сравнение")
        more, less = {"more": ["price", "compare"], "less": []}, {"more": [], "less": ["price"]}
        self.assertEqual(said(more, [price, compare], [price, compare, plain]), [])
        notes = said(more, [price, plain, plain], [price, plain, compare])
        self.assertEqual(len(notes), 2)
        self.assertIn("люди из поиска чаще находят статьи, где есть цена в заголовке, а таких тем в наборе 33%, в прежнем 33%: "
                      "возьмите их больше или напишите в описании PR", notes[0])
        self.assertIn("намерение сравнение, а таких тем в наборе 0%, в прежнем 33%", notes[1])
        self.assertEqual(said(more, [price, compare], []), [])  # прежнего набора нет: хватит и одной
        self.assertEqual([n.split(" а ")[1] for n in said(more, [price], [])], ["таких тем в наборе 0%: возьмите их больше или "
                                                                                 "напишите в описании PR, почему нельзя"])
        self.assertEqual(said(less, [price, plain, plain], [price, plain]) + said(less, [price], []), [])
        self.assertIn("реже находят статьи, где есть цена в заголовке", said(less, [price], [price])[0])
        self.assertEqual(said(less, [plain], [plain]), [])

    def test_note_is_not_given_when_it_cannot_be_followed(self):
        def said(key, new, old, word="more"):
            return len(cts.leaning({word: [key]}, new, old))
        price, plain = topic("цена шкафа"), topic("шкаф купе")
        self.assertEqual(said("price", [price, plain], [price]), 0)  # половины набора хватает
        self.assertEqual(said("price", [price, plain, plain], [price]), 1)
        page, trade = topic("шкаф купе"), {**topic("шкафы для клиник"), "segment": "Клиники"}
        self.assertEqual(said("industry", [trade] * 8 + [page] * 22, [trade] * 8 + [page] * 12), 0)  # больше восьми не бывает
        self.assertEqual(said("industry", [trade] * 7 + [page] * 22, [trade] * 8 + [page] * 12), 1)
        general, calc, case = (topic("пуф", asset=a + ": x") for a in ("Общая тема", "Свой расчет", "Разбор случая"))
        self.assertEqual(said("general", [general] * 5 + [calc] * 15, [general] * 5 + [calc] * 10), 0)  # шестая это ошибка
        self.assertEqual(said("general", [general] * 4 + [calc] * 15, [general] * 5 + [calc] * 10), 1)
        both = {"more": ["calc", "case"]}  # у темы один источник: больше сразу обоих не взять
        self.assertEqual(cts.leaning(both, [calc, case], [calc, case]), [])
        self.assertEqual(len(cts.leaning(both, [calc, general, general, general], [calc, case])), 2)
        self.assertEqual(len(cts.leaning(both, [calc], [calc, case])), 1)  # второго нет совсем

    def test_former_set_without_sources_of_value_is_not_a_zero(self):
        general, calc = topic("шкаф купе", asset="Общая тема: x"), topic("пуф", asset="Свой расчет: x")
        former = topic("стол", asset="таблица размеров")
        works = {"less": ["general"]}
        self.assertEqual(cts.leaning(works, [general, calc], [former] * 9), [])  # сколько их было, неизвестно
        self.assertEqual(cts.leaning(works, [general, calc], [former] * 9 + [general, calc, calc])[0][2].count("в прежнем 33%"), 1)


class Cli(unittest.TestCase):
    def test_exit_codes_and_output(self):
        with tempfile.TemporaryDirectory() as d:
            inp = Path(d) / "content" / "shop-ru"
            inp.mkdir(parents=True)
            (inp / "brief-public.md").write_bytes(BRIEF)
            (inp / "site-pages.tsv").write_text("# url\ttitle\th1\n", encoding="utf-8")
            (inp / "topics").mkdir()
            (inp / "topics" / "2026-12-01.json").write_bytes(body({**topic("стул"), "cluster": "Стулья"}))
            good, bad = Path(d) / "good.json", Path(d) / "bad.json"
            good.write_bytes(body(topic("кухонный уголок")))
            bad.write_bytes(body(topic("кухонный уголок"), sha="0" * 64))
            cmd = [sys.executable, "-E", "-s", str(HERE / "check_topic_set.py"), "--input", str(inp), "--set"]
            ok = subprocess.run(cmd + [str(good)], capture_output=True, text=True)
            self.assertEqual(ok.returncode, 0, ok.stdout + ok.stderr)
            self.assertIn("можно загружать", ok.stdout)
            self.assertIn("источник ценности: общая тема 1", ok.stdout)
            self.assertIn("группа прежнего набора «Стулья»", ok.stdout)
            again = topic("стул", asset="таблица размеров стульев")
            (inp / "topics" / "2026-12-02.json").write_bytes(body(again))
            good.write_bytes(body({**again, "pages": []}))
            ok = subprocess.run(cmd + [str(good)], capture_output=True, text=True)
            self.assertEqual((ok.returncode, "без источника ценности: 1," in ok.stdout), (0, True), ok.stdout)
            (inp / "topics" / "2026-12-02.json").unlink()
            no = subprocess.run(cmd + [str(good)], capture_output=True, text=True)
            self.assertEqual((no.returncode, "источник ценности не назван" in no.stdout), (1, True), no.stdout)
            good.write_bytes(body(topic("кухонный уголок")))
            no = subprocess.run(cmd + [str(bad)], capture_output=True, text=True)
            self.assertEqual(no.returncode, 1)
            self.assertIn("brief_sha", no.stdout)
            (inp / "site-pages.tsv").write_text("# url\ttitle\th1\nhttps://shop.ru/divany\tДиваны\t\n", encoding="utf-8")
            no = subprocess.run(cmd + [str(good)], capture_output=True, text=True)
            self.assertEqual((no.returncode, "поля pages нет ни у одной темы" in no.stdout), (1, True), no.stdout)
            (inp / "site-pages.tsv").write_text(cts.at.mark({"more": ["price"], "less": []}) + cts.FOUND_MARK +
                                                "https://shop.ru/divany\nhttps://shop.ru/divany\tДиваны\t\n", encoding="utf-8")
            good.write_bytes(body(topic("кухонный уголок", pages=[])))
            ok = subprocess.run(cmd + [str(good)], capture_output=True, text=True)
            self.assertEqual((ok.returncode, "ни одна тема не называет: https://shop.ru/divany." in ok.stdout), (0, True), ok.stdout)
            self.assertIn("цена в заголовке, а таких тем в наборе 0%, в прежнем 0%", ok.stdout)
            good.write_bytes(body(topic("кухонный уголок"), source="manual"))  # набор сотрудника решает человек
            ok = subprocess.run([*cmd, str(good), "--manual"], capture_output=True, text=True)
            self.assertEqual((ok.returncode, "прежнего набора" in ok.stdout), (0, False), ok.stdout)


if __name__ == "__main__":
    unittest.main()
