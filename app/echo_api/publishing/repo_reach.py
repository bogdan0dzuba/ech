"""Дойдет ли правка страницы до сайта клиента (Issue #1584, docs/SITE-REPO.md, раздел 3б). Только чтение: GitHub и
живые страницы. У Лиды в основной ветке не было исходников старых статей, а выкладка умела только добавлять страницы.

- sources: у каждой ли страницы карты сайта из раздела статей есть файл в основной ветке. yes, part, no (нет больше чем
  у половины), unknown;
- match: заголовок файла виден на странице, выборка SAMPLES;
- updates: файл меняли раньше SETTLED назад; страница показывает новый текст (yes) или прежний (no);
- removals: файл удалили раньше SETTLED назад; адрес закрыт или переадресует (yes) или страница открыта (no).
unknown это честный ответ: в истории нет такого изменения или сайт не ответил. Первую правку тогда проверяют на сайте.

Тексты сравниваются на месте: в итоге только состояния и числа. Тексты статей и история коммитов читаются только при
`texts` (владелец разрешил правку или объединение страниц); sources обходится списком файлов. Сначала все чтения GitHub,
потом сайт: медленный сайт не съедает срок GitHub.
"""
from collections.abc import Collection
from datetime import datetime, timedelta
from urllib.parse import quote

from . import live_page
from .github_repo import GitHubClient, _slug_ok
from .page_file import PageFileError
from .page_file import read as read_header
from .repo_detect import MAX_TREE, DetectError, _get, _text
from .repo_format import NEIGHBORS, RepoFormat

SETTLED = timedelta(days=3)  # свежее изменение сайт мог еще не собрать
SAMPLES = 5
MAX_COMMITS = 30  # коммитов каталога статей читаем подробно
MAX_CHANGED, MAX_REMOVED = 3, 3
MAX_PAGES = 5  # страниц истории ветки, чтобы найти ее вершину SETTLED назад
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
    if pages is not None and whole:
        missing = [s for s in pages if s not in files]
        out["pages"], out["missing"] = len(pages), len(missing)
        if pages:
            out["sources"] = YES if not missing else NO if 2 * len(missing) > len(pages) else PART
    if not texts:
        return out
    titles = _titles(client, fmt, branch, files, pages)
    settled = _settled(client, branch, now)
    changed, removed = _history(client, fmt, settled, blobs, files) if settled is not None else ([], [])
    pairs = [(slug, _values(fmt, _text(client, path, branch)), _values(fmt, _text(client, path, parent)))
             for slug, path, parent in changed]
    # дальше только сайт
    out["match"] = _match(fmt, titles, head)
    out["updates"] = _updates(fmt, pairs, head)
    if whole:
        out["removals"] = _removals(fmt, removed, moved)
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


def _settled(client, branch, now) -> str | None:
    """Коммит, на котором основная ветка стояла SETTLED назад: идем от вершины по первым родителям. Дате самих коммитов
    верить нельзя: ветку недельной давности могли слить час назад, и сайт ее еще не собрал. None: не нашли."""
    seen: dict[str, dict] = {}
    at = None
    for page in range(1, MAX_PAGES + 1):
        r = _get(client, "/commits", {"sha": branch, "per_page": "100", "page": str(page)})
        items = r.data if r.status == 200 and isinstance(r.data, list) else []
        seen.update((c["sha"], c) for c in items if isinstance(c, dict) and isinstance(c.get("sha"), str))
        at = at or (items[0].get("sha") if items and isinstance(items[0], dict) else None)
        while at in seen:
            try:
                when = datetime.fromisoformat(seen[at]["commit"]["committer"]["date"])
                if when <= now - SETTLED:
                    return at
                at = seen[at]["parents"][0]["sha"]
            except (KeyError, IndexError, TypeError, ValueError):
                return None  # история кончилась или ответ непонятный
        if len(items) < 100:
            return None
    return None


def _history(client, fmt, settled, blobs, files) -> tuple[list, list]:
    """Изменения статей, которые были в основной ветке SETTLED назад: [(slug, путь, коммит до правки)] и имена удаленных
    статей."""
    r = _get(client, "/commits", {"sha": settled, "path": fmt.dir, "per_page": str(MAX_COMMITS)})
    changed: dict[str, tuple] = {}
    removed: list[str] = []
    for item in (r.data if r.status == 200 and isinstance(r.data, list) else [])[:MAX_COMMITS]:
        if len(changed) >= MAX_CHANGED and len(removed) >= MAX_REMOVED:
            break
        one = _get(client, "/commits/" + quote(str(item.get("sha")), safe=""))
        if one.status != 200 or not isinstance(one.data, dict):
            continue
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
            if slug and slug not in files and slug not in removed:
                removed.append(slug)
    return [(slug, *rest) for slug, rest in changed.items()][:MAX_CHANGED], removed[:MAX_REMOVED]


def _updates(fmt, pairs, head) -> str:
    old_shown = False
    for slug, new, old in pairs:
        # одно значение внутри другого: по странице не понять, какое из них она показывает
        keys = [k for k in new if k in old and new[k] not in old[k] and old[k] not in new[k]]
        live = head(fmt.page_url(slug)) if keys else None
        if live is None or live.state != live_page.OK:
            continue
        if any(_shows(live, k, new[k]) for k in keys):
            return YES
        old_shown = old_shown or any(_shows(live, k, old[k]) for k in keys)
    return NO if old_shown else UNKNOWN


def _removals(fmt, removed, moved) -> str:
    said = [moved(fmt.page_url(slug), None) for slug in removed]
    if any(s in (live_page.OK, "wrong_target") for s in said):
        return YES  # страницы нет или адрес ведет на другую
    return NO if "still_there" in said else UNKNOWN


def _values(fmt: RepoFormat, text: str | None) -> dict[str, str]:
    """Заголовок, описание и начало текста, нормализованные для сравнения со страницей."""
    if text is None:
        return {}
    data = text.encode("utf-8")
    keys = {name: key for name, key in fmt.fields if name in ("title", "description")}
    try:
        found = {name: field.value for name, field in read_header(data, keys).items()}
    except PageFileError:
        found = {}
    found["text"] = live_page.fragment_of(fmt.body_html(fmt.read_back(data)[1]))
    return {k: v for k, raw in found.items() if (v := live_page.norm_text(raw))}


def _shows(live: live_page.Head, key: str, value: str) -> bool:
    if key == "title":
        return value in live_page.norm_text(live.title) or value in live_page.norm_text(live.h1)
    return value in (live_page.norm_text(live.description or "") if key == "description" else live.text)
