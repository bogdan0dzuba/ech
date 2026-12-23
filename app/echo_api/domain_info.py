"""Что мы нашли о домене клиента: держатель серверов имен (NS) зоны и запись Domain Connect (Issue #496).

Только чтение и только стандартная библиотека: вопросы идут своим клиентом DNS (echo_api.blog_dns) напрямую к открытым
резолверам, на сайт клиента модуль не ходит. Исследование таблицы: ChatGPT, Issue #498 (docs/CONNECT-AUTO.md, раздел 4.1).

Правила честности: DNS не ответил или время вышло = «no_data», а не «нет». Неизвестный держатель = «unknown» (это
не ошибка). Смешанные или неизвестные NS не угадываем. Составные зоны без публичного списка суффиксов не угадываем
(co.uk, com.ru): «no_data».

Результат (`discover(host, resolver)`):
    {"provider": id, "ns": [имена], "zone": "example.ru" | None, "legacy": bool, "reason": код | None,
     "domain_connect": {"status": "found" | "not_found" | "no_data", "value": "api.example.com" | None}}
id провайдера: PROVIDERS. `ns` и `reason` нужны экрану и поддержке, а не как источник правды о владельце домена:
держатель NS это не обязательно продавец домена и не хостинг сайта.
"""
import re
import secrets
import time
from typing import NamedTuple

from echo_api import blog_dns

# Провайдеры, которых можно получить в ответе. nic_ru зарезервирован: официального списка NS RU-CENTER у нас нет,
# поэтому серверы nic.ru сейчас дают «unknown» с именами в `ns` (не классифицировать все *.nic.ru без проверки).
PROVIDERS = ("beget", "timeweb", "regru", "regru_hosting", "selectel", "nic_ru", "yandex360", "cloudflare")
UNKNOWN = "unknown"
NO_DATA = "no_data"

MAX_ZONE_STEPS = 4  # сколько имен вверх от домена проверяем на NS (простое правило без публичного списка суффиксов)
MAX_NS = 8  # сколько NS показываем; классифицируются все (до MAX_ALL_NS)
MAX_ALL_NS = 64  # больше NS: unknown, reason too_many_ns (resolver и так отбрасывает ответ с 65+ записями)
INVALID_NS = "<invalid>"  # метка нечитаемого имени NS в списке до классификации (не имя узла: ни одно правило не подходит)
DNS_BUDGET = 8.0  # секунд на все вопросы DNS одной пробы (зона, _domainconnect, поддомен блога вместе); потом «нет данных»
DNS_RESERVE = 2.0  # из них секунд, которые берегутся для поддомена блога (зона и _domainconnect тратят не больше остального)
DNS_TIMEOUT = 2.0  # секунд на один ответ резолвера (UDP; TCP только при обрезанном ответе)
# Первые метки составных зон (co.uk, com.ru, msk.ru, pp.ru): ответ NS у такого имени про зону целиком, а не про домен клиента
COMPOUND_FIRST_LABELS = frozenset({"co", "com", "net", "org", "gov", "edu", "ac", "mil", "nom", "msk", "spb", "pp"})

# Дата получения исследования ChatGPT для Issue #498 (15.12.2026), из него взята вся таблица. Это не проверка живых
# доменов: записи на реальных доменах не сверялись. Поле NsRule.checked хранит эту дату, у beget.ru дату живой сверки.
CHECKED = "2026-12-15"


class NsRule(NamedTuple):
    provider: str
    kind: str  # exact: имя целиком; suffix: любое имя ниже этого (граница по точке)
    name: str
    legacy: bool
    checked: str
    source: str


def _rule(provider, kind, name, source, legacy=False, checked=CHECKED):
    return NsRule(provider, kind, name, legacy, checked, source)


# Источник таблицы: исследование ChatGPT в Issue #498 от 15.12.2026 по открытым справкам провайдеров (без входа в
# кабинеты). Живыми доменами не сверялось, кроме Beget (ниже).
_BEGET = "https://beget.com/ru/kb/how-to/domains/izmenenie-ns-serverov-dlya-domennogo-imeni"
# ns1/ns2.beget.ru: кнопка делегирования в панели Beget ставит все шесть серверов. Живая сверка 23.12.2026 на домене
# chuikoff-partners.ru (dns.yml, запуск 51372424689). Без них домен с полным набором Beget давал unknown.
_BEGET_LIVE = "https://github.com/bogdan0dzuba/ech/actions/runs/51372424689"
# Timeweb хостинг и Timeweb Cloud используют одни NS: тип кабинета по NS не определить (id один, timeweb).
_TIMEWEB = "https://timeweb.com/ru/docs/domeny/resursnye-zapisi-domena-dns-zapisi/nastrojka-dns-zapisej/ns/"
_REGRU_BASE = "https://help.reg.ru/support/dns-servery-i-nastroyka-zony/nastroyka-resursnykh-zapisey-dns/"
_REGRU = _REGRU_BASE + "nastroyka-resursnykh-zapisey-v-lichnom-kabinete"  # ns1/ns2.reg.ru: личный кабинет
_REGRU_HOSTING = _REGRU_BASE + "nastroyka-resursnykh-zapisey-na-hostinge"  # ns1/ns2.hosting.reg.ru: панель хостинга
_SELECTEL = "https://docs.selectel.ru/dns-hosting/about-dns/"
# Старые ns1-4.selectel.ru по документации Selectel отключены с 01.12.2026: признак legacy, на их работу не рассчитывать.
_YANDEX = "https://www.yandex.ru/support/yandex-360/business/admin/ru/domains/register/delegate"
_CLOUDFLARE = "https://developers.cloudflare.com/dns/nameservers/"
# RU-CENTER: семейство nic.ru только предварительный признак, точный список по справке не найден: правил нет.

