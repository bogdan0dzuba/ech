"""Роботы нейросетей на блогах клиентов: разбор записей журнала Caddy, проверка адреса, агрегаты (Issue #611, B11.3).

Чистая часть без базы и сети: перечень роботов, разбор записи журнала доступа Caddy, проверка адреса по опубликованным
диапазонам издателя или по обратной записи DNS, накопление в памяти. Службу (прием записей, базу, загрузку диапазонов)
делает echo_api.ai_bots_service, устройство и решение: docs/AI-BOTS.md.

Адрес робота и строка агента живут только в памяти службы до ближайшей записи в базу (несколько минут); в базу уходят
только агрегаты (день, клиент, семейство, класс, путь, статус проверки, число). Визит робота не цитирование и не
рекомендация (AGENTS.md, docs/AI-VISIBILITY.md, слой 4).
"""
from __future__ import annotations

import ipaddress
import json
import re
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from urllib.parse import unquote
from zoneinfo import ZoneInfo

MSK = ZoneInfo("Europe/Moscow")

# Классы роботов. Четыре, а не три из Issue #611: «ИИ-поиск» разделен на индекс (робот обходит страницы заранее) и
# запрос пользователя (страницу открыли, потому что человек задал вопрос ассистенту), это разные сигналы для клиента.
CLASSES = ("search", "ai_training", "ai_search", "ai_user")
CLASS_LABELS = {
    "search": "Поисковые системы",
    "ai_training": "Собирают тексты для обучения нейросетей",
    "ai_search": "Собирают страницы для ответов нейросетей",
    "ai_user": "Нейросеть открыла страницу по вопросу человека",
}
# Статусы проверки адреса (Issue #611, пункт 1).
CONFIRMED = "confirmed"  # адрес в опубликованных диапазонах издателя или обратная запись DNS подтверждена прямой
# проверить не удалось: диапазоны не загружены или устарели, DNS не ответил, запрос через посредника
UNCONFIRMED = "unconfirmed"
NO_RANGES = "no_ranges"  # издатель не публикует ни диапазонов, ни способа проверки
FAKE = "fake"  # диапазоны загружены свежими (или DNS ответил), а адрес им не принадлежит: строка агента подделана
STATUSES = (CONFIRMED, UNCONFIRMED, NO_RANGES, FAKE)
STATUS_LABELS = {
    CONFIRMED: "подтвержден",
    UNCONFIRMED: "не подтвержден",
    NO_RANGES: "нет опубликованных диапазонов",
    FAKE: "подделка",
}

# Опубликованные диапазоны (формат Google: {"prefixes": [{"ipv4Prefix": ...}, {"ipv6Prefix": ...}]}).
# Адреса сверены 16.12.2026 по справкам издателей через вторичный источник: сами страницы недоступны из среды агента.
# Устаревший или неверный адрес не ломает подсчет: робот этого источника получает «не подтвержден», сбой загрузки
# виден в состоянии службы (ai_bot_collector.ranges) и в журнале службы.
SOURCES = {
    "google": "https://developers.google.com/static/crawling/ipranges/common-crawlers.json",
    "bing": "https://www.bing.com/toolbox/bingbot.json",
    "apple": "https://search.developer.apple.com/applebot.json",
    "openai_gptbot": "https://openai.com/gptbot.json",
    "openai_search": "https://openai.com/searchbot.json",
    "openai_user": "https://openai.com/chatgpt-user.json",
    "anthropic": "https://claude.com/crawling/bots.json",
    "perplexity_bot": "https://www.perplexity.com/perplexitybot.json",
    "perplexity_user": "https://www.perplexity.com/perplexity-user.json",
    "mistral_user": "https://mistral.ai/mistralai-user-ips.json",
    "duckduckgo_assist": "https://duckduckgo.com/duckassistbot.json",
    "commoncrawl": "https://index.commoncrawl.org/ccbot.json",
}
# Строгие источники: адрес и назначение списка подтверждены страницей самого издателя (Google, OpenAI gptbot и
# chatgpt-user, Anthropic, DuckDuckGo по приемке PR 684; Perplexity www.perplexity.com по странице docs.perplexity.ai,
# прочитанной через поиск 16.12.2026, сайт вне сети среды). Адрес вне их диапазонов дает «подделку». Остальные
# нестрогие: Bing, Apple, OpenAI searchbot, Common Crawl (адрес на странице commoncrawl.org через поиск, но издатель
# советует еще обратную запись DNS) и Mistral (адрес первично не подтвержден); неполный или неверный список дал бы
# ложную «подделку», поэтому промах там дает «не подтвержден».
STRICT_SOURCES = frozenset({"google", "openai_gptbot", "openai_user", "anthropic", "perplexity_bot", "perplexity_user",
                            "duckduckgo_assist"})
