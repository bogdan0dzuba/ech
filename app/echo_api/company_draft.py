"""Черновик «О компании»: чистые функции без сети и базы (docs/COMPANY-PROFILE.md, разделы 5.3, 5.4, 6.3, 8.2; решение
935, пакет П2).

Черновик (`company_profile_draft.data`) отделен от анкеты (`brief.data`): анкету пишет только подтверждение клиента
(служба, `company_profile_service.confirm` и `decide`), а здесь только строится, правится и превращается в текст полей.

Устройство `data`:
    {"host": "<сайт без www>", "origin": "https://<сайт>", "fields": {<поле анкеты>: [элемент, ...]}, "unseen": [поля]}
Элемент поля:
    id, text, status (found | suggested | confirmed | needs_input), origin (site | system | client | brief), sources
    (снимок: fact_id, page_path, page_title, quotes, captured_at), sensitive, edited (клиент правил текст), touched
    (клиент двигал, отмечал или убирал), was (ключи значений с сайта, которые клиент исправил: заново не предлагаются),
    priority, conflict (варианты «нужно уточнить» с цитатами), hidden (клиент
    убрал), added_version (версия черновика, в которой элемент появился или в последний раз изменен системой), key
    (основы слов для сравнения), group (ключ группы факта: позиция цены плюс регион), kind, rule.

Правила честности:
- `found` только у факта с цитатой (инвариант П1, здесь перепроверяется: без цитаты факт получает `needs_input`);
- чувствительное (цены, условия, гарантии, лицензии, достижения, числа о компании) не бывает `suggested`: только
  `found` с цитатой, `needs_input` или ввод клиента;
- `confirmed` ставит только служба при подтверждении или принятии предложения человеком, функции этого модуля статус
  `confirmed` получают только из анкеты (`origin` brief: подтверждено раньше) и сами его не ставят;
- ввод клиента до подтверждения: `origin` client, `status` suggested (пометку кабинет берет по `origin`: «Ваше
  значение»); правило «чувствительное не suggested» относится к выводам системы (`origin` site и system);
- `render` пишет значения элементов как есть, своих связок к чувствительному не добавляет (только перевод строки).
"""
import copy
import hashlib
import re

from echo_api import brief, company_extract, pii, query_norm, site_pages

# Поля экрана «О компании» (каналы и контакты переехали на другие экраны, раздел 6.5), в порядке показа.
PROFILE_FIELDS = ("company", "services", "regions", "audience", "goal", "banned_words", "price_note", "experience",
                  "facts", "sources", "topic", "tone", "competitors")
REQUIRED = tuple(f for f in brief.REQUIRED if f in PROFILE_FIELDS)
# Свернутое «Дополнительно»: чувствительного здесь нет (раздел 6.1)
COLLAPSED = frozenset({"sources", "topic", "tone", "competitors"})
# Поля, где ввод клиента считается чувствительным: показывается в блоке «Цены, цифры и обещания»
SENSITIVE_FIELDS = frozenset({"price_note", "experience", "facts"})
SINGLE_FIELDS = frozenset({"company", "topic", "tone"})  # одно значение; у company до двух других вариантов
LINE_FIELDS = frozenset({"services", "price_note", "experience", "facts", "sources", "banned_words", "competitors"})
PRIORITY_FIELDS = frozenset({"services", "regions"})
MAX_PRIORITY = 3  # «в первую очередь» у первых трех (раздел 6.1)

FOUND, SUGGESTED, CONFIRMED, NEEDS_INPUT = "found", "suggested", "confirmed", "needs_input"
STATUSES = (FOUND, SUGGESTED, CONFIRMED, NEEDS_INPUT)
SITE, SYSTEM, CLIENT, BRIEF = "site", "system", "client", "brief"

MAX_VALUE = 500  # значение факта (раздел 4.3)
MAX_QUOTE = 300
MAX_QUOTES = 2
MAX_SOURCES = 3  # снимков источника у одного элемента (одинаковое значение на нескольких страницах)
MAX_ITEMS = 60  # элементов в поле: больше значит ошибку или сайт-каталог; лишнее не берется
MAX_FACTS = 300  # фактов одного запуска
MAX_OWN = 1000  # свой ответ на вопрос
MAX_CHOICE = 60  # вариантов в одном выборе
NOT_FOUND = "Не нашли на сайте"
NOT_FILLED = "Пока не заполнено"
ANSWERED = "Ответ дан ниже, в блоке «Несколько вопросов»"  # значений у поля нет, а в бриф ответ попадает (`render`)
# «Не нашли» говорим, только когда сайт прочитан (Issue #1778, п. 5): до этого на нем еще ничего не искали
EMPTY = {"done": NOT_FOUND, "partial": NOT_FOUND, "queued": "Ищем на сайте", "running": "Ищем на сайте",
         "unavailable": "Сайт не прочитан", "failed": "Сайт не прочитан"}

# Вопросы раздела 6.3. Варианты с фиксированным id; у вопросов об услугах, клиентах и регионах варианты также элементы
# черновика (id элемента). Ответ вводом текста не обязателен: все закрываются нажатиями.
Q_SERVICES, Q_AUDIENCE, Q_REGIONS, Q_GOAL, Q_AVOID = "q_services", "q_audience", "q_regions", "q_goal", "q_avoid"
QUESTION_FIELD = {Q_SERVICES: "services", Q_AUDIENCE: "audience", Q_REGIONS: "regions", Q_GOAL: "goal",
                  Q_AVOID: "banned_words"}
