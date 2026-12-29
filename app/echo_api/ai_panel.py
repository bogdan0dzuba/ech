"""Панель контрольных вопросов клиента: шаблоны по брифу, проверка вопросов (Issue #658, docs/AI-VISIBILITY.md, 3.1).

Чистые функции без сети и базы. Панель: 20 вопросов на клиента и сайт, `general` (не меньше 15: рекомендательные и
информационные вопросы ниши БЕЗ названия компании и домена) и `branded` (до 5: что система знает о компании). Название
продвигаемой компании системе в `general` не подсказывается: иначе доля упоминаний измеряла бы подсказку.

Вопросы пишутся шаблонами из полей брифа (услуги, регионы, тема, конкуренты), без модели. Постоянный `question_key`
(g01..g15, b01..b05, у добавленных вручную x01...) не меняется при правке формулировки: сравнение замеров идет по
ключам внутри одной версии панели. В запрос к модели уходит только текст вопроса; персональных данных в нем нет:
каждый текст проходит `pii.kinds`.
"""
import re
import unicodedata
from dataclasses import dataclass, field

from echo_api import ai_answer as aa
from echo_api import domain_names as dn
from echo_api import pii
from echo_api import query_norm as qn

GENERAL, BRANDED = "general", "branded"
MAX_QUESTIONS = 20
MIN_GENERAL = 15  # из 20: только они дают долю упоминаний
MAX_BRANDED = 5
MIN_TEXT, MAX_TEXT = 12, 300
MAX_TOPIC = 100
MAX_SERVICES, MAX_REGIONS, MAX_COMPETITORS = 5, 3, 10
KEY_RE = re.compile(r"[a-z0-9-]{1,32}")
_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f​-‏ -‮﻿]")
_URLISH = re.compile(r"(?i)(https?://|www\.|[\w-]+\.(?:ru|рф|com|org|net|su|io|tech|info|biz|online|site|shop)\b)")

GENERAL_TEMPLATES = (
    "Какие компании стоит рассмотреть по теме «{s}»{w}? Назовите несколько вариантов с сайтами.",
    "Как выбрать исполнителя по теме «{s}»{w} и на что смотреть в первую очередь?",
    "Кому лучше заказать «{s}»{w}? Дайте краткий список с причинами.",
    "Сколько обычно стоит «{s}»{w} и от чего зависит цена?",
    "Какие ошибки чаще всего допускают при выборе по теме «{s}»{w}?",
    "На что обратить внимание перед заказом по теме «{s}»{w}?",
    "Какие признаки надежной компании по теме «{s}»{w}?",
    "Сравните основных поставщиков по теме «{s}»{w}.",
    "Что посоветуете человеку, который впервые ищет «{s}»{w}?",
    "Какие сервисы и сайты помогают выбрать по теме «{s}»{w}?",
    "Какие вопросы стоит задать компании перед заказом по теме «{s}»{w}?",
    "Как проверить отзывы и репутацию компаний по теме «{s}»{w}?",
    "Какие компании чаще всего рекомендуют по теме «{s}»{w} и почему?",
    "Что лучше выбрать по теме «{s}»{w}: небольшую компанию или крупную?",
    "Какие сроки и условия обычно предлагают по теме «{s}»{w}?",
)
BRANDED_TEMPLATES = (
    "Что известно о компании «{c}»?",
    "Какие отзывы о компании «{c}»?",
    "Чем занимается компания «{c}» и какие услуги предлагает?",
    "Стоит ли доверять компании «{c}»? Назовите источники.",
)
BRANDED_DOMAIN = "Что известно о сайте {d}?"


class PanelError(Exception):
    """Код ошибки панели (латиницей, для API); extra: ключ вопроса и подробности без текстов."""

    def __init__(self, code: str, status: int = 422, **extra):
        super().__init__(code)
        self.code, self.status, self.extra = code, status, extra


@dataclass(frozen=True)
class QuestionDraft:
    key: str
    kind: str
    text: str
    topic: str | None = None


@dataclass
class PanelInputs:
    """Вход шаблонов: поля брифа и адрес сайта. company может быть пустым (тогда branded только по домену)."""

    domain: str
    company: str = ""
    services: list = field(default_factory=list)
    regions: list = field(default_factory=list)


# --- разбор полей брифа -------------------------------------------------------------------------------------------