# Обратная запись DNS с прямой проверкой: способ, который издатель называет сам (Яндекс диапазонов не публикует).
RDNS = {"yandex": ("yandex.ru", "yandex.net", "yandex.com")}


@dataclass(frozen=True)
class Bot:
    family: str  # имя семейства в базе и в кабинете
    tokens: tuple[str, ...]  # подстроки строки агента (без учета регистра)
    bot_class: str
    source: str | None = None  # ключ SOURCES
    rdns: str | None = None  # ключ RDNS
    publisher: str = ""


# Порядок важен: первое совпадение. Названия семейств не пересекаются по подстроке
# (Claude-SearchBot не содержит ClaudeBot).
CATALOG: tuple[Bot, ...] = (
    Bot("ChatGPT-User", ("chatgpt-user",), "ai_user", source="openai_user", publisher="OpenAI"),
    Bot("OAI-SearchBot", ("oai-searchbot",), "ai_search", source="openai_search", publisher="OpenAI"),
    Bot("GPTBot", ("gptbot",), "ai_training", source="openai_gptbot", publisher="OpenAI"),
    Bot("Claude-User", ("claude-user",), "ai_user", source="anthropic", publisher="Anthropic"),
    Bot("Claude-SearchBot", ("claude-searchbot",), "ai_search", source="anthropic", publisher="Anthropic"),
    Bot("ClaudeBot", ("claudebot",), "ai_training", source="anthropic", publisher="Anthropic"),
    Bot("Perplexity-User", ("perplexity-user",), "ai_user", source="perplexity_user", publisher="Perplexity"),
    Bot("PerplexityBot", ("perplexitybot",), "ai_search", source="perplexity_bot", publisher="Perplexity"),
    Bot("MistralAI-User", ("mistralai-user",), "ai_user", source="mistral_user", publisher="Mistral AI"),
    Bot("DuckAssistBot", ("duckassistbot",), "ai_user", source="duckduckgo_assist", publisher="DuckDuckGo"),
    Bot("Meta-ExternalFetcher", ("meta-externalfetcher",), "ai_user", publisher="Meta"),
    Bot("Meta-ExternalAgent", ("meta-externalagent",), "ai_training", publisher="Meta"),
    Bot("CCBot", ("ccbot",), "ai_training", source="commoncrawl", publisher="Common Crawl"),
    Bot("Bytespider", ("bytespider",), "ai_training", publisher="ByteDance"),
    Bot("Amazonbot", ("amazonbot",), "ai_training", publisher="Amazon"),
    Bot("YandexAdditional", ("yandexadditional",), "ai_search", rdns="yandex", publisher="Яндекс"),
    Bot("YandexBot", ("yandexbot", "yandexmobilebot"), "search", rdns="yandex", publisher="Яндекс"),
    Bot("Googlebot", ("googlebot",), "search", source="google", publisher="Google"),
    Bot("Bingbot", ("bingbot",), "search", source="bing", publisher="Microsoft"),
    Bot("Applebot", ("applebot",), "search", source="apple", publisher="Apple"),
)
FAMILIES = {b.family: b for b in CATALOG}


def caddy_ua_regex() -> str:
    """Выражение для Caddyfile: запросы с другой строкой агента Caddy в журнал не пишет совсем (log_skip), поэтому
    адреса людей до службы не доходят. Тест сверяет его с ops/Caddyfile. Знаки токенов только a-z и дефис: без
    экранирования, обратная косая черта в Caddyfile трактуется по-своему."""
    tokens = [t for b in CATALOG for t in b.tokens]
    assert all(re.fullmatch(r"[a-z-]+", t) for t in tokens)
    return "(?i)(" + "|".join(tokens) + ")"


def classify(user_agent: str) -> Bot | None:
    ua = user_agent.lower()
    for bot in CATALOG:
        if any(t in ua for t in bot.tokens):
            return bot
    return None


