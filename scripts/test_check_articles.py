import contextlib
import datetime as dt
import io
import random
import tempfile
import unittest
from pathlib import Path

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

    def test_between_thresholds_goes_to_review(self):
        base = GOOD_BODY.split(" ")
        part = " ".join(base[: int(len(base) * 0.35)]) + " " + words(44, 90)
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
        self.r.art(body=GOOD_BODY + "\nИсследования показывают рост. Эксперты считают иначе. Статистика есть.\n")
        f = self.r.run()
        self.assertEqual(codes(f), [])
        self.assertEqual(codes(f, "review").count("no-source-phrase"), 3)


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

    def variant(self, body=VARIANT_TG, article="01-seo-price", channel="tg", name=None):
        meta = f"---\narticle: {article}\nchannel: {channel}\n---\n"
        return self.r.write(f"2026-12/channels/{name or article + '.' + channel}.md", meta + body)

    def test_missing_variant_blocks(self):
        self.assertIn("variant-missing", codes(self.r.run()))

    def test_good_variant_passes(self):
        self.variant()
        f = self.r.run()
        self.assertEqual(codes(f), [], f)

    def test_orphan_variant_blocks(self):
        self.r.art(meta=card())  # channels по умолчанию: только site
        self.variant()
        self.assertIn("variant-orphan", codes(self.r.run()))

    def test_wrong_article_blocks(self):
        self.variant(article="99-nope", name="01-seo-price.tg")
        self.assertIn("variant-article", codes(self.r.run()))

    def test_url_label_exactly_one_and_no_other_addresses(self):
        for body in [VARIANT_TG.replace("{{article_url}}", ""), VARIANT_TG + "{{article_url}}",
                     VARIANT_TG + "https://acme.example/x", VARIANT_TG + "t.me/acme", VARIANT_TG + "acme.example/x", VARIANT_TG + "www.acme.example"]:
            self.variant(body)
            self.assertIn("variant-url", codes(self.r.run()), body[-30:])

    def test_length_limits(self):
        self.variant("**Короткий анонс**\n\nЧитать: {{article_url}}\n")
        self.assertIn("variant-length", codes(self.r.run()))
        self.variant(VARIANT_TG + ("Слово " * 200))
        self.assertIn("variant-length", codes(self.r.run()))

    def test_price_buy_call_hashtags_numbers(self):
        self.variant(VARIANT_TG + "\nЦена 7 500 руб. Закажите сейчас. Купить можно. Выросло на 99%. #a #b #c #d\n")
        c = codes(self.r.run())
        for want in ["variant-price", "variant-buy", "variant-number", "variant-hashtags"]:
            self.assertIn(want, c)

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
        self.assertEqual(cfg["shingles"]["attention"], 0.25)
        self.assertEqual(cfg["shingles"]["block"], 0.5)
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
        return self.r.run(changed={str(p) for p in paths}, today=today)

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
        tg = self.r.write("2026-12/channels/01-seo-price.tg.md", "---\narticle: 01-seo-price\nchannel: tg\n---\n" + VARIANT_TG)
        self.assertEqual(codes(self.r.run()), [])
        brief = self.r.write("brief-public.md", BRIEF.replace("domain: acme.example", "domain: " + "a" * 1500 + ".example"))
        self.assertIn("variant-length", codes(self.run_changed(brief)))
        self.assertTrue(tg.exists())

    def test_released_article_variant_goes_to_refresh_list(self):
        self.art.write_text(article(card(channels="site, tg", status="published", date="2026-12-01"), self.PRICE_BODY), encoding="utf-8")
        self.r.write("2026-12/channels/01-seo-price.tg.md", "---\narticle: 01-seo-price\nchannel: tg\n---\n" + VARIANT_TG)
        brief = self.r.write("brief-public.md", BRIEF.replace("domain: acme.example", "domain: " + "a" * 1500 + ".example"))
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
        tg = self.r.write("2026-12/channels/01-seo-price.tg.md", "---\narticle: 01-seo-price\nchannel: tg\n---\n" + VARIANT_TG)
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


if __name__ == "__main__":
    unittest.main()
