import ast
import inspect
import contextlib
import datetime as dt
import io
import random
import re
import tempfile
import unittest
from collections import Counter
from pathlib import Path
from unittest import mock

import check_articles as ca

TODAY = dt.date(2026, 12, 10)

BRIEF = """# Облачный бриф acme
channels: site, tg
domain: acme.example
- Рынок: от 7 500 руб за 30 статей, 35-60 тыс руб за 40 статей. Рост показов 46%, страниц 32.
- Проверено 03.12.2026.
"""
BRIEF_SHA = ca.hashlib.sha256(BRIEF.encode()).hexdigest()[:12]

TITLE = "SEO продвижение сайта цена: состав работ и сроки 2026"  # 50-60 знаков, ключ в начале


def words(seed: int, n: int) -> str:
    rnd = random.Random(seed)
    syl = ["ка", "ло", "ми", "ту", "ре", "на", "по", "ве", "ди", "со", "гу", "бе", "ша", "ли", "до", "ню"]
    return " ".join("".join(rnd.choice(syl) for _ in range(rnd.randint(2, 4))) for _ in range(n))


def card(**over) -> dict:
    d = {
        "title": TITLE, "description": "Что входит в продвижение и сколько это занимает по времени.",
        "date": "2026-12-10", "status": "draft", "primary_query": "SEO продвижение сайта цена", "intent": "покупка",
        "asset": "таблица состава работ с датой проверки", "decision": "новая", "closest": "нет", "demand": "нет данных",
        "brief_sha": BRIEF_SHA, "ymyl": "нет",
    }
    d.update(over)
    return {k: v for k, v in d.items() if v is not None}


def article(meta: dict, body: str) -> str:
    return "---\n" + "\n".join(f"{k}: {v}" for k, v in meta.items()) + "\n---\n" + body


GOOD_BODY = (
    "Состав работ по этапам.\n\n| Этап | Срок |\n|---|---|\n| Аудит | 2 недели |\n\n" + words(1, 120) + "\n\n"
    "Рынок: от 7 500 руб за 30 статей.\n"
)


class Repo:
    """Временный каталог content/ с одним клиентом acme."""

    def __init__(self, tc):
        self.tmp = tempfile.TemporaryDirectory()
        tc.addCleanup(self.tmp.cleanup)
        self.content = Path(self.tmp.name) / "content"
        self.client("acme")

    def client(self, name, brief=BRIEF):
        (self.content / name).mkdir(parents=True, exist_ok=True)
        (self.content / name / "brief-public.md").write_text(brief, encoding="utf-8")

    def write(self, rel, text, client="acme"):
        p = self.content / client / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")
        return p

    def art(self, name="01-seo-price.md", meta=None, body=GOOD_BODY, client="acme"):
        return self.write(f"2026-12/{name}", article(meta or card(), body), client)

    def run(self, **kw):
        return ca.run(self.content, today=kw.pop("today", TODAY), **kw)


def codes(findings, level="error"):
    return sorted(f.code for f in findings if f.level == level)


class Base(unittest.TestCase):
    def setUp(self):
        self.r = Repo(self)


class ArticleCard(Base):
    def test_title_fixture_in_range(self):
        self.assertTrue(50 <= len(TITLE) <= 60, len(TITLE))

    def test_good_article_passes(self):
        self.r.art()
        f = self.r.run()
        self.assertEqual(codes(f), [], f)

    def test_missing_primary_query_and_asset(self):
        self.r.art(meta=card(primary_query=None, asset=None))
        f = self.r.run()
        self.assertEqual(codes(f).count("card-field"), 2)

    def test_empty_asset_value_blocks(self):
        self.r.art(meta=card(asset="нет"))
        self.assertIn("asset", codes(self.r.run()))

    def test_bad_enums_and_formats(self):
        self.r.art(meta=card(intent="продажа", ymyl="еда", decision="потом", demand="много", brief_sha="xyz"))
        c = codes(self.r.run())
        self.assertGreaterEqual(c.count("card-format"), 5)

    def test_segment_is_optional_and_short(self):
        for value, want in (("логистика", []), ("я" * 60, []), ("я" * 61, ["card-format"]), ("<b>", ["card-format"])):
            self.r.art(meta=card(segment=value))
            self.assertEqual(codes(self.r.run()), want, value)

    def test_demand_with_wordstat_ok(self):
        self.r.art(meta=card(demand="1 200, Вордстат, Россия, 30 дней, 09.12.2026"))
        self.assertEqual(codes(self.r.run()), [])

    def test_title_length(self):
        self.r.art(meta=card(title="SEO продвижение сайта цена"))
        self.assertIn("title", codes(self.r.run()))

    def test_title_key_not_at_start(self):
        self.r.art(meta=card(title="Состав работ, сроки и этапы: SEO продвижение сайта цена"))
        self.assertIn("title-key", codes(self.r.run()))

    def test_title_key_in_other_word_forms_ok(self):
        self.r.art(meta=card(title="SEO продвижения сайта: цены, состав работ и сроки 2026"))
        self.assertNotIn("title-key", codes(self.r.run()))

    def test_long_query_is_shortened_in_title(self):
        """Ключ длиннее 60 знаков: целиком он нарушал бы длину title, сокращенный нарушал бы title-key."""
        query = "Силикатная краска или акриловая штукатурка для кирпичного фасада"
        for title, bad in (("Силикатная краска или акриловая штукатурка: что выбрать", []),
                           ("Силикатная краска или акриловая штукатурка для дома и дачи", []),
                           (query, ["title"]),
                           ("Акриловая штукатурка или краска для кирпичного фасада дома", ["title-key"]),  # нет первого слова
                           ("Силикатная краска и фасад: что проверить перед ремонтом", ["title-key"]),
                           ("Какой материал выбрать для дома: силикатная краска или акриловая", ["title", "title-key"])):
            with self.subTest(title):
                self.r.art(meta=card(title=title, primary_query=query))
                self.assertEqual(sorted(c for c in codes(self.r.run()) if c.startswith("title")), bad)

    def test_query_that_fits_must_stand_whole(self):
        query = "Силикатная краска или акриловая штукатурка для дачи в Томске"
        self.assertEqual(len(query), ca.DEFAULTS["title"]["max"])
        self.r.art(meta=card(title="Силикатная краска или акриловая штукатурка: что выбрать", primary_query=query))
        self.assertIn("title-key", codes(self.r.run()))

    def test_yo_and_h1_blocked(self):
        self.r.art(body=GOOD_BODY + "\nЕщё один абзац.\n\n# Заголовок\n")
        c = codes(self.r.run())
        self.assertIn("yo", c)
        self.assertIn("h1", c)

    def test_broken_front_matter(self):
        self.r.write("2026-12/01-x.md", "без карточки")
        self.assertIn("front-matter", codes(self.r.run()))

    def test_lone_cr_and_angle_brackets_in_title_are_refused(self):
        # одиночный CR: Python видит одну строку, blog.mjs отклоняет файл; < и > в title это разметка на площадке
        text = self.r.art().read_text(encoding="utf-8")
        self.r.write("2026-12/01-seo-price.md", text.replace("ymyl: нет", "ymyl: нет\rslug: evil", 1))
        self.assertIn("front-matter", codes(self.r.run()))
        self.r.write("2026-12/01-seo-price.md", text.replace("title: ", "title: <b>", 1))
        self.assertIn("title", codes(self.r.run()))

    def test_hidden_line_separators_in_front_matter_are_refused(self):
        # NEL, VT, FF, U+2028: GitHub показывает одну строку, splitlines режет на две и подменяет поле (Issue #226)
        for sep in ("\x85", "\x0b", "\x0c", "\u2028", "\u2029", "\x00"):
            with self.subTest(sep=repr(sep)):
                text = self.r.art().read_text(encoding="utf-8").replace("ymyl: нет", "ymyl: нет" + sep + "date: 2026-01-01", 1)
                self.r.write("2026-12/01-seo-price.md", text)
                self.assertIn("front-matter", codes(self.r.run()))

    def test_unknown_channel_and_channel_not_in_brief(self):
        self.r.art(meta=card(channels="site, vk"))
        self.assertIn("channels", codes(self.r.run()))
        self.r.art(meta=card(channels="tg, site"))
        self.assertIn("card-format", codes(self.r.run()))

    def test_brief_sha_mismatch_goes_to_review(self):
        self.r.art(meta=card(brief_sha="0" * 12))
        f = self.r.run()
        self.assertEqual(codes(f), [])
        self.assertIn("brief-sha", codes(f, "review"))

    def test_asset_table_without_table_goes_to_review(self):
        self.r.art(body=words(2, 80))
        self.assertIn("asset-missing", codes(self.r.run(), "review"))

    def test_named_source_of_value_must_be_in_text(self):
        meta = card(asset="Данные компании: «рост показов 46%, страниц 32»; что за этим стоит")
        self.r.art(meta=meta)
        found = self.r.run()
        self.assertEqual((codes(found), "own-value" in codes(found, "review")), ([], True))
        self.r.art(meta=meta, body=GOOD_BODY + "\nРост показов составил 46%, страниц стало 32.\n")
        self.assertNotIn("own-value", codes(self.r.run(), "review"))


class Prices(Base):
    def test_price_not_in_brief_blocks(self):
        self.r.art(body=GOOD_BODY + "\nУслуга стоит 12 345 руб в месяц.\n")
        self.assertIn("price", codes(self.r.run()))

    def test_price_symbol_variants_blocked(self):
        self.r.art(body=GOOD_BODY + "\nОт 99 000 ₽ и ₽ 55 000.\n")
        f = [x for x in self.r.run() if x.code == "price"]
        self.assertEqual(len(f), 2)

    def test_price_from_brief_passes_in_other_spelling(self):
        self.r.art(body=GOOD_BODY + "\nЕще вариант: 7500 ₽ или 35 тыс. руб и 60 000 рублей.\n")
        self.assertNotIn("price", codes(self.r.run()))

    def test_price_in_sources_line_passes(self):
        body = GOOD_BODY + "\n## Источники\n- [Тарифы](https://example.com/p), проверено 01.12.2026: 12 345 руб\n"
        self.r.art(body=body.replace("Рынок", "Рынок. Цена 12 345 руб. Рынок"))
        self.assertNotIn("price", codes(self.r.run()))

    def test_price_file_counts_as_brief(self):
        self.r.write("prices.md", "Аудит: 20 000 руб")
        self.r.art(body=GOOD_BODY + "\nАудит стоит 20 000 руб.\n")
        self.assertNotIn("price", codes(self.r.run()))

    def test_word_rubrika_is_not_a_price(self):
        self.r.art(body=GOOD_BODY + "\nВ рубрике 500 статей. Рубрика 300 лучших.\n")
        self.assertNotIn("price", codes(self.r.run()))


class Queries(Base):
    def test_price_vs_cost_same_client_conflicts(self):
        self.r.art("01-a.md", card(primary_query="SEO продвижение сайта цена"))
        self.r.art("02-b.md", card(primary_query="стоимость SEO продвижения сайта", title="Стоимость SEO продвижения сайта: сколько платят в 2026"), GOOD_BODY.replace(words(1, 120), words(7, 120)))
        f = self.r.run()
        self.assertEqual([x.file.split("/")[-1] for x in f if x.code == "query-conflict"], ["01-a.md", "02-b.md"])

    def test_different_clients_do_not_conflict(self):
        self.r.client("other")
        self.r.art("01-a.md", card(primary_query="SEO продвижение сайта цена"))
        self.r.art("01-a.md", card(primary_query="SEO продвижение сайта цена"), GOOD_BODY.replace(words(1, 120), words(9, 120)), client="other")
        self.assertNotIn("query-conflict", codes(self.r.run()))

    def test_geo_difference_conflicts(self):
        self.r.art("01-a.md", card(primary_query="SEO продвижение сайта"))
        self.r.art("02-b.md", card(primary_query="SEO продвижение сайта в Казани", title="SEO продвижение сайта в Казани: этапы работ и сроки 2026"), GOOD_BODY.replace(words(1, 120), words(7, 120)))
        self.assertIn("query-conflict", codes(self.r.run()))

    def test_plan_topic_conflicts_but_own_slug_does_not(self):
        self.r.write("plan.tsv", "# slug\tquery\nseo-price\tSEO продвижение сайта цена\nother\tстоимость SEO продвижения сайта\n")
        self.r.art("01-seo-price.md")
        f = self.r.run()
        msgs = [x.message for x in f if x.code == "query-conflict"]
        self.assertEqual(len(msgs), 1)
        self.assertIn("тема плана other", msgs[0])

    def test_site_page_conflicts_unless_update(self):
        self.r.write("site-pages.tsv", "https://acme.example/seo/\tSEO продвижение сайта: цена\tSEO продвижение сайта цена\n")
        self.r.art()
        self.assertIn("query-conflict", codes(self.r.run()))
        self.r.art(meta=card(decision="обновление https://acme.example/seo/", closest="https://acme.example/seo/"))
        f = self.r.run()
        self.assertNotIn("query-conflict", codes(f))
        self.assertNotIn("update-target", codes(f))

    def test_update_unknown_target_blocks(self):
        self.r.art(meta=card(decision="обновление net-takoy"))
        self.assertIn("update-target", codes(self.r.run()))

    def test_similar_queries_go_to_review(self):
        self.r.art("01-a.md", card(primary_query="SEO продвижение сайта малого бизнеса"))
        self.r.art("02-b.md", card(primary_query="SEO продвижение сайта", title="SEO продвижение сайта: этапы, роли и сроки работ в 2026 году"), GOOD_BODY.replace(words(1, 120), words(7, 120)))
        f = self.r.run()
        self.assertNotIn("query-conflict", codes(f))
        self.assertIn("query-similar", codes(f, "review"))

    def test_stemming_helpers(self):
        cfg = ca.load_config(Path("/nonexistent"))
        self.assertEqual(ca.query_stemset("SEO продвижение сайта цена", cfg), ca.query_stemset("стоимость SEO продвижения сайта", cfg))
        self.assertNotEqual(ca.query_stemset("SEO аудит сайта", cfg), ca.query_stemset("GEO аудит сайта", cfg))


