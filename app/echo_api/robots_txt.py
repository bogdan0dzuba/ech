"""robots.txt по RFC 9309: группы роботов и решение «можно ли этому роботу этот адрес». Чистые функции, сети нет.

Один разбор на все проверки: обход страниц (audit_crawl.Rules), проба главной (site_probe.parse_robots)
и факты об ИИ-роботах.
Регулярных выражений по тексту сайта нет, время линейное: правила пишет владелец сайта, то есть любой посетитель аудита.
"""
import re
import urllib.parse

MAX_RULE = 600  # длина правила robots.txt и пути (вместе с запросом) при сопоставлении, знаков, после %-кодирования
MAX_PATH = 1024
MAX_LINES = 5000
MAX_RULES = 500  # правил robots.txt, дальше игнорируются
WHOLE_FILE = 300_000  # предел строк и правил, когда файл читается целиком: закрыт ли сайт, сверяется по трем адресам
PROBE_PATHS = ("/x", "/a/b", "/p/q/r.html")  # правило, под которое попадают все три, закрывает весь сайт
_TOKEN = re.compile(r"\*|[a-z_-]+")

# чьи группы читает робот, по порядку: первая найденная действует одна, нет ни одной: группа `*`. У Яндекса группа
# YandexBot отменяет группу Yandex, а та отменяет `*`
GROUPS_OF = {
    "echoai": (("echoai", "echoai-siteprobe"),),  # имя в User-Agent EchoAI-SiteProbe/1.0 (RFC 9309, 2.2.1)
    "yandexbot": (("yandexbot",), ("yandex",)),
    "yandexadditional": (("yandexadditional", "yandexadditionalbot"), ("yandex",)),
}
# Роботы, от которых зависят ответы нейросетей со ссылками на сайты: робот -> как нейросеть называет человек
ANSWER_BOTS = {"oai-searchbot": "ChatGPT", "yandexadditional": "Алиса", "google-extended": "Gemini",
               "perplexitybot": "Perplexity", "claude-searchbot": "Claude"}
# Сбор текстов для обучения моделей: на ответы со ссылкой на сайт закрытие не влияет. ChatGPT-User сюда не входит: он
# открывает страницу по просьбе человека, и по справке OpenAI правила robots.txt к нему могут не применяться
TRAINING_BOTS = {"gptbot": "GPTBot", "claudebot": "ClaudeBot", "ccbot": "CCBot"}


def canon(value):
    """Правило и путь к одному виду (RFC 9309, 2.2.2): знаки вне ASCII в %-кодировании UTF-8, шестнадцатеричные цифры
    заглавными. Иначе `Disallow: /каталог` не совпадет с адресом `/%D0%BA...`."""
    value = urllib.parse.quote(value, safe="/*$?=&%:@!,;~+-._()'[]")
    return re.sub(r"%[0-9a-fA-F]{2}", lambda m: m.group(0).upper(), value)


def match(pattern, path):
    """Правило robots.txt (`*` любые знаки, `$` конец адреса) без регулярных выражений: куски между звездочками ищутся
    слева направо через str.find. Время ограничено длиной правила и пути (MAX_RULE, MAX_PATH), перебора нет: правило
    сайта пишет его владелец, то есть любой посетитель бесплатного аудита."""
    pattern, path = pattern[:MAX_RULE], path[:MAX_PATH]
    anchored = pattern.endswith("$")
    if anchored:
        pattern = pattern[:-1]
    parts = pattern.split("*")
    if not path.startswith(parts[0]):
        return False
    if len(parts) == 1:
        return path == parts[0] if anchored else True
    pos = len(parts[0])
    for mid in parts[1:-1]:
        if mid:
            at = path.find(mid, pos)
            if at < 0:
                return False
            pos = at + len(mid)
    last = parts[-1]
    if anchored:
        return path.endswith(last) and len(path) - len(last) >= pos
    return not last or path.find(last, pos) >= 0


_FILE = re.compile(r"\.(?!html?\b)[a-z0-9]+[*$]*$", re.I)  # `Allow: /*.css$`, `/robots.txt`: открыт файл, а не раздел


def _agent(value):
    """Имя робота из строки User-agent: версия и хвост не учитываются (`Googlebot/2.1` это googlebot)."""
    value = value.lower()
    found = _TOKEN.match(value)
    return found.group(0) if found else value


class Rules:
    """Группы robots.txt. allowed(path, agent): своя группа робота, иначе `*`."""

    def __init__(self, text, max_lines=MAX_LINES, max_rules=MAX_RULES):
        self.groups = []  # [агенты, [(Allow/Disallow, шаблон)], crawl_delay]
        self.sitemaps = []
        current = None
        previous_agent = False
        rules = 0
        for raw in (text or "").lstrip("\ufeff").splitlines()[:max_lines]:
            line = raw.split("#", 1)[0].strip()
            if ":" not in line:
                continue
            key, value = (p.strip() for p in line.split(":", 1))
            key = key.lower()
            if key == "user-agent":
                if not previous_agent:
                    current = [[], [], None]
                    self.groups.append(current)
                current[0].append(_agent(value))
                previous_agent = True
                continue
            previous_agent = False
            if key == "sitemap" and value:
                self.sitemaps.append(value)
            if current is None:
                continue
            if key in ("allow", "disallow"):
                rules += 1
                if rules <= max_rules:
                    current[1].append((key, canon(value)[:MAX_RULE]))
            elif key == "crawl-delay":
                try:
                    delay = float(value)
                except ValueError:
                    continue
                current[2] = delay if 0 <= delay < 86400 else None  # nan, inf и отрицательные значения игнорируются

    def _group(self, agent):
        for names in GROUPS_OF.get(agent, ((agent,),)):
            own = [g for g in self.groups if any(a in names for a in g[0])]
            if own:
                return own
        return [g for g in self.groups if "*" in g[0]]

    def allowed(self, path, agent="echoai"):
        """Longest match как у Google: побеждает самое длинное правило, при равенстве Allow."""
        path = canon(path)
        best_len, verdict = -1, True
        for g in self._group(agent):
            for kind, pattern in g[1]:
                if not pattern:
                    continue  # пустой Disallow разрешает все
                if match(pattern, path) and (len(pattern) > best_len or (len(pattern) == best_len and kind == "allow")):
                    best_len, verdict = len(pattern), kind == "allow"
        return verdict

    def closed(self, agent):
        """Закрыт ли роботу сайт целиком. Проверяются адреса, а не вид строки: сайт, где закрыто все,
        кроме главной и названных разделов (`Disallow: /`, `Allow: /$`, `Allow: /catalog/`), закрытым не считается."""
        if any(self.allowed(path, agent) for path in PROBE_PATHS):
            return False
        allow = [pattern for group in self._group(agent) for kind, pattern in group[1] if kind == "allow"]
        opened = any(p not in ("", "/", "/*", "/$") and not _FILE.search(p) for p in allow)
        return not (opened and self.allowed("/", agent))

    def delay(self, agent="echoai"):
        delays = [g[2] for g in self._group(agent) if g[2] is not None]
        return max(delays) if delays else 0.0

    def ai_report(self):
        """Кому из ИИ-роботов закрыт весь сайт, по имени или общей группой `*`: {blocked: [роботы ответов], training:
        [роботы обучения]}. Намерений владельца не оцениваем."""
        return {"blocked": [bot for bot in ANSWER_BOTS if self.closed(bot)],
                "training": [bot for bot in TRAINING_BOTS if self.closed(bot)]}
