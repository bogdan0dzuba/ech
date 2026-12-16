"""Переименование slug клиента суперадмином (Issue #457): права, формат, уникальность, запрет при привязках, журнал."""
import uuid

import pytest
from fastapi.testclient import TestClient
from helpers import ORIGIN, sign_in
from notify_support import make_article
from sqlalchemy import select, text

from echo_api import client_slug
from echo_api import yandex_oauth as y
from echo_api.main import app
from echo_api.models import AuditLog, BriefExport, Client, ClientBlog, PlatformAuditLog, now

H = {"Origin": ORIGIN}


def two(web, gw, monkeypatch):
    """admin (владелец платформы) и клиент Петр; возвращает (admin, petr, id клиента Петра)."""
    monkeypatch.setenv("ECHO_SUPERADMIN_YANDEX_LOGIN", "ivan")
    sign_in(web)
    gw.info = y.YandexUser("4004", "petr", "Петр")
    petr = TestClient(app, follow_redirects=False)
    sign_in(petr, "code-3")
    return web, petr, petr.get("/api/me").json()["client"]["id"]


def url(cid):
    return f"/api/admin/clients/{cid}/slug"


def rename(admin, cid, slug):
    return admin.post(url(cid), json={"slug": slug}, headers=H)


def extra_client(db, slug="c-12345678"):
    client = Client(name="Третий", slug=slug)
    db.add(client)
    db.commit()
    return client


def slug_of(db, cid):
    db.expire_all()
    return db.scalar(select(Client.slug).where(Client.id == cid))


def test_rename_ok_and_visible_in_me_and_list(web, db, gw, monkeypatch):
    admin, petr, cid = two(web, gw, monkeypatch)
    old = petr.get("/api/me").json()["client"]["slug"]
    assert old.startswith("c-")
    r = rename(admin, cid, "lida")
    assert (r.status_code, r.json()) == (200, {"slug": "lida", "previous": old})
    assert slug_of(db, cid) == "lida"
    assert petr.get("/api/me").json()["client"]["slug"] == "lida"
    listed = {i["id"]: i for i in admin.get("/api/admin/clients").json()["items"]}
    assert listed[cid]["slug"] == "lida" and listed[cid]["slug_locked"] is None
    assert admin.get("/api/admin/clients").json()["can_rename_slug"] is True
    # повторно, пока пусто, можно: slug меняется в пределах правил, а не «один раз»
    assert rename(admin, cid, "lida-ai").json() == {"slug": "lida-ai", "previous": "lida"}


@pytest.mark.parametrize("slug", [
    "ab", "a" * 33, "-lida", "lida-", "Lida", "li da", "lida_ai", "лида", "lida.ru", "lida/x", "../x", "liаda",
    "lida\n", "\nlida", "lida ", "", "0" * 2, "٣٤٥",
])
def test_bad_format_is_rejected_and_nothing_changes(web, db, gw, monkeypatch, slug):
    admin, petr, cid = two(web, gw, monkeypatch)
    before = slug_of(db, cid)
    r = rename(admin, cid, slug)
    assert (r.status_code, r.json()) == (400, {"error": "invalid_slug"})
    assert slug_of(db, cid) == before


@pytest.mark.parametrize("slug", ["abc", "a" * 32, "0-9", "a1b", "lida-ai-2026"])
def test_boundary_lengths_and_characters_are_accepted(web, db, gw, monkeypatch, slug):
    admin, petr, cid = two(web, gw, monkeypatch)
    assert rename(admin, cid, slug).status_code == 200
    assert slug_of(db, cid) == slug


@pytest.mark.parametrize("slug", ["admin", "api", "app", "www", "echo", "content", "clients", "echo-ai",
                                  "c-0123abcd", "c-ffffffff"])
def test_reserved_and_random_shaped_names_are_refused(web, db, gw, monkeypatch, slug):
    admin, petr, cid = two(web, gw, monkeypatch)
    r = rename(admin, cid, slug)
    assert (r.status_code, r.json()) == (409, {"error": "slug_reserved"})