QUESTION_TEXT = {
    Q_SERVICES: "Какие услуги или товары продвигать в первую очередь?",
    Q_AUDIENCE: "Каких клиентов хотите привлекать?",
    Q_REGIONS: "Какие регионы важнее всего?",
    Q_GOAL: "Какой результат нужен от продвижения?",
    Q_AVOID: "Каких тем, ограничений или обещаний избегать?",
}
FIXED_OPTIONS = {
    Q_AUDIENCE: (("private", "Частных клиентов"), ("business", "Компании"), ("wholesale", "Оптовых покупателей"),
                 ("government", "Госзаказчиков")),
    Q_REGIONS: (("all_russia", "Вся Россия"), ("online", "Онлайн, без привязки к городу")),
    Q_GOAL: (("leads", "Больше заявок с сайта"), ("calls", "Больше звонков"), ("sales", "Больше продаж в магазине"),
             ("brand", "Узнаваемость компании"), ("new_service", "Продвинуть новую услугу")),
    Q_AVOID: (("no_prices", "Не называть цены"), ("no_compare", "Не сравнивать с конкурентами"),
              ("no_terms", "Не обещать сроки"), ("no_advice", "Не давать медицинских или юридических советов"),
              ("no_discounts", "Не упоминать скидки")),
}
QUESTIONS = (Q_SERVICES, Q_AUDIENCE, Q_REGIONS, Q_GOAL, Q_AVOID)
# Значения аудитории, которые значат то же, что готовый вариант: с ними вариант не повторяется ни на экране, ни в анкете
# (рядом «Частные лица» и «Частных клиентов»). Только значение целиком: «Компании, строящие дома» это уже уточнение.
SAME_AUDIENCE = {
    "private": re.compile(r"(частн\w+|физическ\w+) (лиц\w*|клиент\w*)|физлиц\w*|физ\. ?лиц\w*"),
    "business": re.compile(r"компании( \(b2b\))?|b2b|юридическ\w+ (лиц\w*|клиент\w*)"),
    "wholesale": re.compile(r"оптов\w+ (покупател\w+|клиент\w+)|оптовики"),
    "government": re.compile(r"госзаказчик\w*|государственн\w+ заказчик\w*"),
}


def _same_as(option_id: str, text) -> bool:
    pattern = SAME_AUDIENCE.get(option_id)
    return bool(pattern and pattern.fullmatch(one_line(text).lower().strip(" .")))

OPS = ("set_text", "add", "remove", "move", "mark_priority", "choose", "resolve", "rebase")
_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_SPACES = re.compile(r"[^\S\n]+")


class DraftError(ValueError):
    """code: bad_value, too_long, item_not_found; field: поле анкеты или вопрос; limit: предел в знаках."""

    def __init__(self, code, field=None, limit=None):
        super().__init__(code)
        self.code, self.field, self.limit = code, field, limit


# ---------------------------------------------------------------- нормализация

def norm(text) -> str:
    """Текст значения: без невидимых и управляющих знаков, единые переводы строк, без лишних пробелов."""
    if not isinstance(text, str):
        return ""
    text = pii.strip_invisible(_CONTROL.sub("", text))
    return "\n".join(_SPACES.sub(" ", line).strip() for line in text.split("\n")).strip()


def one_line(text) -> str:
    return " ".join(norm(text).split())


def key_of(text) -> str:
    """Ключ сравнения: отсортированные основы слов и числа (без выбрасывания городов и коммерческих слов: у регионов и
    цен они и есть значение)."""
    toks = [t for t in query_norm.tokens(one_line(text)) if t not in query_norm.STOP_WORDS]
    return " ".join(sorted(set(query_norm.stems(toks))))[:200]


def _hid(*parts) -> str:
    return "i" + hashlib.sha256("\x1f".join(str(p) for p in parts).encode("utf-8")).hexdigest()[:11]


def _unique(base: str, used: set) -> str:
    out, n = base, 1
    while out in used:
        n += 1
        out = "%s%d" % (base, n)
    used.add(out)
    return out


def _all_ids(data: dict) -> set:
    return {i.get("id") for items in data.get("fields", {}).values() for i in items}


def visible(item: dict) -> bool:
    return not item.get("hidden")


def _untouched_system(item: dict) -> bool:
    return (item.get("origin") in (SITE, SYSTEM) and item.get("status") != CONFIRMED and not item.get("edited")
            and not item.get("touched") and not item.get("hidden"))


# ---------------------------------------------------------------- факты -> элементы

def clean_fact(raw) -> dict | None:
    """Факт П1 (контракт 8.1) после перепроверки границы: известное поле, строки в пределах, цитаты есть. Чувствительное
    без цитаты или «предложенное» становится `needs_input`; найденное без цитаты тоже. Строки с ПДн отбрасываются
    (вторая линия защиты после П1). None: факт не берется."""
    if not isinstance(raw, dict):
        return None
    field = raw.get("field")
    if field not in PROFILE_FIELDS:
        return None
    value = one_line(raw.get("value"))[:MAX_VALUE]
    quotes = [one_line(q)[:MAX_QUOTE] for q in (raw.get("quotes") or []) if isinstance(q, str) and one_line(q)]
    quotes = quotes[:MAX_QUOTES]
    path = raw.get("page_path")
    if not value or not isinstance(path, str) or not path.startswith("/") or len(path) > 500:
        return None
    path = re.split(r"[?#]", path, maxsplit=1)[0]  # запрос и якорь в снимок источника не идут
    if any(site_pages._secret(seg) for seg in path.split("/")) or pii.kinds(path, names=False):
        return None  # путь с данными посетителя: факт не берется (раздел 4.3, вторая линия)
    title = one_line(raw.get("page_title"))[:200] or None
    for text in [value, *quotes] + ([title] if title else []):
        if pii.kinds(text, names=field not in brief.NAME_FREE_FIELDS):
            if text == title:
                title = None  # заголовок с находкой заменяется путем (раздел 4.3)
                continue
            return None
    sensitive = raw.get("sensitive") is True or field in SENSITIVE_FIELDS  # флаг П1 не ослабляет правило поля
    status = raw.get("status") if raw.get("status") in (FOUND, SUGGESTED, NEEDS_INPUT) else NEEDS_INPUT
    if status == FOUND and not quotes:
        status = NEEDS_INPUT
    if sensitive and status == SUGGESTED:
        status = NEEDS_INPUT
    if sensitive and status == FOUND and not _words_in_quotes(value, quotes):
        status = NEEDS_INPUT
    return {
        "id": raw.get("id"), "field": field, "kind": str(raw.get("kind") or "")[:24], "value": value,
        "quotes": quotes, "page_path": path, "page_title": title, "rule": str(raw.get("rule") or "")[:64],
        "sensitive": sensitive, "status": status, "group_key": (one_line(raw.get("group_key")) or None),
        "captured_at": raw.get("captured_at"),
    }


def _words_in_quotes(value: str, quotes: list) -> bool:
    """Каждое число и значимое слово значения есть в цитатах (по основам): чувствительное собрано только из цитат."""
    have = set(key_of(" ".join(quotes)).split()) | set(re.findall(r"\d+", " ".join(quotes)))
    want = set(key_of(value).split())
    return bool(want) and want <= have


# правила, которые берут не больше MAX_PAIRS находок. Снимок источника хранит их код и ключ: предложение доходит до
# анкеты только текстом и источниками, а diff обязан узнать принятое
PAIR_RULES = ("faq_answer", "case")


