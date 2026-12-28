"""Обложка поста соцсети кодом (Issue #1771, docs/SOCIAL-POSTS.md, раздел 9): предмет, цвета и до пяти слов, без сети и моделей.

Автор пишет в карточке поста `cover` (предмет из scenes.json) и `cover_text` (слова; часть после `|` выделена цветом).
Сервер рисует картинку перед отправкой: файлов обложек в репозитории статей нет. Композиция и палитра берутся из ключа
статьи, поэтому повтор рисует ту же картинку, а соседние посты не выглядят одинаково.
Один модуль для сервера и для `scripts/check_articles.py` (грузит его по пути файла): импортов из `echo_api` здесь нет.
"""
import functools
import hashlib
import io
import json
import math
import re
from pathlib import Path
from xml.etree import ElementTree

from PIL import Image, ImageDraw, ImageFont

ASSETS = Path(__file__).resolve().parent.parent / "assets" / "covers"
WIDTH, HEIGHT = 1280, 720
SCALE = 2  # рисуем крупнее и уменьшаем: ровные края без сглаживания в Pillow
MAX_WORDS, MAX_TEXT = 5, 60
TEXT_BOX, MAX_LINES = (580, 560), 5
FONT_MAX, FONT_MIN = 112, 60  # мельче на телефоне в ленте не прочесть
_BAD = re.compile(r"[^0-9A-Za-zА-Яа-я ,.:?!%«»()+-]")
_BAIT = re.compile(r"(?i)\b(?:шок(?:а|е|у|ом|иру\w*|ирова\w*)?|сенсаци\w*|срочно|невероятн\w*|скандал\w*"
                   r"|не повери(?:те|шь)|вся правда|правд\w+,? котор\w+|скрывают"
                   r"|никто не (?:знает|скажет|расскажет|говорит)|секрет(?:а|е|у|ы|ов|ом|ам|ами|ах)?)\b")
_TOKEN = re.compile(r"[MLCZ]|-?\d+(?:\.\d+)?")


class CoverError(ValueError):
    """Обложку по карточке не нарисовать. Текст показывается автору."""


@functools.cache
def _book() -> dict:
    return json.loads((ASSETS / "scenes.json").read_text(encoding="utf-8"))


def scenes() -> dict[str, str]:
    """{код предмета: что нарисовано и для каких тем}."""
    return {name: s["what"] for name, s in _book()["scenes"].items()}


@functools.cache
def _font(size: int) -> ImageFont.FreeTypeFont:
    return ImageFont.truetype(str(ASSETS / "Manrope-ExtraBold.ttf"), size)


def words(text: str) -> list[str]:
    return re.findall(r"[0-9A-Za-zА-Яа-я]+(?:-[0-9A-Za-zА-Яа-я]+)*", text)


def read(meta: dict) -> str | None:
    """Поля карточки поста -> строка «предмет: слова» (она лежит в базе). Обложки нет: None. CoverError: написана неверно."""
    scene, text = (meta.get("cover") or "").strip(), " ".join((meta.get("cover_text") or "").split())
    if not scene and not text:
        return None
    if scene not in _book()["scenes"]:
        raise CoverError("cover «%s»: нужен предмет из списка: %s" % (scene[:40], ", ".join(sorted(_book()["scenes"]))))
    parts = [p.strip() for p in text.split("|")]
    if len(parts) > 2 or not all(words(p) for p in parts):
        raise CoverError("cover_text: нужны слова, знак | не больше одного и между словами")
    if len(words(text)) > MAX_WORDS or len(text) > MAX_TEXT:
        raise CoverError("cover_text: не больше %d слов и %d знаков" % (MAX_WORDS, MAX_TEXT))
    if _BAD.search(text.replace("|", " ")):
        raise CoverError("cover_text: только буквы, цифры и обычные знаки препинания")
    _layout(parts)
    return scene + ": " + " | ".join(parts)


def shown(cover: str | None) -> str | None:
    """Слова обложки одной строкой, как их прочтет человек: для карточки статьи в кабинете."""
    return cover.partition(": ")[2].replace("| ", "") if cover else None


