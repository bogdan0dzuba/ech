"""Где выходят статьи по ответу клиента (решение 768): PUT /api/site/blog-place, поля site.blog_place и site.blog_url."""
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient
from helpers import ORIGIN, sign_in
from sqlalchemy import select, text, update
from sqlalchemy.exc import OperationalError

from echo_api import api_routes
from echo_api import blog as client_blog
from echo_api import yandex_oauth as y
from echo_api.api_routes import blog_path_url
from echo_api.database import session_factory
from echo_api.main import app
from echo_api.models import AppUser, Client, ClientBlog, Connection, Membership, Site, now

H = {"Origin": ORIGIN}
URL = "/api/site/blog-place"


def owner_with_site(web, db, url="https://lida-ai.ru", engine="unknown"):
    sign_in(web)
    cid = db.scalar(select(Connection.client_id))
    db.add(Site(client_id=cid, url=url, engine=engine))
    db.commit()
    return cid


def site_of(db, cid):
    db.expire_all()
    return db.scalar(select(Site).where(Site.client_id == cid))


def test_not_answered_is_null_in_me(web, db):
    owner_with_site(web, db)
    s = web.get("/api/me").json()["site"]
    assert s["blog_place"] is None and s["blog_url"] is None  # не ответил: поддомен по умолчанию не выбран


def test_path_stores_canonical_section_address(web, db):
    cid = owner_with_site(web, db)
    r = web.put(URL, json={"place": "path", "url": "www.lida-ai.ru/blog"}, headers=H)
    assert r.status_code == 200, r.text
    assert r.json()["blog_place"] == "path" and r.json()["blog_url"] == "https://lida-ai.ru/blog/"
    s = site_of(db, cid)
    assert (s.blog_place, s.blog_url) == ("path", "https://lida-ai.ru/blog/")
    assert web.get("/api/me").json()["site"]["blog_url"] == "https://lida-ai.ru/blog/"


@pytest.mark.parametrize("raw, want", [
    ("https://lida-ai.ru/blog/", "https://lida-ai.ru/blog/"),
    ("/blog", "https://lida-ai.ru/blog/"),
    ("lida-ai.ru/ru/articles/", "https://lida-ai.ru/ru/articles/"),
    ("HTTP://Lida-AI.ru/blog", "https://lida-ai.ru/blog/"),
    ("https://lida-ai.ru/%D0%B1%D0%BB%D0%BE%D0%B3/", "https://lida-ai.ru/%D0%B1%D0%BB%D0%BE%D0%B3/"),
    ("/блог/", "https://lida-ai.ru/%D0%B1%D0%BB%D0%BE%D0%B3/"),  # кириллицу, набранную руками, кодируем сами
    ("lida-ai.ru/блог", "https://lida-ai.ru/%D0%B1%D0%BB%D0%BE%D0%B3/"),
])
def test_blog_path_url_accepts(raw, want):
    assert blog_path_url("https://lida-ai.ru", raw) == want


@pytest.mark.parametrize("raw, code", [
    ("/blog/%2e%2e/admin", "bad_blog_url"),  # «..» в кодированном виде
    ("/blog%2f..%2fadmin", "bad_blog_url"),
    ("/blog/%00", "bad_blog_url"),
    ("/blog/%5c", "bad_blog_url"),
    ("/blog/%252e%252e/admin", "bad_blog_url"),  # двойное кодирование
    ("", "bad_blog_url"),
    ("https://lida-ai.ru", "bad_blog_url"),  # корень сайта это не раздел
    ("https://lida-ai.ru/", "bad_blog_url"),
    ("/", "bad_blog_url"),
    ("https://lida-ai.ru/blog?x=1", "bad_blog_url"),
    ("https://lida-ai.ru/blog#top", "bad_blog_url"),
    ("https://lida-ai.ru:8443/blog", "bad_blog_url"),
    ("https://user:pw@lida-ai.ru/blog", "bad_blog_url"),
    ("/blog/../admin", "bad_blog_url"),
    ("/blog/<script>", "bad_blog_url"),
    ("javascript:alert(1)", "bad_blog_url"),
    ("//evil.ru/blog", "bad_blog_url"),  # адрес без схемы с // не принимаем
    ("https://blog.lida-ai.ru/", "blog_url_other_site"),  # поддомен это другой ответ
    ("https://evil.ru/blog", "blog_url_other_site"),
    ("/" + "a" * 250, "bad_blog_url"),
])
def test_blog_path_url_rejects(raw, code):
    with pytest.raises(ValueError) as e:
        blog_path_url("https://lida-ai.ru", raw)
    assert str(e.value) == code


