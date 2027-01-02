"""Импорт статей из content/ в базу (Issue #226): файлы -> article, публикатор берет согласованное по дате календаря.

Тесты на настоящем PostgreSQL; файлы синтетические (клиент kuhni, ничего реального). Поддельная площадка из test_publisher.
"""
import hashlib
import re
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from sqlalchemy import func, select
from test_person_locks import act, meet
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

from echo_api.models import Article, ArticleVariant, AuditLog, BriefExport, Client, Publication
from echo_api.publishing import __main__ as cli
from echo_api.publishing import content as c
from echo_api.publishing.importer import (
    ImportFileError,
    check_provenance,
    client_root_of,
    import_tree,
    parse_article,
)
from echo_api.publishing.mdrender import render_markdown

MERGE = "b" * 40
NOW = datetime(2026, 12, 11, 12, 0, tzinfo=UTC)
BODY = "Первый абзац статьи.\n\n## Раздел\n\n- пункт один\n- пункт два\n\n| a | b |\n|---|---|\n| 1 | 2 |\n"


def pa(path):
    return parse_article(path, client_root_of(path))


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


BRIEF_FULL = "abcdef123456" + "0" * 52   # полный sha256 выгрузки; brief_sha карточки (card) это его начало


def export_brief(db, client_id, sha=BRIEF_FULL, recipient="ech-content", slug="kuhni"):
    """Запись журнала выгрузки брифа клиента (привязка статьи к клиенту, Issue #618)."""
    db.add(BriefExport(client_id=client_id, client_ref=str(client_id), sha=sha, schema_version=1, fields=["about"],
                       recipient=recipient, path="content/%s/brief-public.md" % slug))
    db.commit()


@pytest.fixture
def cid(db):
    client_id = make_client(db, slug="kuhni")
    export_brief(db, client_id)
    return client_id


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
    a = pa(p)
    assert a.slug == "kak-vybrat" and a.status == "published" and a.channels == ("site",)
    assert a.content_sha256 == hashlib.sha256(p.read_bytes()).hexdigest()
    assert a.brief_sha == "abcdef123456"
    assert '<h2 id="razdel">Раздел</h2>' in a.html and "<table>" in a.html and "tablewrap" in a.html and "<li>пункт один</li>" in a.html
    # дата календаря: начало дня 15.12 по Москве = 14.12 21:00 UTC
    assert a.publish_after == datetime(2026, 12, 14, 21, 0, tzinfo=UTC)


def test_explicit_slug_wins_over_file_name(tmp_path):
    assert pa(write(tmp_path, slug="inoy-slug")).slug == "inoy-slug"


@pytest.mark.parametrize("over,reason", [
    ({"title": ""}, "title"), ({"description": None}, "description"), ({"date": "2026-02-30"}, "несуществующая"),
    ({"date": None}, "date"), ({"status": "ready"}, "status"), ({"slug": "Плохой"}, "slug"),
    ({"channels": "tg"}, "channels"), ({"channels": "site, site"}, "channels"), ({"channels": "site, fb"}, "channels"),
])
def test_bad_front_matter_is_refused(tmp_path, over, reason):
    p = write(tmp_path, **over)
    with pytest.raises(ImportFileError, match=reason):
        pa(p)


def test_h1_in_body_and_missing_front_matter_are_errors(tmp_path):
    with pytest.raises(ImportFileError, match="первого уровня"):
        pa(write(tmp_path, body="# Заголовок\n\nтекст\n"))
    p = tmp_path / "content" / "kuhni" / "x.md"
    p.write_text("без карточки", encoding="utf-8")
    with pytest.raises(ImportFileError, match="front matter"):
        pa(p)


def test_markdown_does_not_pass_raw_html_or_unsafe_links():
    html = render_markdown("<script>alert(1)</script>\n\n[x](javascript:alert(1)) [ok](https://a.ru/x) [rel](//evil.ru)\n\n"
                           "<div onclick=1>t</div> **жирный** ~~нет~~")
    assert "<script" not in html and "<div" not in html
    assert 'href="https://a.ru/x"' in html and "href=" + '"//evil.ru' not in html and "javascript" not in html.split("href=")[0].replace("[x](javascript:alert(1))", "")
    assert html.count("<a ") == 1  # опасные адреса остались текстом, ссылкой стала одна
    assert "<strong>жирный</strong>" in html and "<del>нет</del>" in html
    assert "&lt;script&gt;" in html
    # детерминирован: один вход, один выход
    assert render_markdown(BODY) == render_markdown(BODY)


# ---------- импорт в базу ----------

def test_import_creates_article_with_publication_and_calendar(db, cid, tmp_path):
    p = write(tmp_path)
    from echo_api.database import session_factory

    (r,) = import_tree(session_factory(), "kuhni", p, merge_sha=MERGE, now=NOW, pr_number=7)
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


def test_segment_is_saved_changed_and_checked(db, cid, tmp_path):
    p = write(tmp_path)
    run_import(tmp_path)
    assert art(db).segment == ""
    write(tmp_path, segment=" логистика ")
    run_import(tmp_path)
    assert art(db).segment == "логистика"
    write(tmp_path, segment="я" * 60)
    assert pa(p).segment == "я" * 60
    for bad in ("я" * 61, "<b>"):
        write(tmp_path, segment=bad)
        with pytest.raises(ImportFileError, match="segment"):
            pa(p)


def test_new_article_keeps_its_segment(db, cid, tmp_path):
    write(tmp_path, segment="логистика")
    run_import(tmp_path)
    assert art(db).segment == "логистика"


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


def test_draft_before_import_is_skipped(db, cid, tmp_path):
    write(tmp_path, status="draft")
    (r,) = run_import(tmp_path)
    assert r.status == "skipped" and art(db) is None


def test_draft_after_approval_withdraws_approval_and_publisher_skips_it(db, cid, tmp_path):
    p = write(tmp_path, channels="site, tg", date="2026-12-01")
    write_variant(p)
    run_import(tmp_path)
    a = art(db)
    approve(db, cid, a.id)
    assert c.approve_variant(db, cid, a.id, "tg", db.scalar(select(ArticleVariant.content_sha256)), user_id=None,
                             role="client", now=NOW)
    db.commit()
    write(tmp_path, channels="site, tg", date="2026-12-01", status="draft")
    (r,) = run_import(tmp_path)
    assert (r.status, r.reason) == ("withdrawn", "draft")
    a = art(db)
    assert a.status == "in_review" and a.approved_sha256 is None
    assert db.scalar(select(ArticleVariant.approved_sha256).execution_options(populate_existing=True)) is None
    assert db.scalar(select(func.count()).select_from(AuditLog).where(AuditLog.action == "article_withdrawn")) == 1
    assert run_import(tmp_path)[0].status == "skipped"  # повтор ничего не меняет
    plat = Platform()
    publisher(Source(site=FakeChannel(plat)), FakeClock(NOW + timedelta(days=1)), Alerts()).run_once()
    assert plat.calls == 0


def test_draft_after_publication_started_is_refused_and_untouched(db, cid, tmp_path):
    write(tmp_path)
    run_import(tmp_path)
    a = art(db)
    approve(db, cid, a.id)
    db.execute(Publication.__table__.update().where(Publication.article_id == a.id).values(status="unknown"))
    db.commit()
    write(tmp_path, status="draft")
    (r,) = run_import(tmp_path)
    assert (r.status, r.reason) == ("refused", "draft_article_unknown")
    assert art(db).status == "approved"


def test_channels_line_requires_its_posts_and_allows_more(db, cid, tmp_path):
    p = write(tmp_path, channels="site, tg")
    (r,) = run_import(tmp_path)
    assert r.status == "error" and "channels" in r.reason and art(db) is None  # нет файла варианта
    write_variant(p)
    write_variant(p, channel="site")
    assert run_import(tmp_path)[0].status == "error"  # такого канала поста нет
    (p.parent / "channels" / (p.stem + ".site.md")).unlink()
    write_variant(p, channel="vk")
    assert run_import(tmp_path)[0].status == "created"
    assert set(db.scalars(select(ArticleVariant.channel))) == {"tg", "vk"}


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
    assert got == {"2026-12/01-kak-vybrat.md": "created", "2026-12/02-bad.md": "error", "2026-12/03-tretya.md": "created"}


def test_category_from_file_decides_automatic_acceptance(db, cid, tmp_path):
    """Категория карточки доходит от файла до условия автоматического принятия (решение 1277)."""
    from echo_api.publishing.service_publication import acceptable

    write(tmp_path)
    write(tmp_path, name="02-lechenie.md", ymyl="медицина", title="Как лечить спину: таблица упражнений и сроков",
          primary_query="как лечить спину")
    write(tmp_path, name="03-bez-otmetki.md", ymyl=None, title="Как хранить посуду: таблица сроков и правил",
          primary_query="как хранить посуду")
    run_import(tmp_path)
    assert db.scalar(select(func.count()).select_from(Article)) >= 2
    assert set(db.scalars(select(Article.slug).where(acceptable()))) == {"kak-vybrat"}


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


# ---------- привязка статьи к клиенту по brief_sha (аудит A12-04, Issue #618) ----------

def test_article_with_brief_of_another_client_is_not_imported(db, cid, tmp_path):
    """Статья по брифу клиента А в каталоге клиента Б: у Б нет такой выгрузки, файл отвергнут, в базе ничего."""
    other = make_client(db, slug="mebel")
    export_brief(db, other, sha="5dda667dfec9" + "1" * 52, slug="mebel")
    write(tmp_path, brief_sha="5dda667dfec9")   # бриф клиента mebel лежит в каталоге kuhni
    (r,) = run_import(tmp_path)
    assert (r.status, r.reason) == ("error", "brief_mismatch")
    assert db.scalar(select(func.count()).select_from(Article)) == 0


@pytest.mark.parametrize("sha,reason", [
    (None, "brief_sha_missing"), ("", "brief_sha_missing"), ("xyz", "brief_sha_format"), ("ABCDEF123456", "brief_sha_format"),
    ("abcdef12345", "brief_sha_format"),            # короче 12 знаков префиксом не служит
    ("abcdef123457", "brief_mismatch"),             # той же длины, но не начало ни одной выгрузки
])
def test_brief_sha_must_be_start_of_clients_export(db, cid, tmp_path, sha, reason):
    write(tmp_path, brief_sha=sha)
    (r,) = run_import(tmp_path)
    assert (r.status, r.reason) == ("error", reason)
    assert db.scalar(select(func.count()).select_from(Article)) == 0


def test_brief_sha_is_checked_in_dry_run_and_full_sha_is_accepted(db, cid, tmp_path):
    write(tmp_path, brief_sha="abcdef123457")
    assert run_import(tmp_path, dry_run=True)[0].reason == "brief_mismatch"
    write(tmp_path, brief_sha=BRIEF_FULL)   # полный хеш тоже начало самого себя
    assert run_import(tmp_path)[0].status == "created"


