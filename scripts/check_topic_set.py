#!/usr/bin/env python3
"""Проверка набора тем до загрузки в админку (Issue #516, решение 130; docs/CONTENT-GENERATION.md, раздел 2б).

Тред, который готовит набор тем, запускает скрипт на своем JSON и на распакованном входе (архив кнопки «Выгрузить вход
для набора тем»: content/<slug>/brief-public.md и site-pages.tsv):

    python3 -E -s <ech>/scripts/check_topic_set.py --set /tmp/topics/topics.json --input <каталог content/<slug>>

Ошибки (код выхода 1) это то, на чем сервер откажет при загрузке: формат проверяет та же функция, что
`POST /api/admin/clients/{id}/strategy-topics` (`app/echo_api/strategy.py::validate_topic_set`), brief_sha сверяется с
sha256 файла brief-public.md (сервер сверяет с текущим облачным брифом). Сверх сервера: набор треда только `source:
model`, и в запросе и активе не должно быть похожего на ПДн (тема с ПДн не выгрузится в генерацию, модуль pii).
Замечания (код выхода 0) предсказывают решение правил сервера: дубль внутри набора, близкие темы, нет актива или он
короче 10 знаков, похожая своя страница или статья (заголовки статей из каталогов месяцев входа), нет списка страниц. Решает все равно сервер при сборке стратегии, а не скрипт.

Сеть, база и модели не вызываются. Зависимость: snowballstemmer (scripts/requirements-articles.txt).
"""
import argparse
import hashlib
import json
import re
import sys
from pathlib import Path

APP = Path(__file__).resolve().parents[1] / "app"
sys.path.insert(0, str(APP))
from echo_api import pii, query_norm  # noqa: E402
from echo_api import strategy as st  # noqa: E402

ASSET_MIN = 10  # как generation_input.ASSET_MIN: короче выгрузка для генерации тему пропустит (тест сверяет)
MONTH_RE = re.compile(r"\d{4}-\d{2}")

