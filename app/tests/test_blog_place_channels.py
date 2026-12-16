"""Одно правило «какой канал действует при каком ответе» (решение 768, publishing/live.py: place_conflict).

Ответ клиента «где выходят статьи» не выбирает канал, а запрещает спорящий с ним: раздел сайта исключает блог на
поддомене, поддомен и «блога нет» исключают репозиторий сайта. Кабинет (`site_target`) и публикатор (`LiveSource.get`)
отвечают одинаково, публикатор при споре ждет (ни PR, ни записи в блог), кабинет называет причину place_conflict.
Все четыре сочетания ответа и действующего канала плюс отказы API, которые не дают такой спор создать.
"""
import pytest
from helpers import ORIGIN, sign_in
from sqlalchemy import select, text
from test_publisher import SECRET, new_article, pub
from test_publishing_blog import blog_client
from test_site_repo_publisher import Env, setup_client

from echo_api import repo_access
from echo_api.models import ClientBlog, Connection, RepoAccess, Site, now
from echo_api.publishing.live import LiveSource, place_conflict, site_target

H = {"Origin": ORIGIN}


def answer(db, cid, place, url=None):
    site = db.scalar(select(Site).where(Site.client_id == cid))
    site.blog_place, site.blog_url = place, url
    db.commit()


def both(db, cid, gh=None):
    """site_target и LiveSource.get: одинаковая готовность (паритет, как test_article_target.parity)."""
    got = site_target(db, cid)
    adapter = LiveSource(SECRET, github_transport=gh.transport() if gh else None).get(db, cid, "site")
    return got, adapter


@pytest.mark.parametrize("place, kind, want", [
    ("path", "blog", True), ("subdomain", "blog", False), ("none", "blog", False), (None, "blog", False),
    ("subdomain", "repo", True), ("none", "repo", True), ("path", "repo", False), (None, "repo", False),
    ("path", "wordpress", False), ("subdomain", "wordpress", False),
])
def test_rule_table(place, kind, want):
    assert place_conflict(place, kind) is want


def test_section_answer_with_working_blog_waits_instead_of_posting_to_blog(db):
    cid = blog_client(db, slug="b1", host="blog.b1.ru", site="https://b1.ru")
    answer(db, cid, "path", "https://b1.ru/blog/")
    got, adapter = both(db, cid)
    assert got == {"ready": False, "kind": "blog", "reason": "place_conflict"} and adapter is None
    answer(db, cid, "subdomain")  # вернул ответ: блог снова действует
    got, adapter = both(db, cid)
    assert got == {"ready": True, "kind": "blog", "reason": None} and adapter is not None


@pytest.mark.parametrize("place", ["subdomain", "none"])
def test_subdomain_or_no_blog_answer_with_repo_access_opens_no_pr(db, place):
    cid, gh = setup_client(db)
    answer(db, cid, place)
    got, adapter = both(db, cid, gh)
    assert got == {"ready": False, "kind": "repo", "reason": "place_conflict"} and adapter is None
    aid = new_article(db, cid)
    Env(db, gh).run()
    assert gh.writes() == []  # ни ветки, ни файла, ни PR
    assert pub(db, aid).status not in ("awaiting", "published", "failed")


def test_section_answer_with_repo_access_is_the_repo_channel(db):
    cid, gh = setup_client(db)
    answer(db, cid, "path", "https://acme.example/blog/")
    got, adapter = both(db, cid, gh)
    assert got == {"ready": True, "kind": "repo", "reason": None} and adapter is not None


def test_repo_needing_action_with_subdomain_answer_is_named_as_conflict(db):
    cid, gh = setup_client(db)
    db.execute(text("UPDATE repo_access SET status = 'needs_action', reason = 'token_invalid' WHERE client_id = :c"),
               {"c": cid})
    answer(db, cid, "subdomain")
    got, adapter = both(db, cid, gh)
    assert got == {"ready": False, "kind": "repo", "reason": "place_conflict"} and adapter is None


# ---- API не дает создать спор ---------------------------------------------------------------------------------------

def owner(web, db, engine="tilda", url="https://lida-ai.ru"):
    sign_in(web)
    assert web.put("/api/site", json={"url": url, "engine": engine}, headers=H).status_code == 200
    return db.scalar(select(Connection.client_id))