def snapshot(fact: dict) -> dict:
    out = {"fact_id": str(fact["id"]) if fact.get("id") else None, "page_path": fact["page_path"],
           "page_title": fact.get("page_title"), "quotes": list(fact.get("quotes") or []),
           "captured_at": fact.get("captured_at")}
    if fact.get("rule") in PAIR_RULES:
        out.update(rule=fact["rule"], group=fact.get("group_key"))
    return out


def _pair(sources) -> dict:
    """rule и group вопроса или примера из снимка источника; у прочих правил пусто."""
    first = next(iter(sources or []), None) or {}
    return {k: first[k] for k in ("rule", "group") if first.get("rule") in PAIR_RULES and k in first}


def _new_item(field, fact, version) -> dict:
    return {
        "id": None, "text": fact["value"], "status": fact["status"], "origin": SITE if fact["status"] == FOUND
        or fact["status"] == NEEDS_INPUT else SYSTEM, "sources": [snapshot(fact)], "sensitive": fact["sensitive"],
        "edited": False, "touched": False, "priority": False, "conflict": None, "hidden": False,
        "added_version": version, "key": key_of(fact["value"]), "group": fact.get("group_key"),
        "kind": fact.get("kind"), "rule": fact.get("rule"),
    }


def facts_to_items(facts, version: int) -> dict:
    """Поле -> элементы из фактов одного запуска. Одинаковое значение с разных страниц сводится в один элемент с
    несколькими источниками; разные цены одной позиции (ключ группы) дают один элемент «нужно уточнить» с вариантами
    и цитатами (раздел 4.2). У company один элемент, остальные кандидаты в `alternatives`."""
    out = {f: [] for f in PROFILE_FIELDS}
    by_key = {}
    for raw in list(facts)[:MAX_FACTS]:
        fact = clean_fact(raw)
        if fact is None:
            continue
        field = fact["field"]
        item = _new_item(field, fact, version)
        k = (field, item["key"])
        if item["key"] and k in by_key:
            have = by_key[k]
            if len(have["sources"]) < MAX_SOURCES:
                have["sources"].append(snapshot(fact))
            if have["status"] != FOUND and item["status"] == FOUND:
                have.update(status=FOUND, origin=SITE, text=item["text"])
            continue
        by_key[k] = item
        out[field].append(item)
    # противоречивые цены: одна позиция (ключ группы), разные значения
    prices, seen_groups = [], {}
    for item in out["price_note"]:
        g = item.get("group")
        if not g:
            prices.append(item)
            continue
        if g in seen_groups:
            seen_groups[g].append(item)
        else:
            seen_groups[g] = [item]
            prices.append(item)
    merged = []
    for item in prices:
        group = seen_groups.get(item.get("group")) if item.get("group") else None
        if group and len(group) > 1:
            options = [{"text": i["text"], "page_title": i["sources"][0].get("page_title"),
                        "page_path": i["sources"][0]["page_path"], "quote": (i["sources"][0]["quotes"] or [""])[0],
                        "sources": i["sources"]} for i in group]
            merged.append({**item, "status": NEEDS_INPUT, "origin": SITE, "conflict": options,
                           "sources": [s for i in group for s in i["sources"]][:MAX_SOURCES * 2],
                           "key": "conflict " + key_of(item["group"])})
        else:
            merged.append(item)
    out["price_note"] = merged
    for field in SINGLE_FIELDS:
        items = out[field]
        if len(items) > 1:
            first = dict(items[0])
            if field == "company":
                first["alternatives"] = [{"text": i["text"], "sources": i["sources"]} for i in items[1:3]]
            out[field] = [first]
    for field in out:
        out[field] = out[field][:MAX_ITEMS]
    return out


# ---------------------------------------------------------------- построение и наложение

def _brief_item(field, value, version) -> dict:
    return {"id": _hid("brief", field), "text": value, "status": CONFIRMED, "origin": BRIEF, "sources": [],
            "sensitive": field in SENSITIVE_FIELDS, "edited": False, "touched": False, "priority": False,
            "conflict": None, "hidden": False, "added_version": version, "key": key_of(value), "group": None,
            "kind": None, "rule": None, "ctext": value}


def start(brief_data: dict, host: str, origin: str, version: int) -> dict:
    """Черновик без фактов: прежняя анкета одним элементом на поле, «Подтверждено» (раздел 5.4, без разбора на
    части: подтвержденный текст не переписывается)."""
    data = {"host": host or "", "origin": origin or "", "fields": {f: [] for f in PROFILE_FIELDS}, "unseen": []}
    for field in PROFILE_FIELDS:
        value = norm((brief_data or {}).get(field) or "")
        if value:
            data["fields"][field].append(_brief_item(field, value, version))
    return data


def base_of(brief_data: dict) -> dict:
    """`base` черновика: значение каждого поля анкеты, от которого строится черновик (проверка field_changed)."""
    return {f: norm((brief_data or {}).get(f) or "") for f in PROFILE_FIELDS}


def confirmed_fields(data: dict, confirmed_draft: bool) -> set:
    """Поля, куда новые факты идут только предложениями: после первого подтверждения все поля, до него поля, где есть
    подтвержденное значение (прежняя анкета)."""
    if confirmed_draft:
        return set(PROFILE_FIELDS)
    return {f for f, items in data.get("fields", {}).items()
            if any(visible(i) and i.get("status") == CONFIRMED for i in items)}


def overlay(data: dict, facts, version: int, *, skip_fields=()) -> tuple[dict, bool]:
    """Наложить факты запуска на черновик, не трогая сделанного клиентом: заменяются только нетронутые элементы системы
    (`origin` site или system, не правленные, не тронутые, не подтвержденные); значение, которое клиент уже ввел или
    убрал, заново не добавляется. Совпавший с прежним элемент сохраняет id и `added_version`, поэтому показанное
    клиенту остается «виденным». Возвращает (новый data, изменилось ли что-то)."""
    out = copy.deepcopy(data)
    new = facts_to_items(facts, version)
    used = _all_ids(out)
    changed = False
    for field in PROFILE_FIELDS:
        if field in skip_fields:
            continue
        items = out["fields"].setdefault(field, [])
        kept_keys = {k for i in items if not _untouched_system(i) for k in [i.get("key"), *(i.get("was") or [])]}
        if field in SINGLE_FIELDS and any(not _untouched_system(i) for i in items):
            kept_keys = None  # одно значение уже задано клиентом или анкетой: новое не добавляется
        old = {i.get("key"): i for i in items if _untouched_system(i)}
        result = [i for i in items if not _untouched_system(i)]
        for item in new.get(field, []):
            if kept_keys is None or item["key"] in kept_keys:
                continue
            prev = old.pop(item["key"], None)
            if prev is not None and prev.get("text") == item["text"] and prev.get("status") == item["status"] \
                    and prev.get("conflict") == item["conflict"]:
                result.append(prev)  # то же значение: id и версия показа остаются
                continue
            item["id"] = prev["id"] if prev is not None else _unique(_hid(field, item["key"], item["origin"]), used)
            result.append(item)
            changed = True
        if old:
            changed = True  # нетронутые элементы, которых в новом запуске нет, уходят
        if [i.get("id") for i in result] != [i.get("id") for i in items]:
            changed = True
        out["fields"][field] = _cap(result)
    return out, changed


