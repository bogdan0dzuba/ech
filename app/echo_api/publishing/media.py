"""Картинки статьи: файлы рядом со статьей, проверка, ссылки в тексте, хеш версии (Issue #806, docs/ARTICLE-MEDIA.md).

Один модуль для сервера (импорт `importer.parse_article`) и для CI статей (`scripts/check_articles.py` грузит его по пути
файла, поэтому здесь нет импортов из `echo_api`: только стандартная библиотека, Pillow и markdown-it-py).

Правила (контракт Issue #806, разделы 1-3):
- после конца картинки в файле только нули: вторая картинка или запись (и ее координаты) не принимаются;
- каталог `<stem>.media/` рядом с `<stem>.md`; имена `[a-z0-9][a-z0-9-]{0,59}\\.(webp|jpg|jpeg|png)`; до 10 файлов, каждый до
  1 МБ, всего до 5 МБ; ширина 600-4000, высота до 4000; формат по заголовку совпадает с расширением; без анимации; без
  GPS в EXIF; ссылки и вложенные каталоги не принимаются. Байты не перекодируются: хеш и согласование относятся к тем же
  байтам, что уходят на площадку.
- в тексте: `![alt](<stem>.media/<имя>)`, alt 5-200 знаков без `<`, `>`, `[`, `]`, не равен имени файла; внешние картинки
  запрещены; обложка: `cover` и `cover_alt` в front matter; каждый файл каталога упомянут в тексте или как обложка.
- хеш версии: без картинок sha256 файла статьи (как раньше); с картинками sha256 строки `<sha256 файла>\\n` и строк
  `<имя> <sha256 файла>\\n` по порядку имен (замена картинки это новая версия и новое согласование).
Тексты ошибок короткие, без содержимого файлов.
"""
import hashlib
import html as htmllib
import io
import os
import re
import stat
import unicodedata
import zlib
from dataclasses import dataclass, field
from pathlib import Path

from markdown_it import MarkdownIt
from PIL import Image, ImageOps

NAME_RE = re.compile(r"[a-z0-9][a-z0-9-]{0,59}\.(?:webp|jpg|jpeg|png)")
EXT_FORMAT = {"webp": "WEBP", "jpg": "JPEG", "jpeg": "JPEG", "png": "PNG"}
FORMAT_MIME = {"WEBP": "image/webp", "JPEG": "image/jpeg", "PNG": "image/png"}
MAX_FILES = 10
MAX_FILE = 1_000_000
MAX_TOTAL = 5_000_000
MIN_WIDTH, MAX_WIDTH, MAX_HEIGHT = 600, 4000, 4000
ALT_MIN, ALT_MAX = 5, 200
SCHEME = "echo-media:"
INLINE, COVER = "inline", "cover"
_ALT_BAD = re.compile(r"[<>\[\]\x00-\x1f\x7f-\x9f\u2028\u2029]")
_GPS_IFD = 0x8825
# только значение атрибута src, который ставит mdrender: слово `echo-media:` в тексте статьи ссылкой не считается
_MEDIA_REF = re.compile(r'(?<= src=")' + re.escape(SCHEME) + r"[^\"'<>\s]*")
_SRC_LEFT = " src=\"" + SCHEME
_FILLERS = frozenset("\u3164\u115f\u1160\uffa0\u2800")  # «пустые» буквы: выглядят как пробел
_XMP_GPS = re.compile(r"GPS(?:Dest)?(?:Latitude|Longitude|Position)", re.IGNORECASE)
_XMP_CODECS = (("latin-1", 1), ("utf-16-le", 2), ("utf-16-be", 2), ("utf-32-le", 4), ("utf-32-be", 4))
_XMP_EXTENSION = b"http://ns.adobe.com/xmp/extension/"
_RAW_PROFILE = b"Raw profile type "  # ImageMagick: EXIF и XMP в PNG шестнадцатеричным текстом, поиск по байтам их не видит
_TIFF = (b"Exif\x00\x00", b"II*\x00", b"MM\x00*")
MAX_UNPACKED = 4_000_000  # сжатые тексты PNG после распаковки, всего на файл


