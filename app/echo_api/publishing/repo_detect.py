"""Предложение формата статьи по репозиторию сайта клиента (канал «репозиторий сайта», этап 4а, Issue #754;
решение 131, docs/SITE-REPO.md, разделы 3 и 11).

Формат подтверждает админ Echo AI, но составить его без чтения репозитория клиента нельзя, а агенты репозиторий
клиента не читают (решение 83). Поэтому сервер читает его сам, ключом клиента и только чтением:
- генератор: `astro` в `package.json` (dependencies или devDependencies); иначе формата нет;
- каталог коллекции: дерево ветки по умолчанию, кандидаты `src/content/<имя>/` и каталоги `base` загрузчика `glob`
  из `src/content.config.*` или `src/content/config.*`; первым идет каталог с именем блога, затем самый большой;
- имя файла: большинство `{slug}.md` или `{slug}/index.md`; если `.mdx` больше, чем `.md`, формата нет (этап 4);
- поля: только имена ключей frontmatter до SAMPLES файлов коллекции и вид значения даты (текст статей не
  хранится и не возвращается); постоянные поля только из одинаковых во всех образцах true/false;
- адрес: `https://<хост сайта>/<последняя часть каталога>/{slug}/` (или без слеша), подтверждается живой проверкой
  одного существующего адреса (`live_page.check` без заголовка: 200 на тот же путь);
- код продукта рядом с сайтом (SITE-REPO-ISOLATION, раздел 5; часть 4а решения 895): признаки по путям дерева без
  чтения файлов и без каталогов содержимого (`product_signs`): Dockerfile и compose, код миграций, серверный код,
  файлы инфраструктуры; больше 3 работ CI это слабый признак. Сильный признак дает предупреждение `product_code`:
  приложение получит запись во весь репозиторий; варианты для клиента в SITE-REPO-ISOLATION, раздел 5;
- сборка сайта: работы `.github/workflows` с запуском по `push` (сайт пересобирается сам после слияния) и признак
  «запуск по push в любую ветку» (статья может выйти до слияния, SITE-REPO.md, раздел 2, риски).
Итог проходит `RepoFormat.parse`, те же правила, что ручной ввод. Предупреждения это коды, их текст в админке.
Ответы GitHub в итог не копируются: только пути и имена ключей из безопасного набора знаков и имя ветки (те же знаки,
иначе null).
"""
import base64
import json
import re
from collections import Counter
from collections.abc import Container
from dataclasses import dataclass, field, replace
from urllib.parse import quote, urlsplit

from . import live_page
from .github_repo import MOVED, GitHubClient, _Limited, _Transport
from .repo_format import DIR_PART, FORBIDDEN_DIRS, KEY_RE, MAX_DIR_PARTS, OFFER_FIELDS, FormatError, RepoFormat

SAMPLES = 3
MAX_WORKFLOWS = 10
MAX_TEXT = 256 * 1024  # больше: файл не читаем (package.json, конфиг коллекций, workflow, образец статьи)
MAX_TREE = 100_000
BLOG_NAMES = ("blog", "posts", "articles", "news", "stati", "statyi", "journal")
TITLE_KEYS = ("title",)
DESCRIPTION_KEYS = ("description", "excerpt", "summary")
DATE_KEYS = ("pubDate", "date", "publishDate", "published", "pubdate", "created")
UPDATED_KEYS = ("updatedDate", "updated", "lastmod", "modified", "updateDate")
SLUG_KEYS = ("slug",)
CONFIG_FILES = ("src/content.config.ts", "src/content.config.mjs", "src/content.config.js",
                "src/content/config.ts", "src/content/config.mjs", "src/content/config.js")
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
DATETIME_RE = re.compile(r"^\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}")
GLOB_BASE_RE = re.compile(r"""base\s*:\s*["'](?:\./)?([A-Za-z0-9_./-]{1,200})["']""")
FM_KEY_RE = re.compile(r"^([A-Za-z_][A-Za-z0-9_]{0,39})\s*:(.*)$")
DEPLOY_NAME = re.compile(r"deploy|build|pages|publish|release|ftp|beget|upload", re.I)
PROBE_SLUG = "echo-probe-slug"
CONTRACT = ".echo-ai.json"  # договор формата в корне ветки по умолчанию (решение 847, docs/CONNECT-HANDOFF.md)
MISSING_SLUG = "echo-missing-page-7f3a9c"  # заведомо несуществующий адрес для контроля мягкой 404
SAFE_NAME = re.compile(r"^[A-Za-z0-9._/-]{1,100}$")
SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,199}$")
ARTICLE_RE = re.compile(r"^(?P<dir>.+)/(?P<name>[^/]+)\.(?P<ext>md|mdx)$")
# признаки кода продукта по путям (product_signs): только имена, файлы не читаются. Правила узкие, чтобы обычный
# статический сайт (Jekyll с Gemfile, Hugo с go.mod, контейнер разработки, раздел статей «migrations») не получал
# «код продукта» (приемка PR 953, С1), а серверный JS и TS в server/ и backend/ был виден (С2). Скрытые каталоги
# (`.devcontainer/`, `.github/` и др.) тоже не смотрятся.
_CONTENT_DIRS = frozenset({"content", "docs", "doc", "_posts", "posts", "_drafts", "blog", "articles", "pages",
                           "node_modules", "vendor", "public", "static", "assets", "themes"})
_DOCKER = re.compile(r"^(dockerfile|containerfile)(\.[a-z0-9_-]+)?$|^[a-z0-9_.-]+\.dockerfile$"
                     r"|^(docker-)?compose(\.[a-z0-9_-]+)?\.ya?ml$")
