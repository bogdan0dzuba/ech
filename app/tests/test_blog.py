"""Блог клиента на поддомене в кабинете (Issue #323, решение 90): настройки, подтверждение владения, выгрузка.
DNS подменен: сети нет. Живую проверку у резолверов делает отдельный запуск (docs/CLIENT-BLOG.md)."""
import json
import uuid
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient
from helpers import ORIGIN, sign_in
from sqlalchemy import func, select, text, update

from echo_api import blog as b
from echo_api import blog_dns as d
from echo_api import yandex_oauth as y
from echo_api.main import app
from echo_api.models import AppUser, AuditLog, Client, ClientBlog, Connection, Site, now

H = {"Origin": ORIGIN}
IP = b.SERVER_IP
HOST = "blog.example.ru"


class FakeResolver:
    """lookup(имя, тип) -> {"fake": Answer или DnsError}. По умолчанию все записи на месте."""

    def __init__(self, a=(IP,), aaaa=(), cname=False, txt=None, caa=(), down=False, cname_to=None):
        self.a, self.aaaa, self.cname, self.txt, self.caa, self.down = list(a), list(aaaa), cname, txt, list(caa), down
        self.cname_to = cname_to  # цель CNAME имени блога (путь «одна запись», решение 129)
        self.asked = []

    def lookup(self, name, rtype):
        self.asked.append((name, rtype))
        if self.down:
            return {"fake": d.DnsError("network")}
        recs = []
        if rtype == "CNAME":
            recs = [d.Record("CNAME", self.cname_to, HOST)] if self.cname_to and name == HOST else []
        elif rtype == "A":
            head = [d.Record("CNAME", self.cname_to, HOST)] if self.cname_to else (
                [d.Record("CNAME", "target.example.org", HOST)] if self.cname else [])
            recs = head + [d.Record("A", x, self.cname_to or HOST) for x in self.a]
        elif rtype == "AAAA":
            recs = [d.Record("CNAME", self.cname_to, HOST)] if self.cname_to else []
            recs += [d.Record("AAAA", x) for x in self.aaaa]
        elif rtype == "TXT" and name.startswith(d.OWNERSHIP_PREFIX):
            recs = [d.Record("TXT", x) for x in (self.txt or [])]
        elif rtype == "CAA" and name == HOST:
            recs = [d.Record("CAA", (0, "issue", x)) for x in self.caa]
        return {"fake": d.Answer(0, tuple(recs))}


@pytest.fixture
def dns():
    r = FakeResolver()
    app.dependency_overrides[b.get_resolver] = lambda: r
    yield r
    app.dependency_overrides.pop(b.get_resolver, None)


def ready(web, url="example.ru"):
    sign_in(web)
    assert web.put("/api/site", json={"url": url, "engine": "tilda"}, headers=H).status_code == 200


def reset_limit(db):
    db.execute(text("UPDATE client_blog SET dns_checked_at = NULL"))
    db.commit()


def row(db) -> ClientBlog:
    return db.scalar(select(ClientBlog).execution_options(populate_existing=True))


def put(web, host="blog", **kw):
    return web.put("/api/blog", json={"host": host, **kw}, headers=H)


def txt_of(web):
    return web.get("/api/blog").json()["records"]["txt"]["value"]


def second_client(gw, db, url="other.ru", login="petr"):
    gw.info = y.YandexUser("2002", login, "Петр")
    gw.scope = "login:info"
    other = TestClient(app, follow_redirects=False)
    sign_in(other)
    assert other.put("/api/site", json={"url": url, "engine": "tilda"}, headers=H).status_code == 200
    return other


# ---- настройки ----


def test_requires_login(web):
    assert web.get("/api/blog").status_code == 401
    assert web.put("/api/blog", json={"host": "blog"}, headers=H).status_code == 401
    assert web.post("/api/blog/check", headers=H).status_code == 401


def test_no_blog_yet_and_no_site(web, db, gw, dns):
    sign_in(web)
    assert web.get("/api/blog").json() == {
        "configured": False, "state": "not_configured", "version": "none", "site_url": None, "suggested_host": None,
        "record_overdue": False, "opens_https": False}
    r = put(web)
    assert (r.status_code, r.json()) == (409, {"error": "no_site"})
    assert web.post("/api/blog/check", headers=H).json() == {"error": "no_blog"}
    ready(web)
    assert web.get("/api/blog").json() == {"configured": False, "state": "not_configured", "version": "none",
                                           "site_url": "https://example.ru", "suggested_host": "blog.example.ru",
                                           "record_overdue": False, "opens_https": False}


def test_save_label_builds_host_and_shows_records(web, db, gw, dns):
    ready(web)
    r = put(web, description="Статьи о вентиляции", metrika_id=12345678, indexable=True)
    assert r.status_code == 200, r.text
    v = r.json()
    assert v["state"] == "unverified" and v["host"] == HOST and v["enabled"] is True
    assert v["records"]["a"] == {"type": "A", "name": HOST, "value": IP}
    assert v["records"]["txt"]["name"] == "_echo-blog." + HOST and v["records"]["txt"]["value"].startswith("echo-blog-verify=")
    assert len(v["records"]["txt"]["value"]) == len("echo-blog-verify=") + 32
    assert v["ownership"] == {"verified": False, "verified_at": None, "method": None}
    assert v["dns"] == {"status": None, "problems": [], "checked_at": None}  # проверок не было: «нет данных»
    assert v["metrika_id"] == "12345678" and v["description"] == "Статьи о вентиляции" and v["issues"] == []
    assert web.get("/api/blog").json() == v
    log = db.scalars(select(AuditLog).where(AuditLog.action == "blog_created")).all()
    assert len(log) == 1 and log[0].detail == {"host": HOST} and log[0].actor_role == "client"


@pytest.mark.parametrize("raw,expected", [
    ("blog", HOST),
    ("BLOG.Example.RU", HOST),
    ("blog.example.ru.", HOST),
    ("a.b.example.ru", "a.b.example.ru"),
    ("Блог", "xn--90aexm.example.ru"),
])
def test_host_normalized(web, db, gw, dns, raw, expected):
    ready(web)
    assert put(web, raw).json()["host"] == expected


@pytest.mark.parametrize("raw,code", [
    ("", "bad_host"),
    ("example.ru", "bad_host"),                 # корень сайта: две метки
    ("www.example.ru", "bad_host"),
    ("www", "bad_host"),
    ("blog.other.ru", "host_not_subdomain"),
    ("blog.example.ru.evil.com", "host_not_subdomain"),
    ("blog.notexample.ru", "host_not_subdomain"),
    ("1.2.3.4", "bad_host"),
    ("blog.echo-ai.tech", "host_reserved"),
    ("echo-ai.tech", "host_reserved"),
    ("blog/x.example.ru", "bad_host"),
    ("blog.example.ru:443", "bad_host"),
    ("https://blog.example.ru", "bad_host"),
    ("bl og.example.ru", "bad_host"),
    ("-blog.example.ru", "bad_host"),
    ("blog_.example.ru", "bad_host"),
    ("x" * 64 + ".example.ru", "bad_host"),
    (".".join(["a" * 60] * 4) + ".example.ru", "bad_host"),  # имя длиннее 240 знаков: запрос TXT не уместился бы в DNS
    ("blog@example.ru", "bad_host"),
])
def test_host_rejected(web, db, gw, dns, raw, code):
    ready(web)
    r = put(web, raw)
    assert (r.status_code, r.json()) == (422, {"error": code})
    assert db.scalar(select(ClientBlog)) is None