def test_path_errors_do_not_change_saved_answer(web, db):
    cid = owner_with_site(web, db)
    assert web.put(URL, json={"place": "path", "url": "/blog/"}, headers=H).status_code == 200
    r = web.put(URL, json={"place": "path", "url": "https://other.ru/blog/"}, headers=H)
    assert r.status_code == 422 and "blog_url_other_site" in r.text
    r = web.put(URL, json={"place": "path"}, headers=H)
    assert r.status_code == 422 and "blog_url_needed" in r.text
    assert web.put(URL, json={"place": "elsewhere"}, headers=H).status_code == 422
    s = site_of(db, cid)
    assert (s.blog_place, s.blog_url) == ("path", "https://lida-ai.ru/blog/")


@pytest.mark.parametrize("place", ["subdomain", "none"])
def test_subdomain_and_none_drop_section_address(web, db, place):
    cid = owner_with_site(web, db)
    assert web.put(URL, json={"place": "path", "url": "/blog/"}, headers=H).status_code == 200
    r = web.put(URL, json={"place": place, "url": "/ignored/"}, headers=H)
    assert r.status_code == 200
    s = site_of(db, cid)
    assert (s.blog_place, s.blog_url) == (place, None)


def test_null_removes_answer_but_not_under_working_blog(web, db):
    """Ответ можно убрать (№1206): снова «не отвечали». Работающий блог на поддомене ответ держит."""
    cid = owner_with_site(web, db)
    assert web.put(URL, json={"place": "none"}, headers=H).status_code == 200
    r = web.put(URL, json={"place": None}, headers=H)
    assert r.status_code == 200 and r.json()["blog_place"] is None
    db.add(ClientBlog(client_id=cid, host="blog.lida-ai.ru", verify_token="t" * 32, enabled=True, verified_at=now()))
    db.execute(update(Site).where(Site.client_id == cid).values(blog_place="subdomain"))
    db.commit()
    r = web.put(URL, json={"place": None}, headers=H)
    assert (r.status_code, r.json()["error"]) == (409, "blog_active")
    assert site_of(db, cid).blog_place == "subdomain"


def test_null_stops_unverified_blog_and_allows_kept_repo(web, db, monkeypatch):
    """Начатый блог без ответа не остается ждать записи домена: иначе он подтвердился бы сам, и статьи пошли бы в него."""
    cid = owner_with_site(web, db)
    body = {"host": "blog.lida-ai.ru", "place": "subdomain"}
    assert web.put("/api/blog", json=body, headers=H).status_code == 200
    monkeypatch.setattr("echo_api.repo_access.state", lambda *_: "active")
    assert web.put(URL, json={"place": None}, headers=H).status_code == 200
    db.expire_all()
    assert db.scalar(select(ClientBlog.enabled).where(ClientBlog.client_id == cid)) is False
    assert site_of(db, cid).blog_place is None


def test_connect_blog_saves_answer_together(web, db):
    """Кнопка «Подключить блог»: ответ «на поддомене» и блог одной записью; при отказе прежний ответ остается."""
    cid = owner_with_site(web, db)
    web.put(URL, json={"place": "path", "url": "/blog"}, headers=H)
    body = {"host": "blog.chuzhoy.ru", "place": "subdomain"}
    assert web.put("/api/blog", json=body, headers=H).status_code == 422
    assert site_of(db, cid).blog_place == "path"
    assert web.put("/api/blog", json={"host": "blog.lida-ai.ru"}, headers=H).status_code == 409  # без ответа, как раньше
    assert web.put("/api/blog", json={**body, "host": "blog.lida-ai.ru"}, headers=H).status_code == 200
    s = site_of(db, cid)
    assert (s.blog_place, s.blog_url) == ("subdomain", None)


def test_connect_blog_keeps_none_and_respects_repo(web, db, monkeypatch):
    cid = owner_with_site(web, db)
    web.put(URL, json={"place": "none"}, headers=H)
    body = {"host": "blog.lida-ai.ru", "place": "subdomain"}
    assert web.put("/api/blog", json=body, headers=H).status_code == 200
    assert site_of(db, cid).blog_place == "none"
    db.execute(update(Site).where(Site.client_id == cid).values(blog_place=None))
    db.commit()
    monkeypatch.setattr("echo_api.repo_access.state", lambda *_: "active")
    r = web.put("/api/blog", json=body, headers=H)
    assert (r.status_code, r.json()["error"]) == (409, "repo_active")
    assert site_of(db, cid).blog_place is None


def test_needs_site_first(web, db):
    sign_in(web)
    r = web.put(URL, json={"place": "none"}, headers=H)
    assert r.status_code == 409 and "no_site" in r.text


def test_requires_login(web):
    assert web.put(URL, json={"place": "none"}, headers=H).status_code == 401