def bait(text: str) -> str:
    """Слово-приманка на обложке или пустая строка: такие обещания Дзен показывает только подписчикам."""
    found = _BAIT.search(text)
    return found.group(0) if found else ""


def _layout(parts: list[str]) -> tuple[int, list[tuple[str, bool]]]:
    """(размер шрифта, строки с пометкой «выделена»): самый крупный шрифт, при котором слова входят в поле текста."""
    for size in range(FONT_MAX, FONT_MIN - 1, -4):
        font, lines = _font(size), []
        for i, part in enumerate(parts):
            line = ""
            for word in part.split():
                longer = (line + " " + word).strip()
                if line and font.getlength(longer) > TEXT_BOX[0]:
                    lines.append((line, i == 1))
                    longer = word
                line = longer
            lines.append((line, i == 1))
        if len(lines) <= MAX_LINES and len(lines) * size * 1.1 <= TEXT_BOX[1] \
                and all(font.getlength(line) <= TEXT_BOX[0] for line, _ in lines):
            return size, lines
    raise CoverError("cover_text: слова не помещаются крупно, возьмите короче")


# ---------- рисование: подмножество SVG, которым записан scenes.json ----------


def _apply(m, points):
    a, b, c, d, e, f = m
    return [(a * x + c * y + e, b * x + d * y + f) for x, y in points]


def _mul(m, n):
    a, b, c, d, e, f = m
    g, h, i, j, k, l = n  # noqa: E741
    return (a * g + c * h, b * g + d * h, a * i + c * j, b * i + d * j, a * k + c * l + e, b * k + d * l + f)


def _transform(text: str) -> tuple[float, ...]:
    step: tuple[float, ...]
    m: tuple[float, ...] = (1, 0, 0, 1, 0, 0)
    for name, args in re.findall(r"(\w+)\(([^)]*)\)", text or ""):
        v = [float(x) for x in args.split()]
        if name == "translate":
            step = (1, 0, 0, 1, v[0], v[1])
        elif name == "scale":
            step = (v[0], 0, 0, v[-1], 0, 0)
        elif name == "rotate":
            r = math.radians(v[0])
            step = (math.cos(r), math.sin(r), -math.sin(r), math.cos(r), 0, 0)
        else:
            raise ValueError("преобразование " + name)
        m = _mul(m, step)
    return m


def _arc(cx, cy, r, start, end, steps=16):
    return [(cx + r * math.cos(math.radians(start + (end - start) * i / steps)),
             cy + r * math.sin(math.radians(start + (end - start) * i / steps))) for i in range(steps + 1)]


def _outline(el) -> list[tuple[list, bool]]:
    """Контуры фигуры: [(точки, замкнут)]."""
    def n(name, default=0.0):
        return float(el.get(name, default))

    if el.tag == "circle":
        return [(_arc(n("cx"), n("cy"), n("r"), 0, 360, 72), True)]
    if el.tag == "rect":
        x, y, w, h, r = n("x"), n("y"), n("width"), n("height"), n("rx")
        r = min(r, w / 2, h / 2)
        if not r:
            return [([(x, y), (x + w, y), (x + w, y + h), (x, y + h)], True)]
        return [(_arc(x + w - r, y + r, r, -90, 0) + _arc(x + w - r, y + h - r, r, 0, 90)
                 + _arc(x + r, y + h - r, r, 90, 180) + _arc(x + r, y + r, r, 180, 270), True)]
    if el.tag != "path":
        raise ValueError("фигура " + el.tag)
    out: list[tuple[list, bool]] = []
    points: list[tuple[float, float]] = []
    tokens, i, cmd = _TOKEN.findall(el.get("d", "")), 0, ""
    while i < len(tokens):
        if tokens[i].isalpha():
            cmd, i = tokens[i], i + 1
            if cmd == "Z":
                out.append((points, True))
                points = []
                continue
        size = 6 if cmd == "C" else 2
        v = [float(t) for t in tokens[i:i + size]]
        i += size
        if cmd == "M":
            if points:
                out.append((points, False))
            points = [(v[0], v[1])]
        elif cmd == "L":
            points.append((v[0], v[1]))
        else:
            (x0, y0), t = points[-1], [k / 24 for k in range(1, 25)]
            points += [((1 - k) ** 3 * x0 + 3 * (1 - k) ** 2 * k * v[0] + 3 * (1 - k) * k * k * v[2] + k ** 3 * v[4],
                        (1 - k) ** 3 * y0 + 3 * (1 - k) ** 2 * k * v[1] + 3 * (1 - k) * k * k * v[3] + k ** 3 * v[5])
                       for k in t]
    if points:
        out.append((points, False))
    return out


