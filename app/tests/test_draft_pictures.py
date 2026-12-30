"""Картинка поста по описанию клиента (publishing/pictures.py): пределы, согласие, отправка, шаблоны. Без сети."""
import base64
import dataclasses
import hashlib
import io
import itertools
import json
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from types import SimpleNamespace

import pytest
from PIL import Image as Picture
from PIL import ImageDraw
from sqlalchemy import delete, func, select, update
from sqlalchemy.exc import IntegrityError
from test_article_announcements_api import URL, packet, shown
from test_client_invites import boss, box  # noqa: F401
from test_draft_rewrite import HEADERS, KEY, Chat, approve, sample, var_of, world  # noqa: F401
from test_draft_rewrite import ask as rewrite_ask
from test_person_locks import act, meet
from test_publisher import T0
from test_rewrite_site import MD, SHORT, file

from echo_api import admin_routes, ai_gateway, articles_routes
from echo_api.article_card import _history
from echo_api.main import app
from echo_api.models import (
    AppUser,
    Article,
    ArticleMedia,
    ArticleVariant,
    Client,
    DraftPicture,
    DraftVersion,
    Membership,
    PicturePrompt,
    PictureTemplate,
    PlatformSetting,
    Publication,
    Site,
    WpCredential,
    now,
)
from echo_api.publishing import (
    content,
    covers,
    crosspost,
    pictures,
    publisher,
    rewrite,
    rewrite_site,
    service_publication,
)
from echo_api.publishing.marker import post_sha, sha256_text

PRICE = ai_gateway.Price("google/gemini-2.5-flash-image", 0.00004, 0.0033)


def drawing(fmt="PNG", size=(1344, 768), color="red"):
    img = Picture.new("RGB", size, "white")
    ImageDraw.Draw(img).ellipse((100, 100, 600, 600), fill=color)
    out = io.BytesIO()
    img.save(out, fmt)
    return out.getvalue()


class Draw:
    def __init__(self, got=None, cost=420):
        self.got, self.cost, self.asked = got if got is not None else drawing(), cost, []

    def __call__(self, key, price, prompt):
        self.asked.append(prompt)
        if isinstance(self.got, Exception):
            raise self.got
        return self.got, self.cost


@pytest.fixture
def post(sample, db):  # noqa: F811
    web, client, aid = sample
    pictures.switch(db, db.scalar(select(AppUser).limit(1)), PRICE, now())
    db.commit()
    app.dependency_overrides[articles_routes.ai_picture_price] = lambda: lambda key: PRICE
    yield web, client, aid
    app.dependency_overrides.pop(articles_routes.ai_picture_price, None)
    app.dependency_overrides.pop(articles_routes.ai_picture, None)


def ask(web, aid, draw, text="Светлая кухня, на столе рулетка", channel="tg"):
    app.dependency_overrides[articles_routes.ai_picture] = lambda: draw
    return web.post(f"{URL}/{aid}/announcements/{channel}/picture", json={"ask": text}, headers=HEADERS)


def choose(web, aid, picture_id):
    return web.put(f"{URL}/{aid}/announcements/tg/picture", json={"id": picture_id}, headers=HEADERS)


def rows(db, status=None):
    db.expire_all()
    return db.scalars(select(DraftPicture).where(DraftPicture.status == status if status else True)
                      .order_by(DraftPicture.created_at)).all()


def test_picture_is_a_new_version_and_waits_for_the_client(post, db):
    web, client, aid = post
    before = shown(web, aid)[0]
    assert before["picture"] == {"can_draw": True, "left": 30, "current": None, "original": None, "busy": False,
                                 "prompt": None, "default": None, "versions": []}
    draw = Draw()
    got = ask(web, aid, draw, "Светлая кухня, сайт kuhni.ru")
    assert got.status_code == 200, got.text
    [prompt] = draw.asked
    assert "Светлая кухня, сайт" in prompt and "kuhni" not in prompt and "КОНТАКТ" not in prompt
    a = got.json()["announcements"][0]
    [row] = rows(db, "done")
    assert a["picture"]["current"] == str(row.id) and a["picture"]["versions"] == [
        {"id": str(row.id), "ask": "Светлая кухня, сайт kuhni.ru"}]
    assert a["body"] == before["body"] and a["draft"]["edited"] and not a["draft"]["approved"]
    assert (a["picture"]["left"], a["draft"]["left"], row.cost_kop) == (29, 29, 420)
    var = var_of(db, aid)
    assert var.content_sha256 == post_sha(var.body_sha256, row.sha256) != var.body_sha256 == sha256_text(var.body)
    file = web.get(f"{URL}/{aid}/pictures/{row.id}")
    assert file.headers["content-type"] == "image/jpeg" and Picture.open(io.BytesIO(file.content)).size == (1280, 720)
    assert approve(web, aid, a["draft"]["sha"]).json()["announcements"][0]["draft"]["approved"] is True
    # новый текст картинку не меняет, новая картинка не меняет текст, и каждый раз нужно согласие
    assert rewrite_ask(web, aid, Chat()).status_code == 200
    var = var_of(db, aid)
    assert var.picture_id == row.id and var.approved_sha256 is None
    assert var.content_sha256 == post_sha(var.body_sha256, row.sha256)
    body = var.body
    assert ask(web, aid, Draw(drawing(color="blue"))).status_code == 200
    var = var_of(db, aid)
    assert var.picture_id != row.id and var.body == body


def test_previous_picture_and_the_cover_can_be_returned(post, db):
    web, _, aid = post
    ask(web, aid, Draw())
    ask(web, aid, Draw(drawing(color="blue")))
    first, second = rows(db, "done")
    var = var_of(db, aid)
    approve(web, aid, var.content_sha256)
    back = choose(web, aid, str(first.id)).json()["announcements"][0]
    assert back["picture"]["current"] == str(first.id) and not back["draft"]["approved"]
    approve(web, aid, var_of(db, aid).content_sha256)
    assert choose(web, aid, str(first.id)).json()["announcements"][0]["draft"]["approved"]  # та же: согласие на месте
    none = choose(web, aid, None).json()["announcements"][0]
    var = var_of(db, aid)
    assert none["picture"]["current"] is None and not none["draft"]["approved"]
    assert var.content_sha256 == var.body_sha256
    assert choose(web, aid, "нет").status_code == 404 == choose(web, aid, str(aid)).status_code


