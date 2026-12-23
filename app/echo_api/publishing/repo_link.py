"""Связь репозитория с сайтом клиента: называет ли сам репозиторий адрес этого сайта (шаг GitHub на странице клиента
по ссылке, Issue #1469, docs/GITHUB-APP.md, раздел 3а).

По ссылке репозиторий подключает человек без входа в Echo AI. Запись в репозиторий он уже доказал входом в GitHub, но
это не говорит, что репозиторий от этого сайта: можно ошибиться в списке или выбрать другой свой проект. Поэтому до
сохранения читаем (ключом установки, только чтение) места, где сайт на GitHub называет свой адрес: поле Website
страницы репозитория, `CNAME`, договор `.echo-ai.json`, настройку сборщика, `homepage` в package.json, карту сайта,
robots.txt и канонический адрес главной. Имя хоста сравнивается целиком, `www.` не различаем. Адрес API, картинок,
автора темы, адрес в комментарии и похожее имя репозитория связью не считаются.

Место ближе к корню важнее вложенного: если корень или Website называют другой сайт, копия нашего сайта в глубине (папка
работ разработчика) ничего не доказывает. На одном уровне рядом могут лежать только сайты одного домена (acme.ru и
docs.acme.ru в общем репозитории). Исключение: Website и файлы в корне говорят за весь репозиторий, и хватает одного из
них с нашим адресом, даже если другой называет чужой. Технические адреса хостинга (`HOSTING`) сайтом не считаются.

Содержимое файлов не хранится и не возвращается: итог только да или нет.
"""
import json
import re
from collections.abc import Sequence
from itertools import groupby
from urllib.parse import quote, urlsplit

from echo_api.domain_names import ascii_domain

from .github_repo import GitHubClient
from .repo_detect import CONTRACT, MAX_TREE, _get, _text

MAX_FILES = 14  # файлов на одну проверку: больше не читаем, адрес сайта обычно в первых
MAX_DEPTH = 3  # каталогов над файлом: apps/web/astro.config.mjs в общем репозитории
SKIP_DIRS = frozenset({"node_modules", "vendor", "dist", "build", "out", ".git", ".github", "test", "tests", "example",
                       "examples", "themes", "fixtures", "__tests__"})
# адрес страницы кода, адреса, которые хостинг выдает сам, и заготовка из шаблона: они бывают и у настоящего сайта
HOSTING = ("github.com", "gitlab.com", "bitbucket.org", "github.io", "gitlab.io", "vercel.app", "netlify.app", "pages.dev",
           "workers.dev", "web.app", "firebaseapp.com", "surge.sh", "onrender.com", "example.com", "example.org", "example.net")
_JS = r"\.(?:js|mjs|cjs|ts|mts|cts)$"
# порядок это и очередь чтения: сначала то, что пишут только ради адреса сайта
_KINDS = (
    ("cname", re.compile(r"^cname$", re.I)),
    ("contract", re.compile("^" + re.escape(CONTRACT) + "$")),
    ("config", re.compile(r"^(?:astro|next|nuxt|gatsby|docusaurus|next-sitemap|eleventy|svelte|site)[.-]config" + _JS)),
    ("config", re.compile(r"^(?:hugo|config|_config)\.(?:toml|ya?ml)$|^(?:hugo|site)\.json$|^site\.(?:ya?ml|toml)$")),
    ("package", re.compile(r"^package\.json$")),
    ("robots", re.compile(r"^robots\.txt$")),
    ("sitemap", re.compile(r"^sitemap(?:[-_](?:index|0|1))?\.xml$")),
    ("page", re.compile(r"^index\.html$|^layout\.(?:jsx|tsx)$|^base(?:layout|head)?\.astro$", re.I)),
)
MAX_READ = 65_536  # знаков файла: адрес сайта стоит в начале
# Файлы пишет чужой человек, а разбор держит весь процесс: в выражениях ниже нет повторов без предела, которые могут
# захватить одно и то же место дважды (тест test_hostile_files_are_read_fast).
_VALUE = r"""[^"'`\n,;]{0,60}["'`]?(https?://[^\s"'`<>)/,;]{1,253})/?(?=["'`\s,;)#]|$)"""
# ключ настройки, где сборщик хранит адрес сайта, и адрес рядом с ним; путь после хоста значит другое (адрес API).
# `url` слабее: так называют и чужие ссылки, поэтому он считается, только если более точного ключа в файле нет
_SITE_KEY = re.compile(
    r"""(?<![\w.?&-])["']?(?:site|base_?url|site_?url|site_?address|metadataBase)["']?\s{0,20}[:=]""" + _VALUE, re.I)
_URL_KEY = re.compile(r"""(?<![\w.?&-])["']?url["']?\s{0,20}[:=]""" + _VALUE, re.I)
_BASE_KEY = re.compile(r"""(?<![\w.?&-])metadataBase\s{0,20}[:=]""" + _VALUE)
_TAG = re.compile(r"<(?:link|meta)\b[^<>]{0,1000}>", re.I)
_CANONICAL = re.compile(r"""\brel=["']?canonical\b|\bproperty=["']?og:url\b""", re.I)
_ADDRESS = re.compile(r"""https?://[^\s"'`<>)]{1,500}""", re.I)
_ROBOTS = re.compile(
    r"^[ \t]{0,20}(?:sitemap[ \t]{0,20}:[ \t]{0,20}(https?://\S{1,500})|host[ \t]{0,20}:[ \t]{0,20}(\S{1,300}))",
    re.I | re.M)
