"""Импорт статей из content/ в базу (Issue #226): файлы -> article, публикатор берет согласованное по дате календаря.

Тесты на настоящем PostgreSQL; файлы синтетические (клиент kuhni, ничего реального). Поддельная площадка из test_publisher.
"""
import hashlib
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from sqlalchemy import select
from test_publisher import (
    SECRET,
    Alerts,
    FakeChannel,
    FakeClock,
    Platform,
    Source,
    approve,
    make_client,
    publisher,
)

from echo_api.models import Article, ArticleVariant, AuditLog, Publication
from echo_api.publishing import __main__ as cli
from echo_api.publishing import content as c
from echo_api.publishing.importer import ImportFileError, import_tree, parse_article
from echo_api.publishing.mdrender import render_markdown

MERGE = "b" * 40
NOW = datetime(2026, 12, 11, 12, 0, tzinfo=UTC)
BODY = "Первый абзац статьи.\n\n## Раздел\n\n- пункт один\n- пункт два\n\n| a | b |\n|---|---|\n| 1 | 2 |\n"


def card(**over):
    meta = {"title": "Как выбрать кухню: таблица размеров и расчет цены", "description": "Описание статьи для поиска",
            "date": "2026-12-15", "status": "published", "primary_query": "как выбрать кухню", "intent": "обучение",
            "asset": "таблица", "decision": "новая", "closest": "нет", "demand": "нет данных", "brief_sha": "abcdef123456",
            "ymyl": "нет"}
    meta.update(over)
    return "---\n" + "\n".join("%s: %s" % kv for kv in meta.items() if kv[1] is not None) + "\n---\n"


def write(root: Path, month="2026-12", name="01-kak-vybrat.md", body=BODY, **over) -> Path:
    d = root / "content" / "kuhni" / month
    d.mkdir(parents=True, exist_ok=True)
    p = d / name
    p.write_text(card(**over) + body, encoding="utf-8")
    return p


def write_variant(art_file: Path, channel="tg", body="Анонс: {{article_url}}", **over) -> Path:
    d = art_file.parent / "channels"
    d.mkdir(exist_ok=True)
    p = d / ("%s.%s.md" % (art_file.stem, channel))
    meta = {"article": art_file.stem, "channel": channel}
    meta.update(over)
    p.write_text("---\n" + "\n".join("%s: %s" % kv for kv in meta.items()) + "\n---\n" + body + "\n", encoding="utf-8")
    return p


@pytest.fixture
def cid(db):
    return make_client(db, slug="kuhni")


def run_import(root, slug="kuhni", **kw):
    from echo_api.database import session_factory

    kw.setdefault("merge_sha", MERGE)
    kw.setdefault("now", NOW)
    return import_tree(session_factory(), slug, root / "content" / "kuhni", **kw)


def art(db, slug="kak-vybrat"):
    return db.scalar(select(Article).where(Article.slug == slug).execution_options(populate_existing=True))


# ---------- разбор файла ----------

def test_parse_article_fields_and_hash(tmp_path):
    p = write(tmp_path)
    a = parse_article(p)
    assert a.slug == "kak-vybrat" and a.status == "published" and a.channels == ("site",)
    assert a.content_sha256 == hashlib.sha256(p.read_bytes()).hexdigest()
    assert a.brief_sha == "abcdef123456"
    assert "<h2>Раздел</h2>" in a.html and "<table>" in a.html and "<li>пункт один</li>" in a.html
    # дата календаря: начало дня 15.12 по Москве = 14.12 21:00 UTC
    assert a.publish_after == datetime(2026, 12, 14, 21, 0, tzinfo=UTC)


def test_explicit_slug_wins_over_file_name(tmp_path):
    assert parse_article(write(tmp_path, slug="inoy-slug")).slug == "inoy-slug"