CODES = {
    "bad_body": "неверный формат набора: разрешены только поля source, generator, brief_sha, topics",
    "bad_source": "source должен быть model (набор треда) или manual",
    "bad_value": "неверное значение поля",
    "no_topics": "в наборе нет тем",
    "too_many": "тем больше %d" % st.MAX_TOPICS,
    "too_large": "набор больше %d КБ" % (st.MAX_BYTES // 1024),
    "bad_topic": "неверная тема: разрешены только cluster, query, intent, asset, reason, demand, pages",
    "bad_intent": "намерение должно быть одним из: %s" % ", ".join(st.INTENTS),
    "required": "поле обязательно",
    "too_long": "поле длиннее допустимого",
    "bad_demand": "неверный спрос",
    "bad_pages": "pages это список до %d полных адресов страниц сайта (http или https, до %d знаков)" % (
        st.MAX_TOPIC_PAGES, st.MAX_PAGE_URL),
    "demand_from_model": "в наборе от модели спрос не принимается: число модели не проверить",
    "not_model": "набор треда пишется с source: model (manual только для набора сотрудника, флаг --manual)",
    "brief_mismatch": "brief_sha не равен sha256 файла brief-public.md входа: набор сделан не по этому брифу",
    "no_brief": "во входе нет brief-public.md",
    "pii": "в запросе или активе похоже на персональные данные",
    "bad_json": "файл не разбирается как JSON",
}


def read_pages(path: Path) -> list:
    """Свои страницы из site-pages.tsv: [(url, title, h1)]; строки-комментарии пропускаются. Нет файла: пусто."""
    if not path.is_file():
        return []
    out = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip() or line.startswith("#"):
            continue
        cols = (line.split("\t") + ["", ""])[:3]
        out.append(tuple(cols))
    return out


def read_articles(cdir: Path) -> list:
    """Свои статьи клиента: [(путь, title)] из front matter файлов каталогов месяцев content/<slug>/<ГГГГ-ММ>/*.md
    (варианты каналов не берутся: у них тот же заголовок темы). Сервер сравнивает темы и с ними (strategy._own_pages)."""
    out = []
    if not cdir.is_dir():
        return out
    for month in sorted(d for d in cdir.iterdir() if d.is_dir() and MONTH_RE.fullmatch(d.name)):
        for f in sorted(month.glob("*.md")):
            lines = f.read_text(encoding="utf-8", errors="replace").splitlines()
            if not lines or lines[0].strip() != "---":
                continue
            for line in lines[1:]:
                if line.strip() == "---":
                    break
                if line.startswith("title:"):
                    title = line[len("title:"):].strip().strip("\"'")
                    if title:
                        out.append(("%s/%s" % (month.name, f.name), title))
                    break
    return out


def _page(url: str) -> str:
    """Адрес для сравнения: без схемы, www, якоря, параметров и косой черты на конце (почти как site_pages.page_key)."""
    return re.split(r"[?#]", url.split("://", 1)[-1])[0].removeprefix("www.").rstrip("/")


def check(body_bytes: bytes, brief: bytes | None, pages: list, manual: bool = False,
          articles: list = ()) -> tuple[list, list, dict | None]:
    """(ошибки, замечания, чистый набор или None). Ошибка и замечание: (номер темы с 1 или None, поле или None, текст)."""
    if len(body_bytes) > st.MAX_BYTES * 2:  # как маршрут загрузки: тело больше 512 КБ не разбирается
        return [(None, None, CODES["too_large"])], [], None
    try:
        body = json.loads(body_bytes.decode("utf-8"))
    except (ValueError, UnicodeDecodeError, RecursionError):
        return [(None, None, CODES["bad_json"])], [], None
    try:
        clean = st.validate_topic_set(body)
    except st.TopicSetError as exc:
        n = exc.index + 1 if exc.index is not None else None
        return [(n, exc.field, CODES.get(exc.code, exc.code))], [], None
    errors, notes = [], []
    if clean["source"] != "model" and not manual:
        errors.append((None, "source", CODES["not_model"]))
    if brief is None:
        errors.append((None, "brief_sha", CODES["no_brief"]))
    elif clean["brief_sha"] != hashlib.sha256(brief).hexdigest():
        errors.append((None, "brief_sha", CODES["brief_mismatch"]))
    if not pages:  # strategy._decide: page_status none
        notes.append((None, None, "списка страниц сайта нет: сервер поставит каждой теме «нужна проверка»; сначала "
                                  "нужен запуск плана оптимизации и новый вход"))
    page_keys = []
    for url, title, h1 in pages:
        for text in (title, h1):
            stems = st.stemset(text)
            if stems:
                page_keys.append(("страницу " + url, stems))
    for path, title in articles:
        stems = st.stemset(title)
        if stems:
            page_keys.append(("статью %s «%s»" % (path, title), stems))
    known, groups = {_page(url) for url, _, _ in pages}, {}
    for t in clean["topics"]:
        for url in t.get("pages", ()):
            groups.setdefault(_page(url), set()).add(st.topic_key(t["cluster"]))
    seen, kept = {}, []
    for i, t in enumerate(clean["topics"], 1):
        found = sorted(set(pii.kinds(t["query"], names=False) + pii.kinds(t["asset"], names=False)))
        if found:
            errors.append((i, "query", "%s (%s)" % (CODES["pii"], ", ".join(found))))
        for url in t.get("pages", ()):
            if "/" not in _page(url):
                notes.append((i, "pages", "главную страницу сервер не учтет: она не про одну услугу"))
            elif _page(url) not in known:
                notes.append((i, "pages", "страницы %s нет в site-pages.tsv: ее визиты, скорее всего, не учтутся" % url))
            elif len(groups[_page(url)]) > 1:
                notes.append((i, "pages", "страница %s названа у разных кластеров: сервер ее не учтет" % url))
        key, stems = st.topic_key(t["query"]), st.stemset(t["query"])
        if not key:
            notes.append((i, "query", "в запросе нет значимых слов: сервер поставит отказ"))
            continue
        if key in seen:
            notes.append((i, "query", "повторяет тему %d (словоформа, город или «цена»): сервер оставит одну" % seen[key]))
            continue
        seen[key] = i
        near = next((n for n, s in kept if query_norm.jaccard(stems, s) >= query_norm.SIMILARITY), None)
        if near is not None:
            notes.append((i, "query", "близка к теме %d: сервер поставит «нужна проверка»" % near))
        kept.append((i, stems))
        page = next((u for u, s in page_keys if st._similar(stems, s)), None)
        if page is not None:
            notes.append((i, "query", "похожа на свою %s: сервер поставит «обновление», «нужна проверка» "
                                      "или отказ, новой статьи не будет" % page))
        if not t["asset"]:
            notes.append((i, "asset", "нет своего актива (таблица, расчет, шаблон): сервер поставит отказ"))
        elif len(t["asset"]) < ASSET_MIN:
            notes.append((i, "asset", "актив короче %d знаков: выгрузка для генерации тему пропустит" % ASSET_MIN))
    return errors, notes, clean


def _line(kind: str, item) -> str:
    n, field, text = item
    where = ", ".join(x for x in ("тема %d" % n if n else "", "поле %s" % field if field else "") if x)
    return "%s: %s%s" % (kind, text, " (%s)" % where if where else "")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Проверка набора тем до загрузки (docs/CONTENT-GENERATION.md, раздел 2б)")
    ap.add_argument("--set", required=True, type=Path, help="JSON набора тем (docs/STRATEGY.md, раздел 4)")
    ap.add_argument("--input", required=True, type=Path, help="каталог content/<slug> из архива входа")
    ap.add_argument("--manual", action="store_true", help="разрешить source: manual (набор сотрудника)")
    args = ap.parse_args(argv)
    brief_path = args.input / "brief-public.md"
    brief = brief_path.read_bytes() if brief_path.is_file() else None
    errors, notes, clean = check(args.set.read_bytes(), brief, read_pages(args.input / "site-pages.tsv"), args.manual,
                                 read_articles(args.input))
    for e in errors:
        print(_line("ошибка", e))
    for n in notes:
        print(_line("замечание", n))
    if clean is not None:
        clusters = sorted({t["cluster"] for t in clean["topics"]})
        intents = {k: sum(1 for t in clean["topics"] if t["intent"] == k) for k in st.INTENTS}
        print("тем: %d, кластеров: %d, намерения: %s" % (len(clean["topics"]), len(clusters),
                                                       ", ".join("%s %d" % kv for kv in intents.items() if kv[1])))
    print("итог: %s" % ("ошибки, набор не загружать" if errors else "можно загружать"))
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