def _paint(image: Image.Image, el, m, colors: dict) -> None:
    m = _mul(m, _transform(el.get("transform", "")))
    if el.tag in ("g", "svg"):
        for child in el:
            _paint(image, child, m, colors)
        return
    if el.get("opacity"):  # полупрозрачная тень: свой слой, маска силуэта
        mask = Image.new("L", image.size, 0)
        _shape(ImageDraw.Draw(mask), el, m, lambda c: round(255 * float(el.get("opacity"))))
        image.paste(Image.new("RGB", image.size, colors[el.get("fill")[1:-1]]), mask=mask)
        return
    _shape(ImageDraw.Draw(image), el, m, lambda c: colors[c[1:-1]])


def _shape(draw, el, m, color) -> None:
    fill, stroke = el.get("fill"), el.get("stroke")
    for points, closed in _outline(el):
        points = _apply(m, points)
        if fill and fill != "none" and len(points) > 2:
            draw.polygon(points, fill=color(fill))
        if stroke:
            width = float(el.get("stroke-width", 1)) * math.hypot(m[0], m[1])
            line = points + points[:1] if closed else points
            draw.line(line, fill=color(stroke), width=round(width), joint="curve")
            r = width / 2
            for x, y in ([] if closed else (line[0], line[-1])):
                draw.ellipse((x - r, y - r, x + r, y + r), fill=color(stroke))


def _backdrop(draw, kind: int, right: bool, color: str) -> None:
    """Подложка под предмет: круг, косая половина или широкая полоса снизу."""
    s = SCALE
    if kind == 0:
        x = 935 if right else 345
        draw.ellipse(((x - 400) * s, (380 - 400) * s, (x + 400) * s, (380 + 400) * s), fill=color)
    elif kind == 1:
        points = [(690, 0), (1280, 0), (1280, 720), (590, 720)] if right else [(0, 0), (690, 0), (590, 720), (0, 720)]
        draw.polygon([(x * s, y * s) for x, y in points], fill=color)
    else:
        draw.rectangle((0, 470 * s, WIDTH * s, HEIGHT * s), fill=color)


def look(key: str) -> tuple[str, bool, int]:
    """(палитра, предмет справа, подложка) по ключу статьи."""
    n = int.from_bytes(hashlib.sha256(key.encode("utf-8")).digest()[:6], "big")
    names = sorted(_book()["palettes"])
    return names[n % len(names)], bool(n // 7 % 2), n // 31 % 3


def render(cover: str, key: str) -> bytes:
    """PNG 1280x720 по строке read(). key: ключ статьи, от него зависят цвета и композиция."""
    scene, _, text = cover.partition(": ")
    book, (palette, right, kind) = _book(), look(key)
    colors = {**book["common"], **book["palettes"][palette]}
    s = SCALE
    image = Image.new("RGB", (WIDTH * s, HEIGHT * s), colors["bg"])
    _backdrop(ImageDraw.Draw(image), kind, right, colors["bg2"])
    root = ElementTree.fromstring("<svg>" + "".join(book["scenes"][scene]["svg"]) + "</svg>")  # свой файл
    _paint(image, root, (s, 0, 0, s, (650 if right else 40) * s, 70 * s), colors)
    size, lines = _layout([p.strip() for p in text.split("|")])
    draw, step = ImageDraw.Draw(image), size * 1.1
    x, y = (56 if right else 676) * s, (HEIGHT - step * len(lines)) / 2 * s
    for i, (line, bright) in enumerate(lines):
        draw.text((x, y + (i + 0.5) * step * s), line, font=_font(size * s), anchor="lm",
                  fill=colors["accent" if bright else "ink"])
    out = io.BytesIO()
    image.resize((WIDTH, HEIGHT), Image.Resampling.LANCZOS).save(out, "PNG")
    return out.getvalue()