_MIGRATION_DIRS = ("migrations/", "alembic/", "db/migrate/", "prisma/migrations/")
# миграции на JS и TS (knex, typeorm, sequelize: `migrations/`, typeorm еще `src/migration/`) и SQL drizzle-kit
# (`drizzle/*.sql`): в каталогах миграций JS и TS тоже код продукта (хвост приемки PR 953)
_JS_MIGRATION_DIRS = ("migrations/", "src/migration/")
_DRIZZLE = re.compile(r"(^|/)drizzle/[^/]+\.sql$")
_CODE_EXT = re.compile(r"\.(py|go|rb|java|kt|php|rs|cs|ex|exs|sql)$")
_JS_EXT = re.compile(r"\.(js|mjs|cjs|ts|mts|cts)$")
_SERVER_DIRS = frozenset({"server", "backend", "api", "services", "internal", "cmd", "app"})
_JS_SERVER_DIRS = frozenset({"server", "backend"})  # app/, api/ с JS и TS это обычно сам сайт (Next.js, Astro)
_APPS_SERVER = re.compile(r"(^|/)apps/(api|server|backend)/.+\.(js|mjs|cjs|ts|mts|cts|py|go|rb|java|kt|php|rs|cs)$")
# корневые файлы серверных программ: Django, Maven, Gradle, Elixir; Go (`main.go` без `cmd/`), Flask и WSGI/ASGI
# (`app.py`, `wsgi.py`, `asgi.py`); хвост приемки PR 953. Hugo с `go.mod` без `main.go` не признак
_SERVER_ROOT = frozenset({"manage.py", "pom.xml", "build.gradle", "build.gradle.kts", "mix.exs", "main.go", "app.py",
                          "wsgi.py", "asgi.py"})
_DOTNET = re.compile(r"\.(csproj|fsproj|vbproj)$")  # проект .NET на любой глубине вне каталогов содержимого
_INFRA = re.compile(r"(^|/)([^/]+\.tf|Chart\.yaml|k8s/[^/]+\.ya?ml|systemd/[^/]+\.service)$")
_INFRA_ROOT = frozenset({"Procfile", "fly.toml", "app.yaml"})
_WORKFLOW = re.compile(r"^\.github/workflows/[A-Za-z0-9._-]{1,100}\.ya?ml$")
STRONG_SIGNS = ("docker", "migrations", "server_code", "infra")


def _in_content(parts: list[str]) -> bool:
    return any(d in _CONTENT_DIRS or d.startswith(".") for d in parts)


def _server_file(path: str) -> bool:
    parts = path.split("/")
    dirs, name = parts[:-1], parts[-1]
    if _in_content(dirs):
        return False
    if _APPS_SERVER.search(path):
        return True
    if path in _SERVER_ROOT:
        return True
    if path == "src/main.rs" or _DOTNET.search(name):
        return True
    if any(d in _SERVER_DIRS for d in dirs) and _CODE_EXT.search(name) and not name.endswith(".sql"):
        return True
    return any(d in _JS_SERVER_DIRS for d in dirs) and bool(_JS_EXT.search(name))


def product_signs(paths: list[str]) -> list[str]:
    """Признаки кода программного продукта в репозитории сайта (по путям). Сильные: docker, migrations, server_code,
    infra; слабый: many_workflows (больше 3 работ CI), сам предупреждения не дает. Каталоги содержимого сайта
    (`content/`, `docs/`, `_posts/`, `.devcontainer/` и др.) не смотрятся. Пусто: похоже на репозиторий только сайта."""
    signs = []

    def outside(path: str) -> bool:
        return not _in_content(path.split("/")[:-1])

    if any(_DOCKER.match(p.rsplit("/", 1)[-1].lower()) and outside(p) for p in paths):
        signs.append("docker")
    def migration(p: str) -> bool:
        if _CODE_EXT.search(p) and any(("/" + p).find("/" + m) >= 0 for m in _MIGRATION_DIRS):
            return True
        if _JS_EXT.search(p) and any(("/" + p).find("/" + m) >= 0 for m in _JS_MIGRATION_DIRS):
            return True
        return bool(_DRIZZLE.search(p))

    if any(outside(p) and migration(p) for p in paths):
        signs.append("migrations")
    if any(_server_file(p) for p in paths):
        signs.append("server_code")
    if any((_INFRA.search(p) and outside(p)) or p in _INFRA_ROOT for p in paths):
        signs.append("infra")
    if sum(1 for p in paths if _WORKFLOW.match(p)) > 3:
        signs.append("many_workflows")
    return signs


class DetectError(Exception):
    """Доступ не годится или GitHub не ответил: code как у проверки доступа (token_invalid, repo_not_found, ...)."""

    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


@dataclass
class Suggestion:
    format: dict | None
    warnings: list[str] = field(default_factory=list)
    evidence: dict = field(default_factory=dict)

    def to_json(self) -> dict:
        return {"format": self.format, "warnings": self.warnings, "evidence": self.evidence}


def _get(client: GitHubClient, suffix: str, params=None):
    try:
        r = client.call("GET", client.repo_path(suffix), params=params)
    except _Limited:
        raise DetectError("github_rate_limited") from None  # предел GitHub, не наш предел обращений (429 rate_limited)
    except _Transport:
        raise DetectError("network") from None
    if r.status == 401:
        raise DetectError("token_invalid")
    if r.status in MOVED:
        raise DetectError("repo_moved")
    return r


