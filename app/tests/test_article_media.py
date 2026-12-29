"""Картинки статьи (Issue #806, docs/ARTICLE-MEDIA.md): проверка файлов, ссылки в тексте, хеш версии, импорт, передача
публикатору, кабинет. Файлы синтетические (Pillow), клиент kuhni, ничего реального."""
import hashlib
import io
import os
import zlib

import pytest
from PIL import Image
from sqlalchemy import select
from test_publisher import (
    FakeChannel,
    FakeClock,
    Platform,
    Source,
    approve,
    make_client,
    new_article,
    pub,
    publisher,
)
from test_publishing_import import BRIEF_FULL, MERGE, NOW, card, export_brief, pa

from echo_api.models import Article, ArticleMedia, Publication
from echo_api.publishing import content as c
from echo_api.publishing import media
from echo_api.publishing.importer import ImportFileError, import_tree
from echo_api.publishing.mdrender import render_markdown

STEM = "01-kak-vybrat"
PAST = "2026-12-09"  # раньше начала FakeClock (10.12): календарь статьи наступил


def png_bytes(size=(800, 600), color=(200, 30, 30), **save):
    buf = io.BytesIO()
    Image.new("RGB", size, color).save(buf, "PNG", **save)
    return buf.getvalue()


def image_bytes(fmt="WEBP", size=(800, 600), color=(30, 90, 200), **save):
    buf = io.BytesIO()
    Image.new("RGB", size, color).save(buf, fmt, **save)
    return buf.getvalue()


def gps_exif():
    exif = Image.new("RGB", (8, 8)).getexif()
    gps = exif.get_ifd(0x8825)
    gps.update({1: "N", 2: (55.0, 45.0, 0.0), 3: "E", 4: (37.0, 37.0, 0.0)})
    return exif


ALT = "Таблица размеров кухонь по помещениям"


def article_dir(root, month="2026-12"):
    d = root / "content" / "kuhni" / month
    d.mkdir(parents=True, exist_ok=True)
    return d


def write_article(root, body, files=None, **over):
    """Статья 01-kak-vybrat.md и каталог 01-kak-vybrat.media с файлами {имя: байты}."""
    d = article_dir(root)
    p = d / (STEM + ".md")
    p.write_text(card(**over) + body, encoding="utf-8")
    if files is not None:
        m = d / (STEM + ".media")
        m.mkdir(exist_ok=True)
        for name, data in files.items():
            (m / name).write_bytes(data)
    return p


def inline(name="schema.webp", alt=ALT):
    return "Первый абзац статьи о выборе кухни.\n\n![%s](%s.media/%s)\n\nВторой абзац.\n" % (alt, STEM, name)


@pytest.fixture
def cid(db):
    client_id = make_client(db, slug="kuhni")
    export_brief(db, client_id, sha=BRIEF_FULL)
    return client_id


def run_import(root, **kw):
    from echo_api.database import session_factory

    kw.setdefault("merge_sha", MERGE)
    kw.setdefault("now", NOW)
    return import_tree(session_factory(), "kuhni", root / "content" / "kuhni", **kw)


def stored(db, slug="kak-vybrat"):
    return db.scalar(select(Article).where(Article.slug == slug).execution_options(populate_existing=True))


def media_rows(db, article_id):
    return list(db.scalars(select(ArticleMedia).where(ArticleMedia.article_id == article_id)
                           .order_by(ArticleMedia.role, ArticleMedia.name).execution_options(populate_existing=True)))


# ---------- файлы ----------

@pytest.mark.parametrize("fmt,name,mime", [("WEBP", "a.webp", "image/webp"), ("JPEG", "a.jpg", "image/jpeg"),
                                           ("JPEG", "a.jpeg", "image/jpeg"), ("PNG", "a.png", "image/png")])
def test_valid_files_are_accepted_with_size_and_hash(fmt, name, mime):
    data = image_bytes(fmt)
    f = media.inspect(name, data)
    assert (f.mime, f.width, f.height, f.size) == (mime, 800, 600, len(data))
    assert f.sha256 == hashlib.sha256(data).hexdigest() and f.data == data


@pytest.mark.parametrize("name,data,code", [
    ("A.webp", image_bytes(), "media_name"),
    ("a_b.webp", image_bytes(), "media_name"),
    ("a.gif", image_bytes("GIF"), "media_name"),
    ("a.svg", b"<svg xmlns='http://www.w3.org/2000/svg'/>", "media_name"),
    ("a.png", image_bytes("WEBP"), "media_format"),          # формат по заголовку не совпал с расширением
    ("a.webp", b"not an image", "media_format"),
    ("a.webp", image_bytes(size=(599, 600)), "media_dimensions"),
    ("a.webp", image_bytes(size=(4001, 700)), "media_dimensions"),
    ("a.webp", image_bytes(size=(700, 4001)), "media_dimensions"),
    ("a.jpg", image_bytes("JPEG", exif=gps_exif()), "media_gps"),
    ("a.webp", image_bytes("WEBP", exif=gps_exif()), "media_gps"),
])
def test_bad_files_are_refused(name, data, code):
    with pytest.raises(media.MediaError) as e:
        media.inspect(name, data)
    assert e.value.code == code


def test_animated_files_are_refused():
    frames = [Image.new("RGB", (800, 600), (i * 40, 0, 0)) for i in range(3)]
    for fmt, name in (("WEBP", "a.webp"), ("PNG", "a.png")):
        buf = io.BytesIO()
        frames[0].save(buf, fmt, save_all=True, append_images=frames[1:], duration=100)
        with pytest.raises(media.MediaError) as e:
            media.inspect(name, buf.getvalue())
        assert e.value.code == "media_animated"