def test_close_to_reserved_names_are_allowed(web, db, gw, monkeypatch):
    admin, petr, cid = two(web, gw, monkeypatch)
    for slug in ("c-0123abc", "c-0123abcde", "c-0123abcg", "apps", "echo-2", "c-lida"):
        assert rename(admin, cid, slug).status_code == 200, slug


def test_taken_slug_and_same_slug(web, db, gw, monkeypatch):
    admin, petr, cid = two(web, gw, monkeypatch)
    third = extra_client(db)
    assert rename(admin, cid, "lida").status_code == 200
    r = rename(admin, str(third.id), "lida")
    assert (r.status_code, r.json()) == (409, {"error": "slug_taken"})
    assert slug_of(db, third.id) == "c-12345678"
    assert rename(admin, cid, "lida").json() == {"error": "slug_unchanged"}


def test_race_on_unique_index_gives_slug_taken(web, db, gw, monkeypatch):
    """Имя заняли между проверкой и записью: уникальный индекс не даст дубль, ответ тот же, что и при проверке."""
    admin, petr, cid = two(web, gw, monkeypatch)
    before = slug_of(db, cid)

    def racing(session, client_id, new_slug):
        session.execute(text("UPDATE client SET slug = :s WHERE id = :i"), {"s": new_slug, "i": client_id})
        session.execute(text("INSERT INTO client (id, name, slug, created_at, site_daily_limit, channel_daily_limit) "
                             "VALUES (:i, 'Гонка', :s, now(), 2, 1)"), {"i": uuid.uuid4(), "s": new_slug})
        session.flush()  # второй клиент с тем же slug: уникальный индекс

    monkeypatch.setattr(client_slug, "rename", racing)
    r = rename(admin, cid, "lida")
    assert (r.status_code, r.json()) == (409, {"error": "slug_taken"})
    assert slug_of(db, cid) == before  # откат целиком


@pytest.mark.parametrize("what,code", [("articles", "slug_has_articles"), ("blog", "slug_has_blog"),
                                      ("export", "slug_has_brief_export")])
def test_bound_client_is_not_renamed(web, db, gw, monkeypatch, what, code):
    admin, petr, cid = two(web, gw, monkeypatch)
    client = db.get(Client, uuid.UUID(cid))
    before = client.slug
    if what == "articles":
        make_article(db, client, status="rejected")  # любой статус: файл в content/<slug>/ уже есть
    elif what == "blog":
        db.add(ClientBlog(client_id=client.id, host="blog.example.ru", verify_token="a" * 32))
        db.commit()
    else:
        db.add(BriefExport(client_id=client.id, client_ref=str(client.id), sha="0" * 64, schema_version=1, fields=[],
                           recipient="ech-content", path=f"content/{before}/brief-public.md"))
        db.commit()
    r = rename(admin, cid, "lida")
    assert (r.status_code, r.json()) == (409, {"error": code})
    assert slug_of(db, cid) == before
    listed = {i["id"]: i for i in admin.get("/api/admin/clients").json()["items"]}
    assert listed[cid]["slug_locked"] == code
    # журнал не пишется при отказе
    assert db.scalar(select(PlatformAuditLog.id).where(PlatformAuditLog.action == "client.slug")) is None
    assert db.scalar(select(AuditLog.id).where(AuditLog.action == "slug_renamed")) is None


def test_other_clients_content_does_not_block(web, db, gw, monkeypatch):
    """Статьи и блог другого клиента этого не касаются (изоляция по client_id, а не по общей таблице)."""
    admin, petr, cid = two(web, gw, monkeypatch)
    other = db.get(Client, uuid.UUID(admin.get("/api/me").json()["client"]["id"]))  # клиент владельца платформы
    make_article(db, other)
    db.add(ClientBlog(client_id=other.id, host="blog.example.ru", verify_token="a" * 32))
    db.add(BriefExport(client_id=other.id, client_ref=str(other.id), sha="0" * 64, schema_version=1, fields=[],
                       recipient="ech-content", path="content/x/brief-public.md", exported_at=now()))
    db.commit()
    assert rename(admin, cid, "lida").status_code == 200