class TextSimilarity(Base):
    def _two(self, body_b):
        self.r.art("01-a.md", card(primary_query="SEO продвижение сайта цена"), GOOD_BODY)
        self.r.art("02-b.md", card(primary_query="аудит сайта для малого бизнеса", title="Аудит сайта для малого бизнеса: чек-лист и сроки проверки 2026"), body_b)
        return self.r.run()

    def test_copy_with_ten_percent_replaced_blocks(self):
        rnd = random.Random(5)
        ws = GOOD_BODY.split(" ")
        for i in rnd.sample(range(len(ws)), len(ws) // 10):
            ws[i] = "заменено"
        f = self._two(" ".join(ws))
        self.assertIn("text-duplicate", codes(f))

    def test_same_cluster_below_attention(self):
        shared = " ".join(words(1, 120).split()[:12])
        f = self._two("Другая таблица.\n\n| Этап | Срок |\n|---|---|\n| Проверка | 1 неделя |\n\n" + shared + " " + words(33, 120) + "\n")
        self.assertNotIn("text-duplicate", codes(f))
        self.assertNotIn("text-similar", codes(f, "review"))

    def test_third_of_another_article_blocks(self):
        base = GOOD_BODY.split(" ")
        f = self._two(" ".join(base[: int(len(base) * 0.4)]) + " " + words(44, 90))
        self.assertIn("text-duplicate", codes(f))

    def test_between_thresholds_goes_to_review(self):
        base = GOOD_BODY.split(" ")
        part = " ".join(base[: int(len(base) * 0.18)]) + " " + words(44, 110)
        f = self._two(part)
        self.assertNotIn("text-duplicate", codes(f))
        self.assertIn("text-similar", codes(f, "review"))


class Sources(Base):
    def _body(self, line):
        return GOOD_BODY + f"\n## Источники\n{line}\n"

    def test_source_without_date_blocks(self):
        self.r.art(body=self._body("- [Яндекс](https://yandex.ru/support)"))
        self.assertIn("source-date", codes(self.r.run()))

    def test_source_older_than_180_days_blocks(self):
        self.r.art(body=self._body("- [Яндекс](https://yandex.ru/support), проверено 01.06.2026"))
        self.assertIn("source-date", codes(self.r.run()))

    def test_fresh_source_passes(self):
        self.r.art(body=self._body("- [Яндекс](https://yandex.ru/support), проверено 01.12.2026"))
        self.assertNotIn("source-date", codes(self.r.run()))

    def test_future_and_impossible_dates_block(self):
        self.r.art(body=self._body("- [A](https://a.example/), проверено 01.01.2027\n- [B](https://b.example/), проверено 31.02.2026"))
        self.assertEqual(codes(self.r.run()).count("source-date"), 2)

    def test_line_without_link_blocks(self):
        self.r.art(body=self._body("- Яндекс, проверено 01.12.2026"))
        self.assertIn("source-link", codes(self.r.run()))

    def test_old_source_in_unchanged_file_is_ignored(self):
        p = self.r.art(body=self._body("- [Яндекс](https://yandex.ru/support), проверено 01.06.2026"))
        self.r.art("02-new.md", card(primary_query="аудит сайта для малого бизнеса", title="Аудит сайта для малого бизнеса: чек-лист и сроки проверки 2026"), words(55, 130) + "\n\n| a | b |\n|---|---|\n| 1 | 2 |\n")
        new = (self.r.content / "acme/2026-12/02-new.md")
        f = ca.run(self.r.content, changed={str(new)}, today=TODAY)
        self.assertNotIn("source-date", codes(f))
        self.assertTrue(p.exists())


class Review(Base):
    def test_number_without_source_is_review_only(self):
        self.r.art(body=GOOD_BODY + "\nРост составил 73%, 1 250 клиентов.\n")
        f = self.r.run()
        self.assertEqual(codes(f), [])
        nums = [x.message for x in f if x.code == "number"]
        self.assertTrue(any("73" in m for m in nums) and any("1250" in m for m in nums), nums)

    def test_number_from_brief_not_listed(self):
        self.r.art(body=GOOD_BODY + "\nРост показов 46%, страниц 32.\n")
        self.assertFalse([x for x in self.r.run() if x.code == "number" and ("46" in x.message or " 32 " in x.message)])

    def test_link_phrases_review_only(self):
        self.r.art(body=GOOD_BODY + "\nИсследования показывают рост. Эксперты считают иначе. По статистике спрос растет.\n")
        f = self.r.run()
        self.assertEqual(codes(f), [])
        self.assertEqual(codes(f, "review").count("no-source-phrase"), 3)


class OwnLinks(Base):
    """Ссылки статьи на страницы своего сайта (Issue #1880): замечания проверяющему, не блок."""
    PAGES = "# url\ttitle\th1\nhttps://www.acme.example/uslugi/\tУслуги\tУслуги\nhttps://acme.example/%D0%B0/\tА\tА\n"

    def said(self, link, pages=PAGES, brief=BRIEF):
        self.r.client("acme", brief)
        self.r.write("site-pages.tsv", pages)
        self.r.art(body=GOOD_BODY + f"\n{link}\n")
        found = self.r.run()
        self.assertFalse([x for x in codes(found) if x.startswith("own-link")])
        return [x for x in codes(found, "review") if x.startswith("own-link")]

    def test_domain_with_www_in_brief_is_the_same_site(self):
        brief = BRIEF.replace("acme.example", "www.acme.example")
        self.assertNotEqual(brief, BRIEF)
        self.assertEqual(self.said("[у](https://acme.example/uslugi/)", brief=brief), [])

    def test_cyrillic_domain_and_punycode_are_one_site(self):
        """Issue #1891: кабинет пишет в бриф punycode, человек в статье и в брифе может писать кириллицу."""
        puny, cyr = "xn--80atjc.xn--p1ai", "окна.рф"
        for written in (puny, cyr, f"https://www.{cyr}/", "Окна.РФ", "XN--80ATJC.XN--P1AI", cyr + "."):
            with self.subTest(written=written):
                self.assertEqual(ca.brief_domain(f"domain: {written}\n").removeprefix("www."), puny)
        self.assertEqual(ca.brief_domain("domain: йод.рф".replace("й", "и\u0306")), ca.ascii_host("йод.рф"))
        long = "".join(chr(0x4E00 + i) for i in range(20000))  # не имя: возвращается как есть и сразу
        self.assertEqual(ca.ascii_host(long), long)
        many = "а." * 200 + "рф"  # метки короткие, но все имя длиннее 253 знаков
        self.assertEqual(ca.ascii_host(many), many)
        self.assertEqual(ca.ascii_host("Окна.РФ."), puny)  # точка конца предложения после адреса
        self.assertEqual(ca.ascii_host("acme.ru»"), "acme.ru»")  # знак не часть имени и в punycode не уходит
        self.assertEqual(ca.page_key("https://окна.рф:443/ceny"), puny + ":443/ceny")
        # латинский домен читается как раньше: кириллица после точки это не зона
        for line, domain in (("Сайт: acme.ru.Работаем с 2010", "acme.ru"), ("Сайт: acme.ru.Сайтов два", "acme.ru"),
                             ("Сайт: эл.версия каталога\ndomain: acme.ru", "acme.ru"), ("Сайт: в.разработке", None),
                             ("Сайт: пример.онлайн.", ca.ascii_host("пример.онлайн"))):
            with self.subTest(line=line):
                self.assertEqual(ca.brief_domain(line), domain)
        for domain in (puny, cyr):
            for listed in (puny, cyr):
                brief = BRIEF.replace("acme.example", domain)
                self.assertNotEqual(brief, BRIEF)
                pages = f"https://{listed}/uslugi/\tУслуги\tУслуги\n"
                for host in (puny, "www." + cyr, "Окна.РФ", "blog." + cyr):
                    with self.subTest(domain=domain, listed=listed, host=host):
                        said = self.said(f"[у](https://{host}/uslugi/)", pages, brief)
                        self.assertEqual(said, ["own-link-unknown"] if host.startswith("blog.") else [])
                        self.assertNotIn("external-link", codes(self.r.run(), "review"))
                self.assertEqual(self.said("[ч](https://дома.рф/uslugi/)", pages, brief), ["own-link-none"])
                self.assertIn("external-link", codes(self.r.run(), "review"))
                self.assertEqual(self.said(f"[у](https://{cyr}/uslugi/)", ca.LINKS_HOME_MARK + "\n" + pages, brief),
                                 ["own-link-trial"])

    def test_known_page_in_any_spelling_is_fine(self):
        for url in ("https://acme.example/uslugi/", "http://WWW.acme.example/uslugi?a=1#forma", "https://acme.example/а/"):
            with self.subTest(url=url):
                self.assertEqual(self.said(f"[услуги]({url})"), [])

    def test_missing_unknown_and_relative(self):
        self.assertEqual(self.said("без ссылки"), ["own-link-none"])
        self.assertEqual(self.said("[чужое](https://other.example/) [обман](https://notacme.example/uslugi/)"), ["own-link-none"])
        self.assertEqual(self.said("## Источники\n\n- [у](https://acme.example/uslugi/), проверено 03.12.2026"), ["own-link-none"])
        self.assertEqual(self.said("[нет](https://acme.example/net/) [нет](https://acme.example/net/)"), ["own-link-unknown"])
        self.assertEqual(self.said("[услуги](/uslugi/)"), ["own-link-relative"])

    def test_no_list_or_no_domain_says_nothing(self):
        self.assertEqual(self.said("без ссылки", pages="# нет списка страниц\n"), [])
        self.assertEqual(self.said("без ссылки", brief=BRIEF.replace("domain:", "")), [])

    def test_link_trial_leaves_only_the_home_page(self):
        pages = ca.LINKS_HOME_MARK + "\n" + self.PAGES + "https://acme.example/\tГлавная\tГлавная\n"
        self.assertEqual(self.said("[г](https://acme.example/#forma)", pages), [])
        self.assertEqual(self.said("[у](https://acme.example/uslugi/)", pages), ["own-link-trial"])
        src = "[г](https://acme.example/)\n\n## Источники\n\n- [%s](%s), проверено 13.12.2026"
        self.assertEqual(self.said(src % ("К", "https://acme.example/uslugi/"), pages), ["own-link-trial"])
        self.assertEqual(self.said(src % ("Г", "https://acme.example/"), pages), [])
        src = (Path(ca.__file__).parents[1] / "app/echo_api/generation_input.py").read_text(encoding="utf-8")
        self.assertIn(f'LINKS_HOME_MARK = "{ca.LINKS_HOME_MARK}"', src)


class LinkSchemes(Base):
    BAD = [
        "[клик](javascript:alert(1))", "[клик](JaVaScRiPt:alert(1))", "[клик]( data:text/html;base64,AAAA )",
        "[клик](vbscript:msgbox)", "[клик](java&#x73;cript:alert(1))", "[клик](java%73cript:alert(1))",
        "[клик](&#106;avascript:alert(1))", "[клик](ja\tvascript:alert(1))", "[клик](<javascript:alert(1)>)",
        "[клик](javascript\\:alert(1))", "[а [б]](javascript:alert(1))", "![а [б]](data:text/html;base64,AAAA)",
        "[клик][м]\n\n[м]: javascript:alert(1)", "<javascript:alert(1)>", "![к](data:image/svg+xml;base64,AAAA)",
        '<a href="javascript:alert(1)">клик</a>', "<a href='JAVASCRIPT:alert(1)'>клик</a>", "<a href=javascript:alert(1)>клик</a>",
        '<img src="data:image/gif;base64,AAAA">', "[файл](file:///etc/passwd)",
    ]
    GOOD = [
        "[сайт](https://acme.example/price)", "[сайт](http://acme.example)", "[раздел](#sostav)", "[страница](/price/)",
        "[страница](../02-other/)", "[вопрос](price.md?x=data:y)", "Адрес https://acme.example/data:x без схемы ссылки.",
        "[a](https://acme.example/?u=javascript:1)",
    ]

    def test_unsafe_schemes_block(self):
        for link in self.BAD:
            with self.subTest(link=link):
                self.r.art(body=GOOD_BODY + f"\n{link}\n")
                self.assertIn("link-scheme", codes(self.r.run()))

    def test_safe_links_pass(self):
        for link in self.GOOD:
            with self.subTest(link=link):
                self.r.art(body=GOOD_BODY + f"\n{link}\n")
                self.assertNotIn("link-scheme", codes(self.r.run()))

    def test_unsafe_link_in_sources_blocks(self):
        self.r.art(body=GOOD_BODY + "\n## Источники\n\n- [x](javascript:alert(1)), проверено 03.12.2026\n")
        self.assertIn("link-scheme", codes(self.r.run()))

    def test_mailto_and_tel_go_to_review(self):
        self.r.art(body=GOOD_BODY + "\n[почта](mailto:info@acme.example) и [телефон](tel:+70000000000)\n")
        f = self.r.run()
        self.assertNotIn("link-scheme", codes(f))
        self.assertEqual(codes(f, "review").count("link-contact"), 2)



class Pii(Base):
    def test_phone_blocks(self):
        for s in ["+7 (999) 123-45-67", "8 999 123 45 67", "+79991234567"]:
            self.r.art(body=GOOD_BODY + f"\nЗвоните {s}.\n")
            self.assertIn("pii", codes(self.r.run()), s)

    def test_email_blocks(self):
        self.r.art(body=GOOD_BODY + "\nПишите ivan@mail.example.\n")
        self.assertIn("pii", codes(self.r.run()))

    def test_pii_in_front_matter_blocks(self):
        self.r.art(meta=card(audience="пишите a.b@x.example"))
        self.assertIn("pii", codes(self.r.run()))

    def test_inn_snils_passport_address(self):
        for s in ["ИНН 7707083893", "СНИЛС 112-233-445 95", "паспорт серия 45 12 номер 123456", "ул. Ленина, д. 5"]:
            self.r.art(body=GOOD_BODY + f"\n{s}\n")
            self.assertIn("pii", codes(self.r.run()), s)

    def test_prices_and_years_are_not_phones(self):
        self.r.art(body=GOOD_BODY + "\nС 8 500 000 штук в 2026 году, 7 500 руб.\n")
        self.assertNotIn("pii", codes(self.r.run()))


VARIANT_TG = (
    "**Как посчитать SEO продвижение сайта: таблица этапов**\n\n"
    "Внутри таблица состава работ по этапам и срокам. Аудит занимает 2 недели, затем идет план работ. "
    "Таблица помогает сравнить объем работ у разных подрядчиков и понять, за что вы платите, не вчитываясь в договор. "
    "Подходит владельцам малого бизнеса, которые выбирают между специалистом и агентством и хотят увидеть состав работ.\n\n"
    "Читать: {{article_url}}\n\n#seo #сайт\n"
)


class Variants(Base):
    def setUp(self):
        super().setUp()
        self.r.art(meta=card(channels="site, tg"))

    def variant(self, body=VARIANT_TG, article="01-seo-price", channel="tg", name=None, kind="chek"):
        meta = f"---\narticle: {article}\nchannel: {channel}\nformat: {kind}\n---\n"
        return self.r.write(f"2026-12/channels/{name or article + '.' + channel}.md", meta + body)

    def test_missing_variant_blocks(self):
        self.assertIn("variant-missing", codes(self.r.run()))

    def test_good_variant_passes(self):
        self.variant()
        f = self.r.run()
        self.assertEqual(codes(f), [], f)

    def test_post_does_not_need_the_channels_line(self):
        self.r.art(meta=card())  # channels по умолчанию: только site, карточка принятой статьи не меняется
        self.variant()
        self.assertEqual(codes(self.r.run()), [])

    def test_post_for_a_channel_the_client_removed_does_not_stop_the_new_brief(self):
        self.variant()
        self.variant(channel="vk")  # в брифе только site и tg
        f = self.r.run()
        self.assertEqual(codes(f), [], f)
        self.assertIn("variant-channel", codes(f, "review"))

    def test_format_is_required_and_known(self):
        for kind, bad in [("", True), ("anons", True), *((k, False) for k in ca.POST_FORMATS)]:
            self.variant(kind=kind)
            self.assertEqual("variant-format" in codes(self.r.run()), bad, kind)

    def test_table_of_contents_instead_of_advice_blocks(self):
        for line, bad in [("В статье:", True), ("**В этой статье**", True), ("Содержание", True), ("Из статьи вы узнаете:", True),
                          ("В статье: критерии, таблица, выводы.", True), ("Выбор важен. В этой статье разберем: сроки.", True),
                          ("Таблица этапов в статье: дальше ссылка.", False), ("Сроки в статье:", False),
                          ("В статье есть таблица этапов.", False), ("Содержание договора проверьте до оплаты.", False)]:
            self.variant(VARIANT_TG.replace("Читать:", line + "\n\n- Этапы\n- Сроки\n\nЧитать:"))
            self.assertEqual("variant-toc" in codes(self.r.run()), bad, line)

    def test_wrong_article_blocks(self):
        self.variant(article="99-nope", name="01-seo-price.tg")
        self.assertIn("variant-article", codes(self.r.run()))

    def test_url_label_exactly_one_and_no_other_addresses(self):
        for body in [VARIANT_TG.replace("{{article_url}}", ""), VARIANT_TG + "{{article_url}}",
                     VARIANT_TG + "https://acme.example/x", VARIANT_TG + "t.me/acme", VARIANT_TG + "acme.example/x", VARIANT_TG + "www.acme.example"]:
            self.variant(body)
            self.assertIn("variant-url", codes(self.r.run()), body[-30:])

    def test_link_must_not_grow_into_another_address(self):
        for tail in ["/other", "?x=1", ".evil", " и еще", "—", "а"]:
            self.variant(VARIANT_TG.replace("{{article_url}}", "{{article_url}}" + tail))
            self.assertEqual("variant-url" in codes(self.r.run()), tail != " и еще", tail)
        self.variant(VARIANT_TG.replace("Читать: ", "Читать:"))
        self.assertIn("variant-url", codes(self.r.run()))

    def test_link_with_punctuation_or_bold_passes(self):
        for wrap in ["%s.", "(%s).", "«%s»", '"%s"', "%s…", "**%s**"]:
            self.variant(VARIANT_TG.replace("{{article_url}}", wrap % "{{article_url}}"))
            self.assertNotIn("variant-url", codes(self.r.run()), wrap)

    def test_link_rules_are_the_publisher_rules(self):
        # правила записаны дважды: проверка статей не импортирует приложение
        app = Path(__file__).resolve().parents[1] / "app/echo_api"
        rule = {n.targets[0].id: ast.literal_eval(n.value) for f in ("publishing/marker.py", "telegram_publisher.py")
                for n in ast.parse((app / f).read_text("utf-8")).body
                if isinstance(n, ast.Assign) and getattr(n.targets[0], "id", "") in ("LINK_START", "LINK_END", "HIDDEN_LINK")}
        self.assertEqual(ca.VARIANT_LINK.pattern, rule["LINK_START"] + r"\{\{article_url\}\}" + rule["LINK_END"])
        self.assertEqual(ca.HIDDEN_LINK.pattern, rule["HIDDEN_LINK"] % r"\{\{article_url\}\}")

    def test_link_inside_words_is_for_telegram_only(self):
        hidden = VARIANT_TG.replace("Читать: {{article_url}}", "[Читать статью]({{article_url}})")
        self.variant(hidden)
        self.assertEqual(codes(self.r.run()), [])
        for bad in [hidden.replace("[Читать статью]", "[ ]"), hidden.replace("[Читать", "**[Читать").replace("}})", "}})**"),
                    hidden.replace("[Читать статью]", "[Читать **всю** статью]"), hidden.replace("}})", "}}&x=1)"),
                    hidden.replace("Читать статью", "Читать\nстатью"), hidden + "[Еще]({{article_url}})\n"]:
            self.variant(bad)
            self.assertIn("variant-url", codes(self.r.run()), bad[-60:])
        self.r.art(meta=card(channels="site, vk"))
        self.variant(VARIANT_TG).unlink()
        self.variant(hidden, channel="vk")
        self.assertIn("variant-url", codes(self.r.run()))

    def test_hidden_address_is_not_counted_in_the_length(self):
        words = "**Как посчитать SEO продвижение сайта**\n\n" + "Слово " * 150
        self.variant(words + "\n\n[Читать статью]({{article_url}})\n")
        self.assertNotIn("variant-length", codes(self.r.run()))
        self.variant(words + "\n\nЧитать статью: {{article_url}}\n")
        self.assertIn("variant-length", codes(self.r.run()))

    def test_telegram_list_dots_are_counted_as_sent(self):
        head = "**Как посчитать SEO продвижение сайта**\n\n"
        rows = "- Слово\n" * 100
        room = ca.CHANNEL_LIMITS["tg"] - len(head) + 4 - 8 * 100 - len("\nЧитать статью")
        for extra, bad in [(0, False), (1, True)]:
            self.variant(head + "а" * (room - 1 + extra) + "\n" + rows + "\n[Читать статью]({{article_url}})\n")
            self.assertEqual("variant-length" in codes(self.r.run()), bad, extra)

    def test_list_marks_count_in_vk_length(self):
        """Публикатор ВКонтакте отправляет «- » как есть: пост со списком у предела он бы отверг."""
        base = VARIANT_TG.replace("**", "").replace("Читать: {{article_url}}", "%s\n\nЧитать: {{article_url}}")
        found = {}
        for mark in ("- ", ""):
            for n in range(20, 60):
                self.variant(base % "\n".join([mark + "Пункт списка для меры."] * n), channel="vk", name="01-seo-price.vk")
                if "variant-length" in codes(self.r.run()):
                    found[mark] = n
                    break
        self.assertLess(found["- "], found[""])

    def test_length_limits(self):
        self.variant("**Короткий анонс**\n\nЧитать: {{article_url}}\n")
        self.assertIn("variant-length", codes(self.r.run()))
        for words, bad in [(200, True), (320, False), (480, True)]:  # короткий до 1000 или развернутый 1800-2900
            self.variant(VARIANT_TG.replace("Читать: {{article_url}}", "[Таблица]({{article_url}})") + ("Слово " * words))
            self.assertEqual("variant-length" in codes(self.r.run()), bad, words)

    def test_long_post_is_only_for_telegram(self):
        self.r.art(meta=card(channels="site, vk"))
        self.variant(VARIANT_TG + ("Слово " * 320), channel="vk")
        self.assertIn("variant-length", codes(self.r.run()))

    def test_long_post_title_for_dzen(self):
        for title, bad in [("Пять проверок до договора", False), ("Пять проверок. Без программиста", True), (TITLE + ".", True),
                           (f"«{TITLE}»", True), ("«Сколько ждать?» Три ответа", True), ("Как разорвать договор по ст. 450 кодекса", False),
                           ("Кухня до 10 кв. м: пять проверок", False), ("1. Проверьте договор", False), ("Ремонт в г. Москва: с чего начать", False)]:
            self.variant(f"**{title}**\n\n" + "Слово " * 320 + "\n\n[Шаблон таблицы]({{article_url}})\n")
            self.assertEqual("long-title" in codes(self.r.run()), bad, title)
        self.variant("**Пять проверок. Без программиста**\n\n" + "Слово " * 50 + "\n\n[Шаблон]({{article_url}})\n")
        self.assertNotIn("long-title", codes(self.r.run()))

    def test_long_post_hides_the_link_and_is_asked_by_the_server(self):
        self.variant("**Пять проверок**\n\n" + "Слово " * 320 + "\n\nЧитать: {{article_url}}\n")
        self.assertIn("variant-url", codes(self.r.run()))
        self.variant("**Пять проверок**\n\n" + "Слово " * 320 + "\n\n[Таблица]({{article_url}})\n")
        f = self.r.run()
        self.assertEqual((codes(f), "variant-long" in codes(f, "review")), ([], True))
        self.r.write("site-pages.tsv", ca.LONG_MARK + "\n# url\ttitle\th1\n")
        self.assertNotIn("variant-long", codes(self.r.run(), "review"))

    def test_post_the_publisher_would_refuse_is_blocked(self):
        for size in (20, 320):
            for bad in ["**Шаг один\nдва**", "** **", "Шаг **один", "а\tб", "а\u202eб"]:
                self.variant("**Пять проверок**\n\n" + "Слово " * 30 + "Слово " * size + bad + "\n\n[Таблица]({{article_url}})\n")
                self.assertIn("variant-markup", codes(self.r.run()), (size, bad))

    def test_long_post_is_not_a_copy_of_the_article(self):
        own = " ".join(f"свое{n:03d}" for n in range(240))
        copied = " ".join(f"общее{n:03d}" for n in range(240))
        self.r.art(meta=card(channels="site, tg"), body=GOOD_BODY + "\n\n" + copied + "\n")
        for text, bad in [(own, False), (" ".join(own.split()[:200] + copied.split()[:40]), False),
                          (" ".join(own.split()[:120] + copied.split()[:120]), True)]:
            self.variant("**Пять проверок до договора**\n\n" + text + "\n\n[Шаблон таблицы]({{article_url}})\n")
            self.assertEqual("long-copy" in codes(self.r.run()), bad, text[:20])

    def cover(self, scene, text, channel="tg", body=VARIANT_TG, article="01-seo-price"):
        self.r.write(f"2026-12/channels/{article}.{channel}.md", f"---\narticle: {article}\nchannel: {channel}\nformat: chek\n"
                     f"cover: {scene}\ncover_text: {text}\n---\n" + body)
        return self.r.run()

    def test_cover_words(self):
        hook = VARIANT_TG.strip().splitlines()[0].replace("*", "")
        cases = [("lens", "Кому верить?", None), ("cat", "Кому верить?", "cover-spec"), ("lens", "", "cover-spec"),
                 ("lens", "один два три четыре пять шесть", "cover-spec"), ("lens", "Шок | для директора", "cover-words"),
                 ("lens", "Первое место гарантируем", "cover-words"), ("lens", "Закажите сегодня", "cover-words"),
                 ("lens", "Наша компания проверит", "cover-words"),
                 ("lens", "Правда, которую скрывают", "cover-words"), ("lens", "Шоколад или секретер?", None),
                 ("lens", "Экономия 777 часов", "cover-number"),
                 ("lens", "7 ошибок аудита", "cover-number"), ("lens", "Аудит за 2 недели?", None), ("lens", " ".join(hook.split()[:3]).strip(":,."), "cover-title")]
        for scene, text, code in cases:
            f = self.cover(scene, text)
            self.assertEqual([x for x in codes(f) if x.startswith("cover")], [code] if code else [], text)
            if code is None:
                self.assertIn("cover-promise", codes(f, "review"))

    def test_cover_forbidden_by_the_brief_and_doubtful_words(self):
        self.r.client("acme", BAN_BRIEF)
        self.r.art(meta=card(channels="site, tg"))
        self.assertIn("cover-words", codes(self.cover("lens", "Гарантия навсегда?")))
        self.assertIn("cover-words", codes(self.cover("lens", "Аудит за 500 рублей")))
        self.assertNotIn("cover-words", codes(self.cover("lens", "Кому верить?")))
        self.assertIn("cover-maybe", codes(self.cover("lens", "Бесплатно или дешевле?"), "review"))
        self.assertIn("cover-maybe", codes(self.cover("lens", "Acme или сами?"), "review"))
        self.assertNotIn("cover-maybe", codes(self.cover("lens", "Кому верить?"), "review"))

    def test_cover_only_for_telegram_and_missing_one_is_shown(self):
        self.variant()
        self.assertIn("cover-missing", codes(self.r.run(), "review"))
        self.r.art(meta=card(channels="site, vk"))
        self.assertIn("cover-spec", codes(self.cover("lens", "Кому верить?", channel="vk")))

    def test_repeated_cover_scene_is_shown(self):
        self.r.art(name="02-seo-audit.md", meta=card(channels="site, tg", title="Аудит сайта перед продвижением: что проверить самому", date="2026-12-20"))
        self.cover("lens", "Кому верить?")
        for scene, seen in [("lens", True), ("truck", False)]:
            f = [x for x in self.cover(scene, "Что проверить?", article="02-seo-audit") if x.code == "cover-repeat"]
            self.assertEqual([Path(x.file).name for x in f], ["02-seo-audit.tg.md"] if seen else [], scene)  # первый не повтор

    def test_price_buy_call_hashtags_numbers(self):
        self.variant(VARIANT_TG + "\nЦена 7 500 руб. Закажите сейчас. Купить можно. Выросло на 99%. #a #b #c #d\n")
        c = codes(self.r.run())
        for want in ["variant-price", "variant-buy", "variant-number", "variant-hashtags"]:
            self.assertIn(want, c)

    def test_post_that_looks_like_an_ad_blocks(self):
        for line, bad in [("Наш сервис делает это сам.", True), ("Мы поможем разобраться.", True), ("Оставьте заявку на сайте.", True),
                          ("Скидка до конца недели.", True), ("Посетитель не смог оставить заявку.", False),
                          ("Отправьте тестовую заявку со своего телефона.", False),
                          ("Если у нас нет своего программиста, работа встанет.", False), ("Нашли ошибку: исправьте договор.", False),
                          ("Обратитесь к тому, кто вел договор.", False), ("Мы видим сроки в договоре.", False),
                          ("Вы нашли компанию по отзывам.", False), ("Наш **сервис** сделает это.", True)]:
            self.variant(VARIANT_TG + "\n" + line + "\n")
            self.assertEqual("variant-ad" in codes(self.r.run()), bad, line)

    def test_vk_speaks_about_the_service_and_other_networks_do_not(self):
        """Катя, 29.12.2026: без рекламы только Telegram и Threads, во ВКонтакте и Дзене услуги продаем."""
        for net, blocked in (("vk", False), ("dzen", False), ("tg", True), ("max", True), ("ok", True)):
            post = self.variant(VARIANT_TG + "\nНаш сервис сделает это за вас. Acme готовит план работ.\n", channel=net)
            found = self.r.run()
            ads = {c for c in codes(found) if c in ("variant-ad", "variant-call", "variant-buy")}
            self.assertEqual(ads, {"variant-ad"} if blocked else set(), net)  # ни под каким кодом
            self.assertEqual("variant-brand" in codes(found, "review"), blocked, net)
            self.assertNotIn("variant-offer", codes(found, "review"), net)
            post.unlink()

    def test_vk_tells_about_the_service_but_does_not_call(self):
        for line, code, level in (("Закажите аудит у Acme.", "variant-buy", "error"), ("Оставьте заявку на сайте.", "variant-call", "error"),
                                  ("Скидка до конца недели.", "variant-call", "error"), ("Запишитесь на разбор.", "variant-call-maybe", "review"),
                                  ("Аудит в рассрочку на год.", "variant-call-maybe", "review")):
            self.variant(VARIANT_TG + "\n" + line + "\n", channel="vk")
            self.assertIn(code, codes(self.r.run(), level), line)

    def test_letter_sample_in_vk_may_ask_to_write(self):
        for kind, blocked in (("chek", True), ("primer", False)):
            self.variant(VARIANT_TG + "\nНапишите нам о сроках.\n", channel="vk", kind=kind)
            self.assertEqual("variant-call" in codes(self.r.run()), blocked, kind)

    def test_vk_number_still_comes_from_the_article_not_from_the_brief(self):
        self.variant(VARIANT_TG + "\nНаш сервис: рост показов 46.\n", channel="vk")  # 46 есть только в брифе
        self.assertIn("variant-number", codes(self.r.run()))

    def test_vk_soft_calls_and_comparisons_go_to_the_reader(self):
        for line, code in (("Начните с аудита в Acme.", "call-maybe"), ("Приходите к нам в салон.", "call-maybe"),
                           ("Напишите нашему менеджеру.", "call-maybe"), ("Напишите в Acme.", "call-maybe"),
                           ("Сделаем замер в подарок.", "call-maybe"), ("Познакомьтесь с нашим сервисом.", "call-maybe"),
                           ("Отправьте план Acme.", "call-maybe"), ("Напиши нам.", "call-maybe"), ("Приходи к нам.", "call-maybe"),
                           ("Записаться на аудит можно у нас.", "call-maybe"), ("Мы единственные, кто это делает.", "boast"),
                           ("Мы лучше остальных.", "boast"), ("Мы дешевле.", "boast"), ("Мы № 1 в городе.", "boast"),
                           ("Мы лучше всех.", "boast"), ("Проверьте договор. Acme готовит план.", None), ("Ошибки на сайте Acme находит на аудите.", None),
                           ("Напиши намного короче: единственный H1 на странице читают лучше других. Acme готовит план.", None)):
            self.variant(VARIANT_TG + "\n" + line + "\n", channel="vk")
            found = {c[8:] for c in codes(self.r.run(), "review")} & {"call-maybe", "boast"}
            self.assertEqual(found, {code} if code else set(), line)

    def test_vk_still_has_no_price_and_no_empty_praise(self):
        self.variant(VARIANT_TG + "\nНаш сервис лучший, аудит 7 500 руб.\n", channel="vk")
        found = self.r.run()
        self.assertIn("variant-price", codes(found))
        self.assertIn("variant-boast", codes(found, "review"))

    def test_vk_post_without_an_offer_is_noted(self):
        for net, line, noted in (("tg", "", False), ("vk", "", True), ("vk", "Попробуйте сверить два отчета.", True), ("vk", "Acme готовит план.", False)):
            self.variant(VARIANT_TG + "\n" + line + "\n", channel=net)
            self.assertEqual("variant-offer" in codes(self.r.run(), "review"), noted, net)

    def test_words_that_may_be_an_ad_go_to_the_reader(self):
        for line in ("Обращайтесь к юристу, если срок прошел.", "Дешевле исправить договор до подписи.", "Первый аудит бесплатный.",
                     "Попробуйте сверить два отчета.", "Самый лучший срок назвать нельзя."):
            self.variant(VARIANT_TG + "\n" + line + "\n")
            found = self.r.run()
            self.assertEqual(codes(found), [], line)
            self.assertIn("variant-ad-maybe", codes(found, "review"), line)

    def test_reader_gets_every_doubtful_word(self):
        self.variant(VARIANT_TG + "\nОставьте номер. У нас это бесплатно.\n")
        note = next(f for f in self.r.run() if f.code == "variant-ad-maybe")
        for word in ("оставьте номер", "у нас", "бесплатно"):
            self.assertIn(word, note.message)

    def test_company_name_goes_to_the_reader(self):
        """Не блок: имя бывает словом темы, а после смены домена блок остановил бы доставку из-за старого поста."""
        for line, named in (("Acme проверит договор.", True), ("Договор проверит юрист.", False)):
            self.variant(VARIANT_TG + "\n" + line + "\n")
            found = self.r.run()
            self.assertEqual(codes(found), [], line)
            self.assertEqual("variant-brand" in codes(found, "review"), named, line)

    def test_letter_sample_may_speak_for_the_reader(self):
        """Формат primer это образец письма: «наша компания» в нем говорит читатель, решает проверяющий."""
        for kind, level in (("primer", "review"), ("chek", "error")):
            self.variant(VARIANT_TG + "\n«Наша компания выбирает подрядчика. Отправьте нам план работ».\n", kind=kind)
            found = codes(self.r.run(), level)
            self.assertTrue({"variant-ad", "variant-ad-maybe"} & set(found), kind)
        self.variant(VARIANT_TG + "\n«Наша компания выбирает подрядчика».\n", kind="primer")
        self.assertEqual(codes(self.r.run()), [])
        self.variant(VARIANT_TG + "\n«Скидка входит в договор».\n", kind="primer")
        self.assertIn("variant-ad-maybe", codes(self.r.run(), "review"))

    def test_markup_the_network_would_reject_blocks(self):
        self.variant(VARIANT_TG + "\nПишите @name в сети.\n")
        self.assertNotIn("variant-markup", codes(self.r.run()))
        self.variant()  # пост для Telegram верный: его разметку проверяет сам публикатор, здесь ВКонтакте
        for line in ("Текст **на двух\nстроках** рядом.", "Тут ** одна пара.", "Пусто **** внутри.", "Пробел ** ** внутри.",
                     "Знак \u202e поворота.", "Знак\tтабуляции.", "Пишите @name в сети."):
            self.variant(VARIANT_TG + "\n" + line + "\n", channel="vk")
            self.assertEqual(codes(self.r.run()).count("variant-markup"), 1, line)

    def test_noun_zakaz_is_review_only(self):
        self.variant(VARIANT_TG + "\nПорядок заказа описан в статье.\n")
        f = self.r.run()
        self.assertEqual(codes(f), [], f)
        self.assertIn("variant-order-noun", codes(f, "review"))

    def test_channel_mismatch_and_hook_length(self):
        self.variant(body="**" + "Очень длинная зацепка " * 6 + "**\n\n" + VARIANT_TG, channel="vk", name="01-seo-price.tg")
        c = codes(self.r.run())
        self.assertIn("variant-meta", c)
        self.assertIn("variant-hook", c)

    def test_pii_and_yo_in_variant(self):
        self.variant(VARIANT_TG + "\nЗвоните +7 999 123-45-67. Ещё раз.\n")
        c = codes(self.r.run())
        self.assertIn("pii", c)
        self.assertIn("yo", c)


class YmylSpecialist(Base):
    """Проверка 7 (CONTENT-QUALITY, раздел 4): ymyl не «нет» требует роли специалиста в brief-public.md клиента."""

    WITH_ROLE = BRIEF + "\n## Опыт компании\n\n- Специалист: практикующий врач-терапевт, проверяет медицинские тексты.\n"

    def test_ymyl_without_specialist_blocks_with_clear_text(self):
        for value in ("медицина", "право", "финансы", "безопасность"):
            self.r.art(meta=card(ymyl=value))
            f = self.r.run()
            self.assertEqual(codes(f), ["ymyl-specialist"], value)
            msg = next(x.message for x in f if x.code == "ymyl-specialist")
            self.assertIn("content/acme/brief-public.md", msg)
            self.assertIn("Специалист:", msg)

    def test_ymyl_with_specialist_passes(self):
        self.r.client("acme", self.WITH_ROLE)
        for line in ("Специалист: юрист", "эксперт клиента: бухгалтер с опытом 10 лет", "* Эксперт: врач"):
            self.r.client("acme", BRIEF + "\n## Факты и ограничения\n\n" + line + "\n")
            self.r.art(meta=card(ymyl="право"))
            self.assertEqual(codes(self.r.run()), [], line)

    def test_ymyl_net_does_not_need_specialist(self):
        self.r.art(meta=card(ymyl="нет"))
        self.assertEqual(codes(self.r.run()), [])

    def test_empty_or_placeholder_role_does_not_count(self):
        for line in ("Специалист:", "Специалист: нет", "Специалист: -", "Специалист: ???"):
            self.r.client("acme", BRIEF + "\n" + line + "\n")
            self.r.art(meta=card(ymyl="финансы"))
            self.assertEqual(codes(self.r.run()), ["ymyl-specialist"], line)

    def test_refusal_or_placeholder_role_does_not_count(self):
        for line in ("Специалист: Нет.", "Специалист: отсутствует", "Специалист: пока нет", "Специалист: не требуется",
                     "Специалист: см. выше", "Специалист: none", "Специалист: <роль>", "Специалист: [роль]",
                     "Специалист: <роль без имени, например практикующий врач>", "Специалист: ок"):
            self.r.client("acme", BRIEF + "\n" + line + "\n")
            self.r.art(meta=card(ymyl="медицина"))
            self.assertEqual(codes(self.r.run()), ["ymyl-specialist"], line)

    REFUSALS = ("нету", "никто", "никого", "без специалиста", "отсутствие", "unknown", "позже", "потом", "role",
                "Role", "роль", "уточним позже", "будет позже", "роль без имени", "(роль)", "«роль»",
                "еще нет", "ещё нет", "специалиста нет", "врача нет", "в штате нет", "временно отсутствует", "роли нет",
                "ищем", "требуется", "ожидается", "назначим позже", "появится позже", "позднее", "уточняем", "TBA", "tbd",
                "pending", "not yet", "nobody", "no one", "later", "missing", "vacant", "N/A", "n/a", "вакансия",
                "например практикующий врач", "например, практикующий врач")
    ROLES = ("невролог", "нейрохирург", "Nurse", "практикующий врач", "врач-терапевт (кандидат наук)",
             "Потомственный ветеринар", "Позвоночный хирург", "Роль: врач", "Роль — врач-терапевт", "N.D. naturopath",
             "Role: nurse", "Безопасность труда: инженер", "Нотариус")

    def test_more_stopwords_and_prompt_fragments_do_not_count(self):
        for value in self.REFUSALS:
            self.assertFalse(ca.is_role(value), value)
            self.r.client("acme", BRIEF + "\nСпециалист: " + value + "\n")
            self.r.art(meta=card(ymyl="медицина"))
            self.assertEqual(codes(self.r.run()), ["ymyl-specialist"], value)

    def test_real_roles_pass(self):
        for role in self.ROLES:
            self.assertTrue(ca.is_role(role), role)
            self.r.client("acme", BRIEF + "\nСпециалист: " + role + "\n")
            self.r.art(meta=card(ymyl="медицина"))
            self.assertEqual(codes(self.r.run()), [], role)

    def test_refresh_needed_text_for_released_article_without_specialist(self):
        self.r.client("acme", self.WITH_ROLE)
        self.r.art(meta=card(ymyl="медицина", status="published", date="2026-12-01"))
        self.r.client("acme", BRIEF)  # строку специалиста убрали из брифа
        brief = self.r.content / "acme" / "brief-public.md"
        f = self.r.run(changed={str(brief)}, today=TODAY)
        self.assertEqual(codes(f), [], ca.report(f))
        msg = next(x.message for x in f if x.code == "refresh-needed")
        self.assertIn("вернуть строку «Специалист: <роль>» в бриф клиента или снять статью", msg)
        self.assertNotIn("создать задачу обновления", msg)
        self.assertNotIn("заблокирована", msg)

    def test_list_and_bold_forms_count(self):
        for line in ("• Специалист: врач", "1. Специалист: врач", "2) Эксперт: юрист", "**Специалист:** врач",
                     "- **Эксперт**: юрист", "__Специалист:__ врач", "+ Специалист: врач"):
            self.r.client("acme", BRIEF + "\n" + line + "\n")
            self.r.art(meta=card(ymyl="медицина"))
            self.assertEqual(codes(self.r.run()), [], line)

    def test_unsupported_forms_do_not_count(self):
        for line in ("> Специалист: врач", "## Специалист: врач", "Специалисты: врач", "Специалист： врач"):
            self.r.client("acme", BRIEF + "\n" + line + "\n")
            self.r.art(meta=card(ymyl="медицина"))
            self.assertEqual(codes(self.r.run()), ["ymyl-specialist"], line)

    def test_role_on_later_line_counts(self):
        self.r.client("acme", BRIEF + "\nСпециалист: нет\nЭксперт: невролог\n")
        self.r.art(meta=card(ymyl="медицина"))
        self.assertEqual(codes(self.r.run()), [])

    def test_word_in_text_without_label_does_not_count(self):
        self.r.client("acme", BRIEF + "\nНаш специалист: проверяет тексты.\nКонсультации специалиста по запросу.\n")
        self.r.art(meta=card(ymyl="медицина"))
        self.assertEqual(codes(self.r.run()), ["ymyl-specialist"])

    def test_price_file_is_not_the_brief(self):
        self.r.write("prices.md", "Специалист: врач\n")
        self.r.art(meta=card(ymyl="медицина"))
        self.assertEqual(codes(self.r.run()), ["ymyl-specialist"])

    def test_bad_ymyl_value_gives_only_format_error(self):
        self.r.art(meta=card(ymyl="спорт"))
        self.assertEqual(codes(self.r.run()), ["card-format"])


class Config(Base):
    def test_custom_thresholds_from_toml(self):
        cfg = ca.load_config(Path(__file__).resolve().parent.parent / "content" / "quality.toml")
        self.assertEqual(cfg["shingles"]["attention"], 0.1)
        self.assertEqual(cfg["shingles"]["block"], 0.25)
        self.assertEqual(cfg["shingles"], ca.DEFAULTS["shingles"])
        self.assertEqual(cfg["sources"]["max_age_days"], 180)

    def test_real_repo_content_passes_or_is_empty(self):
        f = ca.run(today=TODAY)
        self.assertEqual(codes(f), [], ca.report(f))

    def test_cli_exit_code(self):
        args = ["--content", str(self.r.content), "--today", "2026-12-10"]
        with contextlib.redirect_stdout(io.StringIO()):
            self.r.art(meta=card(asset=None))
            self.assertEqual(ca.main(args), 1)
            self.r.art()
            self.assertEqual(ca.main(args), 0)


MED_BODY = "Состав проверки.\n\n| Этап | Срок |\n|---|---|\n| Осмотр | 2 дня |\n\n" + words(7, 140) + "\n"


class ExternalRepo(Base):
    """Закрытый репозиторий содержимого клиентов (решение 83): скрипт и пороги из ech, content/ и git из другого корня."""

    def git(self, *args):
        ca.subprocess.run(["git", "-C", str(self.repo), *args], check=True, capture_output=True,
                          env={"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t",
                               "GIT_COMMITTER_EMAIL": "t@t", "PATH": ca.os.environ.get("PATH", ""), "HOME": self.r.tmp.name})

    def setUp(self):
        super().setUp()
        self.repo = self.r.content.parent
        self.git("init", "-q", "-b", "main")
        self.r.art()  # исправная статья в main
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "base")
        self.git("checkout", "-q", "-b", "pr")
        self.cfg = Path(__file__).resolve().parent.parent / "content" / "quality.toml"

    def cli(self, *extra):
        with contextlib.redirect_stdout(io.StringIO()) as out, contextlib.redirect_stderr(io.StringIO()):
            rc = ca.main(["--repo", str(self.repo), "--config", str(self.cfg), "--today", "2026-12-10", *extra])
        return rc, out.getvalue()

    def test_diff_is_taken_in_content_repo(self):
        # битая статья уже в main: проверка PR по --base смотрит только измененное в ЭТОМ репозитории
        bad = self.r.art("02-bad.md", card(asset=None, primary_query="аудит сайта", title="Аудит сайта для малого бизнеса: чек-лист и сроки проверки 2026"))
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "bad")
        rc, out = self.cli("--base", "main")
        self.assertEqual(rc, 1, out)
        self.assertIn("content/acme/2026-12/02-bad.md", out)  # путь от корня закрытого репозитория, а не абсолютный
        self.assertNotIn(str(bad), out)
        self.git("checkout", "-q", "main")
        self.git("checkout", "-q", "-b", "pr2")
        self.r.write("2026-12/03-other.md", "---\ntitle: x\n---\nтекст\n")
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "other")
        rc, out = self.cli("--base", "main")
        self.assertIn("Проверено файлов: 1", out)
        self.assertIn("content/acme/2026-12/03-other.md", out)
        self.assertNotIn("02-bad.md", out)
        # последняя строка только счетчики: ее читает доставка (Issue #618)
        self.assertRegex(out.rstrip().splitlines()[-1], r"^Итог: блокирующих \d+, проверяющему \d+$")

    def test_past_date_of_added_article_blocks_in_pr_but_not_in_delivery(self):
        # дата раньше сегодняшней у файла, добавленного PR, блокирует PR; при доставке и проверке после слияния нет
        self.r.art("02-old.md", card(date="2020-01-01", primary_query="аудит сайта",
                                     title="Аудит сайта для малого бизнеса: чек-лист и сроки проверки"), GOOD_BODY.replace(words(1, 120), words(9, 120)))
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "old date")
        env = ca.os.environ
        for event, want in ((None, 1), ("pull_request", 1), ("push", 0), ("schedule", 0), ("workflow_dispatch", 1)):
            with self.subTest(event):
                saved = env.pop("GITHUB_EVENT_NAME", None)
                if event:
                    env["GITHUB_EVENT_NAME"] = event
                try:
                    rc, out = self.cli("--base", "main")
                finally:
                    env.pop("GITHUB_EVENT_NAME", None)
                    if saved is not None:
                        env["GITHUB_EVENT_NAME"] = saved
                self.assertEqual(rc, want, out)
                self.assertEqual("date-past" in out, bool(want), out)
        # доставка сама просит не блокировать (content-deliver.yml передает флаг), какое бы событие ни было
        with self.subTest("--no-date-past"):
            env["GITHUB_EVENT_NAME"] = "workflow_dispatch"
            try:
                rc, out = self.cli("--base", "main", "--no-date-past")
            finally:
                env.pop("GITHUB_EVENT_NAME", None)
            self.assertEqual(rc, 0, out)

    def test_delivery_workflow_passes_no_date_past(self):
        wf = (Path(__file__).resolve().parent.parent / ".github" / "workflows" / "content-deliver.yml").read_text(encoding="utf-8")
        self.assertIn("--config content/quality.toml --no-date-past", wf)

    def test_changed_old_article_is_not_added(self):
        a = self.r.art("02-old.md", card(date="2020-01-01", primary_query="аудит сайта",
                                         title="Аудит сайта для малого бизнеса: чек-лист и сроки проверки"), GOOD_BODY.replace(words(1, 120), words(9, 120)))
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "old")
        self.git("checkout", "-q", "main")
        self.git("merge", "-q", "--ff-only", "pr")
        self.git("checkout", "-q", "-b", "pr3")
        a.write_text(a.read_text(encoding="utf-8") + "\nправка\n", encoding="utf-8")
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "edit")
        rc, out = self.cli("--base", "main")
        self.assertNotIn("date-past", out)

    def test_whole_tree_without_base(self):
        self.assertEqual(self.cli()[0], 0)
        self.r.art("02-bad.md", card(asset=None))
        self.assertEqual(self.cli()[0], 1)

    def test_ymyl_specialist_in_repo_mode(self):
        self.r.art("02-med.md", card(ymyl="медицина", primary_query="аудит сайта",
                                     title="Аудит сайта для малого бизнеса: чек-лист и сроки 2026"),
                   body=MED_BODY)
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "med")
        rc, out = self.cli("--base", "main")
        self.assertEqual(rc, 1, out)
        self.assertIn("ymyl-specialist", out)
        self.assertIn("content/acme/2026-12/02-med.md", out)
        self.assertIn("content/acme/brief-public.md", out)
        self.r.client("acme", BRIEF + "\n## Опыт компании\n\nСпециалист: практикующий врач\n")
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "role")
        rc, out = self.cli("--base", "main")
        self.assertEqual(rc, 0, out)

    def test_removing_specialist_rechecks_articles_with_base(self):
        # правило 7 зависит от брифа (решение 122): удаление специалиста из брифа блокирует будущую статью и при --base
        self.r.client("acme", BRIEF + "\nСпециалист: практикующий врач\n")
        self.r.art("02-med.md", card(ymyl="медицина", primary_query="аудит сайта",
                                     title="Аудит сайта для малого бизнеса: чек-лист и сроки 2026"),
                   body=MED_BODY)
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "med")
        self.git("checkout", "-q", "main")
        self.git("merge", "-q", "--ff-only", "pr")
        self.git("checkout", "-q", "-b", "pr3")
        self.r.client("acme", BRIEF)
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "no role")
        rc, out = self.cli("--base", "main")
        self.assertEqual(rc, 1, out)
        self.assertIn("[ymyl-specialist]", out)
        self.assertEqual(self.cli()[0], 1)

    def test_missing_config_is_an_error_not_defaults(self):
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            rc = ca.main(["--repo", str(self.repo), "--config", str(self.repo / "nope.toml")])
        self.assertEqual(rc, 2)

    def test_config_from_other_repo_is_used(self):
        strict = self.repo / "strict.toml"
        strict.write_text("[title]\nmin = 58\nmax = 60\n", encoding="utf-8")
        with contextlib.redirect_stdout(io.StringIO()) as out:
            rc = ca.main(["--repo", str(self.repo), "--config", str(strict), "--today", "2026-12-10"])
        self.assertEqual(rc, 1, out.getvalue())
        self.assertIn("title", out.getvalue())

    def test_input_change_in_content_repo_rechecks_untouched_article(self):
        # смена прайса в закрытом репозитории перепроверяет неизмененную статью (решение 122): пути от корня --repo
        self.git("checkout", "-q", "main")
        prices = self.r.write("prices-2026.md", "Прайс acme: аудит 9 000 руб.\n")
        self.r.art("02-price.md", card(), GOOD_BODY + "\nАудит стоит 9 000 руб.\n")
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "price base")
        self.git("checkout", "-q", "-b", "pr3")
        prices.write_text("Прайс acme: аудит 10 000 руб.\n", encoding="utf-8")
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "new price")
        rc, out = self.cli("--base", "main")
        self.assertEqual(rc, 1, out)
        self.assertIn("[price]", out)
        self.assertIn("content/acme/2026-12/02-price.md", out)
        self.assertIn("inputs-changed", out)
        self.assertNotIn(str(self.repo), out)

    def test_ech_sha_change_rechecks_all_clients(self):
        # смена правил в закрытом репозитории это PR, меняющий только ech.sha (CONTENT-REPO): перепроверка всех клиентов
        self.git("checkout", "-q", "main")
        (self.repo / "ech.sha").write_text("a" * 40 + "\n", encoding="utf-8")
        self.r.art("02-kzn.md", card(primary_query="SEO продвижение сайта Казань", title="SEO продвижение сайта Казань: состав работ и сроки 2026"),
                   "| a | b |\n|---|---|\n| 1 | 2 |\n\n" + words(11, 130))
        self.r.art("03-smr.md", card(primary_query="SEO продвижение сайта Самара", title="SEO продвижение сайта Самара: состав работ и сроки 2026"),
                   "| a | b |\n|---|---|\n| 1 | 2 |\n\n" + words(12, 130))
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "two cities")
        self.git("checkout", "-q", "-b", "pr4")
        self.assertEqual(self.cli("--base", "main")[0], 0)
        self.cfg = Path(self.r.tmp.name) / "new-quality.toml"
        self.cfg.write_text(Path(__file__).resolve().parent.parent.joinpath("content", "quality.toml").read_text(encoding="utf-8")
                            .replace("geo_extra = []", 'geo_extra = ["казань", "самара"]'), encoding="utf-8")
        (self.repo / "ech.sha").write_text("b" * 40 + "\n", encoding="utf-8")
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "new rules")
        rc, out = self.cli("--base", "main")
        self.assertEqual(rc, 1, out)
        self.assertIn("[query-conflict]", out)
        self.assertIn("ech.sha", out)


