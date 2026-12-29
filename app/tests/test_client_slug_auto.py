"""Читаемый slug клиента из адреса сайта без ручного переименования (решение 825, docs/CLIENT-PIPELINE.md, З1)."""
import threading
import time

import pytest
from fastapi.testclient import TestClient
from helpers import ORIGIN, sign_in
from notify_support import make_article
from sqlalchemy import select, text
from sqlalchemy.exc import OperationalError

from echo_api import brief as brief_mod
from echo_api import client_slug
from echo_api import yandex_oauth as y
from echo_api.database import session_factory
from echo_api.main import app
from echo_api.models import AuditLog, BriefExport, Client, ClientBlog, PlatformAuditLog, Site

H = {"Origin": ORIGIN}


def slug_of(db, cid):
    db.expire_all()
    return db.scalar(select(Client.slug).where(Client.id == cid))


def client_id(web):
    return web.get("/api/me").json()["client"]["id"]


def save_site(web, url):
    r = web.put("/api/site", json={"url": url, "engine": "wordpress"}, headers=H)
    assert r.status_code == 200, r.text
    return r


def second_client(gw, code="code-3", login="petr"):
    gw.info = y.YandexUser("4004", login, "Петр")
    other = TestClient(app, follow_redirects=False)
    sign_in(other, code)
    return other


def auto_log(db, cid):
    db.expire_all()
    return [(r.actor_role, r.detail) for r in db.scalars(select(PlatformAuditLog).where(
        PlatformAuditLog.action == "client.slug", PlatformAuditLog.object_id == str(cid)))]


@pytest.mark.parametrize("url, base", [
    ("https://lida-ai.ru", "lida-ai"),
    ("https://www.lida-ai.ru/", "lida-ai"),
    ("http://LIDA-AI.RU:8080/x?y=1", "lida-ai"),
    ("https://blog.firma.ru", "blog-firma"),
    ("https://shop.example.co.uk", "shop-example"),
    ("https://firma.msk.ru", "firma"),
    ("https://xn--80aswg.xn--p1ai", "sayt"),  # сайт.рф
    ("https://мебель-плюс.рф", "mebel-plyus"),
    ("https://ya.ru", "ya-site"),
    ("https://müller.de", "muller"),  # Issue #832: раньше m-ller
    ("https://xn--mller-kva.de", "muller"),
    ("https://straße-café.de", "strasse-cafe"),
    ("https://київ.укр", "kiyiv"),
    ("https://ґанок-є-мрія.укр", "ganok-ye-mriya"),
    ("https://łódź.pl", "lodz"),
    ("https://ќуќа.мк", "kuka"),
    ("https://мiнск-воўк.бел", "minsk-vouk"),
    ("https://smørrebrød-æøå.dk", "smorrebrod-aeoa"),
    ("https://œuvre-đorđe-ðþ.fr", "oeuvre-dorde-dth"),
    ("https://ırmak.com.tr", "irmak"),
    ("https://чайёж.рф", "chayezh"),  # й и ё по таблице, а не «и» и «е» без знака
    ("https://" + "a" * 60 + ".ru", "a" * 28),
    ("https://a--b.ru", "a-b"),
    ("https://127.0.0.1", None),
    ("https://[::1]/", None),
    ("", None),
    (None, None),
    ("https://xn--zz.ru", None),  # неверный punycode: имени нет
    ("https://localhost", "localhost"),
])
def test_base_from_url(url, base):
    assert client_slug.base_from_url(url) == base


def test_every_base_passes_format():
    for url in ("https://a.ru", "https://ab.ru", "https://" + "x-" * 30 + "y.ru", "https://9.ru", "https://-a-.ru"):
        base = client_slug.base_from_url(url)
        if base is not None:
            for cand in client_slug.candidates(base):
                client_slug.check_format(cand)


