"""Аватар канала Дзена (dzen_kit.py, Issue #1928): значок сайта клиента или первые буквы названия."""
import base64
import io

import pytest
from helpers import sign_in
from PIL import Image
from sqlalchemy import select
from sqlalchemy.orm import Session

from echo_api import dzen_kit as k
from echo_api import site_probe
from echo_api.main import app
from echo_api.models import Client, Membership, Site

URL = "/api/connections/dzen/avatar"


def png(size=(180, 180), color=(200, 30, 30, 255), mode="RGBA", fmt="PNG"):
    out = io.BytesIO()
    Image.new(mode, size, color if mode == "RGBA" else color[:3]).save(out, fmt)
    return out.getvalue()


def opened(data):
    image = Image.open(io.BytesIO(data))
    assert image.size == (600, 600) and image.format == "PNG"
    return image.convert("RGB")


class Answer:
    def __init__(self, url, status=200, body=b"", truncated=False):
        self.url, self.status, self.body, self.truncated = url, status, body, truncated

    @property
    def text(self):
        return self.body.decode("utf-8", "replace")


class Fetcher:
    def __init__(self, pages):
        self.pages, self.asked = pages, []

    def get(self, url, limit):
        self.asked.append(url)
        got = self.pages.get(url)
        if got is None:
            return Answer(url, 404)
        if isinstance(got, Exception):
            raise got
        return Answer(url, body=got[:limit], truncated=len(got) > limit)


PAGE = (b'<head><link rel="shortcut icon" href="/f.ico" sizes="32x32"><link rel="icon" href="/big.png" sizes="192x192">'
        b'<link rel="apple-touch-icon" href="https://cdn.example.net/touch.png"></head>')


def test_candidates_order_and_https_only():
    got = k.candidates(PAGE.decode(), "https://kuhni.ru/")
    assert got == ["https://cdn.example.net/touch.png", "https://kuhni.ru/big.png",
                   "https://kuhni.ru/apple-touch-icon.png"]
    bad = ('<link rel="apple-touch-icon" href="http://kuhni.ru/a.png">'
           '<link rel=icon sizes=200x200 href="data:image/png,x">')
    assert k.candidates(bad, "https://kuhni.ru/") == ["https://kuhni.ru/apple-touch-icon.png"]


@pytest.mark.parametrize("tag", [
    '<a rel="apple-touch-icon" href="/a.png">', '<link rel="stylesheet" sizes="200x200" href="/a.png">',
    '<link rel="apple-touch-icon">', '<link rel="apple-touch-icon" href=" ">', '<link href="/a.png" sizes="200x200">',
    '<link rel="icon" href="/a.png">', '<link rel="icon" href="/a.png" sizes="32x32">', '<link rel="icon" href>',
    '<link rel href="/a.png">'])
def test_candidates_ignore_other_tags_and_small_icons(tag):
    assert k.candidates(tag, "https://kuhni.ru/") == ["https://kuhni.ru/apple-touch-icon.png"]


def test_candidates_do_not_repeat_the_standard_icon():
    assert k.candidates('<link rel="apple-touch-icon" href="/apple-touch-icon.png">', "https://kuhni.ru/") == [
        "https://kuhni.ru/apple-touch-icon.png"]


def test_square_keeps_edge_color_and_fits():
    image = opened(k.square(png()))
    assert image.getpixel((0, 0)) == image.getpixel((300, 300)) == (200, 30, 30)


@pytest.mark.parametrize("color,back", [((10, 10, 10, 255), (255, 255, 255)), ((250, 250, 250, 255), k.DARK)])
def test_square_transparent_logo_stays_visible(color, back):
    logo = Image.new("RGBA", (200, 200), (0, 0, 0, 0))
    logo.paste(color, (50, 50, 150, 150))
    out = io.BytesIO()
    logo.save(out, "PNG")
    image = opened(k.square(out.getvalue()))
    assert image.getpixel((0, 0)) == back and image.getpixel((300, 300)) == color[:3]


@pytest.mark.parametrize("data", [b"<svg/>", b"", png((64, 64)), png((3000, 200)), png(color=(0, 0, 0, 0)),
                                  png(fmt="BMP", mode="RGB")])
def test_square_refuses(data):
    assert k.square(data) is None


def jpeg_with_scans(total):
    """Прогрессивный JPEG, в котором последний проход повторен, пока проходов не станет total."""
    out = io.BytesIO()
    Image.new("RGB", (200, 200), (10, 90, 200)).save(out, "JPEG", progressive=True)
    data = out.getvalue()
    last = data[data.rindex(b"\xff\xda"):-2]
    return data[:-2] + last * (total - data.count(b"\xff\xda")) + data[-2:]


def test_square_refuses_a_jpeg_with_too_many_scans():
    assert k.square(jpeg_with_scans(k.MAX_SCANS))
    assert k.square(jpeg_with_scans(k.MAX_SCANS + 1)) is None


def test_square_counts_scans_only_in_jpeg():
    """В сжатых данных PNG те же два байта встречаются случайно."""
    assert k.square(png() + b"\xff\xda" * 100)