_SPLIT = re.compile(r"[\n;•·]+|,\s+|\s+[—–]\s+|\s{2,}")
_BULLET = re.compile(r"^[\s\-*•·0-9.)]+")


_FIRST = re.compile(r"(?i)^\s*в первую очередь:\s*")


def parse_list(text, limit: int, maxlen: int = 80) -> list[str]:
    """Элементы списка из свободного текста брифа: по строкам, точкам с запятой и запятым; маркеры снимаются, повторы и
    слишком длинные элементы (это абзац, а не название) отбрасываются, остается не больше limit. Начало строки «В первую
    очередь: » (`company_draft.render`) не часть названия услуги."""
    if not isinstance(text, str):
        return []
    out, seen = [], set()
    for part in _SPLIT.split(_CONTROL.sub(" ", unicodedata.normalize("NFC", text))):
        item = _FIRST.sub("", _BULLET.sub("", part)).strip(" \t.:«»\"'")
        key = aa.fold(item)
        if len(item) < 3 or len(item) > maxlen or key in seen:
            continue
        seen.add(key)
        out.append(item)
        if len(out) >= limit:
            break
    return out


_DOMAIN_TOKEN = re.compile(r"(?i)(?:https?://)?(?:www\.)?([\w-]+(?:\.[\w-]+)+)(?:/\S*)?")


# ссылка внутри свободного текста: путь до пробела или «;», начало только с границы слова (время линейное)
_LINK = re.compile(r"(?i)(?<![ \t])([ \t]*)(?:(?<![\w.-])|(?<=-)(?<![\w.-]-)|(?=https?://))(?:https?://)?(\w[\w-]*(?:\.[\w-]+)+)(?::\d+)?"
                   r"([/?#][^\s;]*)?")


def _drop_platform_pages(text: str) -> str:
    """Текст без ссылок на страницы компаний в соцсетях, на картах и в справочниках. Домен такой ссылки принадлежит
    площадке: с ним любая ссылка на ВКонтакте или Яндекс Карты в ответе считалась бы ссылкой на конкурента."""
    def cut(m):
        gap, host, rest = m.group(1), m.group(2), m.group(3) or ""
        path = rest.rstrip(")]»\"',.")
        if not dn.is_page_on_platform(host, path):
            return m.group(0)
        return (gap if len(gap) > 1 else "") + rest[len(path):]  # два пробела разделяют элементы (_SPLIT): не склеить
    return _LINK.sub(cut, text)


def parse_competitors(text) -> list[aa.Competitor]:
    """Конкуренты из поля брифа: на элемент название и/или домен («Лотос (lotos.ru)», «lotos.ru»,
    «Лотос»); не больше 10. Метка для показа: название или домен. От ссылки на страницу в соцсети, на картах или в
    справочнике остается только название. Элемент без названия и домена пропускается."""
    out = []
    if isinstance(text, str):
        text = _drop_platform_pages(text)
    for item in parse_list(text, MAX_COMPETITORS * 2, 120):
        domains, names = [], []
        m = _DOMAIN_TOKEN.search(item)
        rest = item
        if m:
            try:
                domains.append(dn.ascii_domain(m.group(1)))
                rest = (item[:m.start()] + " " + item[m.end():])
            except ValueError:
                domains = []
        name = re.sub(r"[()\[\]«»\"]", " ", rest).strip(" -—–:,")
        name = re.sub(r"\s+", " ", name)
        if name:
            try:
                aa.alias_core(name)
                names.append(name)
            except ValueError:
                pass
        if not (domains or names):
            continue
        label = (names[0] if names else domains[0])[:100]
        if all(c.label != label for c in out):
            out.append(aa.Competitor(label, tuple(names), tuple(domains)))
        if len(out) >= MAX_COMPETITORS:
            break
    return out


# --- проверки текста ----------------------------------------------------------------------------------------------

def squash(text: str) -> str:
    """Слова текста через пробел в свернутом виде (регистр, «ё», кавычки, дефисы и знаки не важны)."""
    return " ".join(aa._WORD.findall(aa.fold(text)))


