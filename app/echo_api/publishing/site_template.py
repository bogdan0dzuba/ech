"""Код счетчика и метатег подтверждения в шаблон сайта через запрос на изменение в GitHub (Issue #1207).

Это не канал статей (github_repo.RepoChannel): право публиковать статьи не дает права менять шаблон, поэтому нужно
отдельное согласие `install_repo`, ветка своя (`echo-setup/<метка>`), автослияния нет никогда: сливает владелец сайта.

Меняется один файл: единственный в репозитории шаблон, где ровно один настоящий `</head>` (не в строке скрипта, не в
комментарии и не в служебном блоке шаблонизатора). Не нашелся, их несколько или рядом с обычной страницей лежат другие
страницы со своим head: код `template_unclear`, ничего не пишем, человек ставит код сам по инструкции. Код уже есть в
файле, а на сайте его не видно: `in_template`, второй раз не ставим. Вставка стоит между метками START и END;
отмена удаляет ровно этот блок. Все шаги повторяемы: ветка и запрос ищутся по метке операции, второй не создается.
"""
import base64
import re
from dataclasses import dataclass
from urllib.parse import quote

from echo_api import gh_guard, site_probe
from echo_api.publishing.github_repo import MOVED, GitHubClient, _Limited, _segments, _Transport, blob_sha

START, END = "<!-- echo-ai-setup:start -->", "<!-- echo-ai-setup:end -->"
MAX_FILE = 200_000  # байт шаблона
MAX_CANDIDATES = 15
_EXT = re.compile(r"\.(?:html?|astro|njk|liquid|hbs|ejs|twig)\Z", re.I)
_NAME = re.compile(r"(?:^|/)(?:index|base|baseof|head|layout|default|app|main|document|_?document)\.[a-z]+\Z", re.I)
_SKIP = re.compile(r"(?:^|/)(?:node_modules|dist|build|out|vendor|coverage|tests?|__tests__|examples?|fixtures|\.[^/]+)/", re.I)
# отступ перед тегом берется отдельно (insert): «[ \t]*</head» квадратично по длине пробелов, а re не отпускает GIL,
# и один файл клиента остановил бы все потоки API
_HEAD_END = re.compile(r"</head\s*>", re.I)
# Здесь </head> это текст, а не конец head. Незакрытое тянется до конца файла: так время линейное, а место вставки в
# непонятом файле просто не находится
_NOT_MARKUP = re.compile(
    r"\A---[ \t]*\r?\n.*?(?:^---[ \t]*$|\Z)"  # заголовок Astro и Jekyll
    r"|<!--.*?(?:-->|\Z)"
    r"|\{#.*?(?:#\}|\Z)|\{\{!--.*?(?:--\}\}|\Z)|\{/\*.*?(?:\*/\}|\Z)"
    r"|\{%-?\s*(comment|raw|verbatim)\b.*?(?:\{%-?\s*end\1\s*-?%\}|\Z)"
    r"|\{%.*?(?:%\}|\Z)|\{\{.*?(?:\}\}|\Z)|<%.*?(?:%>|\Z)|<\?.*?(?:\?>|\Z)"
    r"|<(script|style|textarea|title|xmp|iframe|noscript|template|noembed|noframes)\b.*?(?:</\2\s*>|\Z)"
    r"|<[a-z][^\s>\"']*+(?:\"[^\"]*+(?:\"|\Z)|'[^']*+(?:'|\Z)|[^>\"'])*+(?:>|\Z)", re.I | re.S | re.M)
_TEMPLATED = re.compile(r"\{\{|\{%|<%|<slot\b", re.I)  # страница собирается из шаблона, а не лежит готовой
# в комментарии, скрипте и стилях те же знаки ничего не доказывают: пример, строка JS, шаблон для браузера
_NOT_TEMPLATED = re.compile(r"<!--.*?(?:-->|\Z)|<(script|style|template|noscript|textarea)\b.*?(?:</\1\s*>|\Z)",
                            re.I | re.S)
_PAGE = re.compile(r"(?:^|/)index\.[a-z]+\Z", re.I)  # страница, а не обертка: другим страницам head не дает
# рядом с index.astro и index.ejs лежат части страниц и письма: свой head у них ничего не говорит о страницах сайта
_PARTS = re.compile(r"(?:^|/)(?:_?(?:partials?|includes?|components?|blocks|sections|snippets)|e?mails?|letters)/"
                    r"|(?:^|/)_[^/]*\Z", re.I)