@pytest.mark.parametrize("public", ["echo-ai", "pub-x"])
def test_public_repo_client_is_locked(web, db, gw, monkeypatch, public):
    """Запрет по правилу публичного репозитория, а не по «нашему» клиенту: любой slug из PUBLIC_REPO_CLIENTS
    (решения 83 и 99, Issue #440). Вход владельца клиента echo-ai сам не создает."""
    monkeypatch.setattr(client_slug, "PUBLIC_REPO_CLIENTS", frozenset({"echo-ai", "pub-x"}))
    monkeypatch.setenv("ECHO_SUPERADMIN_YANDEX_LOGIN", "ivan")
    monkeypatch.setenv("ECHO_OWNER_YANDEX_LOGIN", "ivan")
    sign_in(web)
    assert db.scalar(select(Client).where(Client.slug == "echo-ai")) is None
    own = db.scalar(select(Client))
    own.slug = public
    db.commit()
    r = rename(web, str(own.id), "echo-site")
    assert (r.status_code, r.json()) == (409, {"error": "slug_public_repo"})
    listed = {i["id"]: i for i in web.get("/api/admin/clients").json()["items"]}
    assert listed[str(own.id)]["slug_locked"] == "slug_public_repo"
    assert slug_of(db, own.id) == public


def test_roles_fresh_login_and_unknown_client(web, db, gw, monkeypatch):
    admin, petr, cid = two(web, gw, monkeypatch)
    # клиент и аноним
    assert petr.post(url(cid), json={"slug": "lida"}, headers=H).json() == {"error": "admin_only"}
    assert TestClient(app).post(url(cid), json={"slug": "lida"}, headers=H).status_code == 401
    # обычный admin (даже с разделом «Клиенты») не переименовывает: только super_admin
    gw.info = y.YandexUser("3003", "olga", "Ольга")
    olga = TestClient(app, follow_redirects=False)
    sign_in(olga, "code-2")
    admin.post("/api/admin/admins", json={"login": "olga"}, headers=H)
    r = olga.post(url(cid), json={"slug": "lida"}, headers=H)
    assert (r.status_code, r.json()) == (403, {"error": "super_admin_only"})
    assert olga.get("/api/admin/clients").json()["can_rename_slug"] is False
    # окно свежего входа
    db.execute(text("UPDATE user_session SET created_at = now() - make_interval(mins => 11) "
                    "WHERE user_id = (SELECT id FROM app_user WHERE yandex_login = 'ivan')"))
    db.commit()
    r = rename(admin, cid, "lida")
    assert (r.status_code, r.json()) == (403, {"error": "reauth_required"})
    assert slug_of(db, cid) != "lida"
    # неизвестный и неверный id
    fresh = TestClient(app, follow_redirects=False)
    gw.info = y.YandexUser("1001", "ivan", "Иван")
    sign_in(fresh, "code-9")
    assert rename(fresh, "00000000-0000-0000-0000-000000000000", "lida").status_code == 404
    assert rename(fresh, "not-a-uuid", "lida").status_code == 404


def test_requires_origin_and_string_body(web, db, gw, monkeypatch):
    admin, petr, cid = two(web, gw, monkeypatch)
    assert admin.post(url(cid), json={"slug": "lida"}).json() == {"error": "forbidden_origin"}
    for body in ({}, {"slug": 5}, {"slug": None}, {"slug": ["lida"]}):
        r = admin.post(url(cid), json=body, headers=H)
        assert (r.status_code, r.json()) == (422, {"error": "invalid_request"}), body


def test_journals_platform_and_client_without_personal_data(web, db, gw, monkeypatch):
    admin, petr, cid = two(web, gw, monkeypatch)
    old = slug_of(db, cid)
    assert rename(admin, cid, "lida").status_code == 200
    plat = db.execute(select(PlatformAuditLog).where(PlatformAuditLog.action == "client.slug")).scalar_one()
    assert plat.actor_role == "super_admin" and plat.object_id == cid and plat.detail == {"old": old, "new": "lida"}
    row = db.execute(select(AuditLog).where(AuditLog.client_id == cid, AuditLog.action == "slug_renamed")).scalar_one()
    assert row.actor_role == "admin" and row.detail == {"old": old, "new": "lida"}
    assert "Петр" not in str(plat.detail) and "petr" not in str(row.detail)