def test_client_without_any_export_gets_no_articles(db, tmp_path):
    make_client(db, slug="kuhni")
    write(tmp_path)
    (r,) = run_import(tmp_path)
    assert (r.status, r.reason) == ("error", "brief_mismatch")


def test_older_export_and_deleted_copy_still_count_for_own_client(db, cid, tmp_path):
    """Без строки брифа в базе остается проверка принадлежности статьи клиенту по журналу выгрузок."""
    export_brief(db, cid, sha="fedcba654321" + "2" * 52)
    write(tmp_path, brief_sha="abcdef123456")
    assert run_import(tmp_path)[0].status == "created"


def _save_live_brief(db, cid, company):
    from echo_api import brief
    from echo_api.models import Brief

    data = {"company": company}
    full = brief.public_full_sha(brief.public_text(data, brief.site_domain(db, cid)))
    db.merge(Brief(client_id=cid, data=data, approved_sha=full, exported_sha=full))
    export_brief(db, cid, sha=full)
    return full


def test_live_brief_old_and_current_in_one_snapshot(db, cid, tmp_path):
    current = _save_live_brief(db, cid, "Новый профиль")
    write(tmp_path, name="01-old.md")
    write(tmp_path, name="02-new.md", brief_sha=current[:12], body=BODY + "Другой текст.\n")
    expected = [("refused", "brief_stale"), ("created", "")]
    assert [(r.status, r.reason) for r in run_import(tmp_path, dry_run=True)] == expected
    assert db.query(Article).count() == 0
    assert [(r.status, r.reason) for r in run_import(tmp_path)] == expected
    assert db.query(Article).one().brief_sha == current[:12]
    assert db.query(Publication).count() == 1


def _approved_then_new_brief(db, cid, tmp_path, **kw):
    """Статья принята и согласована, после этого клиент одобрил другой бриф. Возвращает прежний brief_sha и файл."""
    old = _save_live_brief(db, cid, "Старый профиль")
    p = write(tmp_path, brief_sha=old, **kw)
    if "tg" in kw.get("channels", ""):
        write_variant(p)
    assert run_import(tmp_path)[0].status == "created"
    approve(db, cid, art(db).id)
    if "tg" in kw.get("channels", ""):
        sha = db.scalar(select(ArticleVariant.content_sha256))
        assert c.approve_variant(db, cid, art(db).id, "tg", sha, user_id=None, role="client", now=NOW)
    db.commit()
    _save_live_brief(db, cid, "Новый профиль")
    return old, p


def _save_channels(db, cid, channels, company="Профиль"):
    from echo_api import brief
    from echo_api.models import Brief

    data = {"company": company, "channels": channels}
    full = brief.public_full_sha(brief.public_text(data, brief.site_domain(db, cid)))
    db.merge(Brief(client_id=cid, data=data, approved_sha=full, exported_sha=full))
    export_brief(db, cid, sha=full)
    return full


@pytest.mark.parametrize("before,after,ok", [
    ("tg", "tg, vk", True), ("", "vk", True), ("vk", "tg, max, vk, ok, dzen", True),
    ("tg, vk", "tg", False), ("tg", "vk", False), ("tg", "max, vk", False), ("tg", "", False),
])
def test_added_channel_keeps_brief_version_current(db, cid, tmp_path, before, after, ok):
    """Клиент подключил еще одну соцсеть: слова брифа те же. Убранный или замененный канал это другая версия."""
    old = _save_channels(db, cid, before)
    _save_channels(db, cid, after)
    write(tmp_path, brief_sha=old[:12])
    expected = ("created", "") if ok else ("refused", "brief_stale")
    for dry_run in (True, False):
        assert [(r.status, r.reason) for r in run_import(tmp_path, dry_run=dry_run)] == [expected]


def test_added_channel_lets_accepted_article_be_edited(db, cid, tmp_path):
    old = _save_channels(db, cid, "tg")
    write(tmp_path, brief_sha=old[:12])
    assert run_import(tmp_path)[0].status == "created"
    _save_channels(db, cid, "tg, vk")
    assert run_import(tmp_path)[0].status == "unchanged"
    write(tmp_path, brief_sha=old[:12], body=BODY + "Правка.\n")
    assert run_import(tmp_path)[0].status == "updated"
    assert art(db).withdrawn_at is None


def test_added_channel_together_with_other_text_is_stale(db, cid, tmp_path):
    old = _save_channels(db, cid, "tg")
    _save_channels(db, cid, "tg, vk", company="Новый профиль")
    write(tmp_path, brief_sha=old[:12])
    assert run_import(tmp_path)[0].reason == "brief_stale"


@pytest.mark.parametrize("broken", ["approved", "exported"])
def test_added_channel_still_needs_approved_and_exported_brief(db, cid, tmp_path, broken):
    from echo_api.models import Brief

    old = _save_channels(db, cid, "tg")
    current = _save_channels(db, cid, "tg, vk")
    if broken == "approved":
        db.get(Brief, cid).approved_sha = old
    else:
        db.delete(db.scalar(select(BriefExport).where(BriefExport.sha == current)))
    db.commit()
    write(tmp_path, brief_sha=old[:12])
    assert run_import(tmp_path)[0].reason == "brief_stale"


def test_added_channel_needs_full_sha_of_old_version_in_export_log(db, cid, tmp_path):
    from echo_api import brief

    old = brief.public_full_sha(brief.public_text({"company": "Профиль", "channels": "tg"}, brief.site_domain(db, cid)))
    export_brief(db, cid, sha=old[:12] + ("0" if old[12] != "0" else "1") + old[13:])
    _save_channels(db, cid, "tg, vk")
    write(tmp_path, brief_sha=old[:12])
    assert run_import(tmp_path)[0].reason == "brief_stale"


def test_totals_name_articles_refused_for_another_brief():
    from echo_api.publishing.importer import FileReport

    reports = [FileReport("a", "refused", "brief_stale", "a"), FileReport("b", "refused", "article_published", "b"),
               FileReport("c", "skipped", "brief_stale_unchanged", "c")]
    assert cli._totals({"refused": 2, "skipped": 1}, reports) == "refused 2, skipped 1, brief_stale 1"


def _site_pub(db):
    db.expire_all()
    return db.scalar(select(Publication).where(Publication.channel == "site"))


def test_live_brief_change_alone_keeps_article_and_approval(db, cid, tmp_path):
    _approved_then_new_brief(db, cid, tmp_path, channels="site, tg")
    approved = art(db).content_sha256
    for dry_run in (True, False):
        (r,) = run_import(tmp_path, dry_run=dry_run)
        assert (r.status, r.reason) == ("skipped", "brief_stale_unchanged")
    a = art(db)
    assert a.approved_sha256 == approved and a.withdrawn_at is None
    assert db.scalar(select(ArticleVariant.approved_sha256)) is not None


@pytest.mark.parametrize("change", [{"body": BODY + "Правка.\n"}, {"date": "2026-12-28"}])
def test_live_brief_other_version_in_main_withdraws_unstarted(db, cid, tmp_path, change):
    """Приемки PR 1095, С2 и Д1: прежний согласованный текст, которого в main уже нет, выйти не должен."""
    old, _ = _approved_then_new_brief(db, cid, tmp_path)
    html, after = art(db).html, art(db).publish_after
    write(tmp_path, brief_sha=old, **change)
    assert [(r.status, r.reason) for r in run_import(tmp_path, dry_run=True)] == [("refused", "brief_stale")]
    assert art(db).approved_sha256 is not None  # проба ничего не меняет
    assert [(r.status, r.reason) for r in run_import(tmp_path)] == [("refused", "brief_stale")]
    a = art(db)
    assert (a.approved_sha256, a.status) == (None, "in_review") and a.withdrawn_at is not None
    assert (a.html, a.publish_after) == (html, after)  # новый текст и дата тоже не приняты
    log = db.scalar(select(AuditLog).where(AuditLog.action == "article_withdrawn"))
    assert log.detail["reason"] == "brief_stale"
    # та же версия по текущему брифу возвращает статью на согласование
    new = _save_live_brief(db, cid, "Новый профиль")
    write(tmp_path, brief_sha=new, **change)
    assert run_import(tmp_path)[0].status == "updated"
    assert art(db).withdrawn_at is None and art(db).approved_sha256 is None


def test_live_brief_other_version_in_main_stops_auto_merge(db, cid, tmp_path):
    """Приемка PR 1095, С1: PR с прежним текстом ждет автослияния, в main текст уже другой."""
    old, _ = _approved_then_new_brief(db, cid, tmp_path)
    pub = _site_pub(db)
    pub.status, pub.last_reason = "awaiting", "auto_merge_wait"
    db.commit()
    assert run_import(tmp_path)[0].reason == "brief_stale_unchanged"
    assert _site_pub(db).last_reason == "auto_merge_wait"  # сменился только бриф: слияние не останавливаем
    write(tmp_path, brief_sha=old, body=BODY + "Правка.\n")
    run_import(tmp_path, dry_run=True)
    assert _site_pub(db).last_reason == "auto_merge_wait"
    assert [(r.status, r.reason) for r in run_import(tmp_path)] == [("refused", "brief_stale")]
    pub = _site_pub(db)
    assert (pub.status, pub.last_reason, pub.merge_tries) == ("awaiting", "auto_merge_stopped", c.MERGE_STOPPED)
    assert art(db).withdrawn_at is None


def _posts(db):
    db.expire_all()
    return {v.channel: v for v in db.scalars(select(ArticleVariant))}


def test_post_is_added_to_accepted_article_under_a_newer_brief(db, cid, tmp_path):
    """Пост дописан рядом с принятой статьей (docs/SOCIAL-POSTS.md): ее карточка, согласование и дата прежние."""
    _, p = _approved_then_new_brief(db, cid, tmp_path)
    approved = art(db).approved_sha256
    write_variant(p, body="Пост с советами: {{article_url}}", format="chek")
    assert [(r.status, r.reason) for r in run_import(tmp_path, dry_run=True)] == [("unchanged", "")]
    assert not _posts(db)
    assert [(r.status, r.reason) for r in run_import(tmp_path)] == [("unchanged", "")]
    v = _posts(db)["tg"]
    assert (v.body, v.format, v.origin) == ("Пост с советами: {{article_url}}", "chek", "import")
    assert art(db).approved_sha256 == approved and art(db).withdrawn_at is None
    assert [(r.status, r.reason) for r in run_import(tmp_path)] == [("skipped", "brief_stale_unchanged")]