# страницы, которым счетчик не нужен: ошибки и файлы подтверждения прав
_NO_COUNTER = re.compile(r"(?:^|/)(?:[45]\d\d|50x|offline|google[0-9a-f]+|yandex_[0-9a-f]+)\.[a-z]+\Z", re.I)


def _head_ends(text: str) -> list[int]:
    """Где в файле кончается head. Служебное закрывается пробелами той же длины, поэтому места не сдвигаются."""
    clean = _NOT_MARKUP.sub(lambda m: " " * len(m.group()), text)
    return [m.start() for m in _HEAD_END.finditer(clean) if clean[m.end():m.end() + 1] not in ('"', "'", "`")]


def _is_html(path: str) -> bool:
    return path.lower().endswith((".html", ".htm"))


def _wraps_pages(template: "Template") -> bool:
    """Это общая обертка сайта: файл назван как обертка и собирается шаблонизатором. Готовая страница и index.*
    отвечают только за себя."""
    if _PAGE.search(template.path):
        return False
    return not _is_html(template.path) or bool(_TEMPLATED.search(_NOT_TEMPLATED.sub(" ", template.text)))


def _neighbours(path: str, files: list[dict]) -> list[dict]:
    """Файлы, которые могут быть другими страницами того же сайта. У index.astro и index.ejs это соседи того же вида в
    той же папке и глубже: компоненты и общие части лежат отдельно, а компонент без </head> страницей не считаем."""
    files = [f for f in files if not _NO_COUNTER.search(f["path"])]
    if _is_html(path):
        return [f for f in files if _is_html(f["path"])]
    home, kind = path[:path.rfind("/") + 1], path[path.rfind("."):].lower()
    return [f for f in files if f["path"].startswith(home) and f["path"].lower().endswith(kind)
            and not _PARTS.search(f["path"][len(home):])]


def contents(code: str, old: str = "") -> list[str]:
    """Что вставка добавляет на сайт сверх прежней: counter, tag. Ничего нового (только убираем лишнее): пусто."""
    new, had = _values(code), _values(old)
    return [k for k in ("counter", "tag") if new[k] and new[k] != had[k]]


def dropped_counter(code: str, old: str) -> str:
    """Номер счетчика прежней вставки, которого в новой нет: запрос убирает его с сайта. Пусто: не убирает."""
    return next((c for c in _values(old)["counter"] if c not in _values(code)["counter"]), "")


def _values(code: str) -> dict:
    return {"tag": re.findall(r'content="([^"]*)"', code), "counter": re.findall(r'ym\((\d+),"init"', code)}


class TemplateError(Exception):
    """code: короткий код для кабинета. sent: запись могла дойти до GitHub (исход неизвестен)."""

    def __init__(self, code: str, sent: bool = False):
        super().__init__(code)
        self.code, self.sent = code, sent


@dataclass(frozen=True)
class Pull:
    number: int
    state: str  # open, merged, closed


@dataclass(frozen=True)
class Template:
    path: str
    text: str


def branch_of(mark: str) -> str:
    return "echo-setup/" + mark


def block(metrika_id: str, uin: str, path: str) -> str:
    """Вставка в head. Значения проверяет вызывающий (цифры и UIN_RE), здесь только сборка."""
    lines = [START]
    if uin:
        lines.append('<meta name="yandex-verification" content="%s" />' % uin)
    if metrika_id:
        # .astro по умолчанию собирает script в модуль: is:inline оставляет код как есть
        tag = "<script is:inline>" if path.lower().endswith(".astro") else "<script>"
        lines.append(tag + metrika_js(metrika_id) + "</script>")
    lines.append(END)
    return "\n".join(lines)


def metrika_js(counter_id: str) -> str:
    return ('(function(m,e,t,r,i,k,a){m[i]=m[i]||function(){(m[i].a=m[i].a||[]).push(arguments)};m[i].l=1*new Date();'
            'k=e.createElement(t),a=e.getElementsByTagName(t)[0],k.async=1,k.src=r,a.parentNode.insertBefore(k,a)})'
            '(window,document,"script","https://mc.yandex.ru/metrika/tag.js","ym");'
            'ym(%s,"init",{clickmap:true,trackLinks:true,accurateTrackBounce:true});' % counter_id)


def insert(text: str, code: str) -> str:
    """Шаблон с блоком перед </head>. TemplateError: блок уже есть (template_has_block) или </head> не один."""
    if START in text or END in text:
        raise TemplateError("template_has_block")
    found = _head_ends(text)
    if len(found) != 1:
        raise TemplateError("template_unclear")
    if _already(text, code):
        raise TemplateError("in_template")
    eol = "\r\n" if "\r\n" in text else "\n"
    at = len(text[:found[0]].rstrip(" \t"))
    return text[:at] + code.replace("\n", eol) + eol + text[at:]  # своего переноса до блока нет: remove вернет все как было