@pytest.mark.parametrize("over,reason", [
    ({"title": ""}, "title"), ({"description": None}, "description"), ({"date": "2026-02-30"}, "несуществующая"),
    ({"date": None}, "date"), ({"status": "ready"}, "status"), ({"slug": "Плохой"}, "slug"),
    ({"channels": "tg"}, "channels"), ({"channels": "site, site"}, "channels"), ({"channels": "site, fb"}, "channels"),
])
def test_bad_front_matter_is_refused(tmp_path, over, reason):
    p = write(tmp_path, **over)
    with pytest.raises(ImportFileError, match=reason):
        parse_article(p)


def test_h1_in_body_and_missing_front_matter_are_errors(tmp_path):
    with pytest.raises(ImportFileError, match="первого уровня"):
        parse_article(write(tmp_path, body="# Заголовок\n\nтекст\n"))
    p = tmp_path / "x.md"
    p.write_text("без карточки", encoding="utf-8")
    with pytest.raises(ImportFileError, match="front matter"):
        parse_article(p)


def test_markdown_does_not_pass_raw_html_or_unsafe_links():
    html = render_markdown("<script>alert(1)</script>\n\n[x](javascript:alert(1)) [ok](https://a.ru/x) [rel](//evil.ru)\n\n"
                           "<div onclick=1>t</div> **жирный** ~~нет~~")
    assert "<script" not in html and "<div" not in html
    assert 'href="https://a.ru/x"' in html and "href=" + '"//evil.ru' not in html and "javascript" not in html.split("href=")[0].replace("[x](javascript:alert(1))", "")
    assert html.count("<a ") == 1  # опасные адреса остались текстом, ссылкой стала одна
    assert "<strong>жирный</strong>" in html and "<s>нет</s>" in html
    assert "&lt;script&gt;" in html
    # детерминирован: один вход, один выход
    assert render_markdown(BODY) == render_markdown(BODY)


# ---------- импорт в базу ----------

def test_import_creates_article_with_publication_and_calendar(db, cid, tmp_path):
    write(tmp_path)
    (r,) = run_import(tmp_path, pr_number=7)
    assert (r.status, r.slug) == ("created", "kak-vybrat")
    a = art(db)
    assert a.client_id == cid and a.status == "in_review" and a.source == "import" and a.merge_sha == MERGE
    assert a.meta_description == "Описание статьи для поиска"
    assert a.pr_number == 7 and a.brief_sha == "abcdef123456" and a.html.startswith("<p>")
    assert a.publish_after == datetime(2026, 12, 14, 21, 0, tzinfo=UTC)
    pubs = db.scalars(select(Publication).where(Publication.article_id == a.id)).all()
    assert [(p.channel, p.status) for p in pubs] == [("site", "pending")]


def test_reimport_same_files_is_idempotent(db, cid, tmp_path):
    p = write(tmp_path, channels="site, tg")
    write_variant(p)
    assert run_import(tmp_path)[0].status == "created"
    before = (db.query(Article).count(), db.query(ArticleVariant).count(), db.query(Publication).count(),
              db.query(AuditLog).count())
    assert before == (1, 1, 2, 2)
    assert run_import(tmp_path)[0].status == "unchanged"
    db.expire_all()
    assert (db.query(Article).count(), db.query(ArticleVariant).count(), db.query(Publication).count(),
            db.query(AuditLog).count()) == before


def test_changed_text_resets_approval_and_variants(db, cid, tmp_path):
    p = write(tmp_path, channels="site, tg")
    write_variant(p)
    run_import(tmp_path)
    a = art(db)
    approve(db, cid, a.id)
    assert c.approve_variant(db, cid, a.id, "tg", db.scalar(select(ArticleVariant.content_sha256)), user_id=None,
                             role="client", now=NOW)
    db.commit()
    write(tmp_path, channels="site, tg", body=BODY + "\nНовый абзац.\n")
    (r,) = run_import(tmp_path)
    assert r.status == "updated"
    a = art(db)
    assert a.status == "in_review" and a.approved_sha256 is None and "Новый абзац" in a.html
    v = db.scalar(select(ArticleVariant).execution_options(populate_existing=True))
    assert v.approved_sha256 is None  # факты варианта взяты из статьи (14.6)