def test_only_owner_answers(web, db, gw):
    cid = owner_with_site(web, db)
    user = AppUser(yandex_uid="3003", yandex_login="olga", display_name="Ольга")
    db.add(user)
    db.flush()
    db.add(Membership(user_id=user.id, client_id=cid, role="member"))
    db.commit()
    gw.info = y.YandexUser("3003", "olga", "Ольга")
    member = TestClient(app, follow_redirects=False)
    sign_in(member)
    assert member.put(URL, json={"place": "none"}, headers=H).status_code == 403
    assert site_of(db, cid).blog_place is None


def test_other_site_host_resets_answer_same_host_keeps(web, db):
    cid = owner_with_site(web, db)
    assert web.put(URL, json={"place": "path", "url": "/blog/"}, headers=H).status_code == 200
    # тот же хост (движок поменялся): ответ остается
    assert web.put("/api/site", json={"url": "https://www.lida-ai.ru", "engine": "static"}, headers=H).status_code == 200
    s = site_of(db, cid)
    assert (s.blog_place, s.blog_url) == ("path", "https://lida-ai.ru/blog/")
    # другой сайт: адрес раздела относился к прежнему, вопрос задается заново
    assert web.put("/api/site", json={"url": "https://other-site.ru", "engine": "static"}, headers=H).status_code == 200
    s = site_of(db, cid)
    assert (s.blog_place, s.blog_url) == (None, None)


@pytest.mark.parametrize("place, url", [
    ("subdomain", "https://lida-ai.ru/blog/"), (None, "https://lida-ai.ru/blog/"), ("path", None),
])
def test_db_rejects_url_without_path_place(db, web, place, url):
    """Адрес раздела есть ровно у ответа path: path без адреса кабинет показать не может."""
    cid = owner_with_site(web, db)
    s = site_of(db, cid)
    s.blog_place, s.blog_url = place, url
    with pytest.raises(Exception):
        db.commit()
    db.rollback()


@pytest.mark.parametrize("enabled, verified, code", [
    (True, True, 409),    # блог на поддомене работает: статьи ушли бы в него, а кабинет сказал бы «ставите вы»
    (False, True, 200),   # выключен: публикатор в него не пишет
    (True, False, 200),   # имя не подтверждено: блога еще нет
])
def test_path_refused_while_subdomain_blog_works(web, db, enabled, verified, code):
    cid = owner_with_site(web, db)
    db.add(ClientBlog(client_id=cid, host="blog.lida-ai.ru", verify_token="a" * 32, enabled=enabled,
                      verified_at=now() if verified else None))
    db.commit()
    r = web.put(URL, json={"place": "path", "url": "/blog/"}, headers=H)
    assert r.status_code == code, r.text
    if code == 409:
        assert r.json()["error"] == "blog_active"
        assert site_of(db, cid).blog_place is None  # ответ не сохранен
    assert web.put(URL, json={"place": "subdomain"}, headers=H).status_code == 200  # поддомен выбрать можно всегда


def test_path_disables_unverified_blog_leftover(web, db):
    """Ответ «раздел сайта» выключает начатый, но не подтвержденный блог (остаток прежнего выбора): строка остается."""
    cid = owner_with_site(web, db)
    db.add(ClientBlog(client_id=cid, host="blog.lida-ai.ru", verify_token="a" * 32, enabled=True, dns_status="problem"))
    db.commit()
    r = web.put(URL, json={"place": "path", "url": "/blog/"}, headers=H)
    assert r.status_code == 200, r.text
    db.expire_all()
    blog = db.scalar(select(ClientBlog).where(ClientBlog.client_id == cid))
    assert blog is not None and blog.enabled is False and blog.dns_status is None
    assert web.get("/api/blog").json()["state"] == "disabled"


def test_path_with_bad_url_leaves_unverified_blog_enabled(web, db):
    cid = owner_with_site(web, db)
    db.add(ClientBlog(client_id=cid, host="blog.lida-ai.ru", verify_token="a" * 32, enabled=True))
    db.commit()
    assert web.put(URL, json={"place": "path", "url": "https://other.example/blog/"}, headers=H).status_code == 422
    db.expire_all()
    assert db.scalar(select(ClientBlog).where(ClientBlog.client_id == cid)).enabled is True