def test_changed_post_under_a_newer_brief_replaces_only_its_channel(db, cid, tmp_path):
    old = _save_live_brief(db, cid, "Старый профиль")
    p = write(tmp_path, brief_sha=old, channels="site, tg, vk")
    write_variant(p, format="chek")
    write_variant(p, channel="vk")
    assert run_import(tmp_path)[0].status == "created"
    approve(db, cid, art(db).id)
    for channel, v in _posts(db).items():
        assert c.approve_variant(db, cid, art(db).id, channel, v.content_sha256, user_id=None, role="client", now=NOW)
    db.commit()
    _save_live_brief(db, cid, "Новый профиль")
    write_variant(p, body="Другой пост: {{article_url}}", format="vopros")
    assert [(r.status, r.reason) for r in run_import(tmp_path)] == [("unchanged", "")]
    got = _posts(db)
    assert (got["tg"].body, got["tg"].format, got["tg"].approved_sha256) == ("Другой пост: {{article_url}}", "vopros", None)
    assert got["vk"].approved_sha256 is not None and art(db).approved_sha256 is not None


def test_live_brief_change_ignores_announcement_built_by_server(db, cid, tmp_path):
    """Анонса, собранного сервером (решение 1272), в main нет: импорт не краснеет из-за него при каждом запуске."""
    _approved_then_new_brief(db, cid, tmp_path)
    a = art(db)
    db.add(ArticleVariant(client_id=cid, article_id=a.id, channel="tg", body="Анонс {{article_url}}", origin="auto",
                          body_sha256="a" * 64, content_sha256="a" * 64, approved_sha256="a" * 64))
    db.commit()
    assert [(r.status, r.reason) for r in run_import(tmp_path)] == [("skipped", "brief_stale_unchanged")]
    db.expire_all()
    assert db.scalar(select(ArticleVariant.approved_sha256)) == "a" * 64


def test_published_post_is_not_replaced_under_a_newer_brief(db, cid, tmp_path):
    _, p = _approved_then_new_brief(db, cid, tmp_path, channels="site, tg")
    before = _posts(db)["tg"].body
    db.scalar(select(Publication).where(Publication.channel == "tg")).status = "published"
    db.commit()
    write_variant(p, body="Другой анонс: {{article_url}}")
    run_import(tmp_path)
    v = _posts(db)["tg"]
    assert v.body == before and v.approved_sha256 is not None


def test_unknown_post_format_is_not_stored_and_codes_match_the_checker(db, cid, tmp_path):
    from echo_api.publishing.importer import POST_FORMATS

    write_variant(write(tmp_path), format="reklama")
    assert run_import(tmp_path)[0].status == "created"
    assert _posts(db)["tg"].format is None
    checker = (Path(__file__).parents[2] / "scripts" / "check_articles.py").read_text(encoding="utf-8")
    block = checker.split("POST_FORMATS = {", 1)[1].split("\n}", 1)[0]
    assert tuple(re.findall(r'(?m)^    "([a-z]+)": ', block)) == POST_FORMATS


def test_live_brief_withdrawal_frees_month_in_dry_run_and_real(db, cid, tmp_path):
    """Снятая по старому брифу версия освобождает место месяца, проба считает так же, как настоящий импорт."""
    from echo_api import strategy_service

    old, _ = _approved_then_new_brief(db, cid, tmp_path)
    strategy_service.set_month(db, cid, 1, "проверка")
    db.commit()
    new = _save_live_brief(db, cid, "Новый профиль")
    write(tmp_path, brief_sha=old, body=BODY + "Правка.\n")
    write(tmp_path, name="02-new.md", slug="vtoraya", brief_sha=new, body=BODY + "Другой текст.\n")
    expected = [("refused", "brief_stale"), ("created", "")]
    assert [(r.status, r.reason) for r in run_import(tmp_path, dry_run=True)] == expected
    assert [(r.status, r.reason) for r in run_import(tmp_path)] == expected


def test_live_brief_exported_but_not_approved_is_stale(db, cid, tmp_path):
    """Приемка PR 1095, С3: версия есть в журнале выгрузок, но одобрена другая."""
    from echo_api.models import Brief

    current = _save_live_brief(db, cid, "Новый профиль")
    db.get(Brief, cid).approved_sha = "0" * 64
    db.commit()
    write(tmp_path, brief_sha=current)
    assert run_import(tmp_path)[0].reason == "brief_stale"
    assert art(db) is None


def test_live_brief_is_checked_per_client(db, cid, tmp_path):
    """Один slug у двух клиентов: устаревший бриф одного не снимает и не принимает статью другого."""
    from echo_api.database import session_factory

    old, _ = _approved_then_new_brief(db, cid, tmp_path)
    other = make_client(db, slug="other-client", baseline=False)
    db.commit()
    sha = _save_live_brief(db, other, "Другая компания")
    path = tmp_path / "content" / "other-client" / "2026-12" / "01-kak-vybrat.md"
    path.parent.mkdir(parents=True)
    path.write_text(card(brief_sha=sha) + BODY, encoding="utf-8")
    assert import_tree(session_factory(), "other-client", path.parents[1], merge_sha=MERGE, now=NOW)[0].status == "created"
    approve(db, other, db.scalar(select(Article.id).where(Article.client_id == other)))
    db.commit()
    write(tmp_path, brief_sha=old, body=BODY + "Правка.\n")
    assert run_import(tmp_path)[0].reason == "brief_stale"
    db.expire_all()
    rows = {a.client_id: a for a in db.scalars(select(Article)).all()}
    assert rows[cid].withdrawn_at is not None
    assert rows[other].withdrawn_at is None and rows[other].approved_sha256 is not None


def test_live_brief_ignores_neighbour_article_and_export(db, cid, tmp_path):
    """Приемка PR 1256, Н1: своей статьи нет, у соседа такая же (slug, текст) есть. Берутся только свои статья и
    запись выгрузки."""
    from echo_api.database import session_factory
    from echo_api.models import Brief

    other = make_client(db, slug="other-client", baseline=False)
    db.commit()
    sha = _save_live_brief(db, other, "Общий профиль")
    path = tmp_path / "content" / "other-client" / "2026-12" / "01-kak-vybrat.md"
    path.parent.mkdir(parents=True)
    path.write_text(card(brief_sha=sha[:12]) + BODY, encoding="utf-8")
    assert import_tree(session_factory(), "other-client", path.parents[1], merge_sha=MERGE, now=NOW)[0].status == "created"
    approve(db, other, db.scalar(select(Article.id).where(Article.client_id == other)))
    db.commit()

    # у этого клиента прежняя выгрузка своя, текущая версия одобрена, но выгружена только у соседа
    db.merge(Brief(client_id=cid, data={"company": "Общий профиль"}, approved_sha=sha, exported_sha=sha))
    export_brief(db, cid, sha=sha[:12] + "f" * 52)
    db.commit()
    write(tmp_path, brief_sha=sha[:12])
    for dry_run in (True, False):  # тот же файл, что у соседа
        assert [(r.status, r.reason) for r in run_import(tmp_path, dry_run=dry_run)] == [("refused", "brief_stale")]
    write(tmp_path, brief_sha=sha[:12], body=BODY + "Правка.\n")
    assert [(r.status, r.reason) for r in run_import(tmp_path)] == [("refused", "brief_stale")]
    db.expire_all()
    [row] = db.scalars(select(Article)).all()
    assert row.client_id == other and row.withdrawn_at is None and row.approved_sha256 is not None


def test_live_brief_draft_can_withdraw_but_old_text_cannot_return(db, cid, tmp_path):
    old = _save_live_brief(db, cid, "Старый профиль")
    write(tmp_path, brief_sha=old)
    assert run_import(tmp_path)[0].status == "created"
    _save_live_brief(db, cid, "Другой профиль")
    write(tmp_path, brief_sha=old, status="draft")
    assert run_import(tmp_path)[0].status == "withdrawn"
    write(tmp_path, brief_sha=old)
    assert run_import(tmp_path)[0].reason == "brief_stale"
    assert art(db).withdrawn_at is not None


def test_live_brief_changed_after_export_without_new_export(db, cid, tmp_path):
    from echo_api.models import Brief

    old = _save_live_brief(db, cid, "Старый профиль")
    db.get(Brief, cid).data = {"company": "Правка после выгрузки"}
    db.commit()
    write(tmp_path, brief_sha=old)
    assert run_import(tmp_path)[0].reason == "brief_stale"
    assert art(db) is None


def test_live_brief_prefix_alone_is_not_an_export(db, cid, tmp_path):
    from echo_api import brief
    from echo_api.models import Brief

    data = {"company": "Профиль"}
    full = brief.public_full_sha(brief.public_text(data, brief.site_domain(db, cid)))
    db.add(Brief(client_id=cid, data=data, approved_sha=full))
    export_brief(db, cid, sha=full[:12] + ("0" if full[12] != "0" else "1") + full[13:])
    write(tmp_path, brief_sha=full[:12])
    assert run_import(tmp_path)[0].reason == "brief_stale"
    assert art(db) is None


def test_draft_does_not_need_brief_sha(db, cid, tmp_path):
    write(tmp_path, status="draft", brief_sha="000000000000")
    assert run_import(tmp_path)[0].status == "skipped"


def test_bad_file_does_not_block_good_one_and_cli_exit_is_error(db, cid, tmp_path, capsys):
    write(tmp_path, name="01-a.md")
    write(tmp_path, name="02-b.md", brief_sha="000000000000")
    got = {r.path: (r.status, r.reason) for r in run_import(tmp_path)}
    assert got == {"2026-12/01-a.md": ("created", ""), "2026-12/02-b.md": ("error", "brief_mismatch")}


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

def commit(root, msg="правка"):
    git(root, "add", "-A")
    git(root, "commit", "-q", "-m", msg)
    return git(root, "rev-parse", "HEAD")


def test_cli_exit_codes_and_report(db, cid, repo, capsys):
    root, sha = repo
    d = str(root / "content" / "kuhni")
    base = ["import", "kuhni", d, "--main-ref", "main"]
    assert cli.main(base) == 0
    assert "created\t2026-12/01-kak-vybrat.md\tkak-vybrat" in capsys.readouterr().out
    assert cli.main(base) == 0
    assert "unchanged 1" in capsys.readouterr().out
    write(root, name="02-bad.md", date="нет")
    commit(root)
    assert cli.main(base) == 1
    (root / "content" / "kuhni" / "2026-12" / "02-bad.md").unlink()
    commit(root)
    a = art(db)
    approve(db, cid, a.id)
    db.execute(Publication.__table__.update().where(Publication.article_id == a.id).values(status="unknown"))
    db.commit()
    write(root, body="другой текст\n")
    commit(root)
    assert cli.main(base) == 3
    assert cli.main([*base, "--merge-sha", "zzz"]) == 1
    assert cli.main(["import"]) == 2
    assert cli.main(["import", "--help"]) == 0


def test_cli_no_git_check_only_with_dry_run(db, cid, tmp_path, capsys):
    write(tmp_path)
    d = str(tmp_path / "content" / "kuhni")
    assert cli.main(["import", "kuhni", d, "--merge-sha", MERGE, "--no-git-check"]) == 2
    assert "--dry-run" in capsys.readouterr().err and db.query(Article).count() == 0
    assert cli.main(["import", "kuhni", d, "--merge-sha", MERGE]) == 1  # не git-репозиторий: происхождение не проверить
    assert cli.main(["import", "kuhni", d, "--merge-sha", MERGE, "--no-git-check", "--dry-run"]) == 0
    assert db.query(Article).count() == 0


