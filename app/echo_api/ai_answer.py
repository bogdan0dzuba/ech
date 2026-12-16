"""Разбор ответа нейросети обычным кодом: бренд, домен, ссылки, конкуренты (Issue #659, docs/AI-VISIBILITY.md, 3.5).

Чистые функции: сети, базы и секретов нет, модель ответ не оценивает. Вход: текст ответа, поле источников
(`citations`), домены и варианты названия клиента, конкуренты из брифа. Выход: словарь признаков (JSON), который
`ai_probe_answer` хранит рядом с текстом и сохраняет после очистки текста по сроку.

Правила:
- Домен: по границам имени в обеих записях (punycode и национальная), IDNA 2008 (`domain_names`). Поддомен клиента
  (`blog.shop.ru`) упоминанием домена не считается, но ссылка на него это ссылка на сайт клиента.
- Бренд: варианты названия из панели (утверждает администратор: написания, транслитерация, без кавычек), регистр,
  «ё» как «е», кавычки и дефисы как разделители слов, организационная форма снимается («ООО «Ромашка»» находит
  «Ромашка»); совпадение только по границам слова, падежи задаются вариантами. Совпадение внутри адреса или внутри
  записи домена брендом не считается: это ссылка и упоминание домена.
- Ссылки: из `citations` и из адресов в тексте (`http(s)://` или `www.`); классы «клиент» (тот же регистрируемый домен),
  «конкурент» (из списка), «прочие».
- Конкуренты: названия и домены из списка брифа, порядок первого упоминания в тексте как наблюдение (не позиция).
- Совпадение короче длинного совпадения другого участника, в которое оно входит, отбрасывается («Ромашка плюс»
  конкурента не считается упоминанием «Ромашки» клиента).
- Нет ответа (пусто) и обрезанный ответ это «нет данных» (None), а не «не упомянут» (False): отсутствие в
  обрезанном тексте ничего не доказывает; найденное в нем остается найденным.
"""
import re
import unicodedata
from dataclasses import dataclass
from functools import lru_cache
from urllib.parse import urlsplit

from echo_api import domain_names as dn

MAX_TEXT = 100_000  # знаков разбора; длиннее: хвост отбрасывается, ответ считается обрезанным
MAX_CITATIONS = 100
MAX_LINKS = 100
MAX_URL = 2048
MIN_ALIAS = 3  # букв и цифр в варианте названия: короче совпадает со словами и частями слов
MAX_ALIAS = 100
MAX_SPANS = 200  # вхождений одного варианта; дальше ничего нового для флагов

CLIENT, COMPETITOR, OTHER = "client", "competitor", "other"

_ORG_WORDS = frozenset(
    "ооо оао зао пао ао ип нко ано фгуп муп гуп мкк "
    "llc ltd inc gmbh corp co ag sa sas bv oy ab as plc llp".split())
_ORG_PHRASES = (("общество", "с", "ограниченной", "ответственностью"), ("акционерное", "общество"),
                ("индивидуальный", "предприниматель"))
_SEP = r"[\s\-‐‑‒–—―−«»\"“”„‟'‘’‚`]"
_WORD = re.compile(r"[^\W_]+")
_URL = re.compile(r"(?i)(?<!\w)(?:https?://|www\.)[^\s<>\[\]()\"“”«»]+")
_TRAIL = ".,;:!?*_'’”»"


def fold(text: str) -> str:
    """Свертка для названий с сохранением длины (позиции те же, что в исходном тексте): совместимые формы (NFKC) по
    знаку, нижний регистр, «ё» как «е». Знак, чья свертка меняет длину, остается как есть."""
    out = []
    for ch in text:
        n = unicodedata.normalize("NFKC", ch)
        if len(n) != 1:
            n = ch
        low = n.lower()
        if len(low) != 1:
            low = n
        out.append("е" if low == "ё" else low)
    return "".join(out)


# --- варианты названия --------------------------------------------------------------------------------------------

