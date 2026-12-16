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
import datetime as dt
import hashlib
import html
import os
import re
import subprocess
import sys
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

import snowballstemmer

ROOT = Path(__file__).resolve().parent.parent
CONTENT = ROOT / "content"

INTENTS = {"обучение", "сравнение", "покупка", "навигация"}
YMYL = {"нет", "медицина", "право", "финансы", "безопасность"}
CHANNEL_LIMITS = {"tg": 1000, "max": 1000, "vk": 1500, "ok": 1500, "dzen": 1500}
CHANNEL_MIN = 200
ALL_CHANNELS = {"site"} | set(CHANNEL_LIMITS)

DEFAULTS = {
    "title": {"min": 50, "max": 60},
    "description": {"max": 160},
    "shingles": {"size": 5, "attention": 0.25, "block": 0.5},
    "query": {"similarity_review": 0.6, "geo_extra": [], "commercial_extra": []},
    "sources": {"max_age_days": 180},
    "variants": {"hook_max": 100, "hashtags_max": 3, "domain_fallback_len": 30, "slug_reserve": 10},
}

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
    r"по данным исследований", r"исследования показывают", r"эксперты считают", r"статистик\w*",
    r"согласно исследованиям", r"ученые доказали",
]
# глагольные формы; существительное «заказ», «заказа» не блок, а список проверяющему
BUY_VERBS = (r"\b(?:купи\w*|покупа(?:й\w*|ем|ет|ют|ть)\b|закаж\w*|заказа(?:ть|л\w*|ем|ет|ют|йте|й)\b"
             r"|заказыва\w*|оформ\w*\s+заказ\w*)")

_stemmer = snowballstemmer.stemmer("russian")

NUM = r"\d{1,3}(?:[   ]\d{3})+(?:[.,]\d+)?|\d+(?:[.,]\d+)?"
RUB = r"(?:руб(?![а-яё])|рубл[а-яё]*|₽)"
AMOUNT_RE = re.compile(
    rf"(?P<a>{NUM})(?:\s*[-–—]\s*(?P<b>{NUM}))?\s*(?P<m>тыс(?:яч[а-яё]*)?\.?|млн\.?|млрд\.?|к(?![а-яё]))?\s*{RUB}",
    re.IGNORECASE,
)
AMOUNT_PREFIX_RE = re.compile(rf"₽\s*(?P<a>{NUM})")

EMAIL_RE = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
PHONE_RE = re.compile(r"(?<![\w.])(?:\+7|8)[\s\-]*\(?\d{3}\)?[\s\-]*\d{3}[\s\-]*\d{2}[\s\-]*\d{2}(?!\d)")
INN_RE = re.compile(r"\bинн\b[\s:№]*\d{10}(?:\d{2})?\b", re.IGNORECASE)
SNILS_RE = re.compile(r"\b\d{3}-\d{3}-\d{3}[ -]\d{2}\b")
PASSPORT_RE = re.compile(r"\bпаспорт\w*[^.\n]{0,20}?\b\d{2}\s?\d{2}\s*(?:№|номер)?\s*\d{6}\b", re.IGNORECASE)
ADDRESS_RE = re.compile(
    r"\b(?:ул\.|улица|пр-т|проспект|пер\.|переулок|шоссе|бульвар|б-р)\s+[А-ЯЁA-Z][\w\-]+[^.\n]{0,25}?,?\s*(?:д\.|дом)\s*\d+",
    re.IGNORECASE,
)
PII_RULES = [
    ("email", EMAIL_RE), ("телефон", PHONE_RE), ("ИНН", INN_RE), ("СНИЛС", SNILS_RE),
    ("паспорт", PASSPORT_RE), ("адрес", ADDRESS_RE),
]

URL_RE = re.compile(r"https?://[^\s)\]>]+", re.IGNORECASE)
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


def stems(words) -> list:
    return _stemmer.stemWords(list(words))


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
    return frozenset(s for s in stems(toks) if s not in drop)


def jaccard(a: frozenset, b: frozenset) -> float:
    return len(a & b) / len(a | b) if a | b else 0.0


def sources_section(body: str) -> str:
    m = re.search(r"^##\s+Источники\s*$(.*?)(?=^##\s|\Z)", body, re.S | re.M)
    return m.group(1) if m else ""


def body_without_sources(body: str) -> str:
    return re.sub(r"^##\s+Источники\s*$.*?(?=^##\s|\Z)", "", body, flags=re.S | re.M)


def to_float(num: str) -> float:
    return float(re.sub(r"[   ]", "", num).replace(",", "."))


