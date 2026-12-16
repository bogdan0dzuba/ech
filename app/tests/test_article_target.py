"""Есть ли у утвержденной статьи куда выйти (Issue #574): `site_target` совпадает с выбором адаптера публикатора,
кабинет получает `publish_target` у утвержденной и запланированной статьи и не обещает «выйдет» без площадки.

База настоящая (PostgreSQL), WordPress и площадки поддельные, сети нет."""
from sqlalchemy import select, text
from test_articles_api import URL, add_article, decide, owner  # noqa: F401
from test_publisher import SECRET, make_client
from test_publishing_blog import blog_client
from test_publishing_live import connect

from echo_api import wp_credentials as wpc
from echo_api.models import Site, WpCredential
from echo_api.publishing.live import LiveSource, site_target


def parity(db, cid):
    """site_target и LiveSource.get отвечают одинаково: готов только тот, у кого публикатор получит адаптер."""
    got = site_target(db, cid)
    adapter = LiveSource(SECRET).get(db, cid, "site")
    return got, adapter is not None


def test_no_access_wordpress_site(db):
    cid = make_client(db, slug="w", site="https://w.example")  # движок wordpress, доступа нет
    got, has = parity(db, cid)
    assert got == {"ready": False, "kind": "wordpress", "reason": "no_access"} and not has


def test_no_access_other_engine_points_to_blog(db):
    cid = make_client(db, slug="t", site="https://t.example")
    site = db.scalar(select(Site).where(Site.client_id == cid))
    site.engine, site.blog_place = "tilda", "subdomain"
    db.commit()
    got, has = parity(db, cid)
    assert got == {"ready": False, "kind": "blog", "reason": "no_access"} and not has


def test_other_engine_without_answer_asks_where_not_subdomain(db):
    """Решение 768: клиент не ответил, где выходят статьи: причина place_unknown, блог на поддомене не навязываем."""
    cid = make_client(db, slug="q", site="https://q.example")
    db.scalar(select(Site).where(Site.client_id == cid)).engine = "unknown"
    db.commit()
    got, has = parity(db, cid)
    assert got == {"ready": False, "kind": "blog", "reason": "place_unknown"} and not has


def test_section_on_other_engine_is_manual_not_missing_access(db):
    cid = make_client(db, slug="m", site="https://m.example")
    site = db.scalar(select(Site).where(Site.client_id == cid))
    site.engine, site.blog_place, site.blog_url = "other", "path", "https://m.example/blog/"
    db.commit()
    got, has = parity(db, cid)
    assert got == {"ready": False, "kind": "blog", "reason": "manual_section"} and not has


def test_static_site_with_subdomain_answer_points_to_blog(db):
    cid = make_client(db, slug="s", site="https://s.example")
    site = db.scalar(select(Site).where(Site.client_id == cid))
    site.engine, site.blog_place = "static", "none"
    db.commit()
    got, has = parity(db, cid)
    assert got == {"ready": False, "kind": "blog", "reason": "no_access"} and not has
    site = db.scalar(select(Site).where(Site.client_id == cid))
    site.blog_place, site.blog_url = "path", "https://s.example/blog/"
    db.commit()
    got, has = parity(db, cid)
    # раздел сайта из GitHub: статьи идут через репозиторий
    assert got == {"ready": False, "kind": "repo", "reason": "no_access"} and not has


def test_active_wordpress_is_ready(db):
    cid = make_client(db, slug="a", site="https://client.example")
    connect(db, cid, site_url="https://client.example")
    got, _ = parity(db, cid)  # адаптер строит настоящий WordPressAdapter без сети: проверяем только готовность
    assert got == {"ready": True, "kind": "wordpress", "reason": None}


def test_needs_action_wordpress_not_ready(db):
    cid = make_client(db, slug="n", site="https://client.example")
    connect(db, cid, site_url="https://client.example")
    row = db.scalar(select(WpCredential).where(WpCredential.client_id == cid))
    row.status, row.reason = "needs_action", "excessive_rights"
    db.commit()
    got, has = parity(db, cid)
    assert got == {"ready": False, "kind": "wordpress", "reason": "needs_attention"} and not has


def test_revoked_wordpress_hands_over_to_blog(db):
    cid = blog_client(db, slug="rev", site="https://client.example", host="blog.client.example", engine="wordpress")
    connect(db, cid, site_url="https://client.example")
    wpc.revoke(db, cid, None)
    db.commit()
    got, has = parity(db, cid)
    assert got == {"ready": True, "kind": "blog", "reason": None} and has


