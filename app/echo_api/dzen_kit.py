"""Аватар канала Дзена из значка сайта клиента (Issue #1928): GET /api/connections/dzen/avatar.

Берем крупный значок с главной страницы сайта (apple-touch-icon или icon от 120 точек), нет такого: рисуем первые буквы
названия. Картинку клиент скачивает и ставит в Дзене сам. В Дзен не обращаемся, ничего не храним, в базу не пишем.
"""
import base64
import io
import re
import threading
from html.parser import HTMLParser
from urllib.parse import urljoin, urlsplit

from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse
from PIL import Image, ImageDraw, ImageFont, ImageStat
from sqlalchemy import select
from sqlalchemy.orm import Session

from echo_api import site_probe
from echo_api.api_routes import Current, current
from echo_api.database import get_db
from echo_api.models import Site
from echo_api.publishing.covers import ASSETS
from echo_api.route_tools import reply

router = APIRouter(prefix="/api/connections/dzen/avatar")

SIZE = 600
# Сторона значка: мельче расплывется, крупнее не берем, чтобы чужой файл не занял память
MIN_ICON, MAX_ICON = 120, 2048
PAGE_LIMIT, ICON_LIMIT = 1024 * 1024, 2 * 1024 * 1024  # значки объявляют в начале страницы
TRIES = 3  # сколько значков пробуем скачать
FORMATS = ("PNG", "JPEG", "WEBP", "GIF")  # без ICO и SVG: размер внутри ICO заранее не проверить
# Проходов в JPEG: у обычных файлов до двух десятков, а тысячи повторов занимают процессор на минуты,
# и срок Fetcher на разбор картинки не действует
MAX_SCANS = 30
DARK = (31, 42, 68)
ZONES = ("com", "co", "net", "org")  # вторая часть составной зоны: kuhni.com.ru


class _Icons(HTMLParser):
    """<link rel=icon|apple-touch-icon>: (порядок выбора, адрес)."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.found: list[tuple[tuple[int, int], str]] = []

    def handle_starttag(self, tag, attrs):
        if tag != "link":
            return
        a = {k: v or "" for k, v in attrs}
        rel, href = a.get("rel", "").lower().split(), a.get("href", "").strip()
        touch = any(r.startswith("apple-touch-icon") for r in rel)
        if not href or not (touch or "icon" in rel):
            return
        side = max((int(x) for x, _ in re.findall(r"(\d{1,5})[xX](\d{1,5})", a.get("sizes", ""))),
                   default=180 if touch else 0)
        if side >= MIN_ICON:
            self.found.append(((0 if touch else 1, -side), href))


def candidates(page: str, base: str) -> list[str]:
    """Адреса значков по убыванию пригодности; последним стандартный /apple-touch-icon.png."""
    parser = _Icons()
    parser.feed(page)
    hrefs = [href for _, href in sorted(parser.found, key=lambda x: x[0])][:TRIES - 1] + ["/apple-touch-icon.png"]
    urls = []
    for href in hrefs:
        try:
            url = urljoin(base, href)
            if urlsplit(url).scheme == "https" and url not in urls:
                urls.append(url)
        except ValueError:
            continue
    return urls


def _png(image: Image.Image) -> bytes:
    out = io.BytesIO()
    image.save(out, "PNG", optimize=True)
    return out.getvalue()


def square(data: bytes) -> bytes | None:
    """Значок на квадрате 600x600 с полями: Дзен обрезает аватар по кругу. None: это не картинка или она мала."""
    try:
        with Image.open(io.BytesIO(data), formats=FORMATS) as raw:
            if min(raw.size) < MIN_ICON or max(raw.size) > MAX_ICON:
                return None
            if raw.format in ("JPEG", "MPO") and data.count(b"\xff\xda") > MAX_SCANS:  # до разбора точек
                return None
            image = raw.convert("RGBA")
    except (OSError, ValueError, SyntaxError, Image.DecompressionBombError):
        return None
    alpha = image.getchannel("A")
    if alpha.getextrema()[1] == 0:
        return None
    if alpha.getextrema()[0] == 255:  # непрозрачный значок: поля того же цвета, что его край
        back = tuple(image.tobytes()[:3])
    else:  # белый знак на белом фоне не виден
        light = ImageStat.Stat(image.convert("L"), mask=alpha).mean[0] > 230
        back = DARK if light else (255, 255, 255)
    scale = SIZE * 0.8 / max(image.size)
    image = image.resize((max(1, round(image.width * scale)), max(1, round(image.height * scale))),
                         Image.Resampling.LANCZOS)
    canvas = Image.new("RGB", (SIZE, SIZE), back)
    canvas.paste(image, ((SIZE - image.width) // 2, (SIZE - image.height) // 2), image)
    return _png(canvas)


def initials(name: str) -> str:
    parts = [p for p in name.strip().split(".") if p]
    if len(parts) > 1 and " " not in name.strip():  # название это адрес сайта: буквы из имени домена, не из зоны
        name = parts[-3] if len(parts) > 2 and parts[-2].lower() in ZONES else parts[-2]
    return "".join(w[0] for w in re.findall(r"[^\W_]+", name)[:2]).upper()


def letters(name: str) -> bytes:
    canvas = Image.new("RGB", (SIZE, SIZE), DARK)
    font = ImageFont.truetype(str(ASSETS / "Manrope-ExtraBold.ttf"), 250)
    ImageDraw.Draw(canvas).text((SIZE / 2, SIZE / 2), initials(name), font=font, fill="white", anchor="mm")
    return _png(canvas)


def find(site: str, fetcher=None) -> bytes | None:
    """Значок сайта квадратом или None. Страницу читаем только с самого сайта; значок может лежать на сервисе
    картинок конструктора, поэтому для него любой публичный адрес (внутренние закрыты в site_probe)."""
    host = urlsplit(site or "").hostname
    if not host:
        return None
    fetcher = fetcher or site_probe.Fetcher(allowed_hosts=site_probe.site_hosts(host))
    try:
        page = fetcher.get(site, PAGE_LIMIT)
    except site_probe.ProbeError:
        return None
    if page.status != 200:
        return None
    fetcher.allowed_hosts = None  # тот же объект: общий срок на страницу и значки
    for url in candidates(page.text, page.url):
        try:
            got = fetcher.get(url, ICON_LIMIT)
        except site_probe.ProbeError:
            continue
        # переадресация бывает на http: такой значок не берем
        if got.status == 200 and not got.truncated and urlsplit(got.url).scheme == "https":
            done = square(got.body)
            if done:
                return done
    return None


_slots = threading.BoundedSemaphore(4)  # чтений чужих сайтов сразу: сайт может отвечать долго


def get_finder():
    return find


@router.get("")
def get_avatar(cur: Current = Depends(current), db: Session = Depends(get_db), finder=Depends(get_finder)):
    """source: site, значок сайта клиента; letters, первые буквы названия."""
    site = db.scalar(select(Site.url).where(Site.client_id == cur.client.id))
    name = cur.client.name
    if not _slots.acquire(blocking=False):
        return JSONResponse({"error": "busy"}, status_code=503, headers={"Retry-After": "10"})
    try:
        db.rollback()  # соединение с базой не держим, пока отвечает чужой сайт
        found = finder(site) if site else None
    finally:
        _slots.release()
    image = "data:image/png;base64," + base64.b64encode(found or letters(name)).decode("ascii")
    return reply({"image": image, "source": "site" if found else "letters"})