def _text(client: GitHubClient, path: str, ref: str) -> str | None:
    """Текст файла ветки или None (нет файла, слишком большой, не UTF-8)."""
    r = _get(client, "/contents/" + quote(path), {"ref": ref})
    if r.status != 200 or not isinstance(r.data, dict) or r.data.get("type") != "file":
        return None
    if r.data.get("encoding") != "base64" or not isinstance(r.data.get("content"), str):
        return None
    try:
        raw = base64.b64decode(r.data["content"], validate=False)
    except ValueError:
        return None
    if len(raw) > MAX_TEXT:
        return None
    try:
        return raw.decode("utf-8").replace("\r\n", "\n").lstrip("\ufeff")
    except UnicodeDecodeError:
        return None


def _safe_dir(path: str) -> bool:
    parts = path.split("/")
    return 1 <= len(parts) <= MAX_DIR_PARTS and all(DIR_PART.match(p) and p not in ("..", ".") for p in parts) \
        and not any(p.lower() in FORBIDDEN_DIRS for p in parts)


def is_astro(package_json: str | None) -> bool:
    try:
        data = json.loads(package_json or "")
    except (ValueError, RecursionError):  # второе: вложенность в сотню тысяч скобок
        return False
    if not isinstance(data, dict):
        return False
    return any(isinstance(data.get(k), dict) and "astro" in data[k] for k in ("dependencies", "devDependencies"))


def articles_by_dir(paths: list[str]) -> dict[str, Counter]:
    """Каталог коллекции -> счетчик видов файла: md, index.md, mdx (включая index.mdx). Статья `<dir>/<slug>.md`
    или `<dir>/<slug>/index.md`; вложенные глубже не считаются."""
    out: dict[str, Counter] = {}
    for p in paths:
        m = ARTICLE_RE.match(p)
        if not m:
            continue
        d, name, ext = m.group("dir"), m.group("name"), m.group("ext")
        if name == "index":
            parent, _, _slug = d.rpartition("/")
            if not parent:
                continue
            kind = "index.md" if ext == "md" else "mdx"
            d = parent
        else:
            kind = "md" if ext == "md" else "mdx"
        out.setdefault(d, Counter())[kind] += 1
    return out


def no_articles(paths: list[str]) -> bool:
    """В репозитории нет ни одного файла, похожего на статью: любой Markdown в любом каталоге, кроме корня, служебных
    каталогов с точкой, README и подобных. Сомнение значит «статьи есть»: тогда разбирает команда."""
    for p in paths:
        *dirs, name = p.lower().split("/")
        if dirs and not any(d.startswith(".") for d in dirs) and name.endswith((".md", ".mdx", ".markdown")) \
                and name.rsplit(".", 1)[0] not in ("readme", "changelog", "contributing", "license"):
            return False
    return True


def candidate_dirs(paths: list[str], glob_bases: Container[str]) -> dict[str, Counter]:
    counts = articles_by_dir(paths)
    keep = {}
    for d, c in counts.items():
        inside_content = d.startswith("src/content/") and d.count("/") == 2
        if (inside_content or d in glob_bases) and _safe_dir(d):
            keep[d] = c
    return keep


def pick_dir(cands: dict[str, Counter]) -> str | None:
    if not cands:
        return None

    def rank(d):
        tail = d.rsplit("/", 1)[-1].lower()
        named = BLOG_NAMES.index(tail) if tail in BLOG_NAMES else len(BLOG_NAMES)
        return (named, -sum(cands[d].values()), d)

    return sorted(cands, key=rank)[0]


def glob_bases(config_text: str | None) -> dict[str, None]:
    out: dict[str, None] = {}
    for m in GLOB_BASE_RE.finditer(config_text or ""):
        d = m.group(1).strip("/")
        if d and _safe_dir(d):
            out[d] = None
    return out


def frontmatter(text: str | None) -> dict[str, str] | None:
    """Ключи верхнего уровня frontmatter и сырые значения (только первая строка). None: frontmatter нет."""
    if not text or not text.startswith("---\n"):
        return None
    end = text.find("\n---", 3)
    if end < 0:
        return None
    out = {}
    for line in text[4:end].split("\n"):
        m = FM_KEY_RE.match(line)
        if m and m.group(1) not in out:
            out[m.group(1)] = m.group(2).strip()
    return out


def _unquote(value: str) -> str:
    v = value.strip()
    if len(v) >= 2 and v[0] == v[-1] and v[0] in "\"'":
        v = v[1:-1]
    return v


def date_kind(value: str) -> str | None:
    v = _unquote(value)
    if DATETIME_RE.match(v):
        return "datetime"
    if DATE_RE.match(v):
        return "date"
    return None


def _first(keys, common) -> str | None:
    return next((k for k in keys if k in common), None)


