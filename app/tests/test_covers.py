"""Обложка поста, которую рисует сервер (publishing/covers.py, Issue #1771)."""
import io
import json
from pathlib import Path

import pytest
from PIL import Image

from echo_api.publishing import covers

BOOK = json.loads((covers.ASSETS / "scenes.json").read_text(encoding="utf-8"))


def picture(cover, key="kak-vybrat"):
    return Image.open(io.BytesIO(covers.render(cover, key)))


@pytest.mark.parametrize("scene", sorted(BOOK["scenes"]))
def test_every_scene_is_drawn_in_every_palette(scene, monkeypatch):
    """Размер один и тот же, предмет виден: на картинке его главный цвет, а не только фон и слова."""
    for i, palette in enumerate(sorted(BOOK["palettes"])):
        monkeypatch.setattr(covers, "look", lambda key, look=(palette, i % 2 == 0, i % 3): look)
        img = picture(scene + ": Кому верить?")
        assert (img.size, img.format, img.mode) == ((1280, 720), "PNG", "RGB")
        seen = {c for n, c in img.getcolors(1 << 20) if n > 1500}
        want = tuple(int(BOOK["palettes"][palette]["b"][n:n + 2], 16) for n in (1, 3, 5))
        white = (255, 255, 255)
        assert want in seen or white in seen, (scene, palette)


def test_same_article_same_picture_and_articles_differ():
    assert covers.render("lens: Кому верить?", "a") == covers.render("lens: Кому верить?", "a")
    looks = {covers.look("statya-%d" % n) for n in range(300)}
    assert len(looks) == len(BOOK["palettes"]) * 2 * 3


def _light(color):
    v = [int(color[n:n + 2], 16) / 255 for n in (1, 3, 5)]
    v = [x / 12.92 if x <= 0.03928 else ((x + 0.055) / 1.055) ** 2.4 for x in v]
    return 0.2126 * v[0] + 0.7152 * v[1] + 0.0722 * v[2]


@pytest.mark.parametrize("name", sorted(BOOK["palettes"]))
def test_words_are_readable_on_both_backgrounds(name):
    p = BOOK["palettes"][name]
    for ink in ("ink", "accent"):
        for ground in ("bg", "bg2"):
            a, b = sorted((_light(p[ink]), _light(p[ground])))
            assert (b + 0.05) / (a + 0.05) >= 3, (ink, ground)  # крупный текст, WCAG AA


@pytest.mark.parametrize(("meta", "want"), [
    ({}, None), ({"cover": "", "cover_text": " "}, None),
    ({"cover": "truck", "cover_text": "Сайт переехал.  | А страницы?"}, "truck: Сайт переехал. | А страницы?"),
    ({"cover": "scales", "cover_text": "Сам или агентство?"}, "scales: Сам или агентство?"),
])
def test_read(meta, want):
    assert covers.read(meta) == want


@pytest.mark.parametrize(("scene", "text"), [
    ("cat", "Кому верить?"), ("truck", ""), ("", "Кому верить?"), ("truck", "раз два три четыре пять шесть"),
    ("truck", "а | б | в"), ("truck", "| Кому верить?"), ("truck", "Кому | ?"), ("truck", "Кому <b>верить"),
    ("truck", "Кому верить\u202e"), ("truck", "Электроэнцефалографического"), ("truck", "₽ Цена"),
])
def test_bad_cover_is_refused(scene, text):
    with pytest.raises(covers.CoverError):
        covers.read({"cover": scene, "cover_text": text})


def test_longest_allowed_value_fits_the_column():
    from echo_api.models import ArticleVariant

    longest = max(map(len, BOOK["scenes"])) + 2 + covers.MAX_TEXT
    assert longest <= ArticleVariant.cover.type.length


@pytest.mark.parametrize(("text", "found"), [("Шок: вся правда", True), ("Секреты", True), ("Срочно", True),
                                             ("Кому верить?", False), ("Куда ушли деньги?", False)])
def test_bait(text, found):
    assert bool(covers.bait(text)) is found


def test_site_draws_with_the_same_objects_and_font():
    """Картинки статей echo-ai.tech рисует сборка сайта по копии (site/lib/cover.mjs): копия обязана совпадать."""
    copy = Path(__file__).resolve().parents[2] / "site" / "covers"
    assert sorted(p.name for p in copy.iterdir()) == sorted(p.name for p in covers.ASSETS.iterdir())
    for path in covers.ASSETS.iterdir():
        assert (copy / path.name).read_bytes() == path.read_bytes(), path.name