class InputChange(Base):
    """Смена входных данных клиента перепроверяет неизмененные статьи (Issue #376, аудит A-QA-01, решение 122)."""

    PRICES = "Прайс acme: аудит 9 000 руб, пакет 12 000 руб.\n"
    PRICE_BODY = GOOD_BODY + "\nАудит стоит 9 000 руб.\n"

    def setUp(self):
        super().setUp()
        self.prices = self.r.write("prices-2026.md", self.PRICES)
        self.art = self.r.art(meta=card(), body=self.PRICE_BODY)

    def run_changed(self, *paths, today=TODAY):
        # файл цен в тестах это только пример входных данных; сам запрет файла цен проверяет PricesFile (Issue #632)
        return [f for f in self.r.run(changed={str(p) for p in paths}, today=today) if f.code != "prices-file"]

    def test_scenario_from_audit_price_only_change_finds_error_in_untouched_article(self):
        self.assertEqual(codes(self.r.run()), [])  # до правки прайса статья чистая
        self.prices.write_text("Прайс acme: аудит 10 000 руб, пакет 12 000 руб.\n", encoding="utf-8")
        old_mode = ca.run(self.r.content, changed=set(), today=TODAY)  # так было: ни одного файла статьи в изменениях
        self.assertEqual(codes(old_mode), [])
        f = self.run_changed(self.prices)
        self.assertEqual(codes(f), ["price"], ca.report(f))
        self.assertEqual([x.file for x in f if x.code == "price"], [str(self.art)])
        self.assertIn("inputs-changed", codes(f, "review"))

    def test_no_input_change_checks_nothing_extra(self):
        self.prices.write_text("Прайс acme: аудит 10 000 руб.\n", encoding="utf-8")  # правка не попала в изменения PR
        self.assertEqual(codes(self.run_changed()), [])

    def test_deleted_price_file_triggers_recheck(self):
        gone = self.prices
        gone.unlink()
        f = self.run_changed(gone)
        self.assertIn("price", codes(f))

    def test_renamed_away_price_file_triggers_recheck(self):
        old = self.prices
        new = self.r.write("old/prices-2026.md", old.read_text(encoding="utf-8"))  # ушел из каталога клиента
        old.unlink()
        self.assertIn("price", codes(self.run_changed(old, new)))

    def test_brief_change_checks_prices_and_channels(self):
        self.r.write("brief-public.md", BRIEF.replace("channels: site, tg", "channels: site"))
        self.art.write_text(article(card(channels="site, tg"), self.PRICE_BODY), encoding="utf-8")
        f = self.run_changed(self.r.content / "acme/brief-public.md")
        self.assertIn("channels", codes(f))

    def test_plan_change_finds_query_conflict_with_untouched_article(self):
        plan = self.r.write("plan.tsv", "seo-cost\tSEO продвижение сайта стоимость\n")
        f = self.run_changed(plan)
        self.assertEqual([x.code for x in f if x.level == "error"], ["query-conflict"], ca.report(f))

    def test_site_pages_change_finds_query_conflict(self):
        pages = self.r.write("site-pages.tsv", "https://acme.example/seo\tSEO продвижение сайта цена\tSEO продвижение\n")
        self.assertIn("query-conflict", codes(self.run_changed(pages)))

    def test_future_article_blocks_released_article_goes_to_refresh_list(self):
        self.prices.write_text("Прайс acme: аудит 10 000 руб.\n", encoding="utf-8")
        released = card(status="published", date="2026-12-01")
        self.art.write_text(article(released, self.PRICE_BODY), encoding="utf-8")
        f = self.run_changed(self.prices)
        self.assertEqual(codes(f), [], ca.report(f))
        refresh = [x for x in f if x.code == "refresh-needed"]
        self.assertEqual(len(refresh), 1)
        self.assertIn("[price]", refresh[0].message)
        self.assertIn("создать задачу обновления", refresh[0].message)
        self.assertNotIn("Специалист", refresh[0].message)
        self.assertEqual(ca.main(["--content", str(self.r.content), "--today", "2026-12-10"]), 1)  # полный запуск все равно блок

    def test_published_with_future_date_is_future_release(self):
        self.prices.write_text("Прайс acme: аудит 10 000 руб.\n", encoding="utf-8")
        self.art.write_text(article(card(status="published", date="2026-12-20"), self.PRICE_BODY), encoding="utf-8")
        self.assertIn("price", codes(self.run_changed(self.prices)))

    def test_bad_date_is_not_released(self):
        self.prices.write_text("Прайс acme: аудит 10 000 руб.\n", encoding="utf-8")
        self.art.write_text(article(card(status="published", date="завтра"), self.PRICE_BODY), encoding="utf-8")
        self.assertIn("price", codes(self.run_changed(self.prices)))

    def test_only_input_dependent_rules_run_on_untouched_articles(self):
        # старый источник и число без источника в неизмененной статье не мешают PR, который меняет только прайс
        body = self.PRICE_BODY + "\n## Источники\n- [Яндекс](https://yandex.ru/support), проверено 01.06.2026\n"
        self.art.write_text(article(card(), body + "\nРост 77%.\n"), encoding="utf-8")
        f = self.run_changed(self.prices)
        self.assertEqual(codes(f), [], ca.report(f))
        self.assertNotIn("number", codes(f, "review"))

    def test_other_client_is_not_rechecked(self):
        self.r.client("beta")
        other = self.r.art(name="01-other.md", meta=card(primary_query="аудит сайта бета"), body=self.PRICE_BODY + "\nПакет 99 000 руб.\n", client="beta")
        self.assertTrue(other.exists())
        f = self.run_changed(self.prices)
        self.assertNotIn(str(other), [x.file for x in f if x.level == "error"])

    def test_quality_config_change_rechecks_all_clients(self):
        self.r.client("beta")
        other = self.r.art(name="01-other.md", meta=card(primary_query="аудит сайта бета"), body=GOOD_BODY + "\nПакет 99 000 руб.\n", client="beta")
        cfg = self.r.content / "quality.toml"
        cfg.write_text("[title]\nmin = 50\n", encoding="utf-8")
        f = self.run_changed(cfg)
        self.assertEqual([x.file for x in f if x.code == "price"], [str(other)])

    def test_variant_length_rechecked_after_brief_domain_change(self):
        self.art.write_text(article(card(channels="site, tg"), self.PRICE_BODY), encoding="utf-8")
        tg = self.r.write("2026-12/channels/01-seo-price.tg.md", "---\narticle: 01-seo-price\nchannel: tg\nformat: chek\n---\n" + VARIANT_TG)
        self.assertEqual(codes(self.r.run()), [])
        brief = self.r.write("brief-public.md", BRIEF.replace("domain: acme.example", "domain: " + "a" * 900 + ".example"))
        self.assertIn("variant-length", codes(self.run_changed(brief)))
        self.assertTrue(tg.exists())

    def test_released_article_variant_goes_to_refresh_list(self):
        self.art.write_text(article(card(channels="site, tg", status="published", date="2026-12-01"), self.PRICE_BODY), encoding="utf-8")
        self.r.write("2026-12/channels/01-seo-price.tg.md", "---\narticle: 01-seo-price\nchannel: tg\nformat: chek\n---\n" + VARIANT_TG)
        brief = self.r.write("brief-public.md", BRIEF.replace("domain: acme.example", "domain: " + "a" * 900 + ".example"))
        f = self.run_changed(brief)
        self.assertEqual(codes(f), [])
        self.assertIn("refresh-needed", codes(f, "review"))


    def test_deleted_article_leaves_dangling_update_target(self):
        old = self.r.art("01-old.md", card(primary_query="аудит сайта старый", title="Аудит сайта старый: что проверить и сколько это стоит в 2026"), body="| a | b |\n|---|---|\n| 1 | 2 |\n\n" + words(55, 130))
        self.r.art("02-new.md", card(primary_query="аудит сайта новый", decision="обновление old",
                                     title="Аудит сайта новый: что проверить и сколько это стоит в 2026"), body="| a | b |\n|---|---|\n| 1 | 2 |\n\n" + words(77, 130))
        self.assertEqual(codes(self.r.run()), [])
        old.unlink()
        f = self.run_changed(old)
        self.assertEqual(codes(f), ["update-target"], ca.report(f))
        self.assertIn("inputs-changed", codes(f, "review"))

    def test_deleted_variant_leaves_missing_variant(self):
        self.art.write_text(article(card(channels="site, tg"), self.PRICE_BODY), encoding="utf-8")
        tg = self.r.write("2026-12/channels/01-seo-price.tg.md", "---\narticle: 01-seo-price\nchannel: tg\nformat: chek\n---\n" + VARIANT_TG)
        self.assertEqual(codes(self.r.run()), [])
        tg.unlink()
        self.assertEqual(codes(self.run_changed(tg)), ["variant-missing"])

    def test_deleted_or_renamed_article_is_listed_for_reviewer(self):
        # Issue #619, аудит A12-01: тему снимают status: draft; удаление не блокирует (CI не знает о согласовании)
        self.art.unlink()
        moved = self.r.art("01-seo-price-novaya.md", meta=card(), body=self.PRICE_BODY)
        f = self.run_changed(self.art, moved)
        self.assertEqual(codes(f), [], ca.report(f))
        self.assertEqual([x.file for x in f if x.code == "article-removed"], [str(self.art)])
        self.assertIn("draft", ca.report(f))

    def test_deleted_variant_or_draft_status_is_not_article_removed(self):
        self.art.write_text(article(card(status="draft"), self.PRICE_BODY), encoding="utf-8")
        tg = self.r.content / "acme/2026-12/channels/01-seo-price.tg.md"
        self.assertNotIn("article-removed", codes(self.run_changed(self.art, tg), "review"))

    def test_deleted_non_article_file_is_not_an_input(self):
        gone = self.r.content / "acme/2026-12/notes.txt"
        self.assertEqual(codes(self.run_changed(gone)), [])
        self.assertNotIn("inputs-changed", codes(self.run_changed(gone), "review"))

    def test_query_stemset_cache_keeps_result_per_config(self):
        a = ca.query_stemset("SEO продвижение сайта цена Москва", {"query": {}})
        b = ca.query_stemset("SEO продвижение сайта цена Москва", {"query": {"commercial_extra": ["продвижение"]}})
        self.assertNotEqual(a, b)
        self.assertEqual(a, ca.query_stemset("SEO продвижение сайта цена Москва", {"query": {}}))


