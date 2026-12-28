"""Обложка из базы до multipart-запроса Telegram (Issue #1130)."""
import hashlib
import json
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
    # развернутый пост для Дзена в подпись к фото не входит: уходит целиком текстом, без обложки
    text = TEMPLATE.replace("{{article_url}}", "полезный совет " * 130 + "{{article_url}}") if case == "long" else TEMPLATE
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
    else:
        assert method == "sendMessage" and "text" in json.loads(body)
        assert json.loads(body)["text"].count("полезный совет") == (130 if case == "long" else 0)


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