# Заголовки посредника: адрес соединения тогда принадлежит посреднику (CDN клиента перед CNAME), а не роботу, и
# «подделка» была бы ложным обвинением. Такой запрос получает «не подтвержден».
# Тот же перечень добавляется полями px_* в ops/Caddyfile (log_append), тест сверяет.
PROXY_HEADERS = ("x-forwarded-for", "forwarded", "via", "cf-connecting-ip", "cf-ray", "true-client-ip", "x-real-ip",
                 "cdn-loop", "fastly-client-ip", "akamai-origin-hop")


def proxy_field(header: str) -> str:
    """Имя поля признака посредника в записи Caddy (log_append в ops/Caddyfile): px_x_forwarded_for и т. д."""
    return "px_" + header.replace("-", "_")


MAX_DATAGRAM = 64 * 1024
MAX_PATH = 300
_HOST = re.compile(r"^[a-z0-9]([a-z0-9-]*[a-z0-9])?(\.[a-z0-9]([a-z0-9-]*[a-z0-9])?){2,}$")
_CTRL = re.compile(r"[\x00-\x1f\x7f]")
_SLASHES = re.compile(r"/{2,}")


@dataclass(frozen=True)
class Visit:
    day: date
    host: str
    path: str
    ip: str
    bot: Bot
    proxied: bool


def normalize_path(uri: str) -> str:
    """Путь без строки запроса и фрагмента, с раскрытым %-кодированием (варианты одного адреса считаются вместе), без
    управляющих знаков (NUL роняет запись в PostgreSQL), не длиннее 300."""
    path = unquote(uri.split("?", 1)[0].split("#", 1)[0], errors="replace")
    path = _CTRL.sub("", path)
    path = "/" + _SLASHES.sub("/", path).lstrip("/")  # //index.html и /index.html один адрес
    return path[:MAX_PATH]


def normalize_host(host: str) -> str | None:
    h = host.strip().lower()
    if h.startswith("["):
        return None
    h = h.rsplit(":", 1)[0] if ":" in h else h
    h = h.rstrip(".")
    return h if len(h) <= 253 and _HOST.match(h) else None


def parse_entry(raw: bytes) -> Visit | None:
    """Одна запись журнала доступа Caddy (формат json, одна запись на датаграмму). Учитываются только GET и HEAD с
    ответом 200 или 304 (страница отдана) от известного робота; все прочее None. Ошибка разбора тоже None."""
    if len(raw) > MAX_DATAGRAM:
        return None
    try:
        e = json.loads(raw)
        if not isinstance(e, dict) or not str(e.get("logger", "")).startswith("http.log.access"):
            return None
        req = e["request"]
        status = int(e["status"])
        if status not in (200, 304) or req.get("method") not in ("GET", "HEAD"):
            return None
        # Боевой Caddyfile удаляет заголовки и добавляет строку агента (ua) и признаки посредника (px_*, «1» или пусто):
        # так запись всегда влезает в датаграмму. Заголовки в записи (другой формат журнала) тоже понимаются.
        headers = {str(k).lower(): v for k, v in (req.get("headers") or {}).items()}
        agents = headers.get("user-agent") or []
        ua = e["ua"] if isinstance(e.get("ua"), str) else (agents[0] if isinstance(agents, list) and agents else "")
        bot = classify(str(ua))
        if bot is None:
            return None
        host = normalize_host(str(req.get("host", "")))
        ip = str(ipaddress.ip_address(str(req.get("remote_ip", ""))))
        ts = datetime.fromtimestamp(float(e["ts"]), tz=timezone.utc)
    except (ValueError, KeyError, TypeError, AttributeError, OverflowError):
        return None
    if host is None:
        return None
    proxied = any(e.get(proxy_field(h)) for h in PROXY_HEADERS) or any(h in headers for h in PROXY_HEADERS)
    return Visit(ts.astimezone(MSK).date(), host, normalize_path(str(req.get("uri", "/"))), ip, bot, proxied)


def parse_ranges(raw: bytes) -> list:
    """Сети из файла издателя. Пустой или неразобранный список ValueError: такой источник не считается загруженным."""
    data = json.loads(raw)
    nets = []
    for p in data.get("prefixes", []) if isinstance(data, dict) else []:
        if not isinstance(p, dict):
            continue
        for key in ("ipv4Prefix", "ipv6Prefix"):
            if isinstance(p.get(key), str):
                try:
                    nets.append(ipaddress.ip_network(p[key], strict=False))
                except ValueError:
                    continue
    if not nets:
        raise ValueError("no prefixes")
    return nets