def test_description_or_date_change_is_new_version(db, cid, tmp_path):
    write(tmp_path)
    run_import(tmp_path)
    old = art(db).content_sha256
    approve(db, cid, art(db).id)
    write(tmp_path, description="Другое описание")  # тело и заголовок те же: меняется только front matter
    assert run_import(tmp_path)[0].status == "updated" and art(db).content_sha256 != old
    a = art(db)
    assert a.meta_description == "Другое описание" and a.status == "in_review" and a.approved_sha256 is None
    write(tmp_path, description="Другое описание", date="2026-12-20")
    assert run_import(tmp_path)[0].status == "updated"
    assert art(db).publish_after == datetime(2026, 12, 19, 21, 0, tzinfo=UTC)


def test_started_publication_refuses_new_text(db, cid, tmp_path):
    write(tmp_path)
    run_import(tmp_path)
    a = art(db)
    approve(db, cid, a.id)
    db.execute(Publication.__table__.update().where(Publication.article_id == a.id).values(status="published"))
    db.commit()
    write(tmp_path, body=BODY + "\nПравка после выхода.\n")
    (r,) = run_import(tmp_path)
    assert (r.status, r.reason) == ("refused", "article_published")
    assert "Правка" not in art(db).html and art(db).status == "approved"


def test_draft_is_skipped_and_existing_row_untouched(db, cid, tmp_path):
    write(tmp_path, status="draft")
    (r,) = run_import(tmp_path)
    assert r.status == "skipped" and art(db) is None
    write(tmp_path)
    run_import(tmp_path)
    a = art(db)
    approve(db, cid, a.id)
    write(tmp_path, status="draft")
    assert run_import(tmp_path)[0].status == "skipped"
    assert art(db).status == "approved" and art(db).approved_sha256 == art(db).content_sha256


def test_variants_must_match_channels(db, cid, tmp_path):
    p = write(tmp_path, channels="site, tg")
    (r,) = run_import(tmp_path)
    assert r.status == "error" and "channels" in r.reason and art(db) is None  # нет файла варианта
    write_variant(p)
    write_variant(p, channel="vk")
    assert run_import(tmp_path)[0].status == "error"  # лишний файл
    (p.parent / "channels" / (p.stem + ".vk.md")).unlink()
    assert run_import(tmp_path)[0].status == "created"
    assert db.scalar(select(ArticleVariant.channel)) == "tg"


def test_variant_needs_one_mark_and_matching_header(db, cid, tmp_path):
    p = write(tmp_path, channels="site, tg")
    write_variant(p, body="Без ссылки")
    assert "метка" in run_import(tmp_path)[0].reason
    write_variant(p, article="02-drugaya")
    assert "article и channel" in run_import(tmp_path)[0].reason
    assert art(db) is None


def test_one_bad_file_does_not_stop_others(db, cid, tmp_path):
    write(tmp_path, name="01-kak-vybrat.md")
    write(tmp_path, name="02-bad.md", title="")
    write(tmp_path, name="03-tretya.md")
    got = {r.path: r.status for r in run_import(tmp_path)}
    assert got == {"01-kak-vybrat.md": "created", "02-bad.md": "error", "03-tretya.md": "created"}


def test_client_isolation(db, cid, tmp_path):
    make_client(db, slug="drugoy")
    write(tmp_path)
    from echo_api.database import session_factory

    with pytest.raises(c.ContentError, match="не принадлежит"):
        import_tree(session_factory(), "drugoy", tmp_path / "content" / "kuhni", merge_sha=MERGE)
    (tmp_path / "x" / "content" / "net-takogo").mkdir(parents=True)
    with pytest.raises(c.ContentError, match="нет в базе"):
        import_tree(session_factory(), "net-takogo", tmp_path / "x" / "content" / "net-takogo", merge_sha=MERGE)
    assert db.query(Article).count() == 0