def _strip_org(words: list[str]) -> tuple[int, int]:
    """Границы слов названия без организационной формы в начале и в конце (ООО, ИП, АО, LLC, «общество с ограниченной
    ответственностью»): (первое, после последнего). Середина названия не трогается."""
    lo, hi = 0, len(words)
    changed = True
    while changed and lo < hi:
        changed = False
        for phrase in _ORG_PHRASES:
            n = len(phrase)
            if tuple(words[lo:lo + n]) == phrase:
                lo, changed = lo + n, True
            elif hi - lo >= n and tuple(words[hi - n:hi]) == phrase:
                hi, changed = hi - n, True
        if lo < hi and words[lo] in _ORG_WORDS:
            lo, changed = lo + 1, True
        if lo < hi and words[hi - 1] in _ORG_WORDS:
            hi, changed = hi - 1, True
    return lo, hi


def alias_core(value) -> str:
    """Название в свернутом виде из слов через пробел (знаки между словами не сохраняются). ValueError: alias_bad (не
    строка или пусто), alias_short (меньше MIN_ALIAS знаков), alias_org (одна организационная форма), alias_long.
    Проверку делает и запись варианта в панель, и разбор: слишком короткий вариант находил бы чужие слова."""
    if not isinstance(value, str):
        raise ValueError("alias_bad")
    if len(value) > MAX_ALIAS * 4:
        raise ValueError("alias_long")
    core = " ".join(_WORD.findall(fold(value)))
    if not core:
        raise ValueError("alias_bad")
    if len(core) > MAX_ALIAS:
        raise ValueError("alias_long")
    words = core.split()
    if sum(len(w) for w in words) < MIN_ALIAS:
        raise ValueError("alias_short")
    lo, hi = _strip_org(words)
    if lo >= hi:
        raise ValueError("alias_org")  # одна организационная форма без названия («ООО») нашла бы чужие компании
    return core


def brand_variants(value) -> list[str]:
    """Варианты написания одного названия для поиска: как задано (свернуто) и без организационной формы. Знаки внутри
    названия («Mail.ru», «AT&T») сохраняются; остаток короче MIN_ALIAS знаков («ООО», «ИП») варианта не дает."""
    alias_core(value)
    full = fold(value).strip()
    matches = list(_WORD.finditer(full))
    lo, hi = _strip_org([m.group() for m in matches])
    out = [full]
    if 0 < hi - lo < len(matches):
        stripped = full[matches[lo].start():matches[hi - 1].end()]
        try:
            alias_core(stripped)
            out.append(stripped)
        except ValueError:
            pass
    return out


@lru_cache(maxsize=1024)
def _pattern(alias: str) -> re.Pattern:
    """Регэксп варианта: слова через разделитель (пробелы, дефисы, кавычки), знаки между словами как заданы (с
    пробелами вокруг), границы слова с обеих сторон (подчеркивание часть слова: `romashka_shop` это не `romashka`)."""
    parts = []
    last = 0
    for m in _WORD.finditer(alias):
        gap = alias[last:m.start()]
        if parts:
            literal = re.sub(_SEP, "", gap).strip()
            parts.append(r"\s*%s\s*" % re.escape(literal) if literal else _SEP + "+")
        parts.append(re.escape(m.group()))
        last = m.end()
    return re.compile(r"(?<!\w)" + "".join(parts) + r"(?!\w)")


def _alias_spans(folded: str, aliases) -> list[tuple[int, int]]:
    out = []
    for alias in aliases:
        n = 0
        for m in _pattern(alias).finditer(folded):
            out.append((m.start(), m.end()))
            n += 1
            if n >= MAX_SPANS:
                break
    return sorted(set(out))


# --- адреса -------------------------------------------------------------------------------------------------------