def map_fields(samples: list[dict[str, str]]) -> tuple[dict, str, dict, list[str], list[str]]:
    """(fields, date_format, static, неучтенные ключи, предупреждения) по образцам frontmatter. Ключи со значением
    true во всех образцах в static не идут и попадают в неучтенные с предупреждением true_flags."""
    warnings: list[str] = []
    common = set(samples[0])
    for s in samples[1:]:
        common &= set(s)
    fields = {}
    title = _first(TITLE_KEYS, common)
    if title:
        fields["title"] = title
    else:
        warnings.append("no_title_key")
    desc = _first(DESCRIPTION_KEYS, common)
    if desc:
        fields["description"] = desc
    date_key = _first(DATE_KEYS, common)
    date_format = "date"
    if date_key:
        fields["date"] = date_key
        kinds = {date_kind(s[date_key]) for s in samples}
        if kinds == {"datetime"}:
            date_format = "datetime"
        elif kinds != {"date"}:
            warnings.append("date_format_unclear")
    else:
        warnings.append("no_date_key")
    updated = _first(UPDATED_KEYS, common)
    if updated:
        fields["updated"] = updated
    slug_key = _first(SLUG_KEYS, common)
    if slug_key:
        fields["slug"] = slug_key
    static, flags_true = {}, []
    used = set(fields.values())
    for k in sorted(common - used):
        values = {_unquote(s[k]).lower() for s in samples}
        if values == {"false"} and KEY_RE.match(k):
            static[k] = False  # draft: false и т.п.: безопасное постоянное значение
        elif values == {"true"} and KEY_RE.match(k):
            flags_true.append(k)  # draft: true или featured: true у каждой нашей статьи решает админ, не мы
    if flags_true:
        warnings.append("true_flags")
    seen = set().union(*samples)  # ключ хотя бы в одном образце: схема может требовать его у новой статьи
    unfilled = sorted(k for k in seen - used - set(static) if KEY_RE.match(k))  # true_flags тоже здесь
    if unfilled:
        warnings.append("unfilled_keys")
    return fields, date_format, static, unfilled, warnings


OUR_BRANCH = "echo/" + PROBE_SLUG  # ветка вида github_repo.branch_for: на нее пушит адаптер до слияния
FILTER_KEYS = ("branches", "branches-ignore", "tags", "tags-ignore", "paths", "paths-ignore")


PUSH_EVENT = re.compile(r"(?:^|[\s\[,{])[\"']?push[\"']?\s*(?::|,|\]|\}|$)")  # событие push, а не ветка push-fix


class FilterUnparsed(Exception):
    """Запуск работы по push не разобран (необычная запись или шаблон): решать по нему нельзя, админ смотрит сам."""


_ANY, _NOT_SLASH = re.compile("."), re.compile("[^/]")
FILTERS_MAX = 20_000  # знаков во всех фильтрах одного файла, больше: не разбираем, админ смотрит файл сам


def glob_tokens(pattern: str) -> list[tuple[str | re.Pattern, bool, bool, bool]]:
    """Фильтр GitHub Actions по знакам: (какой знак подходит, можно ли без него, можно ли повторять, можно ли пропустить
    вместе со следующим). `*` любые знаки без `/`, `**` любые, `?` ноль или один предыдущий, `+` повтор предыдущего,
    `[..]` набор. `**/` в начале и после `/` подходит и без папки: `docs/**/*.md` это и `docs/a.md`. Подряд идущие
    звездочки и `**/` это одна."""
    out: list[tuple[str | re.Pattern, bool, bool, bool]] = []
    i = 0
    while i < len(pattern):
        ch, size = pattern[i], 1
        if pattern.startswith("**/", i) and (not out or out[-1][:2] == ("/", False)):
            size = 3
            if not (len(out) > 1 and out[-2][3]):
                out += [(_ANY, True, True, True), ("/", False, False, False)]
        elif ch == "*":
            size = 2 if pattern.startswith("**", i) else 1
            one = _ANY if size == 2 else _NOT_SLASH
            if out and out[-1][0] in (_ANY, _NOT_SLASH):
                one = _ANY if _ANY in (one, out.pop()[0]) else _NOT_SLASH
            out.append((one, True, True, False))
        elif ch in "+?":
            if not out:
                raise FilterUnparsed  # повторять и пропускать нечего
            was = out[-1]
            out[-1] = (was[0], was[1] or ch == "?", was[2] or ch == "+", was[3])
        elif ch == "[" and (end := pattern.find("]", i)) >= 0:
            size = end + 1 - i
            out.append((re.compile("[" + re.escape(pattern[i + 1:end]).replace("\\-", "-") + "]"), False, False, False))
        else:
            out.append((ch, False, False, False))
        i += size
    return out


def glob_hit(pattern: str, value: str) -> bool:
    """Подходит ли значение под фильтр. Идем по значению один раз и помним все места фильтра, где можем быть (бит n:
    первые n знаков фильтра пройдены), поэтому время не зависит от числа звездочек."""
    tokens = glob_tokens(pattern)
    skips, loops, jumps = (sum(1 << n for n, t in enumerate(tokens) if t[k]) for k in (1, 2, 3))
    fits = {ch: sum(1 << n for n, t in enumerate(tokens) if (t[0] == ch if isinstance(t[0], str) else t[0].match(ch)))
            for ch in set(value)}

    runs = [skips]  # runs[k]: отсюда можно пропустить 2**k знаков подряд, так длинная цепочка `a?b?..` проходится за log шагов
    while runs[-1]:
        runs.append(runs[-1] & runs[-1] >> (1 << len(runs) - 1))

    def reach(places: int) -> int:
        """Куда еще можно попасть без знака: через `**/` целиком (перед ним всегда обязательный `/`) и через
        необязательные знаки."""
        places |= (places & jumps) << 2
        for k, run in enumerate(runs):
            places |= (places & run) << (1 << k)
        return places

    places = reach(1)
    for ch in value:
        here = places & fits[ch]
        stay = here & loops  # знак повторяется: `**/` отсюда уже не пропустить, его папка началась
        places = reach((here | stay & skips) << 1) | stay
    return bool(places >> len(tokens) & 1)


