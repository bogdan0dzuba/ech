#!/usr/bin/env python3
"""Разбор свежих чужих материалов раз в месяц (Issue #1772, docs/TOPIC-RESEARCH.md; docs/CONTENT-QUEUE-RUN.md, research).

    python3 -E -s <ech>/scripts/check_research.py check --dir <content/slug> --file research/<ГГГГ-ММ>.json
    python3 -E -s <ech>/scripts/check_research.py show  --dir <content/slug>

check: код 0, если файл можно слить. Проверяется то, что видно без сети: схема, площадка по адресу, дата не старше
FRESH_DAYS дней и строка, где она видна, число просмотров только вместе со строкой выдачи, где оно стоит, углы своими
словами: без чисел, адресов и чужого заголовка, ссылки углов на записи свежего замера ниши (scripts/niche_reach.py).
Верно ли прочитана выдача, скрипт не знает. Замечания: «место: код», текстов в выводе нет.
show: углы последнего разбора для автора тем и постов, самые подтвержденные просмотрами первыми, и готовая отметка для
поля reason. Чужих заголовков и адресов в выводе нет: автору они не нужны.
Сеть, база и модели не вызываются. Зависимость: snowballstemmer (scripts/requirements-articles.txt).
"""
import argparse
import json
import re
import sys
import unicodedata
from collections import Counter
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from urllib.parse import urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))
from echo_api import pii  # noqa: E402
from echo_api import topic_research as tr  # noqa: E402

import niche_reach as nr  # noqa: E402
import topic_value as tv  # noqa: E402
import wordstat_keys as wk  # noqa: E402

FOLDER = "research"
FILE_RE = re.compile(r"research/(20\d\d-(?:0[1-9]|1[0-2]))\.json")
HOSTS = {"dzen.ru": "dzen", "t.me": "telegram", "vc.ru": "vc"}
APPROACHES = ("сравнение", "цена", "ошибка", "опыт", "инструкция", "вопрос")
NO_VIEWS = "нет данных"
FRESH_DAYS = 180  # поиск показывает немного совсем новых страниц, а старше полугода материал уже не «свежий»
USE_DAYS = 62  # разбор старше двух месяцев авторам не отдается
MAX_MATERIALS, MAX_ANGLES = 15, 15
MIN_MATERIALS, MIN_ANGLES = 10, 5  # меньше допустимо: нашлось сколько нашлось
PER_ANGLE = 3  # тем с отметкой одного угла: угол это один вопрос, а отметка поднимает тему в плане статей
MAX_TEXT = 200
MAX_BYTES = 64 * 1024
FILE_KEYS = {"schema", "date", "generator", "materials", "angles"}  # схема 2 еще с reach: имя снимка замера ниши или null
MATERIAL_KEYS = {"url", "platform", "date", "date_seen", "title", "approach", "views", "views_seen", "gap"}
ANGLE_KEYS = {"question", "approach", "gap", "from", "query", "reach"}
MARKED = re.compile(r"Разбор\s*20\d\d")  # автор хотел поставить отметку: дальше она обязана быть верной
# числа, которые фактом не бывают: год, номер закона, часть названия («1С», «Битрикс24»), «24/7»
_PLAIN = re.compile(r"\b(?:20\d\d(?= год)|\d{1,3}-ФЗ|24/7|1С|[23]D|B2[BC]|[A-Za-zА-Яа-яЁё]{3,}\d{1,3})\b", re.I)
_LINK = re.compile(r"@|://|\b[\w-]+\.(?!js\b)(?:[a-z]{2,}|рф)\b", re.I)
_NUMBER = r"(\d+(?:[ \u00a0\u202f]\d{3})+|\d+(?:[.,]\d+)?)\s*(тыс|к\b|k\b|млн|m\b)?\.?"
_VIEWS = r"(?:просмотр|прочтени|показ|view|👁)"
_SEEN = re.compile(rf"{_NUMBER}\s*{_VIEWS}|{_VIEWS}\w*\W{{0,3}}{_NUMBER}", re.I)


