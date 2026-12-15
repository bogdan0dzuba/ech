"""Составные ключи статьи, варианта и публикации одного клиента (Issue #382, A-DB-02, решение 88, миграция 0035).

Сценарий отчета: запись, где клиент, статья, вариант или канал у публикации не совпадают, база должна отклонять
сама, а не полагаться на код импорта. Тесты вставляют противоречивые строки в обход кода приложения."""
import os
import subprocess
import sys
import uuid
from datetime import UTC, datetime

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import IntegrityError

from echo_api.models import Article, ArticleVariant, Client, Publication

NOW = datetime(2026, 12, 15, 9, 0, tzinfo=UTC)
APP_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _client(db, slug):
    cl = Client(id=uuid.uuid4(), name=slug, slug=slug)
    db.add(cl)
    db.flush()
    return cl.id


def _article(db, client_id, slug="a"):
    art = Article(id=uuid.uuid4(), client_id=client_id, slug=slug, title="t", html="<p>x</p>", html_sha256="h",
                  content_sha256="c", merge_sha="m" * 40, created_at=NOW, updated_at=NOW)
    db.add(art)
    db.flush()
    return art.id


def _variant(db, client_id, article_id, channel="tg"):
    v = ArticleVariant(id=uuid.uuid4(), client_id=client_id, article_id=article_id, channel=channel, body="b",
                       body_sha256="b", content_sha256="c", created_at=NOW, updated_at=NOW)
    db.add(v)
    db.flush()
    return v.id


def _pub(db, client_id, article_id, channel, variant_id=None):
    p = Publication(id=uuid.uuid4(), client_id=client_id, article_id=article_id, variant_id=variant_id,
                    channel=channel, idempotency_key="k-%s" % uuid.uuid4(), created_at=NOW, updated_at=NOW)
    db.add(p)
    db.flush()
    return p.id


def _rejected(db, fn, constraint):
    """Вставка отклонена именно названным ограничением, а не другой причиной; сессия остается рабочей."""
    with pytest.raises(IntegrityError) as e:
        fn()
    db.rollback()
    assert constraint in str(e.value.orig), str(e.value.orig)


def two_clients(db):
    a, b = _client(db, "alfa"), _client(db, "beta")
    return a, b, _article(db, a), _article(db, b)


def test_consistent_rows_are_accepted(db):
    a, _b, art_a, _art_b = two_clients(db)
    var = _variant(db, a, art_a, "tg")
    _pub(db, a, art_a, "site")  # у сайта variant_id пуст
    _pub(db, a, art_a, "tg", var)
    db.commit()


def test_variant_of_other_clients_article_is_rejected(db):
    a, b, art_a, art_b = two_clients(db)
    db.commit()
    _rejected(db, lambda: _variant(db, b, art_a), "fk_article_variant_article")  # клиент b, статья клиента a
    _rejected(db, lambda: _variant(db, a, art_b), "fk_article_variant_article")  # клиент a, статья клиента b


def test_publication_of_other_clients_article_is_rejected(db):
    a, b, art_a, art_b = two_clients(db)
    db.commit()
    _rejected(db, lambda: _pub(db, b, art_a, "site"), "fk_publication_article")
    _rejected(db, lambda: _pub(db, a, art_b, "site"), "fk_publication_article")


def test_publication_variant_must_match_client_article_and_channel(db):
    a, b, art_a, art_b = two_clients(db)
    art_a2 = _article(db, a, "a2")
    var = _variant(db, a, art_a, "tg")
    db.commit()
    # вариант другой статьи того же клиента
    _rejected(db, lambda: _pub(db, a, art_a2, "tg", var), "fk_publication_variant")
    # вариант под другой канал
    _rejected(db, lambda: _pub(db, a, art_a, "vk", var), "fk_publication_variant")
    # вариант чужого клиента: статья и клиент публикации согласованы между собой, вариант нет
    _rejected(db, lambda: _pub(db, b, art_b, "tg", var), "fk_publication_variant")


def test_site_row_does_not_escape_the_article_check(db):
    """У строки site variant_id пуст и ключ варианта не работает (MATCH SIMPLE): статью и клиента держит свой ключ."""
    a, b, art_a, _art_b = two_clients(db)
    db.commit()
    _rejected(db, lambda: _pub(db, b, art_a, "site", None), "fk_publication_article")


