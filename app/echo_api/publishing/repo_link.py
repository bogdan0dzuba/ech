"""Связь репозитория с сайтом клиента: называет ли сам репозиторий адрес этого сайта (шаг GitHub на странице клиента
по ссылке, Issue #1469, docs/GITHUB-APP.md, раздел 3а).

По ссылке репозиторий подключает человек без входа в Echo AI. Запись в репозиторий он уже доказал входом в GitHub, но
это не говорит, что репозиторий от этого сайта: можно ошибиться в списке или выбрать другой свой проект. Поэтому до
сохранения читаем (ключом установки, только чтение) места, где сайт на GitHub называет свой адрес: поле Website
страницы репозитория, `CNAME`, договор `.echo-ai.json`, настройку сборщика, `homepage` в package.json, карту сайта,
robots.txt и канонический адрес главной. Имя хоста сравнивается целиком, `www.` не различаем. Адрес API, картинок,
автора темы и похожее имя репозитория связью не считаются.

Содержимое файлов не хранится и не возвращается: итог только да или нет.
"""
import json
import re
from collections.abc import Sequence
from urllib.parse import quote, urlsplit

from echo_api.domain_names import ascii_domain

from .github_repo import GitHubClient
from .repo_detect import CONTRACT, MAX_TREE, _get, _text

MAX_FILES = 14  # файлов на одну проверку: больше не читаем, адрес сайта обычно в первых
MAX_DEPTH = 3  # каталогов над файлом: apps/web/astro.config.mjs в общем репозитории
SKIP_DIRS = frozenset({"node_modules", "vendor", "dist", "build", "out", ".git", ".github", "test", "tests", "example",
                       "examples", "themes", "fixtures", "__tests__"})
_JS = r"\.(?:js|mjs|cjs|ts|mts|cts)$"
# порядок это и очередь чтения: сначала то, что пишут только ради адреса сайта
_KINDS = (
    ("cname", re.compile(r"^cname$", re.I)),
    ("contract", re.compile("^" + re.escape(CONTRACT) + "$")),
    ("config", re.compile(r"^(?:astro|next|nuxt|gatsby|docusaurus|next-sitemap|eleventy|svelte|site)[.-]config" + _JS)),
    ("config", re.compile(r"^(?:hugo|config|_config)\.(?:toml|ya?ml|json)$|^site\.(?:json|ya?ml|toml)$")),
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
        first = _LOC.search(text)
        return [first[1]] if first else []
    if kind == "page":  # на странице `url:` и `site:` бывают у чужих работ и ссылок «поделиться»
        return [m for tag in _TAG.findall(text) if _CANONICAL.search(tag) for m in _ADDRESS.findall(tag)] \
            + _BASE_KEY.findall(text)
    return _SITE_KEY.findall(text) or _URL_KEY.findall(text)


def _named(kind: str, text: str) -> str | None:
    """Хост, который файл называет адресом сайта. Назвал несколько разных (портфолио, список клиентов): не ответ."""
    hosts = {_host(value) for value in _declared(kind, text[:MAX_READ])} - {None}
    return hosts.pop() if len(hosts) == 1 else None


def _files(paths: list[str]) -> list[tuple[str, str]]:
    """(вид, путь) файлов, где искать адрес: по виду, внутри вида сначала ближе к корню."""
    found = []
    for path in paths:
        *dirs, name = path.split("/")
        if len(dirs) > MAX_DEPTH or any(d.lower() in SKIP_DIRS for d in dirs):
            continue
        rank = next((i for i, (_, rx) in enumerate(_KINDS) if rx.search(name)), None)
        if rank is not None:
            found.append((rank, len(dirs), path))
    return [(_KINDS[rank][0], path) for rank, _, path in sorted(found)[:MAX_FILES]]


def names_site(client: GitHubClient, site_host: str) -> bool:
    """Репозиторий сам называет `site_host` адресом своего сайта. DetectError: GitHub не ответил или отказал."""
    wanted = _host(site_host)
    if wanted is None:
        return False
    repo = _get(client, "")
    data = repo.data if repo.status == 200 and isinstance(repo.data, dict) else {}
    if _host(data.get("homepage")) == wanted:
        return True
    branch = data.get("default_branch")
    if not isinstance(branch, str) or not branch:
        return False
    tree = _get(client, "/git/trees/" + quote(branch, safe=""), {"recursive": "1"})
    items = tree.data.get("tree") if tree.status == 200 and isinstance(tree.data, dict) else None
    paths = [i["path"] for i in (items or [])[:MAX_TREE] if isinstance(i, dict) and i.get("type") == "blob"
             and isinstance(i.get("path"), str)]
    return any(_named(kind, _text(client, path, branch) or "") == wanted for kind, path in _files(paths))