def _cap(items: list) -> list:
    """Не больше MAX_ITEMS видимых: лишнее срезается только из нетронутых элементов системы с конца, ввод клиента,
    анкета и подтвержденное фоном не теряются."""
    extra = sum(1 for i in items if visible(i)) - MAX_ITEMS
    if extra <= 0:
        return items
    out = list(items)
    for item in reversed(items):
        if extra <= 0:
            break
        if visible(item) and _untouched_system(item):
            out.remove(item)
            extra -= 1
    return out


def build(facts, brief_data: dict, previous: dict | None, answers: dict, *, version: int = 1, host: str = "",
          origin: str = "", confirmed_draft: bool = False) -> dict:
    """Черновик из фактов и анкеты (контракт 8.2). previous другого хоста не применяется: строится новый. Поля с
    подтвержденным значением факты не меняют (для них предложения, `diff`)."""
    if previous is None or previous.get("host") != host:
        data = start(brief_data, host, origin, version)
    else:
        data = copy.deepcopy(previous)
    data, _ = overlay(data, facts, version, skip_fields=confirmed_fields(data, confirmed_draft))
    return data


# ---------------------------------------------------------------- предложения повторного обхода

def change_signature(field, action, item_id, text) -> str:
    return "%s|%s|%s|%s" % (field, action, item_id or "", key_of(text or ""))


def diff(confirmed: dict, facts, pages_read, *, fields=None, rejected=frozenset(), pending=frozenset()) -> list:
    """Предложения изменений к черновику (правила 5.4): новый факт без совпадения дает add; та же позиция (ключ группы)
    с другим значением дает replace; элемент с сайта, чья страница прочитана заново, а значения на ней больше нет, дает
    remove (только если страница прочитана, а не пропущена пределом). Ввод клиента и прежняя анкета к удалению не
    предлагаются; убранное клиентом заново не предлагается; отклоненное с тем же текстом не повторяется (rejected:
    подписи change_signature); уже ждущее решения не дублируется (pending)."""
    fields = set(fields or PROFILE_FIELDS)
    pages_read = set(pages_read or ())
    new = facts_to_items(facts, 0)
    out = []
    for field in PROFILE_FIELDS:
        if field not in fields:
            continue
        items = confirmed.get("fields", {}).get(field, [])
        known = {k for i in items for k in [i.get("key"), *(i.get("was") or [])]}  # убранное и исправленное клиентом
        blobs = [query_norm.norm_text(one_line(i.get("text"))) for i in items
                 if i.get("origin") == BRIEF and visible(i)]
        live = [i for i in items if visible(i)]
        new_items = [i for i in new.get(field, []) if i["status"] != NEEDS_INPUT]
        new_keys = {i["key"] for i in new_items}
        new_groups = {i.get("group") for i in new_items if i.get("group")}
        # правило взяло сколько могло: чего нет среди взятого, на странице может стоять по-прежнему
        full = {r for r in PAIR_RULES
                if sum(i.get("rule") == r for i in new_items) >= company_extract.MAX_PAIRS}
        for item in new_items:
            if item["key"] in known:
                continue
            if any(query_norm.norm_text(item["text"]) in b for b in blobs):
                continue  # уже есть в прежней анкете текстом
            if field in SINGLE_FIELDS:  # одно значение: найденное предлагается заменой, а не вторым описанием
                if any(c["field"] == field for c in out):
                    continue
                target = next((i for i in live if i.get("status") == CONFIRMED or i.get("origin") == BRIEF),
                              live[0] if live else None)
            else:
                target = next((i for i in live if item.get("group") and i.get("group") == item["group"]
                               and i.get("origin") in (SITE, CLIENT)), None)
            if target is not None:
                change = {"field": field, "action": "replace", "item_id": target["id"], "old_text": basis_of(target),
                          "new_text": item["text"], "sources": item["sources"]}
            else:
                change = {"field": field, "action": "add", "item_id": None, "old_text": None,
                          "new_text": item["text"], "sources": item["sources"]}
            out.append(change)
        for item in live:
            if item.get("origin") != SITE or item.get("status") != CONFIRMED or field in SINGLE_FIELDS:
                continue  # одиночное поле не опустошается предложением (описание компании обязательно)
            paths = {s.get("page_path") for s in item.get("sources") or []}
            if not paths or not paths <= pages_read or item.get("rule") in full:
                continue
            if item.get("key") in new_keys or (item.get("group") and item["group"] in new_groups):
                continue
            out.append({"field": field, "action": "remove", "item_id": item["id"], "old_text": item["text"],
                        "new_text": None, "sources": item.get("sources") or []})
    result, sigs = [], set()
    for change in out:
        sig = change_signature(change["field"], change["action"], change["item_id"],
                               change["new_text"] or change["old_text"])
        if sig in rejected or sig in pending or sig in sigs:
            continue
        sigs.add(sig)
        result.append(change)
    return result


# ---------------------------------------------------------------- принятое предложение в тексте анкеты

COMMA_FIELDS = frozenset({"regions", "audience"})
PRIORITY_PREFIX = "В первую очередь: "


class StaleChange(Exception):
    """Значения, которое меняет предложение, в анкете уже нет."""


def _same(a: str, b: str) -> bool:
    return query_norm.norm_text(one_line(a)) == query_norm.norm_text(one_line(b))