def _filter_hit(patterns: list[str], value: str) -> bool:
    """Список с отрицаниями `!`: решает последнее совпадение (как в GitHub)."""
    hit = False
    for p in patterns:
        neg = p.startswith("!")
        try:
            found = glob_hit(p[1:] if neg else p, value)
        except re.error:  # шаблон, который GitHub, может быть, понимает иначе ('+', '[]', '[z-a]'): не гадаем
            raise FilterUnparsed from None
        if found:
            hit = not neg
    return hit


_SIGN = re.compile(r"[\[\]'\"]")
_IN_DOUBLE = re.compile(r"\\.|\"")  # в двойных кавычках `\"` строку не закрывает


class _List:
    """Список `[...]` на нескольких строках: накопленный текст и глубина скобок. Каждая строка читается один раз, кавычка
    может закрыться на следующей. Скобки внутри кавычек (`'src/[a-z]*'`) список не закрывают и не открывают."""

    def __init__(self, target: str, text: str, at: int):
        self.target, self.at = target, at  # ключ или "on" и его отступ
        self.lines: list[str] = []
        self.depth, self.quote = 0, ""
        self.add(text)

    def add(self, text: str) -> None:
        self.lines.append(text)
        at = 0
        while m := (_IN_DOUBLE if self.quote == '"' else _SIGN).search(text, at):
            sign, at = m.group(), m.end()
            if self.quote:
                self.quote = "" if sign == self.quote else self.quote
            elif sign in "'\"":
                self.quote = sign
            else:
                self.depth += {"[": 1, "]": -1}.get(sign, 0)

    @property
    def open(self) -> bool:
        return self.depth > 0

    @property
    def text(self) -> str:
        return " ".join(self.lines)


def _flow_items(text: str) -> list[str]:
    """Значения списка `[a, 'b', "c"]` целиком. Вложенный список, словарь, лишняя кавычка: FilterUnparsed."""
    text = text.strip()
    if not (text.startswith("[") and text.endswith("]")):
        raise FilterUnparsed
    items, cur, quote_ch = [], "", None
    for ch in text[1:-1]:
        if quote_ch:
            cur += ch
            if ch == quote_ch:
                quote_ch = None
        elif ch in "'\"":
            cur, quote_ch = cur + ch, ch
        elif ch == ",":
            items.append(cur.strip())
            cur = ""
        else:
            cur += ch
    if quote_ch:
        raise FilterUnparsed
    items.append(cur.strip())
    if items and items[-1] == "":
        items.pop()  # запятая после последнего пункта допустима
    return [_scalar(x) for x in items]


def _scalar(value: str) -> str:
    """Один пункт фильтра. Пустой, вложенная структура, незакрытая кавычка: FilterUnparsed."""
    value = value.strip()
    if not value:
        raise FilterUnparsed
    if value[0] in "'\"":
        if len(value) < 2 or value[-1] != value[0]:
            raise FilterUnparsed
        return _unquote(value)
    if any(ch in value for ch in "[]{}'\"") or value.endswith(","):
        raise FilterUnparsed
    if value.startswith("&") or re.fullmatch(r"\*[A-Za-z0-9_-]+", value):
        raise FilterUnparsed  # якорь или ссылка YAML (`*br`): значение в другом месте файла, а не шаблон (#781)
    return value


def push_filters(text: str) -> dict[str, list[str]] | None:
    """Фильтры запуска по push одной работы: None, если по push она не запускается. Разбор по строкам, без YAML:
    `on: push`, `on: [push, ...]`, блок `on:` с `push:` или пунктом `- push` и ключами FILTER_KEYS (список в строке,
    список `[...]` на нескольких строках или на строке после ключа, пункты `- `). Скобки внутри кавычек (`'[a-z]*'`)
    список не закрывают. FilterUnparsed: запись не разобрана целиком (событие push в блоке `on:` не найдено разбором,
    `{push: ...}`, незакрытый список, ключ фильтра без значений, пункт со скобками без кавычек): не говорим ни
    «запустится», ни «не запустится»."""
    found, filters = False, {}
    in_on = in_push = False
    push_indent = key = event_indent = None
    key_indent = 0
    pending: _List | None = None  # незакрытый список `[...`
    push_seen = False  # событие push названо в блоке on: (проверка, что разбор ничего не пропустил)

    def begin(target: str, text: str, at: int) -> _List | None:
        started = _List(target, text, at)
        if started.open:
            return started
        close(started)
        return None

    def close(done: _List) -> None:
        nonlocal found
        items = _flow_items(done.text)
        if done.target == "on":
            found = found or "push" in items
        else:
            filters.setdefault(done.target, []).extend(items)

    for line in text.replace("\r", "").split("\n"):
        stripped = line.split(" #", 1)[0].rstrip() if not line.lstrip().startswith("#") else ""
        if not stripped:
            continue
        indent = len(stripped) - len(stripped.lstrip())
        s = stripped.strip()
        if pending is not None:
            if indent <= pending.at and not s.startswith("]"):
                raise FilterUnparsed  # список не закрыт, а началась следующая запись
            pending.add(s)
            if not pending.open:
                close(pending)
                pending = None
            continue
        if indent == 0:
            in_on, in_push, key, event_indent = False, False, None, None
            m = re.match(r"^[\"']?(on|true)[\"']?\s*:(.*)$", s)
            if m:
                in_on = True
                rest = m.group(2).strip()
                if PUSH_EVENT.search(rest):
                    push_seen = True
                if rest.startswith("["):
                    pending = begin("on", rest, 0)
                elif rest and not rest.startswith("{"):
                    found = found or _scalar(rest) == "push"
            continue
        if not in_on:
            continue
        if event_indent is None:
            event_indent = indent
        if indent <= event_indent:
            in_push, key = False, None
            if PUSH_EVENT.search(s):
                push_seen = True
            m = re.match(r"^[\"']?push[\"']?\s*:(.*)$", s)
            if m:
                found, in_push, push_indent = True, True, indent
                if m.group(1).strip() not in ("", "~", "null", "{}"):
                    raise FilterUnparsed  # `push: {branches: ...}`
            elif re.fullmatch(r"-\s+[\"']?push[\"']?", s):
                found = True  # on: со списком событий пунктами
            continue
        if not in_push or indent <= push_indent:
            continue
        m = re.match(r"^[\"']?([a-z-]+)[\"']?\s*:(.*)$", s)
        if m:
            key = m.group(1) if m.group(1) in FILTER_KEYS else None
            if key is None:
                continue
            key_indent = indent
            rest = m.group(2).strip()
            filters.setdefault(key, [])
            if rest.startswith("["):
                pending = begin(key, rest, key_indent)
            elif rest:
                filters[key].append(_scalar(rest))
        elif key and (indent > key_indent or (indent == key_indent and s.startswith("- "))):  # пункты и на отступе ключа (#781)
            if s.startswith("- "):
                filters[key].append(_scalar(s[2:]))
            elif s.startswith("["):  # список на строке после ключа
                pending = begin(key, s, key_indent)
            else:
                raise FilterUnparsed
    if pending is not None or (push_seen and not found) or any(not v for v in filters.values()):
        raise FilterUnparsed
    return filters if found else None


