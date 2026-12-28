"""Дойдет ли правка страницы до сайта клиента (Issue #1584, docs/SITE-REPO.md, раздел 3б). Только чтение: GitHub и
живые страницы. У Лиды в основной ветке не было исходников старых статей, а выкладка умела только добавлять страницы.

- sources: у каждой ли страницы карты сайта из раздела статей есть файл с таким именем в основной ветке. yes, part, no
  (нет больше чем у половины), unknown; статьи лежат в корне сайта: unknown, их не отличить от других страниц;
- match: заголовок файла виден на странице, выборка SAMPLES;
- updates: файл меняли раньше SETTLED назад; страницы показывают новый текст (yes), прежний (no) или по-разному (part);
- removals: файл удалили раньше SETTLED назад; адреса закрыты или переадресуют (yes), открыты (no) или по-разному (part).
unknown это честный ответ: в истории нет такого изменения или сайт не ответил. Первую правку тогда проверяют на сайте.

Тексты сравниваются на месте: в итоге только состояния и числа. Тексты статей и история коммитов читаются только при
`texts` (владелец разрешил правку или объединение страниц); sources обходится списком файлов. Сначала все чтения GitHub,
потом сайт: медленный сайт не съедает срок GitHub.
"""
import re
from collections.abc import Collection
from datetime import datetime, timedelta
from urllib.parse import quote, urlsplit

from . import live_page, mdrender
from .github_repo import GitHubClient, _slug_ok
from .page_file import PageFileError
from .page_file import read as read_header
from .repo_detect import MAX_TREE, DetectError, _get, _text
from .repo_format import NEIGHBORS, RepoFormat, too_heavy

SETTLED = timedelta(days=3)  # свежее изменение сайт мог еще не собрать
SAMPLES = 5
MAX_COMMITS = 30  # коммитов каталога статей читаем подробно
MAX_CHANGED, MAX_REMOVED = 3, 3
# файлы, из которых сборщики делают страницы: такое имя в другом каталоге значит, что статья переехала, а не пропала
PAGE_FILES = (".md", ".mdx", ".markdown", ".html", ".htm", ".njk", ".astro", ".tsx", ".jsx", ".vue", ".svelte", ".json",
              ".yml", ".yaml")
NOBODY = "net-takoy-stranicy-0"  # такой страницы нет ни на одном сайте
MARKUP = re.compile(r"[<{]|&#?\w+;")  # тег, шаблон или код знака: как их покажет сборщик сайта, мы не знаем
YES, PART, NO, UNKNOWN = "yes", "part", "no", "unknown"


def slug_by_path(fmt: RepoFormat, path: str) -> str | None:
    """Имя статьи по пути файла: шаблон формата и соседние имена того же адреса."""
    if not path.startswith(fmt.dir + "/"):
        return None
    name = path[len(fmt.dir) + 1:]
    for pattern in (fmt.file, *NEIGHBORS):
        before, _, after = pattern.partition("{slug}")
        slug = name[len(before):len(name) - len(after)] if name.endswith(after) else ""
        if name == before + slug + after and _slug_ok(slug):
            return slug
    return None


def examine(client: GitHubClient, fmt: RepoFormat, pages: Collection[str] | None, *, texts: bool, now: datetime,
            head=live_page.head, moved=live_page.moved) -> dict:
    """pages: имена статей из карты сайта, None: карту не прочитать. DetectError: GitHub не ответил или отказал."""
    r = _get(client, "")
    if r.status != 200 or not isinstance(r.data, dict) or not isinstance(r.data.get("default_branch"), str):
        raise DetectError("repo_not_found" if r.status in (403, 404) else "unexpected")
    branch = r.data["default_branch"]
    t = _get(client, "/git/trees/" + quote(branch, safe=""), {"recursive": "1"})
    if t.status != 200 or not isinstance(t.data, dict) or not isinstance(t.data.get("tree"), list):
        raise DetectError("contents_unreadable")
    blobs = {e["path"]: e.get("sha") for e in t.data["tree"] if isinstance(e, dict) and e.get("type") == "blob"
             and isinstance(e.get("path"), str)}
    files = {slug: path for path in blobs if (slug := slug_by_path(fmt, path)) is not None}
    whole = not t.data.get("truncated") and len(t.data["tree"]) <= MAX_TREE

    out: dict = {"sources": UNKNOWN, "match": UNKNOWN, "updates": UNKNOWN, "removals": UNKNOWN,
                 "pages": None, "missing": None, "texts": texts}
    named = _named(blobs)
    if pages is not None and whole and urlsplit(fmt.page_url("")).path.strip("/"):
        missing = [s for s in pages if s not in files and s not in named]
        out["pages"], out["missing"] = len(pages), len(missing)
        if pages:
            out["sources"] = YES if not missing else NO if 2 * len(missing) > len(pages) else PART
    if not texts:
        return out
    titles = _titles(client, fmt, branch, files, pages)
    settled = _settled(client, branch, now)
    changed, removed = _history(client, fmt, settled, blobs, {*files, *named}) if settled is not None else ([], [])
    pairs = [(slug, *_told_apart(fmt, _text(client, path, branch), _text(client, path, parent)))
             for slug, path, parent in changed]
    # дальше только сайт
    out["match"] = _match(fmt, titles, head)
    out["updates"] = _updates(fmt, pairs, head)
    if whole:
        out["removals"] = _removals(fmt, removed, moved)
    return out


