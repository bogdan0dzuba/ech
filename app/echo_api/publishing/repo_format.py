"""Формат файла статьи в репозитории сайта клиента (канал «репозиторий сайта», решение 131, docs/SITE-REPO.md, раздел 3).

Настройка хранится в `repo_access.format` (JSON) и проверяется строго: каталог только внутри репозитория и не в служебных
каталогах, имя файла из короткого списка, адрес статьи на том же хосте, что сайт клиента в кабинете, ключи frontmatter
из безопасного набора знаков. Файл собирается здесь целиком: frontmatter YAML, каждая строка в двойных кавычках с
экранированием (заголовок с двоеточием, кавычкой или переводом строки не ломает файл), затем тело.
Авторов, теги и картинки модуль не выдумывает: в файл идут только поля из таблицы и постоянные поля настройки.
"""
import html as html_lib
import re
from dataclasses import dataclass
from datetime import UTC, datetime
from urllib.parse import urlsplit

from markdown_it import MarkdownIt

from . import mdrender

FILES = ("{slug}.md", "{slug}/index.md")  # .mdx до этапа 4 запрещен: тело в MDX компилируется как JSX (Б1)
# соседние имена: Astro падает на повторе id коллекции, поэтому занят адрес, если есть любое из них
NEIGHBORS = ("{slug}.md", "{slug}.mdx", "{slug}/index.md", "{slug}/index.mdx")
# astro: Astro .md, где тело статьи не исполняется шаблонизатором (Б1). custom: свой сборщик из .md с шапкой YAML
# (echo-ai.tech site/build.mjs, Python-сборщик Лиды): первая часть формата решения 809 (5), записанного там как
# generator markdown; только тело markdown (сырой HTML такой сборщик может экранировать), без HTML и {{ {% {#.
GENERATORS = ("astro", "custom")
# segment: отрасль покупателя у страницы под отрасль, по ней сайт клиента собирает свой раздел «Отрасли»
OUR_FIELDS = ("title", "description", "date", "updated", "slug", "segment")
DATE_FORMATS = ("date", "datetime")
BODIES = ("html", "markdown")  # markdown: текст статьи как в файле контента (article.body_md), решение 895
PRE_RE = re.compile(r"(<pre\b.*?</pre>)", re.S | re.I)
DIR_PART = re.compile(r"^[A-Za-z0-9_-][A-Za-z0-9._-]{0,59}$")
FORBIDDEN_DIRS = frozenset({".github", ".git", "node_modules", ".gitlab", ".circleci"})
KEY_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,39}$")
MAX_DIR_PARTS = 6
MAX_STATIC = 10
MAX_STATIC_STR = 200
MAX_FILE_BYTES = 1024 * 1024  # больше: статья не уходит (Rejected), такой файл в блоге не нужен
# Пределы тела markdown (Issue 1706): разбор коротких ссылок и скобок в 0,9 МБ шел 6-35 с и занимал публикатор. Все,
# кроме раскрытия ссылок по определениям, считается по знакам до разбора. В переборе тяжелых тел у самих пределов разбор
# занимал до 2,5 с (замер 29.12); запас к обычной
# статье (до 20 КБ, 150 строк, 600 знаков разметки, 20 заголовков) не меньше семикратного.
MAX_MD_BYTES = 128 * 1024  # он же предел суммы адресов и подписей всех ссылок: `[a]: ...` раскрывается в каждое `[a]`
MAX_MD_LINES = 3000
MAX_MD_MARKS = 5000  # все знаки, на которых разборщик markdown останавливается (и таблицы)
MD_MARKS = "[]<>*_`~!|&#{}$%+-:=@\\^"
MAX_MD_HEADINGS = 500  # id одинаковых заголовков растут квадратично
MAX_MD_DOTS = 3000  # «слово.слово»: каждое может оказаться адресом, поиск таких ссылок растет квадратично
MAX_MD_SCHEMES = 500  # «://»: на каждом разборщик заново смотрит остаток абзаца
# Поиск голых адресов (linkify) квадратичен и в слитной строке без пробелов со знаками [$+<=>^`|]: 10 КБ вида `|www.a`
# шли секунды, 123 КБ 72 с. Считается сумма по таким отрезкам «число этих знаков на длину отрезка»; у обычной ссылки с
# параметрами это тысячи, предел в сотни раз выше.
MAX_MD_GLUED = 1_500_000
_GLUE_MARK = re.compile("[$+<=>^`|\uff5c]")
# Цитаты: строки после `>` разборщик просматривает заново от каждого такого знака; 400 знаков на 2400 строк шли 12 с
MAX_MD_QUOTES = 50
_QUOTE_PREFIX = re.compile(r"^[ \t>*+\-\d.)]*>", re.M)  # начало строки до последнего `>`, в том числе в пункте списка
_HEADING_MARK = re.compile(r"#(?=[ \t]|$)", re.M)
_DOT_JOIN = re.compile(r"\w\.(?=\w)")
SLUG_PROBE = "echo-probe-slug"