NS_TABLE = (
    _rule("beget", "exact", "ns1.beget.com", _BEGET),
    _rule("beget", "exact", "ns2.beget.com", _BEGET),
    _rule("beget", "exact", "ns1.beget.pro", _BEGET),
    _rule("beget", "exact", "ns2.beget.pro", _BEGET),
    _rule("beget", "exact", "ns1.beget.ru", _BEGET_LIVE, checked="2026-12-23"),
    _rule("beget", "exact", "ns2.beget.ru", _BEGET_LIVE, checked="2026-12-23"),
    _rule("timeweb", "exact", "ns1.timeweb.ru", _TIMEWEB),
    _rule("timeweb", "exact", "ns2.timeweb.ru", _TIMEWEB),
    _rule("timeweb", "exact", "ns3.timeweb.org", _TIMEWEB),
    _rule("timeweb", "exact", "ns4.timeweb.org", _TIMEWEB),
    _rule("regru", "exact", "ns1.reg.ru", _REGRU),
    _rule("regru", "exact", "ns2.reg.ru", _REGRU),
    _rule("regru_hosting", "exact", "ns1.hosting.reg.ru", _REGRU_HOSTING),
    _rule("regru_hosting", "exact", "ns2.hosting.reg.ru", _REGRU_HOSTING),
    _rule("selectel", "exact", "a.ns.selectel.ru", _SELECTEL),
    _rule("selectel", "exact", "b.ns.selectel.ru", _SELECTEL),
    _rule("selectel", "exact", "c.ns.selectel.ru", _SELECTEL),
    _rule("selectel", "exact", "d.ns.selectel.ru", _SELECTEL),
    _rule("selectel", "exact", "ns1.selectel.ru", _SELECTEL, legacy=True),
    _rule("selectel", "exact", "ns2.selectel.ru", _SELECTEL, legacy=True),
    _rule("selectel", "exact", "ns3.selectel.ru", _SELECTEL, legacy=True),
    _rule("selectel", "exact", "ns4.selectel.ru", _SELECTEL, legacy=True),
    _rule("yandex360", "exact", "dns1.yandex.net", _YANDEX),
    _rule("yandex360", "exact", "dns2.yandex.net", _YANDEX),
    _rule("cloudflare", "suffix", "ns.cloudflare.com", _CLOUDFLARE),
    _rule("cloudflare", "suffix", "foundationdns.com", _CLOUDFLARE),
    _rule("cloudflare", "suffix", "foundationdns.net", _CLOUDFLARE),
    _rule("cloudflare", "suffix", "foundationdns.org", _CLOUDFLARE),
)

_HOST = re.compile(r"^[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?(\.[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?)+\Z")
# значение _domainconnect: имя узла API, иногда с путем (спецификация Domain Connect); ссылку по нему мы не открываем
MAX_DC_VALUE = 400  # длиннее значение не сверяем с шаблоном (TXT бывает до 64 КБ)
DC_VALUE = re.compile(r"^[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?(\.[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?)+(/[a-z0-9._~/-]{0,100})?\Z")


def normalize_ns(value):
    """Имя сервера имен: без пробелов и конечной точки, в нижнем регистре. Не имя узла: None."""
    if not isinstance(value, str):
        return None
    name = value.strip().rstrip(".").lower()
    return name if len(name) <= 253 and _HOST.match(name) else None


def match_ns(name):
    """Правило таблицы для нормализованного имени или None. Точное имя или суффикс по границе точки, не substring:
    evilbeget.com и beget.com.evil.ru это не Beget."""
    for rule in NS_TABLE:
        if rule.kind == "exact" and name == rule.name:
            return rule
        if rule.kind == "suffix" and name.endswith("." + rule.name) and len(name) > len(rule.name) + 1:
            return rule
    return None


