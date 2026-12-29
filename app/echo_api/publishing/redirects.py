"""Файл переадресаций сайта в его репозитории (Issue #1359, этап 3, docs/PAGE-MERGE.md, раздел 3). Чистые функции.

Переадресацию 301 каждый сайт ставит по-своему, поэтому файл либо назван в договоре `.echo-ai.json` (ключ `redirects`),
либо это единственный известный файл хостинга в репозитории. Виды:
- json: `{"/blog/staraya/": "/blog/novaya/"}`, его читает сборка сайта;
- netlify: `_redirects` (Netlify, Cloudflare Pages), строка `/blog/staraya/ /blog/novaya/ 301`;
- apache: `.htaccess`, строка `RedirectMatch 301 "^/blog/staraya/?$" "/blog/novaya/"`.
Чужие правила не меняются: дописываем свои и убираем ровно их (json при этом записывается заново, с отступами в 2 знака). Настоящий ли это 301, показывает только живая страница.
"""
import json
import re
from urllib.parse import unquote, urlsplit

from echo_api.page_address import url_key

from .repo_format import DIR_PART, FORBIDDEN_DIRS

JSON, NETLIFY, APACHE = "json", "netlify", "apache"
KINDS = (JSON, NETLIFY, APACHE)
CONTRACT = ".echo-ai.json"
KNOWN = {p + name: kind for name, kind in (("_redirects", NETLIFY), (".htaccess", APACHE))
         for p in ("", "public/", "static/")}
MAX_BYTES = 512 * 1024
_NAMES = {NETLIFY: "_redirects", APACHE: ".htaccess"}
_SAFE = re.compile(r"/[A-Za-z0-9/._~%-]*")  # знаки путей, которые ни один из видов не разбирает
_PLAIN = re.compile(r"/[\w/.~-]*")  # то же без %-записи: Apache сравнивает раскрытый адрес, а цель кодирует сам


class RedirectsError(Exception):
    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


def locate(contract: bytes | None, paths) -> tuple[str, str] | None:
    """(путь файла, вид) или None: способ не известен. Договор важнее; испорченный договор это отказ, а не догадка.
    Названного договором файла может еще не быть, известный без договора берем, только если он один."""
    if contract is not None:
        try:
            raw = json.loads(contract.decode("utf-8"), object_pairs_hook=_once)
        except (ValueError, RecursionError):
            raise RedirectsError("redirects_contract") from None
        if isinstance(raw, dict) and "redirects" in raw:
            return _declared(raw["redirects"])
    found = [p for p in KNOWN if p in paths]
    if len(found) > 1:
        raise RedirectsError("redirects_ambiguous")
    return (found[0], KNOWN[found[0]]) if found else None


def _declared(raw) -> tuple[str, str]:
    if not isinstance(raw, dict) or set(raw) != {"file", "kind"} or raw["kind"] not in KINDS \
            or not isinstance(raw["file"], str):
        raise RedirectsError("redirects_contract")
    *dirs, name = raw["file"].split("/")
    good = name == _NAMES[raw["kind"]] if raw["kind"] in _NAMES else \
        DIR_PART.match(name) and name.endswith(".json")
    if not good or len(dirs) > 6 or any(not DIR_PART.match(d) or d.lower() in FORBIDDEN_DIRS for d in dirs):
        raise RedirectsError("redirects_contract")
    return raw["file"], raw["kind"]


def _once(pairs):
    out = dict(pairs)
    if len(out) != len(pairs):
        raise ValueError("повтор ключа")
    return out


def add(data: bytes, kind: str, source: str, target: str) -> bytes:
    """Дописать переадресацию source -> target (пути от корня). rule_exists: про source в файле уже есть правило.
    В `_redirects` действует первое подходящее правило, поэтому своя строка встает выше общего (`/blog/* ...`)."""
    if not _SAFE.fullmatch(source) or not _SAFE.fullmatch(target):
        raise RedirectsError("bad_target")
    if mentions(data, kind, source):
        raise RedirectsError("rule_exists")
    if kind == JSON:
        rules = _rules(data)
        rules[source] = target
        return _dump(rules)
    text = _text(data)
    eol = "\r\n" if "\r\n" in text else "\n"
    line = _line(kind, source, target) + eol
    lines = text.splitlines(keepends=True)
    at = next((n for n, one in enumerate(lines) if kind == NETLIFY and _covers(one, source)), None)
    if at is not None:
        return _sized("".join([*lines[:at], line, *lines[at:]]))
    return _sized(text + ("" if not text or text.endswith("\n") else eol) + line)


def _covers(line: str, source: str) -> bool:
    """Общее правило `_redirects` (`*` или `:имя`), под которое подходит source."""
    rule = (line.split() or ["#"])[0]
    if rule.startswith("#"):
        return False
    try:
        rule = urlsplit(rule).path
    except ValueError:
        return False
    parts = re.split(r"(\*|:[A-Za-z]\w*)", rule.rstrip("/"))
    if len(parts) == 1:
        return False
    want = "".join(".*" if p == "*" else "[^/]+" if p.startswith(":") else re.escape(p) for p in parts)
    return any(re.fullmatch(want, path, re.I) for path in (source, source.rstrip("/")))