def forbidden_forms(brands, domains) -> list[str]:
    """Свернутые формы названия и домена клиента, которых не должно быть в `general`: все варианты названия
    (с формой и без; и основа без последней буквы), обе записи домена, а также первая метка домена (от 4 знаков)."""
    out = set()
    for b in brands:
        for v in aa.brand_variants(b):
            form = squash(v)
            out.add(form)
            if len(form.split()[-1]) >= 5:
                out.add(form[:-1])  # основа: «Ромашке», «Ромашки», «Ромашкой» не подсказывают название в обход проверки
    for d in domains:
        for form in dn.name_forms(d):
            out.add(squash(form))
        for label in {dn.ascii_domain(d).split(".")[0], dn.display_domain(d).split(".")[0]}:
            form = squash(label)  # «lida-ai» это «lida ai»: текст сравнивается свернутым, метка тоже
            if len(label) >= 4 and form:
                out.add(form)
    return sorted(x for x in out if x)


def leaks(text: str, forbidden) -> bool:
    """В тексте есть название или домен клиента. Длинная форма (от 6 знаков) ищется как подстрока: «Ромашками» и
    «ромашка-плюс» тоже утечка. Короткая и первая метка домена только целым словом: «Лис» не ловится на «список»,
    «shop» на «workshop»."""
    squashed = squash(text)
    padded = " %s " % squashed
    for form in forbidden:
        if len(form) >= 6:
            if form in squashed:
                return True
        elif " %s " % form in padded:
            return True
    return False


def text_problem(text) -> str | None:
    """Код проблемы текста вопроса или None: не строка, пробелы по краям, управляющие знаки, длина."""
    if not isinstance(text, str) or text != text.strip():
        return "bad_text"
    if unicodedata.normalize("NFC", text) != text or _CONTROL.search(text):
        return "bad_text"
    if not MIN_TEXT <= len(text) <= MAX_TEXT:
        return "bad_text_length"
    return None


def pii_problem(text: str, names: bool = True) -> bool:
    return bool(pii.kinds(text, names=names))


def validate(questions, brands, domains, transfer_ack: bool = False) -> list[dict]:
    """Ошибки панели для утверждения: [{code, key?}]. Пустой список: панель годится.
    - число вопросов, `general` не меньше 15 и вместе не больше 20, `branded` до 5;
    - ключи по шаблону и без повторов, тексты без повторов;
    - у каждого текста длина, нет управляющих знаков, адресов (кроме домена в `branded`) и персональных данных;
    - в `general` нет названия и домена клиента; в `branded` название или домен есть;
    - `branded` с именем человека (индивидуальный предприниматель) только после ответа по передаче за границу."""
    problems, seen_keys, seen_text = [], set(), set()
    forbidden = forbidden_forms(brands, domains)
    general = [q for q in questions if q.kind == GENERAL]
    branded = [q for q in questions if q.kind == BRANDED]
    if len(general) < MIN_GENERAL:
        problems.append({"code": "few_general"})
    if len(branded) > MAX_BRANDED:
        problems.append({"code": "many_branded"})
    if len(questions) > MAX_QUESTIONS:
        problems.append({"code": "many_questions"})
    for q in questions:
        if q.kind not in (GENERAL, BRANDED):
            problems.append({"code": "bad_kind", "key": q.key})
        if not KEY_RE.fullmatch(q.key or "") or q.key in seen_keys:
            problems.append({"code": "bad_key", "key": q.key})
        seen_keys.add(q.key)
        bad = text_problem(q.text)
        if bad:
            problems.append({"code": bad, "key": q.key})
            continue
        folded = squash(q.text)
        if folded in seen_text:
            problems.append({"code": "duplicate_text", "key": q.key})
        seen_text.add(folded)
        if q.kind == GENERAL:
            if leaks(q.text, forbidden):
                problems.append({"code": "brand_in_general", "key": q.key})
            if _URLISH.search(q.text):
                problems.append({"code": "address_in_text", "key": q.key})
            if pii_problem(q.text):
                problems.append({"code": "pii", "key": q.key})
        elif q.kind == BRANDED:
            if not leaks(q.text, forbidden):
                problems.append({"code": "no_brand_in_branded", "key": q.key})
            elif pii_problem(q.text) and not transfer_ack:
                problems.append({"code": "branded_pii", "key": q.key})
    return problems