def test_verify_cannot_slip_in_between_check_and_disable(web, db, monkeypatch):
    """Гонка (приемка «сломай» PR 804, Б1): проверка DNS подтверждает блог другой сессией, пока идет ответ «раздел сайта».
    Строка блога берется под блокировкой (`run_check` подтверждает под той же), поэтому подтверждение не проходит между
    проверкой «блог не подтвержден» и выключением: чужая запись ждет блокировку, выключенный блог без подтверждения."""
    cid = owner_with_site(web, db)
    db.add(ClientBlog(client_id=cid, host="blog.lida-ai.ru", verify_token="a" * 32, enabled=True))
    db.commit()
    real = api_routes.blog_path_url
    outcome = {}

    def racing(site_url, raw):  # после проверки blog_active и до выключения: «проверка DNS» пробует подтвердить блог
        with session_factory()() as other:
            other.execute(text("SET LOCAL lock_timeout = '300ms'"))
            try:
                other.execute(update(ClientBlog).where(ClientBlog.client_id == cid)
                              .values(verified_at=datetime.now(UTC), verify_method="txt", dns_status="ok"))
                other.commit()
                outcome["blocked"] = False
            except OperationalError:
                other.rollback()
                outcome["blocked"] = True
        return real(site_url, raw)

    monkeypatch.setattr(api_routes, "blog_path_url", racing)
    r = web.put(URL, json={"place": "path", "url": "/blog/"}, headers=H)
    db.expire_all()
    blog = db.scalar(select(ClientBlog).where(ClientBlog.client_id == cid))
    assert outcome == {"blocked": True}  # подтверждение ждало блокировку, а не вклинилось
    assert r.status_code == 200 and blog.enabled is False and blog.verified_at is None and blog.verify_method is None


def test_confirmed_blog_with_path_answer_is_refused(web, db):
    """Подтвержденный блог при ответе «раздел сайта»: 409 blog_active, ответ не сохраняется, блог цел."""
    cid = owner_with_site(web, db)
    db.add(ClientBlog(client_id=cid, host="blog.lida-ai.ru", verify_token="a" * 32, enabled=True,
                      verified_at=now(), verify_method="txt", dns_status="ok"))
    db.commit()
    assert web.put(URL, json={"place": "path", "url": "/blog/"}, headers=H).status_code == 409


def test_disable_sees_verification_committed_after_read(web, db):
    """blog.disable берет строку свежей: подтверждение, зафиксированное после чтения сессией, снимается, имя свободно."""
    cid = owner_with_site(web, db)
    db.add(ClientBlog(client_id=cid, host="blog.lida-ai.ru", verify_token="a" * 32, enabled=True))
    db.commit()
    loaded = db.scalar(select(ClientBlog).where(ClientBlog.client_id == cid))
    assert loaded.verified_at is None  # объект уже в сессии
    with session_factory()() as other:
        other.execute(update(ClientBlog).where(ClientBlog.client_id == cid)
                      .values(verified_at=datetime.now(UTC), verify_method="txt", dns_status="ok"))
        other.commit()
    client_blog.disable(db, db.get(Client, cid), None)
    db.commit()
    db.expire_all()
    blog = db.scalar(select(ClientBlog).where(ClientBlog.client_id == cid))
    assert blog.enabled is False and blog.verified_at is None and blog.verify_method is None


def test_long_site_and_path_is_refused_not_500(web, db):
    """Адрес сайта до 263 знаков и путь до 200 вместе длиннее столбца blog_url (300): 422, а не 500."""
    host = "a" * 60 + "." + "b" * 60 + ".ru"
    owner_with_site(web, db, url="https://" + host)
    r = web.put(URL, json={"place": "path", "url": "/" + "c" * 190}, headers=H)
    assert r.status_code == 422 and r.json()["error"] == "bad_blog_url"
    assert len(blog_path_url("https://" + host, "/" + "c" * 160)) <= 300


@pytest.mark.parametrize(("path", "body"), [
    ("/api/site/blog-place", {"place": "none"}),
    ("/api/blog", {"enabled": True, "host": "blog.lida-ai.ru", "place": "subdomain"}),
])
def test_place_waits_for_the_person_before_taking_the_site(web, db, path, body):
    """#1206: держа строку сайта, ответ ждал человека для журнала, а сохранение сайта держит человека и ждет сайт.
    Пока человек занят другим запросом, строка сайта должна оставаться свободной."""
    cid = owner_with_site(web, db)
    user = db.scalar(select(Membership.user_id).where(Membership.client_id == cid))
    db.rollback()
    with session_factory()() as busy, ThreadPoolExecutor(1) as pool:
        busy.execute(select(AppUser.id).where(AppUser.id == user).with_for_update())
        call = pool.submit(lambda: web.put(path, json=body, headers=H))
        waiting = text("SELECT count(*) FROM pg_stat_activity WHERE datname = current_database() "
                       "AND wait_event_type = 'Lock'")
        for _ in range(100):
            with session_factory()() as look:
                if look.scalar(waiting):
                    break
            time.sleep(0.05)
        else:
            pytest.fail("запрос не дошел до ожидания человека")
        busy.execute(text("SET LOCAL lock_timeout = '2s'"))
        busy.execute(update(Site).where(Site.client_id == cid).values(engine="tilda"))  # раньше: взаимная блокировка
        busy.commit()
        assert call.result(timeout=20).status_code == 200