class MediaError(ValueError):
    """Картинки статьи не приняты. code: короткий код для отчета, message: причина без содержимого файла."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


class MediaUnresolved(ValueError):
    """В теле осталась ссылка `echo-media:`: адаптер не подставил адрес картинки (публикатор переводит это в `failed media_unresolved`; адаптер поднимает его только до запроса, создающего или меняющего запись на площадке: после него `failed` дал бы повтор и дубль)."""


@dataclass(frozen=True)
class MediaFile:
    name: str
    mime: str
    width: int
    height: int
    size: int
    sha256: str
    data: bytes = field(repr=False)


@dataclass(frozen=True)
class MediaUse:
    """Как статья использует файл: inline (картинка в тексте) или cover (обложка), и подпись."""
    name: str
    role: str
    alt: str


def media_dir_name(stem: str) -> str:
    return stem + ".media"


def check_alt(alt: str, name: str) -> str:
    """Причина отказа подписи или пустая строка."""
    alt = (alt or "").strip()
    shown = "".join(ch for ch in alt if unicodedata.category(ch) != "Cf")  # нулевой ширины, мягкий перенос и т. п. не считаются
    letters = sum(1 for ch in shown if unicodedata.category(ch)[0] in "LN" and ch not in _FILLERS)
    # длина и по видимым знакам (не меньше предела), и по сохраняемой строке (колонка в базе на ALT_MAX знаков)
    if letters < ALT_MIN or len(alt) > ALT_MAX:
        return "подпись картинки %s: от %d до %d знаков" % (name, ALT_MIN, ALT_MAX)
    if _ALT_BAD.search(alt):
        return "подпись картинки %s: без знаков < > [ ] и управляющих" % name
    base = name.rsplit(".", 1)[0].lower()
    # сравниваются видимые знаки: невидимый знак внутри подписи не делает имя файла подписью
    if "".join(ch for ch in shown if ch not in _FILLERS).strip().lower() in (name.lower(), base):
        return "подпись картинки %s не должна повторять имя файла" % name
    return ""


def _jpeg_parts(data: bytes) -> tuple[int | None, list[bytes], list[bytes]]:
    """(конец первой картинки, блоки EXIF, тексты): разбор по маркерам до EOI. None: EOI не найден. Внутри сжатых данных
    `FF 00` и `FF D0-D7` не маркеры, `find` проходит по ним дальше."""
    pos, exif = 2, list[bytes]()
    while (pos := data.find(b"\xff", pos)) >= 0:
        while pos < len(data) and data[pos] == 0xFF:
            pos += 1
        if pos >= len(data):
            break
        marker = data[pos]
        pos += 1
        if marker == 0xD9:
            return pos, exif, []
        if marker in (0x00, 0x01) or 0xD0 <= marker <= 0xD8:
            continue
        size = int.from_bytes(data[pos:pos + 2], "big")
        if size < 2:
            break
        # только начало блока: продолжение EXIF длиннее 64 КБ заголовка TIFF не имеет, склеенное целиком читает Pillow
        if marker == 0xE1 and data[pos + 2:pos + 8] == _TIFF[0] and data[pos + 8:pos + 12] in _TIFF[1:]:
            exif.append(data[pos + 2:pos + size])
        pos += size
    return None, exif, []


def _png_parts(name: str, data: bytes) -> tuple[int | None, list[bytes], list[bytes]]:
    """(конец IEND, блоки eXIf, тексты): все куски tEXt, zTXt и iTXt, в том числе повторные с тем же ключом (в `img.info`
    остается только последний); сжатые распакованы, `Raw profile type` переведен из шестнадцатеричного вида."""
    pos, unpacked, exif, texts = 8, 0, list[bytes](), list[bytes]()
    while pos + 12 <= len(data):
        size = int.from_bytes(data[pos:pos + 4], "big")
        kind, body = data[pos + 4:pos + 8], data[pos + 8:pos + 8 + size]
        pos += 12 + size
        if pos > len(data):
            break
        if kind == b"IEND":
            if size:  # у IEND нет данных: в них спрятали бы вторую картинку до «конца»
                break
            return pos, exif, texts
        if kind == b"eXIf":
            exif.append(body)
        if kind not in (b"tEXt", b"zTXt", b"iTXt"):
            continue
        key, _, value = body.partition(b"\x00")
        packed = kind == b"zTXt"
        if packed:
            value = value[1:]  # метод сжатия
        elif kind == b"iTXt":
            packed, value = value[:1] == b"\x01", value[2:].split(b"\x00", 2)[-1]  # признак, метод, язык, перевод ключа
        if packed:
            value = zlib.decompressobj().decompress(value, MAX_UNPACKED - unpacked + 1)
            unpacked += len(value)
            if unpacked > MAX_UNPACKED:
                raise MediaError("media_format", "файл %s: слишком большие сжатые тексты" % name)
        texts.append(value)
        if key.startswith(_RAW_PROFILE):
            try:  # строки: пустая, имя, длина, дальше шестнадцатеричные
                profile = bytes.fromhex(b"".join(value.strip().split(b"\n")[2:]).decode("ascii"))
            except ValueError:
                raise MediaError("media_gps", "в файле %s нечитаемый Raw profile: удалите EXIF и XMP" % name) from None
            texts.append(profile)
            if profile.startswith(_TIFF):
                exif.append(profile)
    return None, exif, texts


def _webp_parts(data: bytes) -> tuple[int | None, list[bytes], list[bytes]]:
    """(конец контейнера RIFF, все куски EXIF, тексты)."""
    end = 8 + int.from_bytes(data[4:8], "little")
    if end > len(data):
        return None, [], []
    pos, exif = 12, list[bytes]()
    while pos + 8 <= end:
        size = int.from_bytes(data[pos + 4:pos + 8], "little")
        if data[pos:pos + 4] == b"EXIF":
            exif.append(data[pos + 8:pos + 8 + size])
        pos += 8 + size + size % 2
    return end, exif, []


def _exif_gps(blob: bytes) -> bool:
    exif = Image.Exif()
    exif.load(blob)
    return bool(exif.get_ifd(_GPS_IFD))


def _xmp_gps(img, data: bytes, texts: list[bytes]) -> bool:
    """GPS в XMP: все байты файла (в них и хвост JPEG после EOI, который Pillow не читает), распакованные тексты PNG и
    сегменты APP JPEG; читаются UTF-8, Latin-1, UTF-16 и UTF-32 с любым сдвигом. Расширенный XMP (`xmp/extension/`:
    координаты могли уйти в его часть) отклоняется целиком."""
    applist = [payload for _, payload in getattr(img, "applist", None) or []]
    if any(_XMP_EXTENSION in blob for blob in applist + texts):
        return True
    blobs = [data] + [v for v in img.info.values() if isinstance(v, (bytes, str))] + applist + texts
    for v in blobs:
        raw = v if isinstance(v, bytes) else v.encode("utf-8", "ignore")
        for codec, width in _XMP_CODECS:
            if any(_XMP_GPS.search(raw[shift:].decode(codec, "ignore")) for shift in range(width)):
                return True
    return False


def inspect(name: str, data: bytes) -> MediaFile:
    """Проверка одного файла по байтам: размер, формат по заголовку, размеры, анимация, GPS, хвост после конца картинки."""
    if not NAME_RE.fullmatch(name):
        raise MediaError("media_name", "имя файла %s: латиница в нижнем регистре, цифры, дефис, webp, jpg, jpeg или png" % name[:80])
    if len(data) > MAX_FILE:
        raise MediaError("media_size", "файл %s больше 1 МБ" % name)
    ext = name.rsplit(".", 1)[1]
    try:
        img = Image.open(io.BytesIO(data), formats=["PNG", "JPEG", "WEBP"])
        fmt, (width, height) = img.format, img.size
    except Exception:  # noqa: BLE001 - не картинка, повреждена, бомба распаковки: тип ошибки в отчет не идет
        raise MediaError("media_format", "файл %s не открывается как картинка" % name) from None
    if fmt != EXT_FORMAT[ext]:
        raise MediaError("media_format", "файл %s: содержимое не совпадает с расширением" % name)
    if not MIN_WIDTH <= width <= MAX_WIDTH or not 1 <= height <= MAX_HEIGHT:
        raise MediaError("media_dimensions", "файл %s: ширина от %d до %d, высота до %d пикселей" % (name, MIN_WIDTH, MAX_WIDTH, MAX_HEIGHT))
    try:
        if getattr(img, "n_frames", 1) > 1 or getattr(img, "is_animated", False):
            raise MediaError("media_animated", "файл %s анимирован" % name)
        img.load()  # обрезанный или испорченный файл падает здесь, размеры уже в пределах (не больше 16 млн пикселей)
        if fmt == "PNG":
            end, exif, texts = _png_parts(name, data)
        else:
            end, exif, texts = _jpeg_parts(data) if fmt == "JPEG" else _webp_parts(data)
        # EXIF и XMP (PNG, JPEG, WebP), все блоки, а не только первый: координаты в любом из них
        if img.getexif().get_ifd(_GPS_IFD) or any(map(_exif_gps, exif)) or _xmp_gps(img, data, texts):
            raise MediaError("media_gps", "в файле %s есть GPS-координаты: удалите EXIF и XMP" % name)
        if end is None:
            raise MediaError("media_format", "файл %s поврежден: не найден конец картинки" % name)
        if data[end:].strip(b"\x00"):  # вторая картинка, видео или архив за концом: их метаданные никто не читает
            raise MediaError("media_tail", "файл %s: после конца картинки есть лишние данные, пересохраните картинку" % name)
    except MediaError:
        raise
    except Exception:  # noqa: BLE001
        raise MediaError("media_format", "файл %s поврежден" % name) from None
    return MediaFile(name=name, mime=FORMAT_MIME[fmt], width=width, height=height, size=len(data),
                     sha256=hashlib.sha256(data).hexdigest(), data=data)


def webp_to_jpeg(data: bytes) -> bytes | None:
    """JPEG из проверенного при импорте WebP для площадок, где WebP не обещан (Telegram). Прозрачное становится белым."""
    try:
        img = Image.open(io.BytesIO(data), formats=["WEBP"])
        if img.width > MAX_WIDTH or img.height > MAX_HEIGHT:
            return None
        img = ImageOps.exif_transpose(img).convert("RGBA")
        page = Image.new("RGB", img.size, "white")
        page.paste(img, mask=img.getchannel("A"))
        out = io.BytesIO()
        page.save(out, "JPEG", quality=88)
        return out.getvalue()
    except Exception:  # noqa: BLE001 - файл поврежден: анонс уйдет без картинки
        return None


def load_dir(path: Path) -> dict[str, MediaFile]:
    """Файлы каталога `<stem>.media`. Нет каталога: пусто. Ссылка, вложенный каталог, не обычный файл, жесткая ссылка,
    лишние файлы и пределы числа и общего размера дают MediaError."""
    try:
        st = os.lstat(path)
    except FileNotFoundError:
        return {}
    if not stat.S_ISDIR(st.st_mode):
        raise MediaError("media_dir", "%s: нужен обычный каталог без ссылок" % path.name)
    names = sorted(os.listdir(path))
    if len(names) > MAX_FILES:
        raise MediaError("media_count", "в %s больше %d файлов" % (path.name, MAX_FILES))
    out, total = {}, 0
    for name in names:
        full = os.path.join(path, name)
        info = os.lstat(full)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise MediaError("media_dir", "%s/%s: нужен обычный файл без ссылок" % (path.name, name[:80]))
        if info.st_size > MAX_FILE:
            raise MediaError("media_size", "файл %s больше 1 МБ" % name[:80])
        total += info.st_size
        if total > MAX_TOTAL:
            raise MediaError("media_total", "картинки статьи больше 5 МБ")
        with open(full, "rb") as fh:
            data = fh.read(MAX_FILE + 1)
        out[name] = inspect(name, data)
    return out


_MD = MarkdownIt("commonmark", {"html": False, "linkify": False}).enable(["table", "strikethrough"])


def body_images(body_md: str) -> list[tuple[str, str]]:
    """Картинки текста (src, alt) в порядке чтения, тем же разбором markdown-it, что у mdrender: ссылочные формы и вложенные
    в ссылки картинки учтены. alt это простой текст подписи, как его отдаст отрисовка."""
    out = []

    def walk(tokens):
        for t in tokens:
            if t.type == "image":
                out.append((t.attrGet("src") or "", _MD.renderer.renderInlineAsText(t.children or [], _MD.options, {})))
            elif t.children:
                walk(t.children)

    walk(_MD.parse(body_md))
    return out


def uses(stem: str, meta: dict, body_md: str, files: dict[str, MediaFile]) -> list[MediaUse]:
    """Что статья берет из каталога, с проверкой правил контракта. MediaError при любом нарушении. Порядок: картинки
    текста по первому появлению, затем обложка."""
    prefix = media_dir_name(stem) + "/"
    result: list[MediaUse] = []
    seen: dict[str, str] = {}
    for src, alt in body_images(body_md):
        if not src.startswith(prefix):
            kind = "внешняя картинка" if re.match(r"(?i)^[a-z][a-z0-9+.-]*:|^//", src) else "картинка вне каталога статьи"
            raise MediaError("media_ref", "%s: разрешены только файлы из %s" % (kind, prefix))
        name = src[len(prefix):]
        if not NAME_RE.fullmatch(name):
            raise MediaError("media_name", "ссылка на картинку %s: недопустимое имя файла" % name[:80])
        if name not in files:
            raise MediaError("media_missing", "картинки %s нет в %s" % (name, prefix))
        bad = check_alt(alt, name)
        if bad:
            raise MediaError("media_alt", bad)
        if seen.setdefault(name, alt.strip()) != alt.strip():
            raise MediaError("media_alt", "картинка %s вставлена с разными подписями" % name)
        if all(u.name != name or u.role != INLINE for u in result):
            result.append(MediaUse(name, INLINE, alt.strip()))
    cover, cover_alt = (meta.get("cover") or "").strip(), (meta.get("cover_alt") or "").strip()
    if cover or cover_alt:
        if not cover or not cover_alt:
            raise MediaError("media_cover", "обложка: нужны оба поля, cover и cover_alt")
        if not NAME_RE.fullmatch(cover):
            raise MediaError("media_name", "cover %s: недопустимое имя файла" % cover[:80])
        if cover not in files:
            raise MediaError("media_missing", "обложки %s нет в %s" % (cover, prefix))
        bad = check_alt(cover_alt, cover)
        if bad:
            raise MediaError("media_alt", bad.replace("подпись картинки", "подпись обложки", 1))
        result.append(MediaUse(cover, COVER, cover_alt))
    unused = sorted(set(files) - {u.name for u in result})
    if unused:
        raise MediaError("media_unused", "файл %s не используется ни в тексте, ни как обложка" % unused[0])
    return result


def content_sha256(file_sha256: str, files: dict[str, MediaFile]) -> str:
    """Хеш версии (раздел 3 контракта). Без файлов это хеш файла статьи."""
    if not files:
        return file_sha256
    text = file_sha256 + "\n" + "".join("%s %s\n" % (n, files[n].sha256) for n in sorted(files))
    return hashlib.sha256(text.encode("ascii")).hexdigest()


def substitute(html: str, urls: dict[str, str]) -> str:
    """Заменяет `echo-media:<имя>` в теле на адрес картинки на площадке. Имя без адреса или оставшаяся ссылка: MediaUnresolved."""
    def one(m):
        name = m.group(0)[len(SCHEME):]
        if name not in urls:
            raise MediaUnresolved("нет адреса картинки")
        return htmllib.escape(urls[name], quote=True)

    out = _MEDIA_REF.sub(one, html)
    if _SRC_LEFT in out:
        raise MediaUnresolved("в теле осталась ссылка на картинку")
    return out


def names_in(html: str) -> list[str]:
    """Имена файлов, на которые ссылается тело (по порядку, без повторов)."""
    seen: dict[str, None] = {}
    for m in _MEDIA_REF.finditer(html):
        seen.setdefault(m.group(0)[len(SCHEME):], None)
    return list(seen)