def test_subdomain_answer_refused_while_repo_access_is_kept(web, db):
    cid = owner(web, db, engine="static")
    db.add(RepoAccess(client_id=cid, status="needs_action", reason="token_invalid", repo="acme-web/site",
                      token_enc=b"x", token_last4="abcd", consented_at=now()))
    db.commit()
    for place in ("subdomain", "none"):
        r = web.put("/api/site/blog-place", json={"place": place}, headers=H)
        assert r.status_code == 409 and r.json()["error"] == "repo_active"
    assert web.put("/api/site/blog-place", json={"place": "path", "url": "/blog/"}, headers=H).status_code == 200
    db.execute(text("UPDATE repo_access SET status = 'revoked', reason = NULL, token_enc = NULL, token_last4 = NULL, "
                    "repo = NULL WHERE client_id = :c"), {"c": cid})
    db.commit()
    assert repo_access.state(db, cid) == "none"
    assert web.put("/api/site/blog-place", json={"place": "subdomain"}, headers=H).status_code == 200


def test_blog_not_created_or_verified_on_section_answer(web, db):
    cid = owner(web, db)
    assert web.put("/api/site/blog-place", json={"place": "path", "url": "/blog/"}, headers=H).status_code == 200
    r = web.put("/api/blog", json={"host": "blog"}, headers=H)  # старая вкладка с карточкой блога
    assert r.status_code == 409 and r.json()["error"] == "place_path"
    assert db.scalar(select(ClientBlog).where(ClientBlog.client_id == cid)) is None
    db.add(ClientBlog(client_id=cid, host="blog.lida-ai.ru", verify_token="a" * 32, enabled=True))
    db.commit()
    r = web.post("/api/blog/check", headers=H)
    assert r.status_code == 409 and r.json()["error"] == "place_path"
    assert db.scalar(select(ClientBlog.verified_at).where(ClientBlog.client_id == cid)) is None
    assert web.put("/api/site/blog-place", json={"place": "subdomain"}, headers=H).status_code == 200
    assert web.put("/api/blog", json={"host": "blog"}, headers=H).status_code == 200


def test_verified_blog_kept_after_answer_is_conflict_not_silent(db):
    """Гонка или данные до решения: путь с подтвержденным блогом в базе не публикует ни туда, ни туда."""
    cid = blog_client(db, slug="r1", host="blog.r1.ru", site="https://r1.ru")
    db.execute(text("UPDATE client_blog SET verified_at = :t WHERE client_id = :c"), {"t": now(), "c": cid})
    answer(db, cid, "path", "https://r1.ru/blog/")
    assert site_target(db, cid)["reason"] == "place_conflict"
    assert LiveSource(SECRET).get(db, cid, "site") is None



def test_engine_changed_from_static_keeps_repo_channel_and_me_says_so(db, web):
    """Б5: движок сменили с репозитория на Тильду, доступ сохранен: публикатор шлет PR, кабинет ведет по репозиторию
    (site.repo_kept), а не пишет «ставите вы». Ответ «в разделе сайта» с репозиторием не спорит."""
    cid, gh = setup_client(db)
    db.execute(text("UPDATE site SET engine = 'tilda' WHERE client_id = :c"), {"c": cid})
    answer(db, cid, "path", "https://acme.example/blog/")
    got, adapter = both(db, cid, gh)
    assert got == {"ready": True, "kind": "repo", "reason": None} and adapter.platform == "repo"
    from echo_api.api_routes import _site_view
    site = db.scalar(select(Site).where(Site.client_id == cid))
    assert _site_view(site, db)["repo_kept"] is True
    db.execute(text("UPDATE repo_access SET status = 'revoked', reason = NULL, token_enc = NULL, token_last4 = NULL, "
                    "repo = NULL WHERE client_id = :c"), {"c": cid})
    db.commit()
    assert _site_view(site, db)["repo_kept"] is False
    assert site_target(db, cid) == {"ready": False, "kind": "blog", "reason": "manual_section"}


def test_unverified_blog_with_section_answer_is_manual_not_waiting(db):
    """Б4: начатый, но не подтвержденный блог статьям не мешает: раздел сайта, ставит клиент, никто не ждет."""
    cid = blog_client(db, slug="u", site="https://u.ru", host="blog.u.ru", engine="tilda", verified=False)
    answer(db, cid, "path", "https://u.ru/blog/")
    got, adapter = both(db, cid)
    assert got == {"ready": False, "kind": "blog", "reason": "manual_section"} and adapter is None
