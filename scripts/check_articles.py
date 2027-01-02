#!/usr/bin/env python3
"""Проверка карточек статей и допуска к публикации (Issue #94, решения 33-36).

Спецификация: docs/CONTENT-QUALITY.md, разделы 3, 4, 8 и 14.4. Без моделей и без сети.
Зависимость: snowballstemmer (стемминг русского, scripts/requirements-articles.txt).

Раскладка (на клиента `content/<клиент>/`):
  <ГГГГ-ММ>/NN-slug.md              статья (front matter «ключ: значение»)
  <ГГГГ-ММ>/channels/NN-slug.<код>.md  вариант под канал (раздел 14)
  brief*.md, prices*.{md,txt,tsv}   облачный бриф и файлы цен (источник цен и чисел)
  plan.tsv                          темы плана: slug<TAB>primary_query (строки с # пропускаются)
  site-pages.tsv                    страницы сайта: URL<TAB>title<TAB>H1
Пороги и словари: content/quality.toml.

Запуск:
  python3 -I scripts/check_articles.py                 все статьи в content/
  python3 -I scripts/check_articles.py --base origin/main   только файлы, измененные относительно main
  python3 -I ech/scripts/check_articles.py --repo . --config ech/content/quality.toml --base origin/main
                                                       закрытый репозиторий содержимого клиентов (решение 83,
                                                       docs/CONTENT-REPO.md): правила и пороги из ech по SHA
Смена входных данных клиента (бриф, цены, план, страницы сайта, пороги quality.toml; удаление и переименование тоже)
перепроверяет все статьи и варианты этого клиента (Issue #376, решение 122), а не только измененные файлы.
Код выхода 1, если есть блокирующие нарушения; последняя строка вывода «Итог: блокирующих N, проверяющему M». Список для проверяющего (не блок) печатается
отдельно и пишется в $GITHUB_STEP_SUMMARY.
"""
from __future__ import annotations

import argparse
import functools
import bisect
import datetime as dt
import hashlib
import html
import importlib.util
import json
import math
import os
import re
import subprocess
import sys
import tomllib
import unicodedata
import urllib.parse
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

import snowballstemmer

ROOT = Path(__file__).resolve().parent.parent
CONTENT = ROOT / "content"

INTENTS = {"обучение", "сравнение", "покупка", "навигация"}
MAX_SEGMENT = 60  # как у импорта (publishing/importer.py)
MAX_SERVICE = 100  # как у набора тем (strategy.LIMITS)
YMYL = {"нет", "медицина", "право", "финансы", "безопасность"}
# границы ссылки в анонсе: те же, что у публикатора (app/echo_api/publishing/marker.py, LINK_START и LINK_END)
VARIANT_LINK = re.compile(r"""(?<![0-9A-Za-z/._~%?&=:;,+!*@$#-])\{\{article_url\}\}(?=[.,;:!?)\]»"'”“’…]*(?:\s|$))""")
# ссылка внутри слов, только Telegram: то же правило, что в app/echo_api/telegram_publisher.py (HIDDEN_LINK)
HIDDEN_LINK = re.compile(r"\[([^\[\]\n*]{0,200}[0-9A-Za-zА-Яа-я][^\[\]\n*]{0,200})\]\(\{\{article_url\}\}\)")
CHANNEL_LIMITS = {"tg": 1000, "max": 1000, "vk": 1500, "ok": 1500, "dzen": 1500}
CHANNEL_MIN = 200
# развернутый пост Telegram, который забирает Дзен (docs/SOCIAL-POSTS.md, раздел 7): длина и доля пятисловий,
# дословно стоящих в статье
LONG_POST = (1800, 2900)
LONG_COPY = 0.3
LINKS_HOME_MARK = "# links=home"  # как app/echo_api/generation_input.LINKS_HOME_MARK (тест test_check_articles сверяет)
LONG_MARK = "# post_long=tg"  # как app/echo_api/generation_input.LONG_MARK (тест test_social_posts сверяет)
# граница предложений в заголовке: дальше с большой буквы, и перед ней не сокращение («г. Москва») и не номер пункта
_SENTENCE_END = re.compile(r"[.!?…][»\"]?\s+(?=[«\"(]*[A-ZА-Я])")
_NOT_END = re.compile(r"(?:^\d+|(?:^|[\s(«\"])(?:[А-ЯA-Zа-яa-z]|им|ул|рис|табл|стр|гл|ст|обл|тыс|млн|млрд|руб|кв|см|др|пр))\.$")
ALL_CHANNELS = {"site"} | set(CHANNEL_LIMITS)
# форматы постов (docs/SOCIAL-POSTS.md): по ним сервер сравнивает отклик, коды те же, что в importer.POST_FORMATS
POST_FORMATS = {
    "oshibka": "одна частая ошибка: как ее узнать и что сделать вместо",
    "chek": "чек-лист: 4-6 проверок, которые читатель сделает сам",
    "vopros": "вопрос клиента и прямой ответ с объяснением почему",
    "vybor": "что кому подходит: признаки, по которым выбрать",
    "primer": "готовый кусок целиком: образец, строка таблицы, порядок действий",
}
# то, что требует серверный импорт файла (app/echo_api/publishing/importer.py и base.py); тест сверяет значения с исходным текстом
SLUG_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
MAX_SLUG = 150
MAX_FILE = 1_000_000
MAX_TITLE_IMPORT = 300
STATUSES = {"published", "draft"}

DEFAULTS = {
    "title": {"min": 50, "max": 60},
    "description": {"max": 160},
    "shingles": {"size": 5, "attention": 0.1, "block": 0.25},
    "query": {"similarity_review": 0.6, "geo_extra": [], "commercial_extra": []},
    "spam": {"share": 0.05, "min_count": 5, "headings": 3},
    "sources": {"max_age_days": 180},
    "variants": {"hook_max": 100, "hashtags_max": 3, "domain_fallback_len": 30, "slug_reserve": 10},
}

# Эти слова совпадают с коммерческими и географическими только после выделения основы.
KEEP_WORDS = frozenset("купе рост роста росту ростом росте казан казана казану казаном казане сто уф".split())
STOP_WORDS = set(
    "и в во на по с со к ко из от до для как что это под при о об за или ли не а но же у над про без через "
    "то так какой какие каких каким какую какого куда где когда зачем почему чем нужно можно надо ли".split()
)
COMMERCIAL_WORDS = ["цена", "цены", "цену", "стоимость", "сколько", "стоит", "купить", "заказать", "прайс", "тариф"]
GEO_WORDS = [
    "россия", "россии", "москва", "москве", "москвы", "санкт-петербург", "петербург", "петербурге", "спб", "казань",
    "казани", "новосибирск", "новосибирске", "екатеринбург", "екатеринбурге", "нижний", "новгород", "самара",
    "самаре", "омск", "омске", "челябинск", "челябинске", "ростов", "ростове", "уфа", "уфе", "красноярск",
    "красноярске", "воронеж", "воронеже", "пермь", "перми", "волгоград", "волгограде", "краснодар", "краснодаре",
    "саратов", "саратове", "тюмень", "тюмени", "тольятти", "ижевск", "ижевске", "барнаул", "барнауле", "иркутск",
    "иркутске", "хабаровск", "хабаровске", "владивосток", "владивостоке", "ярославль", "ярославле", "томск",
    "томске", "оренбург", "оренбурге", "кемерово", "рязань", "рязани", "тула", "туле", "калининград",
    "калининграде", "сочи", "ставрополь", "ставрополе", "подмосковье", "подмосковье", "минск", "минске", "алматы",
]

LINK_PHRASES = [
    r"по данным исследований", r"исследования показывают", r"эксперты считают",
    # само слово «статистика» в проверенных статьях всегда было отчетом или его названием (Issue #97)
    r"(?:по|согласно)\s+(?:\w+\s+){0,2}статистике(?!\w)", r"(?:показывает|говорит)\s+статистика(?!\w)", r"статистика\s+неумолима", r"по\s+данным\s+(?:\w+\s+)?статистики(?!\w)",
    r"статистика\s+(?:\w+\s+)?(?:показывает|говорит|подтверждает|доказывает|свидетельствует)",
    r"согласно исследованиям", r"ученые доказали",
]
# глагольные формы; существительное «заказ», «заказа» не блок, а список проверяющему
BUY_VERBS = (r"\b(?:купи\w*|покупа(?:й\w*|ем|ет|ют|ть)\b|закаж\w*|заказа(?:ть|л\w*|ем|ет|ют|йте|й)\b"
             r"|заказыва\w*|оформ\w*\s+заказ\w*)")

# упоминание страницы ВКонтакте: публикатор такой пост не отправит (publishing/vk_channel.py, _MENTION)
VK_MENTION = re.compile(r"\[[^\[\]|\n]+\|[^\]\n]*\]|[*@](?:id|club|public|event)\d|(?<![\w.])@[A-Za-z]")

# обороты, по которым читатель узнает текст, написанный моделью (Issue #974): к редактору, не блок. В 36 статьях до 28.12.2026
# не встретился ни один, поэтому находка это редкость и повод переписать фразу
CLICHES = re.compile(
    r"в современном мире|в мире, где|в эпоху \w+|на сегодняшний день|ни для кого не секрет|не секрет, что"
    r"|важно (?:понимать|помнить|отметить), что|(?:стоит|следует|необходимо) (?:отметить|подчеркнуть), что"
    r"|игра\w+ (?:ключев|важн|решающ|огромн)\w+ роль|динамично развива\w+|неотъемлем\w+ част\w+|широк\w+ спектр\w*"
    r"|раскры\w+ (?:весь |свой )?потенциал|на (?:совершенно |качественно )?новый уровень|как никогда|(?:ключ к успеху|залог успеха)\b"
    r"|(?:мощн|эффективн)\w+ инструмент\w*|(?:подводя|подведем) итог\w*|давайте (?:разбер|рассмотр|погруз)\w+"
    r"|(?:это )?не просто [^.!?\n]{1,60}, а ", re.IGNORECASE)
_stemmer = snowballstemmer.stemmer("russian")

NUM = (r"(?<!\d)(?:\d{1,3}(?:[ \u00a0\u202f]\d{3}){1,4}(?![ \u00a0\u202f]?\d)(?:[.,]\d+)?|\d+(?:[.,]\d+)?)")
# валюты: рубль во всех записях (руб, руб., рублей, ₽, р., rub), доллар, евро, юань и др. Цена, записанная любой валютой,
# это цена: сверяется с брифом по значению (Issue #632, A9-05)
RUB = (r"(?:руб(?![а-яё])|рубл[а-яё]*|₽|р(?![а-яё\w]|-[а-яё])|(?<!240)(?<!360)(?<!480)(?<!720)(?<!1080)(?<!1440)(?<!2160)(?<!4320)p(?![а-яёa-z\w]|-[а-яё])|rub(?![a-z])|rur(?![a-z])|долл[а-яё]*|евро(?![а-яё])"
       r"|eur(?![a-z])|usd(?![a-z])|юан[а-яё]*|тенге|грн(?![а-яё])|гривн[а-яё]*|у\.\s?е\.?|₸|₴|₺|₹|\$|€|£|¥)")
AMOUNT_RE = re.compile(
    rf"(?P<a>{NUM})(?:\s*(?:[-–—/]|до|или|либо|и)\s*(?P<b>{NUM}))?\s*(?P<m>тыс(?:яч[а-яё]*)?\.?|млн\.?|млрд\.?|к(?![а-яё]))?\s*{RUB}",
    re.IGNORECASE,
)
AMOUNT_PREFIX_RE = re.compile(rf"[₽$€£¥₸₴₺₹]\s*(?P<a>{NUM})")
THOUSAND_RUB_RE = re.compile(rf"(?P<a>{NUM})\s*т\.\s?р\.?(?![а-яё])", re.IGNORECASE)  # «5 т.р.»: тысяч рублей

EMAIL_RE = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
PHONE_RE = re.compile(r"(?<![\w.])(?:\+7|8)[\s\-]*\(?\d{3}\)?[\s\-]*\d{3}[\s\-]*\d{2}[\s\-]*\d{2}(?!\d)")
INN_RE = re.compile(r"\bинн\b[\s:№]*\d{10}(?:\d{2})?\b", re.IGNORECASE)
SNILS_RE = re.compile(r"\b\d{3}-\d{3}-\d{3}[ -]\d{2}\b")
PASSPORT_RE = re.compile(r"\bпаспорт\w*[^.\n]{0,20}?\b\d{2}\s?\d{2}(?:\s*(?:№|номер))?\s*\d{6}\b", re.IGNORECASE)
ADDRESS_RE = re.compile(
    r"\b(?:ул\.|улица|пр-т|проспект|пер\.|переулок|шоссе|бульвар|б-р)\s+[А-ЯЁA-Z][\w\-]+[^.\n]{0,25}?,?\s*(?:д\.|дом)\s*\d+",
    re.IGNORECASE,
)
PII_RULES = [
    ("email", EMAIL_RE), ("телефон", PHONE_RE), ("ИНН", INN_RE), ("СНИЛС", SNILS_RE),
    ("паспорт", PASSPORT_RE), ("адрес", ADDRESS_RE),
]

URL_RE = re.compile(r"https?://[^\s)\]>]+", re.IGNORECASE)
SERVICE_LINES = 3  # столько строк о чужих сервисах без «Источников» это повод спросить; одно-два названия бывают просто примером
MAX_NUMBERS = 100  # чисел в одной строке проверяющему: итог шага и комментарий PR не резиновые
EXAMPLE_HOST = re.compile(r"(?:^|\.)(?:example\.(?:com|org|net)|example|test|invalid)$")  # адреса для примеров (RFC 2606)
MD_LINK_RE = re.compile(r"\[([^\]]*)\]\(([^)\s]+)[^)]*\)")
DATE_RE = re.compile(r"\b(\d{2})\.(\d{2})\.(\d{4})\b")
CHECKED_RE = re.compile(r"проверено\s+(\d{2})\.(\d{2})\.(\d{4})", re.IGNORECASE)


@dataclass
class Finding:
    level: str  # "error" или "review"
    file: str
    code: str
    message: str


@dataclass
class Doc:
    path: Path
    rel: str
    meta: dict
    body: str
    text: str


@dataclass
class Client:
    name: str
    dir: Path
    articles: list = field(default_factory=list)  # Doc
    variants: list = field(default_factory=list)  # Doc
    brief: str = ""
    brief_files: list = field(default_factory=list)
    plan: list = field(default_factory=list)  # (slug, query)
    site_pages: list = field(default_factory=list)  # (url, title, h1)
    plan_ymyl: dict = field(default_factory=dict)  # slug темы -> категория из плана, включая значение по умолчанию
    brief_text: str = ""  # только brief*.md (без файлов цен)
    forbidden: list = field(default_factory=list)  # фразы раздела брифа «Запретные слова и обещания»
    forbidden_topics: list = field(default_factory=list)  # «не обещать сроки»: слово можно, обещание нельзя
    forbidden_manual: list = field(default_factory=list)  # строки раздела, которые сверяет человек
    extra_briefs: list = field(default_factory=list)  # brief*.md, кроме brief-public.md
    prices_files: list = field(default_factory=list)
    long_telegram: bool = False  # посты Telegram забирает Дзен: сервер просит развернутые (LONG_MARK)
    links_home: bool = False  # на сайте идет проверка ссылок: новые ссылки только на главную (LINKS_HOME_MARK)

    # бриф один на все статьи клиента: разбирается один раз, а не для каждой статьи (Issue #650)
    @functools.cached_property
    def brief_money(self) -> set:
        return money_values(self.brief)

    @functools.cached_property
    def brief_numbers(self) -> set:
        return numbers_in(self.brief)

    @functools.cached_property
    def brief_stems(self) -> str:
        return _stem_line(self.brief_text)

    @functools.cached_property
    def brief_topics(self) -> set:
        """Разделы ymyl, к которым относится тематика клиента."""
        return ymyl_hits(brief_section(self.brief_text, "Тематика", "Услуги и товары", "Компания"))

    @functools.cached_property
    def page_keys(self) -> set:
        return {page_key(u) for u, _, _ in self.site_pages}


# ---------- разбор ----------

# управляющие символы и скрытые разделители строк (NEL, VT, FF, U+2028, U+2029): их видят по-разному разборщики
# (splitlines в Python режет по ним, blog.mjs и GitHub нет), поэтому файл с ними не принимается (Issue #226)
BAD_CHARS = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f\u2028\u2029]|\r(?!\n)")  # одиночный CR blog.mjs не принимает


def parse_front_matter(text: str):
    """Как site/lib/blog.mjs: строки «ключ: значение», значение может быть в кавычках. Строки делятся только по \\r?\\n."""
    if BAD_CHARS.search(text):
        raise ValueError("в файле управляющие символы или скрытые разделители строк (NEL, VT, FF, U+2028, U+2029)")
    m = re.match(r"^﻿?---\r?\n(.*?)\r?\n---\r?\n?(.*)$", text, re.S)
    if not m:
        raise ValueError("нет front matter (--- в начале файла)")
    meta = {}
    for line in re.split(r"\r?\n", m.group(1)):
        if not line.strip() or line.strip().startswith("#"):
            continue
        kv = re.match(r"^([a-z_]+):\s*(.*)$", line)
        if not kv:
            raise ValueError(f"не разобрана строка front matter: {line}")
        v = kv.group(2).strip()
        if len(v) >= 2 and v[0] == v[-1] and v[0] in "\"'":
            v = v[1:-1]
        meta[kv.group(1)] = v
    return meta, m.group(2)


def load_config(path: Path | None = None) -> dict:
    cfg = {k: dict(v) for k, v in DEFAULTS.items()}
    path = path or CONTENT / "quality.toml"
    if path.exists():
        data = tomllib.loads(path.read_text(encoding="utf-8"))
        for section, values in data.items():
            cfg.setdefault(section, {}).update(values)
    return cfg


def norm_text(s: str) -> str:
    return s.lower().replace("ё", "е")


def tokens(s: str) -> list:
    return re.findall(r"[a-zа-я0-9]+(?:-[a-zа-я0-9]+)*", norm_text(s))


@functools.lru_cache(maxsize=None)
def _stem(word: str) -> str:
    return _stemmer.stemWord(word)  # основа зависит только от слова, а слова в статьях клиента повторяются


def stems(words) -> list:
    return [_stem(w) for w in words]


def query_stemset(query: str, cfg: dict) -> frozenset:
    return _query_stemset(query, tuple(cfg["query"].get("commercial_extra", [])), tuple(cfg["query"].get("geo_extra", [])))


@functools.lru_cache(maxsize=None)
def _drop_stems(commercial_extra: tuple, geo_extra: tuple) -> frozenset:
    drop = set(stems(norm_text(w) for w in COMMERCIAL_WORDS + list(commercial_extra)))
    drop |= set(stems(norm_text(w) for w in GEO_WORDS + list(geo_extra)))
    return frozenset(drop)


@functools.lru_cache(maxsize=None)
def _query_stemset(query: str, commercial_extra: tuple, geo_extra: tuple) -> frozenset:
    drop = _drop_stems(commercial_extra, geo_extra)
    toks = [t for t in tokens(query) if t not in STOP_WORDS]
    return frozenset(s for t, s in zip(toks, stems(toks), strict=True) if s not in drop or t in KEEP_WORDS)


def jaccard(a: frozenset, b: frozenset) -> float:
    return len(a & b) / len(a | b) if a | b else 0.0


def sources_section(body: str) -> str:
    """Все разделы «## Источники» (их может быть несколько), а не только первый."""
    return "\n".join(m.group(1) for m in re.finditer(r"^##\s+Источники\s*$(.*?)(?=^##\s|\Z)", body, re.S | re.M))


def source_parts(body: str):
    """(строки-источники, прочий текст раздела): источник это пункт списка со ссылкой; суммы и числа разрешены только в нем,
    остальной текст раздела читатель видит как обычный и проверяется как обычный."""
    good, loose = [], []
    for line in sources_section(body).splitlines():
        st = line.strip()
        if st.startswith(("-", "*")) and (MD_LINK_RE.search(st) or URL_RE.search(st)):
            good.append(line)
        elif st:
            loose.append(line)
    return "\n".join(good), "\n".join(loose)