def test_blog_only_is_ready_and_unverified_blog_is_not(db):
    ready = blog_client(db, slug="b1", host="blog.b1.ru", site="https://b1.ru")
    got, has = parity(db, ready)
    assert got == {"ready": True, "kind": "blog", "reason": None} and has
    waiting = blog_client(db, slug="b2", host="blog.b2.example", site="https://b2.example", verified=False)
    got, has = parity(db, waiting)
    # неподтвержденная заявка без ответа «где выходят статьи» ответом не считается (решение 768): спрашиваем
    assert got["ready"] is False and not has and got["reason"] == "place_unknown"
    db.scalar(select(Site).where(Site.client_id == waiting)).blog_place = "subdomain"
    db.commit()
    got, has = parity(db, waiting)
    assert got["ready"] is False and not has and got["reason"] == "no_access"


def test_engine_changed_with_wordpress_access_waits(db):
    cid = make_client(db, slug="e", site="https://client.example")
    connect(db, cid, site_url="https://client.example")
    db.query(Site).filter(Site.client_id == cid).update({"engine": "tilda"})
    db.commit()
    got, has = parity(db, cid)
    assert got == {"ready": False, "kind": "blog", "reason": "engine_changed"} and not has


# ---------- ответ API ----------

def own_site(db, client, engine="wordpress", url="https://client.example"):
    row = db.scalar(select(Site).where(Site.client_id == client.id))
    if row is None:
        db.add(Site(client_id=client.id, url=url, engine=engine))
    else:
        row.url, row.engine = url, engine
    db.commit()


def test_api_approved_article_without_site_target_says_so(owner, db):  # noqa: F811
    web, client = owner
    own_site(db, client)
    aid = add_article(db, client)
    assert web.get(f"{URL}/{aid}").json()["publish_target"] is None  # на согласовании площадка не важна
    assert decide(web, aid, "approve").status_code == 200
    d = web.get(f"{URL}/{aid}").json()
    assert d["status"] == "approved"
    assert d["publish_target"] == {"ready": False, "kind": "wordpress", "reason": "no_access"}
    item = web.get(URL).json()[0]
    assert item["publish_target"] == d["publish_target"]


def test_api_approved_article_with_wordpress_access_is_ready(owner, db):  # noqa: F811
    web, client = owner
    own_site(db, client)
    connect(db, client.id, site_url="https://client.example")
    aid = add_article(db, client)
    decide(web, aid, "approve")
    assert web.get(f"{URL}/{aid}").json()["publish_target"] == {"ready": True, "kind": "wordpress", "reason": None}


def test_api_other_statuses_have_no_target(owner, db):  # noqa: F811
    web, client = owner
    own_site(db, client)
    aid = add_article(db, client)
    decide(web, aid, "reject", comment="не подходит")
    assert web.get(URL).json()[0]["publish_target"] is None


def test_unknown_or_missing_engine_asks_to_set_engine_not_to_drop_access(db):
    """Движок «не знаю» при доступе WordPress: не «смените площадку», а «укажите движок» (приемка PR 586)."""
    cid = make_client(db, slug="u", site="https://client.example")
    connect(db, cid, site_url="https://client.example")
    db.query(Site).filter(Site.client_id == cid).update({"engine": "unknown"})
    db.commit()
    got, has = parity(db, cid)
    assert got == {"ready": False, "kind": "blog", "reason": "engine_unknown"} and not has
    db.query(Site).filter(Site.client_id == cid).update({"engine": "bitrix"})
    db.commit()
    assert site_target(db, cid)["reason"] == "engine_changed"


def test_active_access_for_other_host_is_not_ready_like_publisher(db):
    """Доступ к другому хосту, чем сайт (запись мимо put_site): публикатор адаптера не даст, готов быть не может."""
    cid = make_client(db, slug="m", site="https://client.example")
    connect(db, cid, site_url="https://client.example")
    db.execute(text("UPDATE site SET url='https://other.example' WHERE client_id=:c"), {"c": cid})
    db.commit()
    got, has = parity(db, cid)
    assert got["ready"] is False and not has and got["reason"] == "needs_attention"


def test_api_manual_row_has_no_target(owner, db):  # noqa: F811
    """Строка сайта на ручной публикации: автоматика ее не берет, «выдайте доступ» было бы ложью."""
    web, client = owner
    own_site(db, client)
    aid = add_article(db, client)
    decide(web, aid, "approve")
    assert web.get(f"{URL}/{aid}").json()["publish_target"]["ready"] is False
    db.execute(text("UPDATE publication SET mode='manual' WHERE article_id=:a AND channel='site'"), {"a": aid})
    db.commit()
    assert web.get(f"{URL}/{aid}").json()["publish_target"] is None
    assert web.get(URL).json()[0]["publish_target"] is None
