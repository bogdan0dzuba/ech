"""Картинки статьи в адаптере WordPress (Issue #806, docs/ARTICLE-MEDIA.md, раздел 6): загрузка в медиатеку до записи,
метка в описании файла против дублей, обложка, подстановка адресов, сбои до создания записи. Поддельный WordPress."""
import hashlib
import json

import httpx
import pytest
from test_publishing_wordpress import (
    SITE,
    FakeWordPress,
    make,
    mark,
)

from echo_api.publishing import media
from echo_api.publishing.base import ArticlePayload, Image, NotSent, Outgoing, Rejected, Unknown
from echo_api.publishing.channels import WordPressChannel

KEY = "echo-1-1"
SLUG = "kak-vybrat-kuhnyu"
DATA = {"schema.webp": b"RIFF....WEBPschema", "hero.jpg": b"\xff\xd8\xff\xe0hero"}


def image(name, role="inline", alt="Подпись картинки статьи"):
    data = DATA[name]
    mime = "image/webp" if name.endswith("webp") else "image/jpeg"
    return Image(name=name, role=role, mime=mime, width=800, height=600, sha256=hashlib.sha256(data).hexdigest(),
                 alt=alt, data=data)


def article(images=(), html=None):
    html = html or '<p>Первый абзац.</p><p><img src="echo-media:schema.webp" alt="Подпись картинки статьи" ' \
                   'width="800" height="600" loading="lazy"></p>'
    return ArticlePayload(key=KEY, slug=SLUG, title="Как выбрать кухню", html=html, images=tuple(images))


class MediaWordPress(FakeWordPress):
    """К поддельной площадке добавлены медиатека и чтение записи."""

    def __init__(self):
        super().__init__()
        self.media = []
        self.fail_media = None      # None | 'connect' | 'timeout' | http-код | 'no_json'
        self.fail_search = None
        self.post_overrides = {}    # изменения записи при создании (то, что сделал сайт)

    def __call__(self, request):
        path = request.url.path
        if path.endswith("/media") and request.method == "POST":
            return self._upload(request)
        if path.endswith("/media") and request.method == "GET":
            if self.fail_search:
                return httpx.Response(self.fail_search, json={"code": "x"})
            q = dict(request.url.params)
            hits = [{k: v for k, v in m.items() if not k.startswith("_")} for m in self.media
                    if q.get("search", "") in m["description"]["raw"]]
            return httpx.Response(200, json=hits, headers={"X-WP-TotalPages": "1"})
        if request.method == "GET" and "/posts/" in path:
            self.requests.append(request)
            pid = int(path.rsplit("/", 1)[1])
            post = next(p for p in self.posts if p["id"] == pid)
            return httpx.Response(200, json=post)
        return super().__call__(request)

    def _upload(self, request):
        self.requests.append(request)
        if self.fail_media == "connect":
            raise httpx.ConnectError("refused")
        if self.fail_media == "timeout":
            raise httpx.ReadTimeout("slow")
        if isinstance(self.fail_media, int):
            return httpx.Response(self.fail_media, json={"code": "rest_cannot_create"}, headers={"Retry-After": "5"})
        if self.fail_media == "no_json":
            return httpx.Response(201, text="<html>")
        q = dict(request.url.params)
        item = {"id": 100 + len(self.media), "alt_text": q.get("alt_text", ""),
                "description": {"raw": q.get("description", "")},
                "source_url": "%s/wp-content/uploads/2026/12/%s" % (SITE, request.headers["content-disposition"].split('"')[1]),
                "_body": request.content, "_type": request.headers.get("content-type")}
        self.media.append(item)
        return httpx.Response(201, json={k: v for k, v in item.items() if not k.startswith("_")})

    def _post(self, request):
        res = super()._post(request)
        data = json.loads(request.content)
        if res.status_code == 201:
            post = self.posts[-1]
            post["featured_media"] = data.get("featured_media", 0)
            post["content"] = {"raw": data["content"]}
            post.update(self.post_overrides)
        return res


@pytest.fixture
def wp():
    return MediaWordPress()


def test_images_are_uploaded_before_post_with_alt_marker_and_exact_bytes(wp):
    schema, hero = image("schema.webp"), image("hero.jpg", role="cover", alt="Кухня в светлых тонах")
    res = make(wp).publish(article([hero, schema]))
    kinds = [(r.method, r.url.path.rsplit("/", 1)[1]) for r in wp.requests]
    assert kinds.index(("POST", "posts")) > max(i for i, k in enumerate(kinds) if k == ("POST", "media"))
    by_name = {m["source_url"].rsplit("-", 1)[1]: m for m in wp.media}
    m = by_name["schema.webp"]
    assert m["_body"] == DATA["schema.webp"] and m["_type"] == "image/webp" and m["alt_text"] == "Подпись картинки статьи"
    assert m["source_url"].endswith("/%s-schema.webp" % SLUG)
    assert m["description"]["raw"].startswith("<!-- ref:") and "echo-1-1" not in m["description"]["raw"]
    assert by_name["hero.jpg"]["alt_text"] == "Кухня в светлых тонах"
    assert res.external_id == "10"