class FormatError(ValueError):
    """Настройка формата не годится; code для кабинета и админки."""

    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


def _host(url: str) -> str:
    parts = urlsplit(url or "")
    return (parts.hostname or "").lower() if parts.scheme == "https" else ""


@dataclass(frozen=True)
class RepoFormat:
    dir: str
    file: str
    url: str
    fields: tuple[tuple[str, str], ...]
    generator: str = "astro"
    date_format: str = "date"
    static: tuple[tuple[str, object], ...] = ()
    body: str = "html"

    # ---------- разбор и проверка ----------
    @classmethod
    def parse(cls, raw, site_url: str) -> "RepoFormat":
        """raw: dict из базы или запроса админа. site_url: адрес сайта клиента в кабинете (https://хост)."""
        if not isinstance(raw, dict) or set(raw) - {"generator", "dir", "file", "url", "fields", "date_format", "static", "body"}:
            raise FormatError("format_keys")
        generator = raw.get("generator")
        if generator not in GENERATORS:
            raise FormatError("format_generator")
        d = raw.get("dir")
        if not isinstance(d, str):
            raise FormatError("format_dir")
        parts = d.strip("/").split("/") if d.strip("/") else []
        if not 1 <= len(parts) <= MAX_DIR_PARTS or any(not DIR_PART.match(p) or p in ("..", ".") for p in parts) \
                or any(p.lower() in FORBIDDEN_DIRS for p in parts):
            raise FormatError("format_dir")
        file = raw.get("file")
        if file not in FILES:
            raise FormatError("format_file")
        body = raw.get("body", "html")
        if body not in BODIES or (generator == "custom" and body != "markdown"):
            raise FormatError("format_body")
        date_format = raw.get("date_format", "date")
        if date_format not in DATE_FORMATS:
            raise FormatError("format_date")
        url = raw.get("url")
        site_host = _host(site_url)
        if not isinstance(url, str) or not site_host or url.count("{slug}") != 1 or len(url) > 300:
            raise FormatError("format_url")
        probe = urlsplit(url.replace("{slug}", SLUG_PROBE))
        segments = probe.path.split("/")
        if probe.scheme != "https" or (probe.hostname or "").lower() != site_host or probe.port is not None \
                or probe.query or probe.fragment or probe.username or SLUG_PROBE not in segments \
                or "{slug}" in urlsplit(url).netloc or "//" in probe.path:
            raise FormatError("format_url")
        fields = raw.get("fields")
        if not isinstance(fields, dict) or "title" not in fields or set(fields) - set(OUR_FIELDS):
            raise FormatError("format_fields")
        keys = list(fields.values())
        if any(not isinstance(k, str) or not KEY_RE.match(k) for k in keys) or len(set(keys)) != len(keys):
            raise FormatError("format_fields")
        static = raw.get("static", {}) or {}
        if not isinstance(static, dict) or len(static) > MAX_STATIC:
            raise FormatError("format_static")
        for k, v in static.items():
            if not isinstance(k, str) or not KEY_RE.match(k) or k in keys:
                raise FormatError("format_static")
            if isinstance(v, bool) or (isinstance(v, int) and abs(v) < 10 ** 12):
                continue
            if not isinstance(v, str) or len(v) > MAX_STATIC_STR or _bad_chars(v):
                raise FormatError("format_static")
        return cls(dir="/".join(parts), file=file, url=url, fields=tuple((k, fields[k]) for k in OUR_FIELDS if k in fields), generator=generator,
                   date_format=date_format, static=tuple(sorted(static.items())), body=body)

    def to_json(self) -> dict:
        return {"generator": self.generator, "dir": self.dir, "file": self.file, "url": self.url, "fields": dict(self.fields),
                "date_format": self.date_format, "static": dict(self.static), "body": self.body}

    # ---------- адреса ----------
    def path(self, slug: str) -> str:
        return "%s/%s" % (self.dir, self.file.replace("{slug}", slug))

    def neighbors(self, slug: str) -> tuple[str, ...]:
        """Путь статьи первым, затем соседние имена того же id коллекции."""
        own = self.path(slug)
        rest = ["%s/%s" % (self.dir, n.replace("{slug}", slug)) for n in NEIGHBORS]
        return (own,) + tuple(p for p in rest if p != own)

    def page_url(self, slug: str) -> str:
        return self.url.replace("{slug}", slug)

    # ---------- файл ----------
    def render(self, *, slug: str, title: str, description: str, when: datetime, html: str, markdown: str = "",
               segment: str = "") -> bytes:
        """Файл статьи. Ошибка (FormatError) до любого запроса к репозиторию, если файл получился бы испорченным."""
        if any(_bad_chars(x) for x in (title, description, segment)):
            raise FormatError("bad_text")
        if self.body == "markdown" and any(_template_syntax(x) for x in (title, description, segment)):
            raise FormatError("template_syntax")
        moment = when.astimezone(UTC)
        stamp = moment.date().isoformat() if self.date_format == "date" else moment.strftime("%Y-%m-%dT%H:%M:%SZ")
        values = {"title": title.strip(), "description": description.strip(), "date": stamp, "updated": stamp,
                  "slug": slug, "segment": segment.strip()}
        lines = ["---"]
        for ours, key in self.fields:
            if ours in ("description", "segment") and not values[ours]:
                continue  # пустое не пишем: «нет данных», а не пустая строка в разметке сайта
            lines.append("%s: %s" % (key, _yaml_str(values[ours])))
        for key, value in self.static:
            lines.append("%s: %s" % (key, _yaml_scalar(value)))
        lines.append("---")
        body = _normalized(markdown) if self.body == "markdown" else inert_body(html)
        data = ("\n".join(lines) + "\n\n" + body + "\n").encode("utf-8")
        if len(data) > MAX_FILE_BYTES:
            raise FormatError("too_big")
        if self.body == "markdown":
            _validate_markdown(body)
        return data

    def body_html(self, body: str) -> str:
        """Тело из файла как HTML для сверки первого абзаца на живой странице. Markdown переводится тем же
        разборщиком, что статьи; не разобралось: пусто (проверка идет по адресу и заголовку)."""
        if self.body != "markdown":
            return body
        if too_heavy(body):
            return ""
        try:
            return mdrender.render_markdown(body)
        except Exception:  # noqa: BLE001 - файл мог поправить владелец сайта, разбор не должен ронять слежение
            return ""

    def read_back(self, data: bytes) -> tuple[str, str]:
        """Заголовок и тело из файла статьи, как он слит в ветку сайта (владелец мог поправить их в PR). Разбор только
        того, что пишет render, и простых правок: строка `ключ: значение` в двойных или одинарных кавычках или без них.
        Не разобралось: пустые строки (живая проверка идет по адресу и тому, что удалось прочитать)."""
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError:
            return "", ""
        text = text.replace("\r\n", "\n").lstrip("\ufeff")
        if not text.startswith("---\n"):
            return "", text
        end = text.find("\n---", 3)
        if end < 0:
            return "", ""
        head, body = text[4:end], text[end + 4:]
        body = body.split("\n", 1)[1] if "\n" in body else ""
        key = dict(self.fields).get("title", "title")
        title = ""
        for line in head.split("\n"):
            name, sep, value = line.partition(":")
            if sep and name.strip() == key:
                title = _yaml_read(value.strip())
                break
        return title, body


