"""Удаленный или переименованный файл статьи (Issue #619, аудит A12-01): импорт всего каталога клиента снимает
статью, файла которой в снимке нет, как `status: draft`; начатая публикация дает отказ; второй публикации при
переименовании нет.

Тесты на настоящем PostgreSQL; файлы синтетические (клиент kuhni), площадка поддельная (test_publisher).
"""
import shutil
import uuid
from datetime import timedelta

import pytest
from sqlalchemy import func, select, update
from test_publisher import Alerts, FakeChannel, FakeClock, Platform, Source, approve, imp, make_client, publisher
from test_publishing_import import MERGE, NOW, art, card, export_brief, run_import, write, write_variant

from echo_api.database import session_factory
from echo_api.models import Article, ArticleVariant, AuditLog, Publication
from echo_api.publishing import __main__ as cli
from echo_api.publishing import content as c
from echo_api.publishing.importer import import_release, import_tree

LATER = NOW + timedelta(days=30)  # даты статей наступили, предел публикатора не мешает


@pytest.fixture
def cid(db):
    client_id = make_client(db, slug="kuhni")
    export_brief(db, client_id)
    return client_id


def publish(db):
    plat = Platform()
    publisher(Source(site=FakeChannel(plat)), FakeClock(LATER), Alerts()).run_once()
    return plat


def kuhni(tmp_path):
    return tmp_path / "content" / "kuhni"


def withdrawn_events(db, reason="file_removed_from_main"):
    return [d for d in db.scalars(select(AuditLog.detail).where(AuditLog.action == "article_withdrawn"))
            if d.get("reason") == reason]


def statuses(reports):
    return [(r.path, r.status, r.reason, r.slug) for r in reports]


def test_removed_file_withdraws_approved_article_and_publisher_skips_it(db, cid, tmp_path):
    p = write(tmp_path, date="2026-12-01")
    write(tmp_path, name="02-drugaya-tema.md", date="2026-12-01", title="Другая тема про кухни: расчет и таблица")
    run_import(tmp_path)
    approve(db, cid, art(db).id)
    p.unlink()
    got = run_import(tmp_path)
    assert statuses(got) == [("2026-12/02-drugaya-tema.md", "unchanged", "", "drugaya-tema"),
                             ("-", "withdrawn", "file_removed", "kak-vybrat")]
    a = art(db)
    assert a.withdrawn_at is not None and a.approved_sha256 is None and a.status == "in_review"
    assert len(withdrawn_events(db)) == 1
    assert publish(db).calls == 0
    # согласовать снятую статью нельзя, пока файл не вернется
    assert not c.approve_article(db, cid, a.id, a.content_sha256, user_id=None, role="client", now=NOW)
    db.rollback()
    # повтор импорта той же вершины строку не повторяет и ничего не меняет
    assert statuses(run_import(tmp_path)) == [("2026-12/02-drugaya-tema.md", "unchanged", "", "drugaya-tema")]
    assert len(withdrawn_events(db)) == 1
    # файл вернули: обычный возврат после снятия (решение 84), согласование новое
    write(tmp_path, date="2026-12-01")
    got = {r.slug: (r.status, r.reason) for r in run_import(tmp_path)}
    assert got["kak-vybrat"] == ("readmitted", "withdrawn")
    assert art(db).withdrawn_at is None and art(db).approved_sha256 is None


def test_renamed_file_gives_no_second_publication(db, cid, tmp_path):
    p = write(tmp_path, date="2026-12-01")
    run_import(tmp_path)
    approve(db, cid, art(db).id)
    # переименование файла: новый slug, прежний файл исчез
    p.rename(p.with_name("01-kak-vybrat-kuhnyu.md"))
    got = {r.slug: (r.status, r.reason) for r in run_import(tmp_path)}
    assert got == {"kak-vybrat-kuhnyu": ("created", ""), "kak-vybrat": ("withdrawn", "file_removed")}
    assert art(db, "kak-vybrat").withdrawn_at is not None
    assert art(db, "kak-vybrat-kuhnyu").status == "in_review"
    assert publish(db).calls == 0  # прежняя снята, новая не согласована
    approve(db, cid, art(db, "kak-vybrat-kuhnyu").id)
    plat = publish(db)
    assert plat.calls == 1 and len(plat.posts) == 1
    rows = db.execute(select(Article.slug, Publication.status).join(Publication, Publication.article_id == Article.id)
                      .where(Publication.status == "published")).all()
    assert rows == [("kak-vybrat-kuhnyu", "published")]