def test_pr_number_only_for_single_file(db, cid, tmp_path):
    write(tmp_path)
    write(tmp_path, name="02-vtoraya.md", title="Вторая статья про кухни: таблица материалов и цен 2026")
    from echo_api.database import session_factory

    with pytest.raises(c.ContentError, match="--pr"):
        import_tree(session_factory(), "kuhni", tmp_path / "content" / "kuhni", merge_sha=MERGE, pr_number=9)
    assert db.query(Article).count() == 0
    one = import_tree(session_factory(), "kuhni", tmp_path / "content" / "kuhni" / "2026-12" / "01-kak-vybrat.md",
                      merge_sha=MERGE, pr_number=9)
    assert one[0].status == "created" and art(db).pr_number == 9


def test_lone_cr_is_refused(db, cid, tmp_path):
    p = write(tmp_path)
    p.write_bytes(p.read_bytes().replace(b"ymyl: \xd0\xbd\xd0\xb5\xd1\x82\n", b"ymyl: \xd0\xbd\xd0\xb5\xd1\x82\rslug: evil\n", 1))
    assert b"\rslug: evil" in p.read_bytes()
    (r,) = run_import(tmp_path)
    assert r.status == "error" and "управляющие" in r.reason and db.query(Article).count() == 0


def test_symlinked_file_outside_client_is_not_read_for_duplicate_check(db, cid, tmp_path):
    outside = tmp_path / "secret.md"
    outside.write_text(card(slug="kak-vybrat") + BODY, encoding="utf-8")
    write(tmp_path)
    (tmp_path / "content" / "kuhni" / "2026-12" / "02-ssylka.md").symlink_to(outside)
    got = {r.path: r for r in run_import(tmp_path)}
    assert got["2026-12/01-kak-vybrat.md"].status == "created"  # ссылка не стала «дублем» и не прочитана
    assert got["2026-12/02-ssylka.md"].status == "error" and "ссылк" in got["2026-12/02-ssylka.md"].reason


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
    assert item.slug == "kak-vybrat" and '<h2 id="razdel">Раздел</h2>' in item.body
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


# ---------- приемка «сломай» (PR 235, 72750bc): атаки, которые должны быть отбиты ----------

def test_attack_same_slug_in_two_files_imports_neither(db, cid, tmp_path):
    write(tmp_path, month="2026-11", name="01-a.md", slug="odin", date="2026-11-10")
    write(tmp_path, month="2026-12", name="01-b.md", slug="odin", title="Другой заголовок статьи про кухни и ремонт")
    got = run_import(tmp_path)
    assert [r.status for r in got] == ["error", "error"] and all("slug odin" in r.reason for r in got)
    assert db.query(Article).count() == 0
    # один файл тоже не импортируется: двойник лежит в другом месяце
    from echo_api.database import session_factory

    one = import_tree(session_factory(), "kuhni", tmp_path / "content" / "kuhni" / "2026-12" / "01-b.md",
                      merge_sha=MERGE)
    assert one[0].status == "error" and db.query(Article).count() == 0


def test_attack_rerun_with_unique_slugs_does_not_flip(db, cid, tmp_path):
    write(tmp_path, month="2026-11", name="01-a.md", slug="odin")
    write(tmp_path, month="2026-12", name="01-b.md", slug="dva", title="Другой заголовок статьи про кухни и ремонт")
    assert [r.status for r in run_import(tmp_path)] == ["created", "created"]
    assert [r.status for r in run_import(tmp_path)] == ["unchanged", "unchanged"]


@pytest.mark.parametrize("field", ["title", "description"])
def test_attack_html_in_title_or_description_is_refused(db, cid, tmp_path, field):
    write(tmp_path, **{field: "Кухни <img src=x onerror=alert(1)> недорого и быстро"})
    (r,) = run_import(tmp_path)
    assert r.status == "error" and "< и >" in r.reason and db.query(Article).count() == 0


def test_attack_path_outside_content_is_refused(db, cid, tmp_path):
    d = tmp_path / "elsewhere" / "2026-12"
    d.mkdir(parents=True)
    (d / "01-kak-vybrat.md").write_text(card() + BODY, encoding="utf-8")
    from echo_api.database import session_factory

    with pytest.raises(c.ContentError, match="content/<клиент>"):
        import_tree(session_factory(), "kuhni", tmp_path / "elsewhere", merge_sha=MERGE)
    assert db.query(Article).count() == 0


def test_attack_symlinked_channels_dir_cannot_read_other_client(db, cid, tmp_path):
    make_client(db, slug="drugoy")
    other = tmp_path / "content" / "drugoy" / "2026-12"
    other.mkdir(parents=True)
    write_variant(write(tmp_path, channels="site, tg"), body="Анонс клиента kuhni {{article_url}}")  # настоящий вариант
    real = tmp_path / "content" / "kuhni" / "2026-12" / "channels"
    foreign = other / "channels"
    foreign.mkdir()
    (foreign / "01-kak-vybrat.tg.md").write_text(
        "---\narticle: 01-kak-vybrat\nchannel: tg\n---\nЧужой анонс {{article_url}}\n", encoding="utf-8")
    for f in real.iterdir():
        f.unlink()
    real.rmdir()
    real.symlink_to(foreign, target_is_directory=True)
    (r,) = run_import(tmp_path)
    assert r.status == "error" and "ссылк" in r.reason
    assert db.query(ArticleVariant).count() == 0 and db.query(Article).count() == 0


def test_attack_symlinked_client_dir_or_month_is_refused(db, cid, tmp_path):
    make_client(db, slug="drugoy")
    write(tmp_path)
    alias = tmp_path / "content" / "alias"
    alias.symlink_to(tmp_path / "content" / "kuhni", target_is_directory=True)
    from echo_api.database import session_factory

    with pytest.raises((c.ContentError, ImportFileError)):
        import_tree(session_factory(), "alias", alias, merge_sha=MERGE)
    month = tmp_path / "content" / "kuhni" / "2026-10"
    month.symlink_to(tmp_path / "content" / "kuhni" / "2026-12", target_is_directory=True)
    assert [r.path for r in run_import(tmp_path)] == ["2026-12/01-kak-vybrat.md"]  # ссылка на месяц не читается
    assert db.query(Article).count() == 1


@pytest.mark.parametrize("sep", ["\x85", "\x0b", "\x0c", "\u2028", "\u2029", "\x00"])
def test_attack_hidden_line_separator_cannot_override_date(db, cid, tmp_path, sep):
    p = write(tmp_path)
    text = p.read_text(encoding="utf-8").replace("ymyl: нет", "ymyl: нет" + sep + "date: 2026-01-01", 1)
    p.write_text(text, encoding="utf-8")
    (r,) = run_import(tmp_path)
    assert r.status == "error" and "управляющие" in r.reason and db.query(Article).count() == 0


def test_report_path_includes_month(db, cid, tmp_path):
    write(tmp_path, month="2026-11", name="01-a.md", slug="a-one")
    write(tmp_path, month="2026-12", name="01-a.md", slug="a-two", title="Другой заголовок статьи про кухни и ремонт")
    assert sorted(r.path for r in run_import(tmp_path)) == ["2026-11/01-a.md", "2026-12/01-a.md"]


# ---------- потолок статей месяца (З4) ----------

def set_cap(db, cid, override=None, package=None, legacy=False, started_on=None):
    """Потолок клиента: исключение с причиной (strategy_month_override, решение 827) и открытый тариф; единственный
    источник потолка: service_package.month_cap."""
    from datetime import date

    from echo_api.models import Client, ServicePackage, now

    db.execute(Client.__table__.update().where(Client.id == cid).values(
        strategy_month_override=override, strategy_month_override_reason=None if override is None else "тест потолка",
        strategy_month_override_at=None if override is None else now(), strategy_month_override_legacy=legacy))
    if package is not None:
        db.add(ServicePackage(client_id=cid, plan_title="Старт", articles_per_month=package, term_months=12,
                              started_on=started_on or date(2020, 1, 1), opening_balance=0))
    db.commit()


def write_n(root, n, month="2026-12", day="2026-12-15"):
    return [write(root, month=month, name="%02d-a%d.md" % (i, i), slug="art-%s-%d" % (month, i), date=day,
                  title="Заголовок статьи %d про кухни и расчет цены" % i) for i in range(1, n + 1)]


def test_month_cap_refuses_new_article_over_cap(db, cid, tmp_path):
    set_cap(db, cid, override=2)
    write_n(tmp_path, 3)
    got = [(r.status, r.reason) for r in run_import(tmp_path)]
    assert got[:2] == [("created", ""), ("created", "")]
    assert got[2] == ("capped", "month_cap_exceeded 2026-12 2/2 override")
    assert db.query(Article).count() == 2 and db.query(Publication).count() == 2
    assert art(db, "art-2026-12-3") is None


def test_month_cap_comes_from_package_and_override_beats_it(db, cid, tmp_path):
    set_cap(db, cid, override=5, package=1, legacy=True)  # перенесенное число уступает начавшемуся тарифу (month_cap)
    write_n(tmp_path, 2)
    got = [(r.status, r.reason) for r in run_import(tmp_path)]
    assert got == [("created", ""), ("capped", "month_cap_exceeded 2026-12 1/1 package")]
    set_cap(db, cid, override=2, legacy=False)  # исключение с причиной сильнее тарифа
    set_cap(db, make_client(db, slug="sosed"), override=9, legacy=True)  # чужой признак не переносится в отчет
    assert [(r.status, r.reason) for r in run_import(tmp_path)] == [("unchanged", ""), ("created", "")]
    write_n(tmp_path, 3)
    assert run_import(tmp_path)[2].reason == "month_cap_exceeded 2026-12 2/2 override"


def test_month_cap_of_future_package_limits_articles_dated_from_its_start(db, cid, tmp_path, monkeypatch):
    from datetime import date

    from echo_api import service_package
    from echo_api.publishing import importer

    monkeypatch.setattr(service_package, "today", lambda: date(2026, 12, 15))  # тариф еще не начался
    set_cap(db, cid, package=1, started_on=date(2027, 1, 10))
    write_n(tmp_path, 2, month="2026-12", day="2026-12-20")  # до начала тарифа: потолка нет
    write_n(tmp_path, 2, month="2027-01", day="2027-01-10")  # с первого дня тарифа
    got = [(r.status, r.reason) for r in run_import(tmp_path)]
    assert got == [("created", ""), ("created", ""), ("created", ""), ("capped", "month_cap_exceeded 2027-01 1/1 package")]
    left = [importer.month_left(db, cid, y, m, now=NOW) for y, m in ((2026, 12), (2027, 1), (2027, 2))]
    assert left == [None, 0, 1]