def _yaml_read(value: str) -> str:
    """Обратное к _yaml_str для простых случаев. Непонятное (многострочное, ссылки YAML): пусто."""
    if len(value) >= 2 and value[0] == value[-1] == '"':
        out, i, inner = [], 0, value[1:-1]
        escapes = {"\\": "\\", '"': '"', "n": "\n", "t": "\t", "/": "/"}
        while i < len(inner):
            ch = inner[i]
            if ch == "\\":
                if i + 1 >= len(inner) or inner[i + 1] not in escapes:
                    return ""
                out.append(escapes[inner[i + 1]])
                i += 2
                continue
            out.append(ch)
            i += 1
        return "".join(out)
    if len(value) >= 2 and value[0] == value[-1] == "'":
        return value[1:-1].replace("''", "'")
    if not value or value[0] in "|>&*!{[#":
        return ""
    return value.split(" #", 1)[0].strip()


_RAW_HTML_MD = MarkdownIt("commonmark", {"html": True})
_LINKS_MD = MarkdownIt("commonmark", {"html": False}).enable(["table", "strikethrough"])
_LINKS_MD.validateLink = lambda url: True  # видеть все адреса, как их увидит сборщик клиента


def markdown_body(markdown: str) -> str:
    """Тело markdown как в файле контента: переводы строк к LF, без пустых строк по краям. Пустое тело и управляющие
    знаки (кроме перевода строки и табуляции) отклоняются до любого запроса к репозиторию. Сырой HTML тоже: mdrender и
    site/lib/blog.mjs его экранируют, а сборщик клиента (Astro и другие) пропустил бы как есть, и на сайте вышел бы
    другой текст, чем согласован (правило «один текст для людей и роботов»). И литералы шаблонизатора `{{`, `{%`, `{#`
    (решение 809 (5)), вставки кода `<%`, `${` и списки атрибутов `{...}` где угодно (Issue 925). Текст не чистится: правка
    изменила бы согласованную статью."""
    text = _normalized(markdown)
    _validate_markdown(text)
    return text