def test_other_networks_and_strangers_have_no_picture(post, db):
    web, _, aid = post
    draw = Draw()
    for channel in ("vk", "threads", "dzen"):
        assert ask(web, aid, draw, channel=channel).status_code == 404
        path = f"{URL}/{aid}/announcements/{channel}/picture"
        assert web.put(path, json={"id": None}, headers=HEADERS).status_code == 404
    ask(web, aid, draw)
    [row] = rows(db, "done")
    other = Client(name="Чужой", slug="other")
    db.add(other)
    db.flush()
    foreign = content.import_article(db, other.id, packet(), now=T0).article_id
    db.commit()
    assert ask(web, foreign, draw).status_code == 404 and len(draw.asked) == 1
    assert web.get(f"{URL}/{foreign}/pictures/{row.id}").status_code == 404 == choose(web, foreign, None).status_code
    r = web.post(f"{URL}/{foreign}/picture-templates", json={"name": "Кухня", "text": "Светлая"}, headers=HEADERS)
    assert r.status_code == 404 and db.scalar(select(func.count()).select_from(PictureTemplate)) == 0
    # чужая картинка и чужой шаблон по их номеру
    move = update(DraftPicture).values(client_id=other.id, article_id=foreign)
    with pytest.raises(IntegrityError), db.begin_nested():  # пост одного клиента с картинкой другого база не примет
        db.execute(move)
    db.execute(update(ArticleVariant).values(picture_id=None))
    db.execute(move)
    db.add(PictureTemplate(client_id=other.id, name="Чужой", text="т"))
    db.commit()
    assert web.get(f"{URL}/{aid}/pictures/{row.id}").status_code == 404 == choose(web, aid, str(row.id)).status_code
    assert web.get(f"{URL}/{aid}").json()["picture_templates"] == []
    their = db.scalar(select(PictureTemplate.id))
    web.delete(f"{URL}/{aid}/picture-templates/{their}", headers=HEADERS)
    assert db.scalar(select(func.count()).select_from(PictureTemplate)) == 1


@pytest.mark.parametrize("text,code", [("", "ask_empty"), ("Подпись: ivan собака kuhni точка ru", "ask_personal"),
                                       ("Кухня. " * 130, "ask_long"), ("Кухня\x00", "ask_symbols")])
def test_ask_is_checked_before_paying(post, db, text, code):
    web, _, aid = post
    draw = Draw()
    assert ask(web, aid, draw, text).json() == {"error": code} and not draw.asked and not rows(db)


def test_personal_data_goes_to_the_painter_as_labels(post, db):
    web, _, aid = post
    db.execute(update(articles_routes.Article).values(title="Кухня мастера Ильдара Хабибуллина"))
    db.commit()
    draw = Draw()
    said = "Марина у стола, на визитке Иван Петров, +7 900 123-45-67, ул. Советская, 15"
    assert ask(web, aid, draw, said).status_code == 200
    [prompt] = draw.asked
    assert "ИМЯ1 у стола" in prompt and "Тема: Кухня мастера ЛИЧНОЕ" in prompt
    assert not any(x in prompt for x in ("Марин", "Иван", "Петров", "123-45", "Советск", "Ильдар", "Хабибуллин"))
    assert rows(db)[-1].ask == said  # просьба хранится у нас


def test_off_and_limits(post, db):
    web, client, aid = post
    draw = Draw()
    asked = pictures.prompt_of(db.get(articles_routes.Article, aid), pictures.Wish("Кухня"))
    quote = PRICE.quote(len(asked), ai_gateway.PICTURE_TOKENS)

    def spend(cost, status="done"):
        db.query(DraftVersion).delete()
        db.add(DraftVersion(client_id=client.id, article_id=aid, channel="tg", status="failed", cost_kop=cost,
                            day=now().date(), created_at=now()))
        db.commit()
    spend(rewrite.CLIENT_MONTH_KOP - quote + 1)  # деньги потратили на текст: предел общий
    assert ask(web, aid, draw, "Кухня").json() == {"error": "rewrite_limit"} and not draw.asked
    spend(rewrite.CLIENT_MONTH_KOP - quote)
    assert ask(web, aid, draw, "Кухня").status_code == 200
    spend(0)
    pictures.switch(db, db.scalar(select(AppUser).limit(1)), None, now())
    db.commit()
    assert shown(web, aid)[0]["picture"]["can_draw"] is False and shown(web, aid)[0]["draft"]["can_rewrite"] is True
    assert ask(web, aid, draw).json() == {"error": "rewrite_off"}
    pictures.switch(db, db.scalar(select(AppUser).limit(1)), PRICE, now())
    rewrite.switch(db, db.scalar(select(AppUser).limit(1)), False, now())  # общий выключатель главнее
    db.commit()
    assert ask(web, aid, draw).json() == {"error": "rewrite_off"} and len(draw.asked) == 1


def test_thirty_asks_count_pictures_and_texts_together(post, db):
    web, client, aid = post
    db.add_all([DraftVersion(client_id=client.id, article_id=aid, channel="tg", status="done", body="т", cost_kop=1,
                             day=now().date()) for _ in range(29)])
    db.commit()
    assert ask(web, aid, Draw()).status_code == 200
    assert ask(web, aid, Draw()).json() == {"error": "rewrite_limit"}
    assert rewrite_ask(web, aid, Chat()).json() == {"error": "rewrite_limit"}


def test_one_request_at_a_time_for_text_and_picture(post, db):
    web, client, aid = post
    row = DraftPicture(client_id=client.id, article_id=aid, channel="tg", status="working", cost_kop=1,
                       day=now().date())
    db.add(row)
    db.commit()
    assert shown(web, aid)[0]["picture"]["busy"] is True
    assert rewrite_ask(web, aid, Chat()).json() == {"error": "rewrite_busy"} == ask(web, aid, Draw()).json()
    db.execute(update(DraftPicture).values(created_at=now() - timedelta(minutes=6)))
    db.commit()
    assert ask(web, aid, Draw()).status_code == 200


@pytest.mark.parametrize("got", [b"not a picture", drawing(size=(300, 200)), b"<svg/>",
                                 ai_gateway.Failed("bad_answer", 600), ai_gateway.Failed("no_answer", 700)])
def test_bad_picture_keeps_the_old_one_and_the_money_is_counted(post, db, got):
    web, _, aid = post
    r = ask(web, aid, Draw(got, cost=600))
    assert (r.status_code, r.json()) == (409, {"error": "picture_failed"})
    [row] = rows(db)
    assert row.status == "failed" and row.cost_kop in (600, 700) and row.data is None and var_of(db, aid) is None
    assert shown(web, aid)[0]["picture"]["left"] == 30


def test_one_color_is_not_a_picture():
    out = io.BytesIO()
    Picture.new("RGB", (1280, 720), "white").save(out, "PNG")
    assert pictures.fit(out.getvalue()) is None
    assert all(pictures.fit(drawing(f)) for f in ("PNG", "JPEG", "WEBP")) and pictures.fit(drawing("BMP")) is None


def test_metadata_of_the_model_is_dropped():
    img, out = Picture.open(io.BytesIO(drawing())), io.BytesIO()
    exif = Picture.Exif()
    exif[0x010E] = "секрет"
    img.save(out, "JPEG", exif=exif, comment="секрет")
    ready = Picture.open(io.BytesIO(pictures.fit(out.getvalue())))
    assert not ready.getexif() and "comment" not in ready.info