def rub_amounts(text: str) -> set:
    """Множество сумм в рублях (число, тыс., млн., диапазоны) как значения, а не как написание."""
    out = set()
    for m in AMOUNT_RE.finditer(text):
        mult = 1.0
        if m.group("m"):
            mult = _mult_key(m.group("m"))
        for g in ("a", "b"):
            if m.group(g):
                out.add(round(to_float(m.group(g)) * mult, 2))
    for m in AMOUNT_PREFIX_RE.finditer(text):
        out.add(round(to_float(m.group("a")), 2))
    return out


def _mult_key(raw: str) -> float:
    low = raw.lower()
    if low.startswith("тыс") or low == "к":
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


def pii_findings(text: str):
    for name, rx in PII_RULES:
        if rx.search(text):
            yield name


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
            c.brief += "\n" + p.read_text(encoding="utf-8")
            c.brief_files.append(p)
    for month in sorted(d for d in cdir.iterdir() if d.is_dir() and re.fullmatch(r"\d{4}-\d{2}", d.name)):
        for p, bucket in [(f, c.articles) for f in md_files(month)] + [(f, c.variants) for f in md_files(month / "channels")]:
            rel = rel_path(p, repo)
            raw = p.read_bytes()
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
    sp = cdir / "site-pages.tsv"
    if sp.exists():
        for line in sp.read_text(encoding="utf-8").splitlines():
            if line.strip() and not line.startswith("#"):
                parts = (line.split("\t") + ["", ""])[:3]
                c.site_pages.append(tuple(x.strip() for x in parts))
    return c


def article_slug(doc: Doc) -> str:
    return doc.meta.get("slug") or re.sub(r"^\d+-", "", doc.path.stem)


def brief_domain(brief: str) -> str | None:
    m = re.search(r"(?im)^\s*[-*]?\s*(?:domain|домен|сайт)\s*:\s*(?:https?://)?([a-z0-9.-]+\.[a-z]{2,})", brief)
    return m.group(1).lower() if m else None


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


def check_article(doc: Doc, c: Client, cfg: dict, today: dt.date, others: list, out: list):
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
    if meta.get("ymyl") in YMYL and meta["ymyl"] != "нет" and brief_specialist(c) is None:
        err("ymyl-specialist",
            f"ymyl «{meta['ymyl']}»: в облачном брифе клиента (content/{c.name}/brief-public.md) нет роли специалиста, "
            "который проверит текст. Добавьте в бриф строку «Специалист: <роль без имени, например практикующий врач>» "
            "(раздел «Опыт компании» или «Факты и ограничения»), выгрузите бриф заново и обновите brief_sha статьи; "
            "без роли статья блокируется (docs/CONTENT-QUALITY.md, раздел 4, пункт 7)")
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
            if qs and not all(s in head for s in qs):
                err("title-key", f"ключ «{q}» должен стоять в начале title (первые {len(qs) + 3} слов)")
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
    allowed = rub_amounts(c.brief) | rub_amounts(src)
    visible = "\n".join([title, meta.get("description", ""), body_without_sources(body)])
    for val in sorted(rub_amounts(visible) - allowed):
        err("price", f"сумма {val:g} руб не найдена в брифе, файле цен и строках «Источников»")

    # 3. конфликт запроса
    q = meta.get("primary_query", "")
    if q:
        qset = query_stemset(q, cfg)
        review_thr = cfg["query"]["similarity_review"]
        cands = []
        for o in others:
            if o is doc:
                continue
            oslug = article_slug(o)
            if update_target and update_target in (oslug, o.path.stem):
                continue
            cands.append((f"статья {o.rel}", o.meta.get("primary_query", "")))
        for pslug, pquery in c.plan:
            if pslug == slug or (update_target and update_target == pslug):
                continue
            cands.append((f"тема плана {pslug}", pquery))
        for url, ptitle, ph1 in c.site_pages:
            if update_target and update_target in (url, url.rstrip("/").rsplit("/", 1)[-1]):
                continue
            cands.append((f"страница сайта {url} (title)", ptitle))
            cands.append((f"страница сайта {url} (H1)", ph1))
        for label, cq in cands:
            oset = query_stemset(cq, cfg)
            if not qset or not oset:
                continue
            if qset == oset:
                err("query-conflict", f"запрос «{q}» совпадает с «{cq}» ({label}): обновление вместо новой страницы или отказ")
            elif jaccard(qset, oset) >= review_thr:
                review("query-similar", f"запрос «{q}» похож на «{cq}» ({label}), сходство основ {jaccard(qset, oset):.2f}")
    if update_target:
        known = {article_slug(o) for o in others} | {o.path.stem for o in others} | {s for s, _ in c.plan}
        known |= {u for u, _, _ in c.site_pages} | {u.rstrip("/").rsplit("/", 1)[-1] for u, _, _ in c.site_pages}
        if update_target not in known:
            err("update-target", f"decision: обновление «{update_target}»: такой своей страницы нет среди статей, плана и site-pages.tsv")

    # 4. сходство текста
    size = cfg["shingles"]["size"]
    mine = shingles(body_without_sources(body), size)
    for o in others:
        if o is doc or (update_target and update_target in (article_slug(o), o.path.stem)):
            continue
        theirs = shingles(body_without_sources(o.body), size)
        if not mine or not theirs:
            continue
        sim = len(mine & theirs) / min(len(mine), len(theirs))
        if sim >= cfg["shingles"]["block"]:
            err("text-duplicate", f"текст совпадает с {o.rel} на {sim:.0%} шинглов (порог блока {cfg['shingles']['block']:.0%})")
        elif sim >= cfg["shingles"]["attention"]:
            review("text-similar", f"текст похож на {o.rel}: {sim:.0%} шинглов (порог внимания {cfg['shingles']['attention']:.0%})")

    # 5. источники
    check_sources(doc, src, cfg, today, c, out, err)

    check_link_schemes(doc, out)

    # 6. ПДн
    for name in pii_findings(doc.text):
        err("pii", f"в тексте или front matter найдены персональные данные ({name})")

    # список проверяющему
    known_nums = numbers_in(c.brief) | numbers_in(src)
    for n in sorted(numbers_in("\n".join([title, meta.get("description", ""), body_without_sources(body)])) - known_nums):
        review("number", f"число {n} не найдено в брифе и «Источниках»: «из брифа», «есть источник» или «удалить»")
    for phrase in LINK_PHRASES:
        for m in re.finditer(phrase, norm_text(body)):
            review("no-source-phrase", f"фраза «{m.group(0)}» без источника")
    own = brief_domain(c.brief)
    for m in URL_RE.finditer(body_without_sources(body)):
        host = re.sub(r"^https?://([^/:?#]+).*", r"\1", m.group(0)).lower()
        if not own or not (host == own or host.endswith("." + own)):
            review("external-link", f"внешняя ссылка {m.group(0)} вне раздела «Источники»")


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

