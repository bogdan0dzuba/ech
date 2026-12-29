"""Картинка поста по описанию клиента (publishing/pictures.py): пределы, согласие, отправка, шаблоны. Без сети."""
import base64
import hashlib
import io
import json
from datetime import timedelta

import pytest
from PIL import Image as Picture
from PIL import ImageDraw
from sqlalchemy import func, select, update
from test_article_announcements_api import URL, packet, shown
from test_client_invites import boss, box  # noqa: F401
from test_draft_rewrite import HEADERS, KEY, Chat, approve, sample, var_of, world  # noqa: F401
from test_draft_rewrite import ask as rewrite_ask
from test_publisher import T0

from echo_api import admin_routes, ai_gateway, articles_routes
from echo_api.main import app
from echo_api.models import AppUser, Client, DraftPicture, DraftVersion, PictureTemplate, PlatformSetting, now
from echo_api.publishing import content, covers, crosspost, pictures, rewrite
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
                                 "versions": []}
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
    for channel in ("vk", "threads", "site", "dzen"):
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
    db.execute(update(DraftPicture).values(client_id=other.id, article_id=foreign))
    db.add(PictureTemplate(client_id=other.id, name="Чужой", text="т"))
    db.commit()
    assert web.get(f"{URL}/{aid}/pictures/{row.id}").status_code == 404 == choose(web, aid, str(row.id)).status_code
    assert web.get(f"{URL}/{aid}").json()["picture_templates"] == []
    their = db.scalar(select(PictureTemplate.id))
    web.delete(f"{URL}/{aid}/picture-templates/{their}", headers=HEADERS)
    assert db.scalar(select(func.count()).select_from(PictureTemplate)) == 1


@pytest.mark.parametrize("text,code", [("", "ask_empty"), ("Мастер Иван Петров у стола", "ask_personal"),
                                       ("Кухня. " * 100, "ask_long"), ("Кухня\x00", "ask_symbols")])
def test_ask_is_checked_before_paying(post, db, text, code):
    web, _, aid = post
    draw = Draw()
    assert ask(web, aid, draw, text).json() == {"error": code} and not draw.asked and not rows(db)


def test_off_and_limits(post, db):
    web, client, aid = post
    draw = Draw()
    asked = pictures.prompt_of(db.get(articles_routes.Article, aid), "Кухня")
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
    img.save(out, "JPEG", exif=exif)
    assert not Picture.open(io.BytesIO(pictures.fit(out.getvalue()))).getexif()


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
    assert save("Мастер", "Мастер Иван Петров").json() == {"error": "ask_personal"}
    monkeypatch.setattr(pictures, "MAX_TEMPLATES", 1)
    assert save("Вторая").json() == {"error": "template_limit"} and save("Наша кухня").status_code == 200
    gone = web.delete(f"{URL}/{aid}/picture-templates/{t['id']}", headers=HEADERS)
    assert gone.status_code == 200 and gone.json()["picture_templates"] == []
    assert web.delete(f"{URL}/{aid}/picture-templates/нет", headers=HEADERS).status_code == 200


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