def runs_on(filters: dict[str, list[str]], branch: str, path: str | None) -> bool:
    """Запустится ли работа по push в ветку branch, меняющему файл path (None: пути не учитываются)."""
    if "branches" in filters:
        if not _filter_hit(filters["branches"], branch):
            return False
    elif "branches-ignore" in filters:
        if _filter_hit(filters["branches-ignore"], branch):
            return False
    elif "tags" in filters or "tags-ignore" in filters:
        return False  # только теги: push в ветку работу не запускает
    if path is not None:
        if "paths" in filters and not _filter_hit(filters["paths"], path):
            return False
        if "paths-ignore" in filters and _filter_hit(filters["paths-ignore"], path):
            return False
    return True


def push_workflows(texts: dict[str, str], default_branch: str, article_path: str | None = None,
                   unparsed: list[str] | None = None) -> tuple[list[str], list[str]]:
    """(работы, которые запустит слияние статьи в ветку по умолчанию; работы, которые запустит push нашей ветки
    echo/<slug> до слияния: статья может выйти раньше, чем владелец сайта ее примет). Работы с неразобранным
    запуском (FilterUnparsed) не попадают ни в один список, их имена дописываются в unparsed."""
    on_default, on_ours = [], []
    for name, text in sorted(texts.items()):
        try:
            filters = push_filters(text)
            if filters is None:
                continue
            if sum(len(p) for ps in filters.values() for p in ps) > FILTERS_MAX:
                raise FilterUnparsed
            default_hit = runs_on(filters, default_branch, article_path)
            ours_hit = runs_on(filters, OUR_BRANCH, article_path)
        except FilterUnparsed:
            if unparsed is not None:
                unparsed.append(name)
            continue
        if default_hit:
            on_default.append(name)
        if ours_hit:
            on_ours.append(name)
    return on_default, on_ours