def test_initials():
    assert k.initials("lida-ai.ru") == "LA"
    assert k.initials("blog.kuhni.ru") == "K"
    assert k.initials("Мебель на заказ") == "МН"
    assert k.initials("Дом. Мебель и кухни") == "ДМ"  # точка в названии из слов это не адрес
    assert [k.initials(x) for x in ("Ромашка.", "ООО.", "www.", "a..b", "kuhni.com.ru")] == ["Р", "О", "W", "A", "K"]
    opened(k.letters("Лида"))
    opened(k.letters("—"))


def test_find_skips_bad_icons():
    site = "https://kuhni.ru/"
    icons = {"https://cdn.example.net/touch.png": site_probe.ProbeError("timeout", "долго"),
             "https://kuhni.ru/big.png": b"<html>", "https://kuhni.ru/apple-touch-icon.png": png()}
    fetcher = Fetcher({site: PAGE, **icons})
    assert opened(k.find(site, fetcher))
    assert len(fetcher.asked) == 4
    assert k.find(site, Fetcher(icons)) is None  # страницы нет
    assert k.find(site, Fetcher({site: site_probe.ProbeError("dns", "нет")})) is None
    assert k.find("", None) is None
    huge = {site: b"<p>", "https://kuhni.ru/apple-touch-icon.png": png() + b"\0" * k.ICON_LIMIT}
    assert k.find(site, Fetcher(huge)) is None


def test_find_skips_an_icon_moved_to_http():
    class Moved(Fetcher):
        def get(self, url, limit):
            page = url == "https://kuhni.ru/"
            return Answer(url, body=b"<p>") if page else Answer("http://kuhni.ru/a.png", body=png())

    assert k.find("https://kuhni.ru/", Moved({})) is None


def test_find_skips_an_error_page_with_a_picture():
    class Missing(Fetcher):
        def get(self, url, limit):
            return Answer(url, body=b"<p>") if url == "https://kuhni.ru/" else Answer(url, 404, png())

    assert k.find("https://kuhni.ru/", Missing({})) is None


def test_route_reads_only_own_site(web, db):
    seen = []
    app.dependency_overrides[k.get_finder] = lambda: lambda site: seen.append(site) or png()
    try:
        assert web.get(URL).status_code == 401
        sign_in(web)
        mine = db.scalar(select(Membership.client_id))
        other = Client(name="Чужой", slug="kit-other")
        db.add(other)
        db.flush()
        db.add(Site(client_id=other.id, url="https://chuzhoy.ru/"))
        db.execute(Site.__table__.delete().where(Site.client_id == mine))
        db.commit()
        got = web.get(URL).json()  # своего сайта нет: буквы, чужой сайт не читаем
        assert got["source"] == "letters" and seen == []
        db.add(Site(client_id=mine, url="https://kuhni.ru/"))
        db.commit()
        r = web.get(URL)
        assert r.headers["cache-control"] == "no-store"
        assert r.json()["source"] == "site" and seen == ["https://kuhni.ru/"]
        assert base64.b64decode(r.json()["image"].removeprefix("data:image/png;base64,")) == png()
        assert k._slots.acquire(blocking=False) and k._slots.acquire(blocking=False)
        assert k._slots.acquire(blocking=False) and k._slots.acquire(blocking=False)
        try:
            busy = web.get(URL)
            assert busy.status_code == 503 and busy.headers["retry-after"] == "10"
        finally:
            for _ in range(4):
                k._slots.release()
    finally:
        app.dependency_overrides.pop(k.get_finder, None)


def test_find_reads_the_page_only_from_the_site(monkeypatch):
    """Страницу не берем с чужого домена после перехода; значку разрешен любой публичный адрес, срок общий."""
    made = []

    class Probe(Fetcher):
        def __init__(self, allowed_hosts=None):
            super().__init__({"https://www.kuhni.ru/x": b"<p>"})
            self.allowed_hosts, self.hosts = allowed_hosts, []
            made.append(self)

        def get(self, url, limit):
            self.hosts.append(self.allowed_hosts)
            return super().get(url, limit)

    monkeypatch.setattr(site_probe, "Fetcher", Probe)
    assert k.find("https://www.kuhni.ru/x") is None
    assert [f.hosts for f in made] == [[frozenset(("kuhni.ru", "www.kuhni.ru")), None]]


def test_route_frees_the_database_and_the_slot(web, db, monkeypatch):
    """Соединение с базой отпускаем до чужого сайта; после сбоя место освобождается."""
    seen = []
    rollback = Session.rollback
    monkeypatch.setattr(Session, "rollback", lambda self: seen.append("rollback") or rollback(self))
    sign_in(web)
    db.add(Site(client_id=db.scalar(select(Membership.client_id)), url="https://kuhni.ru/"))
    db.commit()

    def broken(site):
        seen.append("find")
        raise RuntimeError("сбой")

    app.dependency_overrides[k.get_finder] = lambda: broken
    try:
        for _ in range(5):
            seen.clear()
            with pytest.raises(RuntimeError):
                web.get(URL)
            assert seen[:2] == ["rollback", "find"]
    finally:
        app.dependency_overrides.pop(k.get_finder, None)