def body_without_sources(body: str) -> str:
    return re.sub(r"^##\s+Источники\s*$.*?(?=^##\s|\Z)", "", body, flags=re.S | re.M)


def to_float(num: str) -> float:
    return float(re.sub(r"[   ]", "", num).replace(",", "."))


def _mult_key(raw: str) -> float:
    low = raw.lower()
    if low.startswith(("тыс", "тыщ")) or low == "к":
        return 1e3
    if low.startswith("млрд"):
        return 1e9
    return 1e6


def strip_for_numbers(text: str) -> str:
    text = MD_LINK_RE.sub(r"\1", text)
    text = URL_RE.sub(" ", text)
    text = re.sub(r"#\w+", " ", text)
    text = re.sub(r"(?m)^\s*(?:\d+[.)]|[-*+])\s+", "", text)  # маркеры списков
    return text


def numbers_in(text: str) -> set:
    """Проценты, количества и годы: числа от 10 и любые с «%». Даты ДД.ММ.ГГГГ как отдельный токен."""
    text = strip_for_numbers(text)
    out = set()
    for m in DATE_RE.finditer(text):
        out.add("дата:" + m.group(0))
    text = DATE_RE.sub(" ", text)
    for m in re.finditer(rf"({NUM})(\s*%)?", text):
        raw = re.sub(r"[   ]", "", m.group(1)).replace(",", ".")
        try:
            val = float(raw)
        except ValueError:
            continue
        if m.group(2) or val >= 10:
            out.add(f"{val:g}")
    return out


_ROW_REF = re.compile(r"(?i)(?<!\w)(?:строк|шаг)\w{0,3}\s+\d{1,3}(?:(?:\s*,\s*|\s*-\s*|\s+и\s+|\s+или\s+)\d{1,3}(?![\d%])(?!\s*\w))*")


def without_rows(text: str) -> str:
    """Текст без номеров строк таблиц (первый столбец 1, 2, 3 подряд) и ссылок на них («строки 11 и 12»). Строк столько же.
    Убираются только сами ячейки: «гарантия 12 лет» рядом с таблицей из 12 строк остается числом."""
    out, expect, rows = [], 1, False
    for line in text.split("\n"):
        m = re.match(r"(\s*\|\s*)(\d{1,3})(?=\s*\|)", line)
        if m and int(m.group(2)) == expect:
            line = m.group(1) + line[m.end():]
            expect, rows = expect + 1, True
        elif not line.lstrip().startswith("|"):
            expect = 1
        out.append(line)
    text = "\n".join(out)
    return _ROW_REF.sub(" ", text) if rows else text


def number_lines(text: str, wanted: set) -> dict:
    """{число: первая строка файла, где оно стоит}. Из карточки только title и description: «12» в date искать незачем."""
    out, card = {}, text.startswith("---")
    for i, line in enumerate(text.splitlines(), 1):
        if card and i > 1 and line.strip() == "---":
            card = False
        if card and not line.startswith(("title:", "description:")):
            continue
        for n in numbers_in(line) & wanted:
            out.setdefault(n, i)
    return out


def _num_key(n: str):
    return (1, 0.0, n) if n.startswith("дата:") else (0, float(n), n)


def pii_findings(text: str):
    for name, rx in PII_RULES:
        if rx.search(text):
            yield name


# ---------- смысловые правила: цены, обещания, запретные слова, выдуманное (Issue #632, A9-05) ----------

# Что видит читатель, а не что написано в файле: сущности (&nbsp;, &#8381;), совместимые формы (NFKC: неразрывный пробел,
# полуширинные знаки), невидимые знаки, теги и разметка, латинские и греческие двойники русских букв внутри слова
# («pуб», «Mapия»). Правила ниже ищут по этому виду текста; иначе их обходят записью, которую человек читает так же.
_INVISIBLE = re.compile("[­͏؜ᅟᅠ឴឵᠋-᠎​-‏‪-‮"
                        "⁠-⁯ㅤ︀-️﻿ﾠ]")
_TAG_PLAIN = re.compile(r"</?[A-Za-z][A-Za-z0-9]*/?>")  # теги без атрибутов склеивают текст: 49<b>90</b> это 4990
_ANGLE = re.compile(r"<!--|-->|[<>]")  # остальное (комментарии, атрибуты title и alt) читают роботы: текст остается
_DOUBLES = {ord(k): v for k, v in (
    ("A", "А"), ("a", "а"), ("B", "В"), ("C", "С"), ("c", "с"), ("E", "Е"),
    ("e", "е"), ("H", "Н"), ("K", "К"), ("k", "к"), ("M", "М"), ("m", "м"),
    ("O", "О"), ("o", "о"), ("P", "Р"), ("p", "р"), ("T", "Т"), ("X", "Х"),
    ("x", "х"), ("Y", "У"), ("y", "у"), ("Α", "А"), ("α", "а"), ("Β", "В"),
    ("Ε", "Е"), ("ε", "е"), ("Η", "Н"), ("Κ", "К"), ("κ", "к"), ("Μ", "М"),
    ("Ο", "О"), ("ο", "о"), ("Ρ", "Р"), ("ρ", "р"), ("Τ", "Т"), ("τ", "т"),
    ("Χ", "Х"), ("χ", "х"), ("Υ", "У"),
)}
_MIXED_WORD = re.compile(r"[A-Za-zА-Яа-яЁёͰ-Ͽ]+")
_HAS_CYR = re.compile(r"[А-Яа-яЁё]")
_HAS_FOREIGN = re.compile(r"[A-Za-zͰ-Ͽ]")


def _fix_script(m) -> str:
    w = m.group(0)
    return w.translate(_DOUBLES) if _HAS_CYR.search(w) and _HAS_FOREIGN.search(w) else w


def flat(text: str) -> str:
    """Текст так, как его читает человек (см. выше). Регистр и переводы строк сохраняются."""
    t = text
    for _ in range(3):  # &amp;nbsp; и другое двойное кодирование
        n = html.unescape(t)
        if n == t:
            break
        t = n
    t = unicodedata.normalize("NFKC", t)
    t = re.sub("[\u0300-\u036f]", "", t)  # ударение и другие комбинируемые знаки («4990 ру́б.»)
    t = _INVISIBLE.sub("", t)
    t = _TAG_PLAIN.sub("", t)
    t = _ANGLE.sub(" ", t)
    t = re.sub(r"[*_~`\\]", "", t)
    t = _MIXED_WORD.sub(_fix_script, t)
    t = re.sub(r"(?<=\d)[OoОо](?=\d)", "0", t)  # «4О00»: буква О между цифрами
    return re.sub(r"[^\S\n]+", " ", t)


def key_text(text: str) -> str:
    """flat() в нижнем регистре, «ё» как «е»: вид для поиска фраз."""
    return norm_text(flat(text))


_SERVICE_STEMS = frozenset(("а бы в во вы да до ей же за из им их к ко ли мы на не ни но ну о об он от по с со та те то ту "
                            "ты у уж я и").split())


def word_stems(words) -> list:
    """Основы для поиска слов и фраз. Стеммер режет «заем» и «заему» до «за», и предлог «за» становился этим словом
    (Issue #1245). Поэтому основа, срезанная с более длинного слова и совпавшая со служебным словом, помечается «~»:
    «заем» и «заему» равны между собой и не равны предлогу «за». Остальные короткие основы не помечаются: «яд» и «яды»,
    «Ян» и «Яна», «еда» и «еды» остаются одним словом (Issue #1314)."""
    words = list(words)
    return [s + "~" if s != w and s in _SERVICE_STEMS else s for w, s in zip(words, stems(words))]


def _stem_line(text: str) -> str:
    """Основы слов через пробел с пробелами по краям: поиск фразы по целым словам и любым окончаниям."""
    return " " + " ".join(phrase_stems(text)) + " "


_NUMBER_SIGN = re.compile(r"№|(?<!\w)n[oо](?=\s*\d)", re.IGNORECASE)  # flat превращает «№» в «No», а «o» бывает и русской


def phrase_stems(text: str) -> list:
    """Основы слов фразы. «%» и «№» это слова: запрет «100% результат» не находит «100 результатов», а «№1» любую единицу."""
    return word_stems(tokens(_NUMBER_SIGN.sub(" номер ", flat(text)).replace("%", " процент ")))


def phrase_in(stem_line: str, phrase: str) -> bool:
    ps = phrase_stems(phrase)
    return bool(ps) and " " + " ".join(ps) + " " in stem_line


# --- деньги

_NUMW_FORMS = {
    0: "ноль нуль", 1: "один одна одно одну одного одной одному одним", 2: "два две двух двум двумя",
    3: "три трех трем тремя", 4: "четыре четырех четырем четырьмя", 5: "пять пяти пятью", 6: "шесть шести шестью",
    7: "семь семи семью", 8: "восемь восьми восемью", 9: "девять девяти девятью", 10: "десять десяти десятью",
    11: "одиннадцать одиннадцати", 12: "двенадцать двенадцати", 13: "тринадцать тринадцати",
    14: "четырнадцать четырнадцати", 15: "пятнадцать пятнадцати", 16: "шестнадцать шестнадцати",
    17: "семнадцать семнадцати", 18: "восемнадцать восемнадцати", 19: "девятнадцать девятнадцати",
    20: "двадцать двадцати", 30: "тридцать тридцати", 40: "сорок сорока", 50: "пятьдесят пятидесяти",
    60: "шестьдесят шестидесяти", 70: "семьдесят семидесяти", 80: "восемьдесят восьмидесяти",
    90: "девяносто девяноста", 100: "сто ста", 200: "двести двухсот", 300: "триста трехсот",
    400: "четыреста четырехсот", 500: "пятьсот пятисот", 600: "шестьсот шестисот", 700: "семьсот семисот",
    800: "восемьсот восьмисот", 900: "девятьсот девятисот", 1.5: "полтора полторы",
}
_NUMW = {w: v for v, forms in _NUMW_FORMS.items() for w in forms.split()}
_MULTW = {w: 1000 for w in "тысяча тысячи тысяч тысячу тысячей тыс тыща тыщи тыщ тыщу".split()}
_MULTW.update({w: 10 ** 6 for w in "миллион миллиона миллионов миллионы млн".split()})
_CUR_WORD = re.compile(r"(?<![а-яa-z])(?:рубл[а-я]*|руб(?![а-я]))")


def words_value(words: list):
    """Число, записанное словами («пять тысяч», «двадцать три», «полторы тысячи»): значение или None."""
    total = cur = 0.0
    for w in words:
        if w in _MULTW:
            total += (cur or 1) * _MULTW[w]
            cur = 0.0
        else:
            cur += _NUMW[w]
    return round(total + cur, 2) if words else None


def _word_amounts(low: str) -> set:
    out = set()
    for m in _CUR_WORD.finditer(low):
        tail = low[max(0, m.start() - 160):m.start()]
        run = re.search(r"(?<![а-я])((?:[а-я]+[\s\-]+)+)$", tail)
        if not run:
            continue
        before = re.findall(r"[а-я]+", run.group(1))
        words = []
        for w in reversed(before):
            if w not in _NUMW and w not in _MULTW:
                break
            words.append(w)
        if not words or re.search(r"\d\s*$", tail[:run.start(1)]):
            continue
        prev = before[-len(words) - 1] if len(before) > len(words) else ""
        if prev in _NO_SUM:  # «не стоит ни одного рубля»: отрицание, а не сумма
            continue
        out.add(words_value(list(reversed(words))))
    return out


_NO_SUM = {"ни", "не", "нет", "без"}


PRICE_HDR = re.compile(r"(?<![а-яё])(?:цен|расценк|стоим|сумм|тариф|оплат|прайс|тыс)|руб|₽|\$|€|£|(?<![a-z])(?:price|cost|eur|usd)", re.I)
PRICE_ROW = re.compile(r"^\s*(?:цен|расценк|стоим|price|тариф|прайс)", re.I)
_TABLE_SEP = re.compile(r"^\s*\|?\s*:?-{2,}:?\s*(?:\|\s*:?-{2,}:?\s*)*\|?\s*$")
_CELL_NUM = re.compile(rf"(?<![\w.,])(?P<n>{NUM})(?![\d])(?!\s*%)")


def _cells(line: str) -> list:
    return [c.strip() for c in line.strip().strip("|").split("|")]


def _table_amounts(text: str) -> set:
    """Числа в столбце таблицы, заголовок которого про цену («Цена, руб.», «Стоимость», «Тариф»), и в строке «Цена | ...»:
    валюта в заголовке, в ячейках голые числа (самый частый вид таблицы цен)."""
    out = set()
    lines = text.split("\n")
    i = 0
    while i < len(lines):
        if lines[i].count("|") >= 2 and i + 1 < len(lines) and _TABLE_SEP.match(lines[i + 1]):
            header = _cells(lines[i])
            cols = {j: (1e3 if "тыс" in h.lower() else 1e6 if "млн" in h.lower() else 1.0)
                    for j, h in enumerate(header) if PRICE_HDR.search(h)}
            k = i + 2
            while k < len(lines) and lines[k].strip() and "|" in lines[k]:
                cells = _cells(lines[k])
                for j, mult in cols.items():
                    if j < len(cells):
                        out.update(round(to_float(m.group("n")) * mult, 2) for m in _CELL_NUM.finditer(cells[j]))
                if cells and PRICE_ROW.match(cells[0]):
                    for cell in cells[1:]:
                        out.update(round(to_float(m.group("n")), 2) for m in _CELL_NUM.finditer(cell))
                k += 1
            i = k
        else:
            i += 1
    return out


_BARE_UNITS = (r"мм|см|км|кг|гр\b|л\b|квт|вт\b|град\w*|°|бар\b|атм|мпа|метр\w*|м\b|литр\w*|процент\w*|"
               r"дн\w*|день|дней|час\w*|мин\w*|сек\w*|мес\w*|недел\w*|год\w*|лет|г\b|шт\w*|раз\w*|кв\w*|м2|м²|"
               r"страниц\w*|стат\w*|слов\w*|знак\w*|символ\w*|пункт\w*|этап\w*|шаг\w*|клиент\w*|сайт\w*|запрос\w*|"
               r"ключ\w*|пользовател\w*|человек|чел\b|позици\w*|товар\w*|услуг\w*")
# «Цена замены: 18500», «Стоимость выезда 900», «стоит от 5000»: цена без названия валюты. Годы (2015-2040), числа до 100 и
# количества («цена за 1000 знаков», «стоимость 3 этапов») ценой не считаются
_PRICE_KEY = r"(?<![а-яёa-z])(?:цен[а-яё]*|расценк[а-яё]*|обойд(?:ется|утся)|стоимост[а-яё]*|(?<!не\s)(?:стоит|стоят)|стоил[а-яё]*|прайс[а-яё]*|тариф[а-яё]*|(?:за|о)?плат(?:ите|ить|ишь|ят|а|ы|у|ой|ежа?|ежи)(?![а-яё]))"
_GAP = r"[\s:,;()«»\"\-–—≈~]"
BARE_PRICE_RE = re.compile(
    rf"{_PRICE_KEY}(?:{_GAP}+[а-яёa-z]+){{0,3}}{_GAP}+(?P<n>{NUM})(?:\s*(?P<m>тыс(?:яч[а-яё]*)?\.?|тыщ[а-яё]*|млн\.?|млрд\.?|к(?![а-яё])))?"
    rf"(?![\d%])(?!\s*(?:%|{_BARE_UNITS}))",
    re.IGNORECASE)
_PRICE_KEY_RE = re.compile(_PRICE_KEY, re.IGNORECASE)


def _bare_word_prices(low: str) -> set:
    """«цена от пяти тысяч», «стоимость — двадцать пять тысяч»: слова-числа после слов о цене без названия валюты."""
    out = set()
    for m in _PRICE_KEY_RE.finditer(low):
        words = re.findall(r"[а-я]+|\d+", low[m.end():m.end() + 160])
        i = 0
        while i < len(words) and i < 4 and words[i] not in _NUMW and words[i] not in _MULTW and not words[i].isdigit():
            i += 1
        run = []
        while i < len(words) and (words[i] in _NUMW or words[i] in _MULTW):
            run.append(words[i])
            i += 1
        if run and not (i < len(words) and re.match(rf"(?:{_BARE_UNITS})", words[i])):
            out.add(words_value(run))
    return out


def money_values(text: str) -> set:
    """Все суммы текста как значения (а не как написание): в любой валюте, цифрами и словами, в таблице цен, после слов
    «цена», «стоимость» без названия валюты."""
    text = strip_for_numbers(flat(text))
    out = set()
    for m in AMOUNT_RE.finditer(text):
        mult = _mult_key(m.group("m")) if m.group("m") else 1.0
        for g in ("a", "b"):
            if m.group(g):
                out.add(round(to_float(m.group(g)) * mult, 2))
    for m in AMOUNT_PREFIX_RE.finditer(text):
        out.add(round(to_float(m.group("a")), 2))
    for m in THOUSAND_RUB_RE.finditer(text):
        out.add(round(to_float(m.group("a")) * 1000, 2))
    out |= _word_amounts(norm_text(text))
    out |= _table_amounts(text)
    for m in BARE_PRICE_RE.finditer(text):
        val = round(to_float(m.group("n")) * (_mult_key(m.group("m")) if m.group("m") else 1.0), 2)
        if val >= 100 and not 2015 <= val <= 2040:
            out.add(val)
    out |= {v for v in _bare_word_prices(norm_text(text)) if v >= 100}
    return out


# --- обещания (раздел 4, п. 8 CONTENT-QUALITY.md)

# обещание это конструкция «гарантируем + результат», «выведем + в топ», «рост трафика в N раз», «попадете в ответы
# нейросетей»; одно слово («топ», «первое место») не блок, а строка проверяющему
_RESULT = (r"(?:перв\w+\s+(?:мест|позици|страниц|строчк)\w*|позици\w*|топ|трафик\w*|посещаемост\w*|рост\w*|"
           r"выдач\w*|попадани\w*|нейросет\w*|продаж\w*|окупаемост\w*)")
# заявки, клиенты, лиды без числа и роста обычное слово («выезд мастера в день заявки»): обещанием считаются с числом или
# «больше», «поток»
# число сразу после глагола («гарантируем 50 заявок», «гарантируем вам до 50 заявок»); «гарантируем обработку 50 заявок в день»
# описывает возможности, а не результат
# и до двух слов между глаголом и числом («гарантируем ежемесячно 50 заявок»), кроме слов о работе («прием», «ответ», «обработку»)
_COUNT_PROC = r"(?:обработк|ответ|прием|приня|рассмотр|обслуж|выезд|доставк|консультац)\w*"
_COUNT_FILL = (r"(?:вам|нам|вас|ваш\w*|бизнес\w*|компани\w*|сайт\w*|клиник\w*|ежемесячно|еженедельно|ежедневно|каждый|месяц|"
               r"неделю|стабильн\w*|привести|привлечь|принести|получить|в|за|уже|около|свыше|ровно|еще|дополнительно|целых|среднем|"
               r"не\s+меньше|каждо\w+|нашим|своим|клиент\w*|партнер\w*|из)")
_RESULT_COUNT = (rf"(?:(?:{_COUNT_FILL}\s+){{0,3}}?(?:(?:до|от|не\s+менее|более|минимум)\s+)?(?:\d[\d ]*\s+(?:до\s+\d[\d ]*\s+)?(?:\w+\s+)?|"
                 r"(?:приток\w*|поток\w*|больше|прирост\w*|рост\w*)\s+(?:\w+\s+)?)"
                 r"(?:заяв(?:к|ок)|клиент|лид|обращени|звонк|конверси)\w*)")
_RESULT_HARD = rf"(?:{_RESULT}|результат\w*)"
_P_HARD = (r"(?:гарантиру(?:ем|ю)|гарантируется|обещаем|обещаю|обеспечим|обеспечиваем|обязуемся|обязуюсь|ручаемся|"
           r"ручаюсь)")  # мы обещаем: блок всегда
# третье лицо («компания гарантирует», «агентства, которые гарантируют») при оговорке («не верьте») не блок
_P_SOFT = (r"(?:гарантировать|обещать|гарантия|гарантии|гарантию|гарантированн\w+|гарантиру(?:ет|ют|ете)|обещ(?:ает|ают)|"
           r"обеспечит)")  # описание, предупреждение: не блок при оговорке