def test_site_with_www_accepts_subdomain(web, db, gw, dns):
    ready(web, "www.example.ru")
    assert put(web, "blog").json()["host"] == HOST


def test_other_fields_validated(web, db, gw, dns):
    ready(web)
    assert put(web, description="x" * 161).json() == {"error": "bad_description"}
    assert put(web, description="a<b").json() == {"error": "bad_description"}
    assert put(web, description="a\x00b").json() == {"error": "bad_description"}
    assert put(web, metrika_id="12").json() == {"error": "bad_counter"}
    assert put(web, metrika_id="abc").json() == {"error": "bad_counter"}
    assert put(web, metrika_id=True).status_code == 422
    assert put(web, indexable="yes").status_code == 422
    assert web.put("/api/blog", json={}, headers=H).status_code == 422
    assert db.scalar(select(ClientBlog)) is None
    ok = put(web, metrika_id="", description="", indexable=False).json()
    assert ok["metrika_id"] is None and ok["indexable"] is False


def test_owner_only_writes_but_member_reads(web, db, gw, dns):
    ready(web)
    put(web)
    db.execute(text("UPDATE membership SET role = 'member'"))
    db.commit()
    assert web.get("/api/blog").status_code == 200
    for r in (put(web), web.delete("/api/blog", headers=H), web.post("/api/blog/check", headers=H)):
        assert r.status_code == 403 and r.json() == {"error": "owner_only"}


def test_foreign_origin_write_refused(web, db, gw, dns):
    ready(web)
    assert web.put("/api/blog", json={"host": "blog"}, headers={"Origin": "https://evil.example"}).status_code in (403, 400)
    assert db.scalar(select(ClientBlog)) is None


def test_clients_do_not_see_each_other(web, db, gw, dns):
    ready(web)
    put(web)
    other = second_client(gw, db)
    assert other.get("/api/blog").json()["configured"] is False
    assert other.post("/api/blog/check", headers=H).json() == {"error": "no_blog"}
    assert other.delete("/api/blog", headers=H).json()["configured"] is False
    assert db.scalar(select(ClientBlog).where(ClientBlog.host == HOST)).enabled is True


# ---- проверка DNS и подтверждение владения ----


def test_check_without_token_not_verified(web, db, gw, dns):
    ready(web)
    put(web)
    r = web.post("/api/blog/check", headers=H)
    assert r.status_code == 200
    v = r.json()
    assert v["state"] == "unverified" and v["ownership"]["verified"] is False
    assert v["dns"]["status"] == "ok" and v["dns"]["checked_at"]  # адрес верный, а владение не доказано
    assert ("_echo-blog." + HOST, "TXT") in dns.asked


def test_check_with_token_verifies_once(web, db, gw, dns):
    ready(web)
    put(web)
    dns.txt = [txt_of(web)]
    v = web.post("/api/blog/check", headers=H).json()
    assert v["state"] == "ready" and v["ownership"]["verified"] and v["ownership"]["verified_at"]
    first = row(db).verified_at
    reset_limit(db)
    web.post("/api/blog/check", headers=H)
    assert row(db).verified_at == first
    assert len(db.scalars(select(AuditLog).where(AuditLog.action == "blog_verified")).all()) == 1


def test_wrong_token_does_not_verify(web, db, gw, dns):
    ready(web)
    put(web)
    dns.txt = ["echo-blog-verify=" + "0" * 32, "v=spf1 -all"]
    assert web.post("/api/blog/check", headers=H).json()["ownership"]["verified"] is False


def test_dns_problems_reported_without_blocking_ownership(web, db, gw, dns):
    ready(web)
    put(web)
    dns.txt, dns.a, dns.aaaa, dns.caa = [txt_of(web)], ["10.1.1.1"], ["2001:db8::1"], ["digicert.com"]
    v = web.post("/api/blog/check", headers=H).json()
    assert v["ownership"]["verified"] is True
    assert v["dns"] == {"status": "problem", "problems": ["a_wrong", "aaaa_present", "caa_blocks"], "checked_at": v["dns"]["checked_at"]}


def test_resolvers_down_is_no_data_not_ok(web, db, gw, dns):
    ready(web)
    put(web)
    dns.down = True
    v = web.post("/api/blog/check", headers=H).json()
    assert v["dns"]["status"] is None and v["dns"]["problems"] == [] and v["ownership"]["verified"] is False
    assert v["dns"]["checked_at"]
    dns.down = False
    reset_limit(db)
    assert web.post("/api/blog/check", headers=H).json()["dns"]["status"] == "ok"
    dns.down = True
    reset_limit(db)
    assert web.post("/api/blog/check", headers=H).json()["dns"]["status"] is None  # прошлый «ok» не залипает


def test_check_rate_limited(web, db, gw, dns):
    ready(web)
    put(web)
    assert web.post("/api/blog/check", headers=H).status_code == 200
    r = web.post("/api/blog/check", headers=H)
    assert r.status_code == 429 and r.json() == {"error": "rate_limited"} and r.headers["retry-after"] == "10"
    assert len([x for x in dns.asked if x[1] == "A"]) == 1  # лимит срабатывает до обращения к резолверам
    db.execute(text("UPDATE client_blog SET dns_checked_at = now() - interval '11 seconds'"))
    db.commit()
    assert web.post("/api/blog/check", headers=H).status_code == 200


def test_busy_when_slots_taken(web, db, gw, dns, monkeypatch):
    from echo_api import blog_routes

    ready(web)
    put(web)
    sem = blog_routes._slots
    for _ in range(4):
        sem.acquire()
    try:
        r = web.post("/api/blog/check", headers=H)
        assert r.status_code == 503 and r.json() == {"error": "busy"}
        assert row(db).dns_checked_at is None  # лимит клиента не потрачен
    finally:
        for _ in range(4):
            sem.release()


def test_check_error_does_not_leak_into_other_clients(web, db, gw, dns):
    ready(web)
    put(web)
    dns.txt = [txt_of(web)]
    other = second_client(gw, db)
    other.put("/api/blog", json={"host": "blog"}, headers=H)
    assert other.get("/api/blog").json()["ownership"]["verified"] is False  # токен чужого клиента не подходит


def test_changing_host_resets_verification_and_token(web, db, gw, dns):
    ready(web)
    put(web)
    old = txt_of(web)
    dns.txt = [old]
    web.post("/api/blog/check", headers=H)
    assert row(db).verified_at is not None
    v = put(web, "news").json()
    assert v["host"] == "news.example.ru" and v["state"] == "unverified" and v["dns"]["status"] is None
    assert v["records"]["txt"]["value"] != old  # старый токен к новому имени не относится
    reset_limit(db)
    assert web.post("/api/blog/check", headers=H).json()["ownership"]["verified"] is False
    # то же имя повторно: подтверждение и токен сохраняются
    dns.txt = [txt_of(web)]
    reset_limit(db)
    web.post("/api/blog/check", headers=H)
    token = txt_of(web)
    assert put(web, "news", description="новое описание").json()["ownership"]["verified"] is True
    assert txt_of(web) == token


