import contextlib
import datetime as dt
import io
import tempfile
import unittest
from pathlib import Path

import article_facts as af

TODAY = dt.date(2026, 12, 28)
BRIEF = "# Облачный бриф\n\n## Компания\n\nВектор, сервис учета заявок.\n\n## Услуги и товары\n\n1. Настройка учета заявок с сайта.\n"
URL = "https://support.google.com/webmasters/answer/1"
ARTICLE = """---
title: Как проверить страницу сайта в поиске
description: Порядок проверки.
---
Начните с одной страницы. В Google Search Console инструмент проверки URL показывает состояние страницы в индексе.

| Где смотреть | Что записать |
|---|---|
| Яндекс Вебмастер | Дату проверки страницы |

Настройку учета заявок с сайта выполняет Вектор.

## Источники

- [Справка Google](https://support.google.com/webmasters/answer/1), проверено 28.12.2026
"""
FACTS = "\n".join([
    f"инструмент проверки URL показывает состояние страницы\t{URL}\tпоказывает состояние URL в индексе\t28.12.2026",
    "| Яндекс Вебмастер | Дату проверки страницы |\tсовет\t-\t-",
    "Настройку учета заявок с сайта\tбриф\tНастройка учета заявок\t-"])


def today():
    return (dt.datetime.now(dt.UTC) + dt.timedelta(hours=3)).strftime("%d.%m.%Y")