def classify(ns_names):
    """(provider, legacy) по списку нормализованных NS. Все серверы одного провайдера: его id. Любой неизвестный или
    разные провайдеры: unknown (смешанные NS не угадываем). Пусто: no_data."""
    if not ns_names:
        return NO_DATA, False
    rules = [match_ns(name) for name in ns_names]
    if any(rule is None for rule in rules):
        return UNKNOWN, False
    providers = {rule.provider for rule in rules}
    if len(providers) != 1:
        return UNKNOWN, False
    return providers.pop(), any(rule.legacy for rule in rules)


REASONS = ("dns_unavailable", "zone_not_found", "zone_step_limit", "compound_zone", "too_many_ns")


def clean_view(raw):
    """Поле domain для кабинета: только известные значения и проверенные имена. Нет поля или оно битое
    (проба старой версии): «no_data», а не «нет»."""
    if not isinstance(raw, dict):
        return _view(NO_DATA)
    provider = raw.get("provider")
    if provider not in PROVIDERS + (UNKNOWN, NO_DATA):
        provider = NO_DATA
    ns = [n for n in (normalize_ns(x) for x in (raw.get("ns") if isinstance(raw.get("ns"), list) else [])[:MAX_NS]) if n]
    zone = normalize_ns(raw.get("zone"))
    dc = raw.get("domain_connect") if isinstance(raw.get("domain_connect"), dict) else {}
    value = dc.get("value")
    if dc.get("status") == "found" and isinstance(value, str) and len(value) <= MAX_DC_VALUE and DC_VALUE.match(value):
        dc_view = {"status": "found", "value": value}
    elif dc.get("status") == "not_found":
        dc_view = {"status": "not_found", "value": None}
    else:
        dc_view = {"status": "no_data", "value": None}
    reason = raw.get("reason") if raw.get("reason") in REASONS else None
    return _view(provider, ns, zone, raw.get("legacy") is True and provider == "selectel", reason, dc_view)


def _view(provider, ns=(), zone=None, legacy=False, reason=None, dc=None):
    return {"provider": provider, "ns": list(ns), "zone": zone, "legacy": legacy, "reason": reason,
            "domain_connect": dc or {"status": "no_data", "value": None}}


class Lookup:
    """Вопросы DNS одной пробы с одним общим бюджетом времени. query(name, rtype) -> список Answer или None (ни один
    резолвер не ответил, бюджет кончился или сбой): None это «нет данных», а не «записи нет».

    Бюджет считается по времени, проведенному в вопросах DNS (не по часам с создания): проба сайта между вопросами идет
    своим сроком, и суммарно DNS не длиннее `budget`. Последние `reserve` секунд берегутся для вопросов с reserved=True
    (поддомен блога): зона и _domainconnect до них не доходят, поэтому поддомену гарантировано не меньше `reserve`.
    Предел одного обмена с резолвером (атрибут timeout у клиента DNS) берется из остатка: на вопрос уходит UDP и TCP к
    каждому серверу, остаток делится на число обменов, и один вопрос не выходит за бюджет."""

    def __init__(self, resolver, clock=time.monotonic, budget=DNS_BUDGET, reserve=DNS_RESERVE):
        self.resolver = resolver
        self.clock = clock
        self.budget = budget
        self.reserve = min(reserve, budget)
        self.spent = 0.0
        self.base_timeout = getattr(resolver, "timeout", None)
        self.asked = 0

    def left(self, reserved=False):
        return self.budget - (0.0 if reserved else self.reserve) - self.spent

    def query(self, name, rtype, reserved=False):
        left = self.left(reserved)
        if left <= 0:
            return None
        if isinstance(self.base_timeout, (int, float)):
            exchanges = 2 * max(1, len(getattr(self.resolver, "servers", ()) or ()))  # UDP и TCP на каждый сервер
            self.resolver.timeout = max(0.05, min(self.base_timeout, left / exchanges))
        self.asked += 1
        started = self.clock()
        try:
            results = self.resolver.lookup(name, rtype)
        except Exception:  # noqa: BLE001 - сбой клиента DNS не должен ронять пробу
            results = None
        finally:
            self.spent += max(0.0, self.clock() - started)
        if results is None:
            return None
        answers = [a for a in results.values() if isinstance(a, blog_dns.Answer)]
        return answers or None


def _ns_of(answers):
    """Все NS из ответов резолверов (классифицируются все, MAX_NS режет только показ). Ответ с CNAME это псевдоним: NS пришли
    бы от чужой зоны, имя зоной не считаем. Имя, не прошедшее проверку, не выбрасывается молча: оно остается как
    INVALID_NS, и такой набор классифицируется как unknown."""
    found = []
    for answer in answers:
        if any(r.rtype == "CNAME" for r in answer.records):
            continue
        for record in answer.records:
            if record.rtype == "NS":
                name = normalize_ns(record.value) or INVALID_NS
                if name not in found:
                    found.append(name)
    if len(found) > MAX_ALL_NS:  # больше предела: часть имен не видна классификации, поэтому «не определили», а не провайдер
        found = found[:MAX_ALL_NS] + [INVALID_NS]
    return found