def test_post_sent_while_drawing_keeps_its_picture(post, db):
    web, client, aid = post
    ask(web, aid, Draw())
    old = var_of(db, aid).picture_id

    class Late(Draw):
        def __call__(self, *a):
            from echo_api.models import Publication
            db.execute(update(Publication).where(Publication.channel == "tg")
                       .values(status="published", maybe_posted=True))
            db.commit()
            return super().__call__(*a)
    assert ask(web, aid, Late(drawing(color="blue"))).json() == {"error": "not_decidable"}
    assert var_of(db, aid).picture_id == old and rows(db, "failed")[0].cost_kop == 420


# ---------- отправка ----------


def painted(db, w, aid, **kw):
    data = pictures.fit(drawing())
    row = DraftPicture(client_id=w.cid, article_id=aid, channel="tg", status="done", data=data, cost_kop=1,
                       sha256=hashlib.sha256(data).hexdigest(), day=now().date(), created_at=now())
    db.add(row)
    db.flush()
    art = db.get(articles_routes.Article, aid)
    rewrite.put_post(db, art, "tg", crosspost.draft_body(db, art, "tg"), row, now())
    var = var_of(db, aid)
    var.approved_sha256, var.approved_at = var.content_sha256, now()
    for k, v in kw.items():
        setattr(var, k, v)
    db.commit()
    return row


def test_publisher_sends_the_approved_picture(db):
    w, aid = world(db)
    w.tg.supports_media = True
    row = painted(db, w, aid, cover="kitchen: Старая | обложка")
    w.run(times=4)
    [sent] = [item for item in w.tg.items]
    assert [i.sha256 for i in sent.images] == [row.sha256] and sent.cover == ""


def test_publisher_refuses_a_replaced_picture(db):
    w, aid = world(db)
    w.tg.supports_media = True
    row = painted(db, w, aid)
    row.data = pictures.fit(drawing(color="blue"))
    db.commit()
    w.run(times=4)
    assert w.tg_platform.calls == 0


def test_publisher_refuses_a_version_sealed_with_another_picture(db):
    """Утвержден хеш, в который вошла другая картинка: пост не уходит, даже если файл картинки цел."""
    w, aid = world(db)
    w.tg.supports_media = True
    painted(db, w, aid, content_sha256="0" * 64, approved_sha256="0" * 64)
    w.run(times=4)
    assert w.site.calls == 1 and w.tg_platform.calls == 0


def test_post_does_not_leave_while_a_picture_is_drawn(db):
    w, aid = world(db)
    w.tg.supports_media = True
    row = DraftPicture(client_id=w.cid, article_id=aid, channel="tg", status="working", cost_kop=1, day=now().date(),
                       created_at=w.clock() + timedelta(minutes=20))
    db.add(row)
    db.commit()
    w.run(times=4)
    assert w.site.calls == 1 and w.tg_platform.calls == 0
    row.status = "failed"
    db.commit()
    w.run(times=3)
    assert w.tg_platform.calls == 1


# ---------- шаблоны ----------


def test_templates_are_saved_replaced_and_deleted(post, db, monkeypatch):
    web, _, aid = post

    def save(name, text="Светлая кухня"):
        return web.post(f"{URL}/{aid}/picture-templates", json={"name": name, "text": text}, headers=HEADERS)
    assert [t["name"] for t in save(" Наша  кухня ").json()["picture_templates"]] == ["Наша кухня"]
    [t] = save("Наша кухня", "Темная кухня").json()["picture_templates"]
    assert t["text"] == "Темная кухня"
    assert save("").json() == {"error": "template_name"} == save("ш" * 41).json() == save("а\x00").json()
    assert save("Мастер", "Почта ivanpetrov at mail.ru").json() == {"error": "ask_personal"}
    monkeypatch.setattr(pictures, "MAX_TEMPLATES", 2)
    [_, second] = save("Вторая").json()["picture_templates"]
    assert save("Третья").json() == {"error": "template_limit"} and save("Наша кухня").status_code == 200
    web.delete(f"{URL}/{aid}/picture-templates/{second['id']}", headers=HEADERS)
    gone = web.delete(f"{URL}/{aid}/picture-templates/{t['id']}", headers=HEADERS)
    assert gone.status_code == 200 and gone.json()["picture_templates"] == []
    assert web.delete(f"{URL}/{aid}/picture-templates/нет", headers=HEADERS).status_code == 200


# ---------- промпт публикации (Issue #1954) ----------


def template(web, aid, name="Плоская", text="Плоская иллюстрация, светлый фон"):
    web.post(f"{URL}/{aid}/picture-templates", json={"name": name, "text": text}, headers=HEADERS)
    return next(t["id"] for t in card(web, aid)["picture_templates"] if t["name"] == name)


def prompt(web, aid, style="Плоская иллюстрация", scene="", tpl=None, default=None, channel="tg"):
    return web.put(f"{URL}/{aid}/announcements/{channel}/picture-prompt", headers=HEADERS,
                   json={"style": style, "scene": scene, "template": tpl, "default": default})


def drawn(web, aid, draw, seen=None, channel="tg"):
    """Кнопка «Нарисовать»: уходит промпт, который виден на экране (seen), по умолчанию нынешний."""
    app.dependency_overrides[articles_routes.ai_picture] = lambda: draw
    if seen is None:
        got = card(web, aid)
        p = next(a["picture"] for a in got["announcements"] if a["channel"] == channel)
        usual = [t["text"] for t in got["picture_templates"] if t["id"] == p["default"]]
        seen = p["prompt"] or ({"style": usual[0]} if usual else {})
    return web.post(f"{URL}/{aid}/announcements/{channel}/picture", headers=HEADERS,
                    json={k: seen[k] for k in ("style", "scene") if k in seen})


def panel(got, channel="tg"):
    card = got.json()
    return card["site_picture"] if channel == "site" else card["announcements"][0]["picture"]


def test_saving_a_prompt_is_free_and_keeps_the_consent(post, db):
    web, _, aid = post
    ask(web, aid, Draw())
    approve(web, aid, var_of(db, aid).content_sha256)
    before = shown(web, aid)[0]
    got = prompt(web, aid, " Плоская иллюстрация ", "Склад в Туле")
    assert got.status_code == 200 and len(rows(db)) == 1
    after = got.json()["announcements"][0]
    assert after["picture"]["prompt"] == {"style": "Плоская иллюстрация", "scene": "Склад в Туле"}
    assert after["draft"] == before["draft"] and after["draft"]["approved"] and after["body"] == before["body"]
    assert (after["picture"]["left"], after["picture"]["current"]) == (29, before["picture"]["current"])