def test_verified_host_taken_by_other_client(web, db, gw, dns):
    ready(web)
    put(web)
    dns.txt = [txt_of(web)]
    web.post("/api/blog/check", headers=H)
    # чужой клиент того же имени получить не может ни настройкой, ни проверкой
    other = second_client(gw, db, url="example.ru")  # тот же сайт: имя подходит, но занято подтвержденным
    r = other.put("/api/blog", json={"host": HOST}, headers=H)
    assert (r.status_code, r.json()) == (409, {"error": "host_taken"})
    assert db.scalar(select(ClientBlog).where(ClientBlog.verified_at.is_(None))) is None


def test_race_unverified_claim_then_other_verified(web, db, gw, dns):
    """Заявка без подтверждения имя не занимает: настоящий владелец домена может подтвердить его позже."""
    ready(web)
    other = second_client(gw, db, url="example.ru")
    assert other.put("/api/blog", json={"host": HOST}, headers=H).status_code == 200  # занял имя без доказательств
    assert put(web).status_code == 200  # и это не мешает владельцу
    dns.txt = [txt_of(web)]
    assert web.post("/api/blog/check", headers=H).json()["state"] == "ready"
    # чужая заявка уже не подтвердится: имя занято подтвержденным
    dns.txt = [other.get("/api/blog").json()["records"]["txt"]["value"]]
    r = other.post("/api/blog/check", headers=H)
    assert (r.status_code, r.json()) == (409, {"error": "host_taken"})
    assert [x.verified_at is not None for x in db.scalars(select(ClientBlog).order_by(ClientBlog.created_at))] == [False, True]


def test_unique_index_blocks_two_verified(db):
    from sqlalchemy.exc import IntegrityError

    ids = []
    for i in range(2):
        c = Client(id=uuid.uuid4(), name="c%d" % i, slug="c%d" % i)
        db.add(c)
        ids.append(c.id)
    db.flush()
    for cid in ids:
        db.add(ClientBlog(client_id=cid, host=HOST, verify_token="a" * 32, verified_at=now()))
    with pytest.raises(IntegrityError):
        db.flush()
    db.rollback()


def test_host_must_be_lowercase_in_db(db):
    from sqlalchemy.exc import IntegrityError

    c = Client(id=uuid.uuid4(), name="c", slug="c")
    db.add(c)
    db.flush()
    db.add(ClientBlog(client_id=c.id, host="Blog.Example.ru", verify_token="a" * 32))
    with pytest.raises(IntegrityError):
        db.flush()
    db.rollback()


# ---- выключение и смена сайта ----


def test_disable_frees_name_and_reenable_needs_proof(web, db, gw, dns):
    ready(web)
    put(web)
    dns.txt = [txt_of(web)]
    web.post("/api/blog/check", headers=H)
    v = web.delete("/api/blog", headers=H).json()
    assert v["state"] == "disabled" and v["enabled"] is False and v["ownership"]["verified"] is False
    assert db.scalar(select(AuditLog.id).where(AuditLog.action == "blog_disabled")) is not None
    assert web.post("/api/blog/check", headers=H).json() == {"error": "no_blog"}
    assert web.delete("/api/blog", headers=H).json()["state"] == "disabled"  # повтор безопасен
    # имя свободно для другого клиента
    other = second_client(gw, db, url="example.ru")
    dns.txt = []
    assert other.put("/api/blog", json={"host": HOST}, headers=H).status_code == 200
    # включение обратно: владение нужно подтвердить заново
    again = put(web).json()
    assert again["state"] == "unverified" and again["enabled"] is True


def test_site_change_blocks_blog(web, db, gw, dns):
    ready(web)
    put(web)
    dns.txt = [txt_of(web)]
    web.post("/api/blog/check", headers=H)
    assert web.get("/api/blog").json()["state"] == "ready"
    assert web.put("/api/site", json={"url": "new-site.ru", "engine": "tilda"}, headers=H).status_code == 200
    v = web.get("/api/blog").json()
    assert v["state"] == "blocked" and v["issues"] == ["site_mismatch"]


# ---- выгрузка для доставки ----


def make_ready_blog(db, slug="kuhni", site="https://kuhni.ru", host="blog.kuhni.ru", **kw):
    cl = Client(id=uuid.uuid4(), name="Кухни «Север»", slug=slug)
    db.add(cl)
    db.flush()
    db.add(Site(client_id=cl.id, url=site, engine="tilda"))
    db.add(ClientBlog(client_id=cl.id, host=host, verify_token="a" * 32, verified_at=now(), description="О кухнях",
                      metrika_id=12345678, **kw))
    db.commit()
    return cl.id


def test_export_ready_has_only_public_fields(db):
    from helpers import seal_baseline
    from test_publisher import FakeClock, Source, new_article, publisher

    from echo_api.publishing.channels import BlogChannel

    cid = make_ready_blog(db)
    seal_baseline(db, cid)  # без исходного среза публикатор не берет первую публикацию на сайт (Issue #377)
    aid = new_article(db, cid, publish_after=now() - timedelta(days=1))
    new_article(db, cid, slug="drugaya", body="x", publish_after=now() + timedelta(days=5))  # не вышла
    publisher(Source(site=BlogChannel("blog.kuhni.ru")), FakeClock(now())).run_once()
    data, code = b.export(db, "kuhni")
    assert code == 0 and len(data.pop("data")) == 64  # подпись статей: test_publishing_blog.py
    from echo_api.models import Article
    assert data == {
        "schema": 1, "state": "ready", "client_id": "kuhni", "host": "blog.kuhni.ru", "name": "Кухни «Север»",
        "site_url": "https://kuhni.ru", "description": "О кухнях", "metrika_id": "12345678", "indexable": True,
        "yandex_verification": "", "google_verification": "", "zen_verification": "",
        "indexnow_key": "", "approved": {"kak-vybrat": db.get(Article, aid).content_sha256}, "ip": IP,
    }
    text_ = json.dumps(data, ensure_ascii=False)
    assert "verify_token" not in text_ and "a" * 32 not in text_ and "@" not in text_


@pytest.mark.parametrize("slug,reason", [("net-takogo", "no_blog"), ("Bad_Slug", "bad_slug"), ("../x", "bad_slug"), ("", "bad_slug")])
def test_export_unknown_client(db, slug, reason):
    assert b.export(db, slug) == ({"state": "not_ready", "reason": reason}, 3)


def test_export_requires_verified_enabled_and_matching_site(db):
    cid = make_ready_blog(db)
    blog = db.scalar(select(ClientBlog))
    blog.verified_at = None
    db.commit()
    assert b.export(db, "kuhni")[0]["reason"] == "not_verified" and b.export(db, "kuhni")[1] == 3
    blog.verified_at = now()
    db.get(Site, db.scalar(select(Site.id).where(Site.client_id == cid))).url = "https://other.ru"
    db.commit()
    assert b.export(db, "kuhni")[0]["reason"] == "site_mismatch"
    db.execute(text("UPDATE client_blog SET enabled = false"))
    db.commit()
    db.expire_all()
    data, code = b.export(db, "kuhni")
    assert code == 0 and data == {"schema": 1, "state": "disabled", "client_id": "kuhni", "host": "blog.kuhni.ru"}