def find_zone(host, lookup):
    """Ближайший предок домена (включая сам домен), у которого есть NS: поднимаемся по меткам, не больше
    MAX_ZONE_STEPS имен, имя из одной метки (ru) не спрашиваем. -> (zone, ns, reason): reason задан, если зона не найдена:
    "dns_unavailable", "zone_not_found" (все имена до зоны из одной метки проверены, NS нет), "zone_step_limit" (уперлись
    в предел шагов раньше, чем дошли до конца: это «нет данных», а не «зоны нет»), "compound_zone"."""
    labels = host.split(".")
    for step in range(min(MAX_ZONE_STEPS, len(labels) - 1)):
        name = ".".join(labels[step:])
        answers = lookup.query(name, "NS")
        if answers is None:
            return None, [], "dns_unavailable"
        ns = _ns_of(answers)
        if not ns:
            continue
        if name.count(".") == 1 and name.split(".")[0] in COMPOUND_FIRST_LABELS:
            return None, [], "compound_zone"  # co.uk, com.ru: зона целиком, не домен клиента
        return name, ns, None
    if len(labels) - 1 > MAX_ZONE_STEPS:
        return None, [], "zone_step_limit"
    return None, [], "zone_not_found"


def domain_connect(zone, lookup):
    """Запись `_domainconnect.<зона>` (TXT): {"status": found | not_found | no_data, "value": узел API или None}.
    Пустое или не похожее на имя узла значение это not_found: пользоваться им нельзя."""
    answers = lookup.query("_domainconnect." + zone, "TXT")
    if answers is None:
        return {"status": "no_data", "value": None}
    for answer in answers:
        for record in answer.records:
            if record.rtype != "TXT":
                continue
            value = str(record.value).strip().lower()
            if len(value) <= MAX_DC_VALUE and DC_VALUE.match(value):
                return {"status": "found", "value": value}
    return {"status": "not_found", "value": None}


def discover(host, lookup):
    """Провайдер по NS зоны домена и запись Domain Connect. host: имя сайта клиента (punycode, без www)."""
    zone, ns, reason = find_zone(host, lookup)
    if zone is None:
        return _view(NO_DATA, reason=reason)
    provider, legacy = classify(ns)  # по всем NS, включая нечитаемые (они дают unknown)
    shown = [name for name in ns if name != INVALID_NS][:MAX_NS]
    reason = "too_many_ns" if len(ns) > MAX_ALL_NS else None  # NS больше предела: unknown, показаны первые MAX_NS
    return _view(provider, shown, zone, legacy, reason, domain_connect(zone, lookup))


def default_resolver():
    """Клиент DNS по умолчанию: открытые резолверы, короткое ожидание ответа."""
    return blog_dns.Resolver(blog_dns.DEFAULT_RESOLVERS, timeout=DNS_TIMEOUT)


def strip_www(host):
    return host[4:] if host.startswith("www.") else host


class Discovery:
    """Один запуск обнаружения для пробы: общий срок DNS, домен клиента, держатель NS и запись Domain Connect.
    Запросы только к открытым резолверам, на сайт клиента не ходит."""

    def __init__(self, host, resolver, clock=time.monotonic):
        self.host = strip_www(host)
        self.lookup = Lookup(resolver, clock)
        self.domain = discover(self.host, self.lookup)

    def blog_subdomain(self):
        """Есть ли поддомен blog.<хост сайта без www>: ("found", "https://blog.<хост>/"), ("none", None) или ("no_data", None).
        Поддомен считается найденным, если имя разрешается в адрес, а случайное имя рядом нет: иначе в зоне стоит
        wildcard-запись и «blog» ничего не доказывает (тогда «нет данных»). Сайт по этому адресу не открывается."""
        if self.domain["reason"] == "dns_unavailable":
            return "no_data", None
        # blog.<хост сайта>, а не blog.<зона>: сайт может жить на поддомене чужой зоны (client.tilda.ws), и blog.tilda.ws
        # это блог платформы, не клиента. Для сайта на корне зоны (и www) хост и есть зона.
        base = self.host
        name = "blog." + base
        answers = self.lookup.query(name, "A", reserved=True)
        if answers is None:
            return "no_data", None
        if not any(r.rtype == "A" for a in answers for r in a.records):
            return "none", None
        control = self.lookup.query("echo-" + secrets.token_hex(4) + "." + base, "A", reserved=True)
        if control is None or any(r.rtype == "A" for c in control for r in c.records):
            return "no_data", None
        return "found", "https://%s/" % name
