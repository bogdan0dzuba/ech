#!/usr/bin/env python3
"""Разбор свежих чужих материалов раз в месяц (Issue #1772, docs/TOPIC-RESEARCH.md; docs/CONTENT-QUEUE-RUN.md, research).

    python3 -E -s <ech>/scripts/check_research.py check --dir <content/slug> --file research/<ГГГГ-ММ>.json
    python3 -E -s <ech>/scripts/check_research.py show  --dir <content/slug>

check: код 0, если файл можно слить. Проверяется то, что видно без сети: схема, площадка по адресу, дата не старше
FRESH_DAYS дней, число просмотров только вместе со строкой выдачи, где оно стоит, углы своими словами: без чисел, адресов
и чужого заголовка. Верно ли прочитана выдача, скрипт не знает. Замечания: «место: код», текстов в выводе нет.
show: углы последнего разбора для автора тем и постов. Чужих заголовков и адресов в выводе нет: автору они не нужны.
Сеть, база и модели не вызываются. Зависимость: snowballstemmer (scripts/requirements-articles.txt).
"""
import argparse
import json
import re
import sys
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from urllib.parse import urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))
from echo_api import pii  # noqa: E402
from echo_api import topic_research as tr  # noqa: E402

FOLDER = "research"
FILE_RE = re.compile(r"research/(20\d\d-(?:0[1-9]|1[0-2]))\.json")
HOSTS = {"dzen.ru": "dzen", "t.me": "telegram", "vc.ru": "vc"}
APPROACHES = ("сравнение", "цена", "ошибка", "опыт", "инструкция", "вопрос")
NO_VIEWS = "нет данных"
FRESH_DAYS = 180  # поиск показывает немного совсем новых страниц, а старше полугода материал уже не «свежий»
USE_DAYS = 62  # разбор старше двух месяцев авторам не отдается
MAX_MATERIALS, MAX_ANGLES = 15, 8
MIN_MATERIALS, MIN_ANGLES = 10, 5  # меньше допустимо: нашлось сколько нашлось
MAX_TEXT = 200
MAX_BYTES = 64 * 1024
FILE_KEYS = {"schema", "date", "generator", "materials", "angles"}
MATERIAL_KEYS = {"url", "platform", "date", "title", "approach", "views", "views_seen", "gap"}
ANGLE_KEYS = {"question", "approach", "gap", "from"}
_YEAR = re.compile(r"\b20\d\d\b")
_NUMBER = re.compile(r"(\d+(?:[ \u00a0\u202f]\d{3})+|\d+(?:[.,]\d+)?)\s*(тыс|к\b|k\b|млн|m\b)?", re.I)


def _load(path: Path) -> dict:
    """Тело файла; нет файла или он не того вида: ValueError."""
    if path.is_symlink() or not path.is_file() or path.stat().st_size > MAX_BYTES:
        raise ValueError("нет файла")
    body = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(body, dict) or set(body) != FILE_KEYS or body["schema"] != 1 or not isinstance(body["generator"], str) \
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
    """Чужие заголовки всех разборов. Испорченный файл пропускается: о нем скажет check."""
    out = []
    for path in files(cdir):
        try:
            out += [m["title"] for m in _load(path)["materials"] if isinstance(m.get("title"), str)]
        except (ValueError, OSError, RecursionError):
            continue
    return out


def latest(cdir: Path, today: date) -> tuple | None:
    """(месяц, тело) последнего разбора, если он еще свежий."""
    for path in files(cdir)[:1]:
        try:
            body = _load(path)
            if today - date.fromisoformat(body["date"]) <= timedelta(days=USE_DAYS):
                return path.stem, body
        except (ValueError, TypeError, OSError, RecursionError):
            return None
    return None


def _day(raw) -> date | None:
    try:
        return date.fromisoformat(raw)
    except (TypeError, ValueError):
        return None


def _platform(url) -> str | None:
    try:
        parts = urlsplit(url)
        return HOSTS.get((parts.hostname or "").removeprefix("www.")) if parts.scheme == "https" and parts.path.strip("/") else None
    except (AttributeError, TypeError, ValueError):
        return None


def _seen(views: int, line: str) -> bool:
    """Число просмотров стоит в строке выдачи: «12 тыс. просмотров», «12 345», «1,2K»."""
    for raw, unit in _NUMBER.findall(line):
        scale = {"т": 1000, "к": 1000, "k": 1000, "м": 10**6, "m": 10**6}.get(unit[:1].lower(), 1)
        if round(float(re.sub(r"\s", "", raw).replace(",", ".")) * scale) == views:
            return True
    return False