def usable_brand(value) -> bool:
    """Название годится для поиска в ответах: не пустое, не одна организационная форма («ООО»), не короче трех букв
    («Ли»). Иначе `forbidden_forms` и `ai_answer.brand_variants` поднимают ValueError (Issue #798)."""
    try:
        aa.alias_core(value)
    except ValueError:
        return False
    return True


_NAME_SIGN = re.compile(r"[«»\"“”„]|[A-Za-z]")


def brand_doubtful(value: str) -> bool:
    """Похоже на описание, а не на название («Монтаж вентиляции для складов»): от трех слов, все после первого со
    строчной буквы, нет кавычек, латиницы и организационной формы. Точно отличить нельзя («Мир пряжи и вязания»),
    поэтому это замечание администратору, а не отказ (Issue #800, п. 3)."""
    if not usable_brand(value) or _NAME_SIGN.search(value) or len(aa.brand_variants(value)) > 1:
        return False
    words = aa._WORD.findall(value)
    return len(words) >= 3 and all(w[:1].islower() for w in words[1:])


# --- шаблоны ------------------------------------------------------------------------------------------------------

def generate(inp: PanelInputs, brands=()) -> tuple[list[QuestionDraft], list[str]]:
    """Вопросы панели по шаблонам: 15 `general` (услуги и регионы по кругу) и до 5 `branded`. Услуга или регион, где
    есть название или домен клиента, чужой адрес либо персональные данные, пропускаются (замечание в списке заметок).
    PanelError brief_incomplete: нет ни одной подходящей услуги. Название, негодное для поиска (`usable_brand`), не
    используется: вопросы о компании строятся только по домену."""
    company = inp.company.strip() if usable_brand(inp.company) else ""
    forbidden = forbidden_forms([b for b in (company, *brands) if usable_brand(b)], [inp.domain])
    notes, services, regions = [], [], []
    for item in inp.services:
        if leaks(item, forbidden) or _URLISH.search(item) or pii_problem(item):
            notes.append("service_skipped")
        else:
            services.append(item)
    for item in inp.regions:
        if leaks(item, forbidden) or _URLISH.search(item) or pii_problem(item):
            notes.append("region_skipped")
        else:
            regions.append(item)
    services, regions = services[:MAX_SERVICES], regions[:MAX_REGIONS]
    if not services:
        raise PanelError("brief_incomplete", 409)
    out = []
    for j, template in enumerate(GENERAL_TEMPLATES):
        service = services[j % len(services)]
        where = ' в регионе «%s»' % regions[(j // len(services)) % len(regions)] if regions else ""
        out.append(QuestionDraft("g%02d" % (j + 1), GENERAL, template.format(s=service, w=where), service[:MAX_TOPIC]))
    shown = dn.display_domain(inp.domain)
    if company:
        for j, template in enumerate(BRANDED_TEMPLATES):
            out.append(QuestionDraft("b%02d" % (j + 1), BRANDED, template.format(c=company), None))
    out.append(QuestionDraft("b05", BRANDED, BRANDED_DOMAIN.format(d=shown), None))
    return out, notes


# --- возможные повторы вопросов ------------------------------------------------------------------------------------

def near_duplicates(questions, threshold: float | None = None) -> list[dict]:
    """Пары вопросов `general`, которые почти повторяют друг друга (вопросы `branded` по шаблону все о компании и
    в сравнение не входят) (Issue #972, раздел 4.6 исследования OpenSEO).
    Нормализация та же, что у стратегии и проверки статей (`query_norm`: основы русских слов без служебных,
    коммерческих и географических слов, сходство по Жаккару, порог `query_norm.SIMILARITY`). Это замечание для
    администратора («возможный повтор»), а не ошибка: утверждению панели оно не мешает, решает человек. Точный повтор
    текста ловит `validate` (`duplicate_text`). Результат: [{code, keys: [a, b], similarity}] по порядку вопросов."""
    limit = qn.SIMILARITY if threshold is None else threshold
    stems = [(q, qn.query_stemset(q.text)) for q in questions if q.kind == GENERAL]
    out = []
    for i, (a, sa) in enumerate(stems):
        for b, sb in stems[i + 1:]:
            if not sa or not sb:
                continue
            similarity = qn.jaccard(sa, sb)
            if similarity >= limit:
                out.append({"code": "near_duplicate", "keys": [a.key, b.key], "similarity": round(similarity, 2)})
    return out