def test_slug_change_inside_same_file_is_a_rename_too(db, cid, tmp_path):
    write(tmp_path, date="2026-12-01")
    run_import(tmp_path)
    approve(db, cid, art(db).id)
    write(tmp_path, date="2026-12-01", slug="kak-vybrat-kuhnyu")
    got = {r.slug: r.status for r in run_import(tmp_path)}
    assert got == {"kak-vybrat-kuhnyu": "created", "kak-vybrat": "withdrawn"}
    assert publish(db).calls == 0


def test_removed_file_with_started_publication_is_refused_and_untouched(db, cid, tmp_path, capsys):
    p = write(tmp_path, date="2026-12-01")
    run_import(tmp_path)
    a = art(db)
    approve(db, cid, a.id)
    db.execute(update(Publication).where(Publication.article_id == a.id).values(status="unknown"))
    db.commit()
    p.unlink()
    (tmp_path / "content" / "kuhni" / "2026-12").rmdir()
    write(tmp_path, name="02-drugaya-tema.md", title="Другая тема про кухни: расчет и таблица")
    got = run_import(tmp_path)
    assert ("-", "refused", "file_removed_article_unknown", "kak-vybrat") in statuses(got)
    a = art(db)
    assert a.status == "approved" and a.approved_sha256 and a.withdrawn_at is None
    assert withdrawn_events(db) == []
    # CLI: код 3 (нужен человек), отдельный счетчик в «итого:»
    assert cli.main(["import-release", str(tmp_path / "content"), "--merge-sha", MERGE]) == 3
    out = capsys.readouterr().out
    assert "refused\tkuhni\t-\tkak-vybrat\tfile_removed_article_unknown" in out
    assert "итого: refused 1, unchanged 1, file_removed 1" in out


def test_published_article_whose_file_was_removed_is_refused_once(db, cid, tmp_path, capsys):
    """Вышла и сверена: с площадки не снимаем, но человек должен узнать (код 3 один раз, событие в журнале); следующие
    импорты молчат, чтобы не краснел каждый (приемки PR 686: Ж1 на 326ec56, С1 на 2e7b2f4)."""
    p = write(tmp_path, date="2026-12-01")
    write(tmp_path, name="02-drugaya-tema.md", date="2026-12-01", title="Другая тема про кухни: расчет и таблица")
    run_import(tmp_path)
    approve(db, cid, art(db).id)
    assert publish(db).calls == 1
    p.unlink()
    d = str(tmp_path / "content")
    assert cli.main(["import-release", d, "--merge-sha", MERGE]) == 3
    out = capsys.readouterr().out
    assert "refused\tkuhni\t-\tkak-vybrat\tfile_removed_article_published" in out
    assert "итого: refused 1, unchanged 1, file_removed 1" in out
    assert art(db).withdrawn_at is None  # вышедшая остается в счетчиках пакета, результатах и блоге
    events = db.scalars(select(AuditLog.object_id).where(AuditLog.action == "article_file_removed_published")).all()
    assert events == [str(art(db).id)]
    for _ in range(2):
        assert cli.main(["import-release", d, "--merge-sha", MERGE]) == 0
        assert "итого: unchanged 1\n" in capsys.readouterr().out