_LINE_COMMENT = re.compile(r"""(?<![:"'`])//[^\n]*|(?<!\S)#[^\n]*""")  # `https://` и "//cdn" не комментарии
_LOC = re.compile(r"<loc>\s{0,100}(https?://[^\s<]{1,500})", re.I)


def _host(value) -> str | None:
    """Имя хоста в punycode без `www.`; не адрес: None."""
    if not isinstance(value, str) or not value.strip():
        return None
    raw = value.strip()
    try:
        host = urlsplit(raw if "://" in raw else "//" + raw).hostname
        return ascii_domain((host or "").rstrip(".")).removeprefix("www.")
    except ValueError:
        return None


def same_site(value, host: str) -> bool:
    """Адрес называет этот сайт: имя хоста целиком, `www.` не различаем."""
    named = _host(value)
    return named is not None and named == _host(host)


def _without(text: str, start: str, end: str) -> str:
    """Текст без комментариев start…end. Начало комментария внутри пути или строки (`src/**/*.md`, '/*') не считается,
    незакрытый комментарий остается. Каждый знак просматривается один раз."""
    out, at, seek = [], 0, 0
    while (begin := text.find(start, seek)) >= 0:
        if start == "/*" and begin and not (text[begin - 1].isspace() or text[begin - 1] in ",;(){}[]>"):
            seek = begin + len(start)
            continue
        stop = text.find(end, begin + len(start))
        if stop < 0:
            break
        out.append(text[at:begin])
        at = seek = stop + len(end)
    return "".join(out) + text[at:]


def _declared(kind: str, text: str) -> Sequence[str | None]:
    """Адреса, которые файл этого вида называет адресом сайта."""
    if kind == "cname":
        return [line.strip() for line in text.splitlines() if line.strip()][:1]
    if kind in ("contract", "package"):
        try:
            data = json.loads(text)
        except (ValueError, RecursionError):  # второе: вложенность в сотню тысяч скобок
            return []
        return [data.get("url" if kind == "contract" else "homepage")] if isinstance(data, dict) else []
    if kind == "robots":
        return [a or b for a, b in _ROBOTS.findall(text)]
    if kind == "sitemap":
        first = _LOC.search(_without(text, "<!--", "-->"))
        return [first[1]] if first else []
    if kind == "page":  # на странице `url:` и `site:` бывают у чужих работ и ссылок «поделиться»
        text = _without(_without(text, "<!--", "-->"), "/*", "*/")
        return [m for tag in _TAG.findall(text) if _CANONICAL.search(tag) for m in _ADDRESS.findall(tag)] \
            + _BASE_KEY.findall(_LINE_COMMENT.sub("", text))
    text = _LINE_COMMENT.sub("", _without(text, "/*", "*/"))
    return _SITE_KEY.findall(text) or _URL_KEY.findall(text)


def _named(kind: str, text: str) -> str | None:
    """Хост, который файл называет адресом сайта. Назвал несколько разных (портфолио, список клиентов): не ответ."""
    hosts = {_host(value) for value in _declared(kind, text[:MAX_READ])} - {None}
    return hosts.pop() if len(hosts) == 1 else None


def _files(paths: list[str]) -> list[tuple[str, str]]:
    """(вид, путь) файлов, где искать адрес: сначала ближе к корню, на одном уровне по виду."""
    found = []
    for path in paths:
        *dirs, name = path.split("/")
        if len(dirs) > MAX_DEPTH or any(d.lower() in SKIP_DIRS for d in dirs):
            continue
        rank = next((i for i, (_, rx) in enumerate(_KINDS) if rx.search(name)), None)
        if rank is not None:
            found.append((len(dirs), rank, path))
    return [(_KINDS[rank][0], path) for _, rank, path in sorted(found)[:MAX_FILES]]


def _verdict(hosts: set[str], wanted: str, *, top: bool) -> bool | None:
    """Что говорит один уровень: наш сайт, другой сайт или ничего (None: смотреть глубже)."""
    hosts = {h for h in hosts if h == wanted or not any(h == t or h.endswith("." + t) for t in HOSTING)}
    if top and wanted in hosts:  # Website старый или ведет на визитку автора, а корень называет сайт (и наоборот)
        return True
    if any(h != wanted and not h.endswith("." + wanted) and not wanted.endswith("." + h) for h in hosts):
        return False
    return True if wanted in hosts else None


def names_site(client: GitHubClient, site_host: str) -> bool:
    """Репозиторий сам называет `site_host` адресом своего сайта. DetectError: GitHub не ответил или отказал."""
    wanted = _host(site_host)
    if wanted is None:
        return False
    repo = _get(client, "")
    data = repo.data if repo.status == 200 and isinstance(repo.data, dict) else {}
    page = _host(data.get("homepage"))
    if page == wanted:
        return True
    branch = data.get("default_branch")
    if not isinstance(branch, str) or not branch:
        return False
    tree = _get(client, "/git/trees/" + quote(branch, safe=""), {"recursive": "1"})
    items = tree.data.get("tree") if tree.status == 200 and isinstance(tree.data, dict) else None
    paths = [i["path"] for i in (items or [])[:MAX_TREE] if isinstance(i, dict) and i.get("type") == "blob"
             and isinstance(i.get("path"), str)]
    hosts = {page} if page else set()  # Website говорит за весь репозиторий, как и файлы в корне
    for depth, level in groupby(_files(paths), key=lambda f: f[1].count("/")):
        named = [_named(kind, _text(client, path, branch) or "") for kind, path in level]
        hosts |= {host for host in named if host}
        if (verdict := _verdict(hosts, wanted, top=depth == 0)) is not None:
            return verdict
    return False