# «мы» и «вы»: обещание всегда; третье лицо («будет на первом месте») только при словах о поиске: «безопасность будет на
# первом месте» не про поиск
_TOP_VERBS = (r"(?:выведем|выведу|выводим|вывожу|поднимем|поднимаем|продвинем|продвигаем|продвину)")  # SEO: всегда
# «вы будете на первой странице»: обещание, если в предложении нет слов не про поиск («в очереди», «в договоре», «для нас»)
_TOP_VERBS_YOU = r"(?:выйдете|попадете|окажетесь|будете|станете|получите|займете|достигнете)"
# «ваш сайт будет на первой странице»: обещание, если подлежащее сайт, статья, страница или «ваш бизнес»; «качество будет на
# первом месте» не про поиск
_TOP_VERBS_3 = r"(?:выведет|выведут|выйдет|попадет|окажется|будет|станет|получит|займет)"
_NOT_SEARCH = re.compile(r"(?<!\w)(?:очеред\w*|списк\w*|график\w*|договор\w*|документ\w*|анкет\w*|отчет\w*|ожидани\w*|указан\w*|"
                         r"для\s+нас|рейтинг\w*|сводк\w*|таблиц\w*)")
_TOP_GENERIC = r"(?:компания|бизнес|магазин|интернет-магазин|проект|бренд|лендинг)"
_TOP_GENERIC_PAGE = r"(?:фирма|салон|клиника|студия|сервис|автосервис|блог|канал|карточка)"  # только со страницей, строчкой, позицией
# подлежащее в именительном падеже прямо перед глаголом: «ваш сайт будет», «статья выйдет», «ваша клиника окажется»
_TOP_SUBJ = re.compile(rf"(?:(?<!\w)ваш\w*\s+(?:[\w-]+\s+)?(?:{_TOP_GENERIC}|сайт|статья|страница)(?!\w)(?:\s+[\w-]+){{0,2}}|"
                       r"(?<!\w)(?:сайт|статья|страница|лендинг|интернет-магазин)(?!\w)(?:\s+ваш\w*)?(?:\s+[\w-]+)?)\s*$")
_TOP_SUBJ_PAGE = re.compile(rf"(?<!\w)ваш\w*\s+(?:[\w-]+\s+)?{_TOP_GENERIC_PAGE}(?!\w)(?:\s+[\w-]+){{0,2}}\s*$")
_SEO_OBJ = re.compile(r"(?<!\w)(?:вас|ваш\w*|сайт\w*|стать\w*|страниц\w*|компани\w*|фирм\w*|бизнес\w*|магазин\w*|проект\w*|бренд\w*|салон\w*|клиник\w*|студи\w*|лендинг\w*|строчк\w*|позици\w*)")
_TOP_TARGET = (r"(?:(?:в|на)\s+топ\w*|(?:на\s+)?перв\w+\s+(?:мест|страниц|строчк|позици)\w*|"
               r"перв\w+\s+в\s+(?:яндекс|google|гугл|поиск|выдач)\w*)")
# (kind, regex, мягкое): мягкое правило молчит, если в предложении оговорка («нельзя», «миф», «не верьте»)
PROMISE_RES = [
    ("гарантия результата", re.compile(rf"(?<!\w){_P_HARD}[\s:]+(?:\w+[ \-]+){{0,4}}?{_RESULT_HARD}"), False),
    ("гарантия результата", re.compile(rf"(?<!\w){_P_SOFT}[\s:]+(?:\w+[ \-]+){{0,4}}?{_RESULT_HARD}"), True),
    ("выход в топ или на первое место", re.compile(rf"(?<!\w){_TOP_VERBS}[\s:]+(?:\w+[ \-]+){{0,4}}?{_TOP_TARGET}"), False),
    ("выход в топ или на первое место (вы)", re.compile(
        rf"(?<!\w){_TOP_VERBS_YOU}[\s:]+(?:\w+[ \-]+){{0,4}}?{_TOP_TARGET}"), False),
    ("выход в топ или на первое место (3 лицо)", re.compile(
        rf"(?<!\w){_TOP_VERBS_3}[\s:]+(?:\w+[ \-]+){{0,4}}?{_TOP_TARGET}"), False),
    ("гарантия числа заявок или клиентов", re.compile(rf"(?<!\w){_P_HARD}[\s:]+{_RESULT_COUNT}"), False),
    ("гарантия числа заявок или клиентов", re.compile(rf"(?<!\w){_P_SOFT}[\s:]+{_RESULT_COUNT}"), True),
    ("гарантия после названия результата", re.compile(
        rf"(?<!\w)(?:{_RESULT}|результат\w*)[ \-]+(?:\w+[ \-]+){{0,2}}(?:гарантирован\w*|гарантируем\w*|гарантия)(?!\w)"), True),
    ("гарантированный срок выхода в топ", re.compile(
        r"(?<!\w)за\s+\d+\s+(?:дн\w+|недел\w+|месяц\w*)\s+(?:в\s+топ\w*|на\s+перв\w+)"), False),
    ("рост трафика или заявок с числом (вам, нам или срок)", re.compile(
        r"(?<!\w)(?:рост\w*|увеличени\w+|прирост\w*)\s+(?:\w+\s+){0,2}?(?:трафик|посещаемост|заявок|продаж|клиентов)\w*\s+"
        r"(?:в\s+(?:\w+\s+)?раз\w*|на\s+\d[\d\s,.]*\s*%|вдвое|втрое|[xх×]\s?\d)"
        r"|(?<!\w)(?:трафик|посещаемост|заявк|продаж)\w*\s+(?:\w+\s+){0,2}?(?:увеличит\w+|вырастет|вырастут|возрастет|возрастут)"
        r"\s+(?:\w+\s+)?(?:в\s+(?:\w+\s+)?раз\w*|на\s+\d[\d\s,.]*\s*%|вдвое|втрое)"), True),
    ("обещание роста трафика или заявок", re.compile(
        r"(?<!\w)(?:увеличим|удвоим|утроим|вырастим|нарастим|повысим)\s+(?:ваш\w*\s+)?(?:трафик|посещаемост|продаж|заявк|клиент|конверси)\w*"
        r"|(?<!\w)(?:трафик|посещаемость|продажи|заявки)\s+(?:\w+\s+){0,2}?(?:вырастет|вырастут|увеличится|увеличатся|удвоится|"
        r"утроится|возрастет|возрастут)"), False),
]
_SEARCH_CTX = re.compile(r"(?<!\w)(?:яндекс\w*|google|гугл\w*|поиск\w*|выдач\w*|нейросет\w*|запрос\w*|алис\w*|"
                         r"позици\w*\s+(?:в|по)\s+(?:поиск|выдач|запрос)\w*|seo|сео)")
_DISCLAIMER = re.compile(r"(?<!\w)(?:нельзя|невозможно|не\s+вправе|не\s+(?:может|могут|можем|можете|должен|должны|вправе)|"
                         r"никто|ни\s+один|ни\s+одна|ни\s+одно|миф\w*|мошенник\w*|обман\w*|не\s+верьте|не\s+доверяйте|"
                         r"остерегайтесь|избегайте|ложн\w+|подозрительн\w+|фейков\w+|нереальн\w+)")
_NEURAL = re.compile(r"(?<!\w)(?:нейросет\w*|chatgpt|gpt|алис\w*|perplexity|gemini|deepseek|гигачат|giga\s*chat|"
                     r"искусственн\w+\s+интеллект\w*|llm)")
_NEURAL_HARD = re.compile(r"(?<!\w)(?:гарантиру(?:ем|ю)|гарантированно|обязуемся|обещаем|обещаю)")
_NEURAL_EVENT = re.compile(
    r"(?<!\w)(?:попадет|попадут|попадете|окажет\w+|появит\w+|(?:будет|будут|начнут|начнет|станут|станет)\s+"
    r"(?:цитирова\w+|упомина\w+|рекомендова\w+|показыва\w+|совет\w+|ссыла\w+|в\s+(?:ответ|выдач)\w*)|"
    r"порекомендует|порекомендуют|процитирует|процитируют|упомянет|упомянут|посоветует|посоветуют|"
    r"обязательно\s+(?:попад\w+|порекоменд\w+|процитир\w+|упомян\w+))")
_NEURAL_VERB_SOFT = re.compile(r"(?<!\w)(?:гарантировать|обещать|гарантия|гарантии|гарантию|гарантирован\w*|гарантируе?т|гарантирую?т|обещает|обещают)")
_NEURAL_SUBJECT = re.compile(r"(?<!\w)(?:вы|вас|вам|ваш\w*|мы|нас|нам|наш\w*|статья|статьи|статью|сайт\w*|компани\w*|бренд\w*|страниц\w*)(?!\w)")
# вопрос и рассказ об измерении («попадет ли», «мы измеряем, упомянет ли Алиса») не обещание; «если», «может» это условие:
# проверяющему
_COND_SKIP = re.compile(r"(?<!\w)(?:ли|измеря\w*|провер\w*|смотр\w*|отслежива\w*|замер\w*|узна\w*|анализиру\w*|тестиру\w*|"
                        r"мониторинг\w*|выясня\w*|\?)|\?")
_COND_REVIEW = re.compile(r"(?<!\w)(?:если|может|могут|можем|смож\w+|возможно|вероятно|шанс\w*|зависит|бывает)(?!\w)")
# рост с числом это обещание, если речь о читателе или нас, срок («в первый месяц») или будущее; рассказ о чужих данных идет
# проверяющему
_GROWTH_SUBJECT = re.compile(r"(?<!\w)(?:вы|вас|вам|ваш\w*|мы|нас|нам|наш\w*|даст|дает|даем|получите|получит|принесет|принесем|"
                             r"обеспечит|будет|будут|вырастет|вырастут|увеличится|уже\s+в|первый\s+месяц|за\s+\d+\s+(?:дн|недел|месяц))")
# «Мы не обещаем, что нейросети будут рекомендовать вас», «не ждите, что ...», «не знаем, когда Алиса начнет...»: честная
# оговорка, обещанием не считается всё, что идет после «что» или «когда» до «но»
_DENY = re.compile(r"(?<!\w)не\s+(?:обещаем|обещаю|гарантируем|гарантирую|ждите|знаем|можем\s+(?:обещать|гарантировать)|"
                   r"утверждаем|уверены|беремся\s+(?:обещать|гарантировать))[^.!?;]{0,30}?(?:,\s*)?(?:что|когда|будет\s+ли)(?!\w)")
_BUT = re.compile(r"[:;—–]|\s-\s|(?<!\w)(?:но|зато|однако|а|поэтому|потому|и\s+(?:гарантиру|обеща|обязу|выведем|выведу|вывожу|обеспеч)\w*)(?!\w)|,\s*и\s+(?:нейросет|алис|chatgpt|gpt|яндекс|google|вы(?!\w)|ваш)\w*")
_CLAUSE = re.compile(r"[,;:—–()]|\s-\s|(?<!\w)(?:но|а|однако|зато|хотя)(?!\w)")
_NEG = re.compile(r"(?<!\w)(?:не|нет|нельзя|невозможно|никто|никогда|без|ни)(?!\w)")
# «без лишних слов гарантируем», «не секрет, что мы обещаем», «не только гарантируем» это не отрицание обещания
_NOT_NEG = re.compile(r"(?<!\w)(?:без\s+(?:лишн\w+|долг\w+|обиняк\w+)\s+(?:слов\w*|разговор\w*)|"
                      r"не\s+(?:секрет|скрою|скрываем|стесняемся|боимся|побоимся|шутка|только|просто|столько|раз)|"
                      r"ни\s+(?:больше|меньше)\s+ни)(?!\w)")
# обещание лечения, исхода дела и превосходства без слова «гарантируем»: усиление до или после глагола
_CURE = (r"(?:(?:вылечи|избави|излечи)(?:м|те|т)|(?:вылеч|излеч)(?:у|ат)|избав(?:лю|ят)|спиш(?:у|ем|ете|ут|ите)|"
         r"выигра(?:ю|ем|ете|ют))(?!\w)")
_FOR_GOOD = r"(?:навсегда|полностью|без\s+боли)(?!\w)"
_CONTRA = r"противопоказани(?:й|я|е|ям)(?!\w)"
# одно слово или короткая фраза без глагола обещания: проверяющему
PROMISE_WORDS = re.compile(
    r"(?<!\w)(?:перв\w+\s+(?:мест|позици|страниц|строчк)\w*|(?:в\s+)?топ[е]?(?:[-\s]?\d+)?(?!\w)|гарант\w+|100\s*%|"
    r"самы[йеаяо]\w*\s+(?:лучш|дешев|быстр|надежн|выгодн)\w*|номер\s+один|№\s*1|"
    rf"{_CURE}(?:,?\s+\w+){{0,8}}?(?:\s*[,–—-])?\s+{_FOR_GOOD}|{_FOR_GOOD}(?:\s+\w+){{0,3}}?\s+{_CURE}|"
    rf"без\s+(?:{_CONTRA}|побочных\s+эффектов)|(?:не\s+име(?:ет|ют)|нет)\s+(?:никаких\s+|ни\s+одного\s+)?{_CONTRA}|"
    rf"{_CONTRA}\s+(?:\w+\s+){{0,3}}?(?:нет|не\s+имеет|не\s+имеют|отсутствуют)(?!\w)|"
    r"(?:абсолютно|полностью)\s+безопас(?:ен|н(?:а|о|ы|ая|ое|ый|ые))(?!\w)|"
    r"(?:мы|наш\w*(?:\s+\w+)?)\s+(?:[-–—]\s+)?лучш(?:ие|ая|ий|ее)(?!\w))")
# условие и вопрос о противопоказаниях («если противопоказаний нет», «нет ли», «убедитесь, что у вас нет») не обещание
# только прямо перед ними, в той же части предложения: «если болит спина, приходите: противопоказаний нет» обещание
_CONTRA_ASK = re.compile(r"(?<!\w)(?:если|когда|при\s+условии|при\s+отсутствии|убедитесь|убедиться|проверьте|проверит\w*)"
                         r"(?!\w)(?:,\s*что)?[^,.;:–—]*$")
# «место в выдаче гарантировать нельзя», «гарантировать, что сервис назовет компанию, невозможно»: отказ, а не обещание
_CANNOT = re.compile(r"(?:[^.!?;:,]{0,120}?|\s*,\s*что\s[^.!?;:,]{0,120},\s*)(?<!\w)(?:нельзя|невозможно)(?!\w)")
_SENT = re.compile(r"(?<=[.!?…])\s+|\n")
_SOFT_WRAP = re.compile(r"(?<!\n)\n(?!\s*(?:\n|[-*•+|#>]|\d+[.)]\s))")  # перенос строки внутри абзаца это пробел
MAX_SENT = 1500  # длиннее режется по пробелу: оговорка и отрицание живут в пределах предложения
MAX_PROMISES = 200  # предел находок на текст: враждебный текст из тысяч «в топ» не растит время и отчет


def _chunks(sent: str):
    """Предложение длиннее MAX_SENT режется окнами с перекрытием: обещание на стыке попадает целиком хотя бы в одно окно."""
    if len(sent) <= MAX_SENT:
        if sent:
            yield sent
        return
    start = 0
    while start < len(sent):
        yield sent[start:start + MAX_SENT]
        if start + MAX_SENT >= len(sent):
            return
        start += MAX_SENT - 300
        space = sent.find(" ", start)  # окно начинается с границы слова
        start = space + 1 if space != -1 else start


class _Clauses:
    """Границы частей предложения считаются один раз: отрицание ищется по границам, а не заново от начала предложения."""

    def __init__(self, sent: str):
        self.sent = sent
        self.starts = [0] + [m.end() for m in _CLAUSE.finditer(sent)]
        self.excused = []  # отрезки после «не обещаем, что ...» до «но»
        for m in _DENY.finditer(sent):
            end = _BUT.search(sent, m.end())
            self.excused.append((m.end(), end.start() if end else len(sent)))

    def negated(self, pos: int) -> bool:
        """Перед обещанием в той же части предложения, в четырех словах от него, есть отрицание («не гарантируем»), либо оно
        стоит в оговорке «не обещаем, что ...»."""
        if any(a <= pos < z for a, z in self.excused):
            return True
        start = self.starts[bisect.bisect_right(self.starts, pos) - 1]
        head = self.sent[max(start, pos - 60):pos]
        words = list(re.finditer(r"\S+", head))
        if len(words) > 4:
            head = head[words[-4].start():]
        head = _NOT_NEG.sub(" ", head)
        return bool(_NEG.search(head))


def _clause_of(cl, m) -> str:
    """Часть предложения, в которой стоит совпадение (от границы перед ним до следующей границы после него)."""
    i = bisect.bisect_right(cl.starts, m.start()) - 1
    j = bisect.bisect_left(cl.starts, m.end())
    return cl.sent[cl.starts[i]:cl.starts[j] if j < len(cl.starts) else len(cl.sent)]


def promises(text: str):
    """Пары (вид, фрагмент) обещаний позиций, трафика и попадания в ответы нейросетей, и пары (None, фрагмент) для слов,
    которые только проверяющему. Блок не обрезается пределом: после MAX_PROMISES блоков поиск останавливается (блок уже есть),
    находки проверяющему обрезаются пределом, поиск блоков идет дальше."""
    t = _SOFT_WRAP.sub(" ", key_text(text))
    blocks = reviews = 0
    seen = set()
    for line in (s.strip() for s in _SENT.split(t)):
        for sent in _chunks(line):
            cl = _Clauses(sent)
            disclaimer = bool(_DISCLAIMER.search(sent))
            found = []  # (вид или None, фрагмент)
            for kind, rx, soft in PROMISE_RES:
                if soft and disclaimer:
                    continue
                for m in rx.finditer(sent):
                    if cl.negated(m.start()):
                        continue
                    if "топ" not in m.group(0):  # «безопасность будет на первом месте»: не про поиск
                        part = _clause_of(cl, m)  # слова не про поиск берутся из той же части предложения
                        if kind.endswith("(вы)") and _NOT_SEARCH.search(part) and not _SEARCH_CTX.search(part):
                            continue
                        if kind.endswith("(3 лицо)") and not _SEARCH_CTX.search(sent):
                            win = sent[max(0, m.start() - 70):m.start()]  # подлежащее прямо перед глаголом
                            subj = bool(_TOP_SUBJ.search(win)) or (
                                bool(re.search(r"страниц|строчк|позици", m.group(0))) and bool(_TOP_SUBJ_PAGE.search(win)))
                            seo_obj = m.group(0).startswith("выве") and bool(_SEO_OBJ.search(m.group(0)))
                            if (_NOT_SEARCH.search(part) and not _TOP_SUBJ.search(win)) or not (subj or seo_obj):
                                continue
                    frag = m.group(0)[:70]
                    if kind.startswith(("рост трафика", "обещание роста")) and (
                            _COND_REVIEW.search(sent) or (kind.startswith("рост трафика") and not _GROWTH_SUBJECT.search(sent))):
                        found.append((None, frag))  # условие («если», «может») и чужие данные: проверяющему
                    else:
                        found.append((kind.replace(" (3 лицо)", "").replace(" (вы)", ""), frag))
            if _NEURAL.search(sent) and _NEURAL_SUBJECT.search(sent):
                hard = [m for m in _NEURAL_HARD.finditer(sent) if not cl.negated(m.start())]
                event = [] if _COND_SKIP.search(sent) or disclaimer else [m for m in _NEURAL_EVENT.finditer(sent)
                                                                         if not cl.negated(m.start())]
                soft = [] if disclaimer else [m for m in _NEURAL_VERB_SOFT.finditer(sent) if not cl.negated(m.start())]
                if hard or soft or (event and not _COND_REVIEW.search(sent)):
                    found.append(("обещание попадания в ответы нейросетей", sent[:70]))
                elif event:
                    found.append((None, sent[:70]))
            for m in PROMISE_WORDS.finditer(sent):
                if "противопоказ" in m.group(0) and _CONTRA_ASK.search(sent[:m.start()]):
                    continue
                refusal = _CANNOT.match(sent, m.end()) if m.group(0) == "гарантировать" else None
                if refusal:
                    continue
                if not cl.negated(m.start()):
                    found.append((None, m.group(0)[:70]))
            for kind, frag in found:
                if (kind, frag) in seen:
                    continue
                seen.add((kind, frag))
                if kind is None:
                    if reviews >= MAX_PROMISES:
                        continue
                    reviews += 1
                else:
                    blocks += 1
                yield kind, frag
                if blocks >= MAX_PROMISES:
                    return


