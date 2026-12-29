"""Имена доменов: запись в ASCII и кириллицей (IDNA 2008), упоминание домена в тексте, регистрируемый домен.

Общий модуль без сети, базы и секретов. Раньше жил в `audit_ai.py` (каркас бесплатного аудита, Issue #201) и
`audit_service.py` (лимит по сайту); сюда вынесен для разбора ответов нейросетей (Issue #659, docs/AI-VISIBILITY.md,
раздел 3.5) и бесплатного аудита одним кодом. `audit_ai` и `audit_service` импортируют отсюда прежние имена.

IDNA 2008 (пакет idna, уже в requirements.lock), а не кодек Python (IDNA 2003): для доменов с «ß», «ς» и другими
символами, где две редакции дают разный punycode, берется запись, которую выдает современный регистратор
(ограничение каркаса, docs/AUDIT-AI.md, раздел «Что еще не сделано»). Вход проходит отображение UTS 46 (регистр,
полноширинные знаки), поэтому «Пример.РФ» и «пример.рф» один домен.
"""
import re

import idna

_LABEL = re.compile(r"[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?")


def ascii_domain(domain) -> str:
    """Домен в виде ASCII (punycode для .рф и других), IDNA 2008. Строгая проверка: метки до 63 знаков, не меньше двух
    меток, последняя не из одних цифр (не IP), без пробелов и переводов строки. Иначе ValueError(bad_domain)."""
    if not isinstance(domain, str) or not domain or len(domain) > 253:
        raise ValueError("bad_domain")
    try:
        ascii_form = idna.encode(domain.strip("."), uts46=True).decode("ascii").lower()
    except (UnicodeError, idna.IDNAError):  # IDNAError это UnicodeError, но имя явное
        raise ValueError("bad_domain") from None
    labels = ascii_form.split(".")
    if len(ascii_form) > 253 or len(labels) < 2 or not all(_LABEL.fullmatch(x) for x in labels) or labels[-1].isdigit():
        raise ValueError("bad_domain")
    return ascii_form


def display_domain(domain) -> str:
    """Домен для людей: кириллические домены пишем кириллицей, как их пишут люди и модели (IDNA 2008)."""
    ascii_form = ascii_domain(domain)
    try:
        return idna.decode(ascii_form)
    except (UnicodeError, idna.IDNAError):
        return ascii_form


def shown_host(host: str) -> str:
    """Имя сайта из отчета для показа. Форма принимает и имена, которые IDNA не разбирает (ab--cd.ru, xn--a.ru):
    одна такая строка не должна ронять список, показываем ее как есть."""
    try:
        return display_domain(host)
    except ValueError:
        return host


_ADDRESS = re.compile(
    r"(?:https?://)?(?:www\.(?=[^\s/]+\.))?([^\s/?#:@]+\.[^\W\d_][\w-]+)((?:/[^\s?#]*)?)", re.IGNORECASE)


def plain_name(name: str) -> str:
    """Название, записанное адресом сайта, для показа: без протокола, «www.» и косой черты в конце, punycode
    буквами. Обычное название («Кухни на заказ», «ООО Ромашка») не меняется."""
    found = _ADDRESS.fullmatch(name.strip())
    if not found:
        return name
    host, path = found.group(1), found.group(2).rstrip("/")
    if "xn--" in host.lower():
        try:
            host = display_domain(host)
        except ValueError:
            pass
    return host + path


def name_forms(domain) -> list[str]:
    """Обе записи домена: punycode и кириллическая (или иная национальная); модель может написать любую."""
    return sorted({ascii_domain(domain), display_domain(domain)})


def lowered(text: str) -> str:
    """Нижний регистр с сохранением длины: позиции в результате совпадают с позициями в исходном тексте (у «İ» и
    некоторых лигатур `str.lower` меняет длину, такой знак остается как есть)."""
    out = []
    for ch in text:
        low = ch.lower()
        out.append(low if len(low) == 1 else ch)
    return "".join(out)


def boundary_ok(text: str, i: int, name: str) -> tuple[bool, bool]:
    """Вхождение name в text[i:] это упоминание именно этого домена? (упоминание, с адресом ссылки). Граница имени:
    перед ним не буква, цифра, дефис или точка (допустимо только `www.`), после него не буква, цифра, дефис и не
    продолжение имени через точку (`shop.ru.evil.example`); точка конца предложения допустима. Поддомен
    (`blog.shop.ru`) упоминанием домена не считается: это адрес сайта клиента, его видит классификация ссылок."""
    end = i + len(name)
    before = text[:i]
    www = before.endswith("www.")
    head = before[:-4] if www else before
    if head and (head[-1].isalnum() or head[-1] in "-._"):
        return False, False
    if end < len(text):
        nxt = text[end]
        after = text[end + 1] if end + 1 < len(text) else ""
        if nxt.isalnum() or nxt in "-_" or (nxt == "." and (after.isalnum() or after in ("-", "_"))):
            return False, False
    return True, head.endswith("//")