def test_picture_is_drawn_by_the_saved_prompt(post, db):
    web, _, aid = post
    assert drawn(web, aid, Draw()).json() == {"error": "ask_empty"}  # ни промпта, ни стиля площадки
    prompt(web, aid, "Плоская иллюстрация", "Склад Ивана Петрова, сайт kuhni.ru")
    draw = Draw()
    got = drawn(web, aid, draw)
    assert got.status_code == 200, got.text
    [sent] = draw.asked
    assert sent.startswith(pictures.RULES)
    parts = [sent.index(x) for x in ("Тема: ", "Пожелание клиента: Плоская иллюстрация", "Склад")]
    assert parts == sorted(parts)
    assert "Петров" not in sent and "kuhni" not in sent
    assert panel(got)["versions"][0]["ask"] == "Плоская иллюстрация\nСклад Ивана Петрова, сайт kuhni.ru"


def asked(*wish):
    return pictures.prompt_of(SimpleNamespace(title="Кухня"), pictures.Wish(*wish)).split("Пожелание клиента: ")[1]


@pytest.mark.parametrize(("first", "then"), [
    *itertools.product(("Фото: доктор", "наш мастер", "На фото Анна", "Портрет: Иван", "отзыв от Романа"),
                       ("Кириллова у окна", "Гук у окна", "Мельник", "петрова у стола")),
    ("Хирург", "Кириллова у окна"), ("Кириллова", "Анна у окна"), ("рисуй Мельник", "Иван"), ("Иванов И.", "П. у окна"),
    ("Кириллова", "И. П. у окна"), ("адрес: улица", "Ленина 5, кв 7"),
    ("проспект", "Мира 5, кв 7"), ("телефон 8 912", "345-67-89 на стене"), ("почта ivan@", "mail.ru на стене")])
def test_two_fields_are_hidden_like_one_text(first, then):
    whole = asked(f"{first} {then}")
    assert asked(first, then) == asked(f"{first}\n{then}") == whole != f"{first} {then}"


def test_ordinary_scene_is_not_taken_for_a_person():
    for scene in ("Барбершоп вечером", "Имплант крупно", "Хоумофис у окна", "Склад с коробками"):
        assert asked("Плоская иллюстрация, светлый фон", scene) == f"Плоская иллюстрация, светлый фон {scene}"


def test_fields_keep_their_own_limits():
    for wish, code in ((("Фон" + "\n" * 900 + "а", ""), "ask_long"), (("Фон", "а\x0cб"), "ask_symbols"),
                       (("", "Кухня"), "ask_empty"), (("Фон", "kuhni.ru"), "ask_empty")):
        with pytest.raises(rewrite.RewriteError) as e:
            asked(*wish)
        assert e.value.code == code
    assert "Кириллова" not in asked("а\n" * 30 + "На фото Анна\nКириллова")  # строк много: все одной фразой


def test_style_of_the_network_is_used_until_the_post_has_its_own(post, db):
    web, _, aid = post
    flat, photo = template(web, aid), template(web, aid, "Фото", "Фотография, дневной свет")
    assert panel(prompt(web, aid, "Плоская", tpl=flat, default=True))["default"] == flat
    db.execute(delete(PicturePrompt))
    db.commit()
    draw = Draw()
    drawn(web, aid, draw)
    assert "Пожелание клиента: Плоская иллюстрация, светлый фон" in draw.asked[0]
    # стиль площадки сменили: публикация со своим промптом рисуется прежним
    prompt(web, aid, "Свой стиль", tpl=flat, default=True)
    template(web, aid, text="Совсем другой стиль")
    db.execute(update(PictureTemplate).values(for_tg=PictureTemplate.id == uuid.UUID(photo)))
    db.commit()
    draw = Draw()
    drawn(web, aid, draw)
    assert "Пожелание клиента: Свой стиль" in draw.asked[0] and "другой" not in draw.asked[0]
    # шаблон удалили: промпт на месте; удалили стиль площадки: умолчания нет
    web.delete(f"{URL}/{aid}/picture-templates/{flat}", headers=HEADERS)
    got = panel(web.delete(f"{URL}/{aid}/picture-templates/{photo}", headers=HEADERS))
    assert got["prompt"] == {"style": "Свой стиль", "scene": ""} and got["default"] is None


def test_unchecking_removes_only_this_style_of_the_network(post):
    web, _, aid = post
    flat, photo = template(web, aid), template(web, aid, "Фото")
    prompt(web, aid, tpl=flat, default=True)
    assert panel(prompt(web, aid, tpl=photo))["default"] == flat  # другой стиль этой публикации, умолчание прежнее
    assert panel(prompt(web, aid, tpl=photo, default=True))["default"] == photo
    assert panel(prompt(web, aid))["default"] == photo
    assert panel(prompt(web, aid, tpl=photo))["default"] == photo  # галочку не трогали: старое окно стиль не снимает
    assert panel(prompt(web, aid, tpl=flat, default=False))["default"] == photo
    assert panel(prompt(web, aid, tpl=photo, default=False))["default"] is None


@pytest.mark.parametrize("style,scene,code", [
    ("", "Склад", "ask_empty"), ("...", "", "ask_empty"), ("ш" * 801, "", "ask_long"), ("Стиль", "ш" * 801, "ask_long"),
    ("kuhni.ru", "", "ask_empty"), ("Стиль", "https://kuhni.ru/a", "ask_empty"), ("Стиль", "а\x00", "ask_symbols"),
    ("Стиль", "Почта ivanpetrov at mail.ru", "ask_personal")])
def test_bad_prompt_is_refused_before_saving(post, db, style, scene, code):
    web, _, aid = post
    assert prompt(web, aid, style, scene).json() == {"error": code}
    assert db.scalar(select(PicturePrompt)) is None


def test_longest_prompt_is_saved_and_drawn(post):
    web, _, aid = post
    assert prompt(web, aid, "ш" * 800, "щ" * 800).status_code == 200
    draw = Draw()
    assert drawn(web, aid, draw).status_code == 200 and "ш" * 800 in draw.asked[0] and "щ" * 800 in draw.asked[0]


def test_default_needs_a_saved_style(post, db):
    web, client, aid = post
    assert prompt(web, aid, default=True).json() == {"error": "template_gone"}
    other = Client(name="Чужой", slug="other")
    db.add(other)
    db.flush()
    theirs = PictureTemplate(client_id=other.id, name="Чужой стиль", text="Чужой")
    db.add(theirs)
    db.commit()
    for tpl in (str(theirs.id), str(uuid.uuid4()), "нет"):
        assert prompt(web, aid, tpl=tpl, default=True).json() == {"error": "template_gone"}
    assert db.scalar(select(PicturePrompt)) is None
    # шаблон удалили в другом окне: сам промпт сохраняется, стиль в нем текстом
    assert panel(prompt(web, aid, "Стиль", tpl=str(theirs.id)))["prompt"] == {"style": "Стиль", "scene": ""}
    assert not db.scalars(select(PictureTemplate).where(PictureTemplate.for_tg | PictureTemplate.for_site)).all()