def _load(path: Path) -> dict:
    """Тело файла; нет файла или он не того вида: ValueError."""
    if path.is_symlink() or not path.is_file() or path.stat().st_size > MAX_BYTES:
        raise ValueError("нет файла")
    body = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(body, dict) or type(body.get("schema")) is not int or not isinstance(body.get("generator"), str) \
            or set(body) != {1: FILE_KEYS, 2: FILE_KEYS | {"reach"}}.get(body["schema"]) \
            or not all(isinstance(body[k], list) and all(isinstance(x, dict) for x in body[k]) for k in ("materials", "angles")):
        raise ValueError("не та схема")
    return body


def files(cdir: Path) -> list:
    """Файлы разбора клиента, свежий первым."""
    folder = cdir / FOLDER
    if folder.is_symlink() or not folder.is_dir():
        return []
    return sorted((p for p in folder.iterdir() if FILE_RE.fullmatch(f"{FOLDER}/{p.name}")), reverse=True)


def titles(cdir: Path) -> list:
    """Чужие заголовки всех разборов и первые строки записей из замеров ниши. Испорченный файл пропускается: о нем
    скажет check."""
    out = nr.titles(cdir)
    for path in files(cdir):
        try:
            out += [m["title"] for m in _load(path)["materials"] if isinstance(m.get("title"), str)]
        except (ValueError, OSError, RecursionError):
            continue
    return out


def latest(cdir: Path, today: date) -> tuple | None:
    """(месяц, тело) последнего разбора с углами, если он еще свежий. Пустой («не нашли») и испорченный пропускаются."""
    for path in files(cdir):
        try:
            body = _load(path)
            if body["angles"] and today - date.fromisoformat(body["date"]) <= timedelta(days=USE_DAYS):
                return path.stem, body
        except (ValueError, TypeError, OSError, RecursionError):
            continue
    return None


def _day(raw) -> date | None:
    try:
        return date.fromisoformat(raw)
    except (TypeError, ValueError):
        return None


def _fresh(raw, day: date) -> bool:
    """Дата материала, до дня или до месяца («2026-12»: выдача часто пишет «28 дней назад»), не старше FRESH_DAYS."""
    if isinstance(raw, str) and re.fullmatch(r"20\d\d-\d\d", raw):
        first = _day(raw + "-01")
        return first is not None and first <= day and first + timedelta(days=30) >= day - timedelta(days=FRESH_DAYS)
    seen = _day(raw)
    return seen is not None and day - timedelta(days=FRESH_DAYS) <= seen <= day


def _platform(url) -> str | None:
    try:
        parts = urlsplit(url)
        return HOSTS.get(parts.hostname.removeprefix("www.")) if parts.scheme == "https" and parts.path.strip("/") else None
    except (AttributeError, TypeError, ValueError):
        return None


def _seen(views: int, line: str) -> bool:
    """Число просмотров стоит в строке выдачи: «12 тыс. просмотров», «12 345 просмотров», «Просмотры: 1,2K»."""
    for a, a_unit, b, b_unit in _SEEN.findall(line):
        raw, unit = (a, a_unit) if a else (b, b_unit)
        scale = {"т": 1000, "к": 1000, "k": 1000, "м": 10**6, "m": 10**6}.get(unit[:1].lower(), 1)
        if round(float(re.sub(r"\s", "", raw).replace(",", ".")) * scale) == views:
            return True
    return False


def _text(value) -> str | None:
    """Код ошибки текста или None."""
    if not isinstance(value, str) or not value.strip():
        return "empty_text"
    if len(value) > MAX_TEXT or any(unicodedata.category(ch) in ("Cc", "Cs") for ch in value):
        return "bad_text"
    return "pii" if pii.kinds(value, names=False) else None


def _own(value, foreign: list) -> str | None:
    """Наш текст: к общим правилам еще без чисел (это чужие факты), адресов и чужого заголовка."""
    if code := _text(value):
        return code
    if re.search(r"\d", _PLAIN.sub("", value)):
        return "foreign_number"
    if _LINK.search(value):
        return "foreign_link"
    return "foreign_title" if tr.copied(value, foreign) else None