class KeywordSpam(Base):
    """Переспам основным запросом: сигнал редактору, не блок (решение 1574)."""
    QUERY = "SEO продвижение сайта цена"

    def _codes(self, body, **meta):
        self.r.art(meta=card(**meta), body=GOOD_BODY + "\n" + body)
        f = self.r.run()
        self.assertFalse([c for c in codes(f) if c.startswith("keyword")])
        return [c for c in codes(f, "review") if c.startswith("keyword")]

    def test_normal_article_is_silent(self):
        self.assertEqual(self._codes("SEO продвижение сайта: цена зависит от работ.\n\n## Цена продвижения сайта SEO\n\n" + words(5, 200)), [])

    def test_repeats_in_any_form_and_order(self):
        forms = ["SEO продвижение сайта цена", "цены на SEO продвижение сайтов", "цену SEO продвижения сайта"]
        self.assertEqual(self._codes("\n\n".join(f"{forms[i % 3]} {words(i + 10, 6)}." for i in range(8))), ["keyword-density"])

    def test_hyphen_is_a_space(self):
        self.assertEqual(self._codes(" ".join(["SEO-продвижение сайта цена"] * 6)), ["keyword-density"])

    def test_four_repeats_are_below_minimum(self):
        self.assertEqual(self._codes(" ".join([self.QUERY] * 4)), [])
        self.assertEqual(self._codes(" ".join([self.QUERY] * 5)), ["keyword-density"])

    def test_same_count_in_long_text_is_silent(self):
        self.assertEqual(self._codes(" ".join([self.QUERY] * 5) + " " + words(7, 600)), [])

    def test_sources_do_not_count(self):
        line = f"- [{self.QUERY}](https://example.com/a), проверено 09.12.2026\n"
        self.assertEqual(self._codes("## Источники\n\n" + line * 8), [])

    def test_headings(self):
        def heads(with_query, other):
            hs = [f"## {self.QUERY}: {words(i + 50, 2)}" for i in range(with_query)] + [f"## {words(i + 70, 3)}" for i in range(other)]
            return self._codes("\n\n".join(h + "\n\n" + words(i + 90, 60) for i, h in enumerate(hs)))
        self.assertEqual(heads(3, 2), ["keyword-headings"])
        self.assertEqual(heads(3, 3), [])
        self.assertEqual(heads(2, 0), [])

    def test_title(self):
        self.assertEqual(self._codes("", primary_query="SEO сайта", title="SEO сайта: как заказать SEO для сайта и проверить счет"), ["keyword-title"])
        self.assertEqual(self._codes("", primary_query="SEO сайта", title="SEO сайта: как заказать работы и проверить счет 2026"), [])


class PersonLabels(Base):
    def test_article_and_post_with_a_label_do_not_pass(self):
        r = Repo(self)
        r.art(body=GOOD_BODY + "\nМастер ИМЯ1 отвечает на вопросы.")
        r.write("2026-12/channels/01-seo-price.tg.md", "---\narticle: 01-seo-price\nchannel: tg\nformat: chek\n---\n"
                + VARIANT_TG + "\nПишите: ЛИЧНОЕ12")
        found = [f.file for f in ca.run(r.content, None, TODAY) if f.code == "person-label" and f.level == "error"]
        self.assertEqual(len(found), 2, found)
        r = Repo(self)
        r.art(body=GOOD_BODY + "\nИМЯ 1 и ЛИЧНОЕ мнение.")
        self.assertFalse([f for f in ca.run(r.content, None, TODAY) if f.code == "person-label"])


class TemplateAndCliches(Base):
    def _codes(self, body="", **meta):
        r = Repo(self)
        r.art(meta=card(**meta), body=GOOD_BODY + "\n" + body)
        found = ca.run(r.content, None, TODAY)
        self.assertFalse([f for f in found if f.level == "error" and f.code in ("template-text", "cliche")])
        return [f.code for f in found if f.code in ("template-text", "cliche")]

    def test_template_markup_warns_everywhere(self):
        for body in ("Поле {{ name }} в письме.", "```\n{\"@type\": \"Organization\"}\n```", "Заголовок {.c}", "&#123;имя&#125;",
                     "<% if %>", "сумма ${x", "{% if"):
            with self.subTest(body=body):
                self.assertEqual(self._codes(body), ["template-text"])
        found = []
        for body in ("Поле {{ name }}", "Заголовок {.c}"):
            r = Repo(self)
            r.art(body=GOOD_BODY + "\n" + body)
            found += [f.message for f in ca.run(r.content, None, TODAY) if f.code == "template-text"]
        self.assertIn("«{{»", found[0])
        self.assertIn("{...}", found[1])
        self.assertEqual(self._codes(description="Шаблон {{ x"), ["template-text"])

    def test_harmless_braces(self):
        for body in ("Пустые скобки {} и {:}", "одна { скобка", "} и потом {"):
            with self.subTest(body=body):
                self.assertEqual(self._codes(body), [])

    def test_cliches_warn_once_and_plain_text_does_not(self):
        self.assertEqual(self._codes("В современном мире важно понимать, что спрос меняется. Это ключ к успеху."), ["cliche"])
        self.assertEqual(self._codes("Это не просто сайт, а витрина."), ["cliche"])
        self.assertEqual(self._codes("Важно помнить пароль. Стоит отметить дату галочкой. Инструмент показывает сроки. Новый уровень цен. Итог запишите."), [])


class RepoRefusals(Base):
    """Предупреждение до согласования называет все, на чем публикатор в репозиторий остановит текст (Issue #2108)."""

    CODES = ("template-text", "repo-markdown", "body", "body-heavy")
    SAMPLES = {  # код отказа _validate_markdown: (тело, наш код)
        "no_markdown": (" \n ", "body"),
        "too_big": ("[" * 6000, "body-heavy"),
        "bad_text": ("знак \ufeff в тексте", "repo-markdown"),
        "raw_html": ("| а | б |\n|---|---|\n| раз<br>два | три |", "repo-markdown"),
        "template_syntax": ("\\{\\{ имя", "template-text"),
        "attr_list": ("Заголовок {.c}", "template-text"),
        "unsafe_link": ("См. [прайс](price.html)", "repo-markdown"),
    }

    def _refusal(self, body):
        rf = ca.repo_module()
        try:
            rf._validate_markdown(rf._normalized(body))
        except rf.FormatError as e:
            return e.code
        return None

    def _codes(self, body):
        r = Repo(self)
        r.art(body=body)
        return sorted({f.code for f in ca.run(r.content, None, TODAY) if f.code in self.CODES})

    def test_samples_cover_every_refusal_of_the_publisher(self):
        source = inspect.getsource(ca.repo_module()._validate_markdown)
        self.assertEqual(set(re.findall(r'FormatError\("(\w+)"\)', source)), set(self.SAMPLES))
        for code, (body, ours) in self.SAMPLES.items():
            with self.subTest(code=code):
                self.assertEqual(self._refusal(body), code)
                full = body if code == "no_markdown" else GOOD_BODY + "\n\n" + body
                self.assertIn(ours, self._codes(full))

    def test_other_cases_from_the_issue(self):
        for body in ("Текст <!-- заметка --> дальше.", "<div>блок</div>", "![схема](img/plan.png)", "[тут](www.shop.ru/a)",
                     "Ссылка [тут][a].\n\n[a]: page"):
            with self.subTest(body=body):
                self.assertIsNotNone(self._refusal(body))
                self.assertEqual(self._codes(GOOD_BODY + "\n\n" + body), ["repo-markdown"])

    def test_other_control_characters_stop_the_whole_file(self):
        r = Repo(self)
        r.art(body=GOOD_BODY + "\nзнак \x07")
        self.assertIn("front-matter", [f.code for f in ca.run(r.content, None, TODAY)])

    def test_invisible_mark_in_card_fields(self):
        for key in ("title", "description", "segment"):
            with self.subTest(key=key):
                found = []
                doc = ca.Doc(Path("a.md"), "a.md", {key: "Текст\ufeff"}, GOOD_BODY, GOOD_BODY)
                ca.check_template(doc, lambda c, m: found.append((c, m)))
                self.assertEqual([c for c, _ in found], ["repo-markdown"])
                self.assertIn("title, description или segment", found[0][1])
                self.assertNotIn("markdown", found[0][1])  # поля шапки публикатор не примет при любом формате тела

    def test_own_picture_advice_keeps_its_path(self):
        found = []
        body = "![план](01-a.media/plan.png)"
        ca.check_template(ca.Doc(Path("a.md"), "a.md", {}, body, body), lambda c, m: found.append(m))
        self.assertIn("путь картинки из каталога .media не переписывайте", found[0])
        self.assertIsNotNone(self._refusal(body))

    def test_heavy_body_is_not_parsed(self):
        """Тяжелое тело разбирать нельзя (Issue #1706): его и так блокирует body-heavy."""
        rf = ca.repo_module()
        body = "[" * 6000 + " <br> [а](x.html)"
        with mock.patch.object(rf, "_has_raw_html") as raw, mock.patch.object(rf, "_unsafe_link") as link, \
                mock.patch.object(rf.mdrender, "render_markdown") as render:
            ca.check_template(ca.Doc(Path("a.md"), "a.md", {}, body, body), lambda c, m: None)
        self.assertEqual((raw.call_count, link.call_count, render.call_count), (0, 0, 0))

    def test_accepted_markdown_is_silent(self):
        body = ("[а](/price) [б](https://shop.ru) [в](#x) [г](mailto:a@example.com) <https://shop.ru>\n\n"
                "Меньше 5 < 7 и `a<b>`.\n\n```\n<br>\n```\n\n| а |\n|---|\n| 1 |")
        self.assertIsNone(self._refusal(body))
        self.assertEqual(self._codes(GOOD_BODY + "\n\n" + body), [])

    def test_warns_exactly_when_the_publisher_refuses(self):
        rnd = random.Random(2108)
        parts = ["<br>", "<", ">", "[", "]", "(", ")", "a", " ", "\n", "/", ":", "#", "`", "!", "{", "}", "\\", "$", "%",
                 "&#123;", "http", "|", "-", "\x07", "<!--", "-->"]
        for _ in range(2000):
            body = "".join(rnd.choice(parts) for _ in range(rnd.randint(1, 10)))
            code = self._refusal(body)
            if code in ("no_markdown", "too_big"):
                continue
            found = []
            ca.check_template(ca.Doc(Path("a.md"), "a.md", {}, body, body), lambda c, m: found.append(c))
            self.assertEqual(bool(found), code is not None, (body, code, found))