def change_text(field: str, current: str, action: str, old_text, new_text, origin: str = "") -> str:
    """Принятое предложение меняет текст поля анкеты, а не перерисовывает поле из черновика (раздел 2.1: в анкету идет
    только подтвержденное): прочие строки анкеты, порядок, «в первую очередь» и ответы на вопросы остаются как
    подтверждены, неподтвержденные правки черновика сюда не попадают. Одиночное поле заменяется целиком. replace и
    remove ищут прежнее значение строкой (у списков) или частью через запятую (регионы, клиенты); нет его:
    StaleChange."""
    current = norm(current or "")
    new = one_line(new_text or "")
    if field == "sources" and new.startswith("/") and origin:
        new = origin.rstrip("/") + new
    if field in SINGLE_FIELDS:
        if action == "remove":
            raise StaleChange(field)
        return new
    if field in COMMA_FIELDS:
        return _comma_edit(current, action, old_text, new)
    lines = current.split("\n")
    bullet = field == "services"
    if action != "add" and "\n" in (old_text or ""):  # значение в несколько строк (обе цены противоречия)
        block = norm(old_text)
        if block not in current:
            raise StaleChange(field)
        return norm(current.replace(block, new if action == "replace" else "", 1))

    def bare(line):
        return line[2:] if bullet and line.startswith("- ") else line

    if action == "add":
        if any(_same(bare(ln), new) for ln in lines):
            return current
        return "\n".join([ln for ln in lines if ln.strip()] + [("- " + new) if bullet else new]).strip()
    idx = next((n for n, ln in enumerate(lines) if not ln.startswith(PRIORITY_PREFIX) and _same(bare(ln), old_text)),
               None)
    if idx is None:
        raise StaleChange(field)
    if action == "replace":
        lines[idx] = (("- " if bullet and lines[idx].startswith("- ") else "") + new)
    else:
        del lines[idx]
    for n, ln in enumerate(lines):  # строка «В первую очередь» услуг следует за заменой или удалением позиции
        if bullet and ln.startswith(PRIORITY_PREFIX):
            parts = [p.strip() for p in ln[len(PRIORITY_PREFIX):].split(",") if p.strip()]
            try:
                parts = _edit_list(parts, action, old_text, new, lambda p: p)
            except StaleChange:
                continue
            lines[n] = (PRIORITY_PREFIX + ", ".join(parts)) if parts else ""
    return "\n".join(ln for ln in lines if ln.strip()).strip()


def confirmed_text(item: dict | None):
    """Значение элемента, как оно сейчас записано в анкете (`ctext`, ставят подтверждение, принятие и анкета), или
    None: элемента в анкете нет. Правка клиента без подтверждения `ctext` не меняет."""
    if item is None:
        return None
    if "ctext" in item:
        return item["ctext"]
    return item.get("text") if item.get("status") == CONFIRMED or item.get("origin") == BRIEF else None


def basis_of(item: dict) -> str:
    """Основание предложения для элемента: его значение в анкете, а если его там нет, текущий текст черновика.
    Предложение применяется, только пока основание то же (`accept`)."""
    ct = confirmed_text(item)
    return ct if ct is not None else item.get("text", "")


def in_text(field: str, current: str, value: str) -> bool:
    """Значение есть в тексте поля анкеты (тем же поиском, что у change_text)."""
    if not one_line(value or ""):
        return False
    if field in SINGLE_FIELDS:
        return _same(current or "", value)
    try:
        change_text(field, current or "", "replace", value, value)
    except StaleChange:
        return False
    return True


def outdated(data: dict, change: dict) -> bool:
    """Предложение устарело: его цель в черновике уже на другом основании (клиент подтвердил другое значение, анкету
    изменили и выбрали черновик, элемент убран и подтвержден без него)."""
    if change.get("action") == "add" or not change.get("item_id"):
        return False
    target = next((i for i in data.get("fields", {}).get(change.get("field"), []) if i.get("id") == change["item_id"]),
                  None)
    return target is not None and not _same(basis_of(target), change.get("old_text") or "")


def accept(data: dict, current: dict, changes, *, version: int, origin: str = "") -> tuple:
    """Принятые предложения (раздел 6.4): новый текст полей анкеты и черновик. Анкета меняется относительно своего
    текущего текста (подтвержденного), черновик получает принятое значение в элементе-цели. Одна таблица для любой
    цели замены и удаления:
    - цель в анкете (`confirmed_text` есть, в том числе клиент правил ее без подтверждения): в анкете меняется
      подтвержденное значение, элемент черновика получает принятое (неподтвержденная правка клиента заменяется тем, что
      он принял);
    - цели в анкете нет (стиль из свернутого блока, цена с противоречием, свой неподтвержденный ввод): замена
      дописывает новое значение, удаление анкету не меняет. Но если прежний текст предложения в анкете уже есть
      (вписан в другой вкладке), замена заменяет его;
    - цели нет и в черновике: ищется прежний текст предложения, принятое значение входит в черновик новым элементом.
    Основание предложения (`old_text`, см. basis_of) не совпадает с нынешним основанием цели (`outdated`) или
    подтвержденного значения в анкете уже нет: StaleChange(id предложения). Возвращает (data, {поле: текст})."""
    data = copy.deepcopy(data)
    used = _all_ids(data)
    texts = {}
    for c in changes:
        field = c["field"]
        items = data.setdefault("fields", {}).setdefault(field, [])
        text_ = texts.get(field, norm(current.get(field) or ""))
        target = next((i for i in items if i.get("id") == c.get("item_id")), None) if c.get("item_id") else None
        if c["action"] != "add" and outdated(data, c):
            raise StaleChange(c.get("id"))  # основание предложения не то, на котором оно строилось
        old = confirmed_text(target) if target is not None else c.get("old_text")
        new = c.get("new_text") or ""
        was = c.get("old_text") or ""
        if (old is None and c["action"] == "replace" and "\n" not in was  # блок из строк искался бы внутри чужих
                and in_text(field, text_, was) and not in_text(field, text_, new)):
            old = was  # связи с целью нет, а тот же текст в анкете есть: замена, а не второе значение
        try:
            if c["action"] == "add":
                texts[field] = change_text(field, text_, "add", None, new, origin)
            elif old is None:
                texts[field] = change_text(field, text_, "add", None, new, origin) if c["action"] == "replace" \
                    else text_
            else:
                texts[field] = change_text(field, text_, c["action"], old, new, origin)
        except StaleChange:
            raise StaleChange(c.get("id")) from None
        if c["action"] == "add" or (c["action"] == "replace" and target is None):  # цели нет: принятое новым элементом
            item = _new_item(field, {"value": new, "status": FOUND, "sensitive": field in SENSITIVE_FIELDS,
                                     "page_path": "/", "kind": None, "rule": None, "group_key": None}, version)
            item.update(id=_unique(_hid(field, item["key"], "change", c.get("id")), used),
                        sources=list(c.get("sources") or []), status=CONFIRMED, ctext=new, **_pair(c.get("sources")))
            items.append(item)
        elif target is not None and c["action"] == "replace":
            target.update(text=new, key=key_of(new), sources=list(c.get("sources") or []), status=CONFIRMED,
                          origin=SITE, edited=False, conflict=None, hidden=False, ctext=new,
                          sensitive=bool(target.get("sensitive")) or field in SENSITIVE_FIELDS)
        elif target is not None:
            target.update(hidden=True, touched=True, ctext=None)
    return data, texts