def test_export_title_follows_generator_limits(db):
    cid = make_ready_blog(db)
    db.get(Client, cid).name = "<b>" + "я" * 100
    db.commit()
    title = b.export(db, "kuhni")[0]["name"]
    assert "<" not in title and ">" not in title and 1 <= len(title) <= 80
    db.get(Client, cid).name = "<>"
    db.commit()
    assert b.export(db, "kuhni")[0]["name"] == "kuhni"


def test_export_cli(db, capsys):
    make_ready_blog(db)
    assert b.main(["export", "kuhni"]) == 0
    out = capsys.readouterr().out
    assert out.count("\n") == 1 and json.loads(out)["host"] == "blog.kuhni.ru"
    assert b.main(["export", "net-takogo"]) == 3
    assert json.loads(capsys.readouterr().out) == {"reason": "no_blog", "state": "not_ready"}
    assert b.main(["export"]) == 2 and b.main(["import", "kuhni"]) == 2


def test_export_all_lists_every_blog_sorted(db):
    make_ready_blog(db, slug="yaroslav", site="https://yar.ru", host="blog.yar.ru")
    make_ready_blog(db, slug="kuhni", enabled=False)
    cl = Client(id=uuid.uuid4(), name="Без блога", slug="bez-bloga")
    db.add(cl)
    db.commit()
    data = b.export_all(db)
    assert data["schema"] == 2 and [i["client_id"] for i in data["items"]] == ["kuhni", "yaroslav"]
    assert [i["state"] for i in data["items"]] == ["disabled", "ready"]
    assert b.export_all(db) == data  # детерминированно


def test_export_all_skips_client_deleted_between_queries(db, monkeypatch):
    make_ready_blog(db, slug="yaroslav", site="https://yar.ru", host="blog.yar.ru")
    make_ready_blog(db)
    real = b.export

    def racing(db_, slug):  # клиента удалили между списком и выгрузкой: export отвечает no_blog без client_id
        return ({"state": "not_ready", "reason": "no_blog"}, 3) if slug == "kuhni" else real(db_, slug)

    monkeypatch.setattr(b, "export", racing)
    assert [i["client_id"] for i in b.export_all(db)["items"]] == ["yaroslav"]


def test_export_all_cli(db, capsys):
    assert b.main(["export-all"]) == 0
    assert json.loads(capsys.readouterr().out) == {"items": [], "schema": 2}
    make_ready_blog(db)
    assert b.main(["export-all"]) == 0
    out = capsys.readouterr().out
    assert out.count("\n") == 1 and json.loads(out)["items"][0]["host"] == "blog.kuhni.ru"
    assert b.main(["export-all", "x"]) == 2


def test_blog_channel_only_for_verified(db):
    cid = make_ready_blog(db)
    ch = b.blog_channel_for(db, cid)
    assert ch is not None and ch.target() == "blog:blog.kuhni.ru"
    db.execute(text("UPDATE client_blog SET verified_at = NULL"))
    db.commit()
    assert b.blog_channel_for(db, cid) is None
    assert b.blog_channel_for(db, uuid.uuid4()) is None


def test_server_ip_override_only_valid_ipv4(monkeypatch):
    monkeypatch.setenv("ECHO_BLOG_IP", "203.0.113.5")
    assert b.server_ip() == "203.0.113.5"
    for bad in ("999.1.1.1", "2001:db8::1", "evil.example", " "):
        monkeypatch.setenv("ECHO_BLOG_IP", bad)
        assert b.server_ip() == b.SERVER_IP
    monkeypatch.setenv("ECHO_DNS_RESOLVERS", "9.9.9.9, bad, 1.0.0.1")
    assert b.resolvers() == ("9.9.9.9", "1.0.0.1")
    monkeypatch.setenv("ECHO_DNS_RESOLVERS", "nonsense")
    assert b.resolvers() == d.DEFAULT_RESOLVERS


# ---- путь CNAME: одна запись вместо двух (Issue #497, решение 129) ----


def token_of(web):
    return txt_of(web).split("=", 1)[1]


def test_records_show_cname_only_when_flag_on(web, db, gw, dns, monkeypatch):
    ready(web)
    v = put(web).json()
    assert v["primary_records"] == "a_txt" and "cname" not in v["records"]  # флаг выключен: прежний вид
    monkeypatch.setenv("ECHO_BLOG_CNAME", "1")
    v = web.get("/api/blog").json()
    token = v["records"]["txt"]["value"].split("=", 1)[1]
    assert v["primary_records"] == "cname"
    assert v["records"]["cname"] == {"type": "CNAME", "name": HOST, "value": token + ".b.echo-ai.tech."}
    assert len(token) == 32 and set(token) <= set("0123456789abcdef")  # 128 бит
    assert v["records"]["a"]["value"] == IP and v["records"]["txt"]["name"] == "_echo-blog." + HOST  # запасной путь на месте
    # подтвержденному через CNAME запись остается видна и при выключенном флаге: кабинет не просит у него две записи
    dns.cname_to = d.cname_target(token)
    assert web.post("/api/blog/check", headers=H).json()["ownership"]["method"] == "cname"
    monkeypatch.delenv("ECHO_BLOG_CNAME")
    v = web.get("/api/blog").json()
    assert v["primary_records"] == "a_txt" and v["records"]["cname"]["value"] == token + ".b.echo-ai.tech."


def test_cname_confirms_ownership_with_one_record(web, db, gw, dns):
    ready(web)
    put(web)
    dns.cname_to = d.cname_target(token_of(web))
    v = web.post("/api/blog/check", headers=H).json()
    assert v["state"] == "ready" and v["ownership"]["verified"] is True and v["ownership"]["method"] == "cname"
    assert row(db).verify_method == "cname"
    assert v["dns"]["status"] == "ok" and v["dns"]["problems"] == []
    assert [x.action for x in db.scalars(select(AuditLog).where(AuditLog.action == "blog_verified"))] == ["blog_verified"]
    # без подстановочной записи в нашей зоне запись клиента имя подтверждает, но адрес не готов, и это видно
    reset_limit(db)
    dns.a = []
    v = web.post("/api/blog/check", headers=H).json()
    assert v["dns"]["status"] == "problem" and v["dns"]["problems"] == ["cname_target_missing"]
    assert v["ownership"]["verified"] is True  # подтверждение владения повторно не оценивается


def test_cname_to_another_clients_token_does_not_verify(web, db, gw, dns):
    """Чужой аккаунт с тем же именем: запись указывает на токен другого клиента, подтверждения нет."""
    ready(web)
    other = second_client(gw, db, url="example.ru")
    assert other.put("/api/blog", json={"host": HOST}, headers=H).status_code == 200
    assert put(web).status_code == 200
    foreign = d.cname_target(other.get("/api/blog").json()["records"]["txt"]["value"].split("=", 1)[1])
    assert foreign != d.cname_target(token_of(web))
    dns.cname_to = foreign
    v = web.post("/api/blog/check", headers=H).json()
    assert v["state"] == "unverified" and v["ownership"]["verified"] is False
    assert "cname_present" in v["dns"]["problems"]
    assert row(db).verified_at is None