def test_only_the_prompt_on_the_screen_is_drawn(post, db):
    """Промпт или стиль площадки сменили в другом окне: не рисуем, денег не тратим."""
    web, _, aid = post
    prompt(web, aid, "Стиль А", "Сюжет")
    seen = {"style": "Стиль А", "scene": "Сюжет"}
    prompt(web, aid, "Стиль Б", "Сюжет")
    draw = Draw()
    assert drawn(web, aid, draw, seen).json() == {"error": "prompt_changed"}
    assert drawn(web, aid, draw, {"style": "Стиль Б"}).json() == {"error": "prompt_changed"}
    assert not draw.asked and not rows(db)
    assert drawn(web, aid, draw).status_code == 200


def test_letters_of_two_codes_are_counted_once(post):
    web, _, aid = post
    assert panel(prompt(web, aid, "и\u0306" * 500))["prompt"]["style"] == "й" * 500
    assert drawn(web, aid, Draw()).status_code == 200


@pytest.mark.parametrize("old", [True, False])
def test_style_of_the_platform_with_letters_of_two_codes_is_drawn(post, db, old):
    web, client, aid = post
    flat = template(web, aid, text="Чертеж, линии\u0306")
    if old:  # шаблон сохранен до этой правки
        db.execute(update(PictureTemplate).values(text="Чертеж, лини\u0306"))
        db.commit()
    prompt(web, aid, "Другой", tpl=flat, default=True)
    db.execute(delete(PicturePrompt))
    db.commit()
    assert drawn(web, aid, Draw()).status_code == 200


def test_template_of_one_address_is_refused(post, db):
    web, _, aid = post
    r = web.post(f"{URL}/{aid}/picture-templates", json={"name": "Адрес", "text": "https://kuhni.ru"}, headers=HEADERS)
    assert (r.status_code, r.json()) == (400, {"error": "ask_empty"})
    assert db.scalar(select(PictureTemplate.id)) is None


def test_prompt_of_a_post_is_not_in_the_history_of_the_article(page, db):
    web, client, aid = page

    def kinds():
        return [h["kind"] for h in _history(db, client.id, db.get(Article, aid), [])]

    prompt(web, aid, "Стиль поста")
    assert "picture_prompt_saved" not in kinds()
    prompt(web, aid, "Стиль сайта", channel="site")
    assert kinds().count("picture_prompt_saved") == 1


def test_prompts_and_styles_of_neighbours_do_not_mix(page, db):
    web, client, aid = page
    flat = template(web, aid)
    prompt(web, aid, "Стиль поста", tpl=flat, default=True)
    prompt(web, aid, "Стиль сайта", channel="site")
    other = Client(name="Чужой", slug="other")
    db.add(other)
    db.flush()
    theirs = PictureTemplate(client_id=other.id, name="Чужой стиль", text="Чужой", for_site=True, for_tg=True)
    db.add(theirs)
    db.flush()
    second = content.import_article(db, client.id, dataclasses.replace(file(), slug="second"), now=T0).article_id
    db.commit()
    assert prompt(web, aid, "Стиль поста", tpl=flat, default=True).status_code == 200  # чужой стиль площадки не сняли
    db.refresh(theirs)
    assert theirs.for_site and theirs.for_tg
    mine = card(web, aid)
    assert mine["site_picture"]["prompt"]["style"] == "Стиль сайта" and mine["site_picture"]["default"] is None
    assert mine["announcements"][0]["picture"]["prompt"]["style"] == "Стиль поста"
    beside_ = card(web, second)
    assert beside_["announcements"][0]["picture"]["prompt"] is None
    assert beside_["announcements"][0]["picture"]["default"] == flat and beside_["site_picture"]["default"] is None


def test_prompt_only_while_the_picture_can_change(page, db):
    web, _, aid = page
    assert prompt(web, aid, channel="vk").status_code == 404
    db.execute(update(Publication).where(Publication.channel == "site").values(status="published"))
    db.commit()
    assert prompt(web, aid, channel="site").json() == {"error": "not_decidable"}


# ---------- цена, запрос, выключатель ----------


class Catalog:
    def __init__(self, **image):
        self.pricing = {"prompt": "0.00004", "completion": "0.0003", **image}

    def get(self, *a, **kw):
        body = json.dumps({"data": [{"id": PRICE.model, "pricing": self.pricing}]}).encode()
        return type("R", (), {"status": 200, "truncated": False, "body": body})()


@pytest.mark.parametrize("image,ok", [({"image_output": "0.0033"}, True), ({}, False), ({"image_output": "0"}, False),
                                      ({"image_output": "0.0061"}, False), ({"image": "0.0033"}, False)])
def test_picture_price_must_be_named(image, ok):
    ai_gateway.forget_price()
    try:
        if ok:
            assert ai_gateway.picture_price(KEY, fetcher=Catalog(**image)) == PRICE
        else:
            with pytest.raises(ai_gateway.Unavailable):
                ai_gateway.picture_price(KEY, fetcher=Catalog(**image))
    finally:
        ai_gateway.forget_price()


def answer(url, **usage):
    return {"choices": [{"finish_reason": "stop", "message": {"content": "", "images": [{"image_url": {"url": url}}]}}],
            "usage": usage}


def test_picture_request_and_cost():
    seen = []

    def post(host, path, headers, body, **kw):
        seen.append((body, kw))
        return answer("data:image/png;base64," + base64.b64encode(b"x").decode(), prompt_tokens=100,
                      completion_tokens=1290, cost=5.5)
    assert ai_gateway.picture(KEY, PRICE, "Кухня", post=post) == (b"x", 550)
    [(body, kw)] = seen
    assert body["modalities"] == ["image", "text"] and body["max_tokens"] == ai_gateway.PICTURE_TOKENS
    assert body["messages"] == [{"role": "user", "content": "Кухня"}] and kw["max_body"] == ai_gateway.PICTURE_BODY


@pytest.mark.parametrize("url", ["https://evil.example/x.png", "data:text/html;base64,eA==",
                                 "data:image/png;base64,%%", None])
def test_picture_only_inside_the_answer(url):
    with pytest.raises(ai_gateway.Failed) as e:
        ai_gateway.picture(KEY, PRICE, "Кухня", post=lambda *a, **kw: answer(url))
    assert e.value.code == "bad_answer" and e.value.cost == PRICE.quote(5, ai_gateway.PICTURE_TOKENS)


def test_price_of_a_picture_fits_the_promise():
    """Самая дорогая разрешенная картинка не дороже 15 рублей: в 300 рублей входит от 20."""
    top = ai_gateway.Price("x", ai_gateway.MAX_IN / 1e6, ai_gateway.MAX_PICTURE / 1e6)
    assert pictures.most(top) <= 1500
    part = ("кухня " * 200)[:pictures.MAX_PART]
    longest = pictures.prompt_of(SimpleNamespace(title="Т" * 200), pictures.Wish(part, part))
    assert pictures.most(top) >= top.quote(len(longest), ai_gateway.PICTURE_TOKENS)  # цена в «Ключах ИИ» не занижена


