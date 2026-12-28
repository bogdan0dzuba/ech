"""Источник ценности темы (Issue #1827, topic_value.py). Компания вымышлена, сети нет."""
import unittest

import check_articles as ca
import topic_value as tv

BRIEF = """# Облачный бриф

domain: kuhni-primer.ru

## Компания

Кухни на заказ для B2B и частных лиц. Работаем с 2011 года в одном цехе.

## Услуги и товары

1. Изготовление кухонь по замеру.
2. Доставка за 3 рабочих дня.

## Цены

- Доставка по городу: 1 500 руб за рейс.

## Опыт компании

Перенесли кухню в комнату без вытяжки, поставили «Бриз» с фильтром. Замер занимает два рабочих дня.

## Цель

Получать 40 заявок в месяц.

## Факты и ограничения

Не обещать скидку 20 процентов на фасады. Гарантия на петли пять лет. Использовать только проверенные сроки поставки.
"""
DATA = "Данные компании: «замер занимает два рабочих дня»; таблица сроков до установки"
CALC = "Свой расчет: «доставка по городу: 1 500 руб за рейс»; доставка кухни по частям"
CASE = "Разбор случая: «перенесли кухню в комнату без вытяжки»; порядок решений и причины"
GENERAL = "Общая тема: чек-лист подготовки стены к замеру"


def words(text):
    return ca.word_stems([t for t in ca.tokens(text) if t not in ca.STOP_WORDS])


class TopicValue(unittest.TestCase):
    def why(self, *assets, brief=BRIEF):
        return tv.problems(list(assets), brief)

    def test_every_source_passes_with_words_from_brief(self):
        self.assertEqual(self.why(DATA, CALC, CASE, GENERAL), [])
        self.assertEqual(self.why("данные компании: «Замер занимает два рабочих дня.» таблица сроков"), [])
        self.assertEqual(self.why("Свой расчёт: «1 500 руб за рейс»; доставка кухни по частям"), [])
        # кавычки внутри слов брифа в asset не пишут, сравнению они не мешают
        self.assertEqual(self.why("Данные компании: «поставили Бриз с фильтром»; что проверить без вытяжки"), [])
        # строка с числом годится и из разделов о компании и услугах
        self.assertEqual(self.why("Данные компании: «работаем с 2011 года»; что изменилось в фасадах",
                                  "Данные компании: «доставка за 3 рабочих дня»; график до установки"), [])

    def test_refusals(self):
        for asset, word in (
                ("таблица размеров модулей", "не назван"),
                ("Опыт рынка: «замер занимает два рабочих дня»; таблица сроков", "не назван"),
                ("Данные компании: таблица сроков до установки", "нет слов брифа"),
                ("Данные компании: «рабочих дня»; таблица сроков до установки", "нет слов брифа"),
                ("Данные компании: «замер занимает три рабочих дня»; таблица сроков", "нет в разделах"),
                ("Данные компании: «изготовление кухонь по замеру»; таблица сроков", "нет в разделах"),  # название услуги
                ("Данные компании: «получать 40 заявок в месяц»; таблица сроков", "нет в разделах"),  # цель, а не сведения
                ("Данные компании: «обещать скидку 20 процентов на фасады»; таблица скидок", "нет в разделах"),  # запрет автору
                ("Данные компании: «кухни на заказ для B2B»; таблица отличий", "нет в разделах"),  # цифра в B2B не число
                ("Данные компании: «только проверенные сроки поставки»; таблица сроков", "нет в разделах"),
                ("Свой расчет: «гарантия на петли пять лет»; сколько стоит ремонт", "нужно число"),
                ("Данные компании: «замер занимает два рабочих дня»; сроки", "не сказано"),
                ("Общая тема: список", "не сказано")):
            found = self.why(asset)
            self.assertEqual([i for i, _ in found], [0], asset)
            self.assertIn(word, found[0][1], asset)

    def test_limits(self):
        general = ["Общая тема: чек-лист номер %d для кухни" % i for i in range(tv.GENERAL_MAX + 1)]
        self.assertEqual(self.why(*general[:-1]), [])
        self.assertEqual([i for i, _ in self.why(*general)], [tv.GENERAL_MAX])
        # кусок тех же слов это те же слова
        same = [DATA] * (tv.QUOTE_TOPICS - 1) + ["Данные компании: «занимает два рабочих дня»; кто открывает дверь"]
        self.assertEqual(self.why(*same, CASE), [])
        self.assertEqual([i for i, _ in self.why(*same, CASE, DATA)], [tv.QUOTE_TOPICS + 1])
        # после сверки с брифом пределы считаются и без него
        self.assertEqual([i for i, _ in self.why(*general, *same, DATA, brief=None)],
                         [tv.GENERAL_MAX, len(general) + tv.QUOTE_TOPICS])

    def test_empty_brief_leaves_only_general(self):
        self.assertEqual([i for i, _ in self.why(DATA, CALC, CASE, GENERAL, brief="## Компания\n\nКухни\n")], [0, 1, 2])

    def test_counts_and_task(self):
        self.assertEqual(tv.counts([DATA, GENERAL, GENERAL, "таблица"]), {"Данные компании": 1, "Общая тема": 2, "не назван": 1})
        self.assertIn("«доставка по городу: 1 500 руб за рейс»", tv.task(CALC))
        self.assertIn("формулу", tv.task(CALC))
        for asset in (GENERAL, "таблица размеров модулей", "Данные компании: таблица"):
            self.assertEqual(tv.task(asset), "", asset)

    def test_missing_in_article(self):
        for asset, text, gone in (
                (CALC, "Рейс доставки по городу стоит 1500 руб.", False),
                (CALC, "Рейс доставки по городу стоит 1 500 руб.", False),
                (CALC, "Рейс доставки по городу стоит 2 500 руб.", True),
                (DATA, "На замер уходит два рабочих дня.", False),
                (DATA, "Подготовьте стену и проверьте розетки.", True),
                (GENERAL, "Подготовьте стену.", False),
                ("таблица размеров модулей", "Подготовьте стену.", False)):
            self.assertEqual(tv.missing(asset, text, words), gone, text)


if __name__ == "__main__":
    unittest.main()