def test_abandoned_cname_of_previous_client_gives_nothing_to_next_client(web, db, gw, dns):
    """Клиент выключил блог и оставил запись; новый клиент того же имени получает свой токен и не подтверждается."""
    ready(web)
    put(web)
    old = d.cname_target(token_of(web))
    dns.cname_to = old
    assert web.post("/api/blog/check", headers=H).json()["state"] == "ready"
    assert web.delete("/api/blog", headers=H).json()["state"] == "disabled"  # имя освобождено, запись осталась
    other = second_client(gw, db, url="example.ru")
    assert other.put("/api/blog", json={"host": HOST}, headers=H).status_code == 200
    v = other.post("/api/blog/check", headers=H).json()
    assert v["state"] == "unverified" and v["ownership"]["verified"] is False
    assert db.scalars(select(ClientBlog).where(ClientBlog.verified_at.is_not(None))).all() == []
    # прежний клиент возвращается: повторное включение выдает новый токен, оставленная запись больше не доказательство
    assert put(web).status_code == 200
    assert d.cname_target(token_of(web)) != old
    reset_limit(db)
    assert web.post("/api/blog/check", headers=H).json()["state"] == "unverified"
    dns.cname_to = d.cname_target(token_of(web))
    reset_limit(db)
    assert web.post("/api/blog/check", headers=H).json()["state"] == "ready"


def test_new_host_gets_new_token_and_old_cname_stops_working(web, db, gw, dns):
    ready(web)
    put(web)
    old = d.cname_target(token_of(web))
    put(web, "news")  # смена имени: новая пара «клиент, имя», новый токен
    assert d.cname_target(token_of(web)) != old
    dns.cname_to = old
    assert web.post("/api/blog/check", headers=H).json()["ownership"]["verified"] is False


def test_verify_method_follows_the_record_that_proved_it_and_resets(web, db, gw, dns):
    ready(web)
    put(web)
    dns.txt = [txt_of(web)]
    v = web.post("/api/blog/check", headers=H).json()
    assert v["ownership"]["method"] == "txt" and row(db).verify_method == "txt"
    assert web.delete("/api/blog", headers=H).json()["ownership"] == {"verified": False, "verified_at": None, "method": None}
    assert row(db).verify_method is None
    put(web)
    dns.txt, dns.cname_to = None, d.cname_target(token_of(web))
    reset_limit(db)
    assert web.post("/api/blog/check", headers=H).json()["ownership"]["method"] == "cname"
    put(web, "news")  # смена имени снимает подтверждение вместе с путем
    assert row(db).verify_method is None and row(db).verified_at is None


def test_verify_method_check_constraint(db):
    from sqlalchemy.exc import IntegrityError

    c = Client(id=uuid.uuid4(), name="c", slug="cm")
    db.add(c)
    db.flush()
    db.add(ClientBlog(client_id=c.id, host=HOST, verify_token="a" * 32, verify_method="dns"))
    with pytest.raises(IntegrityError):
        db.flush()
    db.rollback()


def test_check_result_is_not_written_if_host_changed_during_dns_queries(web, db, gw, dns):
    """Гонка: пока идут запросы DNS, клиент меняет имя (новый токен). Доказательство для старого имени не подтверждает новое."""
    from sqlalchemy.orm import Session

    ready(web)
    put(web)
    old_token = token_of(web)
    blog = row(db)

    class Racing(FakeResolver):
        def lookup(self, name, rtype):
            if not getattr(self, "raced", False):
                self.raced = True
                with Session(bind=db.get_bind()) as other:  # второй запрос того же клиента: новое имя, новый токен
                    other.execute(text("UPDATE client_blog SET host = 'news.example.ru', verify_token = :t, "
                                       "verified_at = NULL"), {"t": "9" * 32})
                    other.commit()
            return super().lookup(name, rtype)

    resolver = Racing(cname_to=d.cname_target(old_token))
    b.run_check(db, blog, resolver, None, now())
    db.commit()
    after = row(db)
    assert after.host == "news.example.ru" and after.verified_at is None and after.verify_method is None
    # выключили блог во время проверки: тоже ничего не подтверждается
    after.verify_token, after.host = old_token, HOST
    db.commit()

    class Disabling(FakeResolver):
        def lookup(self, name, rtype):
            if not getattr(self, "raced", False):
                self.raced = True
                with Session(bind=db.get_bind()) as other:
                    other.execute(text("UPDATE client_blog SET enabled = false"))
                    other.commit()
            return super().lookup(name, rtype)

    b.run_check(db, row(db), Disabling(cname_to=d.cname_target(old_token)), None, now())
    db.commit()
    assert row(db).verified_at is None


def test_reenable_after_disable_issues_new_token(web, db, gw, dns):
    ready(web)
    put(web)
    first = token_of(web)
    web.delete("/api/blog", headers=H)
    put(web)
    assert token_of(web) != first
    second = token_of(web)
    put(web, description="x")  # обычная правка включенного блога токен не меняет
    assert token_of(web) == second


def test_export_refused_while_publisher_hold_or_restored_db(db, capsys):
    """Issue #622 (A12-03): выгрузка из восстановленной базы сняла бы блоги, вышедшие после копии, еще до решения
    человека. При запрете публикатора, смене опознания базы или пропавшей строке запрета выгрузки нет (код 4, stdout пуст),
    доставка ничего не меняет."""
    from echo_api.publishing import restore_guard as rg

    make_ready_blog(db)
    assert len(b.export_all(db)["items"]) == 1
    rg.hold(db, now(), window_from=now() - timedelta(hours=1))
    db.commit()
    with pytest.raises(b.ExportBlocked, match="restore_hold"):
        b.export_all(db)
    capsys.readouterr()
    assert b.main(["export-all"]) == 4 and b.main(["export", "kuhni"]) == 4 and b.main(["articles", "kuhni"]) == 4
    out = capsys.readouterr()
    assert out.out == "" and "запрет публикатора" in out.err

    db.execute(text("UPDATE publisher_guard SET hold_since = NULL, db_identity = 'copy-of-another-db:1'"))
    db.commit()
    with pytest.raises(b.ExportBlocked, match="db_identity_changed"):
        b.export_all(db)  # публикатор еще не запускался (таймер выключен), запрет не включен, а база уже другая
    db.execute(text("DELETE FROM publisher_guard"))
    db.commit()
    with pytest.raises(b.ExportBlocked, match="guard_missing"):
        b.export_all(db)
    assert b.main(["export-all"]) == 4
    from conftest import GUARD_ROW

    db.execute(text(GUARD_ROW))
    db.commit()
    assert b.main(["export-all"]) == 0 and len(b.export_all(db)["items"]) == 1


# ---------- проверка без кнопки (Issue #499) ----------


def test_sweep_points():
    from echo_api import blog_sweep as s

    t0 = now()
    m = lambda n: t0 + timedelta(minutes=n)  # noqa: E731
    assert not s.is_due(t0, None, m(4))
    assert s.is_due(t0, None, m(5))
    assert not s.is_due(t0, m(5), m(19))  # после первой точки ждем вторую
    assert s.is_due(t0, m(5), m(20))
    assert s.is_due(t0, m(20), m(80))
    assert not s.is_due(t0, m(80), m(439))
    assert s.is_due(t0, m(80), m(440))  # дальше раз в 6 часов
    assert s.is_due(t0, m(2520), m(2880))  # последняя точка на 48 часах
    assert not s.is_due(t0, m(2880), m(2890))
    # после 48 часов с запасом раз в сутки: запись часто добавляют позже
    assert s.is_due(t0, None, m(2941)) and s.is_due(None, None, t0)
    assert not s.is_due(t0, m(2880), m(2880 + 1439)) and s.is_due(t0, m(2880), m(2880 + 1440))
    assert not s.is_due(None, t0, m(1439)) and s.is_due(None, t0, m(1440))