def test_non_site_row_without_variant_is_rejected(db):
    """Пустой variant_id обходил бы составной ключ: его у канала не site запрещает прежняя проверка."""
    a, _b, art_a, _art_b = two_clients(db)
    db.commit()
    _rejected(db, lambda: _pub(db, a, art_a, "tg", None), "ck_publication_variant")


def test_variant_cannot_move_to_other_client_by_update(db):
    a, b, art_a, _art_b = two_clients(db)
    var = _variant(db, a, art_a)
    db.commit()

    def move():
        db.execute(text("UPDATE article_variant SET client_id = :c WHERE id = :v"), {"c": b, "v": var})
        db.flush()

    _rejected(db, move, "fk_article_variant_article")


def test_deleting_client_and_article_still_cascades(db):
    """Прежнее поведение: удаление клиента убирает статьи, варианты и публикации (решение 79); вариант уходит с
    удалением статьи, у которой нет начатых публикаций."""
    a, _b, art_a, _art_b = two_clients(db)
    var = _variant(db, a, art_a)
    _pub(db, a, art_a, "site")
    _pub(db, a, art_a, "tg", var)
    db.commit()
    db.execute(text("DELETE FROM client WHERE id = :c"), {"c": a})
    db.commit()
    for t in ("article", "article_variant", "publication"):
        assert db.execute(text("SELECT count(*) FROM %s WHERE client_id = :c" % t), {"c": a}).scalar() == 0


def test_article_with_publication_still_cannot_be_deleted(db):
    """Без каскада: статью с публикацией удалить нельзя (иначе повторный импорт дал бы дубль), как до миграции."""
    a, _b, art_a, _art_b = two_clients(db)
    _pub(db, a, art_a, "site")
    db.commit()

    def drop():
        db.execute(text("DELETE FROM article WHERE id = :a"), {"a": art_a})
        db.flush()

    with pytest.raises(IntegrityError):
        drop()
    db.rollback()


# ---------- миграция на отдельной базе: проверка целостности и откат ----------

def _tmp_db_url():
    url = make_url(os.environ["DATABASE_URL"])
    name = "echo_scope_%s" % uuid.uuid4().hex[:10]
    admin = create_engine(url, isolation_level="AUTOCOMMIT")
    try:
        with admin.connect() as c:
            c.execute(text('CREATE DATABASE "%s"' % name))
    except Exception:  # noqa: BLE001  нет права создавать базу: тест пропускается
        admin.dispose()
        pytest.skip("нет права CREATE DATABASE")
    return admin, name, url.set(database=name)


def _alembic(url, *args):
    exe = os.path.join(os.path.dirname(sys.executable), "alembic")
    cmd = [exe] if os.path.exists(exe) else [sys.executable, "-m", "alembic"]
    env = dict(os.environ, DATABASE_URL=url.render_as_string(hide_password=False))
    return subprocess.run([*cmd, *args], cwd=APP_DIR, env=env, capture_output=True, text=True)




@pytest.fixture
def old_schema(env):
    """Отдельная база на схеме 0034 (без ключей этой миграции)."""
    if not os.getenv("DATABASE_URL") or os.getenv("ECHO_TESTS_ALLOW_TRUNCATE") != "1":
        pytest.skip("нужны DATABASE_URL тестовой базы и ECHO_TESTS_ALLOW_TRUNCATE=1")
    admin, name, url = _tmp_db_url()
    try:
        r = _alembic(url, "upgrade", "0034")
        assert r.returncode == 0, r.stderr[-800:]
        eng = create_engine(url)
        yield url, eng
        eng.dispose()
    finally:
        with admin.connect() as c:
            c.execute(text('DROP DATABASE IF EXISTS "%s" WITH (FORCE)' % name))
        admin.dispose()