def _normalized(markdown: str) -> str:
    return (markdown or "").replace("\r\n", "\n").replace("\r", "\n").strip("\n")


def too_heavy(text: str) -> bool:
    """Тело, разбор которого надолго занял бы публикатор. Сначала только счет знаков; разбор (один, без HTML) нужен лишь
    телу с определениями ссылок: сколько раз они раскроются, по знакам не видно."""
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    if (len(text.encode("utf-8", "replace")) > MAX_MD_BYTES or text.count("\n") >= MAX_MD_LINES
            or sum(text.count(mark) for mark in MD_MARKS) > MAX_MD_MARKS
            or len(_HEADING_MARK.findall(text)) > MAX_MD_HEADINGS or len(_DOT_JOIN.findall(text)) > MAX_MD_DOTS
            or text.count("://") > MAX_MD_SCHEMES
            or _glued(text) > MAX_MD_GLUED
            or sum(prefix.count(">") for prefix in _QUOTE_PREFIX.findall(text)) > MAX_MD_QUOTES):
        return True
    return "]:" in text and _links_size(_LINKS_MD.parse(text)) > MAX_MD_BYTES


def _glued(text: str) -> int:
    return sum(len(_GLUE_MARK.findall(run)) * len(run) for run in text.split())


def _links_size(tokens) -> int:
    total = 0
    for t in tokens or ():
        if t.type in ("link_open", "image"):
            total += sum(len(t.attrGet(name) or "") for name in ("href", "src", "title"))
        total += _links_size(t.children)
    return total


def _validate_markdown(text: str) -> None:
    if not text.strip():
        raise FormatError("no_markdown")
    if too_heavy(text):
        raise FormatError("too_big")
    if _bad_chars(text):
        raise FormatError("bad_text")
    if _has_raw_html(text):
        raise FormatError("raw_html")
    if _template_syntax(text, markdown=True):
        raise FormatError("template_syntax")
    if _attr_list(text):
        raise FormatError("attr_list")
    if _unsafe_link(text):
        raise FormatError("unsafe_link")


def _unsafe_link(text: str) -> bool:
    """Ссылка или картинка (обычная, ссылочная, автоссылка `<...>`) с адресом, который mdrender превращает в текст
    (не http(s), не от корня, не якорь, не mailto/tel): сборщик клиента сделал бы из нее живую ссылку (Astro делает
    и `javascript:`), и сверка markdown с согласованным HTML (публикатор) не заметила бы разницы (приемка 919, С3)."""
    def bad(tokens) -> bool:
        for t in tokens or ():
            if t.type == "link_open" and not mdrender.safe_url(t.attrGet("href") or ""):
                return True
            if t.type == "image" and not mdrender.safe_url(t.attrGet("src") or ""):
                return True
            if bad(t.children):
                return True
        return False
    return bad(_LINKS_MD.parse(text))