def test_sweep_verifies_without_button(web, db, dns):
    from echo_api import blog_sweep as s

    ready(web)
    assert put(web).status_code == 200
    dns.txt = [txt_of(web)]
    assert s.sweep_once(resolver=dns) == 0 and dns.asked == []  # пяти минут не прошло
    later = now() + timedelta(minutes=6)
    assert s.sweep_once(resolver=dns, now=later) == 1
    assert row(db).verified_at is not None and row(db).dns_status == "ok"
    log = db.scalar(select(AuditLog).where(AuditLog.action == "blog_verified"))
    assert log.actor_user_id is None and log.actor_role == "system"
    reset_limit(db)
    assert s.sweep_once(resolver=dns, now=later + timedelta(hours=1)) == 0  # подтвержден и в порядке


def test_sweep_skips_path_disabled_and_silent_dns(web, db, dns):
    from echo_api import blog_sweep as s

    ready(web)
    assert put(web).status_code == 200
    later = now() + timedelta(minutes=6)
    dns.down = True
    assert s.sweep_once(resolver=dns, now=later) == 1
    assert row(db).verified_at is None and row(db).dns_status is None  # нет ответа это «нет данных»
    reset_limit(db)
    db.execute(text("UPDATE site SET blog_place = 'path', blog_url = 'https://example.ru/blog'"))
    db.commit()
    assert s.due(db, later) == []
    db.execute(text("UPDATE site SET blog_place = NULL, blog_url = NULL"))
    db.commit()
    assert len(s.due(db, later)) == 1
    assert web.delete("/api/blog", headers=H).status_code == 200
    assert s.due(db, later) == []


def test_verified_blog_gets_one_digest_line(web, db, dns):
    from echo_api import blog_sweep as s
    from echo_api.notify import digest

    ready(web)
    assert put(web).status_code == 200
    dns.txt = [txt_of(web)]
    assert s.sweep_once(resolver=dns, now=now() + timedelta(minutes=6)) == 1
    client_id, at = row(db).client_id, row(db).verified_at
    lines = digest.collect(db, client_id, ["connections"], at - timedelta(hours=1), at + timedelta(hours=2))
    assert lines == ["Адрес блога подтвержден: %s. Статьи будут выходить там" % HOST]
    later = at + timedelta(hours=2)
    assert digest.collect(db, client_id, ["connections"], later, later + timedelta(days=1)) == []
    assert digest.collect(db, client_id, ["published"], at - timedelta(hours=1), later) == []
    # не работающий блог выход не обещает: запись ведет не к нам или выбран раздел сайта
    window = ["connections"], at - timedelta(hours=1), at + timedelta(hours=2)
    for change in ("UPDATE client_blog SET dns_status = 'problem'",
                   "UPDATE client_blog SET dns_status = 'ok', enabled = false",
                   "UPDATE client_blog SET enabled = true; "
                   "UPDATE site SET blog_place = 'path', blog_url = 'https://example.ru/blog'",
                   "UPDATE site SET blog_place = NULL, blog_url = NULL, url = 'https://other.ru'",
                   "UPDATE site SET url = 'https://example.ru', tilda_project_id = '1', "
                   "tilda_feed_url = 'https://feed.example.ru/?projectid=1'"):
        for statement in change.split("; "):
            db.execute(text(statement))
        db.commit()
        assert digest.collect(db, client_id, *window) == [], change


def test_sweep_restarts_after_host_change_and_retries_address_problems(web, db, dns):
    from echo_api import blog_sweep as s

    ready(web)
    assert put(web).status_code == 200
    db.execute(text("UPDATE audit_log SET created_at = created_at - interval '3 days'"))
    db.commit()
    db.execute(text("UPDATE client_blog SET dns_checked_at = now()"))
    db.commit()
    assert s.due(db, now() + timedelta(minutes=6)) == []  # записи выданы давно, сегодня уже проверяли
    assert len(s.due(db, now() + timedelta(hours=25))) == 1  # но раз в сутки проверяем и дальше
    assert put(web, "news").status_code == 200  # новое имя: отсчет заново
    later = now() + timedelta(minutes=6)
    assert len(s.due(db, later)) == 1
    db.execute(text("UPDATE client_blog SET verified_at = now(), dns_status = 'problem'"))
    db.commit()
    assert len(s.due(db, later)) == 1  # владение есть, а адрес не в порядке: проверяем дальше


def test_no_digest_promise_when_wordpress_publishes(web, db, dns):
    from echo_api import wp_credentials
    from echo_api.notify import digest

    ready(web)
    assert put(web).status_code == 200
    dns.txt = [txt_of(web)]
    assert web.post("/api/blog/check", headers=H).status_code == 200
    client_id, at = row(db).client_id, row(db).verified_at
    window = ["connections"], at - timedelta(hours=1), at + timedelta(hours=2)
    db.execute(text("UPDATE site SET engine = 'wordpress'"))
    db.commit()
    assert len(digest.collect(db, client_id, *window)) == 1  # доступа WordPress нет: публикатор берет блог
    wp_credentials.save(db, client_id, None, "https://example.ru", "echo-ai", "abcd efgh ijkl mnop",
                        wp_credentials.CheckResult(None))
    assert digest.collect(db, client_id, *window) == []


def test_sweep_skips_held_client(web, db, dns):
    from echo_api import blog_sweep as s

    ready(web)
    assert put(web).status_code == 200
    later = now() + timedelta(minutes=6)
    assert len(s.due(db, later)) == 1
    db.execute(text("UPDATE client SET status = 'suspended'"))
    db.commit()
    assert s.due(db, later) == []


# ---------- очередность проверок и старый экран (решение 1429) ----------


@pytest.mark.parametrize("late_ok", [True, False])
def test_older_check_does_not_override_the_newer_answer(web, db, gw, late_ok):
    """Проверка длиннее предела частоты: вторая началась позже и уже ответила. Итог ставит она, а не поздний первый ответ."""
    from sqlalchemy.orm import Session

    ready(web)
    put(web)
    good, bad = [txt_of(web)], []
    seen = {}

    class Slow(FakeResolver):
        def lookup(self, name, rtype):
            if not seen:
                with Session(bind=db.get_bind()) as other:  # второе окно: предел частоты прошел, запись уже другая
                    seen["later"] = True
                    other.execute(text("UPDATE client_blog SET dns_checked_at = dns_checked_at - interval '11 seconds'"))
                    other.commit()
                    blog = b.get(other, row(other).client_id)
                    started = b.allow_check(other, blog)
                    b.run_check(other, blog, FakeResolver(txt=bad if late_ok else good, a=() if late_ok else (IP,)),
                                None, started)
                    other.commit()
            return super().lookup(name, rtype)

    slow = Slow(txt=good if late_ok else bad, a=(IP,) if late_ok else ())
    app.dependency_overrides[b.get_resolver] = lambda: slow
    try:
        v = web.post("/api/blog/check", headers=H).json()
    finally:
        app.dependency_overrides.pop(b.get_resolver, None)
    assert v["state"] == ("unverified" if late_ok else "ready")
    assert v["dns"]["status"] == ("problem" if late_ok else "ok")
    again = web.get("/api/blog").json()
    assert (again["state"], again["dns"]["status"]) == (v["state"], v["dns"]["status"])


