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
from dataclasses import dataclass, field
from urllib.parse import quote, urlsplit

from . import live_page
from .github_repo import MOVED, GitHubClient, _Limited, _Transport
from .repo_format import DIR_PART, FORBIDDEN_DIRS, KEY_RE, MAX_DIR_PARTS, FormatError, RepoFormat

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
SAFE_NAME = re.compile(r"^[A-Za-z0-9._/-]{1,100}$")
SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,199}$")
ARTICLE_RE = re.compile(r"^(?P<dir>.+)/(?P<name>[^/]+)\.(?P<ext>md|mdx)$")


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
        return raw.decode("utf-8").replace("\r\n", "\n").lstrip("﻿")
    except UnicodeDecodeError:
        return None


def _safe_dir(path: str) -> bool:
    parts = path.split("/")
    return 1 <= len(parts) <= MAX_DIR_PARTS and all(DIR_PART.match(p) and p not in ("..", ".") for p in parts) \
        and not any(p.lower() in FORBIDDEN_DIRS for p in parts)


def is_astro(package_json: str | None) -> bool:
    try:
        data = json.loads(package_json or "")
    except ValueError:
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


def candidate_dirs(paths: list[str], glob_bases: list[str]) -> dict[str, Counter]:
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


def glob_bases(config_text: str | None) -> list[str]:
    out = []
    for m in GLOB_BASE_RE.finditer(config_text or ""):
        d = m.group(1).strip("/")
        if d and _safe_dir(d) and d not in out:
            out.append(d)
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
    """(fields, date_format, static, неучтенные общие ключи, предупреждения) по образцам frontmatter."""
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
    static = {}
    used = set(fields.values())
    for k in sorted(common - used):
        values = {_unquote(s[k]).lower() for s in samples}
        if values in ({"true"}, {"false"}) and KEY_RE.match(k):
            static[k] = values == {"true"}
    seen = set().union(*samples)  # ключ хотя бы в одном образце: схема может требовать его у новой статьи
    unfilled = sorted(k for k in seen - used - set(static) if KEY_RE.match(k))
    if unfilled:
        warnings.append("unfilled_keys")
    return fields, date_format, static, unfilled, warnings


def push_workflows(texts: dict[str, str], default_branch: str) -> tuple[list[str], list[str]]:
    """(работы с запуском по push в ветку по умолчанию, работы с запуском по push в любую ветку). Разбор по строкам,
    без YAML: достаточно для предупреждения, решение за админом."""
    on_default, on_any = [], []
    for name, text in sorted(texts.items()):
        lines = text.split("\n")
        push = False
        branches_block = []
        in_on = in_push = False
        push_indent = 0
        for line in lines:
            stripped = line.split("#", 1)[0].rstrip()
            if not stripped:
                continue
            indent = len(stripped) - len(stripped.lstrip())
            s = stripped.strip()
            if indent == 0:
                in_on = s.startswith(("on:", "\"on\":", "'on':", "true:"))
                in_push = False
                if in_on and re.search(r"\bpush\b", s):
                    push = True  # on: push или on: [push, ...]
                continue
            if in_on and re.match(r"^push\s*:?", s):
                push, in_push = True, True
                push_indent = indent
                continue
            if in_push:
                if indent <= push_indent:
                    in_push = False
                else:
                    branches_block.append(s)
        if not push:
            continue
        filt = " ".join(branches_block)
        named = re.search(r"(^|[\s\[,'\"-])%s($|[\s\],'\"])" % re.escape(default_branch), filt) is not None
        if "branches-ignore" in filt:
            if not named:
                on_any.append(name)
                on_default.append(name)
        elif "branches" not in filt and "tags" not in filt:
            on_any.append(name)
            on_default.append(name)
        elif named or "'**'" in filt or "\"**\"" in filt or "- '*'" in filt or "- \"*\"" in filt:
            on_default.append(name)
    return on_default, on_any


def suggest(client: GitHubClient, site_url: str, *, live_check=live_page.check) -> Suggestion:
    """Предложение формата. DetectError при отказе доступа или сети (ничего не предложено)."""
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
        _deploy(client, paths, branch, out)
        return out
    if kinds["mdx"]:
        out.warnings.append("mdx_present")
    file = "{slug}/index.md" if kinds["index.md"] > kinds["md"] else "{slug}.md"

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
        _deploy(client, paths, branch, out)
        return out
    fields, date_format, static, unfilled, warns = map_fields(samples)
    out.warnings.extend(warns)
    out.evidence["samples"] = len(samples)
    out.evidence["unfilled_keys"] = unfilled[:20]

    host = (urlsplit(site_url or "").hostname or "").lower()
    tail = directory.rsplit("/", 1)[-1]
    variants = ["https://%s/%s/{slug}/" % (host, tail), "https://%s/%s/{slug}" % (host, tail)]
    url = variants[0]
    confirmed = False
    probe = next((s for s in reversed(sample_slugs) if SLUG_RE.match(s)), None)
    if host and probe:
        for v in variants:
            if live_check(v.replace("{slug}", probe)) == live_page.OK:
                url, confirmed = v, True
                break
    out.evidence["url_confirmed"] = confirmed
    if not confirmed:
        out.warnings.append("url_unconfirmed")

    _deploy(client, paths, branch, out)
    if "title" not in fields:
        return out
    raw = {"generator": "astro", "dir": directory, "file": file, "url": url, "fields": fields,
           "date_format": date_format, "static": static, "body": "html"}
    try:
        out.format = RepoFormat.parse(raw, site_url).to_json()
    except FormatError as e:
        out.warnings.append("format_" + e.code.removeprefix("format_"))
    return out


def _deploy(client: GitHubClient, paths: list[str], branch: str, out: Suggestion) -> None:
    files = sorted((p for p in paths if re.fullmatch(r"\.github/workflows/[A-Za-z0-9._-]{1,100}\.ya?ml", p)),
                   key=lambda p: (not DEPLOY_NAME.search(p.rsplit("/", 1)[-1]), p))  # сначала похожие на сборку
    texts = {}
    for p in files[:MAX_WORKFLOWS]:
        text = _text(client, p, branch)
        if text is not None:
            texts[p.rsplit("/", 1)[-1]] = text
    on_default, on_any = push_workflows(texts, branch)
    out.evidence["deploy_workflows"] = on_default
    out.evidence["workflows_read"] = len(texts)  # меньше workflows_total: часть файлов не прочитана (предел, размер)
    out.evidence["workflows_total"] = len(files)
    if not on_default:
        out.warnings.append("no_deploy_workflow")
    if on_any:
        out.warnings.append("deploy_on_any_branch")
        out.evidence["any_branch_workflows"] = on_any