def check_variant(doc: Doc, c: Client, cfg: dict, out: list):
    def err(code, msg):
        out.append(Finding("error", doc.rel, code, msg))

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
    art = next((a for a in c.articles if a.path.parent == month_dir and a.path.stem == meta.get("article")), None)
    if art is None or meta.get("article") != m.group("stem"):
        err("variant-article", f"article «{meta.get('article')}» не указывает на статью этого клиента в {month_dir.name}")
        return
    art_channels = [x.strip().lower() for x in art.meta.get("channels", "site").split(",") if x.strip()]
    if code not in art_channels:
        err("variant-orphan", f"канала «{code}» нет в channels статьи: удалить файл варианта")

    n_url = body.count("{{article_url}}")
    if n_url != 1:
        err("variant-url", f"метка {{{{article_url}}}} должна быть ровно одна, найдено {n_url}")
    rest = body.replace("{{article_url}}", " ")
    if re.search(r"https?://|\bwww\.|\bt\.me/|\b[a-z0-9-]+\.[a-z]{2,}/", rest, re.I):
        err("variant-url", "в варианте есть адрес кроме метки {{article_url}}")

    # длина: UTF-16 после снятия разметки, ссылка по длине настоящего адреса плюс метки и запас
    plain = re.sub(r"\*\*(.+?)\*\*", r"\1", body.strip())
    plain = re.sub(r"(?m)^\s*[-*]\s+", "", plain)
    domain = brief_domain(c.brief)
    slug = re.sub(r"^\d+-", "", m.group("stem"))
    dlen = len(domain) if domain else v["domain_fallback_len"]
    url_len = len(f"https://{'x' * dlen}/{slug}/") + len(
        f"?utm_source={code}&utm_medium=social&utm_campaign=echo&utm_content={'0' * 24}") + v["slug_reserve"]
    length = _utf16_len(plain.replace("{{article_url}}", "")) + url_len * n_url
    limit = CHANNEL_LIMITS[code]
    if not CHANNEL_MIN <= length <= limit:
        err("variant-length", f"длина {length} (UTF-16, с адресом и метками), нужно {CHANNEL_MIN}-{limit} для «{code}»")
    first = plain.splitlines()[0] if plain else ""
    if _utf16_len(first) > v["hook_max"]:
        err("variant-hook", f"зацепка (первая строка) {_utf16_len(first)} знаков, не больше {v['hook_max']}")
    if len(re.findall(r"#\w+", body)) > v["hashtags_max"]:
        err("variant-hashtags", f"хештегов больше {v['hashtags_max']}")

    if rub_amounts(body):
        err("variant-price", "в варианте названа сумма в рублях: цены только в статье (раздел 14.3, п. 7)")
    if re.search(BUY_VERBS, norm_text(body)):
        err("variant-buy", "призыв «купить/заказать» в варианте запрещен (раздел 14.3, п. 7)")
    elif re.search(r"\bзаказ\w*", norm_text(body)):
        out.append(Finding("review", doc.rel, "variant-order-noun", "слово «заказ» без глагола: проверить, что это не призыв"))
    extra = numbers_in(body) - numbers_in(art.body) - numbers_in(art.meta.get("title", ""))
    for n in sorted(extra):
        err("variant-number", f"число {n} есть в варианте, но нет в статье: новый факт сначала в статью")
    check_link_schemes(doc, out)
    if re.search(r"ё", doc.text, re.I):
        err("yo", "буква «ё» не используется")
    for name in pii_findings(doc.text):
        err("pii", f"в варианте найдены персональные данные ({name})")
    for phrase in LINK_PHRASES:
        for mm in re.finditer(phrase, norm_text(body)):
            out.append(Finding("review", doc.rel, "no-source-phrase", f"фраза «{mm.group(0)}» без источника"))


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