@dataclass
class Ranges:
    """Загруженные диапазоны: источник -> (сети, когда загружены). Старше MAX_AGE не используются."""
    nets: dict = field(default_factory=dict)
    loaded_at: dict = field(default_factory=dict)
    MAX_AGE = 7 * 86400

    def fresh(self, source: str, now: float) -> list | None:
        at = self.loaded_at.get(source)
        if at is None or now - at > self.MAX_AGE:
            return None
        return self.nets.get(source)


def verify(bot: Bot, ip: str, proxied: bool, ranges: Ranges, now: float, rdns_ok: bool | None = None) -> str:
    """Статус проверки адреса. rdns_ok: итог обратной записи DNS (None = не проверено или DNS не ответил)."""
    if bot.source is None and bot.rdns is None:
        return NO_RANGES
    if proxied:
        return UNCONFIRMED
    if bot.rdns is not None:
        if rdns_ok is None:
            return UNCONFIRMED
        return CONFIRMED if rdns_ok else FAKE
    nets = ranges.fresh(bot.source, now)
    if not nets:
        return UNCONFIRMED
    addr = ipaddress.ip_address(ip)
    same = [n for n in nets if n.version == addr.version]
    if any(addr in n for n in same):
        return CONFIRMED
    # у источника нет сетей этой версии адреса (у Anthropic только IPv4) или источник не подтвержден первично
    return FAKE if same and bot.source in STRICT_SOURCES else UNCONFIRMED


def rdns_matches(names: list[str], suffixes: tuple[str, ...]) -> bool:
    for n in names:
        n = n.lower().rstrip(".")
        if any(n == s or n.endswith("." + s) for s in suffixes):
            return True
    return False


OTHER_PATHS = "(другие адреса)"


class Pending:
    """Накопление в памяти до записи в базу. Ключ содержит адрес (нужен проверке при записи); после записи ключи
    сворачиваются в агрегаты без адреса и очищаются. Предел ключей защищает память от потока подделок."""

    MAX_KEYS = 50_000

    def __init__(self):
        self.counts: dict[tuple, int] = {}
        self.dropped = 0
        self.received = 0

    def add(self, v: Visit) -> None:
        self.received += 1
        key = (v.day, v.host, v.bot.family, v.path, v.ip, v.proxied)
        if key not in self.counts and len(self.counts) >= self.MAX_KEYS:
            self.dropped += 1
            return
        self.counts[key] = self.counts.get(key, 0) + 1

    def take(self) -> dict:
        out, self.counts = self.counts, {}
        return out

    def give_back(self, counts: dict) -> None:
        """Запись в базу не удалась: вернуть счета, не превышая предел."""
        for key, n in counts.items():
            if key in self.counts or len(self.counts) < self.MAX_KEYS:
                self.counts[key] = self.counts.get(key, 0) + n
            else:
                self.dropped += n


MAX_PATHS_PER_DAY = 2000


def roll_up(counts: dict, host_client: dict, status_of, known_paths: dict | None = None) -> tuple[dict, int]:
    """Сворачивает ключи с адресом в агрегаты (client_id, day, family, class, path, status) -> число.
    host_client: имя блога -> client_id; имя без клиента отбрасывается (второе значение: сколько визитов).
    status_of(bot, ip, proxied) -> статус. Путей на клиента и день не больше MAX_PATHS_PER_DAY с учетом уже записанных
    (known_paths: (client_id, day) -> множество путей в базе, дополняется), остальные в OTHER_PATHS."""
    out: dict[tuple, int] = {}
    paths: dict[tuple, set] = known_paths if known_paths is not None else {}
    unknown = 0
    for (day, host, family, path, ip, proxied), n in sorted(counts.items(), key=lambda kv: -kv[1]):
        cid = host_client.get(host)
        bot = FAMILIES.get(family)
        if cid is None or bot is None:
            unknown += n
            continue
        seen = paths.setdefault((cid, day), set())
        if path not in seen and len(seen) - (OTHER_PATHS in seen) >= MAX_PATHS_PER_DAY:
            path = OTHER_PATHS
        else:
            seen.add(path)
        key = (cid, day, family, bot.bot_class, path, status_of(bot, ip, proxied))
        out[key] = out.get(key, 0) + n
    return out, unknown