def suggest(client: GitHubClient, site_url: str, *, live_check=live_page.check, github_done=lambda: None) \
        -> Suggestion:
    """Предложение формата. DetectError при отказе доступа или сети (ничего не предложено). github_done вызывается,
    когда чтения GitHub закончены и осталась только проверка адреса на живом сайте."""
    r = _get(client, "")
    if r.status in (403, 404):
        raise DetectError("repo_not_found")
    if r.status != 200 or not isinstance(r.data, dict) or not isinstance(r.data.get("default_branch"), str):
        raise DetectError("unexpected")
    if (r.data.get("full_name") or "").lower() != client.repo.lower():
        raise DetectError("repo_moved")
    branch = r.data["default_branch"]
    out = Suggestion(format=None, evidence={"branch": branch if SAFE_NAME.match(branch) else None,
                                            "url_confirmed": None})

    t = _get(client, "/git/trees/" + quote(branch, safe=""), {"recursive": "1"})
    if t.status != 200 or not isinstance(t.data, dict) or not isinstance(t.data.get("tree"), list):
        raise DetectError("contents_unreadable")
    if t.data.get("truncated"):
        out.warnings.append("tree_truncated")
    paths = [e["path"] for e in t.data["tree"][:MAX_TREE]
             if isinstance(e, dict) and e.get("type") == "blob" and isinstance(e.get("path"), str)]
    out.evidence["no_articles"] = len(t.data["tree"]) <= MAX_TREE and no_articles(paths)
    signs = product_signs(paths)
    out.evidence["product_signs"] = signs
    if any(s in STRONG_SIGNS for s in signs):
        out.warnings.append("product_code")

    if CONTRACT in paths:
        # (а) договор `.echo-ai.json` важнее распознавания (решение 895 (4), SITE-REPO-ISOLATION, раздел 6): владелец сайта
        # сам назвал каталог и поля. Испорченный договор формата не дает, распознавание не подставляется молча
        _contract(client, paths, branch, site_url, out, live_check, github_done)
        return out
    out.evidence["source"] = "detect"
    if not is_astro(_text(client, "package.json", branch) if "package.json" in paths else None):
        out.warnings.append("not_astro")
        out.evidence["generator"] = None
        _deploy(client, paths, branch, out)
        return out
    out.evidence["generator"] = "astro"

    config = next((c for c in CONFIG_FILES if c in paths), None)
    bases = glob_bases(_text(client, config, branch)) if config else []
    cands = candidate_dirs(paths, bases)
    out.evidence["dirs"] = [{"dir": d, "count": sum(c.values())} for d, c in sorted(cands.items())][:20]
    directory = pick_dir(cands)
    if directory is None:
        out.warnings.append("no_collection")
        _deploy(client, paths, branch, out)
        return out
    kinds = cands[directory]
    out.evidence["dir"] = directory
    out.evidence["files"] = dict(kinds)
    if kinds["mdx"] > kinds["md"] + kinds["index.md"]:
        out.warnings.append("mdx_majority")
        _deploy(client, paths, branch, out, "%s/%s.md" % (directory, PROBE_SLUG))
        return out
    if kinds["mdx"]:
        out.warnings.append("mdx_present")
    file = "{slug}/index.md" if kinds["index.md"] > kinds["md"] else "{slug}.md"
    article_path = "%s/%s" % (directory, file.replace("{slug}", PROBE_SLUG))  # путь нашей статьи для фильтров paths

    names = sorted(p for p in paths if (file == "{slug}.md" and re.fullmatch(re.escape(directory) + r"/[^/]+\.md", p))
                   or (file != "{slug}.md" and re.fullmatch(re.escape(directory) + r"/[^/]+/index\.md", p)))
    samples, sample_slugs = [], []
    for p in names[-SAMPLES:]:
        fm = frontmatter(_text(client, p, branch))
        if fm is None:
            continue
        samples.append(fm)
        stem = p[len(directory) + 1:]
        stem = stem[:-len("/index.md")] if stem.endswith("/index.md") else stem[:-len(".md")]
        own = _unquote(fm.get("slug", "")) if "slug" in fm else ""
        sample_slugs.append(own if SLUG_RE.match(own) else stem)
    if not samples:
        out.warnings.append("no_frontmatter")
        _deploy(client, paths, branch, out, article_path)
        return out
    fields, date_format, static, unfilled, warns = map_fields(samples)
    out.warnings.extend(warns)
    out.evidence["samples"] = len(samples)
    out.evidence["unfilled_keys"] = unfilled[:20]

    _deploy(client, paths, branch, out, article_path)
    github_done()  # дальше только живой сайт: слот обращений к GitHub больше не нужен (Н2 приемки PR 766)

    host = (urlsplit(site_url or "").hostname or "").lower()
    tail = directory.rsplit("/", 1)[-1]
    variants = ["https://%s/%s/{slug}/" % (host, tail), "https://%s/%s/{slug}" % (host, tail)]
    url = _confirm_url(variants, sample_slugs, host, live_check, out)
    if "title" not in fields:
        return out
    raw = {"generator": "astro", "dir": directory, "file": file, "url": url, "fields": fields,
           "date_format": date_format, "static": static, "body": "markdown"}  # html сайт мог бы показать тегами
    try:
        out.format = RepoFormat.parse(raw, site_url).to_json()
    except FormatError as e:
        out.warnings.append("format_" + e.code.removeprefix("format_"))
    return out


def _confirm_url(variants: list[str], sample_slugs: list[str], host: str, live_check, out: Suggestion) -> str:
    """Первый вариант адреса, на котором открылась существующая статья (и не открылся заведомо несуществующий адрес);
    иначе первый вариант с предупреждением url_unconfirmed."""
    url, confirmed = variants[0], False
    probe = next((s for s in reversed(sample_slugs) if SLUG_RE.match(s)), None)
    if host and probe:
        for v in variants:
            if live_check(v.replace("{slug}", probe)) == live_page.OK:
                # сайт, отвечающий 200 на любой путь, подтвердил бы любой шаблон: контроль по несуществующему адресу
                if live_check(v.replace("{slug}", MISSING_SLUG)) == live_page.NOT_FOUND:
                    url, confirmed = v, True
                    # пример для клиента: открытая страница существующей статьи на его сайте (адрес публичный)
                    out.evidence["sample_url"] = v.replace("{slug}", probe)
                else:
                    out.warnings.append("soft_404")
                break
    out.evidence["url_confirmed"] = confirmed
    if not confirmed:
        out.warnings.append("url_unconfirmed")
    return url


def _strict_json(text: str | None):
    """Объект JSON без повторов ключей (повтор: какой из двух имел в виду владелец, неизвестно) или None."""
    def pairs(items):
        keys = [k for k, _ in items]
        if len(keys) != len(set(keys)):
            raise ValueError("duplicate key")
        return dict(items)

    if text is None:
        return None
    try:
        raw = json.loads(text, object_pairs_hook=pairs)
    except (ValueError, RecursionError):
        return None
    return raw if isinstance(raw, dict) else None