def test_published_article_file_removed_resets_unstarted_variant_each_time(db, cid, tmp_path):
    p = write(tmp_path, date="2026-12-01", channels="site, tg")
    write_variant(p)
    run_import(tmp_path)
    a = art(db)
    approve(db, cid, a.id)
    assert publish(db).calls == 1  # сайт вышел, анонс не согласован
    vsha = db.scalar(select(ArticleVariant.content_sha256))

    def approve_tg():
        assert c.approve_variant(db, cid, a.id, "tg", vsha, user_id=None, role="client", now=LATER)
        db.commit()

    approve_tg()
    p.unlink()
    shutil.rmtree(p.parent / "channels")
    assert statuses(run_import(tmp_path)) == [("-", "refused", "file_removed_article_published", "kak-vybrat")]
    assert db.scalar(select(ArticleVariant.approved_sha256).execution_options(populate_existing=True)) is None
    assert statuses(run_import(tmp_path)) == []  # сказано один раз
    # пока файла нет, анонс снятой темы не согласовать (Issue #707)
    assert not c.approve_variant(db, cid, a.id, "tg", vsha, user_id=None, role="client", now=LATER)
    db.commit()
    # согласие, попавшее в базу другим путем, импорт снова снимает и снова зовет человека
    db.execute(update(ArticleVariant).values(approved_sha256=vsha))
    db.commit()
    assert statuses(run_import(tmp_path)) == [("-", "refused", "file_removed_article_published", "kak-vybrat")]
    assert db.scalar(select(ArticleVariant.approved_sha256).execution_options(populate_existing=True)) is None
    # файл вернули: анонс снова можно согласовать
    p = write(tmp_path, date="2026-12-01", channels="site, tg")
    write_variant(p)
    assert statuses(run_import(tmp_path)) == [("2026-12/01-kak-vybrat.md", "unchanged", "", "kak-vybrat")]
    approve_tg()


def test_renamed_published_file_same_bytes_is_not_a_new_article(db, cid, tmp_path):
    p = write(tmp_path, date="2026-12-01")
    run_import(tmp_path)
    approve(db, cid, art(db).id)
    assert publish(db).calls == 1
    p.rename(p.with_name("01-kak-vybrat-kuhnyu.md"))  # те же байты, slug из имени файла
    got = {r.slug: (r.status, r.reason) for r in run_import(tmp_path)}
    assert got == {"kak-vybrat-kuhnyu": ("refused", "same_text_started"),
                   "kak-vybrat": ("refused", "file_removed_article_published")}
    assert art(db, "kak-vybrat-kuhnyu") is None
    assert run_import(tmp_path)[0].reason == "same_text_started"  # пока файл не вернут, новая статья не появится


def test_renamed_published_by_slug_field_calls_human(db, cid, tmp_path):
    """Смена поля slug меняет байты: новая статья появится, но первый импорт дает код 3 по вышедшей."""
    write(tmp_path, date="2026-12-01")
    run_import(tmp_path)
    approve(db, cid, art(db).id)
    assert publish(db).calls == 1
    write(tmp_path, date="2026-12-01", slug="kak-vybrat-kuhnyu")
    got = {r.slug: (r.status, r.reason) for r in run_import(tmp_path)}
    assert got == {"kak-vybrat-kuhnyu": ("created", ""), "kak-vybrat": ("refused", "file_removed_article_published")}


def test_returned_file_makes_the_next_rename_call_human_again(db, cid, tmp_path):
    """Issue #707: удалили, вернули, потом переименовали сменой slug. Возврат молчит, переименование дает отказ."""
    p = write(tmp_path, date="2026-12-01")
    write(tmp_path, name="02-drugaya-tema.md", date="2026-12-01", title="Другая тема про кухни: расчет и таблица")
    run_import(tmp_path)
    approve(db, cid, art(db).id)
    assert publish(db).calls == 1
    said = ("-", "refused", "file_removed_article_published", "kak-vybrat")

    def events():
        return [a for a in db.scalars(select(AuditLog.action).where(AuditLog.object_id == str(art(db).id))
                                      .order_by(AuditLog.id)) if "_file_" in a]

    p.unlink()
    assert said in statuses(run_import(tmp_path))
    write(tmp_path, date="2026-12-01")
    run_import(tmp_path, dry_run=True)
    assert events() == ["article_file_removed_published"]  # проба журнал не меняет
    for _ in range(2):
        assert all(r.status == "unchanged" for r in run_import(tmp_path))
        assert events() == ["article_file_removed_published", "article_file_returned"]
    write(tmp_path, date="2026-12-01", slug="kak-vybrat-kuhnyu")
    assert said in statuses(run_import(tmp_path))
    assert said not in statuses(run_import(tmp_path))
    assert events() == ["article_file_removed_published", "article_file_returned", "article_file_removed_published"]