def _segment(value: str):
    """Значение целиком между запятыми или краями текста: «Москва, Московская область» находится и с запятой внутри."""
    return re.compile(r"(^|,\s*)" + re.escape(one_line(value)) + r"(?=\s*,|\s*$)", re.I)


def _comma_edit(current: str, action: str, old_text, new: str) -> str:
    if action == "add":
        if not new or _segment(new).search(current):
            return current
        return (current + ", " + new) if current else new
    found = _segment(old_text or "").search(current) if one_line(old_text or "") else None
    if found is None:  # запись отличается регистром или «ё»: по частям с нормализацией
        parts = [p.strip() for p in current.split(",") if p.strip()]
        return ", ".join(_edit_list(parts, action, old_text, new, lambda p: p))
    head = current[:found.start()] + found.group(1)
    tail = current[found.end():]
    if action == "replace":
        return head + new + tail
    out = re.sub(r"\s*,\s*,\s*", ", ", head + tail)
    return re.sub(r"^\s*,\s*|\s*,\s*$", "", out).strip()


def _edit_list(parts, action, old_text, new, key):
    if action == "add":
        return parts if any(_same(key(p), new) for p in parts) else parts + [new]
    idx = next((n for n, p in enumerate(parts) if _same(key(p), old_text or "")), None)
    if idx is None:
        raise StaleChange("")
    if action == "replace":
        return parts[:idx] + [new] + parts[idx + 1:]
    return parts[:idx] + parts[idx + 1:]


# ---------------------------------------------------------------- текст полей анкеты

def default_include(item: dict) -> bool:
    return visible(item) and item.get("status") != NEEDS_INPUT


def _answer(answers: dict, qid: str) -> dict:
    raw = (answers or {}).get(qid)
    return raw if isinstance(raw, dict) else {}


def _labels(answers: dict, qid: str) -> list:
    chosen = set(_answer(answers, qid).get("options") or [])
    return [label for oid, label in FIXED_OPTIONS.get(qid, ()) if oid in chosen]


def render(draft: dict, answers: dict, *, include=default_include, fields=None) -> dict:
    """Поле анкеты -> текст, детерминированно (раздел 8.2). Услуги строками «- позиция», отмеченные первыми строкой
    «В первую очередь: А, Б»; регионы через запятую по порядку; цены, опыт и факты строками значений как есть (у
    найденного это слова цитат); вопросы выбранными вариантами и своим ответом. Пределы проверяет запись в анкету
    (brief.clean): длинное не обрезается молча."""
    out = {}
    for field in fields or PROFILE_FIELDS:
        items = [i for i in draft.get("fields", {}).get(field, []) if include(i)]
        texts = [norm(i.get("text")) for i in items if norm(i.get("text"))]
        if field == "services":
            first = [one_line(i["text"]) for i in items if i.get("priority") and one_line(i.get("text"))]
            lines = (["В первую очередь: " + ", ".join(first)] if first else [])
            for i in items:
                if one_line(i.get("text")):
                    lines.append(norm(i["text"]) if i.get("origin") == BRIEF else "- " + one_line(i["text"]))
            value = "\n".join(lines)
        elif field == "regions":
            value = ", ".join(_dedupe(texts + _labels(answers, Q_REGIONS)))
        elif field == "audience":
            chosen = [label for oid, label in FIXED_OPTIONS[Q_AUDIENCE]
                      if label in _labels(answers, Q_AUDIENCE) and not any(_same_as(oid, t) for t in texts)]
            value = ", ".join(_dedupe(texts + chosen + _own(answers, Q_AUDIENCE)))
        elif field == "goal":
            labels = _labels(answers, Q_GOAL)
            value = "\n".join(texts + ([", ".join(labels)] if labels else []) + _own(answers, Q_GOAL))
        elif field == "banned_words":
            value = "\n".join(_dedupe(texts + _labels(answers, Q_AVOID) + _own(answers, Q_AVOID)))
        elif field == "sources":
            origin = (draft.get("origin") or "").rstrip("/")
            value = "\n".join(_dedupe([origin + t if t.startswith("/") and origin else t for t in texts]))
        elif field in LINE_FIELDS:
            value = "\n".join(_dedupe(texts))
        else:
            value = "\n\n".join(texts)
        out[field] = value.strip()
    return out


def _own(answers, qid) -> list:
    own = norm(_answer(answers, qid).get("own") or "")
    return [own] if own else []


def _dedupe(values) -> list:
    seen, out = set(), []
    for v in values:
        k = query_norm.norm_text(v)
        if v and k not in seen:
            seen.add(k)
            out.append(v)
    return out


def required_missing(draft: dict, answers: dict | None = None) -> list:
    """Обязательные поля анкеты (brief.REQUIRED) без значения в черновике."""
    text = render(draft, answers or {}, fields=REQUIRED)
    return [f for f in REQUIRED if not text.get(f)]


# ---------------------------------------------------------------- вопросы