def test_old_slug_of_another_client_is_not_reused_but_own_can_return(web, db, gw, monkeypatch):
    """Освобожденное имя другому клиенту не отдается: в content/<имя>/ могли остаться файлы прежнего владельца (B2
    приемки). Свое прежнее имя вернуть можно."""
    admin, petr, cid = two(web, gw, monkeypatch)
    assert rename(admin, cid, "lida").status_code == 200
    assert rename(admin, cid, "lida-2").status_code == 200
    third = extra_client(db)
    r = rename(admin, str(third.id), "lida")
    assert (r.status_code, r.json()) == (409, {"error": "slug_was_used"})
    assert slug_of(db, third.id) == "c-12345678"
    assert rename(admin, cid, "lida").json() == {"slug": "lida", "previous": "lida-2"}  # вернуть свое имя


def test_rename_does_not_touch_other_clients(web, db, gw, monkeypatch):
    admin, petr, cid = two(web, gw, monkeypatch)
    before = {str(c.id): c.slug for c in db.scalars(select(Client)).all()}
    assert rename(admin, cid, "lida").status_code == 200
    after = {str(c.id): c.slug for c in db.scalars(select(Client)).all()}
    assert {k: v for k, v in after.items() if k != cid} == {k: v for k, v in before.items() if k != cid}
    assert after[cid] == "lida"


def test_format_check_unit_covers_boundaries():
    for ok in ("abc", "a" * 32, "a-b", "a--b", "0a0"):
        client_slug.check_format(ok)
    for bad in ("", "ab", "a" * 33, "a b", "Abc", "abc\n", "-ab", "ab-"):
        with pytest.raises(client_slug.SlugError) as e:
            client_slug.check_format(bad)
        assert e.value.code == "invalid_slug"


def test_article_inserted_in_parallel_wins_over_rename(web, db, gw, monkeypatch):
    """Статью вставляют в другой транзакции, пока идет переименование: переименование ждет блокировку строки клиента
    (внешний ключ статьи) и после ее коммита видит статью, а не меняет slug под ней."""
    import threading
    import time

    from echo_api.database import session_factory
    from echo_api.models import Article

    admin, petr, cid = two(web, gw, monkeypatch)
    before = slug_of(db, cid)
    result = {}
    with session_factory()() as other:
        other.add(Article(client_id=uuid.UUID(cid), slug="first", title="t", html="<p>x</p>", html_sha256="h",
                          content_sha256="h", merge_sha="a" * 40))
        other.flush()  # статья вставлена, транзакция открыта: на строке клиента блокировка внешнего ключа

        def run():
            c = TestClient(app, follow_redirects=False)
            c.cookies.update(admin.cookies)
            result["r"] = rename(c, cid, "lida")

        t = threading.Thread(target=run)
        t.start()
        time.sleep(1.0)
        assert t.is_alive()  # переименование ждет, а не проскочило мимо незавершенной вставки
        other.commit()
        t.join(10)
    assert (result["r"].status_code, result["r"].json()) == (409, {"error": "slug_has_articles"})
    assert slug_of(db, cid) == before
    db.execute(text("DELETE FROM article"))
    db.commit()


def test_public_repo_clients_are_reserved(web, db, gw, monkeypatch):
    """Имя клиента из публичного репозитория (PUBLIC_REPO_CLIENTS) не берется: бриф и статьи ушли бы в открытый ech."""
    from echo_api import brief

    admin, petr, cid = two(web, gw, monkeypatch)
    monkeypatch.setattr(client_slug, "PUBLIC_REPO_CLIENTS", brief.PUBLIC_REPO_CLIENTS | {"publichnyj"})
    r = rename(admin, cid, "publichnyj")
    assert (r.status_code, r.json()) == (409, {"error": "slug_reserved"})
    assert client_slug.PUBLIC_REPO_CLIENTS >= brief.PUBLIC_REPO_CLIENTS


# ---- импорт статей и переименование: оба порядка (B1 приемки «сломай») -------------------------------

def _rename_in_other_tx(cid, new):
    from echo_api.database import session_factory

    with session_factory()() as s:
        client_slug.rename(s, cid, new)
        s.commit()