def test_file_is_gone_until_returned_whatever_else_happens(db, cid, tmp_path):
    """Возвратом считается только возврат файла, а не любое следующее событие статьи."""
    first, second = imp(db, cid).article_id, imp(db, cid, slug="drugaya").article_id
    c.audit(db, cid, c.PUBLISHED_FILE_REMOVED, role="system", object_id=first, now=NOW)
    c.audit(db, cid, "article_approved", role="client", object_id=first, now=NOW)
    db.commit()
    assert c.is_file_gone(db, cid, first) and not c.is_file_gone(db, cid, second)


def test_returned_file_is_noted_only_for_its_own_client(db, cid, tmp_path):
    other = make_client(db, slug="sosed", site="https://sosed.ru")
    for client_id in (cid, other):
        a = imp(db, client_id)
        c.audit(db, client_id, c.PUBLISHED_FILE_REMOVED, role="system", object_id=a.article_id, now=NOW)
    db.commit()
    c.files_returned(db, cid, {"kak-vybrat"}, NOW)
    db.commit()
    assert db.scalars(select(AuditLog.client_id).where(AuditLog.action == c.FILE_RETURNED)).all() == [cid]


def test_public_client_lists_match():
    """Три списка публичных клиентов: от brief.PUBLIC_REPO_CLIENTS зависит, какой источник снимает статьи (#619);
    разойдись они, импорт ech-content снимал бы публичного клиента, а импорт релиза возвращал."""
    import re
    import sys
    from pathlib import Path

    from echo_api.brief import PUBLIC_REPO_CLIENTS

    root = Path(__file__).resolve().parents[2]
    sys.path.insert(0, str(root / "scripts"))
    try:
        from check_public_content import PUBLIC_CLIENTS
    finally:
        sys.path.remove(str(root / "scripts"))
    m = re.search(r'^PUBLIC_CLIENTS="([^"]*)"$', (root / "ops" / "echo-ctl").read_text(encoding="utf-8"), re.M)
    assert m is not None
    assert set(PUBLIC_REPO_CLIENTS) == set(PUBLIC_CLIENTS) == set(m.group(1).split())


# ---------- клиент, у которого в снимке не осталось каталога (приемка PR 686, С1) ----------

def release(tmp_path, **kw):
    (tmp_path / "content").mkdir(exist_ok=True)
    kw.setdefault("source", "ext")
    return import_release(session_factory(), tmp_path / "content", merge_sha=MERGE, now=NOW, **kw)


def test_last_file_removed_whole_client_dir_gone_is_withdrawn(db, cid, tmp_path):
    """В снимке сервера нет пустых каталогов: удалили последний файл клиента, исчез и его каталог."""
    write(tmp_path, date="2026-12-01")
    write(tmp_path, name="02-drugaya-tema.md", date="2026-12-01", title="Другая тема про кухни: расчет и таблица")
    release(tmp_path)
    approve(db, cid, art(db).id)
    approve(db, cid, art(db, "drugaya-tema").id)
    shutil.rmtree(kuhni(tmp_path))
    got = release(tmp_path)
    assert statuses(got["kuhni"]) == [("-", "withdrawn", "file_removed", "drugaya-tema"),
                                      ("-", "withdrawn", "file_removed", "kak-vybrat")]
    assert publish(db).calls == 0
    assert statuses(release(tmp_path).get("kuhni", [])) == []  # повтор строки не повторяет


def test_empty_snapshot_of_source_withdraws_and_cli_reads_source_from_env(db, cid, tmp_path, capsys, monkeypatch):
    write(tmp_path, date="2026-12-01")
    release(tmp_path)
    approve(db, cid, art(db).id)
    shutil.rmtree(tmp_path / "content")
    (tmp_path / "content").mkdir()  # архив без статей: только пустой content/
    d = str(tmp_path / "content")
    # без источника (прежний вызов, прежний echo-ctl): клиент без каталога не сверяется
    assert cli.main(["import-release", d, "--merge-sha", MERGE, "--dry-run"]) == 0
    assert "итого: нет файлов" in capsys.readouterr().out
    monkeypatch.setenv("ECHO_IMPORT_SOURCE", "ext")
    assert cli.main(["import-release", d, "--merge-sha", MERGE]) == 0
    out = capsys.readouterr().out
    assert "withdrawn\tkuhni\t-\tkak-vybrat\tfile_removed" in out and "итого: withdrawn 1, file_removed 1" in out
    assert art(db).withdrawn_at is not None and publish(db).calls == 0
    monkeypatch.setenv("ECHO_IMPORT_SOURCE", "nonsense")
    assert cli.main(["import-release", d, "--merge-sha", MERGE]) == 1