def _material(m: dict, day: date, foreign: list) -> str | None:
    if set(m) != MATERIAL_KEYS:
        return "bad_fields"
    if _platform(m["url"]) is None or _platform(m["url"]) != m["platform"]:
        return "bad_platform"
    if not _fresh(m["date"], day):
        return "not_fresh"
    if _text(m["date_seen"]):
        return "date_without_source"
    if m["approach"] not in APPROACHES:
        return "bad_approach"
    if m["views"] == NO_VIEWS:
        if m["views_seen"] is not None:
            return "bad_views"
    elif type(m["views"]) is not int or _text(m["views_seen"]) or not _seen(m["views"], m["views_seen"]):
        return "views_without_source"
    return _text(m["title"]) or _own(m["gap"], foreign)


def _numbers(value, count: int) -> bool:
    return isinstance(value, list) and all(type(n) is int and 1 <= n <= count for n in value) and len(set(value)) == len(value)


def _angle(a: dict, materials: int, posts: int, foreign: list) -> str | None:
    if set(a) != ANGLE_KEYS:
        return "bad_fields"
    if a["approach"] not in APPROACHES:
        return "bad_approach"
    if not _numbers(a["from"], materials) or not _numbers(a["reach"], posts) or not a["from"] + a["reach"]:
        return "bad_source"
    # фраза уходит в Вордстат как есть: одна строка его вида
    if _text(a["query"]) or wk.parse_seeds(a["query"])[2] or tr.copied(a["query"], foreign):
        return "bad_query"
    return _own(a["question"], foreign) or _own(a["gap"], foreign)


def check(cdir: Path, rel: str, today: date | None = None) -> list:
    """Замечания [(место, код)]."""
    today = today or datetime.now(UTC).date()
    m = FILE_RE.fullmatch(rel)
    if not m:
        return [(rel, "bad_name")]
    try:
        body = _load(cdir / rel)
    except (ValueError, OSError, RecursionError):
        return [(rel, "bad_json")]
    day = _day(body["date"])
    if day is None or not today - timedelta(days=2) <= day <= today + timedelta(days=1) or body["date"][:7] != m.group(1):
        return [(rel, "bad_date")]
    if body["schema"] != 2:
        return [(rel, "old_schema")]
    snapshot = nr.latest(cdir, day)
    if body["reach"] != (snapshot[0] if snapshot else None):
        return [(rel, "bad_reach")]  # свежий замер есть, а разбор его не видел, или наоборот
    posts = snapshot[1]["posts"] if snapshot else []
    materials, angles = body["materials"], body["angles"]
    if len(materials) > MAX_MATERIALS or len(angles) > MAX_ANGLES or materials and not angles:
        return [(rel, "bad_count")]  # «не нашли» это оба списка пустые
    foreign = [x["title"] for x in materials if isinstance(x.get("title"), str)] + [p["title"] for p in posts]
    bad = [(f"материал {i}", code) for i, x in enumerate(materials, 1) if (code := _material(x, day, foreign))]
    # у Telegram в выдаче страница канала, а не поста: один адрес с разными заголовками это разные материалы
    keys = [(str(x.get("url")).split("?")[0].rstrip("/"), x.get("title")) for x in materials]
    bad += [(f"материал {i}", "repeated") for i, k in enumerate(keys, 1) if k in keys[:i - 1]]
    return bad + [(f"угол {i}", code) for i, a in enumerate(angles, 1) if (code := _angle(a, len(materials), len(posts), foreign))]