def test_new_client_gets_slug_from_site_on_first_save(web, db, gw, monkeypatch):
    sign_in(web)
    cid = client_id(web)
    assert slug_of(db, cid).startswith("c-")
    save_site(web, "https://lida-ai.ru")
    assert slug_of(db, cid) == "lida-ai"
    assert web.get("/api/me").json()["client"]["slug"] == "lida-ai"
    [(role, detail)] = auto_log(db, cid)
    assert role == "system" and detail["new"] == "lida-ai" and detail["source"] == "auto"
    assert detail["old"].startswith("c-")
    # журнал клиента не получает служебного переименования
    assert db.scalar(select(AuditLog.id).where(AuditLog.action == "slug_renamed")) is None
    # читаемый slug дальше не меняется сменой адреса: только случайный заменяется
    save_site(web, "https://other-site.ru")
    assert slug_of(db, cid) == "lida-ai" and len(auto_log(db, cid)) == 1


def test_taken_name_gets_number_and_never_another_clients_folder(web, db, gw, monkeypatch):
    sign_in(web)
    save_site(web, "https://shop.ru")
    first = client_id(web)
    petr = second_client(gw)
    save_site(petr, "https://www.shop.ru")
    assert slug_of(db, first) == "shop"
    assert slug_of(db, client_id(petr)) == "shop-2"


def test_name_used_before_by_other_client_is_skipped(web, db, gw, monkeypatch):
    """Имя, которое раньше носил другой клиент (журнал client.slug), не берется: его файлы могли остаться в content/."""
    sign_in(web)
    save_site(web, "https://shop.ru")
    first = client_id(web)
    db.execute(text("UPDATE client SET slug = 'shop-old' WHERE id = :i"), {"i": first})
    db.add(PlatformAuditLog(actor_user_id=None, actor_role="system", action="client.slug", object_id=str(first),
                            detail={"old": "shop", "new": "shop-old"}))
    db.commit()
    petr = second_client(gw)
    save_site(petr, "https://shop.ru")
    assert slug_of(db, client_id(petr)) == "shop-2"


@pytest.mark.parametrize("url, expected", [("https://echo-ai.tech", "echo-ai-2"), ("https://api.ru", "api-2"),
                                           ("https://admin.ru", "admin-2")])
def test_reserved_and_public_names_are_skipped(web, db, gw, monkeypatch, url, expected):
    assert "echo-ai" in brief_mod.PUBLIC_REPO_CLIENTS
    sign_in(web)
    save_site(web, url)
    assert slug_of(db, client_id(web)) == expected


def test_all_candidates_taken_keeps_random_and_site_saves(web, db, gw, monkeypatch):
    for n in ["shop"] + ["shop-%d" % i for i in range(2, client_slug.SUFFIX_MAX + 1)]:
        db.add(Client(name=n, slug=n))
    db.commit()
    sign_in(web)
    cid = client_id(web)
    save_site(web, "https://shop.ru")
    assert slug_of(db, cid).startswith("c-") and auto_log(db, cid) == []


@pytest.mark.parametrize("bind", ["article", "blog", "brief_export"])
def test_bound_random_slug_is_not_changed(web, db, gw, monkeypatch, bind):
    """К случайному slug уже привязаны файлы: автоматически, как и вручную, не меняется."""
    sign_in(web)
    cid = client_id(web)
    old = slug_of(db, cid)
    c = db.get(Client, cid)
    if bind == "article":
        make_article(db, c, status="rejected")
    elif bind == "blog":
        db.add(ClientBlog(client_id=c.id, host="blog.example.ru", verify_token="a" * 32))
    else:
        db.add(BriefExport(client_id=c.id, client_ref=str(c.id), sha="0" * 64, schema_version=1, fields=[],
                           recipient="ech-content", path=f"content/{old}/brief-public.md"))
    db.commit()
    save_site(web, "https://shop.ru")
    assert slug_of(db, cid) == old


def test_project_with_site_gets_slug(web, db, gw, monkeypatch):
    sign_in(web)
    r = web.post("/api/projects", json={"name": "Лида", "site_url": "lida-ai.ru"}, headers=H)
    assert r.status_code == 201, r.text
    body = r.json()
    assert slug_of(db, body["id"]) == "lida-ai"


def test_auto_assign_on_unknown_client_and_readable_slug_is_noop(db):
    import uuid
    assert client_slug.auto_assign(db, uuid.uuid4(), "https://x.ru") is None
    c = Client(name="Есть", slug="est")
    db.add(c)
    db.commit()
    assert client_slug.auto_assign(db, c.id, "https://other.ru") is None
    assert slug_of(db, c.id) == "est"