def test_other_source_and_client_without_import_articles_are_not_checked(db, cid, tmp_path):
    from echo_api.brief import PUBLIC_REPO_CLIENTS

    pub_slug = sorted(PUBLIC_REPO_CLIENTS)[0]
    public = make_client(db, slug=pub_slug, site="https://p.example")
    db.add(Article(id=uuid.uuid4(), client_id=public, slug="publichnaya", title="t", html="<p>x</p>",
                   html_sha256="0" * 64, content_sha256="1" * 64, status="approved", approved_sha256="1" * 64,
                   source="import", merge_sha=MERGE, created_at=NOW, updated_at=NOW))
    make_client(db, slug="pustoy", site="https://pustoy.example")  # статей нет: сверять нечего
    db.commit()
    write(tmp_path, date="2026-12-01")
    release(tmp_path)
    shutil.rmtree(kuhni(tmp_path))
    got = release(tmp_path, source="ext")
    assert set(got) == {"kuhni"}  # публичный клиент не из ech-content
    assert db.scalar(select(Article.withdrawn_at).where(Article.slug == "publichnaya")) is None
    got = release(tmp_path, source="release")
    assert statuses(got[pub_slug]) == [("-", "withdrawn", "file_removed", "publichnaya")]
    assert "kuhni" not in got  # внешний клиент не из релиза


def test_held_client_without_dir_is_not_checked(db, cid, tmp_path, monkeypatch):
    from echo_api import service_hold

    write(tmp_path, date="2026-12-01")
    release(tmp_path)
    approve(db, cid, art(db).id)
    shutil.rmtree(kuhni(tmp_path))
    monkeypatch.setattr(service_hold, "service_hold", lambda _db, _cid: "closed")
    got = release(tmp_path)
    assert [(r.status, r.reason) for r in got["kuhni"]] == [("skipped", "service_hold")]
    assert art(db).withdrawn_at is None


def test_bad_source_is_refused(db, tmp_path):
    with pytest.raises(c.ContentError, match="источник"):
        release(tmp_path, source="ech")


def test_month_dir_or_single_file_does_not_withdraw(db, cid, tmp_path):
    old = write(tmp_path, month="2026-11", name="01-staraya.md", date="2026-11-20")
    p = write(tmp_path, date="2026-12-01")
    run_import(tmp_path)
    approve(db, cid, art(db, "staraya").id)
    old.unlink()
    sessions = session_factory()
    assert [r.status for r in import_tree(sessions, "kuhni", p.parent, merge_sha=MERGE, now=NOW)] == ["unchanged"]
    assert [r.status for r in import_tree(sessions, "kuhni", p, merge_sha=MERGE, now=NOW)] == ["unchanged"]
    assert art(db, "staraya").withdrawn_at is None and art(db, "staraya").approved_sha256
    # полный каталог клиента снимает
    assert ("-", "withdrawn", "file_removed", "staraya") in statuses(run_import(tmp_path))


def test_unreadable_file_stops_the_check_but_not_the_import(db, cid, tmp_path):
    p = write(tmp_path, date="2026-12-01")
    run_import(tmp_path)
    approve(db, cid, art(db).id)
    # файл статьи испорчен (не UTF-8): его slug неизвестен, снимать по нему ничего нельзя
    p.write_bytes(b"\xff\xfe" + p.read_bytes())
    write(tmp_path, name="02-drugaya-tema.md", title="Другая тема про кухни: расчет и таблица")
    got = statuses(run_import(tmp_path))
    assert got[0][1] == "error" and got[1][1] == "created"
    assert got[2] == ("-", "skipped", "file_removed_check", "")
    a = art(db)
    assert a.withdrawn_at is None and a.approved_sha256