def _already(text: str, code: str) -> bool:
    """В файле уже есть то, что мы ставим, хотя на сайте этого не видно: правку не опубликовали или вставка выключена.
    Метрика без видимого номера (переменная шаблона) тоже может быть нашей."""
    counters = site_probe.find_counters(text)
    ours = [i for i in counters["ids"] if has_value(code, "metrika_id", i)]
    return (has_counter(code) and (bool(ours) or counters.get("unsure") == "number")
            or 'name="yandex-verification"' in code and bool(site_probe.find_verification(site_probe.parse_meta(text))["yandex"]))


def has_value(code: str, key: str, value: str) -> bool:
    """Есть ли значение плагина (metrika_id, yandex_verification) в нашей вставке."""
    return ('ym(%s,"init"' if key == "metrika_id" else 'content="%s"') % value in code


def has_counter(code: str) -> bool:
    """Есть ли в нашей вставке счетчик, все равно какой."""
    return ',"init"' in code


def replace(text: str, old: str, new: str) -> str:
    """Шаблон, где вместо нашей прежней вставки новая. Прежнюю убрали руками: новая ставится как в первый раз."""
    try:
        text = remove(text, old)
    except TemplateError as e:
        if e.code != "template_no_block":
            raise
    return insert(text, new)


def remove(text: str, code: str) -> str:
    """Шаблон без нашего блока. template_no_block: его уже нет; changed_since: внутри меток не то, что ставили мы."""
    if START not in text and END not in text:
        raise TemplateError("template_no_block")
    eol = "\r\n" if "\r\n" in text else "\n"
    ours = code.replace("\n", eol)
    if text.count(ours) != 1 or text.count(START) != 1 or text.count(END) != 1:
        raise TemplateError("changed_since")
    return text.replace(ours + eol, "", 1) if ours + eol in text else text.replace(ours, "", 1)