def _seed(eng, article_client, variant_client, pub_client, pub_variant_article=None, pub_channel="tg"):
    """Строки в обход ключей миграции: клиенты alfa и beta, статья, вариант tg и публикация на него."""
    ids = {k: str(uuid.uuid4()) for k in ("alfa", "beta", "art", "art2", "var", "pub")}
    with eng.begin() as c:
        for k in ("alfa", "beta"):
            c.execute(text("INSERT INTO client (id, name, slug, status, created_at) VALUES (:i, :k, :k, 'active', now())"),
                      {"i": ids[k], "k": k})
        for art, owner in (("art", article_client), ("art2", article_client)):
            c.execute(text("INSERT INTO article (id, client_id, slug, title, html, html_sha256, content_sha256, "
                           "merge_sha, status, brief_sha, source, created_at, updated_at) VALUES (:i, :c, :s, 't', 'h', "
                           "'h', 'c', 'm', 'in_review', '', 'import', now(), now())"),
                      {"i": ids[art], "c": ids[owner], "s": art})
        c.execute(text("INSERT INTO article_variant (id, client_id, article_id, channel, body, body_sha256, "
                       "content_sha256, created_at, updated_at) VALUES (:i, :c, :a, 'tg', 'b', 'b', 'c', now(), now())"),
                  {"i": ids["var"], "c": ids[variant_client], "a": ids["art"]})
        c.execute(text("INSERT INTO publication (id, client_id, article_id, variant_id, channel, mode, "
                       "idempotency_key, status, attempts, auto_retries_from_unknown, page_checks, reconcile_first, "
                       "maybe_posted, reconcile_errors, needs_human, alert_pending, last_reason, created_at, updated_at) "
                       "VALUES (:i, :c, :a, :v, :ch, 'auto', :k, 'pending', 0, 0, 0, false, false, 0, false, false, '', "
                       "now(), now())"),
                  {"i": ids["pub"], "c": ids[pub_client], "a": ids[pub_variant_article or "art"], "v": ids["var"],
                   "ch": pub_channel, "k": "k-" + ids["pub"]})
    return ids


def test_migration_applies_to_consistent_data(old_schema):
    url, eng = old_schema
    _seed(eng, "alfa", "alfa", "alfa")
    r = _alembic(url, "upgrade", "head")
    assert r.returncode == 0, r.stderr[-800:]
    with eng.connect() as c:
        convalidated = dict(c.execute(text("SELECT conname, convalidated FROM pg_constraint WHERE conname IN "
                                           "('fk_article_variant_article', 'fk_publication_article', "
                                           "'fk_publication_variant')")).all())
    assert convalidated == {"fk_article_variant_article": True, "fk_publication_article": True,
                            "fk_publication_variant": True}


@pytest.mark.parametrize("args,expect", [
    (("alfa", "beta", "alfa"), "вариант и статья у разных клиентов"),
    (("alfa", "alfa", "beta"), "публикация и статья у разных клиентов"),
    (("alfa", "alfa", "alfa", "art2"), "публикация и вариант расходятся"),
    (("alfa", "alfa", "alfa", None, "vk"), "публикация и вариант расходятся"),
])
def test_migration_refuses_inconsistent_rows_and_keeps_data(old_schema, args, expect):
    url, eng = old_schema
    ids = _seed(eng, *args)
    r = _alembic(url, "upgrade", "head")
    assert r.returncode != 0
    assert expect in r.stderr and "docs/DATA-INTEGRITY.md" in r.stderr
    with eng.connect() as c:
        assert c.execute(text("SELECT version_num FROM alembic_version")).scalar() == "0034"
        assert c.execute(text("SELECT count(*) FROM publication")).scalar() == 1  # данные не тронуты
        assert c.execute(text("SELECT count(*) FROM pg_constraint WHERE conname LIKE 'fk_publication_%' "
                              "OR conname = 'uq_article_id_client'")).scalar() == 0  # ничего не добавлено
    assert not [v for v in ids.values() if v in r.stderr]  # значений в сообщении нет, только числа


def test_downgrade_only_drops_added_constraints(old_schema):
    url, eng = old_schema
    assert _alembic(url, "upgrade", "head").returncode == 0
    r = _alembic(url, "downgrade", "0034")
    assert r.returncode == 0, r.stderr[-800:]
    with eng.connect() as c:
        left = c.execute(text("SELECT conname FROM pg_constraint WHERE conname IN ('uq_article_id_client', "
                              "'uq_article_variant_scope', 'fk_article_variant_article', 'fk_publication_article', "
                              "'fk_publication_variant')")).all()
        assert left == []
        assert c.execute(text("SELECT count(*) FROM pg_constraint WHERE conname = 'uq_article_client_slug'")).scalar() == 1