# --- запретные слова брифа

_BAN_SECTION = re.compile(r"(?ms)^##[ \t]+Запретные слова и обещания[ \t]*$(.*?)(?=^##[ \t]|\Z)")
_QUOTED = re.compile(r"[«\"“„]([^«»\"“”„\n]{2,80})[»\"”“]")
_NOT_LIST = re.compile(
    r"(?i)(?:не\s+(?:писать|использовать|употреблять|говорить|упоминать|называть|пишите|используйте|"
    r"употребляйте|говорите|упоминайте|называйте|следует\s+писать|надо\s+писать|стоит\s+писать)|запрещено(?!\s+обещать)|нельзя(?:\s+(?:писать|"
    r"использовать|упоминать))?(?!\s+обещать)|избегать|избегайте)\s*:?\s+([^.\n«»\"“”]{3,120})")
# «не обещать позиции и трафик»: что именно запрещено, одной фразой (по «и» не режется: «трафик» отдельно запретным словом не стал бы)
_NOT_PROMISE = re.compile(r"(?i)(?:не|нельзя|запрещено)\s+(?:обещать|обещайте)\s*:?\s+([^.\n«»\"“”]{3,120})")
_GENERIC_HEAD = re.compile(r"(?i)^(?:(?:слов|фраз|выражени|термин|формулировк|оборот)\w*(?:\s*:)?\s+)+")
_BARE_VERB = re.compile(r"(?i)^(?:писать|использовать|употреблять|упоминать|называть|говорить|обещать)$")  # «нельзя писать «дешево»»
_GENERIC_ONLY = re.compile(r"(?i)^(?:слов|фраз|выражени|термин|формулировк|обещани|оборот)\w*$")


# о чем говорит указание, а не что нельзя написать: «не называть цены» и «не обещать сроки» это кнопки анкеты кабинета, а
# слова «цена» и «срок» есть почти в любой статье. Одиночное слово из списка запретным не считается, если оно не в кавычках и
# не названо словом («слово цена»)
_TOPIC_WORDS = frozenset("цена стоимость тариф срок результат позиция трафик рост заявка продажа клиент покупатель "
                         "конкурент гарантия качество услуга товар компания сайт".split())
_TOPIC_STEMS = frozenset(stems(_TOPIC_WORDS))
# «не писать гарантия» запрещает само слово: глагол о словах и начальная форма; «не писать цены» это тема
_WORD_VERB = re.compile(r"(?i)^(?:не\s+)?(?:писать|пишите|использ\w+|употребл\w+|избега\w+|запрещено)")
_NOTHING = re.compile(r"(?i)^(?:пока\s+|таких\s+|запретов\s+)*(?:нет|ничего|никаких|никакие|отсутству\w+|не\s+знаю|без\s+ограничений|не\s+указано)"
                      r"(?:\s+(?:нет|таких|запретов|ограничений))*$")
# описание запрета, а не запретные слова: «сравнения с конкурентами», «названия других компаний», «цены не называть»
_ABOUT_BAN = re.compile(r"(?i)^(?:обещани|сравнени|упоминани|названи|превосходн|критик|оценк|конкурент|отзыв|прогноз|совет|диагноз|обеща(?:ть|ем|йте)(?!\w))"
                        r"|(?<!\w)не\s+\w+(?:ть|йте|ите)(?!\w)|(?<!\w)(?:и|или)(?!\w)")
# что автору делать, а не что запрещено писать. Прочий глагол это фраза: «вылечить навсегда»
_ORDER = re.compile(r"(?i)^(?:(?:не|нельзя|запрещено|избега\w+|без|никаких|только|клиент\w*|прос(?:им|ит|ят|ьба|ьбы)|осторожн\w+|аккуратн\w+|"
                    r"(?:на)?пи(?:сать|шите)|(?:упомина|указыва|использова|называ|обраща|проверя|соблюда|согласо(?:вы)?ва|добавля|дава)(?:ть(?:ся)?|йтесь)|"
                    r"(?:упомина|указыва|использу|называ|обраща|проверя|соблюда|согласовыва|добавля|дава)йте|говор(?:ить|ите))(?!\w))")
_NOT_IS = re.compile(r"(?i)^не\s+\w+(?:ет|ит|ют|ят|ут|ат)(?!\w)")  # «не имеет аналогов»: фраза, а не указание
_ABOUT = re.compile(r"(?i)^(?:про|о|об|обо)\s+")
_EDGE_AND = re.compile(r"(?i)^(?:и|или)\s+|\s+(?:и|или)$")  # «первое место и «топ»»: союз перед кавычками не часть фразы
_SECOND = re.compile(r"(?i)^(?:писать|использовать|употреблять|говорить|упоминать|называть|обещать|пишите|используйте|употребляйте|говорите|"
                     r"упоминайте|называйте|обещайте)(?!\w)")
_ORDER_STEMS = frozenset(stems(
    "не нельзя запрещено избегать избегайте и или писать пишите использовать используйте употреблять употребляйте говорить говорите упоминать "
    "упоминайте называть называйте обещать обещайте следует надо стоит про о об обо слово слова фраза фразу фразы выражение выражения термин "
    "термины формулировка формулировки оборот обороты".split()))
_WE_PROMISE = re.compile(r"(?<!\w)(?:гарантиру(?:ем|ю)|обеща(?:ем|ю)|обязу(?:емся|юсь)|да(?:ем|дим)\s+гаранти[юи])(?!\w)")


def ban_rules(brief_text: str):
    """(фразы, темы, строки человеку) из раздела «Запретные слова и обещания» облачного брифа.

    Фразы: в кавычках, после «не писать», «запрещено», отдельной строкой или пунктом списка до пяти слов (кабинет кладет в раздел
    по строке на ответ, без маркеров): в статье блок. Строка, похожая на описание запрета («сравнения с конкурентами»), это и фраза, и указание человеку. Темы: общее слово из указания («не обещать сроки», «не называть цены»):
    блок только там, где статья это обещает. Строки человеку: темы и указания, из которых фразы не вышло."""
    phrases, topics, manual = [], [], []
    for line in "\n".join(_BAN_SECTION.findall(brief_text)).splitlines():
        line = re.sub(r"^\s*(?:[-*•+–]|\d+[.)])\s+", "", line).strip()
        for item in re.split(r"(?<=\w\w[.;!])\s+", line):  # «г. Москва» не граница
            if not re.search(r"\w", item):
                continue
            whole = item.strip(" .;,!")
            if _NOTHING.match(whole):  # «Нет» в ответе анкеты: запретов нет, а не запрет слова «нет»
                continue
            found = [m.group(1).strip() for m in _QUOTED.finditer(item)]
            soft, plain, loose = [], [], False
            for m in _NOT_LIST.finditer(item):
                seg = m.group(1)  # (обещания без разбиения по «и» ниже)
                # «обещания позиций и трафика» это одна фраза: по «и» не режется (иначе «трафика» стало бы запретным словом)
                pieces = [seg] if re.match(r"(?i)\s*обещани", seg) else re.split(r",|;|\bи\b|\bи не\b|\bили\b", seg)
                loose = loose or (pieces == [seg] and bool(re.search(r"\s(?:и|или)\s+\w", seg)))
                for part in pieces:
                    word = _GENERIC_HEAD.sub("", part.strip())  # «слово «лучший»»: родовое слово не запретная фраза
                    about = _ABOUT.sub("", word)  # «не писать про конкурентов»: о чем не писать, а не запретная фраза
                    itself = word != part.strip() or (word.lower() in _TOPIC_WORDS and _WORD_VERB.match(m.group(0)))
                    topic = about != word or (not itself and _is_topic(word))
                    (soft if topic else plain).append(re.sub(r"(?i)^не\s+", "", about))
            for m in _NOT_PROMISE.finditer(item):
                for part in re.split(r",|;|\bи\s+не\b|\bили\s+не\b", m.group(1)):
                    part = re.sub(r"(?i)^не\s+", "", _EDGE_AND.sub("", _GENERIC_HEAD.sub("", _EDGE_AND.sub("", part.strip()))))
                    if _SECOND.match(part):  # «и не писать про ...»: второе указание разобрано выше
                        continue
                    (soft if _is_topic(part) else plain).append(part)
                    # «полное излечение и быстрый результат»: одной фразой по частям не ловится, поэтому строку видит и человек.
                    # После «запрещено» второй член перечня из двух слов и больше запрещен и сам
                    several = re.split(r"\s+(?:и|или)\s+", part)
                    if m.group(0).lower().startswith("запрещено"):
                        plain += [x for x in several[1:] if len(x.split()) > 1]
                    loose = loose or len(several) > 1 or bool(_ORDER.match(part))
            plain, soft = ([x for x in some if len(x) >= 3 and not _GENERIC_ONLY.match(x) and not _BARE_VERB.match(x)] for some in (plain, soft))
            found += plain  # в кавычках годится любая длина: «ИИ», «№1»
            if (not found and not soft and (not _ORDER.match(item) or _NOT_IS.match(item))
                    and len(whole.split()) <= 5 and not re.search(r"[,:]", whole) and not _is_topic(whole)):
                found, loose = [_GENERIC_HEAD.sub("", whole)], bool(_ABOUT_BAN.search(whole))
            phrases += found
            topics += soft
            lost = set(phrase_stems(item)) - _ORDER_STEMS - {x for some in (*found, *soft) for x in phrase_stems(some)}
            if soft or loose or lost or not found:  # lost: слова строки, не попавшие ни в один запрет
                manual.append(item)
    phrases = list(dict.fromkeys(phrases))
    return phrases, [x for x in dict.fromkeys(topics) if x not in phrases], list(dict.fromkeys(manual))


def _is_topic(phrase: str) -> bool:
    words = phrase_stems(phrase)
    return len(words) == 1 and words[0] in _TOPIC_STEMS


# где кончается обещанное: «гарантируем чистоту; сроки зависят», «возврат денег при срыве срока». Перечень через запятую читается дальше
_PROMISE_STOP = re.compile(r"[;:()—–]|\s-\s|(?<!\w)(?:а|но|зато|однако|если|когда|хотя|пока|как\w*|котор\w+|при|без|независимо|несмотря|кроме|вне|до|после|"
                           r"за|перед|ведь|потому|поэтому|чтобы|где)(?!\w)")
_TERM_OF = re.compile(r"^\s*на\s+срок(?!\w)|(?<!\w)срок\w*\s+(?:гарантии|действия)(?!\w)")  # «даем гарантию на срок 12 месяцев»: длительность


def promised(sent: str, start: int, end: int) -> list:
    """Куски предложения с тем, что обещано: дополнение глагола, остальные члены перечня, «сроки гарантируем»."""
    rest = re.sub(r"^\s*(?:\w+\s*)?(?::|,\s*что(?!\w))", " ", _WE_PROMISE.split(sent[end:end + 300], maxsplit=1)[0])  # второе обещание считается само
    stop = _PROMISE_STOP.search(rest)
    first, *more = re.split(r",", rest[:stop.start()] if stop else rest)
    out = [_TERM_OF.sub(" ", first)]
    for piece in more:  # «качество, сроки и чистоту»: в члене перечня одно-два слова, иначе это новая часть предложения
        if any(len(tokens(x)) > 2 for x in re.split(r"\s+(?:и|или)\s+", piece)):
            break
        out.append(piece)
    before = re.split(r"[,.;:()—–]", sent[max(0, start - 300):start])[-1]
    if not tokens(first) and len(tokens(before)) <= 3:
        out.append(before)
    return out


def banned_promises(text: str, topics: list):
    """Темы, которые статья обещает: «гарантируем срок», «гарантированный срок». Чужие обещания и отрицания не считаются, другое
    обещание рядом с темой тоже: «даем гарантию на работы, а цену называем после замера»."""
    left = list(topics)
    for line in _SENT.split(_SOFT_WRAP.sub(" ", key_text(text))) if left else ():
        for sent in _chunks(line.strip()):
            cl = _Clauses(sent)
            said = [_stem_line(x) for m in _WE_PROMISE.finditer(sent) if "?" not in sent and not cl.negated(m.start())
                    for x in promised(sent, m.start(), m.end())]
            stem_line = _stem_line(sent)
            for topic in [t for t in left if phrase_in(stem_line, f"гарантированный {t}") or phrase_in(stem_line, f"{t} гарантирован") or any(phrase_in(x, t) for x in said)]:
                left.remove(topic)
                yield topic


# --- выдуманное: отзывы, кейсы, цитаты, «наши клиенты»

_FIRST_NAMES = ("Александр Алексей Андрей Антон Артем Борис Вадим Валентин Валерий Василий Виктор Виталий Владимир Владислав "
                "Вячеслав Геннадий Георгий Глеб Григорий Даниил Денис Дмитрий Евгений Егор Иван Игорь Илья Кирилл Константин "
                "Леонид Максим Матвей Михаил Никита Николай Олег Павел Петр Роман Руслан Сергей Станислав Степан Тимофей Тимур "
                "Федор Юрий Ярослав Анастаси Анн Алин Ален Валентин Валери Вер Виктори Галин Дарь Евгени Екатерин Елен "
                "Елизавет Ирин Ксени Лариса Лидия Любов Людмил Маргарит Мария Марин Наталь Наталия Надежд Нин Оксан Ольг Полин "
                "Светлан Софи Татьян Улья Юли Яна").split()
_NAME = r"(?:" + "|".join(_FIRST_NAMES) + r")[а-яё]{0,3}(?![а-яё])"
_VERB_SAY = (r"(?<!\w)(?:пишет|пишут|писал\w*|говорит|говорят|говорил\w*|отмечает|отметил\w*|рассказывает|рассказал\w*|делится|"
             r"поделил\w*|считает|уверен\w*|сообщает|признал\w*|заявил\w*|добавляет|подчеркива\w+|советует|объясняет)")
_Q = r"[«\"“„‘]([^«»\"“”„‘’\n]{8,300})[»\"”“’]"
INVENTED = [
    ("цитата с автором", re.compile(rf"{_Q}[ \t]*(?:,[ \t]*[—–-]?|[—–-])[ \t]*(?:[\w \t]{{0,30}}?){_VERB_SAY}")),
    ("цитата с подписью", re.compile(
        rf"(?m)(?:^[ \t]*(?:[-*•+>][ \t]*)?|(?i:отзыв\w*|цитат\w*|мнение[ \t]+клиент\w*)[ \t]*:[ \t]*){_Q}[ \t]*,?[ \t]*[—–-][ \t]*{_NAME}(?:[ \t]+[А-ЯЁ][а-яё]+)?[ \t]*,[ \t]*[А-ЯЁ0-9](?![^\n]{{0,200}}?(?:\b(?:19|20)\d{{2}}\b|\]\())")),
    ("цитата с автором", re.compile(rf"{_VERB_SAY}\s*[^.!?\n«»\"“”]{{0,60}}[:,—–-]\s*{_Q}")),
    ("слова клиента или эксперта", re.compile(
        r"(?i)(?:по[ \t]+словам|по[ \t]+мнению|как[ \t]+(?:рассказал|рассказывает|говорит|отмечает|считает))[ \t]+"
        r"(?:нашего[ \t]+|нашей[ \t]+|одного[ \t]+из[ \t]+)?(?:клиент\w*|заказчик\w*|покупател\w*|пациент\w*)")),
    ("клиент с именем", re.compile(rf"(?i:клиент|клиентк|заказчик|пациент|покупател)\w*[ \t]+{_NAME}")),
    ("один из клиентов", re.compile(
        r"(?i)(?<!\w)(?:один|одна|одному|одного|одной)[ \t]+из[ \t]+(?:клиент|заказчик|покупател|пациент)\w*[ \t]+"
        r"(?:\w+[ \t]+){0,3}?(?:остал\w+|довол\w+|рассказ\w+|написал\w*|оставил\w*|сэконом\w+|сказал\w*|"
        r"отметил\w*|похвал\w+|поблагодар\w+)")),
    # слова отзыва после имени не из списка; «получил», «купил», «прошла курс» нейтральны («клиент Сбербанка получил смс»), их
    # блокируем только после женской роли («клиентка Гульнара», «пациентка Зульфия»)
    ("клиент с именем не из списка", re.compile(
        r"(?<![а-яё])(?i:клиент|заказчик|пациент|покупатель)(?:ом|у|а)?[ \t]+[А-ЯЁ][а-яё]{2,}(?=[ \t]+(?:из[ \t]+[А-ЯЁ]|сказал|написал|"
        r"остал\w*[ \t]+довол|довол|рассказал|отметил|сэконом|поблагодар|оставил[ \t]+отзыв)|[ \t]*\()")),
    ("клиентка с именем не из списка", re.compile(
        r"(?<![а-яё])(?i:клиентка|заказчица|пациентка|покупательница)(?:ой|у|е)?[ \t]+[А-ЯЁ][а-яё]{2,}(?=[ \t]+(?:из[ \t]+[А-ЯЁ]|"
        r"сказал|написал|остал|довол|рассказал|отметил|сэконом|получил|оставил|прошл|купил|заказал|поблагодар)|[ \t]*\()")),
    ("наши клиенты", re.compile(
        r"(?i)(?:наш(?:а|ей|у|и|их|им|ими|его|ему)?|один[ \t]+из[ \t]+наших|одна[ \t]+из[ \t]+наших)[ \t]+"
        r"(?:клиент\w*|заказчик\w*|покупател\w*|пациент\w*|кейс\w*)")),
]
CLAIM_REVIEW = [
    ("один из клиентов без источника", re.compile(
        r"(?i)(?<!\w)(?:один|одна|одному|одного|одной)[ \t]+из[ \t]+(?:клиент|заказчик|покупател|пациент)\w*")),
    ("отзыв", re.compile(r"(?<!\w)(?:в\s+отзыв\w*|отзыв\w*\s+(?:клиент|покупател|пациент|заказчик)\w*|реальн\w+\s+отзыв\w*|"
                         r"рейтинг\s+\d[.,]\d)")),
    ("слова эксперта без источника", re.compile(
        r"(?i)(?:главн\w+\s+)?(?:инженер|врач|юрист|эксперт|директор|специалист|мастер|основател\w+|руководител\w+)\w*\s+"
        r"(?:компании\s+)?(?:\w+\s+)?(?:отмечает|считает|говорит|рассказывает|советует|подчеркивает|утверждает|объясняет)")),
    ("число словами без источника", re.compile(
        r"(?i)(?:один|одна|два|две|три|четыре|пять|шесть|семь|восемь|девять|\d+)\s+из\s+(?:десяти|ста|двадцати|\d+)|"
        r"каждый\s+(?:второй|третий|четвертый|пятый|десятый)|в\s+\w+\s+раз[аов]?\s+(?:чаще|быстрее|больше|дешевле|меньше|лучше)")),
]


def invented(text: str, brief_stems: str):
    """Пары (вид, фрагмент): отзыв, цитата с автором, клиент с именем, «наши клиенты». Фраза, которая есть в брифе клиента,
    не выдумана и не находка (факты только из брифа)."""
    t = flat(text)
    for kind, rx in INVENTED:
        for m in rx.finditer(t):
            core = m.group(1) if rx.groups and m.lastindex else m.group(0)
            if not phrase_in(brief_stems, core):
                yield kind, m.group(0)[:70]


_BLOCKQUOTE = re.compile(r"(?m)^[ \t]*>[ \t]*(\S[^\n]{30,})")


def claim_reviews(text: str):
    t = flat(text)
    for kind, rx in CLAIM_REVIEW:
        for m in rx.finditer(t):
            yield kind, m.group(0)[:70]
    for m in _BLOCKQUOTE.finditer(html.unescape(text)):  # цитата блоком без источника: flat() прячет «>», ищем в исходном
        yield "цитата блоком", m.group(1)[:70]


# --- ymyl: тема из плана и брифа, а не из карточки автора