def test_rename_after_import_lookup_before_insert_gives_import_error_not_misplaced_article(db, tmp_path, monkeypatch):
    """Импорт нашел клиента по slug, суперадмин переименовал до вставки статьи: статья не ложится клиенту с другим
    именем папки (раньше ложилась, следующий импорт каталога отвечал «клиента нет в базе»)."""
    from test_publisher import make_client
    from test_publishing_import import MERGE, NOW, write

    from echo_api.database import session_factory
    from echo_api.models import Article
    from echo_api.publishing import importer
    from echo_api.publishing.importer import import_tree

    # выгрузка брифа блокирует переименование (slug_has_brief_export), а тест про гонку: сверку brief_sha обходим
    monkeypatch.setattr(importer, "brief_sha_reason", lambda *a: "")
    cid = make_client(db, slug="kuhni")
    write(tmp_path)  # content/kuhni/2026-12/01-kak-vybrat.md
    real = session_factory()
    calls = {"n": 0}

    def sessions():
        calls["n"] += 1
        if calls["n"] == 2:  # клиент найден по старому slug, статьи еще нет: переименование между ними
            _rename_in_other_tx(cid, "lida")
        return real()

    reports = import_tree(sessions, "kuhni", tmp_path / "content" / "kuhni", merge_sha=MERGE, now=NOW)
    db.expire_all()
    assert slug_of(db, cid) == "lida"
    assert db.scalar(select(Article.id).where(Article.client_id == cid)) is None
    assert [r.status for r in reports] == ["error"] and reports[0].reason == "ContentError"


def test_rename_started_between_client_lock_and_insert_waits_and_refuses(db, tmp_path, monkeypatch):
    """Обратный порядок: импорт уже взял строку клиента (до вставки статьи), переименование приходит в этот момент.
    Оно ждет коммита импорта и после него видит статью. Без блокировки в начале транзакции файла переименование
    прошло бы сразу, и статья легла бы клиенту с другим именем папки."""
    import threading
    import time

    from test_publisher import make_client
    from test_publishing_import import MERGE, NOW, write

    from echo_api.database import session_factory
    from echo_api.models import Article
    from echo_api.publishing import importer
    from echo_api.publishing.importer import import_tree

    monkeypatch.setattr(importer, "brief_sha_reason", lambda *a: "")  # см. выше: выгрузка блокирует переименование
    cid = make_client(db, slug="kuhni")
    write(tmp_path)
    out = {}

    def try_rename():
        try:
            _rename_in_other_tx(cid, "lida")
        except client_slug.SlugError as e:
            out["error"] = e.code

    real_import = importer.import_article

    def import_with_rename(session, client_id, item, **kw):
        t = threading.Thread(target=try_rename)
        t.start()
        time.sleep(1.0)
        out["waited"] = t.is_alive()  # переименование ждет, а не проскочило до вставки
        out["thread"] = t
        return real_import(session, client_id, item, **kw)

    monkeypatch.setattr(importer, "import_article", import_with_rename)
    reports = import_tree(session_factory(), "kuhni", tmp_path / "content" / "kuhni", merge_sha=MERGE, now=NOW)
    out["thread"].join(10)
    db.expire_all()
    assert [r.status for r in reports] == ["created"]
    assert out["waited"] is True and out["error"] == "slug_has_articles"
    assert slug_of(db, cid) == "kuhni"
    assert db.scalar(select(Article.id).where(Article.client_id == cid)) is not None


def test_second_rename_sees_fresh_slug_not_stale_object(web, db, gw, monkeypatch):
    """Клиент уже загружен в сессию (маршрут грузит его до блокировки), другая транзакция его переименовала: журнал
    и ответ берут актуальное прежнее имя, иначе оно нигде не записано и защита slug_was_used обходится (R1 приемки)."""
    admin, petr, cid = two(web, gw, monkeypatch)
    loaded = db.get(Client, uuid.UUID(cid))
    first = loaded.slug  # объект в сессии устареет после чужого переименования
    _rename_in_other_tx(uuid.UUID(cid), "lida-x")
    assert db.get(Client, uuid.UUID(cid)).slug == first
    old, new = client_slug.rename(db, uuid.UUID(cid), "lida-y")
    assert (old, new) == ("lida-x", "lida-y")
    db.rollback()