def test_broken_but_readable_file_keeps_its_article(db, cid, tmp_path):
    """Файл с ошибкой разбора (title пуст) не импортируется, но его slug читается: статью не снимаем."""
    write(tmp_path, date="2026-12-01")
    run_import(tmp_path)
    approve(db, cid, art(db).id)
    write(tmp_path, date="2026-12-01", title="")
    got = statuses(run_import(tmp_path))
    assert [g[1] for g in got] == ["error"]
    assert art(db).withdrawn_at is None and art(db).approved_sha256


def test_draft_file_is_withdrawn_by_the_file_not_by_the_check(db, cid, tmp_path):
    write(tmp_path, date="2026-12-01")
    run_import(tmp_path)
    approve(db, cid, art(db).id)
    write(tmp_path, date="2026-12-01", status="draft")
    got = statuses(run_import(tmp_path))
    assert got == [("2026-12/01-kak-vybrat.md", "withdrawn", "draft", "kak-vybrat")]
    assert withdrawn_events(db, "draft_in_main") and not withdrawn_events(db)


def test_dry_run_reports_but_changes_nothing(db, cid, tmp_path):
    p = write(tmp_path, date="2026-12-01")
    run_import(tmp_path)
    approve(db, cid, art(db).id)
    p.unlink()
    assert statuses(run_import(tmp_path, dry_run=True)) == [("-", "withdrawn", "file_removed", "kak-vybrat")]
    a = art(db)
    assert a.withdrawn_at is None and a.status == "approved"
    assert db.scalar(select(func.count()).select_from(AuditLog).where(AuditLog.action == "article_withdrawn")) == 0


def test_other_clients_and_non_import_articles_are_not_touched(db, cid, tmp_path):
    other = make_client(db, slug="drugoy", site="https://drugoy.ru")
    export_brief(db, other, slug="drugoy")
    d = tmp_path / "content" / "drugoy" / "2026-12"
    d.mkdir(parents=True)
    (d / "01-kak-vybrat.md").write_text(card(date="2026-12-01") + "Текст.\n", encoding="utf-8")
    write(tmp_path, date="2026-12-01")
    import_release(session_factory(), tmp_path / "content", merge_sha=MERGE, now=NOW)
    for client in (cid, other):
        approve(db, client, db.scalar(select(Article.id).where(Article.client_id == client)))
    # статья не из импорта (source = api) у kuhni: сверка ее не трогает
    db.add(Article(id=uuid.uuid4(), client_id=cid, slug="iz-api", title="t", html="<p>x</p>", html_sha256="0" * 64,
                   content_sha256="1" * 64, status="in_review", source="api", merge_sha=MERGE, created_at=NOW,
                   updated_at=NOW))
    db.commit()
    # у kuhni файл удален; каталог drugoy исчез из снимка целиком: его статьи не сверяются
    (kuhni(tmp_path) / "2026-12" / "01-kak-vybrat.md").unlink()
    (d / "01-kak-vybrat.md").unlink()
    d.rmdir()
    d.parent.rmdir()
    got = import_release(session_factory(), tmp_path / "content", merge_sha=MERGE, now=NOW)
    assert set(got) == {"kuhni"}
    assert statuses(got["kuhni"]) == [("-", "withdrawn", "file_removed", "kak-vybrat")]
    rows = dict(db.execute(select(Article.client_id, Article.withdrawn_at).where(Article.slug == "kak-vybrat")).all())
    assert rows[cid] is not None and rows[other] is None
    assert db.scalar(select(Article.withdrawn_at).where(Article.slug == "iz-api")) is None


def test_held_client_is_not_checked(db, cid, tmp_path):
    from echo_api import service_hold

    p = write(tmp_path, date="2026-12-01")
    run_import(tmp_path)
    approve(db, cid, art(db).id)
    p.unlink()
    write(tmp_path, name="02-drugaya-tema.md", title="Другая тема про кухни: расчет и таблица")
    orig = service_hold.service_hold
    service_hold.service_hold = lambda _db, _cid: "closed"
    try:
        got = run_import(tmp_path)
    finally:
        service_hold.service_hold = orig
    assert [(r.status, r.reason) for r in got] == [("skipped", "service_hold")]
    assert art(db).withdrawn_at is None