def drop(data: bytes, kind: str, source: str, target: str) -> bytes:
    """Убрать свою переадресацию. Правила уже нет: файл прежний. Про source стоит другое правило: rule_changed."""
    if kind == JSON:
        rules = _rules(data)
        if rules.get(source) == target:
            del rules[source]
            data = _dump(rules)
    else:
        line = _line(kind, source, target)
        kept = [one for one in _text(data).splitlines(keepends=True) if one.rstrip("\r\n") != line]
        data = "".join(kept).encode("utf-8")
    if _sources(data, kind, source):
        raise RedirectsError("rule_changed")
    return data


def mentions(data: bytes, kind: str, path: str) -> bool:
    """Путь уже назван в правилах, откуда или куда: второе правило о нем дало бы цепочку или спор."""
    return _named(data, kind, path, every=True)


def leads(data: bytes, kind: str, path: str, host: str | None) -> bool:
    """Есть ли правило, которое ведет на path сайта host с другого адреса. Правило на другой сайт с тем же путем не в
    счет. Общие правила (`*`, `:имя`) не раскрываются. В .htaccess место цели зависит от директивы, поэтому там ответ
    «да» дает любое упоминание."""
    want = _norm(path)
    if kind == JSON:
        return any(_norm(to) == want != _norm(old) and not _foreign(to, host) for old, to in _rules(data).items())
    if kind == APACHE:
        return _named(data, kind, path, every=True, host=host)
    for old, *rest in filter(None, (line.split() for line in _text(data).splitlines())):
        to = next((w for w in rest if w.startswith(("/", "http"))), None)  # до цели бывают условия вида id=:id
        if to is not None and not old.startswith("#") and _norm(to) == want != _norm(old) and not _foreign(to, host):
            return True
    return False


def _sources(data: bytes, kind: str, path: str) -> bool:
    return _named(data, kind, path, every=kind == APACHE)  # где в .htaccess источник, зависит от директивы


def _named(data: bytes, kind: str, path: str, every: bool, host: str | None = None) -> bool:
    want = _norm(path)
    if kind == JSON:
        rules = _rules(data)
        return any(_norm(p) == want for p in [*rules, *(rules.values() if every else ())])
    for line in _text(data).splitlines():
        words = line.split()
        if words and not words[0].startswith("#") and any(
                _norm(w) == want and not _foreign(w, host) for w in (words if every else words[:1])):
            return True
    return False


def _bare(value: str) -> str:
    """Адрес из правила без кавычек и знаков шаблона."""
    return value.strip("\"'").removeprefix("^").removesuffix("$").removesuffix("?").replace("\\", "")


def _foreign(value: str, host: str | None) -> bool:
    """Полный адрес другого сайта. www и punycode не различают. Путь без имени и имя с подстановкой
    (`%{HTTP_HOST}`, `:host`) считаются своими."""
    try:
        name = urlsplit(_bare(value)).hostname
    except ValueError:
        return False
    if not host or not name or not re.fullmatch(r"[\w.-]+", name):
        return False
    return url_key("//" + name) != url_key("//" + host)


def _norm(value: str) -> str:
    """Путь из правила: без кавычек, знаков шаблона, хоста и косой черты в конце."""
    value = _bare(value)
    try:
        value = unquote(urlsplit(value).path)
    except ValueError:
        return value
    return "/" + value.strip("/").lower()


def _line(kind: str, source: str, target: str) -> str:
    if kind == NETLIFY:
        return "%s %s 301" % (source, target)
    source, target = unquote(source), unquote(target)
    if not _PLAIN.fullmatch(source) or not _PLAIN.fullmatch(target):
        raise RedirectsError("bad_target")
    return 'RedirectMatch 301 "^%s/?$" "%s"' % (re.escape(source.rstrip("/")).replace("\\-", "-"), target)


def _rules(data: bytes) -> dict:
    if not data.strip():
        return {}
    try:
        rules = json.loads(_text(data), object_pairs_hook=_once)
    except (ValueError, RecursionError):
        raise RedirectsError("redirects_unreadable") from None
    if not isinstance(rules, dict) or not all(isinstance(v, str) for v in rules.values()):
        raise RedirectsError("redirects_unreadable")
    return rules


def _dump(rules: dict) -> bytes:
    return _sized(json.dumps(rules, ensure_ascii=False, indent=2) + "\n")


def _text(data: bytes) -> str:
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        raise RedirectsError("redirects_unreadable") from None


def _sized(text: str) -> bytes:
    data = text.encode("utf-8")
    if len(data) > MAX_BYTES:
        raise RedirectsError("redirects_unreadable")
    return data