def test_month_cap_of_started_package_limits_earlier_dates_too(db, cid, tmp_path):
    from datetime import date

    set_cap(db, cid, package=1, started_on=date(2026, 12, 5))  # уже начался
    write_n(tmp_path, 2, month="2026-12", day="2026-12-01")
    assert [r.reason for r in run_import(tmp_path)] == ["", "month_cap_exceeded 2026-12 1/1 package"]


def test_month_left_in_start_month_takes_the_smaller_cap(db, cid, monkeypatch):
    from datetime import date

    from echo_api import service_package
    from echo_api.publishing import importer

    monkeypatch.setattr(service_package, "today", lambda: date(2026, 12, 15))  # тариф еще не начался
    set_cap(db, cid, override=1, package=3, legacy=True, started_on=date(2027, 1, 20))
    left = [importer.month_left(db, cid, 2027, m, now=NOW) for m in (1, 2)]
    assert left == [1, 3]  # январь: на даты до начала действует прежнее число


def test_month_cap_report_names_migrated_number_as_legacy(db, cid, tmp_path, monkeypatch):
    from datetime import date

    from echo_api import service_package

    monkeypatch.setattr(service_package, "today", lambda: date(2026, 12, 15))  # тариф еще не начался
    set_cap(db, make_client(db, slug="drugoy"), override=1)  # чужой признак не переносится на этого клиента
    set_cap(db, cid, override=1, package=3, legacy=True, started_on=date(2027, 1, 1))
    write_n(tmp_path, 2, month="2026-12")
    write_n(tmp_path, 4, month="2027-01", day="2027-01-05")  # тариф уже действует на эти даты: число уступает ему
    got = [r.reason for r in run_import(tmp_path) if r.status == "capped"]
    assert got == ["month_cap_exceeded 2026-12 1/1 legacy", "month_cap_exceeded 2027-01 3/3 package"]


def test_month_cap_waits_and_is_taken_when_cap_grows(db, cid, tmp_path):
    set_cap(db, cid, override=1)
    write_n(tmp_path, 2)
    assert [r.status for r in run_import(tmp_path)] == ["created", "capped"]
    assert [r.status for r in run_import(tmp_path)] == ["unchanged", "capped"]  # повтор ничего не ломает
    set_cap(db, cid, override=2)
    assert [r.status for r in run_import(tmp_path)] == ["unchanged", "created"]
    assert db.query(Article).count() == 2


def test_month_cap_is_per_month_and_uses_moscow_month(db, cid, tmp_path):
    set_cap(db, cid, override=1)
    write_n(tmp_path, 1, month="2026-12", day="2026-12-31")
    write_n(tmp_path, 2, month="2027-01", day="2027-01-01")
    write_n(tmp_path, 1, month="2027-02", day="2027-02-01")
    got = [(r.path, r.status) for r in run_import(tmp_path)]
    assert got == [("2026-12/01-a1.md", "created"), ("2027-01/01-a1.md", "created"), ("2027-01/02-a2.md", "capped"),
                   ("2027-02/01-a1.md", "created")]


def test_month_cap_does_not_reject_article_already_in_month(db, cid, tmp_path):
    set_cap(db, cid, override=2)
    paths = write_n(tmp_path, 2)
    assert [r.status for r in run_import(tmp_path)] == ["created", "created"]
    set_cap(db, cid, override=1)  # потолок снизили: принятые статьи остаются и правятся
    paths[1].write_text(paths[1].read_text(encoding="utf-8") + "\nДобавка.\n", encoding="utf-8")
    assert [r.status for r in run_import(tmp_path)] == ["unchanged", "updated"]


def test_month_cap_withdrawn_article_frees_place_and_readmission_takes_it(db, cid, tmp_path):
    set_cap(db, cid, override=1)
    first, second = write_n(tmp_path, 2)
    assert [r.status for r in run_import(tmp_path)] == ["created", "capped"]
    first.write_text(first.read_text(encoding="utf-8").replace("status: published", "status: draft"), encoding="utf-8")
    assert [r.status for r in run_import(tmp_path)] == ["withdrawn", "created"]
    first.write_text(first.read_text(encoding="utf-8").replace("status: draft", "status: published"), encoding="utf-8")
    got = run_import(tmp_path)
    assert [r.status for r in got] == ["capped", "unchanged"] and got[0].reason.startswith("month_cap_exceeded")


def test_month_cap_other_client_and_no_cap_do_not_limit(db, cid, tmp_path):
    other = make_client(db, slug="drugoy")
    set_cap(db, other, override=1)
    write_n(tmp_path, 3)  # у клиента kuhni потолка нет (None): ограничения нет
    assert [r.status for r in run_import(tmp_path)] == ["created"] * 3


def test_month_cap_draft_is_not_counted_or_refused(db, cid, tmp_path):
    set_cap(db, cid, override=1)
    write(tmp_path, name="01-x.md", status="draft", slug="chernovik")
    write(tmp_path, name="02-y.md", slug="y-one")
    assert [r.status for r in run_import(tmp_path)] == ["skipped", "created"]


def test_month_cap_dry_run_counts_new_articles_of_this_run(db, cid, tmp_path):
    set_cap(db, cid, override=2)
    write_n(tmp_path, 3)
    assert [r.status for r in run_import(tmp_path, dry_run=True)] == ["created", "created", "capped"]
    assert db.query(Article).count() == 0


def test_month_cap_cli_exit_code_three(db, cid, tmp_path, capsys):
    set_cap(db, cid, override=1)
    now = datetime.now(UTC)  # у команды нет своих часов: прошлый месяц она отклонила бы как month_cap_past_month
    month = "%d-%02d" % (now.year + 1, 1)
    write_n(tmp_path, 2, month=month, day=month + "-15")
    code = cli.main(["import", "kuhni", str(tmp_path / "content" / "kuhni"), "--no-git-check", "--dry-run",
                     "--merge-sha", MERGE])
    out = capsys.readouterr().out
    assert code == 3 and "итого: capped 1, created 1" in out and "capped\t%s/02-a2.md\tart-%s-2\tmonth_cap_exceeded %s 1/1 override" % (month, month, month) in out


def test_month_cap_check_runs_after_brief_check_and_leaves_no_rows(db, cid, tmp_path):
    set_cap(db, cid, override=1)
    write_n(tmp_path, 1)
    write(tmp_path, name="09-z.md", slug="z-slug", brief_sha="ffffffffffff")
    got = [(r.status, r.reason) for r in run_import(tmp_path)]
    assert got == [("created", ""), ("error", "brief_mismatch")]


def move(root, path, day):
    """Перенос даты статьи (файл остается на месте, меняется поле date и текст: новая версия)."""
    path.write_text(path.read_text(encoding="utf-8").replace("date: 2026-12-15", "date: " + day) + "\nПравка.\n",
                    encoding="utf-8")


def test_month_cap_move_of_approved_article_into_full_month_withdraws_old_version(db, cid, tmp_path):
    set_cap(db, cid, override=1)
    first, second = write_n(tmp_path, 2, month="2026-12", day="2026-12-15")
    second.unlink()
    write_n(tmp_path, 1, month="2027-01", day="2027-01-20")  # январь занят
    assert [r.status for r in run_import(tmp_path)] == ["created", "created"]
    a = art(db, "art-2026-12-1")
    approve(db, cid, a.id)
    move(tmp_path, first, "2027-01-15")  # в main статью исправили и перенесли в полный месяц
    got = run_import(tmp_path)
    assert got[0].status == "capped" and got[0].reason.startswith("month_cap_exceeded 2027-01")
    db.expire_all()
    a = art(db, "art-2026-12-1")
    assert a.withdrawn_at is not None and a.approved_sha256 is None and a.status != "approved"  # прежняя версия не выйдет
    assert db.scalar(select(AuditLog.id).where(AuditLog.action == "article_withdrawn", AuditLog.object_id == str(a.id)))
    # место освободилось: тот же файл при следующем импорте возвращает статью, если январь опустел (потолок вырос)
    set_cap(db, cid, override=2)
    assert run_import(tmp_path)[0].status == "updated"  # новый текст в main: возвращается как новая версия без согласования
    db.expire_all()
    a = art(db, "art-2026-12-1")
    assert a.withdrawn_at is None and a.approved_sha256 is None and a.publish_after.month == 1


def test_month_cap_move_of_started_article_is_refused_and_untouched(db, cid, tmp_path):
    set_cap(db, cid, override=1)
    (first,) = write_n(tmp_path, 1, month="2026-12", day="2026-12-15")
    write_n(tmp_path, 1, month="2027-01", day="2027-01-20")
    run_import(tmp_path)
    a = art(db, "art-2026-12-1")
    approve(db, cid, a.id)
    db.execute(Publication.__table__.update().where(Publication.article_id == a.id).values(status="unknown"))
    db.commit()
    move(tmp_path, first, "2027-01-15")
    got = run_import(tmp_path)[0]
    assert got.status == "refused" and got.reason.startswith("month_cap_article_")
    db.expire_all()
    assert art(db, "art-2026-12-1").withdrawn_at is None


def test_month_cap_past_month_is_refused_for_new_and_moved_articles(db, cid, tmp_path):
    set_cap(db, cid, override=5)
    (first,) = write_n(tmp_path, 1, month="2026-12", day="2026-12-15")
    write(tmp_path, month="2026-11", name="01-old.md", slug="old-one", date="2026-11-02",
          title="Старая статья про кухни и расчет цены")
    got = [(r.path, r.status, r.reason) for r in run_import(tmp_path)]
    assert ("2026-11/01-old.md", "capped", "month_cap_past_month 2026-11") in got  # новая статья прошлого месяца
    assert [g[1] for g in got if g[0].startswith("2026-12")] == ["created"]
    move(tmp_path, first, "2026-11-30")  # принятая статья переносится в прошлый месяц
    got = [r for r in run_import(tmp_path) if r.path == "2026-12/01-a1.md"]
    assert got[0].status == "capped" and got[0].reason == "month_cap_past_month 2026-11"
    db.expire_all()
    assert art(db, "art-2026-12-1").withdrawn_at is not None


def test_month_cap_past_month_has_no_effect_without_cap_and_for_accepted_article(db, cid, tmp_path):
    write(tmp_path, month="2026-11", name="01-old.md", slug="old-one", date="2026-11-02",
          title="Старая статья про кухни и расчет цены")
    assert [r.status for r in run_import(tmp_path)] == ["created"]  # потолка нет
    set_cap(db, cid, override=1)
    assert [r.status for r in run_import(tmp_path)] == ["unchanged"]  # принятая статья своего месяца остается


def test_month_cap_dry_run_matches_real_import_when_dates_move(db, cid, tmp_path):
    set_cap(db, cid, override=1)
    (jan,) = write_n(tmp_path, 1, month="2027-01", day="2027-01-20")
    assert [r.status for r in run_import(tmp_path)] == ["created"]
    write(tmp_path, month="2026-12", name="02-new.md", slug="new-dec", title="Новая статья декабря про кухни и расчет")
    jan.write_text(jan.read_text(encoding="utf-8").replace("date: 2027-01-20", "date: 2026-12-20"), encoding="utf-8")
    # файлы идут по месяцам: сначала декабрь (новая статья, занимает место), затем январская статья переезжает в полный декабрь
    probe = [(r.path, r.status) for r in run_import(tmp_path, dry_run=True)]
    real = [(r.path, r.status) for r in run_import(tmp_path)]
    assert probe == real