def test_post_has_substituted_addresses_and_featured_media(wp):
    schema, hero = image("schema.webp"), image("hero.jpg", role="cover", alt="Кухня в светлых тонах")
    make(wp).publish(article([hero, schema]))
    sent = json.loads([r for r in wp.requests if r.url.path.endswith("/posts") and r.method == "POST"][0].content)
    assert "echo-media:" not in sent["content"]
    assert 'src="%s/wp-content/uploads/2026/12/%s-schema.webp"' % (SITE, SLUG) in sent["content"]
    hero_id = next(m["id"] for m in wp.media if m["source_url"].endswith("hero.jpg"))
    assert sent["featured_media"] == hero_id and sent["content"].startswith(mark(KEY))


def test_article_without_cover_has_no_featured_media_and_without_images_nothing_is_uploaded(wp):
    make(wp).publish(article([image("schema.webp")]))
    sent = json.loads([r for r in wp.requests if r.method == "POST" and r.url.path.endswith("/posts")][0].content)
    assert "featured_media" not in sent
    wp2 = MediaWordPress()
    make(wp2).publish(ArticlePayload(key=KEY, slug=SLUG, title="Как выбрать кухню", html="<p>Текст</p>"))
    assert wp2.media == [] and all("/media" not in r.url.path for r in wp2.requests)


def test_retry_reuses_uploaded_media_by_marker_without_duplicates(wp):
    imgs = [image("schema.webp")]
    wp.fail_post = "timeout_before"
    ad = make(wp)
    with pytest.raises(Unknown):
        ad.publish(article(imgs))
    assert len(wp.media) == 1
    wp.fail_post = None
    ad.publish(article(imgs))
    assert len(wp.media) == 1                                              # файл найден по метке, не загружен второй раз


def test_changed_picture_bytes_is_uploaded_again(wp):
    ad = make(wp)
    ad.publish(article([image("schema.webp")]))
    DATA["schema.webp"], old = b"RIFF....WEBPnew-bytes", DATA["schema.webp"]
    try:
        wp.posts.clear()
        ad.publish(article([image("schema.webp")]))
    finally:
        DATA["schema.webp"] = old
    assert len(wp.media) == 2


def test_cover_that_is_also_inline_is_uploaded_once(wp):
    both = [image("schema.webp"), image("schema.webp", role="cover")]
    make(wp).publish(article(both))
    assert len(wp.media) == 1


@pytest.mark.parametrize("how,exc", [("connect", NotSent), ("timeout", NotSent), (500, NotSent), (429, NotSent),
                                     ("no_json", NotSent), (403, Rejected), (413, Rejected)])
def test_upload_failure_is_reported_before_post_creation(wp, how, exc):
    wp.fail_media = how
    with pytest.raises(exc) as e:
        make(wp).publish(article([image("schema.webp")]))
    assert wp.posts == []                                                 # записи нет
    assert "abcd EFGH" not in str(e.value)                                # пароль приложения в тексте ошибки не виден


def test_retry_after_is_passed_on_429(wp):
    wp.fail_media = 429
    with pytest.raises(NotSent) as e:
        make(wp).publish(article([image("schema.webp")]))
    assert e.value.retry_after == 5


def test_unresolved_reference_stops_before_post(wp):
    html = '<p><img src="echo-media:other.png" alt="Подпись картинки"></p>'
    with pytest.raises(media.MediaUnresolved):
        make(wp).publish(article([image("schema.webp")], html=html))
    assert wp.posts == []


def test_site_changed_post_is_unknown_not_published(wp):
    wp.post_overrides = {"status": "pending"}
    with pytest.raises(Unknown):
        make(wp).publish(article([image("schema.webp")]))
    wp2 = MediaWordPress()
    wp2.post_overrides = {"featured_media": 0}
    with pytest.raises(Unknown):
        make(wp2).publish(article([image("schema.webp"), image("hero.jpg", role="cover", alt="Кухня в светлых тонах")]))


def test_channel_supports_media_and_hands_images_to_adapter(wp):
    ad = make(wp)
    channel = WordPressChannel(ad, SITE)
    assert channel.supports_media is True
    fields = Outgoing.__dataclass_fields__
    assert "images" in fields and "markdown" in fields


def test_search_failure_with_access_error_is_rejected(wp):
    wp.fail_search = 403
    with pytest.raises(Rejected):
        make(wp).publish(article([image("schema.webp")]))