def questions(draft: dict, facts=(), answers: dict | None = None) -> list:
    """Вопросы 1-5 раздела 6.3 с вариантами и предвыбором. Варианты-элементы: у услуг и регионов отмечены выбранные «в
    первую очередь» (выбор задает порядок, невыбранное остается), у клиентов отмечены видимые (предложенное системой
    выбрано заранее, снятие убирает); варианты из списка отмечены по ответу клиента.
    facts не нужны: признаки уже в элементах черновика (аудитория предложена системой)."""
    answers = answers or {}
    fields = draft.get("fields", {})
    out = []
    for qid in QUESTIONS:
        field = QUESTION_FIELD[qid]
        chosen = set(_answer(answers, qid).get("options") or [])
        options = []
        # скрытое заменяет готовый вариант, только если само остается вариантом ответа (ниже)
        listed = [i for i in fields.get(field, []) if not (i.get("hidden") and (
            i.get("origin") in (CLIENT, BRIEF) or i.get("status") == NEEDS_INPUT))] if qid == Q_AUDIENCE else []
        fixed = []
        for oid, label in FIXED_OPTIONS.get(qid, ()):
            if not any(_same_as(oid, i.get("text")) for i in listed):
                fixed.append({"id": oid, "label": label, "preselected": oid in chosen})
        if qid in (Q_SERVICES, Q_AUDIENCE, Q_REGIONS):
            for item in fields.get(field, []):
                if item.get("origin") == BRIEF or item.get("status") == NEEDS_INPUT:
                    continue
                if item.get("hidden") and item.get("origin") == CLIENT:
                    continue  # убранное клиентом не вариант ответа (снятое предложенное остается вариантом)
                pre = (visible(item) and item.get("priority")) if qid != Q_AUDIENCE \
                    else visible(item) or any(_same_as(o, item.get("text")) for o in chosen)
                options.append({"id": item["id"], "label": one_line(item.get("text"))[:200],
                                "preselected": bool(pre)})
        options += fixed
        out.append({"id": qid, "field": field, "text": QUESTION_TEXT[qid], "multiple": True, "options": options,
                    "own": norm(_answer(answers, qid).get("own") or "")})
    return out


# ---------------------------------------------------------------- правки клиента

def _limit(field: str) -> int:
    return brief.LIMITS.get(field, brief.DEFAULT_LIMIT)


def _clean_value(field: str, value, limit: int | None = None) -> str:
    if not isinstance(value, str):
        raise DraftError("bad_value", field)
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        raise DraftError("bad_value", field) from None
    value = norm(value)
    limit = limit or _limit(field)
    if len(value) > limit:
        raise DraftError("too_long", field, limit)
    return value


def _find(items, item_id, field) -> dict:
    for item in items:
        if item.get("id") == item_id:
            return item
    raise DraftError("item_not_found", field)


# id нового элемента от кабинета (раздел 8.3а): кабинет показывает элемент сразу и ссылается на него следующими правками
# до перечитывания черновика; повтор add с тем же id ничего не делает. Серверные id начинаются с «i» и «c», не с «n».
CLIENT_ID = re.compile(r"n[0-9a-z]{1,40}")


def _new_client_id(data, items, field, item_id) -> str | None:
    """id кабинета для нового элемента: None, если элемент с таким id в поле уже есть (тогда это правка). Чужое поле с
    тем же id или id не по образцу: bad_value (у set_text: item_not_found, как раньше)."""
    if any(i.get("id") == item_id for i in items):
        return None
    if not isinstance(item_id, str) or not CLIENT_ID.fullmatch(item_id):
        raise DraftError("item_not_found", field)
    if item_id in _all_ids(data):
        raise DraftError("bad_value", field)
    return item_id


def _client_item(field, text, used, salt, item_id=None) -> dict:
    if item_id:
        used.add(item_id)
    return {"id": item_id or _unique("c" + hashlib.sha256(("%s\x1f%s\x1f%s" % (field, text, salt)).encode())
                                     .hexdigest()[:11], used),
            "text": text, "status": SUGGESTED, "origin": CLIENT, "sources": [], "sensitive": field in SENSITIVE_FIELDS,
            "edited": True, "touched": True, "priority": False, "conflict": None, "hidden": False, "added_version": 0,
            "key": key_of(text), "group": None, "kind": None, "rule": None}


def apply_ops(data: dict, answers: dict, base: dict, ops, *, brief_data: dict | None = None) -> tuple:
    """Применить правки клиента (PATCH и несохраненные правки подтверждения). Возвращает (data, answers, base) копиями.
    Правки в терминах id элементов: повтор после перечитывания черновика безопасен. Анкету не трогает."""
    data, answers, base = copy.deepcopy(data), copy.deepcopy(answers or {}), copy.deepcopy(base or {})
    fields = data.setdefault("fields", {f: [] for f in PROFILE_FIELDS})
    used = _all_ids(data)
    for n, raw in enumerate(ops or []):
        op = raw.get("op") if isinstance(raw, dict) else getattr(raw, "op", None)
        get = (lambda k, r=raw: r.get(k)) if isinstance(raw, dict) else (lambda k, r=raw: getattr(r, k, None))
        field, item_id, value = get("field"), get("item_id"), get("value")
        if op not in OPS:
            raise DraftError("bad_value", field if isinstance(field, str) else None)
        if field in QUESTIONS:
            _apply_question(data, answers, op, field, value, used)
            continue
        if field not in PROFILE_FIELDS:
            raise DraftError("bad_value", None)
        items = fields.setdefault(field, [])
        if op == "set_text":
            text = _clean_value(field, value)
            new_id = _new_client_id(data, items, field, item_id) if item_id is not None else None
            if item_id is None or new_id:
                if field in SINGLE_FIELDS and any(visible(i) for i in items):
                    raise DraftError("bad_value", field)
                if text and sum(1 for i in items if visible(i)) >= MAX_ITEMS:
                    raise DraftError("too_long", field, MAX_ITEMS)
                if text:
                    _trim_hidden(items)
                    items.append(_client_item(field, text, used, n, new_id))
                continue
            item = _find(items, item_id, field)
            if not text:
                _remove(items, item)
                continue
            if item.get("hidden"):  # стерли и набрали заново тем же id (кабинет шлет каждый ввод): элемент снова виден
                if field in SINGLE_FIELDS and any(visible(i) for i in items if i is not item):
                    raise DraftError("bad_value", field)
                item.update(hidden=False, touched=True)
            if text != item.get("text"):
                if item.get("key") and item.get("origin") != CLIENT:
                    item["was"] = (item.get("was") or [])[-4:] + [item["key"]]  # исправленное с сайта не вернется
                item.update(text=text, origin=CLIENT, status=SUGGESTED, edited=True, touched=True, sources=[],
                            conflict=None, key=key_of(text),
                            sensitive=bool(item.get("sensitive")) or field in SENSITIVE_FIELDS)
        elif op == "add":
            text = _clean_value(field, value)
            if not text:
                raise DraftError("bad_value", field)
            new_id = None
            if item_id is not None:
                if not CLIENT_ID.fullmatch(item_id):
                    raise DraftError("bad_value", field)
                if any(i.get("id") == item_id for i in items):
                    continue  # повтор после потерянного ответа: элемент уже есть (в том числе убранный)
                new_id = _new_client_id(data, items, field, item_id)
            if field in SINGLE_FIELDS and any(visible(i) for i in items):
                raise DraftError("bad_value", field)
            if sum(1 for i in items if visible(i)) >= MAX_ITEMS:
                raise DraftError("too_long", field, MAX_ITEMS)
            _trim_hidden(items)
            items.append(_client_item(field, text, used, n, new_id))
        elif op == "remove":
            _remove(items, _find(items, item_id, field))
        elif op == "move":
            item = _find(items, item_id, field)
            try:
                to = int(value)
            except (TypeError, ValueError):
                raise DraftError("bad_value", field) from None
            items.remove(item)
            items.insert(max(0, min(to, len(items))), item)
            item["touched"] = True
        elif op == "mark_priority":
            if field not in PRIORITY_FIELDS or value not in ("1", "0", "true", "false"):
                raise DraftError("bad_value", field)
            item = _find(items, item_id, field)
            on = value in ("1", "true")
            if on and sum(1 for i in items if i.get("priority") and i is not item) >= MAX_PRIORITY:
                raise DraftError("too_long", field, MAX_PRIORITY)
            item.update(priority=on, touched=True)
        elif op == "resolve":
            item = _find(items, item_id, field)
            options = item.get("conflict") or []
            if not options:
                raise DraftError("bad_value", field)
            if value == "none":
                item.update(hidden=True, touched=True)
            elif value == "both":
                item.update(text="\n".join(one_line(o["text"]) for o in options), status=FOUND, origin=SITE,
                            conflict=None, touched=True, edited=False, sources=[s for o in options for s in
                                                                                o.get("sources") or []])
            else:
                try:
                    chosen = options[int(value)]
                except (TypeError, ValueError, IndexError):
                    raise DraftError("bad_value", field) from None
                item.update(text=chosen["text"], status=FOUND, origin=SITE, conflict=None, touched=True,
                            sources=list(chosen.get("sources") or []), key=key_of(chosen["text"]))
        elif op == "rebase":
            keep = get("keep")
            if keep not in ("draft", "brief"):
                raise DraftError("bad_value", field)
            current = norm((brief_data or {}).get(field) or "")
            base[field] = current
            for item in fields.get(field, []):  # анкета другая: подтвержденным остается только то, что в ней есть
                if confirmed_text(item) is not None and not in_text(field, current, confirmed_text(item)):
                    item["ctext"] = None
            if keep == "brief":
                fields[field] = [_brief_item(field, current, 0)] if current else []
                for qid, f in QUESTION_FIELD.items():
                    if f == field:
                        answers.pop(qid, None)
        elif op == "choose":
            raise DraftError("bad_value", field)  # выбор только у вопросов
    return data, answers, base