def made(month: str, materials: int, angle: int, channels: int = 0, times: int = 0) -> str:
    """Отметка темы, которую понимают tr.mark и tr.reach."""
    word = {1: "", 2: "а", 3: "а", 4: "а"}.get(materials % 10 if materials // 10 != 1 else 0, "ов")
    more = ", каналов %d, до %d %s больше обычного" % (
        channels, times, "раза" if times % 10 == 1 and times % 100 != 11 else "раз") if channels else ""
    return "Разбор %s (%d материал%s, угол %d%s): " % (month, materials, word, angle, more)


def marks(cdir: Path, month: str, body: dict) -> list:
    """Отметка каждого угла: сколько чужих материалов и записей посмотрели, а если на вопрос указали записи замера, еще в
    скольких каналах и до скольких раз больше обычного они набрали. Снимка уже нет: отметка без этих чисел."""
    posts = nr.posts(cdir, body.get("reach"))
    reach = [a["reach"] if _numbers(a.get("reach"), len(posts)) else [] for a in body["angles"]]
    seen = len(body["materials"]) + len({n for numbers in reach for n in numbers})
    out = []
    for i, numbers in enumerate(reach, 1):
        mine = [posts[n - 1] for n in numbers]
        out.append(made(month, seen, i, len({(p["platform"], p["name"]) for p in mine}), max((p["times"] for p in mine), default=0)))
    return out


def check_topics(cdir: Path, topics: list, today: date | None = None, asked=lambda query: False) -> tuple[list, list]:
    """(ошибки, замечания) набора тем против разбора: [(номер темы или None, поле или None, текст)]. asked(запрос): так
    ищут люди (запрос есть в снимке Вордстата), совпадение с чужим заголовком тогда ничего не значит."""
    errors, notes = [], []
    foreign = titles(cdir)
    fresh = latest(cdir, today or datetime.now(UTC).date())
    month, body = fresh if fresh else (None, {"materials": [], "angles": []})
    known = [(tr.mark(m), tr.reach(m)) for m in marks(cdir, month, body)]
    taken: Counter = Counter()
    for i, t in enumerate(topics, 1):
        for name in ("query", "asset"):
            if name == "query" and asked(t["query"]):
                continue
            # источник и слова брифа в начале asset разбавили бы чужой заголовок: сравниваем то, что после них
            if tr.copied(tv.split(t[name])[2] if name == "asset" else t[name], foreign, t["query"] if name == "asset" else ""):
                errors.append((i, name, "повторяет заголовок чужого материала из разбора: сказать своими словами"))
        if MARKED.match(t["reason"]):
            mark = tr.mark(t["reason"])
            if (mark, tr.reach(t["reason"])) not in known:
                errors.append((i, "reason", "отметка разбора не та: взять строку mark своего угла из check_research.py show"))
                continue
            taken[mark] += 1
            if taken[mark] > PER_ANGLE:
                errors.append((i, "reason", f"отметка этого угла уже стоит у {PER_ANGLE} тем: угол это один вопрос, здесь ее убрать"))
    if body["angles"] and not taken:
        notes.append((None, None, "есть свежий разбор материалов, а ни одной темы из него нет"))
    return errors, notes


def show(cdir: Path, today: date) -> dict:
    fresh = latest(cdir, today)
    if fresh is None:
        return {"month": None, "materials": 0, "angles": []}
    month, body = fresh
    found = [{"mark": mark, **{k: a.get(k) for k in ("question", "approach", "gap", "query")}}
             for mark, a in zip(marks(cdir, month, body), body["angles"])]
    return {"month": month, "materials": len(body["materials"]),
            "angles": sorted(found, key=lambda a: tr.reach(a["mark"]) or (0, 0), reverse=True)}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("command", choices=("check", "show"))
    ap.add_argument("--dir", required=True, type=Path, help="папка клиента content/<slug>")
    ap.add_argument("--file", default="")
    a = ap.parse_args(argv)
    if a.command == "show":
        print(json.dumps(show(a.dir, datetime.now(UTC).date()), ensure_ascii=False, indent=1))
        return 0
    bad = check(a.dir, a.file)
    for where, code in bad:
        print("%s: %s" % (where, code))
    if not bad:
        body = _load(a.dir / a.file)
        found, angles = len(body["materials"]), len(body["angles"])
        few = " (меньше обычного)" if found < MIN_MATERIALS or angles < MIN_ANGLES else ""
        print("материалов: %d, углов: %d, из них с записями замера: %d%s" % (
            found, angles, sum(bool(a["reach"]) for a in body["angles"]), few))
    print("замечаний: %d" % len(bad))
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