# ---------- происхождение файлов (git) ----------

def git(cwd, *args):
    import subprocess

    out = subprocess.run(["git", "-C", str(cwd), "-c", "user.email=t@t", "-c", "user.name=t", *args],
                         capture_output=True, text=True, check=True)
    return out.stdout.strip()


@pytest.fixture
def repo(tmp_path):
    git(tmp_path, "init", "-q", "-b", "main")
    write(tmp_path)
    git(tmp_path, "add", "-A")
    git(tmp_path, "commit", "-q", "-m", "статья")
    return tmp_path, git(tmp_path, "rev-parse", "HEAD")


def test_provenance_clean_main_checkout_passes(repo):
    root, sha = repo
    check_provenance(root / "content" / "kuhni", sha, "main")


def test_provenance_refuses_dirty_untracked_ignored_and_wrong_sha(repo):
    root, sha = repo
    d = root / "content" / "kuhni"
    with pytest.raises(c.ContentError, match="HEAD"):
        check_provenance(d, "c" * 40, "main")
    art_file = d / "2026-12" / "01-kak-vybrat.md"
    art_file.write_text(art_file.read_text(encoding="utf-8") + "\nправка без коммита\n", encoding="utf-8")
    with pytest.raises(c.ContentError, match="не чистая"):
        check_provenance(d, sha, "main")
    git(root, "checkout", "--", ".")
    (d / "2026-12" / "02-new.md").write_text("x", encoding="utf-8")
    with pytest.raises(c.ContentError, match="не чистая"):
        check_provenance(d, sha, "main")
    (d / "2026-12" / "02-new.md").unlink()
    (root / ".gitignore").write_text("*.secret\n", encoding="utf-8")
    git(root, "add", "-A")
    git(root, "commit", "-q", "-m", "ignore")
    sha2 = git(root, "rev-parse", "HEAD")
    (d / "2026-12" / "03.secret").write_text("x", encoding="utf-8")
    with pytest.raises(c.ContentError, match="не чистая"):
        check_provenance(d, sha2, "main")


def test_provenance_refuses_commit_outside_main_and_non_git(repo, tmp_path_factory):
    root, _ = repo
    git(root, "checkout", "-q", "-b", "feature")
    (root / "x.txt").write_text("x", encoding="utf-8")
    git(root, "add", "-A")
    git(root, "commit", "-q", "-m", "вне main")
    with pytest.raises(c.ContentError, match="вершине"):
        check_provenance(root / "content" / "kuhni", git(root, "rev-parse", "HEAD"), "main")
    with pytest.raises(c.ContentError, match="не в git"):
        check_provenance(tmp_path_factory.mktemp("plain"), MERGE, "main")


def test_cli_checks_provenance_before_import(db, cid, repo, capsys):
    root, sha = repo
    d = str(root / "content" / "kuhni")
    assert cli.main(["import", "kuhni", d, "--main-ref", "main"]) == 0  # sha берется из HEAD
    assert db.query(Article).count() == 1
    (root / "content" / "kuhni" / "2026-12" / "01-kak-vybrat.md").write_text("грязь", encoding="utf-8")
    assert cli.main(["import", "kuhni", d, "--main-ref", "main"]) == 1
    assert "не чистая" in capsys.readouterr().err


@pytest.mark.parametrize("vec", ["[a](</\t/evil.ru>)", "[a](/\\evil.ru)", "[a](%2F%2Fevil.ru)", "[a](JaVaScRiPt:x)",
                                 "[a](&#106;avascript:alert(1))", "![a](data:text/html,x)", "[a]( //evil.ru)"])
def test_markdown_link_bypasses_stay_text(vec):
    import re

    for url in re.findall(r'(?:href|src)="([^"]*)"', render_markdown(vec)):
        assert re.match(r"^(?:https?://|mailto:|tel:|/(?![/\\]|%09|%0a|%0d|%5c)|#)", url, re.I), url


def test_provenance_refuses_old_main_commit(repo):
    root, old = repo
    art_file = root / "content" / "kuhni" / "2026-12" / "01-kak-vybrat.md"
    art_file.write_text(art_file.read_text(encoding="utf-8") + "\nНовый абзац.\n", encoding="utf-8")
    new = commit(root)
    git(root, "checkout", "-q", old)  # старый коммит main: чистая копия, HEAD равен SHA, коммит достижим из main
    with pytest.raises(c.ContentError, match="вершине"):
        check_provenance(root / "content" / "kuhni", old, "main")
    git(root, "checkout", "-q", "main")
    check_provenance(root / "content" / "kuhni", new, "main")


# ---------- рендер как в блоге (site/lib/blog.mjs, marked) ----------

FIXTURES = Path(__file__).parent / "fixtures" / "markdown"


def _flat(html):
    import re

    return re.sub(r">\s+<", "><", html.strip())


def test_render_matches_blog_on_sample():
    got = render_markdown((FIXTURES / "sample.md").read_text(encoding="utf-8"))
    assert _flat(got) == _flat((FIXTURES / "sample.html").read_text(encoding="utf-8"))


def test_render_bare_urls_become_links_and_unsafe_link_keeps_text():
    html = render_markdown("Смотри https://a.ru/x и www.b.ru, а [текст](javascript:alert(1)) и example.com без схемы.")
    assert '<a href="https://a.ru/x">https://a.ru/x</a>' in html and '<a href="http://www.b.ru">www.b.ru</a>' in html
    assert "<p>Смотри" in html and "текст и example.com без схемы" in html and "javascript" not in html
    assert html.count("<a ") == 2


# ---------- релиз на сервере: import-release (echo-ctl content-import) ----------

def test_import_release_imports_known_clients_and_skips_unknown(db, cid, tmp_path):
    from echo_api.database import session_factory
    from echo_api.publishing.importer import import_release

    write(tmp_path)
    other = tmp_path / "content" / "neznakomyy" / "2026-12"
    other.mkdir(parents=True)
    (other / "01-x.md").write_text(card() + BODY, encoding="utf-8")
    got = import_release(session_factory(), tmp_path / "content", merge_sha=MERGE, now=NOW)
    assert [r.status for r in got["kuhni"]] == ["created"]
    assert [(r.status, r.reason) for r in got["neznakomyy"]] == [("skipped", "client_missing")]
    assert db.query(Article).count() == 1
    again = import_release(session_factory(), tmp_path / "content", merge_sha=MERGE, now=NOW)
    assert [r.status for r in again["kuhni"]] == ["unchanged"]


def test_import_release_one_client_failure_does_not_stop_others(db, cid, tmp_path):
    from echo_api.database import session_factory
    from echo_api.publishing.importer import import_release

    make_client(db, slug="vtoroy")
    write(tmp_path)
    bad = tmp_path / "content" / "vtoroy" / "2026-12"
    bad.mkdir(parents=True)
    (bad / "01-x.md").write_text("без карточки", encoding="utf-8")
    got = import_release(session_factory(), tmp_path / "content", merge_sha=MERGE, now=NOW)
    assert got["kuhni"][0].status == "created" and got["vtoroy"][0].status == "error"


def test_import_release_requires_content_dir_and_sha(db, cid, tmp_path):
    from echo_api.database import session_factory
    from echo_api.publishing.importer import import_release

    with pytest.raises(c.ContentError, match="content/"):
        import_release(session_factory(), tmp_path, merge_sha=MERGE)
    (tmp_path / "content").mkdir()
    got = import_release(session_factory(), tmp_path / "content", merge_sha=MERGE)
    assert got == {}


def test_cli_import_release_exit_codes(db, cid, tmp_path, capsys):
    write(tmp_path)
    d = str(tmp_path / "content")
    assert cli.main(["import-release", d, "--merge-sha", MERGE]) == 0
    out = capsys.readouterr().out
    assert "created\tkuhni\t2026-12/01-kak-vybrat.md\tkak-vybrat" in out and "итого: created 1" in out
    assert cli.main(["import-release", d, "--merge-sha", "zzz"]) == 1
    write(tmp_path, name="02-bad.md", date="нет")
    assert cli.main(["import-release", d, "--merge-sha", MERGE]) == 1
    (tmp_path / "content" / "kuhni" / "2026-12" / "02-bad.md").unlink()
    a = art(db)
    approve(db, cid, a.id)
    db.execute(Publication.__table__.update().where(Publication.article_id == a.id).values(status="unknown"))
    db.commit()
    write(tmp_path, body="другой текст\n")
    assert cli.main(["import-release", d, "--merge-sha", MERGE]) == 3
    assert cli.main(["import-release", d, "--merge-sha", MERGE, "--dry-run"]) == 3
    assert cli.main(["import-release"]) == 2