def _version(web):
    return web.get("/api/blog").json()["version"]


def _no_blog_change(web, before, resp):
    assert (resp.status_code, resp.json()) == (409, {"error": "blog_changed"})
    assert web.get("/api/blog").json() == before


def test_disable_from_old_screen_keeps_the_other_verified_blog(web, db, gw, dns):
    ready(web)
    put(web)
    old = _version(web)
    put(web, "news")
    dns.txt = [txt_of(web)]
    assert web.post("/api/blog/check", headers=H).json()["state"] == "ready"
    before = web.get("/api/blog").json()
    _no_blog_change(web, before, web.delete("/api/blog", params={"version": old}, headers=H))
    # спросили про неподтвержденный блог, а он уже работает
    _no_blog_change(web, before, web.delete("/api/blog", params={"version": before["version"], "verified": False}, headers=H))
    now_seen = {"version": before["version"], "verified": True}
    assert web.delete("/api/blog", params=now_seen, headers=H).json()["state"] == "disabled"
    # ответ потерялся, человек нажал еще раз: блог уже выключен, это не отказ
    assert web.delete("/api/blog", params=now_seen, headers=H).json()["state"] == "disabled"


def test_save_from_old_form_returns_neither_old_name_nor_disabled_blog(web, db, gw, dns):
    ready(web)
    assert _version(web) == "none"
    v = put(web, description="было", version="none").json()
    dns.txt = [txt_of(web)]
    checked = web.post("/api/blog/check", headers=H).json()
    assert checked["state"] == "ready" and checked["version"] == v["version"]  # подтверждение форму не устаревает
    put(web, "news")
    before = web.get("/api/blog").json()
    _no_blog_change(web, before, put(web, description="стало", version=v["version"]))
    web.delete("/api/blog", headers=H)
    off = web.get("/api/blog").json()
    _no_blog_change(web, off, put(web, "news", description="стало", version=before["version"]))
    # A -> B -> A: имя прежнее, но это новая заявка
    put(web)
    _no_blog_change(web, web.get("/api/blog").json(), put(web, description="стало", version=v["version"]))
    fresh = put(web, description="стало", version=_version(web))
    assert fresh.status_code == 200 and fresh.json()["description"] == "стало"


def test_repeated_save_after_lost_answer_is_not_a_conflict(web, db, gw, dns):
    ready(web)
    body = {"description": "стало", "metrika_id": 12345, "indexable": False, "version": put(web).json()["version"]}
    first = put(web, **body)
    again = put(web, **body)
    assert first.status_code == again.status_code == 200 and again.json() == first.json()
    web.delete("/api/blog", headers=H)
    assert put(web, **body).status_code == 409  # с тех пор выключили: повтор его не включает


def test_refused_connect_does_not_change_the_place_answer(web, db, gw, dns):
    """«Подключить блог» со старого экрана: ответ «на поддомене» пишется вместе с блогом, при отказе не пишется и он."""
    ready(web)
    put(web)
    r = put(web, "news", place="subdomain", version="none")
    assert r.status_code == 409
    assert db.scalar(select(Site.blog_place).execution_options(populate_existing=True)) is None


@pytest.mark.parametrize("field,value", [("description", "x"), ("metrika_id", 12345), ("indexable", False),
                                         ("enabled", False), ("host", "news.example.ru"), ("verify_token", "b" * 32)])
def test_version_changes_with_every_setting(field, value):
    blog = ClientBlog(host=HOST, enabled=True, verify_token="a" * 32, description="", metrika_id=None, indexable=True)
    old = b.version(blog)
    setattr(blog, field, value)
    assert b.version(blog) != old


# ---- смена имени или сайта при вышедших статьях (Issue #638, A12-07) ----


@pytest.fixture
def running(web, db, dns):
    """Работающий блог blog.example.ru с одной вышедшей статьей."""
    from test_publisher import new_article, pub

    from echo_api.publishing.channels import blog_target

    ready(web)
    assert put(web).status_code == 200
    blog = row(db)
    blog.verified_at = now()
    db.execute(text("UPDATE client SET slug = 'example' WHERE id = :c"), {"c": blog.client_id})
    db.commit()
    p = pub(db, new_article(db, blog.client_id))
    p.status, p.mode, p.target = "published", "auto", blog_target(HOST)
    db.commit()
    assert set(b.export(db, "example")[0]["approved"]) == {"kak-vybrat"}
    return web


def site(web, url):
    return web.put("/api/site", json={"url": url, "engine": "tilda"}, headers=H)


def test_blog_with_pages_is_not_dropped_by_new_name_or_site(running, db):
    web = running
    for r in (put(web, "journal"), site(web, "drugoj.ru")):
        assert (r.status_code, r.json()) == (409, {"error": "blog_has_pages"})
    db.expire_all()
    assert row(db).host == HOST and row(db).verified_at is not None
    assert db.scalar(select(Site.url)) == "https://example.ru"
    assert put(web, description="Новое описание").status_code == 200  # то же имя: остальные настройки меняются
    assert site(web, "https://www.example.ru/").status_code == 200  # тот же домен: блог подходит
    assert web.delete("/api/blog", headers=H).status_code == 200  # явное выключение: человек решил сам
    r = site(web, "drugoj.ru")
    assert r.status_code == 200, r.text
    log = db.scalars(select(AuditLog).where(AuditLog.action == "site.moved")).all()
    assert len(log) == 1 and log[0].detail == {} and log[0].object_id == str(db.scalar(select(Site.id)))


def test_blog_without_pages_or_ownership_changes_freely(running, db):
    web = running
    db.execute(text("UPDATE publication SET status = 'pending'"))
    db.commit()
    assert put(web, "journal").status_code == 200  # ничего не вышло
    db.execute(text("UPDATE publication SET status = 'published', target = 'blog:journal.example.ru'"))
    db.commit()
    assert row(db).verified_at is None  # новое имя владение теряет: блог не стоит
    db.execute(text("UPDATE client_blog SET verified_at = now(), enabled = false"))
    db.commit()  # выключенный блог выключить нельзя, отказ был бы тупиком
    assert put(web, "blog").status_code == 200 and site(web, "drugoj.ru").status_code == 200


@pytest.mark.parametrize("action", ["delete", "put", "check"])
def test_blog_change_and_new_site_do_not_deadlock(web, db, dns, monkeypatch, action):
    """Смена сайта держит клиента и ждет блог; запись блога не должна ждать клиента, уже держа блог."""
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    from test_service_default import waiting_for_lock

    ready(web)
    assert put(web).status_code == 200
    dns.txt = [txt_of(web)]
    reset_limit(db)
    if action == "put":  # выключенный блог включают снова: в журнал пишется blog_enabled
        assert web.delete("/api/blog", headers=H).status_code == 200
    reached, go = Event(), Event()
    real = b._log

    def paused(*args):
        reached.set()
        assert go.wait(20)
        real(*args)

    monkeypatch.setattr(b, "_log", paused)
    call = {"delete": lambda: web.delete("/api/blog", headers=H), "put": lambda: put(web),
            "check": lambda: web.post("/api/blog/check", headers=H)}[action]
    with ThreadPoolExecutor(2) as pool:
        first = pool.submit(call)
        try:
            assert reached.wait(20)
            second = pool.submit(site, web, "drugoj.ru")
            waiting_for_lock(db)
        finally:
            go.set()
        assert (first.result(20).status_code, second.result(20).status_code) == (200, 200)