def _contract(client: GitHubClient, paths: list[str], branch: str, site_url: str, out: Suggestion, live_check,
              github_done) -> None:
    """Формат по договору `.echo-ai.json`: тот же строгий разбор `RepoFormat.parse`, что у админа (каталог внутри
    репозитория и не в служебных каталогах, адрес только на хосте сайта клиента в кабинете). Дальше проверки по дереву:
    каталог есть, ключи шапки существующих статей совпадают с полями договора, адрес подтверждается живой страницей.
    Через договор нельзя расширить права или направить статьи на другой сайт: он только предлагает формат."""
    out.evidence["source"] = "contract"
    raw = _strict_json(_text(client, CONTRACT, branch))
    # две формы: обертка из задания агенту и ТЗ (`{"echo_ai": 1, "format": {...}}`, docs/CONNECT-HANDOFF.md, раздел 4)
    # и сам формат (echo-ai-blog); у обертки кроме них только `redirects` (файл переадресаций, его читает page_merge),
    # версия только 1 (целое: True и 1.0 не версия)
    if isinstance(raw, dict) and "format" in raw and set(raw) <= {"echo_ai", "format", "redirects"}:
        version = raw.get("echo_ai")
        raw = raw["format"] if type(version) is int and version == 1 and isinstance(raw.get("format"), dict) else None
    try:
        if raw is None:
            raise FormatError("format_json")
        fmt = RepoFormat.parse(raw, site_url)
    except FormatError as e:
        out.warnings.append("contract_invalid")
        out.evidence["contract_error"] = e.code if SAFE_NAME.match(e.code) else "format_keys"
        out.evidence["generator"] = None
        _deploy(client, paths, branch, out)
        return
    out.evidence["generator"] = fmt.generator
    out.evidence["dir"] = fmt.dir
    if fmt.body == "html" and is_astro(_text(client, "package.json", branch) if "package.json" in paths else None):
        # markdown понимает любой сборщик .md, а HTML сайт может показать текстом с тегами, и узнали бы мы это только по
        # первой статье (решение 2109)
        fmt = replace(fmt, body="markdown")
    elif fmt.body == "html":
        # тело html годится только сборщику Astro: Liquid, Hugo, Nunjucks обработают {{ }} и {% %} в тексте статьи, Hugo
        # выбросит сырой HTML. Для сайта не на Astro метка astro с html допустима только после проверки шаблонизатора
        # пробным файлом (решения 847 (2), 809 (5), docs/CONNECT-HANDOFF.md): решает команда (приемка «сломай» PR 1018, С1)
        out.warnings.append("contract_html_unverified")
    if not any(p.startswith(fmt.dir + "/") for p in paths):
        out.warnings.append("contract_dir_missing")  # каталога в ветке нет: первая статья его создаст, но проверить нечем
    one = r"/([^/]+)\.md" if fmt.file == "{slug}.md" else r"/([^/]+)/index\.md"
    names = sorted(p for p in paths if re.fullmatch(re.escape(fmt.dir) + one, p))
    out.evidence["files"] = {"md" if fmt.file == "{slug}.md" else "index.md": len(names)}
    samples, sample_slugs = [], []
    for p in names[-SAMPLES:]:
        fm = frontmatter(_text(client, p, branch))
        if fm is None:
            continue
        samples.append(fm)
        stem = re.fullmatch(re.escape(fmt.dir) + one, p).group(1)
        key = dict(fmt.fields).get("slug")
        own = _unquote(fm.get(key, "")) if key and key in fm else ""
        sample_slugs.append(own if SLUG_RE.match(own) else stem)
    out.evidence["samples"] = len(samples)
    if names and not samples:
        out.warnings.append("no_frontmatter")
    missing = sorted({k for ours, k in fmt.fields if ours not in OFFER_FIELDS and any(k not in fm for fm in samples)}
                     | {k for k, _ in fmt.static if any(k not in fm for fm in samples)})
    if missing:
        # статьи сайта пишут шапку иначе, чем сказано в договоре: сборщик может не увидеть наши поля
        out.warnings.append("contract_fields_mismatch")
        out.evidence["missing_keys"] = missing[:20]
    _deploy(client, paths, branch, out, fmt.path(PROBE_SLUG))
    github_done()
    host = (urlsplit(site_url or "").hostname or "").lower()
    _confirm_url([fmt.url], sample_slugs, host, live_check, out)
    out.format = fmt.to_json()


def _deploy(client: GitHubClient, paths: list[str], branch: str, out: Suggestion, article_path: str | None = None) -> None:
    files = sorted((p for p in paths if re.fullmatch(r"\.github/workflows/[A-Za-z0-9._-]{1,100}\.ya?ml", p)),
                   key=lambda p: (not DEPLOY_NAME.search(p.rsplit("/", 1)[-1]), p))  # сначала похожие на сборку
    texts = {}
    for p in files[:MAX_WORKFLOWS]:
        text = _text(client, p, branch)
        if text is not None:
            texts[p.rsplit("/", 1)[-1]] = text
    unparsed: list[str] = []
    on_default, on_ours = push_workflows(texts, branch, article_path, unparsed)
    out.evidence["deploy_workflows"] = on_default
    out.evidence["workflows_read"] = len(texts)  # меньше workflows_total: часть файлов не прочитана (предел, размер)
    out.evidence["workflows_total"] = len(files)
    if len(texts) < len(files):
        out.warnings.append("workflows_skipped")  # непрочитанная работа может и собирать сайт, и запускаться на echo/*
    if unparsed:
        # запуск не разобран: такая работа может и собирать сайт, и запускаться на echo/*, админ смотрит файл сам
        out.warnings.append("workflow_filter_unparsed")
        out.evidence["unparsed_workflows"] = unparsed
    if not on_default and not unparsed:
        out.warnings.append("no_deploy_workflow")
    if on_ours:
        out.warnings.append("deploy_on_any_branch")
        out.evidence["any_branch_workflows"] = on_ours