def test_cli_import_release_writes_import_mark_in_db(db, cid, tmp_path, capsys, monkeypatch):
    """Отметка полного импорта в базе (Issue #622, решение 1259): пишет только import-release с
    ECHO_IMPORT_SOURCE (его ставит echo-ctl) и только при коде 0 или 3; import-mark ext печатает ее для echo-ctl."""
    from echo_api.models import ContentImportMark
    from echo_api.publishing import restore_guard as rg

    def mark(source):
        db.expire_all()
        return db.get(ContentImportMark, source)

    write(tmp_path)
    d = str(tmp_path / "content")
    assert cli.main(["import-release", d, "--merge-sha", MERGE]) == 0
    assert mark("release") is None and mark("ext") is None, "без ECHO_IMPORT_SOURCE отметки нет (ручной запуск)"
    assert cli.main(["import-mark", "ext"]) == 0 and capsys.readouterr().out.endswith("content-ext=нет\n")

    monkeypatch.setenv("ECHO_IMPORT_SOURCE", "release")
    assert cli.main(["import-release", d, "--merge-sha", MERGE, "--dry-run"]) == 0
    assert mark("release") is None, "проба отметку не пишет"
    other = tmp_path / "content" / "neznakomyy" / "2026-12"
    other.mkdir(parents=True)
    (other / "01-x.md").write_text(card() + BODY, encoding="utf-8")
    assert cli.main(["import-release", d, "--merge-sha", MERGE]) == 0
    m = mark("release")
    assert (m.sha, m.rc, m.missing, m.commit_time) == (MERGE, 0, 1, None) and m.started_at <= m.finished_at
    assert rg.imports(db)["release"].sha == MERGE

    # ext: без времени коммита (прежний echo-ctl) импорт идет, отметки нет; код 1 отметку не меняет; код 3 пишет rc=3
    monkeypatch.setenv("ECHO_IMPORT_SOURCE", "ext")
    capsys.readouterr()
    assert cli.main(["import-release", d, "--merge-sha", MERGE]) == 0 and mark("ext") is None
    assert "отметка импорта в базу не пишется" in capsys.readouterr().err
    monkeypatch.setenv("ECHO_IMPORT_COMMIT_TIME", "сегодня")
    assert cli.main(["import-release", d, "--merge-sha", MERGE]) == 2, "время коммита не число"
    monkeypatch.setenv("ECHO_IMPORT_COMMIT_TIME", "1765000000")
    assert cli.main(["import-release", d, "--merge-sha", "zzz"]) == 2, "для отметки --merge-sha 40 hex"
    assert cli.main(["import-release", d, "--merge-sha", MERGE]) == 0
    assert (mark("ext").sha, mark("ext").commit_time, mark("ext").rc) == (MERGE, 1765000000, 0)
    capsys.readouterr()
    assert cli.main(["import-mark", "ext"]) == 0
    assert capsys.readouterr().out == "content-ext=%s ct=1765000000 missing=1 rc=0\n" % MERGE
    first = mark("ext").started_at
    db.execute(ContentImportMark.__table__.update().where(ContentImportMark.source == "ext").values(commit_time=None))
    db.commit()
    assert cli.main(["import-mark", "ext"]) == 0
    assert capsys.readouterr().out == "content-ext=нет\n", "без времени коммита echo-ctl вершину не сравнит"
    write(tmp_path, name="02-bad.md", date="нет")
    assert cli.main(["import-release", d, "--merge-sha", "c" * 40]) == 1
    assert (mark("ext").sha, mark("ext").started_at) == (MERGE, first), "код 1: отметка прежняя"
    (tmp_path / "content" / "kuhni" / "2026-12" / "02-bad.md").unlink()
    a = art(db)
    approve(db, cid, a.id)
    db.execute(Publication.__table__.update().where(Publication.article_id == a.id).values(status="unknown"))
    db.commit()
    write(tmp_path, body="другой текст\n")
    assert cli.main(["import-release", d, "--merge-sha", "c" * 40]) == 3
    assert (mark("ext").sha, mark("ext").rc) == ("c" * 40, 3)

    monkeypatch.setenv("ECHO_IMPORT_SOURCE", "release")
    assert cli.main(["import-release", d, "--merge-sha", MERGE]) == 2, "у релиза времени коммита нет"
    monkeypatch.setenv("ECHO_IMPORT_SOURCE", "other")
    monkeypatch.delenv("ECHO_IMPORT_COMMIT_TIME")
    assert cli.main(["import-release", d, "--merge-sha", MERGE]) == 1, "неизвестный источник снимка"
    monkeypatch.setenv("ECHO_IMPORT_SOURCE", "release")
    # начало отметки раньше чтения файлов: импорт, начатый до включения запрета, иначе засчитался бы как начатый после
    from echo_api.publishing import importer

    real, called = importer.import_release, []
    monkeypatch.setattr(importer, "import_release", lambda *a, **kw: (called.append(cli.utcnow()), real(*a, **kw))[1])
    assert cli.main(["import-release", d, "--merge-sha", "d" * 40]) == 3
    assert mark("release").sha == "d" * 40 and mark("release").started_at <= called[0]
    monkeypatch.setenv("ECHO_IMPORT_COMMIT_TIME", "1765000001")
    assert cli.main(["import-release", d, "--merge-sha", "e" * 40, "--source", "ext"]) == 3
    assert mark("ext").sha == "c" * 40, "ключ разошелся с окружением echo-ctl: отметки нет"
    assert cli.main(["import-mark"]) == 2 and cli.main(["import-mark", "release"]) == 2


def test_article_not_accepted_during_hold_is_checked_when_accepted_after_release(db, cid, tmp_path):
    """Issue #622: во время запрета потолок месяца не пустил потерянную статью (рост потолка пропал вместе с базой), импорт
    при этом полный и запрет снят. Когда потолок вернут, статья приходит новой строкой без следов первого выхода. Ее дата
    не позже снятия, поэтому строка помечается на сверку, а статья с датой позже снятия выходит обычным порядком."""
    from echo_api.publishing import restore_guard as rg

    held, released = datetime(2026, 12, 21, 9, 0, tzinfo=UTC), datetime(2026, 12, 21, 9, 30, tzinfo=UTC)
    set_cap(db, cid, override=1)
    rg.hold(db, held, window_from=held - timedelta(hours=30))
    db.commit()
    write(tmp_path, name="01-a.md", slug="vyshla-do-kopii", date="2026-12-15", title="Первая статья про кухни и расчет цены")
    write(tmp_path, name="02-b.md", slug="vyshla-posle-kopii", date="2026-12-20", title="Вторая статья про кухни и расчет цены")
    write(tmp_path, name="03-c.md", slug="eshche-ne-vyhodila", date="2026-12-25", title="Третья статья про кухни и расчет цены")
    assert [r.status for r in run_import(tmp_path)] == ["created", "capped", "capped"]
    for source in ("release", "ext"):
        rg.record_import(db, source, sha=MERGE, commit_time=None, missing=0, rc=3, started_at=held, finished_at=held)
    assert rg.release(db, released, user_id=None, note="проверено по BACKUP.md", confirmed=True)
    db.commit()
    set_cap(db, cid, override=3)
    assert [r.status for r in run_import(tmp_path)] == ["unchanged", "created", "created"]
    marks = {a.slug: p.restore_check for a, p in db.execute(
        select(Article, Publication).join(Publication, Publication.article_id == Article.id))}
    assert marks == {"vyshla-do-kopii": True, "vyshla-posle-kopii": True, "eshche-ne-vyhodila": False}


# ---------- приемка «сломай» PR 1259: статья, не принятая во время запрета, вернулась с новой датой ----------

LOST = "vyshla-posle-kopii"
LOST_TITLE = "Вторая статья про кухни и расчет цены"


class _Release:
    """Полный импорт обоих источников настоящей командой echo-ctl (`import-release`) по поддельным часам."""

    def __init__(self, monkeypatch, root, clock):
        self.root, self.clock, self.patch = root, clock, monkeypatch
        monkeypatch.setattr(cli, "utcnow", lambda: clock())

    def __call__(self) -> list[int]:
        out = []
        for source in ("release", "ext"):
            self.patch.setenv("ECHO_IMPORT_SOURCE", source)
            if source == "ext":
                self.patch.setenv("ECHO_IMPORT_COMMIT_TIME", "1765000000")
            else:
                self.patch.delenv("ECHO_IMPORT_COMMIT_TIME", raising=False)
            out.append(cli.main(["import-release", str(self.root / "content"), "--merge-sha", MERGE]))
        return out


def _unaccepted(db) -> set[str]:
    from echo_api.models import RestoreUnaccepted

    db.rollback()
    return set(db.scalars(select(RestoreUnaccepted.key)))


@pytest.mark.parametrize("case", ["capped", "past_month", "draft"])
def test_lost_article_returned_with_new_date_is_not_posted_twice(db, cid, tmp_path, monkeypatch, case):
    """Статья вышла после копии, строк в восстановленной базе нет. Полный импорт во время запрета ее не принял, запрет снят.
    Потом статью вернули с датой позже снятия: прежний потолок поднят (capped), месяц сменился и прежнюю дату импорт с
    потолком не примет никогда (past_month), черновик снова опубликован (draft). Второго поста нет, решает человек."""
    from sqlalchemy import text

    from echo_api.publishing import restore_guard as rg

    clock, alerts = FakeClock(datetime(2026, 12, 21, 9, 0, tzinfo=UTC)), Alerts()
    plat = Platform()
    adapters = Source(site=FakeChannel(plat))
    full = _Release(monkeypatch, tmp_path, clock)
    f = write(tmp_path, name="02-b.md", slug=LOST, date="2026-12-20", title=LOST_TITLE)
    assert [r.status for r in run_import(tmp_path, now=clock())] == ["created"]
    approve(db, cid, art(db, LOST).id)
    publisher(adapters, clock, alerts).run_once()
    assert plat.count() == 1
    db.execute(text("DELETE FROM publication"))
    db.execute(text("DELETE FROM article"))
    db.commit()
    plat.similar = True  # пост со slug статьи на площадке есть, ключ маркера у новой строки другой

    if case == "draft":
        write(tmp_path, name="02-b.md", slug=LOST, date="2026-12-20", title=LOST_TITLE, status="draft")
    else:
        write(tmp_path, name="01-a.md", slug="zanimaet-mesto", date="2026-12-31", title="Первая статья про кухни и расчет цены")
        set_cap(db, cid, override=1)
    clock.advance(minutes=5)
    rg.hold(db, clock(), window_from=clock() - timedelta(hours=30))
    db.commit()
    clock.advance(minutes=5)
    assert full() == ([0, 0] if case == "draft" else [3, 3]) and art(db, LOST) is None
    assert _unaccepted(db) == {rg.article_key("kuhni", LOST)}
    assert rg.release(db, clock(), user_id=None, note="проверено по BACKUP.md", confirmed=True)
    db.commit()

    set_cap(db, cid, override=5)
    if case == "past_month":
        clock.advance(days=12)
        run_import(tmp_path, now=clock())
        assert art(db, LOST) is None, "прежнюю дату импорт с потолком не примет: остается только новая"
    new_date = (clock() + timedelta(days=2)).date().isoformat()
    f.write_text(f.read_text(encoding="utf-8").replace("date: 2026-12-20", "date: " + new_date)
                 .replace("status: draft", "status: published"), encoding="utf-8")
    run_import(tmp_path, now=clock())
    a = art(db, LOST)
    p = db.scalar(select(Publication).where(Publication.article_id == a.id))
    assert p.restore_check
    approve(db, cid, a.id)
    for _ in range(4):
        clock.advance(days=1)
        publisher(adapters, clock, alerts).run_once()
    db.refresh(p)
    assert plat.count() == 1 and p.status == "unknown" and p.needs_human


