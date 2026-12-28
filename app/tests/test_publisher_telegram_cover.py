"""Обложка статьи и поста до multipart-запроса Telegram (Issue #1130, #1771)."""
import hashlib
import json
from dataclasses import replace
from email import policy
from email.parser import BytesParser

import pytest
from sqlalchemy import select
from test_publisher import (
    SECRET,
    T0,
    FakeChannel,
    FakeClock,
    Platform,
    Source,
    c,
    consent,
    make_client,
    new_article,
    pub,
    publisher,
    variant,
)
from test_telegram_publisher import TEMPLATE, TOKEN

from echo_api.models import ArticleMedia, ArticleVariant
from echo_api.publishing import covers
from echo_api.publishing.channels import TelegramChannel
from echo_api.telegram_publisher import TelegramApi, TelegramConfig

PHOTO = b"\x89PNG\r\n\x1a\n" + b"test-cover"


def media_row(cid, aid, role, data=PHOTO, width=1200, height=630, corrupt=False):
    digest = hashlib.sha256(data).hexdigest()
    return ArticleMedia(client_id=cid, article_id=aid, name=role + ".png", role=role, mime="image/png",
                        width=width, height=height, size=len(data), sha256="0" * 64 if corrupt else digest,
                        alt="Кухня", data=data)


@pytest.mark.parametrize("case", ["cover", "inline", "wide", "corrupt", "long"])
def test_publisher_sends_only_verified_telegram_cover(db, case):
    cid = make_client(db)
    # развернутый пост для Дзена в подпись к фото не входит: уходит целиком, картинка внутри оформленного сообщения
    text = TEMPLATE.replace("{{article_url}}", "полезный совет " * (130 if case == "long" else 0) + "{{article_url}}")
    aid = new_article(db, cid, variants=[variant("tg", text)])
    var = db.scalar(select(ArticleVariant).where(ArticleVariant.article_id == aid))
    assert c.approve_variant(db, cid, aid, "tg", var.content_sha256, role="client", now=T0,
                             user_id=consent(db, cid, "-1001234567890"))
    site = pub(db, aid)
    site.status, site.url = "published", "https://kuhni.ru/kak-vybrat/"
    db.add(media_row(cid, aid, "inline", data=b"inline", corrupt=case == "cover"))
    if case != "inline":
        db.add(media_row(cid, aid, "cover", width=4000 if case == "wide" else 1200,
                         height=1 if case == "wide" else 630, corrupt=case == "corrupt"))
    db.commit()
    calls = []

    def transport(path, body, content_type=None):
        calls.append((path.rsplit("/", 1)[-1], body, content_type))
        return 200, json.dumps({"ok": True, "result": {"message_id": 100}}).encode()

    class RecordingChannel(TelegramChannel):
        def publish(self, item):
            self.item = item
            return super().publish(item)

    ch = RecordingChannel(TelegramApi(TelegramConfig(TOKEN), transport), "-1001234567890", SECRET)
    publisher(Source(tg=ch), FakeClock(), page_ok=lambda url: True).run_once()
    row = pub(db, aid, "tg")
    if case == "corrupt":
        assert row.status == "failed" and row.last_reason == "media_hash_mismatch" and not calls
        return
    assert row.status == "published" and len(calls) == 1, (row.last_reason, calls)
    assert all(image.role == "cover" for image in ch.item.images)
    method, body, content_type = calls[0]
    if case == "cover":
        assert ch.item.images[0].data == PHOTO and method == "sendPhoto"
        msg = BytesParser(policy=policy.default).parsebytes(
            ("Content-Type: " + content_type + "\r\nMIME-Version: 1.0\r\n\r\n").encode() + body)
        parts = {part.get_param("name", header="content-disposition"): part for part in msg.iter_parts()}
        assert parts["photo"].get_payload(decode=True) == PHOTO
        assert parts["photo"].get_filename() == "cover.png"
        assert "https://kuhni.ru/" in parts["caption"].get_payload(decode=True).decode()
    elif case == "long":
        assert method == "sendRichMessage" and PHOTO in body
        assert body.decode("utf-8", "replace").count("полезный совет") == 130
    else:
        assert method == "sendMessage" and "полезный совет" not in json.loads(body)["text"]


def test_cover_is_not_passed_to_a_channel_without_pictures(db):
    """ВКонтакте картинок не берет: обложка статьи не должна превращать анонс в отказ media_unsupported."""
    cid = make_client(db)
    aid = new_article(db, cid, variants=[variant("vk", TEMPLATE)])
    var = db.scalar(select(ArticleVariant).where(ArticleVariant.article_id == aid))
    user = consent(db, cid, "vk:1", channel="vk")
    assert c.approve_variant(db, cid, aid, "vk", var.content_sha256, role="client", now=T0, user_id=user)
    site, row = pub(db, aid), pub(db, aid, "vk")
    site.status, site.url, row.mode = "published", "https://kuhni.ru/kak-vybrat/", "auto"
    db.add(media_row(cid, aid, "cover"))
    db.commit()
    vk = FakeChannel(Platform(), channel="vk", target="vk:1", auto=False)
    publisher(Source(vk=vk), FakeClock(), page_ok=lambda url: True).run_once()
    assert pub(db, aid, "vk").status == "published" and vk.items[0].images == ()


COVER = "truck: Сайт переехал. | А страницы?"