class ChangedFilesGit(unittest.TestCase):
    """changed_files видит удаление и переименование и не портит кириллицу в путях (-z)."""

    def git(self, *a):
        import subprocess
        subprocess.run(["git", "-c", "user.email=t@t", "-c", "user.name=t", *a], cwd=self.root, check=True, capture_output=True)

    def test_deleted_and_renamed_files_are_listed(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.git("init", "-q", "-b", "main")
        for rel in ("content/acme/prices.md", "content/клиент/prices-1.md", "content/acme/plan.tsv"):
            (self.root / rel).parent.mkdir(parents=True, exist_ok=True)
            (self.root / rel).write_text("a 1 руб\n" * 5, encoding="utf-8")
        self.git("add", "-A")
        self.git("commit", "-qm", "base")
        self.git("checkout", "-qb", "pr")
        (self.root / "content/acme/prices.md").unlink()
        (self.root / "content/клиент/prices-1.md").rename(self.root / "content/клиент/old-prices-1.md")
        self.git("add", "-A")
        self.git("commit", "-qm", "pr")
        old = ca.ROOT
        ca.ROOT = self.root
        try:
            got = ca.changed_files("main")
        finally:
            ca.ROOT = old
        self.assertEqual(got, {"content/acme/prices.md", "content/клиент/prices-1.md", "content/клиент/old-prices-1.md"})

    def test_type_change_to_symlink_is_listed(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.git("init", "-q", "-b", "main")
        (self.root / "content/acme").mkdir(parents=True)
        (self.root / "content/acme/prices.md").write_text("аудит 9 000 руб\n", encoding="utf-8")
        (self.root / "content/acme/other.txt").write_text("аудит 10 000 руб\n", encoding="utf-8")
        self.git("add", "-A")
        self.git("commit", "-qm", "base")
        self.git("checkout", "-qb", "pr")
        (self.root / "content/acme/prices.md").unlink()
        (self.root / "content/acme/prices.md").symlink_to("other.txt")
        self.git("add", "-A")
        self.git("commit", "-qm", "pr")
        old = ca.ROOT
        ca.ROOT = self.root
        try:
            got = ca.changed_files("main")
        finally:
            ca.ROOT = old
        self.assertEqual(got, {"content/acme/prices.md"})


class VariantLinkSchemes(Variants):
    def test_unsafe_link_in_variant_blocks(self):
        self.variant(VARIANT_TG + "\n[клик](javascript:alert(1))\n")
        self.assertIn("link-scheme", codes(self.r.run()))


class InputChangeEdges(Base):
    """Края перепроверки (приемка «сломай» PR 537): мутации, которые тесты InputChange не ловили."""

    PRICE_BODY = InputChange.PRICE_BODY
    run_changed = InputChange.run_changed

    def setUp(self):
        super().setUp()
        self.prices = self.r.write("prices-2026.md", InputChange.PRICES)
        self.art = self.r.art(meta=card(), body=self.PRICE_BODY)

    def broken_price(self):
        self.prices.write_text("Прайс acme: аудит 10 000 руб.\n", encoding="utf-8")

    def test_edited_existing_article_is_not_an_input(self):
        other = self.r.art("02-other.md", card(primary_query="аудит сайта"), GOOD_BODY)
        self.broken_price()  # 01 битая, но прайс в изменения не попал: PR правит только 02
        f = self.run_changed(other)
        self.assertNotIn("inputs-changed", codes(f, "review"))
        self.assertNotIn("price", codes(f))

    def test_article_dated_today_is_released(self):
        self.art.write_text(article(card(status="published", date=TODAY.isoformat()), self.PRICE_BODY), encoding="utf-8")
        self.broken_price()
        f = self.run_changed(self.prices)
        self.assertEqual(codes(f), [])
        self.assertIn("refresh-needed", codes(f, "review"))

    def test_brief_sha_of_untouched_article_goes_to_reviewer(self):
        self.r.client("acme", BRIEF + "\nНовая строка брифа.\n")
        f = self.run_changed(self.r.content / "acme" / "brief-public.md")
        self.assertIn("brief-sha", codes(f, "review"))

    def test_touched_article_is_not_reported_twice(self):
        self.broken_price()
        f = self.run_changed(self.prices, self.art)
        self.assertEqual(codes(f), ["price"])

    def test_non_input_names_do_not_trigger(self):
        for rel in ("brief-old/brief.md", "brief.txt"):
            p = self.r.write(rel, "аудит 10 000 руб.\n")
            self.assertNotIn("inputs-changed", codes(self.run_changed(p), "review"), rel)


# ---------- смысловые правила (Issue #632, аудит A9-05, A9-06, A9-12) ----------

BAN_BRIEF = BRIEF + "\n## Запретные слова и обещания\n\nНе писать «самый дешевый», «гарантия навсегда». Не обещать ремонт за один день.\n"


class ContentBase(Base):
    def check(self, extra, meta=None, brief=None, **kw):
        """Коды блокирующих нарушений статьи с абзацем extra после основного текста."""
        if brief is not None:
            self.r.client("acme", brief)
        self.r.art(meta=meta or card(), body=GOOD_BODY + "\n" + extra + "\n")
        return codes(self.r.run(**kw))


class MoneyForms(ContentBase):
    """Каждая форма записи суммы, которой нет в брифе, блокируется (пробы price-* аудита A9-05)."""

    BLOCKED = {
        "р. с точкой": "Ремонт стоит от 4990 р., диагностика 1200 р.",
        "р без точки слитно": "Ремонт стоит 4990р.",
        "жирный": "Настройка стоит **4990** руб.",
        "подчеркнутый": "Выезд __2500__ рублей.",
        "наклонный": "Выезд *2500* ₽.",
        "неразрывный пробел сущностью": "Замена насоса 7400&nbsp;руб.",
        "числовая сущность": "Замена насоса 7400&#160;руб.",
        "двойная сущность": "Замена насоса 7400&amp;nbsp;руб.",
        "символ неразрывного пробела": "Замена насоса 7 400 руб.",
        "узкий неразрывный": "Замена насоса 7 400 руб.",
        "латинская p в слове": "Выезд 900 pуб.",
        "латинские буквы вместо русских": "Выезд 900 pуб.",
        "греческая о": "Выезд 900 ρуб.",
        "теги внутри числа": "Выезд <b>49</b><i>90</i> руб.",
        "мягкий перенос": "Выезд 49­90 руб.",
        "нулевая ширина": "Выезд 49​90 руб.",
        "перевод строки перед валютой": "Выезд 4990\nруб.",
        "буква О вместо нуля": "Выезд 4О00 руб.",
        "арабские цифры": "Выезд ٤٩٩٠ руб.",
        "RUB": "Выезд 4990 RUB.",
        "rub маленькими": "Выезд 4 990 rub.",
        "доллары словом": "Установка стоит 300 долларов.",
        "евро": "Установка стоит 280 евро.",
        "знак доллара перед": "Выезд $20.",
        "знак доллара после": "Выезд 20$.",
        "знак евро": "Выезд € 300.",
        "фунты": "Выезд £45.",
        "словами": "Запуск стоит пять тысяч рублей.",
        "словами составное": "Выезд двадцать три рубля.",
        "словами с дефисом": "Выезд сто-двадцать рублей.",
        "полторы тысячи": "Запуск полторы тысячи рублей.",
        "цена без валюты": "Цена замены: 18500.",
        "стоимость без валюты": "Стоимость выезда 900.",
        "стоит без валюты": "Диагностика стоит от 1900.",
        "тариф без валюты": "Тариф в месяц 2900.",
        "тыс": "Выезд 5 тыс. руб.",
        "к": "Выезд 5к руб.",
        "диапазон": "Выезд 3000-4000 руб.",
        "в комментарии": "Выезд <!-- 4990 руб --> по записи.",
        "в атрибуте": 'Выезд <span title="4990 руб">по записи</span>.',
        "в подписи картинки": "![Выезд 4990 руб](https://example.com/x.png)",
    }

    def test_every_form_is_blocked(self):
        for name, text in self.BLOCKED.items():
            with self.subTest(name):
                self.assertIn("price", self.check(text))

    def test_table_with_currency_in_header(self):
        table = "\n| Работа | Цена, руб. |\n|---|---|\n| Диагностика | 1900 |\n| Замена датчика | 2700 |\n"
        self.assertIn("price", self.check(table))

    def test_table_with_thousands_in_header(self):
        table = "\n| Работа | Стоимость, тыс. руб |\n|:--|--:|\n| Диагностика | 19 |\n"
        f = [x for x in (self.check(table) and self.r.run()) if x.code == "price"]
        self.assertTrue(any("19000" in x.message for x in f), f)

    def test_transposed_table(self):
        table = "\n| Пакет | Старт | Профи |\n|---|---|---|\n| Цена | 4990 | 9990 |\n"
        self.assertIn("price", self.check(table))

    def test_table_prices_from_brief_pass(self):
        table = "\n| Работа | Цена, руб. |\n|---|---|\n| Пакет | 7500 |\n"
        self.assertNotIn("price", self.check(table))

    def test_brief_amounts_pass_in_any_spelling(self):
        for text in ("Пакет 7 500 р.", "Пакет **7500** ₽.", "Пакет семь тысяч пятьсот рублей.", "Цена от 7500.",
                     "Пакет 7,5 тыс. руб.", "Пакет 7500 RUB.", "Пакет 60 000 рублей.", "Пакет 35 тыс руб."):
            with self.subTest(text):
                self.assertNotIn("price", self.check(text))

    def test_not_prices(self):
        for text in ("Цена в 2026 году вырастет.", "Стоимость включает 3 этапа.", "Цена за 1000 знаков зависит от сложности.",
                     "Цена 2027 в заголовке.", "В рубрике 500 статей.", "Подготовьте 5 р-н карты.", "Тариф рассчитан на 30 дней.",
                     "Стоимость 50% от общей суммы.", "Срок 14 дней."):
            with self.subTest(text):
                self.assertNotIn("price", self.check(text))

    def test_price_from_brief_prices_file_counts(self):
        # сумма из файла цен остается допустимой, но сам новый файл цен блокируется (PricesFile)
        self.r.write("prices.md", "Аудит: 20 000 руб")
        self.r.art(body=GOOD_BODY + "\nАудит стоит двадцать тысяч рублей.\n")
        self.assertNotIn("price", codes(self.r.run()))

    def test_variants_name_no_sum_in_any_form(self):
        self.r.client("acme", BRIEF.replace("channels: site, tg", "channels: site, tg"))
        self.r.art(meta=card(channels="site, tg"))
        for name, text in (("долл", "Запуск от 300 долларов: " + "слово " * 40), ("слова", "Запуск пять тысяч рублей " + "слово " * 40),
                           ("р", "Запуск 4990 р. " + "слово " * 40)):
            with self.subTest(name):
                self.r.write("2026-12/channels/01-seo-price.tg.md",
                             "---\narticle: 01-seo-price\nchannel: tg\nformat: chek\n---\n" + text + " {{article_url}}\n")
                self.assertIn("variant-price", codes(self.r.run()))


class Promises(ContentBase):
    BLOCKED = {
        "первое место": "Мы гарантируем первое место в Яндексе.",
        "гарантия в топ": "Гарантируем ваш сайт в топ-3.",
        "выведем в топ": "Выведем ваш сайт в топ за месяц.",
        "за срок в топ": "Вы будете в топ-10 за 30 дней.",
        "рост трафика в раз": "Это даст рост трафика в три раза.",
        "рост трафика процент": "Рост посещаемости на 300% уже в первый месяц.",
        "увеличим": "Увеличим ваш трафик вдвое.",
        "вырастет": "Трафик вырастет в два раза.",
        "нейросети": "Статья попадет в ответы нейросетей.",
        "нейросети ваш": "Ваш бренд обязательно попадет в ответы ChatGPT.",
        "нейросеть порекомендует вас": "Алиса порекомендует вас клиентам.",
        "гарантия результата": "Мы гарантируем результат и рост заявок.",
        "разные регистры и разметка": "Мы **ГАРАНТИРУЕМ** первое место.",
        "мы можем гарантировать": "Мы можем гарантировать топ-3 по запросу.",
        "результат гарантирован": "Результат гарантирован договором.",
        "латиница вместо кириллицы": "Мы гарантируем первое место.",
        "перенос строки": "Мы гарантируем\nпервое место.",
        "двойной пробел": "Мы  гарантируем   первое   место.",
        "сущность пробела": "Мы гарантируем&nbsp;первое&nbsp;место.",
        "мягкий перенос": "Мы гарант­ируем первое место.",
        "не только": "Мы не только гарантируем первое место, но и рост.",
    }
    ALLOWED = {
        "отрицание": "Мы не обещаем первое место: никто не может гарантировать позиции в выдаче.",
        "никто": "Никто не может гарантировать рост трафика в три раза.",
        "нельзя": "Нельзя гарантировать попадание в ответы нейросетей.",
        "без гарантий": "Результат без гарантий: позиции зависят от конкурентов.",
        "описание": "Нейросети учитывают источники, поэтому статья с таблицей чаще цитируется.",
        "слово топ": "В топ-3 по запросу попадают страницы с таблицами.",
        "история": "Раньше рост трафика обещали агентства, это неверно.",
        "предупреждение": "Не верьте агентствам, которые гарантируют первое место в Яндексе.",
        "миф": "Гарантия первого места это миф: поиск решает сам.",
        "нельзя обещать": "Обещать рост трафика в три раза нельзя.",
        "чужие данные": "Рост трафика в 3 раза у конкурента был за год по их данным.",
    }

    def test_blocked(self):
        for name, text in self.BLOCKED.items():
            with self.subTest(name):
                self.assertIn("promise", self.check(text))

    def test_allowed_texts_pass(self):
        for name, text in self.ALLOWED.items():
            with self.subTest(name):
                self.assertNotIn("promise", self.check(text))

    def test_negation_in_other_clause_does_not_cover_promise(self):
        self.assertIn("promise", self.check("Мы не обещаем много, но гарантируем первое место."))

    def test_title_and_description_are_checked(self):
        self.r.art(meta=card(title="Гарантируем первое место: SEO продвижение сайта цена 2026",
                             description="Гарантируем первое место по запросу."))
        self.assertIn("promise", codes(self.r.run()))

    def test_sources_section_is_not_exempt_for_body_but_promise_words_go_to_review(self):
        f = self.r.run()
        self.r.art(body=GOOD_BODY + "\nЛучший вариант: первое место в рейтинге.\n")
        self.assertIn("promise-word", codes(self.r.run(), "review"))

    def test_health_law_and_superlative_promises_go_to_review(self):
        def words(text):
            return [frag for kind, frag in ca.promises(text) if kind is None]
        for text in ("Вылечим зубы без боли навсегда.", "Спишем ваши долги полностью.", "Процедура не имеет противопоказаний.",
                     "Метод без противопоказаний.", "У лазера нет противопоказаний.", "Мы лучшие в Казани.",
                     "Наша клиника лучшая в городе.", "Препарат абсолютно безопасен.",
                     "Выиграем ваше дело полностью.", "Избавим от боли навсегда.", "Вылечим за один визит, навсегда.",
                     "Лазер вылечит кариес навсегда.", "Противопоказаний не имеет.",
                     "Навсегда избавим от боли в спине.", "Полностью спишем ваши долги.", "Мы полностью спишем долги.",
                     "Без боли вылечим зубы.", "Вылечим зубы без боли.", "Врачи вылечат вас навсегда.", "Вылечу зубы навсегда.", "Избавлю от боли навсегда.",
                     "Спишу долги полностью.", "Выиграю ваше дело полностью.", "Абсолютно безопасная процедура.",
                     "Абсолютно безопасное лечение.", "Противопоказаний у метода нет.", "Противопоказания отсутствуют.",
                     "Нет ни одного противопоказания.", "Лечение без побочных эффектов.", "Вылечим зубы — навсегда!",
                     "Спишем все ваши долги по кредитам и займам полностью.", "Вы спишете долги полностью.",
                     "Противопоказаний нет.", "Если болит спина, приходите: метод не имеет противопоказаний.",
                     "Когда зуб болит, поможет лазер, у него нет противопоказаний.",
                     "Если вы боитесь боли, выберите лазер без противопоказаний.",
                     "Лазер не имеет противопоказаний, поэтому приходите, когда удобно."):
            self.assertTrue(words(text), text)
        for text in ("Врач проверит, нет ли противопоказаний.", "Есть противопоказания, нужна консультация.",
                     "Если нет противопоказаний, врач назначит курс.", "Убедитесь, что у вас нет противопоказаний.",
                     "Полностью безопасных процедур не бывает.",
                     "Если противопоказаний нет, врач назначит курс.", "Если у ребенка нет противопоказаний, начнем курс.",
                     "Когда противопоказаний нет, курс начинают сразу.",
                     "При условии, что нет противопоказаний, врач назначит курс.",
                     "Мы лучше объясним на примере.", "Не обещаем, что вылечим зубы навсегда.", "Лечение длится две недели.",
                     "Долги списывает суд, а не юрист."):
            self.assertEqual(words(text), [], text)

    def test_variants_are_checked(self):
        self.r.client("acme", BRIEF)
        self.r.art(meta=card(channels="site, tg"))
        self.r.write("2026-12/channels/01-seo-price.tg.md",
                     "---\narticle: 01-seo-price\nchannel: tg\nformat: chek\n---\nМы гарантируем первое место. " + "слово " * 40 + "{{article_url}}\n")
        self.assertIn("promise", codes(self.r.run()))


class BannedWords(ContentBase):
    def test_quoted_and_unquoted_phrases_block_in_any_form(self):
        for text in ("У нас самый дешевый ремонт.", "У нас самого дешевого ремонта нет.", "Дадим гарантия навсегда.",
                     "Сделаем ремонт за один день.", "Ремонт за один день возможен.", "САМЫЙ ДЕШЕВЫЙ вариант.",
                     "У нас **самый** дешевый вариант.", "Самый дешевый вариант.", "Самый\nдешевый вариант.",
                     "Самый&nbsp;дешевый вариант."):
            with self.subTest(text):
                self.assertIn("forbidden-phrase", self.check(text, brief=BAN_BRIEF))

    def test_title_is_checked(self):
        self.r.client("acme", BAN_BRIEF)
        self.r.art(meta=card(description="Самый дешевый вариант и порядок работ по этапам."))
        self.assertIn("forbidden-phrase", codes(self.r.run()))

    def test_words_not_in_row_pass(self):
        self.assertNotIn("forbidden-phrase", self.check("Дешевый ремонт бывает разным, самый важный шаг один.", brief=BAN_BRIEF))

    def test_short_stem_is_compared_as_whole_word(self):
        """Стеммер режет «заем» и «заему» до «за»: предлог «за» не считается запретным словом (Issue #1245)."""
        brief = BRIEF + "\n## Запретные слова и обещания\n\n- заем\n- выдаем заем\n"
        for text in ("Отвечаем за результат ремонта.", "Выдаем за один день готовую смету."):
            with self.subTest(text):
                self.assertNotIn("forbidden-phrase", self.check(text, brief=brief))
        for text in ("Нужен заем на ремонт.", "Мы выдаем заем клиентам."):
            with self.subTest(text):
                self.assertIn("forbidden-phrase", self.check(text, brief=brief))

    def test_short_stem_keeps_other_endings(self):
        """Короткая основа не стала «только целым словом»: другие падежи запрещенного по-прежнему находятся."""
        brief = BRIEF + "\n## Запретные слова и обещания\n\n- еда на дом\n- моя гарантия\n- заем\n"
        for text in ("Доставка еды на дом.", "Наши услуги и мои гарантии.", "Отказ по заему возможен."):
            with self.subTest(text):
                self.assertIn("forbidden-phrase", self.check(text, brief=brief))

    def test_short_words_that_are_not_service_words_keep_endings(self):
        """Запрет из двух букв и короткая основа вне служебных слов находятся с окончаниями (Issue #1314)."""
        brief = BRIEF + "\n## Запретные слова и обещания\n\n- яд\n- дом\n"
        for text in ("Составы с ядами не берем.", "Отделка без яда.", "Ремонт дома под ключ."):
            with self.subTest(text):
                self.assertIn("forbidden-phrase", self.check(text, brief=brief))

    def test_two_letter_name_from_brief_in_another_case_is_not_invented(self):
        brief = BRIEF + "\nОтзыв разрешен: клиентки Ян.\n"
        self.assertNotIn("invented-claim", self.check("Клиентка Яна заказала ремонт.", brief=brief))

    def test_client_name_from_brief_in_another_case_is_not_invented(self):
        brief = BRIEF + "\nОтзыв разрешен: клиента Юрия и клиентки Яны.\n"
        codes_ = self.check("Клиент Юрий заказал ремонт, клиентка Яна выбрала плитку.", brief=brief)
        self.assertNotIn("invented-claim", codes_)
        self.assertIn("invented-claim", self.check("Клиент Илья заказал ремонт.", brief=brief))

    def test_no_section_no_finding(self):
        self.assertNotIn("forbidden-phrase", self.check("У нас самый дешевый ремонт."))

    def test_list_items_and_other_triggers(self):
        brief = BRIEF + "\n## Запретные слова и обещания\n\n- бесплатно навсегда\n- лучший в городе\nЗапрещено: сертификат Эхо, топ один\n"
        for text in ("Это бесплатно навсегда.", "Мы лучший в городе.", "Берите сертификат Эхо.", "Топ один гарантирован."):
            with self.subTest(text):
                self.assertIn("forbidden-phrase", self.check(text, brief=brief))

    def test_unparsed_section_goes_to_review(self):
        self.r.client("acme", BRIEF + "\n## Запретные слова и обещания\n\nклиент просит осторожнее с обещаниями\n")
        self.r.art()
        self.assertIn("forbidden-unparsed", codes(self.r.run(), "review"))

    def test_prices_file_does_not_feed_the_section(self):
        self.r.write("prices.md", "## Запретные слова и обещания\n\n«скидка»\n")
        self.r.art(body=GOOD_BODY + "\nСкидка в праздники.\n")
        self.assertNotIn("forbidden-phrase", codes(self.r.run()))

    def test_variants_are_checked(self):
        self.r.client("acme", BAN_BRIEF)
        self.r.art(meta=card(channels="site, tg"))
        self.r.write("2026-12/channels/01-seo-price.tg.md",
                     "---\narticle: 01-seo-price\nchannel: tg\nformat: chek\n---\nСамый дешевый вариант. " + "слово " * 40 + "{{article_url}}\n")
        self.assertIn("forbidden-phrase", codes(self.r.run()))

    def test_brief_change_rechecks_untouched_article(self):
        art = self.r.art(body=GOOD_BODY + "\nСамый дешевый вариант.\n")
        brief = self.r.content / "acme" / "brief-public.md"
        brief.write_text(BAN_BRIEF, encoding="utf-8")
        f = self.r.run(changed={str(brief)})
        self.assertIn("forbidden-phrase", codes(f))
        self.assertEqual([x.file for x in f if x.code == "forbidden-phrase"], [str(art)] * len(
            [x for x in f if x.code == "forbidden-phrase"]))


class Invented(ContentBase):
    BLOCKED = {
        "цитата и автор": "«Лучший сервис в городе», пишет она в отзыве клиента.",
        "автор и цитата": "Клиентка пишет: «Мы сэкономили половину бюджета на отоплении».",
        "клиент с именем": "Клиент Мария из Химок сэкономила половину бюджета.",
        "наш клиент": "Наш клиент сэкономил половину бюджета.",
        "наши клиенты": "Наши клиенты выбирают предоплату.",
        "один из наших": "Один из наших клиентов вернулся через год.",
        "по словам клиента": "По словам нашего клиента, ремонт занял день.",
        "наш кейс": "Наш кейс показал рост в три раза.",
        "двойная кодировка и разметка": "**Наш** клиент сэкономил половину бюджета.",
    }

    def test_blocked(self):
        for name, text in self.BLOCKED.items():
            with self.subTest(name):
                self.assertIn("invented-claim", self.check(text))

    def test_phrase_from_brief_is_not_invented(self):
        brief = BRIEF + "\n## Опыт компании\n\nНаши клиенты: владельцы магазинов. Отзыв: «Мастер пришел вовремя и все объяснил».\n"
        self.assertNotIn("invented-claim", self.check("Наши клиенты часто спрашивают про сроки. Один отзыв: «Мастер пришел вовремя и все объяснил», пишет покупатель.", brief=brief))

    def test_expert_words_and_statistics_go_to_review(self):
        self.check("Главный инженер компании отмечает: большинство поломок из-за накипи. Девять из десяти котлов ломаются зимой.")
        got = codes(self.r.run(), "review")
        self.assertIn("claim", got)

    def test_generic_text_passes(self):
        self.assertNotIn("invented-claim", self.check("Клиент выбирает подрядчика по цене и срокам. Заказчик получает акт."))


class YmylSource(ContentBase):
    PLAN = "slug\tprimary_query\tintent\tasset\tdecision\tclosest\tdemand\tymyl\n"

    def plan(self, ymyl, slug="seo-price"):
        self.r.write("plan.tsv", self.PLAN + f"{slug}\tSEO продвижение сайта цена\tпокупка\tтаблица\tновая\tнет\tнет данных\t{ymyl}\n")

    def test_plan_ymyl_must_match_card(self):
        self.plan("медицина")
        self.r.art(meta=card(ymyl="нет"))
        self.assertIn("ymyl-plan", codes(self.r.run()))

    def test_plan_ymyl_checked_in_both_directions(self):
        self.plan("нет")
        self.r.art(meta=card(ymyl="право"))
        self.assertIn("ymyl-plan", codes(self.r.run()))

    def test_matching_plan_and_card_pass(self):
        self.plan("нет")
        self.r.art()
        self.assertNotIn("ymyl-plan", codes(self.r.run()))

    def test_unknown_plan_value_blocks(self):
        self.plan("Медицина")
        self.r.art()
        self.assertIn("ymyl-plan", codes(self.r.run()))

    def test_plan_of_other_slug_is_ignored(self):
        self.plan("медицина", slug="other")
        self.r.art()
        self.assertNotIn("ymyl-plan", codes(self.r.run()))

    def test_plan_change_rechecks_untouched_article(self):
        self.r.art(meta=card(ymyl="нет"))
        self.plan("финансы")
        f = self.r.run(changed={str(self.r.content / "acme" / "plan.tsv")})
        self.assertIn("ymyl-plan", codes(f))

    def test_medical_topic_with_ymyl_no_blocks(self):
        meta = card(primary_query="симптомы отравления", title="Симптомы отравления угарным газом: что делать дома 2026",
                    ymyl="нет")
        self.r.art(meta=meta)
        self.assertIn("ymyl-topic", codes(self.r.run()))

    def test_one_word_topic_goes_to_review_without_brief_topic(self):
        meta = card(primary_query="аллергия на пыль", title="Аллергия на пыль в офисе: как выбрать увлажнитель воздуха",
                    ymyl="нет")
        self.r.art(meta=meta)
        f = self.r.run()
        self.assertNotIn("ymyl-topic", codes(f))
        self.assertIn("ymyl-topic", codes(f, "review"))

    def test_brief_topic_makes_one_word_a_block(self):
        self.r.client("acme", BRIEF + "\n## Тематика\n\nСтоматологическая клиника\n")
        meta = card(primary_query="аллергия на пыль", title="Аллергия на пыль в офисе: как выбрать увлажнитель воздуха",
                    ymyl="нет")
        self.r.art(meta=meta)
        self.assertIn("ymyl-topic", codes(self.r.run()))

    def test_brief_topic_without_dictionary_words_goes_to_review(self):
        """Тематика клиента чувствительная, слов словаря в статье нет: не блок, но проверяющий это видит (PR #1226)."""
        self.r.client("acme", BRIEF + "\n## Тематика\n\nСтоматологическая клиника\n")
        self.plan("нет")
        self.r.art(meta=card(primary_query="имплантация цена", ymyl="нет"))
        f = self.r.run()
        self.assertNotIn("ymyl-topic", codes(f))
        self.assertIn("ymyl-topic", codes(f, "review"))

    def test_neutral_brief_and_topic_give_no_ymyl_notes(self):
        self.plan("нет")
        self.r.art(meta=card(ymyl="нет"))
        f = self.r.run()
        self.assertNotIn("ymyl-topic", codes(f) + codes(f, "review"))

    def test_preposition_za_is_not_a_finance_word(self):
        """Стеммер режет «заем» до «за»: предлог в брифе и в title не делает тему финансовой."""
        self.r.client("acme", BRIEF + "\n## Тематика\n\nРемонт квартир, отвечаем за результат\n")
        self.plan("нет")
        self.r.art(meta=card(title="Сколько стоит ремонт квартиры за месяц: цены 2026", ymyl="нет"))
        f = self.r.run()
        self.assertNotIn("ymyl-topic", codes(f) + codes(f, "review"))

    def test_za_with_one_finance_word_is_not_a_block(self):
        self.r.art(meta=card(primary_query="вклад рекламы в продажи",
                             title="Вклад рекламы в продажи за квартал: как посчитать 2026", ymyl="нет"))
        f = self.r.run()
        self.assertNotIn("ymyl-topic", codes(f))
        self.assertIn("ymyl-topic", codes(f, "review"))

    def test_loan_pair_without_brief_topic_blocks(self):
        """Два слова раздела блокируют и без темы клиента в брифе: «заем» считается словом, хотя основа у него короткая."""
        self.plan("нет")
        self.r.art(meta=card(primary_query="заем или вклад", title="Заем или вклад: что выбрать бизнесу в этом году 2026",
                             ymyl="нет"))
        self.assertIn("ymyl-topic", codes(self.r.run()))

    def test_loan_word_is_still_found_in_every_form(self):
        for word in ("заем", "заём", "займ", "займа", "займы", "займов", "займом", "заема", "заему", "займу", "зубами",
                     "микрозайм", "микрозаймы", "микрозаймом", "микрозаем", "микрозаема", "микрозаему", "микрокредит",
                     "микрокредиты", "заемщик", "заемщика", "заемные", "займодавец", "займодавца", "займодавцу",
                     "заимодавец", "заимодавца", "заимодавцу"):
            with self.subTest(word):
                self.assertEqual(ca.ymyl_hits(f"Как получить {word} бизнесу"),
                                 {"медицина"} if word == "зубами" else {"финансы"})

    def test_plan_default_does_not_suppress_sensitive_topic_check(self):
        self.plan("нет")
        self.r.art(meta=card(primary_query="симптомы отравления", title="Симптомы отравления угарным газом: что делать дома 2026",
                             ymyl="нет"))
        self.assertIn("ymyl-topic", codes(self.r.run()))


class ImportFields(ContentBase):
    def test_missing_or_bad_date_and_status_block(self):
        for name, kw, code in (("нет даты", {"date": None}, "date"), ("формат", {"date": "28.12.2026"}, "date"),
                               ("несуществующая", {"date": "2026-02-30"}, "date"), ("без нуля", {"date": "2026-1-5"}, "date"),
                               ("нет статуса", {"status": None}, "status"), ("статус ready", {"status": "ready"}, "status"),
                               ("статус с заглавной", {"status": "Published"}, "status")):
            with self.subTest(name):
                self.r.art(meta=card(**kw))
                self.assertIn(code, codes(self.r.run()))

    def test_bad_slug_blocks(self):
        for name in ("01-Статья.md", "01-big_slug.md", "01-" + "a" * 160 + ".md"):
            with self.subTest(name[:20]):
                self.r.art(name, card())
                self.assertIn("slug", codes(self.r.run()))
                (self.r.content / "acme" / "2026-12" / name).unlink()

    def test_slug_field_of_card_is_used(self):
        self.r.art(meta=card(slug="Bad Slug"))
        self.assertIn("slug", codes(self.r.run()))

    def test_empty_body_blocks(self):
        self.r.art(body="\n")
        self.assertIn("body", codes(self.r.run()))

    def test_duplicate_channels_block(self):
        self.r.client("acme", BRIEF)
        self.r.art(meta=card(channels="site, tg, tg"))
        self.assertIn("card-format", codes(self.r.run()))

    def test_huge_file_blocks(self):
        self.r.art(body=GOOD_BODY + ("слово " * 200000))
        self.assertIn("file-size", codes(self.r.run()))

    def test_old_published_article_with_past_date_passes(self):
        self.r.art(meta=card(date="2020-01-01", status="published"))
        self.assertNotIn("date-past", codes(self.r.run(changed=None)))

    def test_added_article_with_past_date_blocks(self):
        a = self.r.art(meta=card(date="2020-01-01"))
        rel = str(a)
        f = self.r.run(changed={rel}, added={rel})
        self.assertIn("date-past", codes(f))

    def test_changed_but_not_added_article_with_past_date_passes(self):
        a = self.r.art(meta=card(date="2020-01-01"))
        f = self.r.run(changed={str(a)}, added=set())
        self.assertNotIn("date-past", codes(f))

    def test_added_article_dated_today_or_later_passes(self):
        a = self.r.art(meta=card(date=TODAY.isoformat()))
        self.assertNotIn("date-past", codes(self.r.run(changed={str(a)}, added={str(a)})))

    def test_server_constants_match_importer(self):
        root = Path(__file__).resolve().parents[1] / "app/echo_api/publishing"
        if not (root / "importer.py").exists():
            self.skipTest("нет каталога сервера (закрытый репозиторий)")
        base = (root / "base.py").read_text(encoding="utf-8")
        imp = (root / "importer.py").read_text(encoding="utf-8")
        self.assertIn(f'SLUG_RE = re.compile(r"{ca.SLUG_RE.pattern}")', base)
        self.assertIn(f"MAX_SLUG = {ca.MAX_SLUG}", base)
        self.assertIn(f"MAX_FILE = {ca.MAX_FILE:_}", imp)
        self.assertIn('status not in ("published", "draft")', imp)
        self.assertEqual(ca.STATUSES, {"published", "draft"})
        self.assertIn(f"len(title) > {ca.MAX_TITLE_IMPORT}", imp)


class HeavyBody(ContentBase):
    """Тяжелую статью сервер не импортирует (importer.parse_article, Issue #1706): CI говорит об этом до слияния."""

    def test_heavy_body_blocks(self):
        self.assertIn("body-heavy", self.check("[а](/b) " * 3000))

    def test_ordinary_body_passes(self):
        self.assertNotIn("body-heavy", self.check("Обычный абзац со [ссылкой](/b)."))


class PricesFile(ContentBase):
    def test_new_or_changed_prices_file_blocks(self):
        p = self.r.write("prices.md", "Аудит: 20 000 руб")
        f = self.r.run(changed={str(p)})
        self.assertIn("prices-file", codes(f))

    def test_old_prices_file_goes_to_review_on_full_run(self):
        self.r.write("prices.md", "Аудит: 20 000 руб")
        f = self.r.run()
        self.assertNotIn("prices-file", codes(f))
        self.assertIn("prices-file", codes(f, "review"))

    def test_unchanged_prices_file_does_not_block_other_pr(self):
        self.r.write("prices.md", "Аудит: 20 000 руб")
        a = self.r.art()
        self.assertNotIn("prices-file", codes(self.r.run(changed={str(a)})))

    def test_deleted_prices_file_is_fine(self):
        p = self.r.write("prices.md", "Аудит: 20 000 руб")
        gone = str(p)
        p.unlink()
        self.assertNotIn("prices-file", codes(self.r.run(changed={gone})))


class ReviewRound(ContentBase):
    """Ложные блоки и обходы, найденные приемкой PR 734 (Issue #632): каждая строка воспроизводит находку."""

    PRICE_BLOCKED = {
        "от и до": "Услуга стоит от 4990 до 6000 рублей.",
        "или": "Услуга 4990 или 6000 руб.",
        "дробь": "Услуга 4990/6000 руб.",
        "латинская p": "Услуга 4990p.",
        "ударение": "Услуга 4990 ру́б.",
        "у.е.": "Услуга 1500 у.е.",
        "т.р.": "Услуга 5 т.р.",
        "тенге": "Услуга 5000 ₸.",
        "гривна": "Услуга 5000 ₴.",
        "расценки": "Расценки: 7000.",
        "обойдется": "Монтаж обойдется в 7000.",
        "сколько платить": "Сколько платить: 4990.",
    }
    PRICE_CLEAN = {
        "не стоит": "Решетку не стоит ставить ближе 500 мм к стене.",
        "оценка": "\n| Критерий | Оценка |\n|---|---|\n| Шум | 5000 |\n",
        "проценты": "\n| Проценты | Срок |\n|---|---|\n| 7000 | 5 |\n",
        "лицензия": "\n| Лицензия | Год |\n|---|---|\n| A | 9999 |\n",
        "ни одного рубля": "Первичный осмотр не стоит ни одного рубля.",
    }
    PROMISE_CLEAN = {
        "никто после слова": "Гарантировать попадание в ответы нейросетей не может никто.",
        "вопрос": "Попадет ли статья в ответы Алисы, зависит от источников.",
        "измеряем": "Мы измеряем, упомянет ли Алиса ваш сайт.",
        "может": "Статья может появиться в ответе нейросети.",
        "если": "Компания будет упоминаться нейросетями чаще, если вы добавите таблицу.",
        "безопасность": "Безопасность будет на первом месте.",
        "страница инструкции": "Код ошибки будет на первой странице инструкции.",
        "выезд мастера": "Гарантируем выезд мастера в день заявки.",
    }
    PROMISE_BLOCKED = {
        "без лишних слов": "Без лишних слов гарантируем первое место.",
        "не секрет": "Не секрет, что мы гарантируем топ-3.",
        "компания гарантирует": "Компания гарантирует рост трафика в 3 раза.",
        "обязуемся": "Мы обязуемся вывести сайт в топ-3.",
        "продвинем": "Продвинем ваш сайт в топ.",
        "посещаемость сайта": "Посещаемость сайта увеличится на 200%.",
        "советовать": "Нейросети будут советовать ваш сайт.",
        "начнут цитировать": "Нейросети начнут цитировать вашу статью.",
        "число заявок": "Гарантируем 50 заявок в месяц.",
    }
    INVENTED_CLEAN = {
        "переход строки": "## Памятка клиенту\n\nПеред визитом освободите доступ.",
        "клиенты региона": "Клиенты Подмосковья часто спрашивают о сроках.",
        "код ошибки": "Код «Ошибка E10» говорит о датчике воды.",
        "записал": "Мастер записал показания, «Холодильник не включается после ремонта» записал он в журнал.",
    }
    INVENTED_BLOCKED = {
        "подпись": "«Мастер приехал вовремя и все починил», — Ирина, Химки",
        "один из заказчиков": "Один из заказчиков остался доволен.",
        "клиентка с именем": "Клиентка Ольга сказала, что довольна.",
        "одинарные кавычки": "‘Починили за час, спасибо большое’, — пишет клиент.",
    }

    def test_price_forms_blocked(self):
        for name, text in self.PRICE_BLOCKED.items():
            with self.subTest(name):
                self.assertIn("price", self.check(text))

    def test_price_false_positives_pass(self):
        for name, text in self.PRICE_CLEAN.items():
            with self.subTest(name):
                self.assertNotIn("price", self.check(text))

    def test_promise_false_positives_pass(self):
        for name, text in self.PROMISE_CLEAN.items():
            with self.subTest(name):
                self.assertNotIn("promise", self.check(text))

    def test_promise_bypasses_blocked(self):
        for name, text in self.PROMISE_BLOCKED.items():
            with self.subTest(name):
                self.assertIn("promise", self.check(text))

    def test_invented_false_positives_pass(self):
        for name, text in self.INVENTED_CLEAN.items():
            with self.subTest(name):
                self.assertNotIn("invented-claim", self.check(text))

    def test_invented_bypasses_blocked(self):
        for name, text in self.INVENTED_BLOCKED.items():
            with self.subTest(name):
                self.assertIn("invented-claim", self.check(text))

    def test_blockquote_goes_to_review(self):
        self.r.art(body=GOOD_BODY + "\n> Починили за час, спасибо большое всем мастерам\n")
        self.assertIn("claim", codes(self.r.run(), "review"))

    def test_generic_word_is_not_a_banned_phrase(self):
        self.assertEqual(ca.ban_rules("## Запретные слова и обещания\n\nНе использовать слово «лучший».")[0], ["лучший"])
        self.assertEqual(ca.ban_rules("## Запретные слова и обещания\n\nНе пишите «дешево» и не обещайте скидки.")[0],
                         ["дешево", "скидки"])
        brief = BRIEF + "\n## Запретные слова и обещания\n\nНе использовать слово «лучший».\n"
        self.assertNotIn("forbidden-phrase", self.check("Это слово встречается в тексте.", brief=brief))

    def test_free_text_in_sources_section_is_checked(self):
        for name, extra in {
            "цена в тексте раздела": "\n## Источники\n\nУслуга стоит 9990 руб, мы гарантируем первое место.\n",
            "второй раздел": "\n## Источники\n\n- [Закон](https://example.com/law), проверено 01.12.2026\n\n## Источники\n\nУслуга 9990 руб.\n",
        }.items():
            with self.subTest(name):
                self.r.art(body=GOOD_BODY.split("\n## Источники")[0] + extra)
                self.assertIn("price", codes(self.r.run()))

    def test_amount_in_a_proper_source_line_is_allowed(self):
        body = GOOD_BODY.split("\n## Источники")[0] + "\n## Источники\n\n- [Прайс](https://example.com/p) 9990 руб, проверено 01.12.2026\n"
        self.r.art(body=body)
        self.assertNotIn("price", codes(self.r.run()))

    def test_fullwidth_digits_in_date_do_not_crash(self):
        self.r.art(meta=card(date="２０２６-１２-２８"))
        f = self.r.run(added={str(p) for p in self.r.content.rglob("*.md")})
        self.assertIn("date", codes(f))

    def test_extra_brief_file_blocks_when_new_and_goes_to_review_when_old(self):
        p = self.r.write("brief-prices.md", "## Цены\n\nАудит 9990 руб\n")
        self.assertIn("brief-file", codes(self.r.run(changed={str(p)})))
        f = self.r.run()
        self.assertNotIn("brief-file", codes(f))
        self.assertIn("brief-file", codes(f, "review"))

    def test_brief_public_is_not_an_extra_brief(self):
        p = self.r.write("brief-public.md", BRIEF)
        self.assertNotIn("brief-file", codes(self.r.run(changed={str(p)})))

    def test_duplicate_slug_blocks_both(self):
        self.r.art("01-seo-price.md")
        self.r.art("02-seo-price.md", card(primary_query="аудит сайта цена",
                                          title="Аудит сайта цена: сколько стоит проверка сайта в 2026"))
        f = self.r.run()
        self.assertEqual(sorted(x.file.rsplit("/", 1)[-1] for x in f if x.code == "slug-dup" and x.level == "error"),
                         ["01-seo-price.md", "02-seo-price.md"])

    def test_many_promises_are_fast_and_capped(self):
        import time
        for text in ("в топ " * 10000, ("Мы не гарантируем в топ " * 3000), "а " * 200000 + "гарантируем первое место"):
            t = time.time()
            got = list(ca.promises(text))
            self.assertLess(time.time() - t, 3.0)
            self.assertLessEqual(len(got), ca.MAX_PROMISES + 5)


class ReviewRound2(ContentBase):
    """Находки дельта-приемки PR 734 на 8e3e97d: откаты покрытия, новые ложные блоки, обходы пределов."""

    BLOCKED = {
        "выведем на первую страницу": "Мы точно выведем вас на первую страницу.",
        "выведем на первое место": "Выведем вас на первое место.",
        "поднимем": "Поднимем вас на первую строчку.",
        "вы будете": "Вы будете на первой странице.",
        "вы окажетесь": "Вы окажетесь на первом месте.",
        "оговорка с но": "Мы не обещаем, что будет легко, но гарантируем первое место в Яндексе.",
        "число заявок после вам": "Гарантируем вам 50 заявок в месяц.",
        "рост без условия": "Посещаемость сайта увеличится на 20% за месяц.",
        "клиент не из списка имен": "Клиент Айрат доволен монтажом.",
        "клиентка не из списка": "Клиентка Гульнара осталась довольна.",
        "пациентка": "Пациентка Зульфия прошла курс.",
        "ссылка в источниках": None,
    }
    CLEAN = {
        "компания и первое место": "В нашей компании качество всегда будет на первом месте.",
        "ваша безопасность": "Для вашей безопасности газовый контроль будет на первом месте.",
        "таблица на странице": "Скачайте инструкцию с сайта производителя: таблица кодов ошибок будет на первой странице.",
        "подпись на странице": "В договоре ваша подпись будет на первой странице.",
        "возможности": "Мы гарантируем обработку 50 заявок в день без задержек.",
        "ответ на обращения": "Гарантируем ответ на 100 обращений в сутки.",
        "прием звонков": "Обеспечиваем прием 30 звонков в час на линии.",
        "принять клиентов": "Обязуемся принять 20 клиентов в день в клинике.",
        "не обещаем что": "Мы не обещаем, что нейросети будут рекомендовать вашу компанию.",
        "не гарантируем что": "Мы не гарантируем, что Алиса упомянет ваш сайт.",
        "честно": "Честно: мы не обещаем, что ChatGPT процитирует ваш сайт.",
        "не ждите": "Не ждите, что нейросети сразу начнут цитировать ваш сайт.",
        "не знаем когда": "Мы не знаем, когда Алиса начнет упоминать ваш бренд.",
        "рост с условием": "Продажи вырастут, если правильно выбрать котел и сервис.",
        "юрист": "Если один из покупателей квартиры отказался от сделки, второй вправе требовать возврата задатка.",
        "врач": "Если у одного из пациентов палаты грипп, врач назначает карантин.",
        "подрядчик": "Если один из заказчиков нарушил договор подряда, подрядчик вправе остановить работы.",
        "книга": "Книга «Основы теплотехники» — Москва, Энергия, 1985.",
        "модель": "Модель «Navien Deluxe S 24K» — Корея, 2020 года выпуска.",
        "фильм": "Фильм «Ирония судьбы» — Рязанов, 1975.",
        "разрешение видео": "Камера видеонаблюдения пишет видео 1080p, для подъезда хватит 720p.",
        "инспектор": "Инспектор обойдет все 250 домов за неделю.",
    }

    def test_blocked(self):
        for name, text in self.BLOCKED.items():
            if text is None:
                continue
            with self.subTest(name):
                got = self.check(text)
                self.assertTrue({"promise", "invented-claim", "price"} & set(got), got)

    def test_clean_text_passes(self):
        for name, text in self.CLEAN.items():
            with self.subTest(name):
                got = self.check(text)
                self.assertFalse({"promise", "invented-claim", "price"} & set(got), got)

    def test_promise_in_source_line_is_checked_but_amount_is_allowed(self):
        head = GOOD_BODY.split("\n## Источники")[0]
        self.r.art(body=head + "\n## Источники\n\n- [Обзор](https://example.com/p): гарантируем топ-1 Яндекса и рост трафика в 3 раза, проверено 05.12.2026\n")
        self.assertIn("promise", codes(self.r.run()))
        self.r.art(body=head + "\n## Источники\n\n- [Прайс](https://example.com/p) 9990 руб, проверено 01.12.2026\n")
        self.assertNotIn("price", codes(self.r.run()))

    def test_review_findings_cap_does_not_hide_a_block(self):
        text = "\n".join("Модель %d: в топ продаж сезона." % i for i in range(300)) + "\nГарантируем первое место в Яндексе за 2 недели."
        self.assertTrue(any(k for k, _ in ca.promises(text)))

    def test_promise_across_chunk_boundary_is_found(self):
        filler = "слово, " * 210  # 1470 знаков
        text = filler + "гарантируем " + "первое место в Яндексе за месяц"
        self.assertTrue(any(k for k, _ in ca.promises(text)), list(ca.promises(text)))

    def test_long_digit_chain_is_linear(self):
        import time
        for text in ("1 000 " * 5000 + " руб", "1 " * 20000 + "руб", ("1234 " * 8000)):
            t = time.time()
            ca.money_values(text)
            self.assertLess(time.time() - t, 2.0)

    def test_generic_head_keeps_the_promise_phrase(self):
        self.assertEqual(ca.ban_rules("## Запретные слова и обещания\n\nНе использовать обещания позиций и трафика.")[0],
                         ["обещания позиций и трафика"])
        brief = BRIEF + "\n## Запретные слова и обещания\n\nЗапрещено: обещания результата.\n"
        self.assertNotIn("forbidden-phrase", self.check("Трафик сайта зависит от спроса в нише, результат ремонта виден сразу.", brief=brief))


class ReviewRound3(ContentBase):
    """Находки второй дельта-приемки PR 734 на ad430f7."""

    BLOCKED = [
        "Наш специалист выведет ваш сайт на первую страницу.", "Наша команда выведет ваш сайт на первое место.",
        "Ваш сайт будет на первой странице.", "Ваша компания окажется на первом месте.",
        "Ваш сайт займет первую строчку уже через месяц.", "Мы сделаем так, что ваш сайт будет на первой странице.",
        "После оптимизации ваша страница окажется на первом месте.", "Статья выйдет на первое место через месяц.",
        "Вы будете на первой странице.",
        "Мы не знаем, что такое неудача, и гарантируем первое место в Яндексе.",
        "Мы не обещаем, что будет легко: гарантируем первое место в Яндексе.",
        "Мы не обещаем, что будет легко; гарантируем первое место в Яндексе.",
        "Не ждите, что будет скучно — мы выведем вас в топ Яндекса.",
        "Мы не уверены, что конкуренты успеют, поэтому гарантируем вам первое место в Яндексе.",
        "Мы не обещаем, что будет дешево, а первое место в Яндексе гарантируем.",
        "Мы не знаем, что такое неудача, и Алиса будет рекомендовать вашу компанию.",
        "Гарантируем ежемесячно 50 заявок.", "Гарантируем каждый месяц 50 заявок.", "Гарантируем вашему бизнесу 50 заявок.",
        "Гарантируем стабильные 50 заявок.", "Обязуемся привести 50 клиентов.",
    ]
    CLEAN = [
        "Для нас вы всегда будете на первом месте.", "В договоре дарения вы будете указаны на первой странице как одаряемый.",
        "В отчете вы получите на первой странице сводку по работам.",
        "Запишитесь сегодня, и вы окажетесь на первом месте в очереди на монтаж.",
        "Оставьте заявку до пятницы, и вы займете первую строчку в графике мастера.",
        "Если клиент Сбербанка получил смс о списании, звоните в банк.",
        "Клиент Тинькофф получил отказ в реструктуризации и обратился в суд.",
        "Покупатель Леруа купил котел и вернул его через 14 дней по закону.",
        "Если один из покупателей получил отказ банка, он вправе обжаловать решение.",
        "Если один из пациентов получил травму в клинике, врач составляет акт.",
    ]

    def test_blocked(self):
        for text in self.BLOCKED:
            with self.subTest(text):
                got = self.check(text)
                self.assertTrue({"promise", "invented-claim"} & set(got), got)

    def test_clean(self):
        for text in self.CLEAN:
            with self.subTest(text):
                got = self.check(text)
                self.assertFalse({"promise", "invented-claim"} & set(got), got)

    def test_price_after_a_model_number(self):
        for text, want in (("Котел Baxi Eco 4s 24 45 990 руб.", 45990.0), ("Пакет 3 4 990 руб.", 4990.0)):
            self.assertIn(want, ca.money_values(text), text)

    def test_signature_after_marker(self):
        for text in ("Отзыв: «Мастер приехал вовремя и все сделал аккуратно» — Ирина, Химки.",
                     "- «Мастер приехал вовремя и все сделал аккуратно» — Ирина, Химки"):
            self.assertIn("цитата с подписью", [k for k, _ in ca.invented(text, "")], text)

    def test_banned_promise_is_one_phrase(self):
        for brief, want in (("Не обещать позиции и трафик.", ["позиции и трафик"]),
                            ("Не обещайте рост трафика и заявок.", ["рост трафика и заявок"]),
                            ("Не обещать: топ, первое место", ["топ", "первое место"])):
            self.assertEqual(ca.ban_rules("## Запретные слова и обещания\n\n" + brief)[0], want, brief)


class ReviewRound4(ContentBase):
    """Находки третьей дельта-приемки PR 734 на 0ef3734."""

    BLOCKED = [
        "Вы будете на первой странице, это прописано в договоре.", "Вы займете первую строчку, все условия указаны в договоре.",
        "Вы окажетесь на первом месте, а отчет пришлем каждый месяц.",
        "Через месяц вы будете на первой странице, а в таблице ниже показан план работ.",
        "Ваш салон будет на первой странице.", "Ваш лендинг будет на первой странице.", "Ваша фирма займет первую строчку.",
        "Ваш интернет-магазин окажется на первом месте.",
        "Наш специалист выведет ваш сайт на первую страницу.",
        "Мы не обещаем, что статья попадет в топ, и Алиса будет рекомендовать вас.",
        "Гарантируем стабильные 50 заявок.", "Гарантируем ежемесячно 50 заявок.",
    ]
    CLEAN = [
        "В этой статье безопасность будет на первом месте.", "На этой странице качество будет на первом месте.",
        "Для вашего бизнеса надежность всегда будет на первом месте.", "В вашем проекте смета будет на первой странице.",
        "Такой подход выведет безопасность на первое место.", "Регулярное обслуживание выведет надежность котла на первое место.",
        "Эта ошибка выведет котел на первое место по числу поломок.",
        "Мы не знаем, когда Яндекс и Google обновят выдачу и ваш сайт выйдет в топ.",
        "Мы не обещаем, что Яндекс и Алиса выведут вас в топ.",
        "Гарантируем скидку 10 клиентам.", "Гарантируем первым 10 клиентам скидку.", "Обеспечиваем юридическое сопровождение 40 клиентов.",
        "Обеспечиваем запись до 30 клиентов в день.", "Гарантируем замену котла 15 клиентам по гарантии.",
        "Обеспечиваем монтаж для 20 клиентов в неделю.",
        "Литература: «Справочник по газовым котлам» — Сергей Иванов, Москва, 2018.",
        "- «Справочник по газовым котлам» — Сергей Иванов, Москва, 2018",
    ]

    def test_blocked(self):
        for text in self.BLOCKED:
            with self.subTest(text):
                got = self.check(text)
                self.assertTrue({"promise", "invented-claim"} & set(got), got)

    def test_clean(self):
        for text in self.CLEAN:
            with self.subTest(text):
                got = self.check(text)
                self.assertFalse({"promise", "invented-claim"} & set(got), got)

    def test_banned_not_split_by_second_instruction(self):
        got = ca.ban_rules("## Запретные слова и обещания\n\nНе обещать сроки и не писать про конкурентов.")
        self.assertEqual(got, ([], ["конкурентов", "сроки"], ["Не обещать сроки и не писать про конкурентов."]))
        self.assertEqual(ca.ban_rules("## Запретные слова и обещания\n\nНельзя обещать позиции и трафик.")[0], ["позиции и трафик"])


class ReviewRound5(ContentBase):
    """Находки четвертой дельта-приемки PR 734 на c31ff91."""

    BLOCKED = [
        "Гарантируем каждому клиенту 50 заявок в месяц.", "Гарантируем нашим клиентам 50 заявок.", "Гарантируем за месяц 50 заявок.",
        "Гарантируем в месяц 50 заявок.", "Гарантируем не меньше 50 заявок.", "Гарантируем около 50 заявок в месяц.",
        "Гарантируем свыше 50 заявок.", "Гарантируем вам еще 50 заявок.", "Гарантируем в среднем 50 заявок в месяц.",
        "Гарантируем партнерам 100 заявок.", "Гарантируем от 30 до 50 заявок.",
        "Ваш сайт через месяц будет на первой странице.", "Ваша статья через неделю будет на первом месте.",
        "Ваша компания через месяц займет первую строчку.", "Сайт вашей компании выйдет на первую страницу.",
        "Сайт вашей клиники будет на первой странице.", "Ваш сайт будет на первой странице по договору.",
        "Ваш сайт по договору будет на первой странице.", "Ваш сайт будет на первом месте в рейтинге.",
        "Наша команда выведет компанию на первое место.", "Наш специалист выведет магазин на первую строчку.",
        "Ваш салон будет на первой странице.", "Ваша фирма займет первую строчку.",
    ]
    CLEAN = [
        "При равных ценах ваша фирма окажется на первом месте по дате подачи заявки.",
        "Если заявка оформлена верно, ваша фирма займет первое место в тендере.",
        "Ваша клиника получит первое место в региональном конкурсе, если пройдет аккредитацию.",
        "Ваша клиника будет на первом месте по удобству для пациентов.",
        "Ваш салон займет первое место в конкурсе парикмахеров.",
        "Ваш автосервис займет первое место по числу гарантийных случаев.",
        "Статья 333 ГК будет на первом месте в списке норм.",
    ]

    def test_blocked(self):
        for text in self.BLOCKED:
            with self.subTest(text):
                got = self.check(text)
                self.assertTrue({"promise", "invented-claim"} & set(got), got)

    def test_clean(self):
        for text in self.CLEAN:
            with self.subTest(text):
                got = self.check(text)
                self.assertFalse({"promise", "invented-claim"} & set(got), got)

    def test_signature_repeated_many_times_is_fast(self):
        import time
        text = "Отзыв: «Мастер приехал вовремя и все сделал» — Ирина, Химки. " * 8000
        t = time.time()
        list(ca.invented(text, ""))
        self.assertLess(time.time() - t, 5.0)


class Hostile(ContentBase):
    """Вход, на котором регулярные выражения не должны зависать, и обходы, на которых правила не должны падать."""

    def test_adversarial_inputs_are_fast(self):
        import time
        nasty = [
            "цена " + "слово " * 60000, "гарантируем " + "а " * 80000, "«" + "а" * 150000, "пишет " + "в " * 50000 + "«",
            "1 " * 100000 + "руб", "наш " * 50000, "5 " * 80000 + "тысяч " * 20000 + "рублей", "| а | цена |\n|---|---|\n" + "| 1 | 2 |\n" * 20000,
            "клиент " + "Мария " * 40000, "<" + "a" * 100000, "&" * 100000, "​" * 100000 + "руб",
        ]
        for text in nasty:
            with self.subTest(text[:12]):
                t0 = time.time()
                ca.money_values(text)
                list(ca.promises(text))
                list(ca.invented(text, " "))
                self.assertLess(time.time() - t0, 5, text[:30])

    def test_any_text_does_not_crash(self):
        rnd = random.Random(7)
        alphabet = "абвгд еёж123456789 .,:;-—«»\"'()|*_`<>&#!?$€₽рубРУБ\n\t ​pyAa"
        for _ in range(300):
            text = "".join(rnd.choice(alphabet) for _ in range(rnd.randint(0, 200)))
            ca.money_values(text)
            list(ca.promises(text))
            list(ca.invented(text, " а "))
            list(ca.claim_reviews(text))
            ca.ban_rules("## Запретные слова и обещания\n\n" + text)

    def test_docs_name_every_new_code(self):
        doc = (Path(__file__).resolve().parents[1] / "docs/CONTENT-QUALITY.md")
        if not doc.exists():
            self.skipTest("нет docs")
        text = doc.read_text(encoding="utf-8")
        for code in ("promise", "forbidden-phrase", "invented-claim", "ymyl-plan", "ymyl-topic", "date", "status", "slug",
                     "date-past", "prices-file", "file-size", "promise-word", "forbidden-unparsed", "service-source",
                     "media-name", "media-format", "media-size", "media-dimensions", "media-gps", "media-tail", "body-heavy", "media-animated",
                     "media-count", "media-total", "media-dir", "media-ref", "media-missing", "media-alt",
                     "media-cover", "media-unused", "media-orphan", "media-tool"):
            self.assertIn(f"`{code}`", text, code)


class Calibration(ContentBase):
    """Замер на проверенных статьях (Issue #97): что шумело и что проходило мимо."""

    BAN = BRIEF + "\n## Запретные слова и обещания\n\n"

    def review(self, extra, brief=None):
        self.check(extra, brief=brief)
        return [f for f in self.r.run() if f.level == "review"]

    def test_plain_lines_are_phrases(self):
        brief = self.BAN + "Самая низкая цена.\nНе имеет аналогов.\n100% результат\nВолшебный\nЛучший в г. Москва\n"
        self.assertEqual(ca.ban_rules(brief), (
            ["Самая низкая цена", "Не имеет аналогов", "100% результат", "Волшебный", "Лучший в г. Москва"], [], []))
        for text in ("У нас самые низкие цены.", "Метод не имеет аналогов.", "Дадим 100 % результат.", "Волшебная плитка."):
            with self.subTest(text):
                self.assertIn("forbidden-phrase", self.check(text, brief=brief))
        for text in ("Поиск нашел 100 результатов.", "Аналогов у плитки много."):
            with self.subTest(text):
                self.assertNotIn("forbidden-phrase", self.check(text, brief=brief))
        self.assertNotIn("forbidden-unparsed", codes(self.r.run(), "review"))

    def test_brief_buttons_do_not_ban_common_words(self):
        """Подписи кнопок анкеты кабинета (company_draft.FIXED_OPTIONS): слова «цена» и «срок» есть в любой статье."""
        source = (Path(__file__).resolve().parents[1] / "app/echo_api/company_draft.py").read_text(encoding="utf-8")
        for label in ("Не называть цены", "Не обещать сроки"):
            self.assertIn(f'"{label}"', source)
            with self.subTest(label):
                text = "Сравните цены и сроки трех подрядчиков. Мы не обещаем сроки. Подрядчик обещает сроки: проверьте. Обещаем ли мы сроки?"
                self.assertNotIn("forbidden-phrase", self.check(text, brief=self.BAN + label + "\n"))
                self.assertTrue(any(f.code == "forbidden-unparsed" and label in f.message for f in self.r.run()))
        for text in ("Мы гарантируем сроки.", "Обещаем точный срок работ.", "Работаем в гарантированные сроки.", "Даем гарантию на сроки."):
            with self.subTest(text):
                self.assertIn("forbidden-phrase", self.check(text, brief=self.BAN + "Не обещать сроки\n"))

    def test_orders_to_the_author_are_not_phrases(self):
        orders = ["Писать на вы", "Указывать только проверенное", "Просьба не хвалить", "Только факты", "Цены, сроки", "Цена"]
        self.assertEqual(ca.ban_rules(self.BAN + "\n".join(orders)), ([], [], orders))
        phrases = ["Вылечить навсегда", "Просто дешево", "Мы лучшие"]
        self.assertEqual(ca.ban_rules(self.BAN + "\n".join(phrases)), (phrases, [], []))
        long = "Мы самая честная компания в этом городе"
        self.assertEqual(ca.ban_rules(self.BAN + long), ([], [], [long]))
        both = "Не писать «дешево» и не обещать сроки"
        self.assertEqual(ca.ban_rules(self.BAN + both), (["дешево"], ["сроки"], [both]))
        self.assertEqual(ca.ban_rules(self.BAN + "Запрещено обещать излечение."), (["излечение"], [], []))

    def test_promise_must_be_about_the_topic(self):
        """Приемка PR 1872: гарантия на работы рядом со словом «срок» или «цена» это не обещание срока и цены."""
        topics = ["сроки", "цены"]
        for text in ("Даем гарантию на монтаж: срок гарантии записан в договоре.", "Мы даем гарантию на работы, а цену называем после замера.",
                     "Гарантируем чистоту после работ; сроки зависят от объема.", "Мы гарантируем сохранность вещей, какой бы ни была цена услуги.",
                     "Обещаем вернуть деньги при срыве срока.", "Даем гарантию на срок 12 месяцев.", "Гарантируем чистоту, цена зависит от объема.",
                     "Срок называет мастер, а чистоту гарантируем.", "За эту цену мы гарантируем чистоту.", "По цене договора гарантируем чистоту.", "Гарантируем ли мы сроки?",
                     "Не гарантируем сроки.", "Мы не обещаем сроки и цены."):
            with self.subTest(text):
                self.assertEqual(list(ca.banned_promises(text, topics)), [])
        for text, want in (("Гарантируем соблюдение сроков.", ["сроки"]), ("Гарантируем сдать кухню точно в срок.", ["сроки"]),
                           ("Гарантируем качество, сроки и чистоту.", ["сроки"]), ("Обещаем, что цена не вырастет.", ["цены"]),
                           ("Сроки мы гарантируем.", ["сроки"]), ("Даем гарантию на сроки и цены.", ["сроки", "цены"]),
                           ("Не обещаем скидок, но гарантируем сроки.", ["сроки"]), ("Даем гарантию на работы и обещаем цену ниже.", ["цены"]),
                           ("Мы гарантируем вам, что сроки будут соблюдены.", ["сроки"]), ("Гарантируем: срок не сдвинется.", ["сроки"]),
                           ("Срок гарантирован.", ["сроки"]), ("Сроки гарантированы.", ["сроки"]),
                           ("Кухня в гарантированный срок.", ["сроки"])):
            with self.subTest(text):
                self.assertEqual(list(ca.banned_promises(text, topics)), want)

    def test_quoted_common_word_is_still_banned(self):
        for line in ("Не использовать слово «цена»", "Не использовать слово цена", "«цена»"):
            with self.subTest(line):
                self.assertIn("forbidden-phrase", self.check("Узнайте цены.", brief=self.BAN + line + "\n"))

    def test_unparsed_line_is_shown_next_to_parsed(self):
        """Раньше одна разобранная фраза скрывала от проверяющего остальные указания раздела."""
        found = [f.message for f in self.review("Текст.", brief=self.BAN + "«дешево»\nДешево, быстро, качественно\n"
                                                                          "- не сравнивать нас с другими компаниями города\n")
                 if f.code == "forbidden-unparsed"]
        self.assertEqual(len(found), 1)
        self.assertIn("Дешево, быстро, качественно", found[0])
        self.assertIn("не сравнивать нас", found[0])
        self.assertNotIn("«дешево»", found[0])

    def test_post_and_cover_follow_the_same_rule(self):
        self.r.client("acme", self.BAN + "Не обещать сроки\n")
        self.r.art(meta=card(channels="site, tg"))
        self.r.write("2026-12/channels/01-seo-price.tg.md", "---\narticle: 01-seo-price\nchannel: tg\nformat: chek\ncover: lens\n"
                     "cover_text: Гарантируем сроки\n---\nГарантируем сроки работ. {{article_url}}\n")
        found = [f for f in self.r.run() if f.file.endswith(".tg.md")]
        self.assertTrue({"forbidden-phrase", "cover-words"} <= set(codes(found)), found)
        self.assertIn("forbidden-unparsed", codes(found, "review"))

    def test_description_of_a_ban_goes_to_a_person_too(self):
        for line in ("Обещания по срокам", "Сравнения с конкурентами", "Цены не называть", "дешевый и бесплатный", "Обещать излечение"):
            self.assertEqual(ca.ban_rules(self.BAN + line), ([line], [], [line]))
        self.assertEqual(ca.ban_rules(self.BAN + "Слово цена"), (["цена"], [], []))
        self.assertEqual(ca.ban_rules(self.BAN + "Не писать: гарантия, качество"), (["гарантия", "качество"], [], []))
        self.assertEqual(ca.ban_rules(self.BAN + "Не писать цены"), ([], ["цены"], ["Не писать цены"]))

    def test_ban_edges(self):
        rules = lambda text: ca.ban_rules(self.BAN + text)
        self.assertEqual(rules("Не употреблять слово цены"), (["цены"], [], []))
        self.assertEqual(rules("Не упоминать срок"), ([], ["срок"], ["Не упоминать срок"]))
        self.assertEqual(rules("Не писать я, фразы"), ([], [], ["Не писать я, фразы"]))
        self.assertEqual(rules("«сроки»\nНе обещать сроки"), (["сроки"], [], ["Не обещать сроки"]))
        self.assertEqual(rules("Самый «лучший» выбор"), (["лучший"], [], ["Самый «лучший» выбор"]))
        line = "Не использовать обещания роста и сроков"
        self.assertEqual(rules(line), (["обещания роста и сроков"], [], [line]))
        many = [f"Не хвалить нас способом {i}" for i in range(12)]
        for n, tail in ((12, " и еще 2"), (10, "»")):
            shown = [f.message for f in self.review("Текст.", brief=self.BAN + "\n".join(many[:n])) if f.code == "forbidden-unparsed"]
            self.assertTrue(shown[0].endswith(tail), shown)

    def test_no_ban_is_lost_silently(self):
        """Приемка PR 1872: каждое слово раздела доходит до фразы, темы или строки человеку, в любом сочетании."""
        starts = ["Не обещать", "Не писать", "Запрещено обещать", "Нельзя", "Избегать", "Не использовать слова:", "Не называть", "-", "1.", "Просим без", ""]
        bans = ["сроки", "гарантия", "полное излечение", "быстрый результат", "доход", "без боли", "клиентам скидку 50%", "только хорошие отзывы",
                "«ИИ»", "«№1»", "«1С»", "яд", "дешево", "про конкурентов", "слово лучший", "обещания позиций и трафика", "не хвалить себя"]
        joins = [", ", " и ", " или ", " и не ", "; ", ". ", ": ", " "]
        rnd = random.Random(1872)
        for _ in range(3000):
            text = rnd.choice(starts) + " " + "".join(rnd.choice(bans) + rnd.choice(joins) for _ in range(rnd.randint(1, 4)))
            phrases, topics, manual = ca.ban_rules(self.BAN + text)
            kept = {x for some in (*phrases, *topics, *manual) for x in ca.phrase_stems(some)}
            self.assertLessEqual(set(ca.phrase_stems(text)) - ca._ORDER_STEMS - {"1"}, kept, text)

    def test_short_and_joined_bans(self):
        for line, text in (("Не использовать «топ», «№1»", "Мы № 1 в городе."), ("Не использовать «ИИ», «нейросеть»", "Пишет ИИ."),
                           ("Не называть «1С», «Битрикс»", "Настроим 1С."), ("Нельзя писать «яд»", "Это яд."),
                           ("Запрещено обещать полное излечение и быстрый результат", "Быстрый результат за неделю."),
                           ("Не обещать без боли, без операции, полное излечение", "Лечение без боли."),
                           ("Не обещать клиентам скидку 50%, полное излечение", "Клиентам скидка 50%."),
                           ("Запрещено обещать первое место и «топ»", "Ваш сайт займет первое место.")):
            with self.subTest(line):
                self.assertIn("forbidden-phrase", self.check(text, brief=self.BAN + line))
        self.assertNotIn("forbidden-phrase", self.check("Шаг 1 из трех.", brief=self.BAN + "Не использовать «№1»"))
        self.assertNotIn("forbidden-phrase", self.check("Писать можно и так.", brief=self.BAN + "Нельзя писать «яд»"))
        for line in ("Не обещать доход и отсутствие риска", "Запрещено обещать доход и отсутствие риска", "Просим без слова «лучший»"):
            self.assertEqual(ca.ban_rules(self.BAN + line)[2], [line])

    def test_rows_edges(self):
        self.assertEqual(ca.without_rows("Шаг 12 и строка 3."), "Шаг 12 и строка 3.")  # таблицы нет
        table = "| 1 | а |\n| б | в |\n| 2 | г |\nТекст\n| 1 | д |\n| 40 | ж |"  # вторая таблица считается с начала
        self.assertEqual(ca.without_rows(table), "|  | а |\n| б | в |\n|  | г |\nТекст\n|  | д |\n| 40 | ж |")
        title = "Сколько стоит продвижение сайта: из чего цена и как считать"
        self.check("Текст.", meta=card(title=title))
        self.assertNotIn("number", codes(self.r.run(), "review"))  # чисел нет, строки тоже
        self.assertEqual(sorted(["дата:2026-12-01", "160", "9.5"], key=ca._num_key), ["9.5", "160", "дата:2026-12-01"])

    def test_answer_no_bans_nothing(self):
        for line in ("Нет", "Нет.", "ничего", "Пока нет", "Не знаю"):
            self.assertEqual(ca.ban_rules(self.BAN + line), ([], [], []), line)

    def test_report_name_is_not_a_reference(self):
        for text in ("Откройте отчет «Статистика запросов».", "По умолчанию статистика учитывает роботов.",
                     "Это наблюдение, а не статистика: ответ меняется."):
            with self.subTest(text):
                self.assertNotIn("no-source-phrase", [f.code for f in self.review(text)])
        for text in ("По статистике спрос растет.", "По данным мировой статистики спрос растет.", "Статистика показывает рост.",
                     "Согласно официальной статистике спрос растет.", "По нашей внутренней статистике спрос растет.",
                     "Как показывает статистика, спрос растет."):
            with self.subTest(text):
                self.assertIn("no-source-phrase", [f.code for f in self.review(text)])

    def test_numbers_are_one_line_with_places(self):
        rows = "| № | Шаг |\n|---|---|\n" + "".join(f"| {i} | шаг |\n" for i in range(1, 13))
        said = " ".join(f.message for f in self.review(rows + "\nСравните строки 11 и 12.") if f.code == "number")
        self.assertNotRegex(said, r"\b1[12]\b")
        found = [f.message for f in self.review("| Писем | Ответов |\n|---|---|\n| 160 | много |\n") if f.code == "number"]
        shown = " ".join(f.message for f in self.review(rows + "\nГарантия 12 лет, опыт 11 лет.") if f.code == "number")
        self.assertIn("11 (строка", shown)  # числа рядом с таблицей остаются числами
        self.assertIn("12 (строка", shown)
        self.assertEqual(ca.without_rows("| 160 | много |\n| 45 | мало |"), "| 160 | много |\n| 45 | мало |")
        self.assertIn("160 (строка", found[0])  # первый столбец не по порядку: это сведения, а не номер строки
        found = [f.message for f in self.review("Из 160 писем ответили 45.\n\nЕще 12 писем вернулись.") if f.code == "number"]
        self.assertEqual(len(found), 1)
        self.assertNotIn("и еще", found[0])
        line = 1 + next(i for i, x in enumerate((self.r.content / "acme/2026-12/01-seo-price.md").read_text().splitlines()) if "160" in x)
        for want in (f"12 (строка {line + 2})", f"45 (строка {line})", f"160 (строка {line})"):
            self.assertIn(want, found[0])

    def test_long_list_of_numbers_is_cut(self):
        text = "Ряд " + " ".join(str(i) for i in range(3000, 3000 + ca.MAX_NUMBERS + 50)) + "."
        found = [f.message for f in self.review(text) if f.code == "number"]
        self.assertEqual(found[0].count("(строка"), ca.MAX_NUMBERS)
        self.assertIn(" и еще 51.", found[0])  # 50 и год из title

    def test_refusal_to_guarantee_is_not_a_promise(self):
        for text in ("Место в выдаче гарантировать нельзя.", "Гарантировать, что сервис назовет компанию, невозможно."):
            with self.subTest(text):
                self.assertNotIn("promise-word", [f.code for f in self.review(text)])
        for text in ("Гарантировать место можно.", "Гарантировать легко, но отказаться нельзя.", "Первое место в выдаче нельзя купить.",
                     "Готовы гарантировать рост продаж, отказать нельзя."):
            with self.subTest(text):
                self.assertIn("promise-word", [f.code for f in self.review(text)])

    def test_services_without_sources(self):
        lines = [f"Отчет {i} в Яндекс Вебмастере показывает страницы." for i in range(3)]
        self.assertNotIn("service-source", [f.code for f in self.review("\n\n".join(lines[:2]))])
        text = "\n\n".join(lines)
        self.assertIn("service-source", [f.code for f in self.review(text)])
        self.assertIn("service-source", [f.code for f in self.review(text + "\n\n## Источники, которые стоит проверить\n\nТекст.")])
        src = "\n\n## Источники\n- [Справка](https://yandex.ru/support), проверено 01.12.2026"
        self.assertNotIn("service-source", [f.code for f in self.review(text + src)])

    def test_example_address_is_not_an_external_link(self):
        self.assertNotIn("external-link", [f.code for f in self.review("Строка https://example.com/sitemap.xml в файле.")])
        self.assertIn("external-link", [f.code for f in self.review("Адрес https://example.com.ru/a в тексте.")])


class ArticleMediaChecks(Base):
    """Картинки статьи (Issue #806): те же правила, что у импорта на сервере (app/echo_api/publishing/media.py)."""

    STEM = "01-seo-price"
    ALT = "Таблица состава работ по этапам продвижения"

    def png(self, color=(200, 30, 30)):
        import io

        from PIL import Image

        buf = io.BytesIO()
        Image.new("RGB", (800, 600), color).save(buf, "PNG")
        return buf.getvalue()

    def put(self, name, data=None):
        d = self.r.content / "acme" / "2026-12" / f"{self.STEM}.media"
        d.mkdir(parents=True, exist_ok=True)
        (d / name).write_bytes(data or self.png())

    def art(self, line=None, **meta):
        line = line if line is not None else f"![{self.ALT}]({self.STEM}.media/schema.png)\n"
        self.r.art(meta=card(**meta), body=GOOD_BODY + "\n" + line)

    def test_article_with_image_passes(self):
        self.put("schema.png")
        self.art()
        f = self.r.run()
        self.assertEqual(codes(f), [], f)

    def test_cover_and_image_pass(self):
        self.put("schema.png")
        self.put("hero.png", self.png((1, 2, 3)))
        self.art(cover="hero.png", cover_alt="Рабочий стол специалиста с отчетом")
        self.assertEqual(codes(self.r.run()), [])

    def test_missing_short_alt_external_and_unused(self):
        self.put("schema.png")
        self.art(line=f"![abc]({self.STEM}.media/schema.png)\n")
        self.assertEqual(codes(self.r.run()), ["media-alt"])
        self.art(line=f"![{self.ALT}](https://example.com/x.png)\n")
        self.assertEqual(codes(self.r.run()), ["media-ref"])
        self.art(line="")
        self.assertEqual(codes(self.r.run()), ["media-unused"])

    def test_bad_file_is_error_without_file_content(self):
        self.put("schema.png", b"not a picture")
        self.art()
        f = [x for x in self.r.run() if x.level == "error"]
        self.assertEqual([x.code for x in f], ["media-format"])
        self.assertNotIn("not a picture", f[0].message)

    def test_cover_needs_both_fields(self):
        self.put("schema.png")
        self.put("hero.png", self.png((1, 2, 3)))
        self.art(cover="hero.png")
        self.assertEqual(codes(self.r.run()), ["media-cover"])

    def test_orphan_media_directory(self):
        self.r.art()
        self.put("schema.png")
        (self.r.content / "acme" / "2026-12" / "02-x.media").mkdir()
        (self.r.content / "acme" / "2026-12" / "02-x.media" / "a.png").write_bytes(self.png())
        self.assertIn("media-orphan", codes(self.r.run()))

    def test_nested_directory_change_rechecks_article(self):
        rel = f"content/acme/2026-12/{self.STEM}.media/sub/x.png"
        self.assertEqual(ca.media_articles({rel}), {f"content/acme/2026-12/{self.STEM}.md"})

    def test_deleted_article_with_remaining_media_directory_is_orphan(self):
        self.put("schema.png")
        md = self.r.content / "acme" / "2026-12" / f"{self.STEM}.md"      # статьи нет, в изменениях PR только ее удаление
        f = self.r.run(changed={str(md)})
        self.assertIn("media-orphan", codes(f))

    def test_longest_name_and_invisible_alt(self):
        name = "a" * 60 + ".png"
        self.put(name)
        self.art(line=f"![{self.ALT}]({self.STEM}.media/{name})\n")
        self.assertEqual(codes(self.r.run()), [])
        self.art(line=f"![\u200b\u200b\u200b\u200b\u200b\u200b]({self.STEM}.media/{name})\n")
        self.assertEqual(codes(self.r.run()), ["media-alt"])

    def test_article_without_images_does_not_need_pillow(self):
        self.r.art()
        saved = ca._MEDIA_FILE
        ca._MEDIA_FILE = Path("/nonexistent/media.py")
        ca._MEDIA_MODULE = None
        try:
            self.assertEqual(codes(self.r.run()), [])
        finally:
            ca._MEDIA_FILE = saved

    def test_changed_picture_rechecks_untouched_article(self):
        self.put("schema.png")
        self.art()
        rel = f"content/acme/2026-12/{self.STEM}.media/schema.png"
        self.assertEqual(ca.media_articles({rel, "content/acme/brief-public.md"}), {f"content/acme/2026-12/{self.STEM}.md"})
        (self.r.content / "acme" / "2026-12" / f"{self.STEM}.media" / "schema.png").write_bytes(b"broken")
        f = self.r.run(changed={f"{self.r.content.name}/acme/2026-12/{self.STEM}.media/schema.png"}, repo=self.r.content.parent)
        self.assertEqual(codes(f), ["media-format"])


class ManyArticles(Base):
    """Полная проверка растет вместе с числом статей, а не квадратом (Issue #650): считаем обращения, а не секунды."""

    def fill(self, n, seed=5):
        """n статей с постами, план и страницы сайта; тексты частью списаны друг у друга, запросы из десятка слов."""
        rnd = random.Random(seed)
        vocab = "ремонт ремонта котел котла заем заему кухня кухни окна дверь шкаф смета гарантия цена москва".split()
        names = [f"s{i}" for i in range(n)]
        queries = [" ".join(rnd.sample(vocab, rnd.randint(1, 4))) for _ in range(3 * n)]
        parts = [words(i, 25) for i in range(3)] + [""]
        for i in range(n):
            decision = rnd.choice(["новая", "новая", f"обновление {rnd.choice(names)}", "обновление https://acme.example/s1/"])
            self.r.art(f"{i:02d}-{names[i]}.md", card(primary_query=queries[i], decision=decision),
                       body=rnd.choice(parts) + "\n\n" + words(100 + i, rnd.choice([0, 8, 60, 150])) + "\n[a](https://acme.example/s1/)\n")
            self.r.write(f"2026-12/channels/{i:02d}-{names[i]}.tg.md", article(
                {"channel": "tg", "article": f"{i:02d}-{names[i]}", "format": "chek"}, words(i, 40) + " {{article_url}}\n"))
        self.r.write("plan.tsv", "".join(f"{rnd.choice(names)}\t{q}\n" for q in queries[n:2 * n]))
        self.r.write("site-pages.tsv", "".join(
            f"https://acme.example/{name}/\t{q}\t{q} {rnd.choice(vocab)}\n" for name, q in zip(names, queries[2 * n:], strict=True)))

    def pairs(self, c, cfg):
        """Прямое сравнение каждой статьи с каждой, каждой темой плана и страницей: чем должен кончиться быстрый путь."""
        out = []
        texts = {a.rel: ca.shingles(ca.body_without_sources(a.body), 5) for a in c.articles}
        for a in c.articles:
            target = a.meta["decision"].removeprefix("обновление ") if a.meta["decision"] != "новая" else None
            rivals = [(o.meta["primary_query"], {ca.article_slug(o), o.path.stem}) for o in c.articles if o is not a]
            rivals += [(q, {slug}) for slug, q in c.plan if slug != ca.article_slug(a)]
            rivals += [(q, {u, u.rstrip("/").rsplit("/", 1)[-1]}) for u, title, h1 in c.site_pages for q in (title, h1)]
            mine = ca.query_stemset(a.meta["primary_query"], cfg)
            for q, names in rivals:
                other = ca.query_stemset(q, cfg)
                if target not in names and mine and other:
                    if mine == other:
                        out.append((a.rel, "query-conflict"))
                    elif ca.jaccard(mine, other) >= 0.6:
                        out.append((a.rel, "query-similar"))
            for o in c.articles:
                x, y = texts[a.rel], texts[o.rel]
                if o is not a and target not in (ca.article_slug(o), o.path.stem) and x and y:
                    sim = len(x & y) / min(len(x), len(y))
                    out += [(a.rel, "text-duplicate")] * (sim >= 0.25) + [(a.rel, "text-similar")] * (0.1 <= sim < 0.25)
        return Counter(out)

    def test_same_findings_as_comparing_every_pair(self):
        met = Counter()
        for seed in range(6):
            with self.subTest(seed=seed):
                self.setUp()
                self.fill(14, seed)
                c = ca.load_client(self.r.content / "acme", [])
                want = self.pairs(c, ca.DEFAULTS)
                got = Counter((f.file, f.code) for f in self.r.run() if f.code.startswith(("query-", "text-")))
                self.assertEqual({(ca.rel_path(self.r.content / "acme" / "2026-12" / Path(rel).name), code): n
                                  for (rel, code), n in want.items()}, dict(got))
                met.update(code for _, code in want)
        self.assertEqual(set(met), {"query-conflict", "query-similar", "text-duplicate", "text-similar"})  # случай не пустой

    def test_each_text_page_and_brief_is_read_once(self):
        self.fill(12)
        real, brief = ca.money_values, (self.r.content / "acme" / "brief-public.md").read_text(encoding="utf-8")
        seen = []
        with mock.patch.object(ca, "shingles", side_effect=ca.shingles) as cut, \
                mock.patch.object(ca, "page_key", side_effect=ca.page_key) as pages, \
                mock.patch.object(ca, "money_values", side_effect=lambda text: seen.append(text) or real(text)):
            self.r.run()
        self.assertEqual(pages.call_count, 12 + 12)  # страницы сайта один раз и по одной ссылке в каждой статье
        self.assertEqual(cut.call_count, 12)
        self.assertEqual(sum(brief in text for text in seen), 1)

    def test_queries_with_one_common_word_are_not_compared(self):
        for i in range(12):
            self.r.art(f"{i:02d}-s{i}.md", card(primary_query=f"кухня left{i} right{i}"), body=words(i, 80) + "\n")
        with mock.patch.object(ca, "jaccard", side_effect=ca.jaccard) as same:
            self.r.run()
        self.assertEqual(same.call_count, 0)

    def test_any_similarity_threshold_finds_the_same_pairs(self):
        """Отбор по редким основам не теряет пару ни при каком пороге, и ровно на пороге тоже."""
        self.fill(14)
        c = ca.load_client(self.r.content / "acme", [])
        for thr in [n / d for d in range(1, 8) for n in range(1, d + 1)] + [0.6, 0.7, 1.5]:
            near = ca.Near(c, {**ca.DEFAULTS, "query": {**ca.DEFAULTS["query"], "similarity_review": thr}})
            rows = near._queries[0]
            for a in c.articles:
                mine = ca.query_stemset(a.meta["primary_query"], ca.DEFAULTS)
                want = [r[1] for r in rows[:14] if r[2] and (r[2] == mine or ca.jaccard(mine, r[2]) >= thr) and a.path.stem not in r[3]]
                got = [q for label, q, o in near.queries_like(a, "", mine, None)
                       if label.startswith("статья") and (o == mine or ca.jaccard(mine, o) >= thr)]
                self.assertEqual(got, want, (thr, a.rel))

    def test_text_shared_by_all_articles_counts_for_each_pair(self):
        """Общий для всех абзац складывается с тем, что две статьи делят только между собой."""
        common, pair = words(1, 20), words(2, 20)
        for i in range(5):
            self.r.art(f"{i:02d}-s{i}.md", card(primary_query=words(500 + i, 3)),
                       body="\n\n".join([common, pair if i < 2 else words(30 + i, 20), words(60 + i, 80)]) + "\n")
        f = self.r.run()
        self.assertEqual([x.file.split("/")[-1] for x in f if x.code == "text-duplicate"], ["00-s0.md", "01-s1.md"])
        self.assertEqual(sum(x.code == "text-similar" for x in f), 5 * 4 - 2)

    def test_same_slug_in_two_months_conflicts_and_each_post_finds_its_own_article(self):
        for month in ("2026-11", "2026-12"):
            self.r.write(f"{month}/01-s.md", article(card(slug="odin", title=f"{month} " + TITLE), GOOD_BODY))
        self.r.write("2026-12/channels/02-t.tg.md", article({"channel": "tg", "article": "02-t", "format": "chek"}, "{{article_url}}"))
        self.r.write("2026-11/02-t.md", article(card(primary_query="другое"), "Текст.\n"))
        f = self.r.run()
        self.assertEqual(sum(x.code == "query-conflict" for x in f), 2, ca.report(f))
        self.assertEqual([x.file.split("acme/")[1] for x in f if x.code == "variant-article"], ["2026-12/channels/02-t.tg.md"])

    def test_update_may_name_a_page_or_a_plan_topic(self):
        self.r.write("site-pages.tsv", "https://acme.example/uslugi/seo/\tДругое\tДругое\n")
        self.r.write("plan.tsv", "tema\tеще одно\n")
        for target, known in (("seo", True), ("https://acme.example/uslugi/seo/", True), ("tema", True), ("uslugi", False)):
            self.r.art(meta=card(decision=f"обновление {target}"))
            self.assertEqual("update-target" not in codes(self.r.run()), known, target)

    def test_cover_is_compared_with_two_previous_posts(self):
        scenes = ["lens", "truck", "lock", "lens", "lock"]
        for i, scene in enumerate(scenes):
            self.r.art(f"{i:02d}-s{i}.md", card(date=f"2026-12-{10 + i}"))
            self.r.write(f"2026-12/channels/{i:02d}-s{i}.tg.md", article(
                {"channel": "tg", "article": f"{i:02d}-s{i}", "format": "chek", "cover": scene, "cover_text": "Кому верить?"}, "{{article_url}}"))
        self.assertEqual([Path(x.file).name for x in self.r.run() if x.code == "cover-repeat"], ["04-s4.tg.md"])


if __name__ == "__main__":
    unittest.main()