def host_of(url) -> str | None:
    """Хост адреса в ASCII (IDNA 2008), без `www.`, или None: не http(s), без домена, IP, localhost, длиннее MAX_URL,
    мусор. Адрес без схемы (поле источников нередко дает `shop.ru/page`) читается как http."""
    if not isinstance(url, str):
        return None
    s = url.strip()
    if not s or len(s) > MAX_URL:
        return None
    if not re.match(r"(?i)[a-z][a-z0-9+.\-]*://", s):
        if ":" in s.split("/", 1)[0] and not re.match(r"[^/]*:\d+(/|$)", s):
            return None  # mailto:, javascript: и подобное
        s = "http://" + s
    try:
        parts = urlsplit(s)
        host = parts.hostname
    except ValueError:
        return None
    if parts.scheme.lower() not in ("http", "https") or not host:
        return None
    try:
        ascii_host = dn.ascii_domain(host)
    except ValueError:
        return None
    return ascii_host[4:] if ascii_host.startswith("www.") and ascii_host.count(".") > 1 else ascii_host


def text_urls(text: str) -> list[tuple[int, int, str]]:
    """Адреса в тексте: (начало, конец, адрес) с `http(s)://` или `www.`; знаки конца фразы не входят в адрес."""
    out = []
    for m in _URL.finditer(text):
        url = m.group().rstrip(_TRAIL)
        if url:
            out.append((m.start(), m.start() + len(url), url))
    return out


def classify(host: str, client_regs, competitor_regs: dict) -> tuple[str, str | None]:
    """Класс хоста: (client | competitor | other, метка конкурента). Регистрируемый домен сравнивается целиком:
    `shop.ru.evil.example` это evil.example, `workshop.ru` это не `shop.ru`."""
    reg = dn.registrable_domain(host)
    if reg in client_regs:
        return CLIENT, None
    if reg in competitor_regs:
        return COMPETITOR, competitor_regs[reg]
    return OTHER, None


# --- разбор -------------------------------------------------------------------------------------------------------

@dataclass(frozen=True)
class Competitor:
    """Конкурент из брифа: метка для показа, названия и домены (хотя бы одно)."""

    label: str
    names: tuple = ()
    domains: tuple = ()


def _inside(span, other) -> bool:
    """span целиком внутри other и короче его."""
    return other[0] <= span[0] and span[1] <= other[1] and (span[1] - span[0]) < (other[1] - other[0])


def _first(spans):
    return spans[0][0] if spans else None