def test_switch_needs_a_price(boss, db):  # noqa: F811
    path = "/api/admin/draft-rewrite/pictures"
    from echo_api import ai_keys
    ai_keys.create(db, db.scalar(select(AppUser).limit(1)), "RouterAI", ai_gateway.BASE_URL, "", KEY, False)
    db.commit()

    def none(key):
        raise ai_gateway.Unavailable("price")
    app.dependency_overrides[admin_routes.picture_price] = lambda: none
    try:
        r = boss.put(path, json={"enabled": True}, headers=HEADERS)
        assert (r.status_code, r.json()) == (409, {"error": "picture_price_unknown"})
        app.dependency_overrides[admin_routes.picture_price] = lambda: lambda key: PRICE
        r = boss.put(path, json={"enabled": True}, headers=HEADERS)
        assert r.json()["pictures"] == {"enabled": True, "kop": pictures.most(PRICE)}
        app.dependency_overrides[admin_routes.picture_price] = lambda: none
        off = boss.put(path, json={"enabled": False}, headers=HEADERS).json()
        assert off["pictures"] == {"enabled": False, "kop": None}
    finally:
        app.dependency_overrides.pop(admin_routes.picture_price, None)
    assert db.scalar(select(func.count()).where(PlatformSetting.key == pictures.ON_KEY)) == 0


def test_original_cover_is_shown(post, db):
    web, _, aid = post
    ask(web, aid, Draw())
    assert web.get(f"{URL}/{aid}/pictures/original").status_code == 404  # своей обложки у поста не было
    scene = sorted(covers._book()["scenes"])[0]
    var_of(db, aid).cover = scene + ": Где ошибаются | с высотой"
    db.commit()
    got = web.get(f"{URL}/{aid}/pictures/original")
    assert got.headers["content-type"] == "image/png" and shown(web, aid)[0]["picture"]["original"]


# ---------- картинка самой статьи ----------


@pytest.fixture
def page(post, db):
    """Статья с текстом на сайте WordPress: такую картинку площадка примет."""
    web, client, aid = post
    db.execute(update(Site).where(Site.client_id == client.id).values(engine="wordpress"))
    db.add(WpCredential(client_id=client.id, site_url="https://kuhni.ru", username="echo", app_password_enc=b"x",
                        status="active"))
    content.import_article(db, client.id, file(), now=T0)
    db.commit()
    return web, client, aid


def card(web, aid):
    return web.get(f"{URL}/{aid}").json()


def put_site(web, aid, picture_id):
    return web.put(f"{URL}/{aid}/announcements/site/picture", json={"id": picture_id}, headers=HEADERS)


def covers_of(db, aid):
    db.expire_all()
    return db.scalars(select(ArticleMedia).where(ArticleMedia.article_id == aid, ArticleMedia.role == "cover")).all()


def test_article_picture_becomes_the_cover_and_waits_for_the_client(page, db):
    web, client, aid = page
    before = card(web, aid)
    assert before["site_picture"] == {"can_draw": True, "left": 30, "current": None, "original": None, "busy": False,
                                      "prompt": None, "default": None, "versions": []} and before["cover"] is None
    db.execute(update(Article).values(status="approved", approved_sha256=Article.content_sha256))
    db.commit()
    got = ask(web, aid, Draw(), "Светлая кухня", "site")
    assert got.status_code == 200, got.text
    a, [row], [cover] = got.json(), rows(db, "done"), covers_of(db, aid)
    assert (cover.sha256, cover.data, cover.alt) == (row.sha256, row.data, "Как выбрать кухню")
    assert a["cover"]["name"] == cover.name and a["blocks"] == before["blocks"] and a["title"] == before["title"]
    assert a["status"] == "in_review" and a["content_sha256"] != before["content_sha256"]
    assert a["site_draft"]["edited"] and not a["site_draft"]["approved"]
    assert a["site_picture"]["current"] == str(row.id) and a["site_picture"]["left"] == 29
    assert a["announcements"][0]["picture"]["versions"] == [] and not a["announcements"][0]["draft"]["edited"]
    art = db.get(Article, aid)
    [image] = publisher.Publisher._images(db, art)
    assert (image.role, image.data) == ("cover", row.data) and publisher.Publisher._markdown(art, (image,))[1] is False
    # система такую версию сама не примет, а файл из репозитория ее не затрет
    assert db.scalar(select(Article.id).where(service_publication.acceptable())) is None
    content.import_article(db, client.id, file(), now=T0)
    db.commit()
    assert [c.sha256 for c in covers_of(db, aid)] == [row.sha256]
    r = web.post(f"{URL}/{aid}/decision", json={"decision": "approve", "content_sha256": a["content_sha256"]},
                 headers=HEADERS)
    assert r.status_code == 200 and r.json()["site_draft"]["approved"] is True
    # новый текст: картинка на месте, но версия другая и снова ждет
    assert rewrite_ask(web, aid, Chat(SHORT), "Короче", "site").status_code == 200
    after = card(web, aid)
    assert after["site_picture"]["current"] == str(row.id) and after["status"] == "in_review"
    assert after["content_sha256"] != a["content_sha256"]


def test_first_cover_of_the_article_can_be_returned(page, db):
    web, client, aid = page
    first = drawing("PNG", (800, 600), "green")
    was = content.ImportedMedia(name="plan.png", role="cover", alt="План кухни", mime="image/png",
                                width=800, height=600,
                                size=len(first), sha256=hashlib.sha256(first).hexdigest(), data=first)
    item = dataclasses.replace(file(MD + "\n\nНовое."), media=(was,))
    content.import_article(db, client.id, item, now=T0)
    db.commit()
    assert card(web, aid)["site_picture"]["original"] == "План кухни"
    sha = card(web, aid)["content_sha256"]
    ask(web, aid, Draw(), channel="site")
    ask(web, aid, Draw(drawing(color="blue")), channel="site")
    one, two = rows(db, "done")
    c = card(web, aid)["site_picture"]
    assert (c["original"], c["current"], len(c["versions"]), c["left"]) == ("План кухни", str(two.id), 2, 28)
    seen = set()
    for picture_id, data in ((str(one.id), one.data), (None, first), (str(two.id), two.data), (None, first)):
        r = put_site(web, aid, picture_id)
        assert r.status_code == 200 and r.json()["site_picture"]["current"] == picture_id
        [cover] = covers_of(db, aid)
        assert cover.data == data
        seen.add(r.json()["content_sha256"])
    assert (cover.name, cover.alt, cover.mime) == ("plan.png", "План кухни", "image/png")
    assert len(seen) == 3 and sha not in seen
    assert len(rows(db, "original")) == 1