# {{ {% {#: Liquid, Jinja, Nunjucks, Hugo, Vue; <%: EJS, ERB; ${: шаблонные строки JS (Issue 925, приемка «сломай» PR 924)
_TEMPLATE_TAGS = ("{{", "{%", "{#", "<%", "${")
# Список атрибутов: Python-Markdown (attr_list, в том числе из extra) и kramdown `{: onclick="..." }`, pandoc `{.c key=v}`.
# В конце заголовка, сразу после элемента, строкой после абзаца или в строке сведений ограждения он становится атрибутом,
# а mdrender показывает его текстом. Ищется везде, включая код, как `{{ {% {#` (решение 809 (5)): правила ограждений и
# отступов у сборщиков разные (приемки «сломай» PR 933: код у markdown-it бывал абзацем у Python-Markdown и kramdown),
# поэтому проверка не опирается на разбор. Любая непустая группа `{` ... `}` по всему тексту, через переводы строк и
# вложенные скобки; пустые `{}`, `{:}` допускаются. Цена: статья с JSON или словарем в коде отклоняется (у клиентов редко).
# притяжательные *+: без отката по полосе пробелов (иначе 160 тысяч пробелов после { шли 48 с, приемка 933)
_EMPTY_GROUP = re.compile(r"\s*+:?\s*+\}")


def _attr_list(text: str) -> bool:
    """Группа `{...}` где угодно в теле markdown (Issue 925): в исходнике и в исходнике со снятыми сущностями HTML
    (`&#123;` дает `{` у сборщика). Линейный проход, а не регулярное выражение с поиском до конца текста от каждой `{`
    (на теле в сотни килобайт без `}` оно шло минутами, приемка «сломай» PR 933, Б4): группа есть, если после
    какой-то `{` дальше в тексте есть `}`, а сама `{` не открывает пустую группу `{}`, `{:}`."""
    for form in (text, html_lib.unescape(text)):
        last = form.rfind("}")
        i = form.find("{")
        while 0 <= i < last:
            if not _EMPTY_GROUP.match(form, i + 1):
                return True
            i = form.find("{", i + 1)
    return False


def _template_syntax(text: str, *, markdown: bool = False) -> bool:
    """Литералы шаблонизаторов (Liquid, Jinja, Nunjucks, Hugo, Vue) и вставки кода (EJS, ERB, шаблонные строки JS)
    где угодно, включая блоки кода: сборщик клиента может прогонять шаблоном исходный текст до разбора markdown или готовый HTML после (решение 809 (5),
    docs/PUBLISHING.md раздел 4). Проверяются исходник, исходник со снятыми сущностями HTML, и для markdown еще HTML
    после разбора (`\\{\\{` и `{&#123;` дают `{{` только там) и он же со снятыми сущностями."""
    forms = [text, html_lib.unescape(text)]
    if markdown:
        try:
            out = mdrender.render_markdown(text)
        except Exception:  # noqa: BLE001 - не разобралось: не пропускаем
            return True
        forms += [out, html_lib.unescape(out)]
    return any(tag in form for form in forms for tag in _TEMPLATE_TAGS)


def _has_raw_html(text: str) -> bool:
    for tok in _RAW_HTML_MD.parse(text):
        if tok.type == "html_block" or any(ch.type == "html_inline" for ch in tok.children or ()):
            return True
    return False


def inert_body(html: str) -> str:
    """HTML тела без пустых строк: в CommonMark HTML-блок кончается на пустой строке, и дальше текст снова разбирался бы
    как markdown. Пустая строка внутри <pre> становится сущностью перевода строки (текст кода не меняется)."""
    text = html.replace("\r\n", "\n").replace("\r", "\n")
    out = []
    for i, part in enumerate(PRE_RE.split(text)):
        if i % 2:  # содержимое <pre>
            out.append(re.sub(r"\n(?=[ \t]*\n)", "&#10;", part))
        else:
            out.append(re.sub(r"\n[ \t]*(?=\n)", "", part))
    return "".join(out).strip("\n")


def _bad_chars(value: str) -> bool:
    """Управляющие знаки, кроме перевода строки и табуляции (их экранирует _yaml_str), в заголовке не нужны."""
    return any((ord(ch) < 32 and ch not in "\n\t") or 0x7F <= ord(ch) < 0xA0 or ch in "\u2028\u2029\ufeff"
               for ch in value)  # 0x85 (NEL) входит в 0x7F-0x9F: YAML считает его переводом строки


def _yaml_str(value: str) -> str:
    """Строка YAML в двойных кавычках: обратная косая, кавычка, перевод строки и табуляция экранируются."""
    out = value.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n").replace("\t", "\\t")
    return '"%s"' % out


def _yaml_scalar(value) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int):
        return str(value)
    return _yaml_str(str(value))