def test_full_import_during_hold_records_unaccepted_articles(db, cid, tmp_path, monkeypatch):
    """Что записывает полный импорт: клиент без записи в базе (по файлам, slug из front matter или имени файла), статья
    сверх потолка; принятая не записывается. Без запрета и в пробе записей нет; чужая статья с тем же slug не задета."""
    from echo_api.publishing import restore_guard as rg

    clock = FakeClock(datetime(2026, 12, 21, 9, 0, tzinfo=UTC))
    full = _Release(monkeypatch, tmp_path, clock)
    write(tmp_path, name="01-a.md", slug="prinyata", date="2026-12-15", title="Первая статья про кухни и расчет цены")
    write(tmp_path, name="02-b.md", slug=LOST, date="2026-12-25", title=LOST_TITLE)
    set_cap(db, cid, override=1)
    other = tmp_path / "content" / "okna" / "2026-12"
    other.mkdir(parents=True)
    (other / "01-iz-imeni.md").write_text(card() + BODY, encoding="utf-8")
    (other / "02-x.md").write_text(card(slug="iz-polya") + BODY, encoding="utf-8")
    (other / "03-bez-kartochki.md").write_text("текст", encoding="utf-8")
    assert full() == [3, 3] and _unaccepted(db) == set(), "запрета нет: записывать нечего"
    rg.hold(db, clock(), window_from=clock())
    db.commit()
    monkeypatch.setenv("ECHO_IMPORT_SOURCE", "release")
    monkeypatch.delenv("ECHO_IMPORT_COMMIT_TIME")
    assert cli.main(["import-release", str(tmp_path / "content"), "--merge-sha", MERGE, "--dry-run"]) == 3
    assert _unaccepted(db) == set(), "проба ничего не пишет"
    assert full() == [3, 3] and full() == [3, 3], "повтор не падает на тех же записях"
    assert _unaccepted(db) == {rg.article_key("kuhni", LOST), rg.article_key("okna", "iz-imeni"),
                               rg.article_key("okna", "iz-polya"), rg.article_key("okna", "bez-kartochki")}
    assert rg.release(db, clock(), user_id=None, note="проверено по BACKUP.md", confirmed=True)
    db.commit()
    okna = make_client(db, slug="okna")
    after = clock() + timedelta(days=9)
    assert rg.new_rows_need_check(db, okna, "iz-polya", after) and rg.new_rows_need_check(db, cid, LOST, after)
    assert not rg.new_rows_need_check(db, cid, "iz-polya", after), "тот же slug у другого клиента не задет"
    assert not rg.new_rows_need_check(db, okna, "novaya", after)


def test_import_mark_failure_gives_code_1(db, cid, tmp_path, monkeypatch, capsys):
    """Записать отметку или непринятые статьи не удалось: код 1 и нет ни того, ни другого. Код 0 или 3 означал бы для
    echo-ctl «импортировано», и снятие запрета ждало бы отметку, которой нет."""
    from echo_api.publishing import restore_guard as rg

    clock = FakeClock(datetime(2026, 12, 21, 9, 0, tzinfo=UTC))
    full = _Release(monkeypatch, tmp_path, clock)
    write(tmp_path, status="draft")
    rg.hold(db, clock(), window_from=clock())
    db.commit()

    def broken(*a, **kw):
        raise RuntimeError("нет базы")

    with monkeypatch.context() as m:
        m.setattr(rg, "record_import", broken)
        assert full() == [1, 1]
    assert "отметку импорта записать не удалось: RuntimeError" in capsys.readouterr().err
    assert _unaccepted(db) == set() and set(rg.imports(db).values()) == {None}, "одна транзакция: не записано ничего"
    assert full() == [0, 0] and len(_unaccepted(db)) == 1


def test_brief_lost_with_database_blocks_release_until_exported_again(db, tmp_path, monkeypatch):
    """Порядок BACKUP.md: бриф клиента выгрузили после копии, запись о выгрузке пропала вместе с базой. Импорт дает
    brief_mismatch и код 1, отметки нет, отказ снятия называет причину; после новой выгрузки того же брифа код 0."""
    from echo_api.publishing import restore_guard as rg

    clock = FakeClock(datetime(2026, 12, 21, 9, 0, tzinfo=UTC))
    full = _Release(monkeypatch, tmp_path, clock)
    write(tmp_path)
    kuhni = make_client(db, slug="kuhni")
    rg.hold(db, clock(), window_from=clock())
    db.commit()
    assert full() == [1, 1] and set(rg.imports(db).values()) == {None}
    with pytest.raises(rg.GuardError, match="кодом 1.*brief_mismatch"):
        rg.release(db, clock(), user_id=None, note="проверено по BACKUP.md", confirmed=True)
    db.rollback()
    export_brief(db, kuhni)
    assert full() == [0, 0]
    assert rg.release(db, clock(), user_id=None, note="проверено по BACKUP.md", confirmed=True)


@pytest.mark.parametrize("case", ["with_article", "next_import", "accepted", "absent"])
def test_new_channel_of_restored_article_is_checked(db, cid, tmp_path, monkeypatch, case):
    """Статья есть в копии, а вариант канала добавили и выпустили после нее. Во время запрета статья черновик, после
    снятия вернулась с новой датой: новая строка варианта тоже идет на сверку, а не вторым анонсом. Вариант могли
    вернуть и отдельным импортом, когда сама статья уже принята. accepted: статья при запрете принята, дату сдвинули;
    absent: файла при запрете не было, статью вернули после снятия с прежней датой, вариант добавили еще позже."""
    from echo_api.publishing import restore_guard as rg

    clock = FakeClock(datetime(2026, 12, 21, 9, 0, tzinfo=UTC))
    full = _Release(monkeypatch, tmp_path, clock)
    f = write(tmp_path, date="2026-12-20")
    if case == "absent":
        f.unlink()
    run_import(tmp_path, now=clock())
    rg.hold(db, clock(), window_from=clock() - timedelta(hours=30))
    db.commit()
    if case in ("with_article", "next_import"):
        write(tmp_path, date="2026-12-20", status="draft")
    assert full() == [0, 0]
    assert rg.release(db, clock(), user_id=None, note="проверено по BACKUP.md", confirmed=True)
    db.commit()
    if case == "next_import":
        write(tmp_path, date="2026-12-28")
        assert [r.status for r in run_import(tmp_path, now=clock())] == ["updated"]
    if case == "absent":
        clock.advance(minutes=5)
        write(tmp_path, date="2026-12-20")
        assert [r.status for r in run_import(tmp_path, now=clock())] == ["created"]
    write_variant(write(tmp_path, date="2026-12-20" if case == "absent" else "2026-12-28", channels="site, tg"))
    run_import(tmp_path, now=clock())
    rows = {p.channel: p.restore_check for p in db.scalars(select(Publication))}
    assert rows == {"site": True, "tg": True}


def test_unaccepted_articles_by_report_status(tmp_path):
    """Непринятой считается статья с любым итогом, кроме принятого: отказ, снятие, потолок, остановка (в том числе всего
    клиента, когда отчет без slug). Принятые статьи (и тот же файл при устаревшем брифе), наборы тем и строка о
    пропуске сверки файлов не попадают."""
    from echo_api.publishing.importer import HOLD_REASON, FileReport, unaccepted_articles

    write(tmp_path, name="01-ostanovlen.md")
    reports = [FileReport("p", s, "", "s-" + s) for s in ("created", "updated", "readmitted", "unchanged", "skipped",
                                                          "capped", "refused", "withdrawn", "topics_refused")]
    reports.append(FileReport("-", "skipped", "file_removed_check"))
    reports.append(FileReport("p", "skipped", "brief_stale_unchanged", "tot-zhe-fayl"))  # статья уже в базе (решение 1256)
    root = tmp_path / "content"
    assert unaccepted_articles(root, {"okna": reports}) == {
        ("okna", "s-" + s) for s in ("skipped", "capped", "refused", "withdrawn")}
    held = {"kuhni": [FileReport("2026-12/01-ostanovlen.md", "skipped", HOLD_REASON)]}
    assert unaccepted_articles(root, held) == {("kuhni", "ostanovlen")}


def test_import_release_uses_start_time_for_month_cap(db, cid, tmp_path, monkeypatch):
    """Дата импорта это время его начала по часам команды: от нее же считается прошлый месяц для потолка."""
    full = _Release(monkeypatch, tmp_path, FakeClock(datetime(2031, 5, 2, 9, 0, tzinfo=UTC)))
    write(tmp_path, date="2031-05-20", month="2031-05")
    write(tmp_path, name="02-b.md", slug="proshlyy-mesyac", date="2031-04-20", month="2031-04", title=LOST_TITLE)
    set_cap(db, cid, override=5)
    assert full() == [3, 3]
    assert art(db) is not None and art(db, "proshlyy-mesyac") is None


@pytest.mark.parametrize("removed", [False, True])
def test_import_and_the_acceptance_button_do_not_deadlock(db, cid, tmp_path, removed):
    """Кнопка автопринятия держит замок публикации и ждет клиента, а импорт брал их наоборот (#1514)."""
    path = write(tmp_path)
    if removed:
        assert [r.status for r in run_import(tmp_path)] == ["created"]
        path.unlink()

    def button(s):  # порядок строк articles_routes.put_auto_accept
        c.lock_client(s, cid)
        return s.scalar(select(Client.id).where(Client.id == cid).with_for_update())

    reports, seen = meet(db, lambda: run_import(tmp_path), r"pg_advisory_xact_lock", act(db, button))
    assert ([r.status for r in reports], seen) == (["withdrawn" if removed else "created"], cid)


def test_post_cover_is_stored_replaced_and_a_wrong_one_does_not_stop_the_post(db, cid, tmp_path):
    p = write(tmp_path)
    write_variant(p, format="chek", cover="truck", cover_text="Сайт переехал. | А страницы?")
    assert run_import(tmp_path)[0].status == "created"
    assert _posts(db)["tg"].cover == "truck: Сайт переехал. | А страницы?"
    write_variant(p, format="chek", cover="lens", cover_text="Что пропустили?")
    run_import(tmp_path)
    assert _posts(db)["tg"].cover == "lens: Что пропустили?"
    write_variant(p, format="chek", cover="new-scene", cover_text="Что пропустили?")
    run_import(tmp_path)
    assert (_posts(db)["tg"].cover, _posts(db)["tg"].format) == (None, "chek")


@pytest.mark.parametrize("known_format", [None, "chek"])
def test_cover_unknown_to_the_old_release_is_added_without_a_new_approval(db, cid, tmp_path, known_format):
    """Файл поста прежний, а поля дописал новый релиз сервера: согласован тот же файл, вышедший пост не трогаем."""
    p = write(tmp_path)
    write_variant(p, format="chek", cover="truck", cover_text="Куда | дели?")
    run_import(tmp_path)
    post = _posts(db)["tg"]
    post.format, post.cover, post.approved_sha256 = known_format, None, post.content_sha256
    db.commit()
    assert run_import(tmp_path)[0].status == "unchanged"
    db.expire_all()
    post = _posts(db)["tg"]
    assert (post.format, post.cover, post.approved_sha256) == ("chek", "truck: Куда | дели?", post.content_sha256)
    post.cover = None
    db.scalar(select(Publication).where(Publication.channel == "tg")).status = "published"
    db.commit()
    assert run_import(tmp_path)[0].status == "unchanged"
    db.expire_all()
    assert _posts(db)["tg"].cover is None


def test_cover_replaces_the_one_of_the_server_made_announcement(db, cid, tmp_path):
    p = write(tmp_path)
    write_variant(p)
    run_import(tmp_path)
    _posts(db)["tg"].origin = "auto"
    db.commit()
    write_variant(p, format="chek", cover="truck", cover_text="Куда | дели?")
    run_import(tmp_path)
    db.expire_all()
    assert (_posts(db)["tg"].origin, _posts(db)["tg"].cover) == ("import", "truck: Куда | дели?")