YMYL_WORDS = {
    "медицина": "лечение лечить лечебный симптом болезнь заболевание диагноз таблетка лекарство препарат "
                "терапия беременность болеть отравление аллергия врач здоровье стоматолог клиника вакцина зуб".split(),
    "право": "суд судебный закон юрист штраф наследство развод алименты увольнение гражданство адвокат нотариус "
             "арбитраж иск".split(),
    "финансы": "кредит ипотека займ инвестиция вклад страхование налог банкротство пенсия акция облигация криптовалюта "
               "заем микрозайм микрозаем микрокредит заемщик заемный займодавец займодавца заимодавец "
               "заимодавца".split(),
    "безопасность": "пожар угарный мошенник мошенничество взлом охрана утечка уязвимость вирус".split(),
}


# основа слова в начальной форме может не совпасть с основой формы из текста («симптом» и «симптомы»): берем и формы с окончаниями
_YMYL_STEMSET = {k: set(word_stems(w + e for w in v for e in ("", "ы", "а", "и", "ов", "е", "ом")))
                 for k, v in YMYL_WORDS.items()}


def ymyl_hits(text: str) -> set:
    """Разделы ymyl, слова которых есть в тексте (по основам). Это подсказка, а не диагноз: блок только вместе с темой
    клиента из брифа."""
    st = set(word_stems(tokens(flat(text))))
    return {cat for cat, words in _YMYL_STEMSET.items() if st & words}


def brief_section(brief_text: str, *titles: str) -> str:
    out = []
    for t in titles:
        out += re.findall(rf"(?ms)^##[ \t]+{re.escape(t)}[ \t]*$(.*?)(?=^##[ \t]|\Z)", brief_text)
    return "\n".join(out)


# ---------- загрузка ----------

def md_files(d: Path):
    return sorted(p for p in d.glob("*.md") if p.is_file()) if d.is_dir() else []


def rel_path(p: Path, repo: Path | None = None) -> str:
    """Путь файла для отчета и для сравнения с git diff: от корня репозитория с content/ (repo), по умолчанию от этого."""
    base = repo or ROOT
    return p.relative_to(base).as_posix() if base in p.parents else str(p)


def load_client(cdir: Path, errors: list, repo: Path | None = None) -> Client:
    c = Client(name=cdir.name, dir=cdir)
    for p in sorted(cdir.glob("brief*.md")) + sorted(cdir.glob("prices*")):
        if p.is_file():
            text = p.read_text(encoding="utf-8")
            c.brief += "\n" + text
            c.brief_files.append(p)
            if p.name.startswith("brief"):
                c.brief_text += "\n" + text
                if p.name != "brief-public.md":
                    c.extra_briefs.append(p)
            else:
                c.prices_files.append(p)
    c.forbidden, c.forbidden_topics, c.forbidden_manual = ban_rules(c.brief_text)
    for month in sorted(d for d in cdir.iterdir() if d.is_dir() and re.fullmatch(r"\d{4}-\d{2}", d.name)):
        for p, bucket in [(f, c.articles) for f in md_files(month)] + [(f, c.variants) for f in md_files(month / "channels")]:
            rel = rel_path(p, repo)
            raw = p.read_bytes()
            if len(raw) > MAX_FILE:  # сервер такой файл не импортирует (importer.MAX_FILE)
                errors.append(Finding("error", rel, "file-size", f"файл больше {MAX_FILE} байт: сервер его не импортирует"))
                continue
            if re.search(rb"\r(?!\n)", raw):  # read_text превратил бы одиночный CR в перевод строки, а blog.mjs файл отклоняет
                errors.append(Finding("error", rel, "front-matter", "в файле одиночный символ CR (\\r без \\n)"))
                continue
            text = p.read_text(encoding="utf-8")
            try:
                meta, body = parse_front_matter(text)
            except ValueError as e:
                errors.append(Finding("error", rel, "front-matter", str(e)))
                continue
            bucket.append(Doc(p, rel, meta, body, text))
    plan = cdir / "plan.tsv"
    if plan.exists():
        for line in plan.read_text(encoding="utf-8").splitlines():
            if line.strip() and not line.startswith("#"):
                parts = line.split("\t")
                if len(parts) >= 2:
                    c.plan.append((parts[0].strip(), parts[1].strip()))
                if len(parts) >= 8 and parts[7].strip():
                    c.plan_ymyl[parts[0].strip()] = parts[7].strip()
    sp = cdir / "site-pages.tsv"
    if sp.exists():
        for line in sp.read_text(encoding="utf-8").splitlines():
            c.long_telegram = c.long_telegram or line == LONG_MARK
            c.links_home = c.links_home or line == LINKS_HOME_MARK
            if line.strip() and not line.startswith("#"):
                parts = (line.split("\t") + ["", ""])[:3]
                c.site_pages.append(tuple(x.strip() for x in parts))
    return c


def article_slug(doc: Doc) -> str:
    return doc.meta.get("slug") or re.sub(r"^\d+-", "", doc.path.stem)


def ascii_host(host: str) -> str:
    """Имя сайта для сравнения: строчными, без точки на конце, кириллица в punycode (окна.рф и xn--80atjc.xn--p1ai это
    один сайт). Кодек тот же, которым кабинет пишет домен в бриф (api_routes.normalize_site_url). Не имя: как есть."""
    host = host.lower().rstrip(".")
    # прилипший знак препинания или порт не часть имени: кодек зашил бы его в punycode, и замечание назвало бы адрес,
    # которого в тексте нет. Длиннее 253 знаков имя не бывает, а на таком мусоре кодек считает минуту
    if len(host) > 253 or any(ch not in ".-" and unicodedata.category(ch)[0] in "PSZ" for ch in host):
        return host
    try:
        return host.encode("idna").decode("ascii")
    except UnicodeError:
        return host


# кириллические зоны перечислены: иначе «acme.ru.Работаем» или «эл.версия» в строке «Сайт:» читались бы как домен
_CYR_ZONES = r"(?:рф|рус|москва|дети|сайт|онлайн|орг|ком|бел|қаз|укр|мон|срб)(?![^\W_])"


def brief_domain(brief: str) -> str | None:
    """Домен из строки «domain:» брифа, всегда в виде ascii_host: с ним сравнивают имя сайта из ссылки."""
    m = re.search(r"(?im)^\s*[-*]?\s*(?:domain|домен|сайт)\s*:\s*(?:https?://)?"
                  r"((?:(?:[^\W_]|-)+\.)+(?:xn--[a-z0-9-]+|[a-z]{2,}|" + _CYR_ZONES + "))", unicodedata.normalize("NFC", brief))
    return ascii_host(m.group(1)) if m else None


SPECIALIST_RE = re.compile(
    r"(?im)^[^\S\n]*(?:(?:[-*•+–]|\d+[.)])[^\S\n]*)?(?:\*\*|__)?(?:специалист|эксперт)(?:[^\S\n]+клиента)?"
    r"(?:\*\*|__)?[^\S\n]*:(?:\*\*|__)?[^\S\n]*(\S[^\n]*)$")
# отказ вместо роли. Первое слово: «не указан», «пока нет», «еще нет», «без специалиста», «см. выше», «например, ...»
# (обломок подсказки), «будет позже», «unknown». Любое слово значения (целым словом, не подстрокой): «врача нет»,
# «в штате нет», «временно отсутствует», «ищем», «требуется», «назначим позже», «TBA», «pending», «vacant»
NO_ROLE_FIRST = {"не", "пока", "неизвестно", "неизвестен", "уточняется", "см", "na", "todo", "еще", "ещё", "без", "никто",
                 "никого", "будет", "назначим", "unknown", "например"}
NO_ROLE_ANY = {"нет", "нету", "отсутствует", "отсутствуют", "отсутствие", "ищем", "ищется", "требуется", "ожидается",
               "вакансия", "вакантно", "позже", "позднее", "потом", "уточним", "уточняем", "уточнить", "tba", "tbd",
               "pending", "nobody", "later", "missing", "vacant", "none"}
NO_ROLE_PHRASE = re.compile(r"\bnot yet\b|\bno one\b|(?<!\w)n/a(?!\w)")
WORD = re.compile(r"[A-Za-zА-яЁё]+")


def is_role(role: str) -> bool:
    """Значение строки «Специалист:» это роль, а не отказ, прочерк или заготовка из подсказки («<роль>», «[роль]»,
    обломки без скобок: «роль без имени», «(роль)», ««роль»»). «Роль: врач» остается ролью: «роль»/«role» первым словом
    отказ, только если за ним ничего нет или идет «без»."""
    low = role.lower()
    words = WORD.findall(low)
    if not words or words[0] in NO_ROLE_FIRST or NO_ROLE_ANY.intersection(words) or NO_ROLE_PHRASE.search(low):
        return False
    if words[0] in ("роль", "role") and (len(words) == 1 or words[1] == "без"):
        return False
    return not re.search(r"[<>\[\]{}]", role) and re.search(r"[A-Za-zА-яЁё]{3}", role) is not None


def specialist_in_dir(cdir: Path) -> str | None:
    """Роль специалиста клиента из облачного брифа (brief*.md в папке клиента, не файлы цен) или None. Отдельного поля
    брифа нет: клиент пишет строку `Специалист: <роль>` (или `Эксперт: <роль>`) в разделе «Опыт компании» или «Факты и
    ограничения»; сервер пропускает ее текстом (brief.public_text экранирует только строки domain:, домен:, сайт:,
    channels:, каналы:). Роль, не имя: ФИО в облачный бриф не попадает (решение 87). Общая функция для CI и генератора."""
    for p in sorted(cdir.glob("brief*.md")):
        if not p.is_file():
            continue
        for m in SPECIALIST_RE.finditer(p.read_text(encoding="utf-8")):
            role = m.group(1).strip()
            if is_role(role):
                return role
    return None


def brief_specialist(c: "Client") -> str | None:
    return specialist_in_dir(c.dir)


def brief_channels(brief: str) -> set:
    m = re.search(r"(?im)^\s*[-*]?\s*(?:channels|каналы)\s*:\s*(.+)$", brief)
    if not m:
        return {"site"}
    return {x.strip().lower() for x in m.group(1).split(",") if x.strip()} | {"site"}


# ---------- проверки статьи ----------

# Адреса ссылок в markdown и HTML (Issue #234): разрешены http(s), относительные и «#»; javascript:, data:, vbscript: и
# любая другая схема это ошибка (ссылка попала бы на сайт клиента), mailto: и tel: это список проверяющему (контакты только из брифа)
_LINK_PATTERNS = [
    re.compile(r"\]\(\s*<?([^)\s>]*(?:\s[^)]*)?)"),                 # ...](адрес "заголовок"): с любыми вложенными скобками в тексте
    re.compile(r"(?m)^\s{0,3}\[[^\]\n]+\]:\s*<?(\S+)"),                # [метка]: адрес
    re.compile(r"<([a-zA-Z][a-zA-Z0-9+.-]*:[^<>\s]*)>"),                 # <схема:адрес>
    re.compile(r"""\b(?:href|src|action|formaction|xlink:href|data|poster)\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s"'>]+))""", re.I),
]
_SAFE_SCHEMES = {"http", "https"}
_CONTACT_SCHEMES = {"mailto", "tel"}


def link_targets(text: str) -> list:
    out = []
    for rx in _LINK_PATTERNS:
        for m in rx.finditer(text):
            out.append(next(g for g in m.groups() if g is not None) if any(g is not None for g in m.groups()) else "")
    return out


def page_key(url: str) -> str:
    """Адрес страницы для сравнения: без схемы, www, метки, параметров и косой черты на конце; %-коды раскрыты."""
    url = re.sub(r"^https?://(?:www\.)?", "", re.split(r"[?#]", url.strip(), maxsplit=1)[0], flags=re.I)
    host, _, path = url.partition("/")
    name, colon, port = host.partition(":")
    return ascii_host(name) + colon + port + ("/" + urllib.parse.unquote(path)).rstrip("/")


def check_own_links(doc: "Doc", c: "Client", own: str | None, review):
    """Ссылки статьи на страницы ее же сайта (Issue #1880): хотя бы одна есть, адрес из списка страниц, во время проверки
    ссылок только главная. Список страниц отстает от сайта, поэтому все это замечания проверяющему, а не блок."""
    if not own or not c.site_pages:
        return
    own = own.removeprefix("www.")
    found = False
    for target in dict.fromkeys(t.strip() for t in link_targets(body_without_sources(doc.body))):
        if re.match(r"/(?!/)", target):
            review("own-link-relative", f"ссылка «{target[:80]}» без имени сайта: блог бывает на другом адресе, нужен полный адрес страницы")
            found = True
            continue
        m = re.match(r"https?://([^/:?#\s]+)", target, re.I)
        host = ascii_host(m.group(1)) if m else ""
        if host != own and not host.endswith("." + own):
            continue
        found = True
        if page_key(target) not in c.page_keys and not (c.links_home and "/" in page_key(target)):
            review("own-link-unknown", f"страницы {target[:120]} нет в списке страниц сайта: ссылка может вести в никуда")
    if c.links_home:  # «Источники» тоже ссылка: страница из проверки получила бы ее мимо запрета
        for target in dict.fromkeys(t.strip() for t in link_targets(doc.body)):
            m = re.match(r"https?://([^/:?#\s]+)", target, re.I)
            host = ascii_host(m.group(1)) if m else ""
            if (host == own or host.endswith("." + own)) and "/" in page_key(target):
                review("own-link-trial", f"ссылка на {target[:120]}: на сайте идет проверка ссылок (docs/PAGE-TRIALS.md), пока ссылаемся только на главную, в «Источниках» тоже")
    if not found:
        review("own-link-none", "нет ни одной ссылки на страницы этого сайта: читателю некуда идти за услугой")


def link_scheme(target: str) -> str | None:
    """Схема адреса после того, как ее разберет браузер: без пробелов и управляющих символов, с мнимыми сущностями и %-кодами."""
    t = target.strip()
    for _ in range(3):  # двойное кодирование
        n = re.sub(r"\\([!-/:-@\[-`{-~])", r"\1", html.unescape(t))  # экранирование markdown: javascript\: это javascript:
        n = re.sub(r"%([0-9a-fA-F]{2})", lambda m: chr(int(m.group(1), 16)), n)
        if n == t:
            break
        t = n
    t = re.sub(r"[\x00-\x20\x7f-\x9f\u200b-\u200f\u2028\u2029\ufeff]", "", t).lower()
    m = re.match(r"([a-z][a-z0-9+.-]*):", t)
    return m.group(1) if m else None


def check_link_schemes(doc: "Doc", out: list):
    for target in link_targets(doc.body):
        scheme = link_scheme(target)
        if scheme is None or scheme in _SAFE_SCHEMES:
            continue
        if scheme in _CONTACT_SCHEMES:
            out.append(Finding("review", doc.rel, "link-contact",
                               f"ссылка {scheme}: {target.strip()[:60]}: контакт только из брифа клиента, сверить"))
        else:
            out.append(Finding("error", doc.rel, "link-scheme",
                               f"небезопасная схема ссылки «{scheme}:» ({target.strip()[:60]}): разрешены http(s), относительные адреса и #"))