def post_with_cover(db, answers, *, long=False, cover=COVER, article_cover=False):
    """Пост с обложкой через настоящий публикатор. answers: (HTTP-статус, ok) по порядку; -> (строка, вызовы)."""
    cid = make_client(db)
    extra = "полезный <совет> & " * (100 if long else 0) + "\n\n[Таблица]({{article_url}})"
    text = TEMPLATE.replace("{{article_url}}", extra)
    aid = new_article(db, cid, variants=[replace(variant("tg", text), cover=cover)])
    var = db.scalar(select(ArticleVariant).where(ArticleVariant.article_id == aid))
    assert c.approve_variant(db, cid, aid, "tg", var.content_sha256, role="client", now=T0,
                             user_id=consent(db, cid, "-1001234567890"))
    site = pub(db, aid)
    site.status, site.url = "published", "https://kuhni.ru/kak-vybrat/"
    if article_cover:
        db.add(media_row(cid, aid, "cover"))
    db.commit()
    calls, queue = [], list(answers)

    def transport(path, body, content_type=None):
        fields = {}
        if content_type:
            msg = BytesParser(policy=policy.default).parsebytes(
                ("Content-Type: " + content_type + "\r\nMIME-Version: 1.0\r\n\r\n").encode() + body)
            fields = {p.get_param("name", header="content-disposition"): p.get_payload(decode=True)
                      for p in msg.iter_parts()}
        calls.append((path.rsplit("/", 1)[-1], fields or json.loads(body)))
        status, ok = queue.pop(0)
        reply = {"ok": ok, "result": {"message_id": 100}, "description": "Bad Request: PHOTO_INVALID"}
        return status, b"<html>" if ok is None else json.dumps(reply).encode()

    channel = TelegramChannel(TelegramApi(TelegramConfig(TOKEN), transport), "-1001234567890", SECRET)
    publisher(Source(tg=channel), FakeClock(), page_ok=lambda url: True).run_once()
    return pub(db, aid, "tg"), calls


def test_short_post_goes_as_photo_with_its_own_cover(db):
    row, calls = post_with_cover(db, [(200, True)])
    assert row.status == "published" and [m for m, _ in calls] == ["sendPhoto"]
    assert calls[0][1]["photo"] == covers.render(COVER, "kak-vybrat")  # та же картинка, что у команды cover автора
    assert "Таблица" in calls[0][1]["caption"].decode()


def test_long_post_goes_with_cover_in_one_rich_message(db):
    row, calls = post_with_cover(db, [(200, True)], long=True)
    assert row.status == "published" and [m for m, _ in calls] == ["sendRichMessage"]
    fields = calls[0][1]
    message = json.loads(fields["rich_message"])
    assert fields["cover"].startswith(b"\x89PNG") and fields["chat_id"] == b"-1001234567890"
    assert message["media"] == [{"id": "cover", "media": {"type": "photo", "media": "attach://cover"}}]
    assert message["html"].startswith('<img src="tg://photo?id=cover"/>'
                                      '<p><b>Как выбрать кухню: таблица размеров</b></p><p>Размеры')
    assert "полезный &lt;совет&gt; &amp; " in message["html"]
    assert "• таблица размеров модулей<br>• расчет" in message["html"]
    assert message["html"].count("<a href=") == 1 and "utm_source=tg&amp;" in message["html"]
    assert message["html"].endswith(">Таблица</a></p>")


@pytest.mark.parametrize("long", [False, True])
@pytest.mark.parametrize("status", [400, 404, 413])
def test_refused_cover_does_not_lose_the_post(db, long, status):
    row, calls = post_with_cover(db, [(status, False), (200, True)], long=long)
    assert row.status == "published" and len(calls) == 2
    assert [m for m, _ in calls] == ["sendRichMessage" if long else "sendPhoto", "sendMessage"]
    assert "Таблица" in calls[1][1]["text"]


@pytest.mark.parametrize("long", [False, True])
@pytest.mark.parametrize(("status", "state"), [(502, "unknown"), (429, "pending"), (403, "failed"), (401, None)])
def test_only_a_refused_picture_is_followed_by_a_second_message(db, long, status, state):
    """Неясный исход: пост мог выйти. Лимит и отказ по доступу: вторая отправка получила бы то же."""
    row, calls = post_with_cover(db, [(status, False)], long=long)
    assert len(calls) == 1 and row.status == (state or row.status) != "published"


@pytest.mark.parametrize("long", [False, True])
@pytest.mark.parametrize("status", [404, 413])
def test_strange_page_with_a_refusal_code_is_not_a_refusal(db, long, status):
    """Код отказа, но ответил не Telegram (прокси): пост мог выйти, второго не шлем."""
    row, calls = post_with_cover(db, [(status, None)], long=long)
    assert row.status == "unknown" and len(calls) == 1


def test_undrawn_cover_does_not_hold_the_post(db):
    row, calls = post_with_cover(db, [(200, True)], cover="unknown-scene: Слова")
    assert row.status == "published" and [m for m, _ in calls] == ["sendMessage"]


def test_undrawn_cover_gives_way_to_the_cover_of_the_article(db):
    row, calls = post_with_cover(db, [(200, True)], cover="unknown-scene: Слова", article_cover=True)
    assert row.status == "published" and calls[0][0] == "sendPhoto" and calls[0][1]["photo"] == PHOTO