class Facts(unittest.TestCase):
    def codes(self, facts=FACTS, article=ARTICLE, brief=BRIEF):
        return [b.split(":")[0] for b in af.check(article, brief, facts, TODAY)[0]]

    def test_good_table_gives_lines_without_text(self):
        bad, rows = af.check(ARTICLE, BRIEF, FACTS, TODAY)
        self.assertEqual(bad, [])
        line = af.summary(rows)
        self.assertEqual(line, f"Опоры (строка статьи: источник). 5: {URL} (28.12.2026); 11: бриф, строка 9; без утверждений (совет, название): 9.")

    def test_each_sentence_about_service_or_company_needs_support(self):
        self.assertEqual(self.codes(""), ["uncovered"] * 3 + ["source_unused"])
        bad, _rows = af.check(ARTICLE, BRIEF, "", TODAY)
        self.assertEqual([b.split()[2] for b in bad[:3]], ["5", "9", "11"])

    def test_support_of_one_sentence_does_not_cover_next(self):
        article = ARTICLE.replace("в индексе.", "в индексе. Google обновляет отчет каждый день.")
        self.assertEqual(self.codes(article=article), ["uncovered"])

    def test_quote_must_be_in_article_and_brief(self):
        self.assertIn("quote_missing", self.codes(FACTS.replace("показывает состояние страницы", "скрывает состояние страницы")))
        self.assertIn("quote_missing", self.codes(FACTS.replace("| Яндекс Вебмастер | Дату проверки страницы |", "Яндекс Вебмастер | Дату")))
        self.assertEqual(self.codes(FACTS.replace("\tНастройка учета заявок", "\tНастройка учета под ключ")), ["brief_missing", "uncovered"])

    def test_source_needs_words_and_fresh_date(self):
        for date in ("27.11.2026", "31.02.2026", "2026-12-28", "", "30.12.2026"):
            with self.subTest(date=date):
                self.assertEqual(self.codes(FACTS.replace("28.12.2026", date)), ["bad_date", "uncovered", "source_unused"])
        self.assertEqual(self.codes(FACTS.replace("показывает состояние URL в индексе", "-")), ["no_support", "uncovered", "source_unused"])

    def test_missing_in_sources_is_shown_to_reviewer(self):
        bad, rows = af.check(ARTICLE.replace("(https://support", "(https://other"), BRIEF, FACTS, TODAY)
        self.assertEqual([b.split(":")[0] for b in bad], ["source_unused"])
        self.assertIn("нет в «Источниках»", af.summary(rows))

    def test_bad_rows(self):
        self.assertEqual(self.codes(FACTS + "\nодна колонка"), ["bad_row"])
        self.assertEqual(self.codes(FACTS + "\nНачните с одной страницы\thttp://x.example\tслова из справки\t28.12.2026"), ["bad_support"])

    def test_company_name(self):
        for head, yes, no in (("Echo AI — российский сервис", "в Echo AI", "эхо"), ("ООО «Ромашка» шьет шторы", "у «Ромашки»", "ромашки"),
                              ("Лида, сервис поиска", "в Лиде", "стоимость лида"),
                              ("Лида помогает продавцам", "Лидой", "лидов"), ("**Вектор**: сервис", "у Вектора", "вектор")):
            with self.subTest(head=head):
                rx = af.company(f"## Компания\n\n{head}\n")
                self.assertTrue(rx.search(yes))
                self.assertFalse(rx.search(no))
        for head in ("Наша компания, основанная давно", "", "делаем мебель", "Магазин продает шторы", "IT-компания, основанная давно", "Делаем «под ключ» мебель"):
            self.assertIsNone(af.company(f"## Компания\n\n{head}\n"), head)

    def test_plain_row_covers_only_its_own_sentence(self):
        article = "Откройте Вебмастер. В Вебмастере предел пять адресов. Откройте Вебмастер."
        self.assertEqual(self.codes("Откройте Вебмастер\tсовет\t-\t-", article), ["uncovered"] * 2)
        two = "Откройте Вебмастер\tсовет\t-\t-\nОткройте Вебмастер.\tназвание\t-\t-"
        self.assertEqual(self.codes(two, article), ["uncovered"])
        self.assertEqual(self.codes("предел пять адресов\tсовет\t-\t-", article), ["quote_missing"] + ["uncovered"] * 3)

    def test_card_heading_and_description(self):
        article = "---\ntitle: Google и сайт\ndescription: Что показывает Google.\ncloser: Google\n---\n## Google\n\nТекст.\n"
        self.assertEqual([b.split(",")[0] for b in af.check(article, BRIEF, "", TODAY)[0]], ["uncovered: строка 3 статьи"])
        self.assertEqual(self.codes("", "Google показывает адреса."), ["uncovered"])  # карточки нет: это текст

    def test_bare_url_and_brackets(self):
        for url in ("https://help.example/a", "https://help.example/a_(b)"):
            for line in (f"- Справка: {url}, проверено 28.12.2026", f"- [Справка]({url}), проверено"):
                self.assertEqual(af.source_urls(f"т\n## Источники\n\n{line}\n"), {url}, line)
        self.assertEqual(af.source_urls("текст https://help.example/a"), set())

    def test_command(self):
        with tempfile.TemporaryDirectory() as tmp:
            args = []
            for name, text in (("article", ARTICLE), ("brief", BRIEF), ("facts", FACTS.replace("28.12.2026", today()))):
                path = Path(tmp) / name
                path.write_text(text, encoding="utf-8")
                args += [f"--{name}", str(path)]
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                self.assertEqual(af.main(args), 0)
                Path(tmp, "facts").write_text("", encoding="utf-8")
                Path(tmp, "brief").write_text("# Бриф", encoding="utf-8")
                self.assertEqual(af.main(args), 1)
            lines = out.getvalue().splitlines()
            self.assertTrue(lines[0].startswith("Опоры"))
            self.assertIn("не распознано", lines[1])
            self.assertTrue(lines[2].startswith("uncovered"))

    def test_section_about_sources_is_not_the_list_of_sources(self):
        """Раздел «Источники, которые ...» посреди статьи раньше обрывал разбор: ошибку в нем автор не проверял (Issue #97)."""
        article = ARTICLE.replace("Настройку учета", "## Источники, которые можно проверить\n\nВ Google отчет виден всем.\n\nНастройку учета")
        self.assertIn("В Google отчет виден всем.", [s for _n, s in af.sentences(article)])
        self.assertEqual(self.codes(article=article), ["uncovered"])
        self.assertEqual(af.source_urls(article), {URL})

    def test_code_and_sources_are_not_sentences(self):
        article = ARTICLE.replace("## Источники", "```\nGoogle\n```\n\n## Источники")
        self.assertEqual(self.codes(article=article), [])


if __name__ == "__main__":
    unittest.main()