def test_truncated_file_and_big_file_are_refused():
    data = image_bytes("PNG")
    with pytest.raises(media.MediaError) as e:
        media.inspect("a.png", data[: len(data) // 2])
    assert e.value.code == "media_format"
    noise = Image.frombytes("RGB", (900, 900), os.urandom(900 * 900 * 3))
    buf = io.BytesIO()
    noise.save(buf, "PNG")
    assert len(buf.getvalue()) > media.MAX_FILE
    with pytest.raises(media.MediaError) as e:
        media.inspect("a.png", buf.getvalue())
    assert e.value.code == "media_size"


def test_directory_limits_and_links(tmp_path):
    d = tmp_path / "x.media"
    assert media.load_dir(d) == {}                                   # нет каталога: картинок нет
    d.mkdir()
    for i in range(11):
        (d / ("p%d.webp" % i)).write_bytes(image_bytes(color=(i, i, i)))
    with pytest.raises(media.MediaError) as e:
        media.load_dir(d)
    assert e.value.code == "media_count"
    for f in d.iterdir():
        f.unlink()
    (d / "sub").mkdir()
    with pytest.raises(media.MediaError) as e:
        media.load_dir(d)
    assert e.value.code == "media_dir"                              # вложенный каталог
    (d / "sub").rmdir()
    (d / "real.webp").write_bytes(image_bytes())
    (d / "link.webp").symlink_to(d / "real.webp")
    with pytest.raises(media.MediaError) as e:
        media.load_dir(d)
    assert e.value.code == "media_dir"                              # символическая ссылка
    (d / "link.webp").unlink()
    os.link(d / "real.webp", d / "hard.webp")
    with pytest.raises(media.MediaError) as e:
        media.load_dir(d)
    assert e.value.code == "media_dir"                              # жесткая ссылка
    link_dir = tmp_path / "y.media"
    link_dir.symlink_to(d)
    with pytest.raises(media.MediaError) as e:
        media.load_dir(link_dir)
    assert e.value.code == "media_dir"                              # каталог это ссылка


def test_total_size_limit(tmp_path):
    d = tmp_path / "x.media"
    d.mkdir()
    for i in range(6):
        noise = Image.frombytes("RGB", (700, 700), os.urandom(700 * 700 * 3))
        buf = io.BytesIO()
        noise.save(buf, "JPEG", quality=100)
        assert media.MAX_TOTAL / 6 < len(buf.getvalue()) < media.MAX_FILE, len(buf.getvalue())
        (d / ("n%d.jpg" % i)).write_bytes(buf.getvalue())
    with pytest.raises(media.MediaError) as e:
        media.load_dir(d)
    assert e.value.code == "media_total"


# ---------- ссылки в тексте, обложка, подписи ----------

def files(*names):
    return {n: media.inspect(n, image_bytes()) for n in names}


@pytest.mark.parametrize("alt,ok", [
    (ALT, True), ("Схема", True), ("abcd", False), ("x" * 201, False), ("a" * 200, True), ("схема <b>", False),
    ("схема [1]", False), ("schema.webp", False), ("schema", False), ("SCHEMA.WEBP", False)])
def test_alt_rules(alt, ok):
    assert (media.check_alt(alt, "schema.webp") == "") is ok


def test_uses_reads_images_and_cover():
    body = inline() + "\n![%s](%s.media/schema.webp)\n" % (ALT, STEM)  # та же картинка с той же подписью дважды
    meta = {"cover": "hero.webp", "cover_alt": "Кухня в светлых тонах"}
    got = media.uses(STEM, meta, body, files("schema.webp", "hero.webp"))
    assert [(u.name, u.role, u.alt) for u in got] == [("schema.webp", "inline", ALT),
                                                      ("hero.webp", "cover", "Кухня в светлых тонах")]


@pytest.mark.parametrize("body,meta,have,code", [
    ("![%s](https://e.com/x.png)\n" % ALT, {}, (), "media_ref"),                      # внешняя картинка
    ("![%s](//e.com/x.png)\n" % ALT, {}, (), "media_ref"),
    ("![%s](/x/y.png)\n" % ALT, {}, (), "media_ref"),
    ("![%s](other.media/schema.webp)\n" % ALT, {}, ("schema.webp",), "media_ref"),     # каталог чужой статьи
    ("![%s](%s.media/nope.webp)\n" % (ALT, STEM), {}, ("schema.webp",), "media_missing"),
    ("![%s](%s.media/Bad.webp)\n" % (ALT, STEM), {}, (), "media_name"),
    ("![]( %s.media/schema.webp)\n" % STEM, {}, ("schema.webp",), "media_alt"),       # пустая подпись
    ("![%s](%s.media/schema.webp)\n![Другая подпись картинки](%s.media/schema.webp)\n" % (ALT, STEM, STEM), {},
     ("schema.webp",), "media_alt"),
    ("текст\n", {}, ("schema.webp",), "media_unused"),                               # файл никто не использует
    ("текст\n", {"cover": "hero.webp"}, ("hero.webp",), "media_cover"),               # обложка без подписи
    ("текст\n", {"cover_alt": "Кухня в светлых тонах"}, (), "media_cover"),
    ("текст\n", {"cover": "hero.webp", "cover_alt": "Кухня в светлых тонах"}, (), "media_missing"),
    ("текст\n", {"cover": "hero.webp", "cover_alt": "abc"}, ("hero.webp",), "media_alt"),
])
def test_uses_refuses_bad_references(body, meta, have, code):
    with pytest.raises(media.MediaError) as e:
        media.uses(STEM, meta, body, files(*have))
    assert e.value.code == code


def test_reference_style_and_nested_images_are_found():
    body = "[![%s][i]](https://example.com/)\n\n[i]: %s.media/schema.webp\n" % (ALT, STEM)
    assert media.body_images(body) == [("%s.media/schema.webp" % STEM, ALT)]
    assert media.body_images("| a |\n|---|\n| ![%s](%s.media/schema.webp) |\n" % (ALT, STEM))[0][1] == ALT


def test_content_hash_formula():
    f = files("b.webp", "a.webp")
    assert media.content_sha256("f" * 64, {}) == "f" * 64                      # без картинок хеш файла статьи
    text = "f" * 64 + "\na.webp %s\nb.webp %s\n" % (f["a.webp"].sha256, f["b.webp"].sha256)
    want = hashlib.sha256(text.encode()).hexdigest()
    assert media.content_sha256("f" * 64, f) == want
    # замена картинки меняет версию
    other = {"a.webp": media.inspect("a.webp", image_bytes(color=(1, 2, 3))), "b.webp": f["b.webp"]}
    assert media.content_sha256("f" * 64, other) != want


# ---------- отрисовка и подстановка ----------

def test_render_and_substitute():
    html = render_markdown(inline(), stem=STEM, media={"schema.webp": (800, 600)})
    assert ('<img src="echo-media:schema.webp" alt="%s" width="800" height="600" loading="lazy">' % ALT) in html
    assert media.names_in(html) == ["schema.webp"]
    out = media.substitute(html, {"schema.webp": "https://kuhni.ru/wp-content/uploads/a.webp?x=1&y=2"})
    assert 'src="https://kuhni.ru/wp-content/uploads/a.webp?x=1&amp;y=2"' in out and "echo-media" not in out
    with pytest.raises(media.MediaUnresolved):
        media.substitute(html, {})


def test_unknown_media_and_external_images_stay_as_before():
    html = render_markdown(inline("other.webp"), stem=STEM, media={"schema.webp": (800, 600)})
    assert "echo-media" not in html and "<img" not in html and ALT in html       # неизвестная картинка остается текстом
    assert "echo-media" not in render_markdown(inline())                          # без размеров, как до картинок
    # нашу схему адреса пишет только импорт
    assert "echo-media:evil" not in render_markdown("![x](echo-media:evil)\n")


# ---------- импорт ----------

def test_import_stores_media_body_and_version(db, cid, tmp_path):
    schema, hero = image_bytes(), image_bytes("JPEG", color=(9, 90, 9))
    p = write_article(tmp_path, inline(), {"schema.webp": schema, "hero.jpg": hero}, cover="hero.jpg",
                      cover_alt="Кухня в светлых тонах")
    parsed = pa(p)
    assert parsed.body_md == inline()
    both = {"schema.webp": media.inspect("schema.webp", schema), "hero.jpg": media.inspect("hero.jpg", hero)}
    want = media.content_sha256(hashlib.sha256(p.read_bytes()).hexdigest(), both)
    assert parsed.content_sha256 == want and "echo-media:schema.webp" in parsed.html
    [report] = run_import(tmp_path)
    assert report.status == "created", report
    a = stored(db)
    assert a.content_sha256 == want and a.body_md == inline() and "echo-media:schema.webp" in a.html
    rows = media_rows(db, a.id)
    assert [(r.role, r.name, r.mime, r.width, r.height, r.alt, bytes(r.data)) for r in rows] == [
        ("cover", "hero.jpg", "image/jpeg", 800, 600, "Кухня в светлых тонах", hero),
        ("inline", "schema.webp", "image/webp", 800, 600, ALT, schema)]
    assert all(r.client_id == cid and r.sha256 == hashlib.sha256(bytes(r.data)).hexdigest() for r in rows)


def test_article_without_images_keeps_old_hash(db, cid, tmp_path):
    p = write_article(tmp_path, "Просто текст статьи.\n")
    assert pa(p).content_sha256 == hashlib.sha256(p.read_bytes()).hexdigest() and pa(p).media == ()
    assert run_import(tmp_path)[0].status == "created"
    a = stored(db)
    assert a.body_md == "Просто текст статьи.\n" and media_rows(db, a.id) == []


def test_replaced_image_is_new_version_and_resets_approval(db, cid, tmp_path):
    write_article(tmp_path, inline(), {"schema.webp": image_bytes()})
    run_import(tmp_path)
    a = stored(db)
    approve(db, cid, a.id)
    assert run_import(tmp_path)[0].status == "unchanged"
    # байты статьи те же, картинка другая
    write_article(tmp_path, inline(), {"schema.webp": image_bytes(color=(1, 2, 3))})
    assert run_import(tmp_path)[0].status == "updated"
    a = stored(db)
    assert a.status == "in_review" and a.approved_sha256 is None
    [row] = media_rows(db, a.id)
    assert bytes(row.data) == image_bytes(color=(1, 2, 3))


def test_removed_images_are_removed_from_new_version(db, cid, tmp_path):
    write_article(tmp_path, inline(), {"schema.webp": image_bytes()})
    run_import(tmp_path)
    p = write_article(tmp_path, "Теперь без картинки.\n")
    for f in (p.parent / (STEM + ".media")).iterdir():
        f.unlink()
    (p.parent / (STEM + ".media")).rmdir()
    assert run_import(tmp_path)[0].status == "updated"
    assert media_rows(db, stored(db).id) == []


def test_started_publication_refuses_new_images(db, cid, tmp_path):
    write_article(tmp_path, inline(), {"schema.webp": image_bytes()}, date=PAST)
    run_import(tmp_path)
    a = stored(db)
    approve(db, cid, a.id)
    plat, clock = Platform(), FakeClock()
    publisher(Source(site=MediaChannel(plat)), clock).run_once()
    write_article(tmp_path, inline(), {"schema.webp": image_bytes(color=(5, 5, 5))}, date=PAST)
    assert run_import(tmp_path)[0].status == "refused"
    assert bytes(media_rows(db, a.id)[0].data) == image_bytes()          # опубликованная версия не подменена


@pytest.mark.parametrize("files_,body,part", [
    ({"schema.webp": b"junk"}, inline(), "media_format"),
    ({"schema.webp": image_bytes(), "extra.webp": image_bytes(color=(2, 2, 2))}, inline(),
     "media_unused"),
    ({}, inline(), "media_missing"),
    ({"schema.webp": image_bytes()}, inline(alt="abc"), "media_alt"),
    ({"schema.webp": image_bytes()}, "![%s](https://e.com/x.png)\n" % ALT, "media_ref"),
])
def test_import_refuses_bad_media_with_short_reason(db, cid, tmp_path, files_, body, part):
    write_article(tmp_path, body, files_)
    [report] = run_import(tmp_path)
    assert report.status == "error" and part in report.reason
    assert db.scalar(select(Article.id)) is None


def test_media_directory_that_is_a_link_is_refused(db, cid, tmp_path):
    p = write_article(tmp_path, inline(), {"schema.webp": image_bytes()})
    real = tmp_path / "elsewhere"
    (p.parent / (STEM + ".media")).rename(real)
    (p.parent / (STEM + ".media")).symlink_to(real)
    with pytest.raises(ImportFileError):
        pa(p)


def test_body_md_is_filled_for_article_imported_before(db, cid, tmp_path):
    write_article(tmp_path, "Просто текст статьи.\n")
    run_import(tmp_path)
    a = stored(db)
    a.body_md = ""                                              # как у статьи, импортированной до миграции
    db.commit()
    assert run_import(tmp_path)[0].status == "unchanged"
    assert stored(db).body_md == "Просто текст статьи.\n"


def test_database_rejects_media_of_another_client(db, cid, tmp_path):
    write_article(tmp_path, inline(), {"schema.webp": image_bytes()})
    run_import(tmp_path)
    a = stored(db)
    other = make_client(db, slug="other")
    from sqlalchemy.exc import IntegrityError
    db.add(ArticleMedia(article_id=a.id, client_id=other, name="x.webp", role="inline", mime="image/webp", width=800,
                        height=600, size=3, sha256="0" * 64, alt=ALT, data=b"abc", created_at=NOW))
    with pytest.raises(IntegrityError):
        db.commit()
    db.rollback()


# ---------- публикатор ----------

class MediaChannel(FakeChannel):
    supports_media = True


def setup_published(db, cid, tmp_path):
    write_article(tmp_path, inline(), {"schema.webp": image_bytes(), "hero.jpg": image_bytes("JPEG")}, cover="hero.jpg",
                  cover_alt="Кухня в светлых тонах", date=PAST)
    run_import(tmp_path)
    a = stored(db)
    approve(db, cid, a.id)
    return a


def pub_row(db, article_id):
    return db.scalar(select(Publication).where(Publication.article_id == article_id, Publication.channel == "site")
                     .execution_options(populate_existing=True))


def test_publisher_hands_images_and_markdown_to_adapter_that_supports_media(db, cid, tmp_path):
    a = setup_published(db, cid, tmp_path)
    plat, clock = Platform(), FakeClock()
    channel = MediaChannel(plat)
    publisher(Source(site=channel), clock).run_once()
    [item] = channel.items
    assert [(i.role, i.name, i.alt) for i in item.images] == [("cover", "hero.jpg", "Кухня в светлых тонах"),
                                                              ("inline", "schema.webp", ALT)]
    assert item.images[1].data == image_bytes() and item.images[1].sha256 == hashlib.sha256(image_bytes()).hexdigest()
    assert item.markdown == inline() and "echo-media:schema.webp" in item.body
    assert pub_row(db, a.id).status == "published"


def test_publisher_does_not_send_images_to_adapter_without_media_support(db, cid, tmp_path):
    a = setup_published(db, cid, tmp_path)
    plat, clock = Platform(), FakeClock()
    channel = FakeChannel(plat)
    publisher(Source(site=channel), clock).run_once()
    row = pub_row(db, a.id)
    assert plat.calls == 0 and channel.items == []                            # площадку не вызывали
    assert row.status == "failed" and row.needs_human and row.last_reason.startswith("media_unsupported")


def test_adapter_that_cannot_substitute_an_image_address_fails_the_row_before_sending(db, cid, tmp_path):
    a = setup_published(db, cid, tmp_path)
    plat, clock = Platform(), FakeClock()

    class Unresolved(MediaChannel):
        def publish(self, item):
            media.substitute(item.body, {})                                   # ни одной картинки не загружено
            raise AssertionError("не должно дойти до отправки")

    publisher(Source(site=Unresolved(plat)), clock).run_once()
    row = pub_row(db, a.id)
    assert plat.calls == 0 and row.status == "failed" and row.last_reason == "media_unresolved"


def test_publisher_refuses_when_stored_bytes_changed(db, cid, tmp_path):
    a = setup_published(db, cid, tmp_path)
    row = [r for r in media_rows(db, a.id) if r.name == "schema.webp"][0]
    row.data = image_bytes(color=(7, 7, 7))                                   # подмена мимо импорта
    db.commit()
    plat, clock = Platform(), FakeClock()
    publisher(Source(site=MediaChannel(plat)), clock).run_once()
    assert plat.calls == 0 and pub_row(db, a.id).last_reason == "media_hash_mismatch"


def test_publisher_refuses_when_text_points_to_missing_image(db, cid, tmp_path):
    a = setup_published(db, cid, tmp_path)
    db.execute(ArticleMedia.__table__.delete().where(ArticleMedia.name == "schema.webp"))
    db.commit()
    plat, clock = Platform(), FakeClock()
    publisher(Source(site=MediaChannel(plat)), clock).run_once()
    assert plat.calls == 0 and pub_row(db, a.id).last_reason.startswith("media_missing")


def test_article_without_images_goes_to_any_adapter(db, cid, tmp_path):
    write_article(tmp_path, "Просто текст статьи.\n", date=PAST)
    run_import(tmp_path)
    a = stored(db)
    approve(db, cid, a.id)
    plat, clock = Platform(), FakeClock()
    publisher(Source(site=FakeChannel(plat)), clock).run_once()
    assert pub_row(db, a.id).status == "published"



# ---------- замечания приемки «сломай» (PR 812) ----------

def test_longest_allowed_name_imports_into_database(db, cid, tmp_path):
    name = "a" * 60 + ".jpeg"                                                  # 65 знаков: предел NAME_RE
    write_article(tmp_path, inline(name), {name: image_bytes("JPEG")}, date=PAST)
    run_import(tmp_path)
    assert [r.name for r in media_rows(db, stored(db).id)] == [name]


def test_reimport_with_same_hash_restores_lost_media_rows(db, cid, tmp_path):
    write_article(tmp_path, inline(), {"schema.webp": image_bytes(), "hero.jpg": image_bytes("JPEG")}, cover="hero.jpg",
                  cover_alt="Кухня в светлых тонах", date=PAST)
    run_import(tmp_path)
    a = stored(db)
    approve(db, cid, a.id)
    db.execute(ArticleMedia.__table__.delete().where(ArticleMedia.article_id == a.id))   # как после downgrade 0072
    db.commit()
    [result] = run_import(tmp_path)
    assert result.status == "unchanged"
    db.expire_all()
    assert [(r.role, r.name) for r in media_rows(db, a.id)] == [("cover", "hero.jpg"), ("inline", "schema.webp")]
    assert stored(db).approved_sha256 == stored(db).content_sha256            # согласование не сброшено


def test_cover_only_article_is_not_sent_to_adapter_without_media_support_after_reimport(db, cid, tmp_path):
    write_article(tmp_path, "Текст без картинок в теле.\n", {"hero.jpg": image_bytes("JPEG")}, cover="hero.jpg",
                  cover_alt="Кухня в светлых тонах", date=PAST)
    run_import(tmp_path)
    a = stored(db)
    approve(db, cid, a.id)
    db.execute(ArticleMedia.__table__.delete().where(ArticleMedia.article_id == a.id))
    db.commit()
    run_import(tmp_path)
    plat, clock = Platform(), FakeClock()
    publisher(Source(site=FakeChannel(plat)), clock).run_once()
    row = pub_row(db, a.id)
    assert plat.calls == 0 and row.status == "failed" and row.last_reason.startswith("media_unsupported")


def test_literal_scheme_word_in_text_of_article_without_images_does_not_block_publication(db, cid, tmp_path):
    write_article(tmp_path, "Ссылку пишем так: `echo-media:foo.png` и просто echo-media:bar.png в тексте.\n", date=PAST)
    run_import(tmp_path)
    a = stored(db)
    approve(db, cid, a.id)
    plat, clock = Platform(), FakeClock()
    channel = FakeChannel(plat)
    publisher(Source(site=channel), clock).run_once()
    assert pub_row(db, a.id).status == "published" and "echo-media:foo.png" in channel.items[0].body


def test_substitute_replaces_only_image_sources_not_text():
    html = '<p>слово echo-media:x.png</p><img src="echo-media:a.webp" alt="b">'
    assert media.names_in(html) == ["a.webp"]
    out = media.substitute(html, {"a.webp": "https://s.ru/u/a.webp"})
    assert 'src="https://s.ru/u/a.webp"' in out and "слово echo-media:x.png" in out


def test_invisible_characters_are_not_an_alt():
    assert media.check_alt("\u200b" * 6, "a.webp") and media.check_alt("\u00ad" * 8, "a.webp")
    assert media.check_alt("12345", "a.webp") == ""
    assert media.check_alt("!!!!!!", "a.webp")                                  # ни одной буквы или цифры


def test_xmp_gps_is_refused():
    xmp = (b'<x:xmpmeta xmlns:x="adobe:ns:meta/"><rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">'
           b'<rdf:Description xmlns:exif="http://ns.adobe.com/exif/1.0/" exif:GPSLatitude="55,45.0N" '
           b'exif:GPSLongitude="37,37.0E"/></rdf:RDF></x:xmpmeta>')
    for fmt, name in (("JPEG", "a.jpg"), ("WEBP", "a.webp")):
        with pytest.raises(media.MediaError) as e:
            media.inspect(name, image_bytes(fmt, xmp=xmp))
        assert e.value.code == "media_gps"


def test_put_media_refuses_bytes_that_do_not_match_hash(db, cid):
    from echo_api.publishing.content import ContentError, ImportedMedia

    bad = ImportedMedia(name="a.webp", role="inline", mime="image/webp", width=800, height=600, size=3,
                        sha256="0" * 64, alt=ALT, data=b"abc")
    with pytest.raises(ContentError):
        c._put_media(db, cid, __import__("uuid").uuid4(), (bad,), NOW)


def test_manual_publication_refused_for_article_with_images(db):
    cid = make_client(db)
    aid = new_article(db, cid)
    db.add(ArticleMedia(article_id=aid, client_id=cid, name="a.webp", role="inline", mime="image/webp", width=800,
                        height=600, size=3, sha256="0" * 64, alt=ALT, data=b"abc", created_at=NOW))
    db.commit()
    with pytest.raises(c.ManualError) as e:
        c.take_manual(db, cid, pub(db, aid).id, user_id=None, role="client", now=NOW)
    assert e.value.code == "media_manual_unsupported"
    db.rollback()
    assert pub(db, aid).mode == "auto"


# ---------- дельта-приемка «сломай» (PR 812, head 1df6651) ----------

@pytest.mark.parametrize("invisible", ["\u200b", "\u00ad"])
def test_longest_alt_with_invisible_characters_never_reaches_database_as_too_long(db, cid, tmp_path, invisible):
    alt = "а" * 200 + invisible * 3
    write_article(tmp_path, inline(alt=alt), {"schema.webp": image_bytes()}, date=PAST)
    [result] = run_import(tmp_path)
    assert result.status == "error" and "подпись" in result.reason and "DataError" not in result.reason
    ok = "а" * 197 + invisible * 3                                             # вместе с невидимыми знаками 200
    write_article(tmp_path, inline(alt=ok), {"schema.webp": image_bytes()}, date=PAST)
    [result] = run_import(tmp_path)
    assert result.status in ("created", "updated")
    assert [r.alt for r in media_rows(db, stored(db).id)] == [ok]


def test_cover_alt_with_invisible_characters_is_checked_by_stored_length():
    assert media.check_alt("а" * 200 + "\u00ad" * 5, "hero.jpg")
    assert media.check_alt("а" * 195 + "\u00ad" * 5, "hero.jpg") == ""


def test_visible_letters_are_required_in_alt():
    assert media.check_alt("abcd" + "\u200b", "a.webp")                       # четыре видимых знака
    assert media.check_alt("\u3164" * 8, "a.webp")                            # заполнитель выглядит как пробел
    assert media.check_alt("a" + "\u0301" * 8, "a.webp")                      # одна буква и комбинирующие знаки
    assert media.check_alt("abcde", "a.webp") == ""


def test_xmp_gps_in_utf16_and_extended_xmp_are_refused():
    xmp = ('<x:xmpmeta xmlns:x="adobe:ns:meta/"><rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">'
           '<rdf:Description xmlns:exif="http://ns.adobe.com/exif/1.0/" exif:GPSLatitude="55,45.0N"/>'
           '</rdf:RDF></x:xmpmeta>')
    with pytest.raises(media.MediaError) as e:
        media.inspect("a.jpg", image_bytes("JPEG", xmp=xmp.encode("utf-16")))
    assert e.value.code == "media_gps"
    base = image_bytes("JPEG")
    seg = b"http://ns.adobe.com/xmp/extension/\x00" + b"0" * 70
    ext = base[:2] + b"\xff\xe1" + (len(seg) + 2).to_bytes(2, "big") + seg + base[2:]
    with pytest.raises(media.MediaError) as e:
        media.inspect("a.jpg", ext)
    assert e.value.code == "media_gps"


def test_other_image_formats_are_not_opened(tmp_path):
    for fmt in ("TIFF", "BMP", "GIF"):
        with pytest.raises(media.MediaError) as e:
            media.inspect("a.png", image_bytes(fmt, size=(600, 100)))
        assert e.value.code == "media_format"


def test_manual_publication_refused_when_text_points_to_images_even_without_rows(db):
    cid = make_client(db)
    aid = new_article(db, cid, body='<img src="echo-media:a.webp" alt="Подпись картинки">')
    with pytest.raises(c.ManualError) as e:
        c.take_manual(db, cid, pub(db, aid).id, user_id=None, role="client", now=NOW)
    assert e.value.code == "media_manual_unsupported"


# ---------- доставка на сервер (этап 3, решение 888) ----------

def test_delivery_archive_carries_media_and_importer_reads_them_identically(tmp_path):
    """Статья с картинками проходит весь путь доставки: упаковка ech-content, распаковка на сервере, чтение импортом.
    Хеш статьи и байты картинок после пути те же, что в исходном каталоге (согласование не сбивается)."""
    import importlib.util
    import sys
    import tarfile
    from pathlib import Path

    from echo_api.publishing.importer import parse_article

    scripts = Path(__file__).resolve().parents[2] / "scripts"
    spec = importlib.util.spec_from_file_location("content_ext_pack", scripts / "content_ext_pack.py")
    pack = importlib.util.module_from_spec(spec)
    sys.path.insert(0, str(scripts))
    try:
        spec.loader.exec_module(pack)
    finally:
        sys.path.remove(str(scripts))
    schema, hero = image_bytes("WEBP"), image_bytes("PNG", color=(200, 30, 30))
    src = tmp_path / "ech-content"
    path = write_article(src, inline(), {"schema.webp": schema, "hero.png": hero}, cover="hero.png",
                         cover_alt="Кухня в светлых тонах")
    direct = parse_article(path, src / "content" / "kuhni")
    files, _ = pack.select(src)
    assert sorted(f.rsplit("/", 1)[1] for f in files if ".media/" in f) == ["hero.png", "schema.webp"]
    archive = tmp_path / "a.tgz"
    pack.build(src, files, 1765700000, archive, {})
    dest = tmp_path / "server"
    dest.mkdir()
    with tarfile.open(archive) as t:
        t.extractall(dest, filter="data")
    moved = parse_article(dest / "content" / "kuhni" / "2026-12" / (STEM + ".md"), dest / "content" / "kuhni")
    assert moved.content_sha256 == direct.content_sha256 and moved.html == direct.html
    got = {(m.name, m.role): (m.sha256, m.alt) for m in moved.media}
    assert got == {(m.name, m.role): (m.sha256, m.alt) for m in direct.media} and len(got) == 2
    assert {m.name: m.data for m in moved.media} == {"schema.webp": schema, "hero.png": hero}


# ---------- остаток замечаний приемки PR 812 (Issue #822) ----------

XMP = ('<x:xmpmeta xmlns:x="adobe:ns:meta/"><rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">'
       '<rdf:Description xmlns:exif="http://ns.adobe.com/exif/1.0/" exif:%s="55,45.0N"/></rdf:RDF></x:xmpmeta>')


def app_segment(payload: bytes) -> bytes:
    """JPEG с сегментом APP5: Pillow не кладет его в img.info, виден только в applist."""
    base = image_bytes("JPEG")
    return base[:2] + b"\xff\xe5" + (len(payload) + 2).to_bytes(2, "big") + payload + base[2:]


@pytest.mark.parametrize("data", [
    image_bytes("JPEG", xmp=(XMP % "GPSDestLatitude").encode()),
    image_bytes("JPEG", xmp=(XMP % "GPSDestLongitude").encode()),
    image_bytes("JPEG", xmp=(XMP % "GPSLatitude").encode("utf-32")),
    image_bytes("JPEG", xmp=(XMP % "GPSLatitude").encode("utf-32-be")),
    image_bytes("JPEG") + (XMP % "GPSLatitude").encode(),                    # после EOI
    image_bytes("JPEG") + b"\x00" + (XMP % "GPSLatitude").encode("utf-16-le"),
    app_segment((XMP % "GPSLatitude").encode("utf-16-be")),
    app_segment(b"\x00" + (XMP % "GPSLatitude").encode("utf-16-le")),          # нечетный сдвиг
], ids=["dest-lat", "dest-lon", "utf32", "utf32be", "tail", "tail-utf16", "app-utf16be", "app-odd"])
def test_xmp_gps_leftovers_are_refused(data):
    with pytest.raises(media.MediaError) as e:
        media.inspect("a.jpg", data)
    assert e.value.code == "media_gps"


def test_jpeg_tail_and_app_segment_without_gps_are_accepted():
    for data in (image_bytes("JPEG") + b"\x00" * 64, app_segment((XMP % "Make").encode("utf-32"))):
        assert media.inspect("a.jpg", data).size == len(data)


@pytest.mark.parametrize("alt", ["sch\u200bema", "schema\u00ad.webp", "schema\u3164"])
def test_alt_equal_to_file_name_with_invisible_character_is_refused(alt):
    assert "повторять имя" in media.check_alt(alt, "schema.webp")


# ---------- данные после конца картинки и Raw profile (Issue #822, остаток приемки #1793) ----------

def gps_jpeg() -> bytes:
    return image_bytes("JPEG", exif=gps_exif())


@pytest.mark.parametrize("name,data", [
    ("a.jpg", image_bytes("JPEG") + gps_jpeg()),
    ("a.jpg", image_bytes("JPEG", progressive=True) + b"\x00" * 16 + gps_jpeg()),
    ("a.jpg", image_bytes("JPEG") + b"\x00\x00\x00\x18ftypmp42"),  # видео «живого фото»
    ("a.png", image_bytes("PNG") + gps_jpeg()),
    ("a.webp", image_bytes("WEBP") + gps_jpeg()),
], ids=["jpeg", "progressive", "video", "png", "webp"])
def test_data_after_the_end_of_picture_is_refused(name, data):
    with pytest.raises(media.MediaError) as e:
        media.inspect(name, data)
    assert e.value.code == "media_tail"


def png_chunk(kind: bytes, body: bytes) -> bytes:
    return len(body).to_bytes(4, "big") + kind + body + zlib.crc32(kind + body).to_bytes(4, "big")


def png_with(*chunks: bytes) -> bytes:
    base = image_bytes("PNG")
    return base[:-12] + b"".join(chunks) + base[-12:]


def raw_profile(kind: str, payload: bytes) -> bytes:
    """Как пишет ImageMagick: имя, длина и шестнадцатеричные строки по 72 знака."""
    hexed = payload.hex()
    lines = "\n".join(hexed[i:i + 72] for i in range(0, len(hexed), 72))
    return ("\n%s\n%8d\n%s\n" % (kind, len(payload), lines)).encode("ascii")


GPS_XMP = (XMP % "GPSLatitude").encode()
EXIF_BYTES = gps_exif().tobytes()


@pytest.mark.parametrize("chunk", [
    png_chunk(b"tEXt", b"Raw profile type xmp\x00" + raw_profile("xmp", GPS_XMP)),
    png_chunk(b"zTXt", b"Raw profile type xmp\x00\x00" + zlib.compress(raw_profile("xmp", GPS_XMP))),
    png_chunk(b"iTXt", b"Raw profile type xmp\x00\x01\x00\x00\x00" + zlib.compress(raw_profile("xmp", GPS_XMP))),
    png_chunk(b"zTXt", b"Raw profile type APP1\x00\x00" + zlib.compress(raw_profile("APP1", EXIF_BYTES))),
    png_chunk(b"tEXt", b"Raw profile type xmp\x00" + raw_profile("xmp", GPS_XMP))
    + png_chunk(b"tEXt", b"Raw profile type xmp\x00" + raw_profile("xmp", b"<x/>")),  # повтор ключа прячет первый
    png_chunk(b"zTXt", b"note\x00\x00" + zlib.compress(GPS_XMP)) + png_chunk(b"tEXt", b"note\x00ok"),
    png_chunk(b"tEXt", b"Raw profile type exif\x00\nexif\n 4\nzz zz\n"),  # не прочитать: не пропускаем
], ids=["text", "ztxt", "itxt", "app1-exif", "twice", "twice-plain", "broken"])
def test_png_raw_profile_gps_is_refused(chunk):
    with pytest.raises(media.MediaError) as e:
        media.inspect("a.png", png_with(chunk))
    assert e.value.code == "media_gps"


def exif_segment(exif) -> bytes:
    blob = exif.tobytes()
    blob = blob if blob.startswith(b"Exif") else b"Exif\x00\x00" + blob
    return b"\xff\xe1" + (len(blob) + 2).to_bytes(2, "big") + blob


def camera_exif():
    exif = Image.new("RGB", (8, 8)).getexif()
    exif[0x0110] = "camera"
    return exif


def test_second_exif_block_with_gps_is_refused():
    base = image_bytes("JPEG")
    both = exif_segment(camera_exif()) + exif_segment(gps_exif())
    for data in (base[:2] + both + base[2:], base[:-2] + exif_segment(gps_exif()) + base[-2:]):
        with pytest.raises(media.MediaError) as e:
            media.inspect("a.jpg", data)
        assert e.value.code == "media_gps"


def webp_with_second_exif(exif) -> bytes:
    """WebP с обычным EXIF и вторым блоком EXIF следом внутри того же контейнера: Pillow читает только первый."""
    base = image_bytes("WEBP", exif=camera_exif())
    blob = exif.tobytes()
    chunk = b"EXIF" + len(blob).to_bytes(4, "little") + blob + b"\x00" * (len(blob) % 2)
    body = base[8:] + chunk
    return b"RIFF" + len(body).to_bytes(4, "little") + body


@pytest.mark.parametrize("name,data", [
    ("a.png", png_with(png_chunk(b"eXIf", EXIF_BYTES[6:]), png_chunk(b"eXIf", camera_exif().tobytes()[6:]))),
    ("a.webp", webp_with_second_exif(gps_exif())),
], ids=["png", "webp"])
def test_repeated_exif_block_with_gps_is_refused(name, data):
    with pytest.raises(media.MediaError) as e:
        media.inspect(name, data)
    assert e.value.code == "media_gps"


def test_png_text_bomb_and_missing_end_are_refused():
    bomb = png_chunk(b"zTXt", b"k\x00\x00" + zlib.compress(b"A" * 900_000))
    for data in (png_with(bomb * 5), image_bytes("PNG")[:-4]):
        with pytest.raises(media.MediaError) as e:
            media.inspect("a.png", data)
        assert e.value.code == "media_format"
    assert media.inspect("a.png", png_with(bomb))  # обычный крупный текст проходит


def app1(payload: bytes) -> bytes:
    return b"\xff\xe1" + (len(payload) + 2).to_bytes(2, "big") + payload


def test_data_inside_the_end_chunk_of_png_is_refused():
    with pytest.raises(media.MediaError) as e:
        media.inspect("a.png", image_bytes("PNG")[:-12] + png_chunk(b"IEND", gps_jpeg()))
    assert e.value.code == "media_format"


def test_long_exif_split_into_two_segments_is_accepted():
    """EXIF длиннее 64 КБ редакторы режут на два APP1: у продолжения нет заголовка TIFF."""
    base = image_bytes("JPEG")
    exif = camera_exif()
    exif[0x010E] = "a" * 70_000
    blob = exif.tobytes()
    blob = blob if blob.startswith(b"Exif") else b"Exif\x00\x00" + blob
    for tail in (blob[60_000:], b"junk"):
        data = base[:2] + app1(blob[:60_000]) + app1(b"Exif\x00\x00" + tail) + base[2:]
        assert media.inspect("a.jpg", data).size == len(data)


def test_ordinary_pictures_with_metadata_are_accepted():
    exif = Image.new("RGB", (8, 8)).getexif()
    exif[0x0110] = "camera"
    profile = zlib.compress(raw_profile("APP1", exif.tobytes()))
    rotated = png_with(png_chunk(b"zTXt", b"Raw profile type APP1\x00\x00" + profile),
                       png_chunk(b"tEXt", b"Comment\x00hello"))
    for name, data in (("a.png", rotated), ("a.png", image_bytes("PNG") + b"\x00" * 8),
                       ("a.jpg", image_bytes("JPEG", progressive=True, exif=exif, comment=b"\xff\xd9 note")),
                       ("a.jpg", image_bytes("JPEG", restart_marker_rows=1)),
                       ("a.webp", image_bytes("WEBP", exif=exif, xmp=b"<x:xmpmeta/>"))):
        assert media.inspect(name, data).size == len(data)


@pytest.mark.parametrize("body", [
    "http://a.example/x " * 47_000,  # 0,9 МБ голых адресов
    "## Заголовок\n\n" * 600,
    "[а](/b) " * 3000,
], ids=["addresses", "headings", "links"])
def test_import_refuses_heavy_body_before_parsing(db, cid, tmp_path, monkeypatch, body):
    from echo_api.publishing import importer

    def parsed(*a, **kw):
        raise AssertionError("тяжелое тело разобрано")

    monkeypatch.setattr(importer, "render_markdown", parsed)
    monkeypatch.setattr(media, "body_images", parsed)
    write_article(tmp_path, body)
    [report] = run_import(tmp_path)
    assert report.status == "error" and report.reason.startswith("body_too_heavy")
    assert db.scalar(select(Article).where(Article.client_id == cid)) is None