def analyze(text, citations=None, *, domains, brands=(), competitors=(), complete: bool = True) -> dict:
    """Признаки одного ответа. domains: домены клиента (хотя бы один, ValueError bad_domain), brands: варианты
    названия клиента, competitors: список Competitor. complete=False: ответ оборван системой (по длине, по
    времени): ненайденное тогда None. Результат (JSON-совместим):
      status: ok | partial | empty (empty: ответа нет, все признаки None, источники не читаются);
      brand, domain, domain_linked, site_linked: True, False или None; brand_alias: найденный вариант;
      links: [{host, class, from: citation|text, competitor?}] без повторов;
      links_ignored: сколько адресов не разобрано;
      competitors: [{label, via: [name|domain|link]}] (порядок: по первому упоминанию в тексте,
      затем только по ссылке);
      order: порядок первого упоминания в тексте: [{who: client} | {who: competitor, label}]."""
    client_domains = [dn.ascii_domain(d) for d in (domains or ())]
    if not client_domains:
        raise ValueError("bad_domain")
    client_regs = {dn.registrable_domain(d) for d in client_domains}
    comp_domains, comp_regs = {}, {}
    for c in competitors:
        for d in c.domains:
            ascii_d = dn.ascii_domain(d)
            if dn.registrable_domain(ascii_d) in client_regs:
                continue  # домен клиента в списке конкурентов (ошибка данных): это клиент
            comp_domains.setdefault(c.label, []).append(ascii_d)
            comp_regs.setdefault(dn.registrable_domain(ascii_d), c.label)
    empty = {"status": "empty", "brand": None, "brand_alias": None, "domain": None, "domain_linked": None,
             "site_linked": None, "links": [], "links_ignored": 0, "competitors": [], "order": []}
    if not isinstance(text, str) or not text.strip():
        return empty
    partial = not complete
    if len(text) > MAX_TEXT:
        text, partial = text[:MAX_TEXT], True
    low, folded = dn.lowered(text), fold(text)

    # адреса: из текста и из поля источников
    links, seen, ignored = [], set(), 0
    urls = text_urls(text)
    url_spans = [(s, e) for s, e, _ in urls]
    raw = [("text", u) for _, _, u in urls]
    raw += [("citation", c.get("url") if isinstance(c, dict) else c) for c in list(citations or ())[:MAX_CITATIONS]]
    for src, url in raw:
        host = host_of(url)
        if host is None:
            ignored += 1
            continue
        cls, label = classify(host, client_regs, comp_regs)
        if (host, src) in seen or len(links) >= MAX_LINKS:
            continue
        seen.add((host, src))
        row = {"host": host, "class": cls, "from": src}
        if label:
            row["competitor"] = label
        links.append(row)

    # домены клиента и конкурентов в тексте
    dom_spans = sorted({sp for d in client_domains for sp in dn.mention_spans(low, d)})
    comp_dom_spans = {label: sorted({sp for d in ds for sp in dn.mention_spans(low, d)})
                      for label, ds in comp_domains.items()}
    mask = url_spans + [(s, e) for s, e, _ in dom_spans] + [(s, e) for v in comp_dom_spans.values() for s, e, _ in v]

    # названия: все вхождения, совпадение внутри адреса или записи домена не бренд
    brand_aliases = sorted({v for b in brands for v in brand_variants(b)})
    entities = {CLIENT: _alias_spans(folded, brand_aliases)}
    for c in competitors:
        entities[("c", c.label)] = _alias_spans(folded, sorted({v for n in c.names for v in brand_variants(n)}))
    for key, spans in entities.items():
        spans[:] = [sp for sp in spans if not any(m[0] <= sp[0] and sp[1] <= m[1] for m in mask)]
    for key, spans in entities.items():  # короче длинного совпадения другого участника, в которое входит: отбросить
        others = [sp for k, v in entities.items() if k != key for sp in v]
        spans[:] = [sp for sp in spans if not any(_inside(sp, o) for o in others)]
    brand_spans = entities[CLIENT]
    brand_alias = None
    if brand_spans:
        start, end = brand_spans[0]
        for alias in brand_aliases:
            m = _pattern(alias).match(folded, start)
            if m and m.end() == end:
                brand_alias = alias
                break

    found_domain = bool(dom_spans)
    linked_text = any(linked for _, _, linked in dom_spans)
    site_link = any(r["class"] == CLIENT for r in links)
    positions = {}  # метка -> первая позиция в тексте
    via = {}
    client_pos = [p for p in (_first(brand_spans), _first(dom_spans)) if p is not None]
    for c in competitors:
        name_spans = entities[("c", c.label)]
        dom = comp_dom_spans.get(c.label, [])
        cand = [p for p in (_first(name_spans), _first(dom)) if p is not None]
        if name_spans:
            via.setdefault(c.label, []).append("name")
        if dom:
            via.setdefault(c.label, []).append("domain")
        if cand:
            positions[c.label] = min(cand)
    for r in links:
        if r["class"] == COMPETITOR and "link" not in via.get(r["competitor"], []):
            via.setdefault(r["competitor"], []).append("link")
    by_pos = sorted(positions, key=lambda k: (positions[k], k))
    link_only = sorted(k for k in via if k not in positions)
    seq = ([(min(client_pos), "", {"who": CLIENT})] if client_pos else [])
    seq += [(positions[k], k, {"who": COMPETITOR, "label": k}) for k in by_pos]
    order = [row for _, _, row in sorted(seq, key=lambda t: (t[0], t[1]))]

    def flag(found: bool):
        return True if found else (None if partial else False)

    return {
        "status": "partial" if partial else "ok",
        "brand": flag(bool(brand_spans)), "brand_alias": brand_alias,
        "domain": flag(found_domain), "domain_linked": flag(linked_text),
        "site_linked": flag(site_link),
        "links": links, "links_ignored": ignored,
        "competitors": [{"label": k, "via": via[k]} for k in by_pos + link_only],
        "order": order,
    }