def mention_spans(low: str, domain) -> list[tuple[int, int, bool]]:
    """Все упоминания домена в тексте, уже приведенном `lowered`: (начало, конец, со ссылкой). Начало включает `www.`
    перед именем, если оно есть. Позиции те же, что в исходном тексте."""
    out = []
    for name in name_forms(domain):
        pos = low.find(name)
        while pos >= 0:
            ok, url = boundary_ok(low, pos, name)
            if ok:
                start = pos - 4 if low[:pos].endswith("www.") else pos
                out.append((start, pos + len(name), url))
            pos = low.find(name, pos + 1)
    return sorted(set(out))


def find_mention_at(low: str, domain) -> tuple[bool, bool, int | None]:
    """(упомянут, со ссылкой, позиция первого упоминания) в тексте, уже приведенном `lowered`. Позиция в этом же
    тексте (а значит и в исходном), None если упоминаний нет."""
    spans = mention_spans(low, domain)
    return bool(spans), any(linked for _, _, linked in spans), (spans[0][0] if spans else None)


def find_mention(text: str, domain) -> tuple[bool, bool]:
    """(упомянут, со ссылкой) по границам имени домена в ответе; регистр не важен."""
    mentioned, linked, _ = find_mention_at(lowered(text), domain)
    return mentioned, linked


# Вторые уровни, под которыми регистрируют отдельные сайты: домен считается по трем меткам (com.ru, msk.ru, tilda.ws).
# Список приближенный (полного списка публичных суффиксов в коде нет): неполнота делает лимит строже для чужих
# сайтов того же суффикса, а не мягче для одного сайта.
_SLD_COMMON = frozenset("com co org net gov edu ac biz info pp mil int".split())
_SLD_RU_REGIONS = frozenset((
    "msk spb nov nnov kuban chel krsk kazan samara ekat yar vrn dp tula tver tom perm omsk nsk nsk irkutsk "
    "vladimir vologda bryansk ryazan smolensk yaroslavl khv vl sakhalin altai bashkiria dagestan tatarstan").split())
_SHARED_SUFFIXES = frozenset((
    "github.io gitlab.io netlify.app vercel.app pages.dev tilda.ws wixsite.com wordpress.com blogspot.com "
    "narod.ru ucoz.ru ucoz.net ucoz.com nethouse.ru 1gb.ru bget.ru beget.tech tb.ru myshopify.com herokuapp.com "
    "web.app firebaseapp.com appspot.com ukit.me taplink.ws duckdns.org azurewebsites.net pythonanywhere.com glitch.me "
    "onrender.com fly.dev weebly.com repl.co").split())


def on_platform(host: str) -> bool:
    """Сайт на адресе конструктора или хостинга (client.tilda.ws): своего домена нет, записи добавить негде."""
    low = host.lower().rstrip(".")
    return any(low == s or low.endswith("." + s) for s in _SHARED_SUFFIXES)


# Страница в соцсети или мессенджере: сайта, который можно подключить, за таким адресом нет
_SOCIAL = frozenset((
    "instagram.com vk.com vk.ru vk.me vk.link vkontakte.ru vkvideo.ru "
    "t.me telegram.me telegram.org ok.ru facebook.com fb.com youtube.com youtu.be tiktok.com "
    "dzen.ru rutube.ru threads.net threads.com x.com twitter.com pinterest.com linkedin.com wa.me whatsapp.com "
    "max.ru").split())


def is_social(host: str) -> bool:
    low = host.lower().rstrip(".")
    return any(low == s or low.endswith("." + s) for s in _SOCIAL)


# Карты, справочники, отзовики, маркетплейсы и порталы: внутри живут страницы чужих компаний
_LISTINGS = frozenset((
    "yandex.ru yandex.com ya.ru google.com google.ru goo.gl 2gis.ru 2gis.com zoon.ru yell.ru flamp.ru orgpage.ru "
    "spravker.ru rusprofile.ru list-org.com otzovik.com irecommend.ru tripadvisor.ru tripadvisor.com prodoctorov.ru "
    "docdoc.ru profi.ru youdo.com avito.ru ozon.ru wildberries.ru aliexpress.ru aliexpress.com apple.com hh.ru "
    "vc.ru habr.com taplink.cc").split())


def is_page_on_platform(host: str, path: str = "") -> bool:
    """Адрес это страница компании на чужой площадке, а не ее сайт: соцсеть всегда, карты, справочник и маркетплейс
    только с путем или поддоменом. Голый домен (`avito.ru`) это сама площадка: она тоже бывает конкурентом."""
    low = host.lower().rstrip(".").removeprefix("www.")
    if is_social(low):
        return True
    domain = registrable_domain(low)
    return domain in _LISTINGS and (low != domain or bool(path.strip("/")))


def registrable_domain(host: str) -> str:
    """Домен, который считается одним сайтом: s0.victim.ru и s1.victim.ru это victim.ru. Хост в ASCII (punycode)."""
    labels = [x for x in host.lower().rstrip(".").split(".") if x]
    if len(labels) <= 2:
        return ".".join(labels)
    tail2 = ".".join(labels[-2:])
    if tail2 in _SHARED_SUFFIXES:
        return ".".join(labels[-3:])
    if len(labels[-1]) == 2 and (labels[-2] in _SLD_COMMON or (labels[-1] == "ru" and labels[-2] in _SLD_RU_REGIONS)):
        return ".".join(labels[-3:])
    return tail2