def test_cover_of_the_previous_file_is_not_shown(page, db):
    """Клиент нарисовал свою поверх обложки, потом приняли новый файл без обложки: прежней у статьи уже нет."""
    web, client, aid = page
    first = drawing("PNG", (800, 600), "green")
    was = content.ImportedMedia(name="plan.png", role="cover", alt="План кухни", mime="image/png", width=800,
                                height=600, size=len(first), sha256=hashlib.sha256(first).hexdigest(), data=first)
    content.import_article(db, client.id, dataclasses.replace(file(MD + "\n\nНовое."), media=(was,)), now=T0)
    db.commit()
    ask(web, aid, Draw(), channel="site")
    assert card(web, aid)["site_picture"]["original"] == "План кухни"
    db.execute(update(Article).values(withdrawn_at=T0))
    content.import_article(db, client.id, file(MD + "\n\nБез обложки."), now=T0)
    db.commit()
    a = card(web, aid)
    assert a["cover"] is None and a["site_picture"]["current"] is None and a["site_picture"]["original"] is None


def test_article_without_a_cover_goes_back_to_none(page, db):
    web, _, aid = page
    ask(web, aid, Draw(), channel="site")
    assert put_site(web, aid, None).json()["cover"] is None
    assert covers_of(db, aid) == []


def test_only_a_site_that_takes_pictures(page, db):
    """Площадка картинку не примет: рисовать нельзя, а убрать прежнюю можно, иначе статья не выйдет."""
    web, client, aid = page
    ask(web, aid, Draw(), channel="site")
    [row] = rows(db, "done")
    db.execute(update(WpCredential).values(status="needs_action"))
    db.commit()
    draw = Draw()
    assert card(web, aid)["site_picture"]["can_draw"] is False
    assert ask(web, aid, draw, channel="site").json() == {"error": "not_decidable"} and draw.asked == []
    assert put_site(web, aid, None).status_code == 200 and covers_of(db, aid) == []
    assert put_site(web, aid, str(row.id)).json() == {"error": "not_decidable"}


@pytest.mark.parametrize("kind", ["repo", "tilda", "blog"])
def test_only_wordpress_takes_the_picture(page, db, monkeypatch, kind):
    web, _, aid = page
    real = pictures.site_target
    monkeypatch.setattr(pictures, "site_target", lambda *a: {**real(*a), "ready": True, "kind": kind})
    draw = Draw()
    assert card(web, aid)["site_picture"]["can_draw"] is False
    assert ask(web, aid, draw, channel="site").json() == {"error": "not_decidable"} and draw.asked == []


def test_site_and_post_pictures_do_not_mix(page, db):
    web, _, aid = page
    ask(web, aid, Draw(), channel="tg")
    [row] = rows(db, "done")
    assert put_site(web, aid, str(row.id)).status_code == 404 and covers_of(db, aid) == []
    ask(web, aid, Draw(drawing(color="blue")), channel="site")
    assert choose(web, aid, str(rows(db, "done")[1].id)).status_code == 404
    assert var_of(db, aid).picture_id == row.id


def test_article_that_left_keeps_its_cover(page, db):
    web, _, aid = page

    class Slow(Draw):
        def __call__(self, *a):
            db.execute(update(Publication).where(Publication.channel == "site").values(status="published"))
            db.commit()
            return super().__call__(*a)
    assert ask(web, aid, Slow(), channel="site").json() == {"error": "not_decidable"}
    assert covers_of(db, aid) == [] and rows(db)[0].cost_kop == 420
    assert card(web, aid)["site_picture"] is None and put_site(web, aid, None).status_code == 409


def test_article_waits_while_its_picture_is_drawn(page, db):
    web, client, aid = page
    db.add(DraftPicture(client_id=client.id, article_id=aid, channel="site", status="working", day=now().date(),
                        created_at=now()))
    db.commit()
    busy = select(Article.id).where(Article.id == aid, crosspost.rewriting(Article.id, "site", now()))
    assert db.scalar(busy) == aid and card(web, aid)["site_picture"]["busy"] is True


@pytest.mark.parametrize("title,alt", [("Как выбрать <b>кухню</b> [2026]", "Как выбрать b кухню /b 2026"),
                                       ("Б" * 300, "Б" * 200), ("ИИ", "Картинка к статье")])
def test_alt_of_the_article_picture(title, alt):
    assert pictures._alt(title) == alt


def test_heavy_picture_is_pressed_to_the_limit(monkeypatch):
    noise = Picture.effect_noise((1280, 720), 200).convert("RGB")
    out = io.BytesIO()
    noise.save(out, "PNG")
    top = len(pictures.fit(out.getvalue()))
    monkeypatch.setattr(pictures.media, "MAX_FILE", top - 1)
    assert 0 < len(pictures.fit(out.getvalue())) < top
    monkeypatch.setattr(pictures.media, "MAX_FILE", 1000)
    assert pictures.fit(out.getvalue()) is None


def test_next_file_waits_for_the_client_who_drew_the_picture(page, db):
    """Картинку статьи клиент менял сам: и новый файл из репозитория выпускает он, а не система."""
    web, client, aid = page
    ok = select(Article.id).where(service_publication.acceptable())

    def renew(words):
        db.execute(update(Article).values(withdrawn_at=T0))
        content.import_article(db, client.id, file(MD + words), now=T0)
        db.commit()
        return db.scalar(ok)
    kinds = lambda: [h["kind"] for h in web.get(f"{URL}/{aid}/card").json()["history"]]  # noqa: E731
    assert renew("\n\nНовый абзац.") == aid
    ask(web, aid, Draw())  # картинка поста статьи не касается
    assert renew("\n\nДругой абзац.") == aid and "draft_picture_drawn" not in kinds()
    assert ask(web, aid, Draw(), "Светлая кухня", "site").status_code == 200
    assert renew("\n\nТретий абзац.") is None and kinds().count("draft_picture_drawn") == 1


# ---------- соседи: другой клиент и другая статья ----------


def beside(db, art, mine, day):
    """Та же картинка у чужой статьи: стоит обложкой, есть версии, просьбы и прежняя обложка. Все новее наших."""
    later = now() + timedelta(minutes=1)
    for n, (channel, status, data) in enumerate((
            ("site", "done", mine), ("tg", "done", mine), ("site", "original", b"their"), ("site", "working", None),
            ("tg", "working", None))):
        db.add(DraftPicture(client_id=art.client_id, article_id=art.id, channel=channel, status=status, ask="Соседи",
                            data=data, sha256=hashlib.sha256(data).hexdigest() if data else None, day=day,
                            cost_kop=0 if status == "original" else 6000, created_at=later + timedelta(seconds=n)))
    db.add(ArticleMedia(article_id=art.id, client_id=art.client_id, name="their.jpg", role="cover", mime="image/jpeg",
                        width=1280, height=720, size=5, sha256=hashlib.sha256(mine).hexdigest(), alt="Соседи",
                        data=mine))
    db.add(DraftVersion(client_id=art.client_id, article_id=art.id, channel="tg", status="done", ask="Соседи", body="т",
                        cost_kop=6000, day=day, created_at=later))
    db.flush()