@functools.cache
def telegram_module():
    """Публикатор Telegram сервера, загруженный по пути файла: разметку и символы поста судит тот же код, что отправляет."""
    spec = importlib.util.spec_from_file_location("echo_telegram_publisher", ROOT / "app" / "echo_api" / "telegram_publisher.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod  # без этого dataclass не находит свой модуль
    spec.loader.exec_module(mod)
    return mod


_MEDIA_MODULE = None
_MEDIA_FILE = ROOT / "app" / "echo_api" / "publishing" / "media.py"
_PROMO_FILE = ROOT / "app" / "echo_api" / "publishing" / "promo.py"
_IMAGE_SYNTAX = re.compile(r"!\[|^\s*\[[^\]]+\]:", re.M)


@functools.cache
def promo_module():
    """Правила «пост не реклама» сервера (app/echo_api/publishing/promo.py): одни и те же для анонса и поста автора."""
    spec = importlib.util.spec_from_file_location("echo_promo", _PROMO_FILE)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@functools.cache
def covers_module():
    """Обложка поста кодом сервера (app/echo_api/publishing/covers.py): те же слова и предметы, что он нарисует."""
    spec = importlib.util.spec_from_file_location("echo_covers", ROOT / "app" / "echo_api" / "publishing" / "covers.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@functools.cache
def research_module():
    """Сверка с чужими заголовками месячного разбора (app/echo_api/topic_research.py): одна для тем, постов и статей."""
    spec = importlib.util.spec_from_file_location("echo_topic_research", ROOT / "app" / "echo_api" / "topic_research.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@functools.cache
def facts_module():
    """Предложения о чужих сервисах (scripts/article_facts.py): один перечень сервисов у автора и у проверки."""
    spec = importlib.util.spec_from_file_location("echo_article_facts", ROOT / "scripts" / "article_facts.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@functools.cache
def repo_module():
    """Публикатор в репозиторий сайта (app/echo_api/publishing/repo_format.py): у него соседние импорты, поэтому пакетом."""
    sys.path.append(str(ROOT / "app"))
    from echo_api.publishing import repo_format
    return repo_format


@functools.cache
def value_module():
    """Источник ценности темы в начале asset (app/echo_api/topic_value.py): одно правило у набора тем, автора, проверки и сервера."""
    spec = importlib.util.spec_from_file_location("echo_topic_value", ROOT / "app" / "echo_api" / "topic_value.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@functools.cache
def weight_module():
    """Пределы тела markdown сервера (app/echo_api/publishing/md_weight.py): тяжелую статью он не импортирует (Issue #1706)."""
    spec = importlib.util.spec_from_file_location("echo_md_weight", ROOT / "app" / "echo_api" / "publishing" / "md_weight.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def media_module():
    """Модуль картинок статьи сервера (app/echo_api/publishing/media.py), загруженный по пути файла: одни и те же правила в CI
    и при импорте (Issue #806). Нужны Pillow и markdown-it-py (scripts/requirements-articles.txt)."""
    global _MEDIA_MODULE
    if _MEDIA_MODULE is None:
        spec = importlib.util.spec_from_file_location("echo_article_media", _MEDIA_FILE)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        _MEDIA_MODULE = mod
    return _MEDIA_MODULE


def check_media(doc: Doc, out: list):
    """Картинки статьи (контракт Issue #806): каталог `<stem>.media` рядом со статьей, подписи alt, обложка, пределы файлов.
    Статья без картинок, обложки и каталога не затрагивается и не требует Pillow."""
    mdir = doc.path.parent / (doc.path.stem + ".media")
    wants = os.path.lexists(mdir) or "cover" in doc.meta or "cover_alt" in doc.meta or bool(_IMAGE_SYNTAX.search(doc.body))
    if not wants:
        return
    try:
        mod = media_module()
    except ImportError as e:
        out.append(Finding("error", doc.rel, "media-tool", f"нет библиотеки для проверки картинок ({e.name}): "
                                                          "pip install --require-hashes -r scripts/requirements-articles.txt"))
        return
    try:
        files = mod.load_dir(mdir)
        mod.uses(doc.path.stem, doc.meta, doc.body, files)
    except mod.MediaError as e:
        out.append(Finding("error", doc.rel, e.code.replace("_", "-"), str(e)))


MEDIA_PATH = re.compile(r"^(.*/\d{4}-\d{2}/[^/]+)\.media/.+$")


def media_articles(changed: set) -> set:
    """Статьи, у которых изменился, добавился или удален файл картинки: проверяются заново, хотя сам файл статьи не менялся."""
    out = set()
    for x in changed:
        m = MEDIA_PATH.match(x)
        if m:
            out.add(m.group(1) + ".md")
    return out


def check_orphan_media(c: Client, changed: set | None, repo: Path | None, out: list):
    """Каталог `<stem>.media` без статьи `<stem>.md`: файлы сервер не импортирует, они лежат зря."""
    for month in sorted(p for p in c.dir.iterdir() if p.is_dir() and re.fullmatch(r"\d{4}-\d{2}", p.name)):
        for d in sorted(month.glob("*.media")):
            if (month / (d.name[: -len(".media")] + ".md")).exists():
                continue
            rel = rel_path(d, repo)
            md_rel = rel_path(month / (d.name[: -len(".media")] + ".md"), repo)  # статью могли удалить, каталог остался
            if changed is None or md_rel in changed or any(x.startswith(rel + "/") for x in changed):
                out.append(Finding("error", rel, "media-orphan", "каталог картинок без статьи рядом: удалите его или верните статью"))


def query_count(query: str, text: str) -> tuple:
    """Сколько раз запрос целиком стоит в тексте и сколько в тексте значимых слов. Порядок слов, дефис и почти все
    окончания не важны (беглую гласную стеммер не сводит: «окна» и «окон» для него разные), служебные слова пропускаются: «цена на кухню», «кухни цены» и «цена кухни» это одно и то же. Соседние вхождения не пересекаются."""
    def content(s):
        return stems(t for t in tokens(flat(s).replace("-", " ")) if t not in STOP_WORDS)
    want, have = sorted(content(query)), content(text)
    n = i = 0
    while want and i + len(want) <= len(have):
        if sorted(have[i:i + len(want)]) == want:
            n, i = n + 1, i + len(want)
        else:
            i += 1
    return n, len(have), len(want)


def check_spam(doc: Doc, cfg: dict, review):
    """Переспам основным запросом: сигнал редактору и проверяющему, не блок. Пороги в quality.toml, раздел [spam]."""
    query, conf = doc.meta.get("primary_query", ""), cfg["spam"]
    body = body_without_sources(doc.body)
    n, total, size = query_count(query, body)
    if n >= conf["min_count"] and n * size >= conf["share"] * total:
        review("keyword-density", f"запрос «{query}» стоит в тексте {n} раз, это {n * size / total:.0%} значимых слов "
               f"(порог внимания {conf['share']:.0%}): проверьте, не переспам ли это")
    heads = re.findall(r"^#{2,6}\s+(.+)$", body, re.M)
    hit = sum(query_count(query, h)[0] > 0 for h in heads)
    if hit >= conf["headings"] and hit * 2 > len(heads):
        review("keyword-headings", f"запрос «{query}» целиком стоит в {hit} подзаголовках из {len(heads)}: проверьте, не переспам ли это")
    if query_count(query, doc.meta.get("title", ""))[0] > 1:
        review("keyword-title", f"запрос «{query}» повторен в title")


# чего сайт из репозитория не примет в тексте markdown, кроме скобок шаблона (их называет template-text)
REPO_REFUSALS = {
    "bad_text": ("_bad_chars", "есть управляющий или невидимый служебный знак: удалите его"),
    "raw_html": ("_has_raw_html", "есть тег или комментарий HTML (например <br> в ячейке таблицы): перепишите без HTML"),
    "unsafe_link": ("_unsafe_link", "есть ссылка или картинка с адресом без «/» в начале и без http(s):// (например «page.html»): "
                                    "напишите полный адрес или адрес от «/»"),
}


def check_template(doc: Doc, review):
    """Статья проходит доставку и согласование, а у клиента с выпуском в репозиторий сайта останавливается только при
    публикации (Issue #936, #2108). Решают функции самого публикатора. Канал клиента здесь не виден, поэтому это
    предупреждение, а не блок. Пустой и слишком тяжелый текст блокирует check_import_fields."""
    rf = repo_module()
    head = "\n".join(doc.meta.get(k, "") for k in ("title", "description", "segment"))
    body = doc.body
    heavy = weight_module().too_heavy(body)  # до разбора: тяжелое тело разбирать нельзя (Issue #1706)
    tag = next((t for form in (head, body) for x in (form, html.unescape(form)) for t in rf._TEMPLATE_TAGS if t in x), None)
    braces = not tag and rf._attr_list(body)
    if tag or braces or not heavy and rf._template_syntax(body, markdown=True):
        what = (f"в тексте есть «{tag}»" if tag else "в тексте есть фигурные скобки {...}" if braces
                else "после разбора разметки в тексте получаются скобки шаблона ({{ и подобные)")
        review("template-text", what + ": сайт клиента, куда статьи выходят через репозиторий, такую статью не примет, "
               "даже в блоке кода. Уберите скобки или опишите образец словами")
    bad = [why for check, why in REPO_REFUSALS.values() if (check == "_bad_chars" or not heavy) and getattr(rf, check)(body)]
    if REPO_REFUSALS["unsafe_link"][1] in bad and ".media/" in body:  # путь своей картинки менять нельзя (Issue #806)
        bad.append("путь картинки из каталога .media не переписывайте: статью с такой картинкой этот сайт не примет")
    if any(rf._bad_chars(doc.meta.get(k, "")) for k in ("title", "description", "segment")):
        review("repo-markdown", "сайт клиента, куда статьи выходят через репозиторий, такую статью не примет: в title, "
               "description или segment есть управляющий или невидимый служебный знак, удалите его")
    if bad:
        review("repo-markdown", "сайт клиента, куда статьи выходят через репозиторий с текстом в markdown, такую статью "
               "не примет: " + "; ".join(bad))


PERSON_LABEL = re.compile(r"\b(?:ИМЯ|ЛИЧНОЕ)\d{1,3}\b")  # как LABEL в app/echo_api/labels.py, тест сверяет


def check_labels(doc: Doc, err):
    """Метка вместо имени человека из брифа или правок клиента: читатель увидел бы «ИМЯ1»."""
    if found := PERSON_LABEL.search(doc.text):
        err("person-label", f"в тексте метка «{found[0]}» вместо личных данных: напишите без имени («наш мастер»)")


def check_cliches(doc: Doc, review):
    text = "\n".join([doc.meta.get("title", ""), doc.meta.get("description", ""), body_without_sources(doc.body)])
    found = sorted({re.sub(r"\s+", " ", m.group(0)).strip().lower() for m in CLICHES.finditer(text)})
    if found:
        review("cliche", f"штампы: «{'», «'.join(found)}»: перепишите конкретно или уберите")


class Near:
    """С чем сверять статью клиента: другие его статьи, темы плана, страницы сайта. Готовится один раз на клиента, и статья
    сравнивается только с теми, с кем у нее есть общая основа запроса или общий кусок текста. Сравнение каждой с каждой
    росло квадратом числа статей (Issue #650). У остальных сходство ноль: при порогах больше нуля находки у них быть не может."""

    def __init__(self, c: Client, cfg: dict):
        self.c, self.cfg = c, cfg
        self.number = {id(a): i for i, a in enumerate(c.articles)}

    @functools.cached_property
    def _by_path(self) -> dict:
        return {(a.path.parent, a.path.stem): a for a in self.c.articles}

    def article(self, month: Path, stem: str | None) -> Doc | None:
        """Статья поста по папке месяца и имени файла."""
        return self._by_path.get((month, stem))

    @functools.cached_property
    def _covers(self) -> dict:
        """{пост: предметы двух обложек перед ним}."""
        posts = cover_order(self.c)
        return {id(v): [x.meta["cover"] for x in posts[max(0, i - 2):i]] for i, v in enumerate(posts)}

    def covers_before(self, doc: Doc) -> list:
        return self._covers[id(doc)]

    @functools.cached_property
    def names(self) -> set:
        """Все, на что может указывать «обновление <slug или URL>»."""
        out = {article_slug(a) for a in self.c.articles} | {a.path.stem for a in self.c.articles} | {s for s, _ in self.c.plan}
        for url, _, _ in self.c.site_pages:
            out |= {url, url.rstrip("/").rsplit("/", 1)[-1]}
        return out

    @functools.cached_property
    def _queries(self) -> tuple:
        """Запросы по порядку [(подпись, запрос, основы, имена страницы)] и {основа: номера запросов с ней}. Сначала статьи
        (номер запроса равен номеру статьи), затем план и страницы сайта."""
        rows = [(f"статья {a.rel}", a.meta.get("primary_query", ""), (article_slug(a), a.path.stem)) for a in self.c.articles]
        rows += [(f"тема плана {slug}", query, (slug,)) for slug, query in self.c.plan]
        for url, title, h1 in self.c.site_pages:
            names = (url, url.rstrip("/").rsplit("/", 1)[-1])
            rows += [(f"страница сайта {url} (title)", title, names), (f"страница сайта {url} (H1)", h1, names)]
        rows = [(label, query, query_stemset(query, self.cfg), names) for label, query, names in rows]
        where: dict = {}
        for i, row in enumerate(rows):
            for s in row[2]:
                where.setdefault(s, []).append(i)
        return rows, where

    def queries_like(self, doc: Doc, slug: str, qset: frozenset, update_target: str | None):
        """(подпись, запрос, основы) чужих запросов, которые могут дотянуть до порога сходства. Для этого общими должны быть
        не меньше need основ, значит хотя бы одна из len - need + 1 самых редких: слово, которое стоит во всех запросах
        клиента («кухня»), не заставляет сверять каждый с каждым."""
        rows, where = self._queries
        plan = range(len(self.c.articles), len(self.c.articles) + len(self.c.plan))
        need = math.ceil(min(self.cfg["query"]["similarity_review"], 1) * len(qset) - 1e-9)
        rare = sorted(qset, key=lambda s: (len(where.get(s, ())), s))[:len(qset) - need + 1]
        for i in sorted({i for s in rare for i in where.get(s, ())}):
            label, query, oset, names = rows[i]
            if i == self.number.get(id(doc)) or (update_target and update_target in names) or (i in plan and names[0] == slug):
                continue
            yield label, query, oset

    @functools.cached_property
    def _texts(self) -> tuple:
        """Число шинглов каждой статьи и для каждой статьи группы (номера статей, сколько шинглов есть ровно у них всех):
        общий для всех абзац это одна группа, а не сотня шинглов."""
        size = self.cfg["shingles"]["size"]
        sizes, first, shared = [], {}, {}
        for i, a in enumerate(self.c.articles):
            mine = shingles(body_without_sources(a.body), size)
            sizes.append(len(mine))
            for s in mine:
                j = first.setdefault(s, i)
                if j != i:
                    shared.setdefault(s, [j]).append(i)
        groups = [[] for _ in sizes]
        for group in Counter(map(tuple, shared.values())).items():
            for i in group[0]:
                groups[i].append(group)
        return sizes, groups

    def texts_like(self, doc: Doc, update_target: str | None):
        """(статья, доля общих шинглов от меньшего текста) для статей, у которых есть общие шинглы с этой."""
        sizes, groups = self._texts
        me, common = self.number[id(doc)], Counter()
        for group, n in groups[me]:
            for i in group:
                common[i] += n
        for i in sorted(common):
            o = self.c.articles[i]
            if i != me and not (update_target and update_target in (article_slug(o), o.path.stem)):
                yield o, common[i] / min(sizes[me], sizes[i])


def check_article(doc: Doc, c: Client, cfg: dict, today: dt.date, near: Near, out: list, added: bool = False):
    def err(code, msg):
        out.append(Finding("error", doc.rel, code, msg))

    def review(code, msg):
        out.append(Finding("review", doc.rel, code, msg))

    meta, body = doc.meta, doc.body
    slug = article_slug(doc)

    # 1. карточка
    for key in ("primary_query", "intent", "asset", "decision", "closest", "demand", "brief_sha", "ymyl"):
        if not meta.get(key, "").strip():
            err("card-field", f"нет обязательного поля карточки «{key}»")
    if meta.get("intent") and meta["intent"] not in INTENTS:
        err("card-format", f"intent «{meta['intent']}»: нужно одно из {', '.join(sorted(INTENTS))}")
    if meta.get("ymyl") and meta["ymyl"] not in YMYL:
        err("card-format", f"ymyl «{meta['ymyl']}»: нужно одно из {', '.join(sorted(YMYL))}")
    if len(meta.get("segment", "").strip()) > MAX_SEGMENT or re.search(r"[<>]", meta.get("segment", "")):
        err("card-format", f"segment: отрасль до {MAX_SEGMENT} знаков без < и >")
    if len(meta.get("service", "").strip()) > MAX_SERVICE or re.search(r"[<>]", meta.get("service", "")):
        err("card-format", f"service: услуга до {MAX_SERVICE} знаков без < и >")
    if meta.get("ymyl") in YMYL and meta["ymyl"] != "нет" and brief_specialist(c) is None:
        err("ymyl-specialist",
            f"ymyl «{meta['ymyl']}»: в облачном брифе клиента (content/{c.name}/brief-public.md) нет роли специалиста, "
            "который проверит текст. Добавьте в бриф строку «Специалист: <роль без имени, например практикующий врач>» "
            "(раздел «Опыт компании» или «Факты и ограничения»), выгрузите бриф заново и обновите brief_sha статьи; "
            "без роли статья блокируется (docs/CONTENT-QUALITY.md, раздел 4, пункт 7)")
    check_import_fields(doc, slug, today, added, err)
    check_ymyl_source(doc, c, slug, err, review)
    decision = meta.get("decision", "")
    update_target = None
    if decision:
        m = re.fullmatch(r"обновление\s+(\S+)", decision)
        if decision != "новая" and not m:
            err("card-format", f"decision «{decision}»: «новая» или «обновление <slug или URL>»")
        if m:
            update_target = m.group(1)
    demand = meta.get("demand", "")
    if demand and demand != "нет данных":
        dm = re.fullmatch(r"\d[\d\s]*,\s*Вордстат,\s*[^,]+,\s*[^,]+,\s*(\d{2})\.(\d{2})\.(\d{4})", demand)
        if not dm or not _valid_date(dm.group(3), dm.group(2), dm.group(1)):
            err("card-format", "demand: «<число>, Вордстат, <регион>, <период>, ДД.ММ.ГГГГ» или «нет данных»")
    sha = meta.get("brief_sha", "")
    if sha:
        if not re.fullmatch(r"[0-9a-f]{12}", sha):
            err("card-format", "brief_sha: 12 знаков 0-9a-f (первые 12 знаков sha256 брифа)")
        else:
            actual = [hashlib.sha256(p.read_bytes()).hexdigest()[:12] for p in c.brief_files if p.name.startswith("brief")]
            if actual and sha not in actual:
                review("brief-sha", f"brief_sha {sha} не совпадает с файлами брифа ({', '.join(actual)}): бриф менялся после написания?")
    channels = [x.strip().lower() for x in meta.get("channels", "site").split(",") if x.strip()]
    if channels and channels[0] != "site":
        err("card-format", "channels: «site» первым")
    for code in channels:
        if code not in ALL_CHANNELS:
            err("card-format", f"channels: неизвестный код «{code}»")
        elif code not in brief_channels(c.brief):
            err("channels", f"канала «{code}» нет среди каналов клиента в брифе (строка «channels: ...»)")

    # актив
    asset = meta.get("asset", "").strip()
    if asset and (len(asset) < 10 or norm_text(asset) in {"нет", "нет актива", "отсутствует", "n/a", "-", "—", "tbd", "todo"}):
        err("asset", f"актив статьи не описан: «{asset}». Нет актива: обновление или отказ, не новая страница")
    if asset:
        has_table = bool(re.search(r"^\s*\|.*\|\s*$\n^\s*\|?\s*:?-{2,}", body, re.M))
        has_list = bool(re.search(r"^\s*(?:[-*]|\d+\.)\s+\S", body, re.M))
        if "таблиц" in norm_text(asset) and not has_table:
            review("asset-missing", "актив назван таблицей, а таблицы в тексте нет")
        if re.search(r"чек-?лист|шаблон", norm_text(asset)) and not (has_list or has_table):
            review("asset-missing", "актив назван чек-листом или шаблоном, а списка или таблицы в тексте нет")
        if value_module().missing(asset, body, lambda s: word_stems([t for t in tokens(s) if t not in STOP_WORDS])):
            review("own-value", "asset обещает сведения компании, а в тексте нет числа или большей части этих слов брифа")

    # title, description, «ё», h1
    title = meta.get("title", "")
    if not title:
        err("title", "нет title")
    else:
        if not cfg["title"]["min"] <= len(title) <= cfg["title"]["max"]:
            err("title", f"title {len(title)} символов, нужно {cfg['title']['min']}-{cfg['title']['max']}")
        q = meta.get("primary_query", "")
        if q:
            qs = stems(t for t in tokens(q) if t not in STOP_WORDS)
            head = stems(tokens(title))[: len(qs) + 3]
            if len(q) <= cfg["title"]["max"]:
                if qs and not all(s in head for s in qs):
                    err("title-key", f"ключ «{q}» должен стоять в начале title (первые {len(qs) + 3} слов)")
            elif qs and (qs[0] not in head or 3 * sum(s in head for s in qs) < 2 * len(qs)):
                # ключ целиком в title не помещается: иначе title и title-key требуют несовместимого
                err("title-key", f"ключ «{q}» длиннее title: сократите его, в начале title (первые {len(qs) + 3} слов) "
                    "нужно не меньше двух третей значимых слов ключа, включая первое")
    if re.search(r"[<>]", title + meta.get("description", "")):
        err("title", "в title и description не должно быть знаков < и > (заголовок уходит на площадку как есть, импорт такой файл отклонит)")
    if "description" not in meta or not meta["description"]:
        err("description", "нет description")
    elif len(meta["description"]) > cfg["description"]["max"]:
        err("description", f"description {len(meta['description'])} символов, не больше {cfg['description']['max']}")
    if re.search(r"ё", doc.text, re.I):
        err("yo", "буква «ё» не используется")
    if re.search(r"^#\s", body, re.M):
        err("h1", "в тексте не должно быть заголовка первого уровня: title берется из front matter")

    # 2. цены
    src = sources_section(body)
    src_good, src_loose = source_parts(body)
    allowed = c.brief_money | money_values(src_good)
    visible = "\n".join([title, meta.get("description", ""), body_without_sources(body), src_loose])
    for val in sorted(money_values(visible) - allowed):
        err("price", f"сумма {val:g} (в любой валюте, цифрами или словами) не найдена в разделе «Цены» брифа и в строках «Источников»")
    # слова строк-источников читатель видит так же: суммы и числа в них разрешены, обещания и выдуманное нет
    check_claims(doc, c, visible + "\n" + src_good, err, review)

    # 3. конфликт запроса
    q = meta.get("primary_query", "")
    if q:
        qset = query_stemset(q, cfg)
        for label, cq, oset in near.queries_like(doc, slug, qset, update_target):
            if qset == oset:
                err("query-conflict", f"запрос «{q}» совпадает с «{cq}» ({label}): обновление вместо новой страницы или отказ")
            elif jaccard(qset, oset) >= cfg["query"]["similarity_review"]:
                review("query-similar", f"запрос «{q}» похож на «{cq}» ({label}), сходство основ {jaccard(qset, oset):.2f}")
    if update_target and update_target not in near.names:
        err("update-target", f"decision: обновление «{update_target}»: такой своей страницы нет среди статей, плана и site-pages.tsv")

    # 4. сходство текста
    for o, sim in near.texts_like(doc, update_target):
        if sim >= cfg["shingles"]["block"]:
            err("text-duplicate", f"текст совпадает с {o.rel} на {sim:.0%} шинглов (порог блока {cfg['shingles']['block']:.0%})")
        elif sim >= cfg["shingles"]["attention"]:
            review("text-similar", f"текст похож на {o.rel}: {sim:.0%} шинглов (порог внимания {cfg['shingles']['attention']:.0%})")

    check_spam(doc, cfg, review)
    check_cliches(doc, review)
    check_template(doc, review)
    check_labels(doc, err)

    # 5. источники
    check_sources(doc, src, cfg, today, c, out, err)

    facts = facts_module()
    said = sorted({n for n, sent in facts.sentences(doc.text) if facts.SERVICES.search(sent)})
    if len(said) >= SERVICE_LINES and not src_good:
        review("service-source", f"о чужих сервисах говорят строки {', '.join(map(str, said))}, а раздела «Источники» с адресами справки нет")

    check_link_schemes(doc, out)
    check_media(doc, out)

    # 6. ПДн
    for name in pii_findings(doc.text):
        err("pii", f"в тексте или front matter найдены персональные данные ({name})")

    # список проверяющему
    known_nums = c.brief_numbers | numbers_in(src_good)
    unknown = numbers_in("\n".join([title, meta.get("description", ""), without_rows(body_without_sources(body)), src_loose])) - known_nums
    if unknown:  # одной строкой: условный расчет дает десятки чисел, а ответ на них один
        where = number_lines(without_rows(doc.text), unknown)
        review("number", "нет в брифе и «Источниках»: " + ", ".join(f"{n} (строка {where[n]})" if n in where else n for n in sorted(unknown, key=_num_key)[:MAX_NUMBERS])
               + (f" и еще {len(unknown) - MAX_NUMBERS}" if len(unknown) > MAX_NUMBERS else "") + ". По каждому числу: «из брифа», «есть источник», «условный пример» (так и названо в тексте) или «удалить»")
    for phrase in LINK_PHRASES:
        for m in re.finditer(phrase, norm_text(body)):
            review("no-source-phrase", f"фраза «{m.group(0)}» без источника")
    own = brief_domain(c.brief)
    check_own_links(doc, c, own, review)
    for m in URL_RE.finditer(body_without_sources(body)):
        host = ascii_host(re.sub(r"^https?://([^/:?#]+).*", r"\1", m.group(0)))
        if EXAMPLE_HOST.search(host):
            continue
        if not own or not (host == own or host.endswith("." + own)):
            review("external-link", f"внешняя ссылка {m.group(0)} вне раздела «Источники»")


def check_import_fields(doc: Doc, slug: str, today: dt.date, added: bool, err):
    """Поля и пределы, без которых сервер файл не импортирует (importer.parse_article): CI и сервер проверяют одно и то же,
    иначе файл проходит CI, а доставка краснеет каждый час (A9-06)."""
    meta = doc.meta
    d = meta.get("date", "")
    if not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", d) or not _valid_date(*d.split("-")):
        err("date", f"date «{d}»: нужна существующая дата ГГГГ-ММ-ДД (сервер такой файл не импортирует)")
    elif added and dt.date.fromisoformat(d) < today:  # d проверена выше: ASCII-цифры, существующая дата
        err("date-past", f"date {d} раньше сегодняшней: новая статья выйдет сразу после согласования; дата не раньше "
                         "чем через 7 дней по плану (CONTENT-GENERATION.md)")
    if meta.get("status", "") not in STATUSES:
        err("status", f"status «{meta.get('status', '')}»: нужно published или draft (сервер такой файл не импортирует)")
    if not SLUG_RE.match(slug) or len(slug) > MAX_SLUG:
        err("slug", f"slug «{slug[:40]}»: латиница в нижнем регистре, цифры и дефисы, не длиннее {MAX_SLUG} (иначе сервер файл не импортирует)")
    if not doc.body.strip():
        err("body", "пустой текст статьи")
    elif weight_module().too_heavy(doc.body):
        err("body-heavy", "в тексте слишком много разметки, ссылок или строк: сервер такой файл не импортирует")
    if len(meta.get("title", "")) > MAX_TITLE_IMPORT or len(meta.get("description", "")) > MAX_TITLE_IMPORT:
        err("title", f"title или description длиннее {MAX_TITLE_IMPORT} знаков (сервер файл не импортирует)")
    channels = [x.strip().lower() for x in meta.get("channels", "site").split(",") if x.strip()]
    if len(set(channels)) != len(channels):
        err("card-format", "channels: коды без повторов (сервер такой файл не импортирует)")


def check_ymyl_source(doc: Doc, c: Client, slug: str, err, review):
    """Сверяем категорию карточки с планом, брифом и самой темой. Расхождение
    с планом блокируется; тема статьи из раздела ymyl при `ymyl: нет` и той же теме клиента в брифе блокируется. Только
    одно из двух (слово в статье или тематика брифа) идет проверяющему."""
    meta = doc.meta
    card = meta.get("ymyl", "")
    plan = c.plan_ymyl.get(slug) or c.plan_ymyl.get(meta.get("slug", "")) or c.plan_ymyl.get(doc.path.stem)
    if plan and plan not in YMYL:
        err("ymyl-plan", f"ymyl темы в plan.tsv «{plan}»: нужно одно из {', '.join(sorted(YMYL))}")
    elif plan and card and card in YMYL and plan != card:
        err("ymyl-plan", f"ymyl карточки «{card}» не совпадает с ymyl темы в plan.tsv «{plan}»")
    if card != "нет":  # «нет» в плане может быть значением по умолчанию, проверяем саму тему
        return
    text = " ".join([meta.get("primary_query", ""), meta.get("title", ""), meta.get("description", "")])
    st = set(word_stems(tokens(flat(text))))
    topic = c.brief_topics
    hits = ymyl_hits(text)
    for cat in sorted(topic - hits):  # тему без слов словаря («имплантация цена» у клиники) сверяет проверяющий
        review("ymyl-topic", f"тематика клиента в брифе относится к «{cat}», а в карточке ymyl: нет, хотя слов раздела в запросе, "
                             "title и description нет: оценить тему самому, «нет» в плане может быть значением по умолчанию")
    for cat in sorted(hits):
        strong = len(st & _YMYL_STEMSET[cat]) >= 2 or cat in topic  # два слова раздела или тема клиента из брифа
        if strong:
            err("ymyl-topic", f"тема статьи относится к «{cat}» (слова раздела в запросе, title или description"
                              + (", тематика клиента в брифе)" if cat in topic else ")") + ", а в карточке ymyl: нет. "
                              f"Поставьте ymyl «{cat}» в карточке и в строке темы plan.tsv (нужна роль специалиста в брифе) или переформулируйте тему")
        else:
            review("ymyl-topic", f"в запросе, title или description слово раздела ymyl «{cat}», а в карточке ymyl: нет: "
                                 "оценить тему самому по брифу, «нет» в плане может быть значением по умолчанию")


def check_forbidden(text: str, c: Client, err, review):
    """Запретные фразы и обещания из брифа: одно правило у статьи и у поста."""
    stem_line = _stem_line(text)
    for phrase in c.forbidden:
        if phrase_in(stem_line, phrase):
            err("forbidden-phrase", f"фраза «{phrase}» запрещена разделом брифа «Запретные слова и обещания»")
    for topic in banned_promises(text, c.forbidden_topics):
        err("forbidden-phrase", f"обещание про «{topic}» запрещено разделом брифа «Запретные слова и обещания»")
    if c.forbidden_manual:
        shown = "»; «".join(x[:120] for x in c.forbidden_manual[:10])
        review("forbidden-unparsed", f"указания брифа из раздела «Запретные слова и обещания» сверить самому: «{shown}»"
               + (f" и еще {len(c.forbidden_manual) - 10}" if len(c.forbidden_manual) > 10 else ""))


def check_claims(doc: Doc, c: Client, visible: str, err, review):
    """Обещания, запретные слова брифа, выдуманные отзывы и кейсы (раздел 4 CONTENT-QUALITY.md, п. 8-10)."""
    seen = set()
    for kind, frag in promises(visible):
        if (kind, frag) in seen:
            continue
        seen.add((kind, frag))
        if kind:
            err("promise", f"обещание ({kind}): «{frag}». Позиции, трафик и попадание в ответы нейросетей не обещаем (AGENTS.md)")
        else:
            review("promise-word", f"«{frag}»: проверить, что это не обещание и не недоказуемое «самый лучший»")
    check_forbidden(visible, c, err, review)
    for kind, frag in invented(visible, c.brief_stems):
        err("invented-claim", f"{kind}: «{frag}»: отзывы, кейсы, цитаты и «наши клиенты» только из брифа клиента")
    for kind, frag in claim_reviews(visible):
        review("claim", f"{kind}: «{frag}»: источник или «удалить»")


def _valid_date(y, m, d) -> bool:
    try:
        dt.date(int(y), int(m), int(d))
        return True
    except ValueError:
        return False


def shingles(text: str, size: int) -> set:
    words = tokens(re.sub(r"[#*_|>`\-]+", " ", MD_LINK_RE.sub(r"\1", text)))
    return {" ".join(words[i:i + size]) for i in range(max(0, len(words) - size + 1))}


def check_sources(doc, src, cfg, today, c, out, err):
    max_age = cfg["sources"]["max_age_days"]
    for line in src.splitlines():
        line = line.strip()
        if not line or not line.startswith(("-", "*")):
            continue
        has_link = bool(MD_LINK_RE.search(line) or URL_RE.search(line))
        if not has_link:
            err("source-link", f"строка источника без ссылки: «{line[:80]}»")
            continue
        m = CHECKED_RE.search(line)
        if not m:
            err("source-date", f"ссылка без даты проверки «проверено ДД.ММ.ГГГГ»: «{line[:80]}»")
            continue
        if not _valid_date(m.group(3), m.group(2), m.group(1)):
            err("source-date", f"дата проверки не существует: {m.group(0)}")
            continue
        d = dt.date(int(m.group(3)), int(m.group(2)), int(m.group(1)))
        if d > today:
            err("source-date", f"дата проверки {d:%d.%m.%Y} в будущем")
        elif (today - d).days > max_age:
            err("source-date", f"дата проверки {d:%d.%m.%Y} старше {max_age} дней: источник перепроверить")


# ---------- варианты (раздел 14.4) ----------

# «В статье:», «В этой статье разберем: ...» и строка из одного такого заголовка; «Таблица в статье: <адрес>» проходит
TOC_LINE = re.compile(r"(?im)(?:^|[.!?])\W*(?:(?:в (?:этой )?статье(?: \w+(?:ем|им|ете))?|из статьи вы узнаете)\s*(?::|\W*$)|содержание\W*$)")


def check_variant(doc: Doc, c: Client, cfg: dict, near: Near, out: list):
    def err(code, msg):
        out.append(Finding("error", doc.rel, code, msg))

    check_labels(doc, err)
    v = cfg["variants"]
    meta, body = doc.meta, doc.body
    m = re.fullmatch(r"(?P<stem>.+)\.(?P<code>[a-z]+)", doc.path.stem)
    if not m:
        err("variant-name", "имя файла варианта: NN-slug.<код>.md")
        return
    code = meta.get("channel", "")
    if code != m.group("code"):
        err("variant-meta", f"channel «{code}» не совпадает с кодом в имени файла «{m.group('code')}»")
    if code not in CHANNEL_LIMITS:
        err("variant-meta", f"channel «{code}»: нужно одно из {', '.join(sorted(CHANNEL_LIMITS))}")
        return
    month_dir = doc.path.parent.parent
    art = near.article(month_dir, meta.get("article"))
    if art is None or meta.get("article") != m.group("stem"):
        err("variant-article", f"article «{meta.get('article')}» не указывает на статью этого клиента в {month_dir.name}")
        return
    # строка channels в карточке не нужна: файл рядом со статьей и есть решение, а правка карточки сняла бы согласование
    # не блок: клиент убрал сеть из брифа, и готовый пост остановил бы доставку нового брифа. Лишнее не уйдет и так:
    # сервер отправляет только в подключенный канал с разрешением
    if code not in brief_channels(c.brief):
        out.append(Finding("review", doc.rel, "variant-channel", f"канала «{code}» нет в строке «channels» брифа: новый пост туда не нужен"))
    if meta.get("format", "") not in POST_FORMATS:
        err("variant-format", f"format «{meta.get('format', '')}»: нужно одно из {', '.join(POST_FORMATS)}")
    if any(TOC_LINE.search(line[:300]) for line in body.splitlines()):
        err("variant-toc", "оглавление «В статье» вместо пользы: дать сами советы (docs/SOCIAL-POSTS.md)")

    n_url = body.count("{{article_url}}")
    hidden = HIDDEN_LINK.search(body)
    if n_url != 1:
        err("variant-url", f"метка {{{{article_url}}}} должна быть ровно одна, найдено {n_url}")
    elif "]({{article_url}}" in body and (code != "tg" or not hidden):
        err("variant-url", "ссылку в словах «[слова]({{article_url}})» понимает только Telegram; слова в одну строку, без ** и скобок внутри")
    elif hidden:
        if body[:hidden.start()].count("**") % 2:
            err("variant-url", "ссылка в словах не может стоять внутри выделения **")
    elif not VARIANT_LINK.search(body.replace("**", "")):
        err("variant-url", "вокруг метки {{article_url}} нужны пробелы, после нее допустим и знак препинания: иначе площадка прочтет другой адрес")
    rest = body.replace("{{article_url}}", " ")
    if re.search(r"https?://|\bwww\.|\bt\.me/|\b[a-z0-9-]+\.[a-z]{2,}/", rest, re.I):
        err("variant-url", "в варианте есть адрес кроме метки {{article_url}}")

    # длина: UTF-16 после снятия разметки, ссылка по длине настоящего адреса плюс метки и запас
    # адрес, спрятанный в словах, читатель не видит: в длину он не входит
    plain = re.sub(r"\*\*(.+?)\*\*", r"\1", HIDDEN_LINK.sub(r"\1", body.strip()) if code == "tg" else body.strip())
    if code == "tg":  # публикатор ставит точку списка вместо «- »: длина та же, что у отправленного текста
        plain = re.sub(r"(?m)^- (?=\S)", "• ", plain)
    elif code != "vk":  # во ВКонтакте «- » в начале строки уходит как есть и входит в длину
        plain = re.sub(r"(?m)^\s*[-*]\s+", "", plain)
    domain = brief_domain(c.brief)
    slug = re.sub(r"^\d+-", "", m.group("stem"))
    dlen = len(domain) if domain else v["domain_fallback_len"]
    url_len = len(f"https://{'x' * dlen}/{slug}/") + len(
        f"?utm_source={code}&utm_medium=social&utm_campaign=echo&utm_content={'0' * 24}") + v["slug_reserve"]
    length = _utf16_len(plain.replace("{{article_url}}", "")) + url_len * plain.count("{{article_url}}")
    limit = CHANNEL_LIMITS[code]
    long_post = code == "tg" and length > limit
    if long_post and not LONG_POST[0] <= length <= LONG_POST[1]:
        err("variant-length", f"длина {length} (UTF-16), нужно {CHANNEL_MIN}-{limit} или развернутый текст {LONG_POST[0]}-{LONG_POST[1]}")
    elif not long_post and not CHANNEL_MIN <= length <= limit:
        err("variant-length", f"длина {length} (UTF-16, с адресом и метками), нужно {CHANNEL_MIN}-{limit} для «{code}»")
    elif code == "tg" and n_url == 1:
        link = "https://" + "x" * (url_len - 9) + "/"
        tp = telegram_module()
        try:
            tp.prepare_text(body.replace("{{article_url}}", link), link)
        except tp.PostError as e:
            err("variant-markup", f"публикатор Telegram такой пост не отправит: {e}")
    first = plain.splitlines()[0] if plain else ""
    if _utf16_len(first) > v["hook_max"]:
        err("variant-hook", f"зацепка (первая строка) {_utf16_len(first)} знаков, не больше {v['hook_max']}")
    if long_post:
        # заголовок материала Дзен берет из первого предложения поста
        ends = [e for e in _SENTENCE_END.finditer(first) if not _NOT_END.search(first[:e.start() + 1])]
        if ends or tokens(first) == tokens(art.meta.get("title", "")):
            err("long-title", "первая строка станет заголовком в Дзене: одно предложение, не повторяющее заголовок статьи")
        if not hidden:
            err("variant-url", "в развернутом посте ссылка прячется в слова: [слова]({{article_url}})")
        if not c.long_telegram:
            out.append(Finding("review", doc.rel, "variant-long", "развернутый пост нужен только клиенту с каналом в Дзене: обычному посту хватает 1000 знаков"))
        size = cfg["shingles"]["size"]
        mine = shingles(plain, size)
        copied = len(mine & shingles(body_without_sources(art.body), size)) / max(len(mine), 1)
        if copied >= LONG_COPY:
            err("long-copy", f"{copied:.0%} текста дословно из статьи (порог {LONG_COPY:.0%}): нужен самостоятельный текст, а не копия")
    if len(re.findall(r"#\w+", body)) > v["hashtags_max"]:
        err("variant-hashtags", f"хештегов больше {v['hashtags_max']}")

    if money_values(body):
        err("variant-price", "в варианте названа сумма (в любой валюте): цены только в статье (раздел 14.3, п. 7)")
    for kind, frag in promises(body):
        if kind:
            err("promise", f"обещание ({kind}): «{frag}». Позиции, трафик и попадание в ответы нейросетей не обещаем (AGENTS.md)")
    check_forbidden(body, c, err, lambda code, msg: out.append(Finding("review", doc.rel, code, msg)))
    for kind, frag in invented(body, c.brief_stems):
        err("invented-claim", f"{kind}: «{frag}»: отзывы, кейсы, цитаты и «наши клиенты» только из брифа клиента")
    said, promo = body.replace("**", ""), promo_module()
    sells = code in promo.SELLS  # ВКонтакте и Дзен: услуги компании продаем (docs/SOCIAL-POSTS.md, раздел 1а)
    if re.search(BUY_VERBS, norm_text(body)):
        err("variant-buy", "призыв «купить/заказать» в варианте запрещен (раздел 14.3, п. 7)")
    elif re.search(r"\bзаказ\w*", norm_text(body)):
        out.append(Finding("review", doc.rel, "variant-order-noun", "слово «заказ» без глагола: проверить, что это не призыв"))
    brand = promo.brand_of(domain or "")
    ad = (promo.CALL if sells else promo.AD).search(said)
    named = brand is not None and brand.search(said)
    if sells:
        if ad and meta.get("format") != "primer":  # в образце письма «отправьте нам» говорит читатель
            err("variant-call", f"призыв или скидка: «{ad.group(0)}». Об услуге рассказываем, но не зовем: призыв могут счесть рекламой без маркировки (docs/SOCIAL-POSTS.md, раздел 1а)")
        about = [s for s in re.split(r"(?<=[.!?…])\s+|\n", said) if promo.SELF.search(s) or (brand is not None and brand.search(s))]
        calls = [m.group(0) for rule in (promo.CALL, promo.CALL_MAYBE) for m in rule.finditer(said)]
        calls += [m.group(0) for s in about for m in promo.IMPERATIVE.finditer(s)]
        for rule, found, what in (("variant-call-maybe", calls, "проверить, что это не призыв к клиенту"),
                                  ("variant-boast", [m.group(0) for m in promo.BOAST.finditer(said)], "превосходство и сравнение только с доказательством, иначе убрать")):
            if found:
                out.append(Finding("review", doc.rel, rule, f"«{'», «'.join(dict.fromkeys(w.lower() for w in found))}»: {what}"))
        if not about:
            out.append(Finding("review", doc.rel, "variant-offer", "пост не говорит об услуге компании: в этой сети ее предлагаем (SOCIAL-POSTS.md, раздел 1а)"))
    elif ad and meta.get("format") != "primer":  # в образце письма «наша компания» это слова читателя
        err("variant-ad", f"похоже на рекламу: «{ad.group(0)}». В этой сети пост только информационный (docs/SOCIAL-POSTS.md, раздел 1а)")
    elif found := list(dict.fromkeys(m.group(0).lower() for rule in (promo.AD, promo.MAYBE) for m in rule.finditer(said))):
        out.append(Finding("review", doc.rel, "variant-ad-maybe", f"«{'», «'.join(found)}»: проверить, что это не реклама"))
    if named and not sells:  # не блок: адрес бывает обычным словом темы и меняется у вышедших постов
        out.append(Finding("review", doc.rel, "variant-brand", "названа компания клиента: оставить, только если это слово темы, а не она"))
    if any(line.count("**") % 2 or not all(p.strip() for p in line.split("**")[1::2]) for line in body.splitlines()) \
            or re.search("[\t\u061c\u200e\u200f\u202a-\u202e\u2066-\u2069]", body) \
            or (code == "vk" and VK_MENTION.search(said)):
        err("variant-markup", "площадка отвергнет пост: выделение ** парное и в одну строку, без табуляции, у ВКонтакте без @имя")
    extra = numbers_in(body) - numbers_in(art.body) - numbers_in(art.meta.get("title", ""))
    for n in sorted(extra):
        err("variant-number", f"число {n} есть в варианте, но нет в статье: новый факт сначала в статью")
    check_cover(doc, c, plain, near, out)
    check_link_schemes(doc, out)
    if re.search(r"ё", doc.text, re.I):
        err("yo", "буква «ё» не используется")
    for name in pii_findings(doc.text):
        err("pii", f"в варианте найдены персональные данные ({name})")
    for phrase in LINK_PHRASES:
        for mm in re.finditer(phrase, norm_text(body)):
            out.append(Finding("review", doc.rel, "no-source-phrase", f"фраза «{mm.group(0)}» без источника"))


_DIGIT_WORDS = ("", "од[ин]", "дв[аеу]", "тр[ие]", "четыр", "пят", "шест", "сем[ьи]", "вос[ье]м", "девят")


def check_cover(doc: Doc, c: Client, plain: str, near: Near, out: list):
    """Обложка поста (docs/SOCIAL-POSTS.md, раздел 9): слова честные и свои. Выполнено ли обещание, решает читающий."""
    def add(level, code, msg):
        out.append(Finding(level, doc.rel, code, msg))

    covers, tg = covers_module(), doc.meta.get("channel") == "tg"
    try:
        cover = covers.read(doc.meta)
    except covers.CoverError as e:
        add("error", "cover-spec", str(e))
        return
    if cover is None:
        if tg:
            add("review", "cover-missing", "у поста нет обложки: поля cover и cover_text")
        return
    if not tg:
        add("error", "cover-spec", "обложка есть только у поста tg: ВКонтакте показывает картинку страницы статьи")
        return
    scene, _, text = cover.partition(": ")
    said, first = text.replace("| ", ""), plain.splitlines()[0] if plain else ""
    bad = [covers.bait(said)] + [frag for kind, frag in promises(said) if kind]
    bad += [m.group(0) for rule in (promo_module().AD, re.compile(BUY_VERBS)) if (m := rule.search(norm_text(said)))]
    bad += [phrase for phrase in c.forbidden if phrase_in(_stem_line(said), phrase)] + list(banned_promises(said, c.forbidden_topics))
    if money_values(said) or any(bad):
        add("error", "cover-words", f"на обложке приманка, реклама, цена или обещание: «{next(filter(None, bad), said)}»")
    promo = promo_module()
    maybe, brand = promo.MAYBE.search(said), promo.brand_of(brief_domain(c.brief) or "")
    if maybe or (brand is not None and brand.search(said)):
        add("review", "cover-maybe", f"«{maybe.group(0) if maybe else said}» на обложке: проверить, что это не реклама и не имя компании")
    extra = numbers_in(said) - numbers_in(plain)  # меньше 10 общая проверка чисел не видит, а «7 ошибок» на обложке обещание
    extra |= {n for n in re.findall(r"(?<!\d)[1-9](?!\d)", said)
              if not re.search(rf"(?<!\d){n}(?!\d)|\b{_DIGIT_WORDS[int(n)]}", plain.lower())}
    if extra:
        add("error", "cover-number", f"числа {', '.join(map(str, sorted(extra)))} с обложки нет в посте")
    mine = set(word_stems(covers.words(norm_text(said)))) - _SERVICE_STEMS
    if mine <= set(word_stems(covers.words(norm_text(first)))):
        add("error", "cover-title", "слова обложки повторяют первую строку поста: нужны другие")
    if scene in near.covers_before(doc):
        add("review", "cover-repeat", f"предмет «{scene}» был на одной из двух прошлых обложек: возьмите другой")
    add("review", "cover-promise", f"обложка «{said}»: обещание с нее выполнено в первых абзацах поста?")


def cover_order(c: Client) -> list:
    """Посты tg клиента с обложкой по порядку выхода статей."""
    days = {(a.path.parent.name, a.path.stem): a.meta.get("date", "") for a in c.articles}
    return sorted((v for v in c.variants if v.meta.get("channel") == "tg" and v.meta.get("cover")),
                  key=lambda v: (days.get((v.path.parent.parent.name, v.path.name.split(".")[0]), ""), v.rel))


def cover_scenes(c: Client) -> list:
    """Предметы на обложках постов tg клиента по порядку выхода статей."""
    return [v.meta["cover"] for v in cover_order(c)]


def _utf16_len(s: str) -> int:
    return len(s.encode("utf-16-le")) // 2


def check_missing_variants(c: Client, targets: set, out: list):
    for art in c.articles:
        if art.rel not in targets:
            continue
        chans = [x.strip().lower() for x in art.meta.get("channels", "site").split(",") if x.strip()]
        for code in chans:
            if code == "site" or code not in CHANNEL_LIMITS:
                continue
            f = art.path.parent / "channels" / f"{art.path.stem}.{code}.md"
            if not f.exists():
                out.append(Finding("error", art.rel, "variant-missing", f"для канала «{code}» нет файла {f.relative_to(art.path.parent.parent).as_posix()}"))


def check_removed_articles(cdir: Path, changed: set, repo: Path | None, out: list):
    """Удаленный или переименованный файл статьи (Issue #619, аудит A12-01). Тему снимают `status: draft`, а не удалением:
    импорт полного снимка снимет статью без файла (`withdrawn file_removed`), но начатую не снимет (отказ, решает
    человек), вышедшая останется вышедшей, а переименование дает новую статью на новое согласование. Смену поля `slug`
    внутри файла эта строка не видит (ее ловит только импорт). Согласована
    ли статья, CI не знает, поэтому строка проверяющему, а не блокирующая: до согласования удаление и переименование
    обычны (пересборка плана)."""
    prefix = rel_path(cdir, repo) + "/"
    for x in sorted(changed):
        tail = x[len(prefix):] if x.startswith(prefix) else ""
        if re.fullmatch(r"\d{4}-\d{2}/[^/]+\.md", tail) and not ((repo or ROOT) / x).exists():
            out.append(Finding("review", x, "article-removed",
                               "файл статьи удален или переименован: тему снимают статусом draft; импорт снимет статью "
                               "без файла, пока публикация не начата (начатую решает человек, вышедшая остается), "
                               "переименованную клиент согласует заново"))


# ---------- запуск ----------

def changed_files(base: str, repo: Path | None = None) -> set:
    """Добавленные, измененные и удаленные файлы content/ (переименование это удаление и добавление: исчезнувший
    файл цен или брифа меняет входные данные клиента). -z: имена с кириллицей не превращаются в «\\320...»."""
    res = subprocess.run(
        ["git", "diff", "--name-only", "-z", "--no-renames", "--diff-filter=AMDT", f"{base}...HEAD", "--", "content", "ech.sha"],
        cwd=repo or ROOT, capture_output=True, text=True, check=True)
    return {x for x in res.stdout.split("\0") if x}


def added_files(base: str, repo: Path | None = None) -> set:
    """Файлы content/, которых нет в base (новые статьи): у них дата в прошлом это ошибка, у старых нет (Issue #632)."""
    res = subprocess.run(
        ["git", "diff", "--name-only", "-z", "--no-renames", "--diff-filter=A", f"{base}...HEAD", "--", "content"],
        cwd=repo or ROOT, capture_output=True, text=True, check=True)
    return {x for x in res.stdout.split("\0") if x}


# ---------- входные данные клиента (Issue #376) ----------

# Что в статье зависит от входных данных клиента, а не от ее текста: цены и числа (бриф, файл цен, «Источники»), каналы
# (бриф), конфликт запроса и цель обновления (план, страницы сайта, другие статьи), длина варианта (домен брифа).
# Остальные проверки (источник старше 180 дней, ПДн, title) от входных данных не зависят и неизмененную статью не
# трогают: старые статьи не ломают чужие PR (CONTENT-QUALITY, раздел 4, п. 5).
INPUT_CODES = {"price", "channels", "query-conflict", "update-target", "variant-length", "variant-missing", "ymyl-specialist",
               "forbidden-phrase", "ymyl-plan", "ymyl-topic", "invented-claim"}
INPUT_PLAN_FILES = {"plan.tsv", "site-pages.tsv"}


def is_input_name(name: str) -> bool:
    """Файлы, которые load_client читает как входные данные клиента."""
    return (name.startswith("brief") and name.endswith(".md")) or name.startswith("prices") or name in INPUT_PLAN_FILES


def changed_inputs(cdir: Path, content: Path, changed: set, repo: Path | None = None) -> list:
    """Измененные, добавленные или удаленные входные файлы клиента и общий файл порогов (если он менялся)."""
    prefix = rel_path(cdir, repo) + "/"
    own = sorted(x for x in changed if x.startswith(prefix) and "/" not in x[len(prefix):] and is_input_name(x[len(prefix):]))
    # удаленная статья или вариант: у неизмененной статьи может остаться висячая цель `обновление <slug>` или пропасть
    # вариант канала (приемка PR 389)
    gone = sorted(x for x in changed if x.startswith(prefix) and x.endswith(".md")
                  and re.match(r"\d{4}-\d{2}/", x[len(prefix):]) and not ((repo or ROOT) / x).exists())
    # общие правила: content/quality.toml в ech; в закрытом репозитории правила и пороги приходят из ech по ech.sha
    # (решение 83, docs/CONTENT-REPO.md), их смена это PR, меняющий только ech.sha
    shared = [x for x in (rel_path(content / "quality.toml", repo), "ech.sha") if x in changed]
    return own + gone + shared


def is_released(doc: Doc, today: dt.date) -> bool:
    """Статья выходит или вышла: `status: published` и дата календаря не позже сегодня. Черновик, будущая дата,
    пустая или неверная дата это будущий выпуск: его можно править и он блокируется. Сервер знает точнее (строка
    publication), CI видит только файл."""
    if doc.meta.get("status") != "published":
        return False
    try:
        return dt.date.fromisoformat(doc.meta.get("date", "")) <= today
    except ValueError:
        return False


def recheck_untouched(c: Client, targets_a: set, targets_v: set, inputs: list, cfg: dict, today: dt.date, near: Near, out: list):
    """Перепроверка статей и вариантов, которых PR не менял, после смены входных данных клиента. Блок только по
    зависящим от них правилам (INPUT_CODES). Будущий выпуск блокируется. Выпущенная статья не блокируется (ее новый текст
    сервер не принимает, решение 33; иначе PR с новой ценой нельзя было бы влить): строка в списке проверяющему
    `refresh-needed`, по ней создается задача обновления. Список проверяющему самой статьи не повторяется, кроме brief-sha."""
    found: list = []
    for a in c.articles:
        if a.rel not in targets_a:
            check_article(a, c, cfg, today, near, found)
    for v in c.variants:
        if v.rel not in targets_v:
            check_variant(v, c, cfg, near, found)
    check_missing_variants(c, {a.rel for a in c.articles if a.rel not in targets_a}, found)
    released = {a.rel: is_released(a, today) for a in c.articles}
    for v in c.variants:
        parent = near.article(v.path.parent.parent, v.meta.get("article"))
        released[v.rel] = parent is not None and released[parent.rel]
    for f in found:
        if f.level == "error" and f.code in INPUT_CODES:
            if released.get(f.file):
                if f.code == "ymyl-specialist":
                    todo = ("вернуть строку «Специалист: <роль>» в бриф клиента или снять статью "
                            "(до выхода правится в этом же PR)")
                else:
                    todo = "создать задачу обновления (до выхода правится в этом же PR)"
                out.append(Finding("review", f.file, "refresh-needed",
                                   f"[{f.code}] {f.message}. Выпущенная статья устарела после смены входных данных: "
                                   + todo))
            else:
                out.append(Finding("error", f.file, f.code, f"{f.message} (после смены входных данных клиента: "
                                                          f"{', '.join(Path(x).name for x in inputs)})"))
        elif f.level == "review" and f.code == "brief-sha":
            out.append(f)


def run(content: Path = CONTENT, changed: set | None = None, today: dt.date | None = None, cfg: dict | None = None,
        repo: Path | None = None, added: set | None = None):
    """Возвращает список Finding. changed=None: проверить все файлы; иначе только перечисленные (пути от корня репозитория
    repo, по умолчанию этого)."""
    today = today or (dt.datetime.now(dt.timezone.utc) + dt.timedelta(hours=3)).date()
    cfg = cfg or load_config(content / "quality.toml")
    findings: list = []
    if not content.is_dir():
        return findings
    for cdir in sorted(p for p in content.iterdir() if p.is_dir()):
        c = load_client(cdir, findings, repo)
        near = Near(c, cfg)
        touched = media_articles(changed) if changed is not None else set()  # изменилась только картинка статьи
        targets_a = {a.rel for a in c.articles if changed is None or a.rel in changed or a.rel in touched}
        targets_v = {v.rel for v in c.variants if changed is None or v.rel in changed}
        for a in c.articles:
            if a.rel in targets_a:
                check_article(a, c, cfg, today, near, findings, added=bool(added) and a.rel in added)
        for v in c.variants:
            if v.rel in targets_v:
                check_variant(v, c, cfg, near, findings)
        check_duplicate_slugs(c, targets_a, findings)
        check_source_titles(c, added or set(), findings)
        check_orphan_media(c, changed, repo, findings)
        check_missing_variants(c, targets_a, findings)
        check_prices_files(c, changed, repo, findings)
        check_extra_briefs(c, changed, repo, findings)
        if changed is not None:
            check_removed_articles(cdir, changed, repo, findings)
        inputs = changed_inputs(cdir, content, changed, repo) if changed is not None else []
        if inputs:
            findings.append(Finding("review", rel_path(cdir, repo), "inputs-changed",
                                    f"изменились входные данные клиента ({', '.join(Path(x).name for x in inputs)}): "
                                    "перепроверены все статьи и варианты клиента, а не только измененные"))
            recheck_untouched(c, targets_a, targets_v, inputs, cfg, today, near, findings)
    return findings


def check_source_titles(c: Client, added: set, out: list):
    """Новая статья и новый пост не берут заголовок чужого материала, который читали при месячном разборе
    (docs/TOPIC-RESEARCH.md). Вышедшее раньше не проверяется: похожий чужой материал мог появиться после нас."""
    docs = [d for d in c.articles + c.variants if d.rel in added]
    foreign = []
    for folder, key in (("research", "materials"), ("reach", "posts")):  # разбор и записи замера ниши (docs/NICHE-REACH.md)
        for path in sorted((c.dir / folder).glob("*.json")) if docs else []:
            try:
                foreign += [m["title"] for m in json.loads(path.read_text(encoding="utf-8"))[key] if isinstance(m["title"], str)]
            except (OSError, ValueError, KeyError, TypeError, RecursionError):
                continue  # испорченный файл статьи не держит: его судят check_research.py и niche_reach.py
    for doc in docs if foreign else []:
        lines = [x for x in doc.body.splitlines() if x.strip()]
        heads = [doc.meta.get("title", ""), *lines[:1], *(x for x in lines[1:] if x.startswith("#"))]
        article = next((a for a in c.articles if a.path.stem == doc.meta.get("article")), doc)
        query = article.meta.get("primary_query", "")
        for line in [x for x in heads if research_module().copied(x, foreign, query)]:
            out.append(Finding("error", doc.rel, "source-title", f"строка «{line[:80]}» повторяет заголовок чужого материала из "
                               "месячного разбора: взять вопрос, а сказать своими словами (docs/TOPIC-RESEARCH.md)"))


def check_duplicate_slugs(c: Client, targets_a: set, out: list):
    """Одинаковый slug у двух файлов клиента: сервер отвергает оба (importer._duplicate_slugs), CI это пропускал."""
    seen: dict = {}
    for a in c.articles:
        seen.setdefault(article_slug(a), []).append(a.rel)
    for slug, rels in seen.items():
        if len(rels) > 1:
            for rel in rels:
                if rel in targets_a:
                    out.append(Finding("error", rel, "slug-dup", f"slug «{slug[:40]}» есть у нескольких файлов клиента "
                                       f"({', '.join(sorted(rels))[:200]}): сервер отвергает все файлы с повтором, slug менять в одном"))


def check_prices_files(c: Client, changed: set | None, repo: Path | None, out: list):
    """Файл цен в каталоге клиента: загрузить его в продукте негде (цены клиент вносит полем «Цены» облачного брифа), а
    положенный руками файл минует проверку ПДн, просмотр владельцем и журнал выгрузки (решение 87; A9-12). Новый или
    измененный файл цен блокируется; при полной проверке без --base (старый файл) идет проверяющему."""
    for p in c.prices_files:
        rel = rel_path(p, repo)
        if changed is None:
            out.append(Finding("review", rel, "prices-file", "файл цен лежит в репозитории вне журнала выгрузки брифа: "
                               "перенести цены в раздел «Цены» облачного брифа и удалить файл"))
        elif rel in changed:
            out.append(Finding("error", rel, "prices-file", "файл цен добавлять и менять нельзя: цены только в разделе «Цены» "
                               "облачного брифа клиента (кабинет, выгрузка с просмотром владельца); файл, положенный руками, "
                               "минует проверку ПДн и журнал выгрузки (решение 87)"))


def check_extra_briefs(c: Client, changed: set | None, repo: Path | None, out: list):
    """Облачный бриф это только `brief-public.md` (его выгружает кабинет с проверкой ПДн, просмотром владельца и журналом).
    Другой `brief*.md` положен руками: его «Цены» стали бы разрешенными, а «Запретные слова» исчезли бы из проверки.
    Новый или измененный блокируется; старый при полной проверке идет проверяющему (Issue #632, A9-12)."""
    for p in c.extra_briefs:
        rel = rel_path(p, repo)
        if changed is None:
            out.append(Finding("review", rel, "brief-file", "в каталоге клиента лишний brief*.md: брифом считается только "
                               "brief-public.md из выгрузки кабинета; перенести данные в бриф и удалить файл"))
        elif rel in changed:
            out.append(Finding("error", rel, "brief-file", "брифом считается только brief-public.md (выгрузка кабинета с проверкой "
                               "ПДн и журналом); другой brief*.md, положенный руками, давал бы обход цен и запретных слов"))


def report(findings: list) -> str:
    errors = [f for f in findings if f.level == "error"]
    reviews = [f for f in findings if f.level == "review"]
    lines = []
    if errors:
        lines.append(f"## Блокирующие нарушения ({len(errors)})")
        lines += [f"- `{f.file}` [{f.code}]: {f.message}" for f in errors]
    if reviews:
        lines.append(f"## Список проверяющему ({len(reviews)}): ответить по каждой строке «из брифа», «есть источник», «условный пример» или «удалить»")
        lines += [f"- `{f.file}` [{f.code}]: {f.message}" for f in reviews]
    if not lines:
        lines.append("Нарушений нет.")
    return "\n".join(lines)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--repo", help="корень git-репозитория с content/ (по умолчанию этот); для закрытого репозитория клиентов")
    ap.add_argument("--content", help="каталог content/ (по умолчанию <repo>/content)")
    ap.add_argument("--config", help="пороги и словари (по умолчанию <content>/quality.toml)")
    ap.add_argument("--base", help="git-ссылка: проверять только файлы content/, измененные относительно нее")
    ap.add_argument("--no-date-past", action="store_true",
                    help="не блокировать дату в прошлом у новых статей (доставка и проверка после слияния: статья уже согласована)")
    ap.add_argument("--today", help="ГГГГ-ММ-ДД (для тестов); по умолчанию сегодня по Москве")
    args = ap.parse_args(argv)
    today = dt.date.fromisoformat(args.today) if args.today else None
    repo = Path(args.repo).resolve() if args.repo else None
    content = Path(args.content).resolve() if args.content else (repo / "content" if repo else CONTENT)
    if args.config and not Path(args.config).is_file():  # молча взять умолчания вместо закрепленных порогов нельзя
        print(f"нет файла порогов {args.config}", file=sys.stderr)
        return 2
    cfg = load_config(Path(args.config)) if args.config else None
    changed = changed_files(args.base, repo) if args.base else None
    # дата в прошлом у новой статьи это ошибка PR (в том числе PR генерации, который проверку запускает через
    # workflow_dispatch); при доставке (флаг --no-date-past) и после слияния (push, расписание) такая статья уже согласована
    # и влита, ее дата не повод остановить доставку
    event = os.environ.get("GITHUB_EVENT_NAME")
    off = args.no_date_past or event in ("push", "schedule")
    added = added_files(args.base, repo) if args.base and not off else None
    findings = run(content, changed, today, cfg, repo, added)
    text = report(findings)
    print(text)
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a", encoding="utf-8") as fh:
            fh.write("# Проверка статей\n" + text + "\n")
    if os.environ.get("GITHUB_ACTIONS"):
        for f in findings:
            if f.level == "error":
                print(f"::error file={f.file}::[{f.code}] {f.message}")
    n = len([f for f in findings if f.level == "error"])
    if changed is not None:
        print(f"\nПроверено файлов: {len(changed)} (изменены относительно {args.base}); блокирующих: {n}")
    # последняя строка: только счетчики, без имен (ее читает доставка content-deliver.yml для публичного журнала, Issue #618)
    print(f"Итог: блокирующих {n}, проверяющему {len([f for f in findings if f.level == 'review'])}")
    return 1 if n else 0


if __name__ == "__main__":
    sys.exit(main())