def _text(value) -> str | None:
    """Код ошибки текста или None."""
    if not isinstance(value, str) or not value.strip():
        return "empty_text"
    if len(value) > MAX_TEXT or any(ord(ch) < 32 for ch in value):
        return "bad_text"
    return "pii" if pii.kinds(value, names=False) else None


def _own(value, foreign: list) -> str | None:
    """Наш текст: к общим правилам еще без чисел (это чужие факты), адресов и чужого заголовка."""
    if code := _text(value):
        return code
    if re.search(r"\d", _YEAR.sub("", value)):
        return "foreign_number"
    if re.search(r"https?:|www\.|\bt\.me\b", value, re.I):
        return "foreign_link"
    return "foreign_title" if tr.copied(value, foreign) else None


def _material(m: dict, day: date, foreign: list) -> str | None:
    if set(m) != MATERIAL_KEYS:
        return "bad_fields"
    if _platform(m["url"]) is None or _platform(m["url"]) != m["platform"]:
        return "bad_platform"
    seen = _day(m["date"])
    if seen is None or not day - timedelta(days=FRESH_DAYS) <= seen <= day:
        return "not_fresh"
    if m["approach"] not in APPROACHES:
        return "bad_approach"
    if m["views"] == NO_VIEWS:
        if m["views_seen"] is not None:
            return "bad_views"
    elif type(m["views"]) is not int or m["views"] < 0 or _text(m["views_seen"]) or not _seen(m["views"], m["views_seen"]):
        return "views_without_source"
    return _text(m["title"]) or _own(m["gap"], foreign)


def _angle(a: dict, count: int, foreign: list) -> str | None:
    if set(a) != ANGLE_KEYS:
        return "bad_fields"
    if a["approach"] not in APPROACHES:
        return "bad_approach"
    source = a["from"]
    if not isinstance(source, list) or not source or not all(type(n) is int and 1 <= n <= count for n in source):
        return "bad_source"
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
    materials, angles = body["materials"], body["angles"]
    if len(materials) > MAX_MATERIALS or len(angles) > MAX_ANGLES or bool(materials) != bool(angles):
        return [(rel, "bad_count")]  # «не нашли» это оба списка пустые
    foreign = [x["title"] for x in materials if isinstance(x.get("title"), str)]
    bad = [(f"материал {i}", code) for i, x in enumerate(materials, 1) if (code := _material(x, day, foreign))]
    urls = [str(x.get("url")).split("?")[0].rstrip("/") for x in materials]
    bad += [(f"материал {i}", "repeated") for i, u in enumerate(urls, 1) if u in urls[:i - 1]]
    return bad + [(f"угол {i}", code) for i, a in enumerate(angles, 1) if (code := _angle(a, len(materials), foreign))]


def check_topics(cdir: Path, topics: list, today: date | None = None) -> tuple[list, list]:
    """(ошибки, замечания) набора тем против разбора: [(номер темы или None, поле или None, текст)]."""
    errors, notes = [], []
    foreign = titles(cdir)
    fresh = latest(cdir, today or datetime.now(UTC).date())
    month, body = fresh if fresh else (None, {"materials": [], "angles": []})
    marked = 0
    for i, t in enumerate(topics, 1):
        for name in ("query", "asset"):
            if tr.copied(t[name], foreign):
                errors.append((i, name, "повторяет заголовок чужого материала из разбора: сказать своими словами"))
        if t["reason"].startswith("Разбор"):
            got = tr.mark(t["reason"])
            if got is None or got[:2] != (month, len(body["materials"])) or not 1 <= got[2] <= len(body["angles"]):
                errors.append((i, "reason", "отметка разбора не та: нужно «Разбор ГГГГ-ММ (N материалов, угол K): ...» "
                                            "по последнему файлу research/"))
            else:
                marked += 1
    if body["angles"] and not marked:
        notes.append((None, None, "есть свежий разбор материалов, а ни одной темы из него нет"))
    return errors, notes


def show(cdir: Path, today: date) -> dict:
    fresh = latest(cdir, today)
    if fresh is None:
        return {"month": None, "materials": 0, "angles": []}
    month, body = fresh
    return {"month": month, "materials": len(body["materials"]),
            "angles": [{"n": i, **{k: a.get(k) for k in ("question", "approach", "gap")}} for i, a in enumerate(body["angles"], 1)]}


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
        print("материалов: %d, углов: %d%s" % (found, angles, few))
    print("замечаний: %d" % len(bad))
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