def _trim_hidden(items):
    """Убранный ввод клиента хранится скрытым, но не без конца: сверх MAX_ITEMS скрытых самый старый стирается."""
    gone = [i for i in items if i.get("hidden") and i.get("origin") == CLIENT and not i.get("was")]
    if len(items) - sum(1 for i in items if visible(i)) >= MAX_ITEMS and gone:
        items.remove(gone[0])


def _remove(items, item):
    """Убранное остается скрытым (и ввод клиента): повтор add с тем же id ничего не вернет, значение не предлагается
    заново."""
    item.update(hidden=True, touched=True)


def _apply_question(data, answers, op, qid, value, used):
    field = QUESTION_FIELD[qid]
    items = data["fields"].setdefault(field, [])
    ans = dict(_answer(answers, qid))
    if op == "set_text":
        ans["own"] = _clean_value(qid, value, MAX_OWN)
    elif op == "choose":
        if not isinstance(value, str) or len(value) > 4000:
            raise DraftError("bad_value", qid)
        chosen = [v for v in value.split(",") if v] if value else []
        if len(chosen) > MAX_CHOICE:
            raise DraftError("too_long", qid, MAX_CHOICE)
        fixed = {oid for oid, _ in FIXED_OPTIONS.get(qid, ())}
        item_ids = {i["id"] for i in items}
        if any(c not in fixed and c not in item_ids for c in chosen):
            raise DraftError("bad_value", qid)
        ans["options"] = [c for c in chosen if c in fixed]
        picked = [c for c in chosen if c in item_ids]
        if qid in (Q_SERVICES, Q_REGIONS):  # «в первую очередь» и порядок; невыбранное остается в списке
            if qid == Q_SERVICES and len(picked) > MAX_PRIORITY:
                raise DraftError("too_long", qid, MAX_PRIORITY)
            for item in items:
                on = item["id"] in picked
                if bool(item.get("priority")) != on:
                    item.update(priority=on, touched=True)
            _reorder(items, picked)
        elif qid == Q_AUDIENCE:  # снятый предложенный вариант убирается из черновика
            for item in items:
                if item.get("origin") == BRIEF or item.get("status") == NEEDS_INPUT:
                    continue
                hide = item["id"] not in picked
                if bool(item.get("hidden")) != hide:
                    item.update(hidden=hide, touched=True)
    else:
        raise DraftError("bad_value", qid)
    answers[qid] = ans


def _reorder(items, first_ids):
    """Выбранные идут первыми в порядке выбора, остальные за ними в прежнем порядке."""
    pos = {i: n for n, i in enumerate(first_ids)}
    head = sorted((i for i in items if i["id"] in pos), key=lambda i: pos[i["id"]])
    tail = [i for i in items if i["id"] not in pos]
    for i in head:
        i["touched"] = True
    items[:] = head + tail


# ---------------------------------------------------------------- вид для кабинета

def public_item(item: dict) -> dict:
    """Элемент для GET: без ключей, групп, правил и цитат (цитату кабинет получает запросом источника)."""
    conflict = None
    if item.get("conflict"):
        conflict = [{"text": o.get("text", ""), "page_title": o.get("page_title"), "quote": o.get("quote", "")}
                    for o in item["conflict"]]
    return {"id": item["id"], "text": item.get("text", ""), "status": item.get("status"), "origin": item.get("origin"),
            "sensitive": bool(item.get("sensitive")),
            "sources": [{"page_title": s.get("page_title")} for s in item.get("sources") or []],
            "conflict": conflict, "priority": bool(item.get("priority"))}


def find_item(draft: dict, item_id: str) -> dict | None:
    for items in draft.get("fields", {}).values():
        for item in items:
            if item.get("id") == item_id and visible(item):
                return item
    return None