def test_name_given_then_lost_is_not_reused(web, db, gw, monkeypatch):
    """Приемка 825 С1: имя, которое клиент получил (поле new журнала) и потерял без переименования, не выдается."""
    sign_in(web)
    save_site(web, "https://shop.ru")
    first = client_id(web)
    db.execute(text("UPDATE client SET slug = 'deleted-00000001' WHERE id = :i"), {"i": first})
    db.commit()
    petr = second_client(gw)
    save_site(petr, "https://shop.ru")
    assert slug_of(db, client_id(petr)) == "shop-2"


def test_released_name_of_deleted_client_is_not_reused(web, db, gw, monkeypatch):
    """Приемка 825 С1: исполнение удаления оставляет только sha256 имени (client.slug_released); имя не выдается."""
    db.add(PlatformAuditLog(actor_user_id=None, actor_role="system", action=client_slug.RELEASED, object_id="",
                            detail={"sha": client_slug.released_sha("shop")}))
    db.commit()
    sign_in(web)
    save_site(web, "https://shop.ru")
    assert slug_of(db, client_id(web)) == "shop-2"


def test_stub_prefix_is_reserved(web, db, gw, monkeypatch):
    """Заглушка удаленного клиента deleted-... не достается живому клиенту (приемка 825 Ж5)."""
    with pytest.raises(client_slug.SlugError):
        client_slug.check_format("deleted-1a2b3c4d")
    sign_in(web)
    save_site(web, "https://deleted-1a2b3c4d.ru")
    assert slug_of(db, client_id(web)).startswith("c-")


def test_readable_slug_site_save_takes_no_client_row_lock(web, db, gw, monkeypatch):
    """Приемка 825 Ж1: при читаемом slug auto_assign не блокирует строку клиента."""
    sign_in(web)
    save_site(web, "https://shop.ru")
    cid = client_id(web)
    seen = []
    real = client_slug.rename
    monkeypatch.setattr(client_slug, "rename", lambda *a, **k: seen.append(a) or real(*a, **k))
    assert client_slug.auto_assign(db, cid, "https://other.ru") is None and seen == []


def _client_with_site(db, slug, url):
    c = Client(name="Клиент", slug=slug)
    db.add(c)
    db.flush()
    db.add(Site(client_id=c.id, url=url))
    db.commit()
    return c.id


def test_readable_slug_does_not_wait_for_open_insert_on_client(db):
    """Issue #832, п. 1: пока чужая транзакция вставляет строку со ссылкой на клиента (статья, журнал), сохранение
    сайта клиента с читаемым slug ее не ждет. При случайном slug ждет: имя меняется под блокировкой строки."""
    readable = _client_with_site(db, "shop", "https://shop.ru")
    random = _client_with_site(db, "c-0a1b2c3d", "https://other.ru")
    with session_factory()() as other:
        other.add_all([AuditLog(client_id=cid, actor_role="system", action="site.saved")
                       for cid in (readable, random)])
        other.flush()  # блокировка внешнего ключа держится до конца транзакции
        db.execute(text("SET LOCAL lock_timeout = '300ms'"))
        assert client_slug.auto_assign(db, readable, "https://new.ru") is None
        with pytest.raises(OperationalError):
            client_slug.auto_assign(db, random)
        db.rollback()


def test_two_clients_race_for_one_name(db):
    """Issue #832, п. 3: имя свободно для обоих, второй ждет уникальный индекс и берет следующее, а не остается со
    случайным slug."""
    first = _client_with_site(db, "c-00000001", "https://race.ru")
    second = _client_with_site(db, "c-00000002", "https://race.ru")
    got = []

    def assign():
        with session_factory()() as other:
            got.append(client_slug.auto_assign(other, second))
            other.commit()

    assert client_slug.auto_assign(db, first) == "race"
    db.flush()
    rival = threading.Thread(target=assign)
    rival.start()
    with session_factory()() as watch:
        for _ in range(100):
            if watch.scalar(text("SELECT count(*) FROM pg_locks WHERE NOT granted AND locktype = 'transactionid'")):
                break
            watch.rollback()
            time.sleep(0.05)
        else:
            pytest.fail("второй клиент не дошел до ожидания имени")
    db.commit()
    rival.join(20)
    assert got == ["race-2"] and slug_of(db, second) == "race-2" and slug_of(db, first) == "race"