def _named(paths) -> set[str]:
    """Имена всех файлов страниц репозитория, где бы они ни лежали: name.md, name/index.md, name/page.tsx и
    2026-01-31-name.md."""
    out = set()
    for path in paths:
        folder, _, name = path.rpartition("/")
        for ext in PAGE_FILES:
            if name.endswith(ext):
                stem = name[:-len(ext)]
                out.add(folder.rpartition("/")[2] if stem in ("index", "page") else re.sub(r"^\d{4}-\d\d-\d\d-", "", stem))
    return out


def _titles(client, fmt, branch, files, pages) -> list[tuple[str, str]]:
    known = sorted(s for s in files if pages is None or s in pages)
    step = max(1, len(known) // SAMPLES)
    found = [(slug, _values(fmt, _text(client, files[slug], branch)).get("title")) for slug in known[::step][:SAMPLES]]
    return [(slug, title) for slug, title in found if title]


def _match(fmt, titles, head) -> str:
    seen = [_shows(live, "title", title) for slug, title in titles
            if (live := head(fmt.page_url(slug))).state == live_page.OK]
    if not seen:
        return UNKNOWN
    return YES if all(seen) else PART if any(seen) else NO


def _items(client, suffix: str, params: dict) -> list:
    """Список от GitHub. 404 и 409 (пустой репозиторий): пусто. Другой отказ это сбой, а не «истории нет»."""
    r = _get(client, suffix, params)
    if r.status in (404, 409):
        return []
    if r.status != 200 or not isinstance(r.data, list):
        raise DetectError("unexpected")
    return [i for i in r.data if isinstance(i, dict)]


def _settled(client, branch, now) -> str | None:
    """Коммит, на котором основная ветка стояла SETTLED назад, по журналу отправок GitHub. Дате коммитов верить нельзя:
    сделанный неделю назад могли отправить или слить час назад, и сайт его еще не собрал. None: не узнали."""
    moves = _items(client, "/activity", {"ref": "refs/heads/" + branch, "time_period": "month", "per_page": "100"})
    try:
        for move in moves:  # свежие первыми
            if datetime.fromisoformat(move["timestamp"]) <= now - SETTLED:
                return _commit(move["after"])
        if not moves:
            return branch  # месяц без отправок
        return _commit(moves[-1]["before"]) if len(moves) < 100 else None
    except (KeyError, TypeError, ValueError):
        return None


def _commit(sha: str) -> str | None:
    return sha if sha.strip("0") else None  # одни нули: ветку только что создали


def _history(client, fmt, settled, blobs, present) -> tuple[list, list]:
    """Изменения статей, которые были в основной ветке SETTLED назад: [(slug, путь, коммит до правки)] и имена удаленных
    статей."""
    changed: dict[str, tuple] = {}
    removed: list[str] = []
    for item in _items(client, "/commits", {"sha": settled, "path": fmt.dir, "per_page": str(MAX_COMMITS)}):
        if len(changed) >= MAX_CHANGED and len(removed) >= MAX_REMOVED:
            break
        one = _get(client, "/commits/" + quote(str(item.get("sha")), safe=""))
        if one.status != 200 or not isinstance(one.data, dict):
            raise DetectError("unexpected")
        parents = one.data.get("parents") or []
        if len(parents) != 1:
            continue  # слияние: его изменения стоят в самих коммитах, а прежнего текста у него два
        for f in one.data.get("files") or []:
            path, status = f.get("filename") or "", f.get("status")
            slug = slug_by_path(fmt, path)
            # сравнивать можно только последнюю версию файла: ее сайт и должен показывать
            if status == "modified" and slug and f.get("sha") and blobs.get(path) == f["sha"]:
                changed.setdefault(slug, (path, parents[0].get("sha")))
            # файл переехал в другой каталог: страницу по прежнему адресу сайт мог собрать из него
            gone = path if status == "removed" else f.get("previous_filename") if status == "renamed" and slug else None
            slug = slug_by_path(fmt, gone) if gone else None
            if slug and slug not in present and slug not in removed:
                removed.append(slug)
    return [(slug, *rest) for slug, rest in changed.items()][:MAX_CHANGED], removed[:MAX_REMOVED]


def _updates(fmt, pairs, head) -> str:
    said = set()
    for slug, new, old in pairs:
        live = head(fmt.page_url(slug)) if new else None
        if live is None or live.state != live_page.OK:
            continue
        if any(_shows(live, k, new[k]) for k in new):
            said.add(YES)
        elif any(_shows(live, k, old[k]) for k in old):
            said.add(NO)
    return PART if len(said) > 1 else said.pop() if said else UNKNOWN


def _told_apart(fmt, new: str | None, old: str | None) -> tuple[dict, dict]:
    """Значения, по которым на странице видно, какую версию файла она показывает. Прежнее значение осталось где-нибудь
    в новом файле (заголовок для поиска, другой абзац, та же фраза со ссылкой): страница вправе его показывать."""
    was, now_, everything = _values(fmt, old), _values(fmt, new), _letters(new or "")
    keys = [k for k in now_ if k in was and now_[k] not in was[k] and _letters(was[k]) not in everything]
    return {k: now_[k] for k in keys}, {k: was[k] for k in keys}


def _letters(text: str) -> str:
    """Одни буквы и цифры, без тегов и адресов ссылок."""
    text = re.sub(r"<[^<>]*>|\]\([^()]*\)", "", text)
    return "".join(c for c in live_page.norm_text(text) if c.isalnum())


def _removals(fmt, removed, moved) -> str:
    said = [moved(fmt.page_url(slug), None) for slug in removed]
    gone = any(s in (live_page.OK, "wrong_target") for s in said)  # страницы нет или адрес ведет на другую
    if "still_there" not in said:
        return YES if gone else UNKNOWN
    if moved(fmt.page_url(NOBODY), None) == "still_there":
        return UNKNOWN  # сайт открывает любой адрес: про удаленный это ничего не говорит
    return PART if gone else NO


def _values(fmt: RepoFormat, text: str | None) -> dict[str, str]:
    """Заголовок, описание и начало текста, нормализованные для сравнения со страницей. Значение с
    разметкой пропускаем."""
    if text is None:
        return {}
    data = text.encode("utf-8")
    keys = {name: key for name, key in fmt.fields if name in ("title", "description")}
    try:
        found = {name: field.value for name, field in read_header(data, keys).items()}
    except PageFileError:
        found = {}
    found["text"] = live_page.fragment_of(_html(fmt.read_back(data)[1]))
    return {k: v for k, raw in found.items()
            if (v := live_page.norm_text(raw)) and not MARKUP.search(v)}


def _html(body: str) -> str:
    """Старые статьи владелец писал сам: в них может быть Markdown, даже если свои статьи мы кладем в HTML."""
    if re.search(r"<p[\s>]", body):
        return body
    if too_heavy(body):  # чужой файл: разбор занял бы минуты и сотни мегабайт, сравниваем заголовок и описание
        return ""
    try:
        return mdrender.render_markdown(body)
    except Exception:  # noqa: BLE001 - чужой файл: не разобрался, сравниваем заголовок и описание
        return ""


def _shows(live: live_page.Head, key: str, value: str) -> bool:
    if key == "title":
        return value in live_page.norm_text(live.title) or value in live_page.norm_text(live.h1)
    return value in (live_page.norm_text(live.description or "") if key == "description" else live.text)