def test_bad_merge_sha_is_refused(db, cid, tmp_path):
    write(tmp_path)
    with pytest.raises(c.ContentError, match="40"):
        run_import(tmp_path, merge_sha="main")


def test_dry_run_changes_nothing(db, cid, tmp_path):
    write(tmp_path)
    assert run_import(tmp_path, dry_run=True)[0].status == "created"
    assert db.query(Article).count() == 0


def test_month_dir_and_single_file(db, cid, tmp_path):
    p = write(tmp_path)
    write(tmp_path, month="2026-11", name="01-staraya.md")
    from echo_api.database import session_factory

    assert [r.status for r in import_tree(session_factory(), "kuhni", p, merge_sha=MERGE)] == ["created"]
    assert [r.status for r in import_tree(session_factory(), "kuhni", p.parent.parent / "2026-11", merge_sha=MERGE)] == ["created"]
    assert db.query(Article).count() == 2


# ---------- CLI ----------

def test_cli_exit_codes_and_report(db, cid, tmp_path, capsys):
    write(tmp_path)
    root = str(tmp_path / "content" / "kuhni")
    assert cli.main(["import", "kuhni", root, "--merge-sha", MERGE]) == 0
    assert "created\t01-kak-vybrat.md\tkak-vybrat" in capsys.readouterr().out
    assert cli.main(["import", "kuhni", root, "--merge-sha", MERGE]) == 0
    assert "unchanged 1" in capsys.readouterr().out
    write(tmp_path, name="02-bad.md", date="нет")
    assert cli.main(["import", "kuhni", root, "--merge-sha", MERGE]) == 1
    (tmp_path / "content" / "kuhni" / "2026-12" / "02-bad.md").unlink()
    a = art(db)
    approve(db, cid, a.id)
    db.execute(Publication.__table__.update().where(Publication.article_id == a.id).values(status="unknown"))
    db.commit()
    write(tmp_path, body="другой текст\n")
    assert cli.main(["import", "kuhni", root, "--merge-sha", MERGE]) == 3
    assert cli.main(["import", "kuhni", root, "--merge-sha", "zzz"]) == 1
    assert cli.main(["import"]) == 2


# ---------- связка с публикатором: согласовано + дата наступила ----------

def test_publisher_takes_only_approved_article_whose_date_has_come(db, cid, tmp_path):
    write(tmp_path)  # date 2026-12-15, публикуется с 14.12 21:00 UTC
    run_import(tmp_path)
    a = art(db)
    plat, clock = Platform(), FakeClock(datetime(2026, 12, 14, 20, 0, tzinfo=UTC))
    src = Source(site=FakeChannel(plat, target="kuhni.ru"))
    publisher(src, clock, Alerts()).run_once()
    assert plat.calls == 0  # не согласована
    approve(db, cid, a.id)
    publisher(src, clock, Alerts()).run_once()
    assert plat.calls == 0  # дата не наступила
    clock.advance(hours=2)
    publisher(src, clock, Alerts()).run_once()
    assert plat.calls == 1
    published = db.scalar(select(Publication).where(Publication.article_id == a.id).execution_options(populate_existing=True))
    assert published.status == "published" and published.published_sha256
    item = src.channels["site"].items[0]
    assert item.slug == "kak-vybrat" and "<h2>Раздел</h2>" in item.body
    assert item.published_on  # дата записи для площадок, которым она нужна


def test_text_changed_in_main_after_approval_is_not_published(db, cid, tmp_path):
    write(tmp_path, date="2026-12-01")
    run_import(tmp_path)
    approve(db, cid, art(db).id)
    write(tmp_path, date="2026-12-01", body=BODY + "\nДобавили абзац.\n")
    assert run_import(tmp_path)[0].status == "updated"
    plat, clock = Platform(), FakeClock(NOW + timedelta(days=1))
    publisher(Source(site=FakeChannel(plat)), clock, Alerts()).run_once()
    assert plat.calls == 0 and SECRET