class TemplateRepo:
    def __init__(self, client: GitHubClient):
        self._gh = client

    def close(self) -> None:
        self._gh.close()

    def _call(self, method, suffix, *, ok=(200, 201), params=None, body=None, missing=None):
        """Ответ GitHub или TemplateError. missing: что вернуть при 404 (иначе 404 это forbidden: у приватного
        репозитория без права GitHub отвечает 404)."""
        write = method != "GET"
        try:
            r = self._gh.call(method, self._gh.repo_path(suffix), params=params, body=body)
        except _Transport as e:
            raise TemplateError("unavailable", sent=write and e.sent) from None
        except _Limited:
            raise TemplateError("rate_limited") from None
        if r.status in ok:
            return r.data
        if r.status == 404 and missing is not None:
            return missing
        if r.status in MOVED:
            raise TemplateError("repo_moved")
        if r.status == 401:
            raise TemplateError("token_invalid")
        if r.status in (403, 404):
            raise TemplateError("forbidden")
        if r.status >= 500:
            raise TemplateError("unavailable", sent=write)
        raise TemplateError("rejected")

    def base(self) -> str:
        """Ветка по умолчанию. Репозитории продукта Echo AI (gh_guard) и архивные не трогаются."""
        data = self._call("GET", "")
        branch = data.get("default_branch") if isinstance(data, dict) else None
        if not isinstance(branch, str) or not branch:
            raise TemplateError("unexpected")
        if (data.get("full_name") or "").lower() != self._gh.repo.lower():
            raise TemplateError("repo_moved")
        guard = gh_guard.of_repo(data)
        if guard is not None:
            raise TemplateError(guard)
        if data.get("archived") or data.get("disabled"):
            raise TemplateError("archived")
        return branch

    def _file(self, path: str, ref: str) -> str | None:
        data = self._call("GET", "/contents/" + quote(path), params={"ref": ref}, missing={})
        if data == {}:
            return None
        if not isinstance(data, dict) or data.get("type") != "file" or not isinstance(data.get("content"), str):
            raise TemplateError("template_unclear")
        return self._decode(data["content"])

    @staticmethod
    def _decode(content: str) -> str:
        try:
            raw = base64.b64decode(content)
            if len(raw) > MAX_FILE:
                raise TemplateError("template_unclear")
            return raw.decode("utf-8")
        except ValueError:  # не base64 или не UTF-8
            raise TemplateError("template_unclear") from None

    def find_template(self, branch: str) -> Template:
        """Единственный шаблон с одним </head> в ветке по умолчанию. Готовая страница и index.* (_wraps_pages)
        годятся, только если других страниц со своим head нет: иначе счетчик встал бы на одну из них."""
        tree = self._call("GET", "/git/trees/" + quote(branch, safe=""), params={"recursive": 1})
        if not isinstance(tree, dict) or not isinstance(tree.get("tree"), list) or tree.get("truncated"):
            raise TemplateError("template_unclear")
        files = [f for f in tree["tree"] if isinstance(f, dict) and f.get("type") == "blob"
                 and isinstance(f.get("path"), str) and isinstance(f.get("size"), int) and _EXT.search(f["path"])
                 and not _SKIP.search(f["path"])]
        paths = [f["path"] for f in files if f["size"] <= MAX_FILE
                 and (_NAME.search(f["path"]) or "layout" in f["path"].lower())]
        if not 1 <= len(paths) <= MAX_CANDIDATES:
            raise TemplateError("template_unclear")
        found = []
        for path in paths:
            text = self._file(path, branch)
            if text is not None and _head_ends(text):
                found.append(Template(path, text))
        if len(found) != 1:
            raise TemplateError("template_unclear")
        if START not in found[0].text and not _wraps_pages(found[0]):  # свою вставку меняем и убираем, где она стоит
            others = _neighbours(found[0].path, [f for f in files if f["path"] not in paths])
            if len(others) > MAX_CANDIDATES or any(
                    f["size"] > MAX_FILE or _head_ends(self._file(f["path"], branch) or "") for f in others):
                raise TemplateError("template_unclear")
        return found[0]

    def pull(self, mark: str) -> Pull | None:
        """Запрос из ветки метки (открытый важнее слитого, слитый важнее закрытого) или None."""
        owner = self._gh.repo.split("/")[0]
        rows = self._call("GET", "/pulls", params={"head": "%s:%s" % (owner, branch_of(mark)), "state": "all",
                                                   "per_page": 20})
        if not isinstance(rows, list):
            raise TemplateError("unexpected")
        found = []
        for pr in rows:
            if (isinstance(pr, dict) and isinstance(pr.get("number"), int)
                    and (pr.get("head") or {}).get("ref") == branch_of(mark)):
                state = "merged" if pr.get("merged_at") else "open" if pr.get("state") == "open" else "closed"
                found.append(Pull(pr["number"], state))
        order = ("open", "merged", "closed")
        return min(found, key=lambda p: order.index(p.state)) if found else None

    def propose(self, mark: str, branch: str, path: str, new_text: str, title: str, body: str) -> Pull:
        """Ветка метки, один файл, один запрос. Повтор после обрыва продолжает с того же места."""
        found = self.pull(mark)
        if found is not None:
            return found
        own = branch_of(mark)
        ref = self._call("GET", "/git/ref/heads/" + _segments(own), missing={})
        if ref == {}:
            base = self._call("GET", "/git/ref/heads/" + _segments(branch))
            sha = ((base or {}).get("object") or {}).get("sha") if isinstance(base, dict) else None
            if not isinstance(sha, str):
                raise TemplateError("unexpected")
            self._call("POST", "/git/refs", body={"ref": "refs/heads/" + own, "sha": sha})
        data = new_text.encode("utf-8")
        current = self._call("GET", "/contents/" + quote(path), params={"ref": own}, missing={})
        if not isinstance(current, dict) or current.get("type") != "file":
            raise TemplateError("template_unclear")
        if current.get("sha") != blob_sha(data):
            self._call("PUT", "/contents/" + quote(path),
                       body={"message": title, "content": base64.b64encode(data).decode("ascii"), "branch": own,
                             "sha": current.get("sha")})
        made = self._call("POST", "/pulls", body={"title": title, "head": own, "base": branch, "body": body})
        if not isinstance(made, dict) or not isinstance(made.get("number"), int):
            raise TemplateError("unexpected", sent=True)
        return Pull(made["number"], "open")

    def close_pull(self, pull: Pull, mark: str) -> None:
        """Закрыть свой запрос без слияния и убрать свою ветку (ветка по метке операции, чужой быть не может)."""
        self._call("PATCH", "/pulls/%d" % pull.number, body={"state": "closed"})
        try:
            self._call("DELETE", "/git/refs/heads/" + _segments(branch_of(mark)), ok=(204, 422), missing={})
        except TemplateError:
            pass  # запрос закрыт, это главное; оставшаяся ветка ни на что не влияет