def test_neighbours_do_not_mix(page, db):
    """Статьи, картинки, шаблоны и деньги другого клиента и другой статьи не видны и не меняются."""
    web, client, aid = page
    db.add(ArticleMedia(article_id=aid, client_id=client.id, name="a.webp", role="inline", mime="image/webp", width=9,
                        height=9, size=1, sha256="f" * 64, alt="Схема", data=b"x"))
    db.commit()
    ask(web, aid, Draw(), channel="site")
    ask(web, aid, Draw(drawing(color="green")))
    ask(web, aid, Draw(b"no"))
    mine = next(r for r in rows(db, "done") if r.channel == "site")
    before, (kop, asks) = card(web, aid), rewrite._month(db, client.id, now())
    assert (before["site_picture"]["left"], asks) == (28, 2)

    other = Client(name="Чужой", slug="other")
    db.add(other)
    db.flush()
    today = rewrite.moscow_day(now())
    first = today.replace(day=1)
    theirs = db.get(Article, content.import_article(db, other.id, packet(), now=T0).article_id)
    second = db.get(Article, content.import_article(db, client.id, dataclasses.replace(file(), slug="second"),
                                                    now=T0 + timedelta(minutes=1)).article_id)  # в плане после нашей
    beside(db, theirs, mine.data, today)
    beside(db, second, mine.data, first - timedelta(days=1))  # та же компания, прошлый месяц
    for art in (theirs, second):
        db.add(ArticleVariant(client_id=art.client_id, article_id=art.id, channel="tg", body="Соседи",
                              body_sha256="0" * 64, content_sha256="0" * 64))
    for day in (first - timedelta(days=1), (first + timedelta(days=32)).replace(day=1)):
        db.add(DraftPicture(client_id=client.id, article_id=aid, channel="vk", status="failed", cost_kop=29_000,
                            day=day))
    # свои неудачи не вытесняют версии, та же картинка у поста не становится картинкой статьи
    for n in range(pictures.SHOWN + 1):
        db.add(DraftPicture(client_id=client.id, article_id=aid, channel="site", status="failed", day=today,
                            created_at=now() + timedelta(minutes=2 + n)))
    db.add_all(PictureTemplate(client_id=other.id, name=f"Кухня {n}", text="чужое")
               for n in range(pictures.MAX_TEMPLATES))
    db.flush()
    db.execute(update(ArticleVariant).where(ArticleVariant.article_id == aid).values(updated_at=now()))  # наш не первый
    db.commit()
    assert db.scalar(select(crosspost.rewriting(aid, "tg", now()))) is False
    assert db.scalar(select(crosspost.rewriting(second.id, "tg", now()))) is True
    assert db.scalar(select(crosspost.rewriting(second.id, "tg", now() + crosspost.REWRITE_BUSY * 2))) is False

    assert card(web, aid) == before and rewrite._month(db, client.id, now()) == (kop, asks)
    everyone = rewrite.summary(db, now())
    assert (everyone["month_kop"], everyone["clients"]) == (kop + 5 * 6000, 2)

    # чужую картинку и картинку соседней статьи не поставить, свои сделанные раньше на месте
    for art in (theirs, second):
        for r in rows(db, "done"):
            if r.article_id == art.id:
                assert put_site(web, aid, str(r.id)).status_code == 404 == choose(web, aid, str(r.id)).status_code
                assert web.get(f"{URL}/{aid}/pictures/{r.id}").status_code == 404
    for name in ("Кухня 1", "Кухня 2"):
        assert web.post(f"{URL}/{aid}/picture-templates", json={"name": name, "text": "наше"},
                        headers=HEADERS).status_code == 200
    [one, two] = card(web, aid)["picture_templates"]
    web.delete(f"{URL}/{aid}/picture-templates/{one['id']}", headers=HEADERS)
    assert card(web, aid)["picture_templates"] == [two]
    assert db.scalar(select(func.count()).where(PictureTemplate.text == "чужое")) == pictures.MAX_TEMPLATES

    # свою убрали и нарисовали новую: у соседей прежние обложки и строки
    db.add(DraftPicture(client_id=client.id, article_id=aid, channel="tg", status="done", ask="Та же", data=mine.data,
                        sha256=mine.sha256, day=today, created_at=now()))
    db.commit()
    assert card(web, aid)["site_picture"]["current"] == str(mine.id)  # та же картинка у поста, а не у статьи
    assert put_site(web, aid, None).json()["cover"] is None
    assert ask(web, aid, Draw(), channel="site").json() == {"error": "rewrite_busy"}  # у клиента просьба одна сразу
    db.execute(update(DraftPicture).where(DraftPicture.article_id == second.id, DraftPicture.status == "working")
               .values(status="failed"))
    db.commit()
    assert ask(web, aid, Draw(drawing(color="blue")), channel="site").status_code == 200
    art, [cover] = db.get(Article, aid, populate_existing=True), covers_of(db, aid)
    assert art.content_sha256 == sha256_text(  # в версии статьи стоит ее обложка, а не чужая и не рисунок из текста
        "\n".join(["client", str(aid), rewrite_site.text_of(art), "cover " + cover.sha256]))
    for art in (theirs, second):
        [cover] = covers_of(db, art.id)
        assert cover.name == "their.jpg" and len([r for r in rows(db, "original") if r.article_id == art.id]) == 1
        assert var_of(db, art.id).body == "Соседи"


# ---------- две вкладки одного человека ----------


class Slow:
    """Нейросеть, которая отвечает по команде теста."""

    def __init__(self, ready):
        self.ready, self.asked, self.answer = ready, threading.Event(), threading.Event()

    def __call__(self, *given):
        self.asked.set()
        assert self.answer.wait(20)
        return self.ready(*given)


@pytest.mark.parametrize("step", ["call", "rewrite", "picture"])
def test_post_and_channel_in_two_tabs(post, db, step):
    """В одной вкладке человек подключает канал: держит свою строку и ждет замок клиента. В другой меняет пост или
    получает оплаченный ответ нейросети. Раньше обе стороны ждали друг друга, и база отменяла одну: ответ 500."""
    web, client, aid = post
    cid, uid = client.id, db.scalar(select(Membership.user_id).where(Membership.client_id == client.id))
    connect = act(db, lambda s: crosspost.lock_change(s, [cid], uid))
    if step == "call":
        def change():
            return web.put(f"{URL}/{aid}/announcements/tg/call", json={"text": "Пишите нам"}, headers=HEADERS)
        _, got = meet(db, connect, "pg_advisory_xact_lock", change)
    else:
        press, slow = (rewrite_ask, Slow(Chat())) if step == "rewrite" else (ask, Slow(Draw()))
        with ThreadPoolExecutor(1) as pool:
            job = pool.submit(press, web, aid, slow)
            assert slow.asked.wait(20)

            def change():
                slow.answer.set()
                return job.result(timeout=20)
            _, got = meet(db, connect, "pg_advisory_xact_lock", change)
    assert got.status_code == 200, got.text