# ---------- входные данные клиента (Issue #376) ----------

# Что в статье зависит от входных данных клиента, а не от ее текста: цены и числа (бриф, файл цен, «Источники»), каналы
# (бриф), конфликт запроса и цель обновления (план, страницы сайта, другие статьи), длина варианта (домен брифа).
# Остальные проверки (источник старше 180 дней, ПДн, title) от входных данных не зависят и неизмененную статью не
# трогают: старые статьи не ломают чужие PR (CONTENT-QUALITY, раздел 4, п. 5).
INPUT_CODES = {"price", "channels", "query-conflict", "update-target", "variant-length", "variant-missing", "ymyl-specialist"}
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


def recheck_untouched(c: Client, targets_a: set, targets_v: set, inputs: list, cfg: dict, today: dt.date, out: list):
    """Перепроверка статей и вариантов, которых PR не менял, после смены входных данных клиента. Блок только по
    зависящим от них правилам (INPUT_CODES). Будущий выпуск блокируется. Выпущенная статья не блокируется (ее новый текст
    сервер не принимает, решение 33; иначе PR с новой ценой нельзя было бы влить): строка в списке проверяющему
    `refresh-needed`, по ней создается задача обновления. Список проверяющему самой статьи не повторяется, кроме brief-sha."""
    found: list = []
    for a in c.articles:
        if a.rel not in targets_a:
            check_article(a, c, cfg, today, c.articles, found)
    for v in c.variants:
        if v.rel not in targets_v:
            check_variant(v, c, cfg, found)
    check_missing_variants(c, {a.rel for a in c.articles if a.rel not in targets_a}, found)
    released = {a.rel: is_released(a, today) for a in c.articles}
    for v in c.variants:
        parent = next((a for a in c.articles if a.path.parent == v.path.parent.parent and a.path.stem == v.meta.get("article")), None)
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
        repo: Path | None = None):
    """Возвращает список Finding. changed=None: проверить все файлы; иначе только перечисленные (пути от корня репозитория
    repo, по умолчанию этого)."""
    today = today or (dt.datetime.now(dt.timezone.utc) + dt.timedelta(hours=3)).date()
    cfg = cfg or load_config(content / "quality.toml")
    findings: list = []
    if not content.is_dir():
        return findings
    for cdir in sorted(p for p in content.iterdir() if p.is_dir()):
        c = load_client(cdir, findings, repo)
        targets_a = {a.rel for a in c.articles if changed is None or a.rel in changed}
        targets_v = {v.rel for v in c.variants if changed is None or v.rel in changed}
        for a in c.articles:
            if a.rel in targets_a:
                check_article(a, c, cfg, today, c.articles, findings)
        for v in c.variants:
            if v.rel in targets_v:
                check_variant(v, c, cfg, findings)
        check_missing_variants(c, targets_a, findings)
        if changed is not None:
            check_removed_articles(cdir, changed, repo, findings)
        inputs = changed_inputs(cdir, content, changed, repo) if changed is not None else []
        if inputs:
            findings.append(Finding("review", rel_path(cdir, repo), "inputs-changed",
                                    f"изменились входные данные клиента ({', '.join(Path(x).name for x in inputs)}): "
                                    "перепроверены все статьи и варианты клиента, а не только измененные"))
            recheck_untouched(c, targets_a, targets_v, inputs, cfg, today, findings)
    return findings


def report(findings: list) -> str:
    errors = [f for f in findings if f.level == "error"]
    reviews = [f for f in findings if f.level == "review"]
    lines = []
    if errors:
        lines.append(f"## Блокирующие нарушения ({len(errors)})")
        lines += [f"- `{f.file}` [{f.code}]: {f.message}" for f in errors]
    if reviews:
        lines.append(f"## Список проверяющему ({len(reviews)}): ответить по каждой строке «из брифа», «есть источник» или «удалить»")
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
    findings = run(content, changed, today, cfg, repo)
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