# ---- блог живет сам (Issue #499) ----


def add_yandex(db, cid):
    user = AppUser(id=uuid.uuid4(), email=f"{uuid.uuid4().hex}@example.com", display_name="Сотрудник")
    db.add(user)
    db.flush()
    db.add(Connection(client_id=cid, provider="yandex", created_by=user.id, provider_uid="1", scopes="",
                      status="active"))
    db.commit()


@pytest.mark.parametrize("host_id,uin,code", [
    ("https:kuhni.ru:443", "abc123def", "abc123def"),
    ("https:drugoy.ru:443", "abc123def", ""),           # код получен для другого сайта Вебмастера
    ("https:kuhni.ru:443", '"><script>', ""),
    (None, None, ""),
])
def test_export_carries_webmaster_code_of_this_site_only(db, host_id, uin, code):
    cid = make_ready_blog(db)
    site = db.scalar(select(Site).where(Site.client_id == cid))
    site.webmaster_host_id, site.wm_uin = host_id, uin
    add_yandex(db, cid)
    assert b.export(db, "kuhni")[0]["yandex_verification"] == code


def test_disconnected_yandex_code_is_not_placed_on_the_blog(db):
    cid = make_ready_blog(db)
    site = db.scalar(select(Site).where(Site.client_id == cid))
    site.webmaster_host_id, site.wm_uin = "https:kuhni.ru:443", "abc123def"
    db.commit()
    assert b.export(db, "kuhni")[0]["yandex_verification"] == ""  # подключения Яндекса нет
    add_yandex(db, cid)
    assert b.export(db, "kuhni")[0]["yandex_verification"] == "abc123def"
    db.execute(update(Connection).where(Connection.client_id == cid).values(status="revoked"))
    db.commit()
    assert b.export(db, "kuhni")[0]["yandex_verification"] == ""


def backdate_records(db, hours):
    db.execute(update(AuditLog).where(AuditLog.action.in_(b.RECORD_ISSUED))
               .values(created_at=now() - timedelta(hours=hours)))
    db.commit()


def asked_rows(db):
    return db.scalar(select(func.count()).select_from(AuditLog).where(AuditLog.action == "blog_record_added"))


def test_record_missing_for_two_days_is_named_and_button_restarts_checks(web, db, gw, dns):
    ready(web)
    put(web)
    dns.a = []
    assert web.get("/api/blog").json()["record_overdue"] is False  # еще не проверяли: нет данных
    assert web.post("/api/blog/check?pressed=true", headers=H).json()["record_overdue"] is False  # только выдали
    assert asked_rows(db) == 0  # отсчет начат выдачей записей меньше получаса назад
    backdate_records(db, 47)
    assert web.get("/api/blog").json()["record_overdue"] is False
    backdate_records(db, 49)
    assert web.get("/api/blog").json()["record_overdue"] is True
    reset_limit(db)
    web.post("/api/blog/check", headers=H)  # автопроверка экрана отсчет не начинает
    assert asked_rows(db) == 0
    reset_limit(db)
    assert web.post("/api/blog/check?pressed=true", headers=H).json()["record_overdue"] is True
    assert asked_rows(db) == 1  # служба снова проверяет сама, а подсказка остается
    reset_limit(db)
    dns.a, dns.txt = [IP], [txt_of(web)]
    done = web.post("/api/blog/check?pressed=true", headers=H).json()
    assert done["state"] == "ready" and done["record_overdue"] is False and done["opens_https"] is False


def test_record_overdue_counts_only_this_clients_records(web, db, gw, dns):
    """Давняя выдача записей другому клиенту подсказку этому не включает."""
    ready(web)
    put(web)
    dns.a = []
    web.post("/api/blog/check?pressed=true", headers=H)
    other = make_ready_blog(db, "okna", "blog.okna.ru", "okna.ru")
    db.add(AuditLog(client_id=other, actor_role="client", action=b.RECORD_ISSUED[0],
                    created_at=now() - timedelta(hours=49)))
    db.commit()
    assert web.get("/api/blog").json()["record_overdue"] is False


def test_opens_https_only_for_this_client_and_blog_address(db):
    from test_publisher import new_article

    from echo_api.models import Publication
    from echo_api.publishing.publisher import blog_target, fit_target

    mine = make_ready_blog(db)
    other = make_ready_blog(db, "okna", "blog.okna.ru", "okna.ru")

    def publish(client_id, slug, host):
        article = new_article(db, client_id, slug=slug)
        db.execute(update(Publication).where(Publication.article_id == article, Publication.channel == "site")
                   .values(status="published", mode="auto", target=fit_target(blog_target(host)), published_at=now()))
        db.commit()

    publish(other, "chuzhaya", "blog.kuhni.ru")  # чужая проверка того же адреса
    publish(mine, "prezhniy-adres", "old.kuhni.ru")  # своя, но прежнего адреса блога
    blog_row = db.scalar(select(ClientBlog).where(ClientBlog.client_id == mine))
    assert b.opens(db, blog_row) is False
    publish(mine, "eta", "blog.kuhni.ru")
    assert b.opens(db, blog_row) is True


def test_opens_https_only_after_live_page_of_current_confirmation(db):
    from helpers import seal_baseline
    from test_publisher import FakeClock, Source, new_article, publisher

    from echo_api.models import Publication
    from echo_api.publishing.channels import BlogChannel

    cid = make_ready_blog(db)
    seal_baseline(db, cid)
    new_article(db, cid, publish_after=now() - timedelta(days=1))
    publisher(Source(site=BlogChannel("blog.kuhni.ru")), FakeClock(now())).run_once()
    site = db.scalar(select(Site).where(Site.client_id == cid))
    assert b.card(db, row(db), site)["opens_https"] is False  # передана в блог, страницу еще не открывали
    db.execute(update(Publication).values(status="published", published_at=now()))
    db.commit()
    assert b.card(db, row(db), site)["opens_https"] is True
    row(db).verified_at = now() + timedelta(minutes=1)  # домен подтвержден заново: прежняя проверка не в счет
    db.commit()
    assert b.card(db, row(db), site)["opens_https"] is False


def test_sweep_limits_attempts_to_ten_even_if_one_blog_fails(db, dns, monkeypatch):
    """Сбой первой проверки не прерывает проход, одиннадцатый сайт ждет своей очереди (#499)."""
    from echo_api import blog_sweep as sweep

    at = now()
    clients = []
    for i in range(11):
        client = Client(name=f"Проект {i}", slug=f"project-{i}")
        db.add(client)
        db.flush()
        clients.append(client.id)
        db.add(Site(client_id=client.id, url=f"https://project{i}.example"))
        db.add(ClientBlog(client_id=client.id, host=f"blog.project{i}.example", enabled=True,
                          verify_token=uuid.uuid4().hex, description="", dns_checked_at=at - timedelta(days=12 - i)))
    db.commit()
    asked = []

    def check(session, cid, actor, resolver, blog_row, site):
        asked.append(cid)
        if cid == clients[0]:
            raise RuntimeError("сбой проверки")
        return {"ran": True}

    monkeypatch.setattr(sweep.publish_connection, "check_blog", check)
    assert sweep.sweep_once(resolver=dns, now=at) == 9
    assert asked == clients[:10]
