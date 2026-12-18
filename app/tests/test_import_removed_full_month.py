"""Замена и переименование темы в полном месяце: снятие без файла (#619) и потолок месяца (решение 826), PR 951."""
import pytest
from sqlalchemy import select
from test_publisher import approve, make_client
from test_publishing_import import MERGE, NOW, art, export_brief, run_import, set_cap, write, write_n

from echo_api.database import session_factory
from echo_api.models import Article
from echo_api.publishing.importer import import_release


@pytest.fixture
def cid(db):
    client_id = make_client(db, slug="kuhni")
    export_brief(db, client_id)
    return client_id


def st(reports):
    return sorted((r.slug, r.status, r.reason) for r in reports)


def test_replace_topic_in_full_month(db, cid, tmp_path):
    """Пересборка плана: в полном месяце тема A заменена темой C одним коммитом."""
    set_cap(db, cid, override=1)
    (a,) = write_n(tmp_path, 1)
    run_import(tmp_path)
    approve(db, cid, art(db, "art-2026-12-1").id)
    a.unlink()
    write(tmp_path, name="05-new.md", slug="new-topic", date="2026-12-15",
          title="Новая тема статьи про кухни и расчет цены")
    got = st(run_import(tmp_path))
    print("replace:", got)
    # желаемое: A снята, C принята (место освободилось в том же импорте)
    assert ("new-topic", "created", "") in got, got


def test_rename_in_full_month(db, cid, tmp_path):
    set_cap(db, cid, override=1)
    (a,) = write_n(tmp_path, 1)
    run_import(tmp_path)
    approve(db, cid, art(db, "art-2026-12-1").id)
    a.rename(a.with_name("01-renamed.md"))
    txt = a.with_name("01-renamed.md").read_text(encoding="utf-8").replace("slug: art-2026-12-1", "slug: art-renamed")
    a.with_name("01-renamed.md").write_text(txt, encoding="utf-8")
    got = st(run_import(tmp_path))
    print("rename:", got)
    assert ("art-renamed", "created", "") in got, got


def test_replace_topic_in_full_month_dry_run_matches(db, cid, tmp_path):
    set_cap(db, cid, override=1)
    (a,) = write_n(tmp_path, 1)
    run_import(tmp_path)
    a.unlink()
    write(tmp_path, name="05-new.md", slug="new-topic", date="2026-12-15",
          title="Новая тема статьи про кухни и расчет цены")
    dry = st(run_import(tmp_path, dry_run=True))
    real = st(run_import(tmp_path))
    print("dry:", dry, "real:", real)
    assert dry == real


def test_without_dir_does_not_touch_other_source_or_foreign(db, cid, tmp_path):
    """Публичный клиент echo-ai не трогается импортом ext; клиент ext без каталога снимается только своим источником."""
    pub = make_client(db, slug="echo-ai")
    export_brief(db, pub)
    # статья публичного клиента
    d = tmp_path / "rel" / "content" / "echo-ai" / "2026-12"
    d.mkdir(parents=True)
    src = write(tmp_path, date="2026-12-15")
    (d / src.name).write_text(src.read_text(encoding="utf-8"), encoding="utf-8")
    import_release(session_factory(), tmp_path / "rel" / "content", merge_sha=MERGE, now=NOW, source="release")
    run_import(tmp_path)
    assert db.query(Article).count() == 2
    empty = tmp_path / "ext" / "content"
    empty.mkdir(parents=True)
    got = import_release(session_factory(), empty, merge_sha=MERGE, now=NOW, source="ext", topic_sets=True)
    print("ext empty:", {k: st(v) for k, v in got.items()})
    assert set(got) == {"kuhni"}
    pubart = db.scalar(select(Article).where(Article.client_id == pub).execution_options(populate_existing=True))
    assert pubart.withdrawn_at is None
