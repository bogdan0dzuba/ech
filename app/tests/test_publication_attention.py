"""Очередь «Ждет решения» (Issue #621; находки A7-01, A9-07 аудита 16.12.2026; решение 150).

Критерии Issue: `unknown` у роли WordPress «Автор» (площадка без автосверки) снимается через маршрут; повтор `failed`
не дает дубля; запрос доработки виден в очереди. Плюс права, чужой клиент, адрес «вышло» на сайте клиента,
выгрузка правок без ПДн и команды `python -m echo_api.publishing attention|decide|retry`.
"""
import io
import re

import pytest
from fastapi.testclient import TestClient
from helpers import ORIGIN, sign_in
from sqlalchemy import select, text
from test_publisher import (
    FakeChannel,
    FakeClock,
    Platform,
    Source,
    imp,
    make_client,
    new_article,
    pub,
    publisher,
    variant,
)

from echo_api import wp_credentials as wpc
from echo_api import yandex_oauth as y
from echo_api.admin_routes import guarded
from echo_api.main import app
from echo_api.models import AppUser, AuditLog, PlatformAuditLog, Publication
from echo_api.publishing import __main__ as cli
from echo_api.publishing import attention
from echo_api.publishing import content as c

H = {"Origin": ORIGIN}
T0 = FakeClock()()


def admin(web, monkeypatch):
    monkeypatch.setenv("ECHO_SUPERADMIN_YANDEX_LOGIN", "ivan")
    sign_in(web)
    return web


def url(cid, pid, action):
    return f"/api/admin/publications/{cid}/{pid}/{action}"


def unknown_on_author_wp(db, script="timeout_after_accept"):
    """Строка `unknown` на площадке без автосверки (WordPress с ролью «Автор»: can_reconcile = false)."""
    cid = make_client(db)
    aid = new_article(db, cid)
    plat, clock = Platform(script=[script]), FakeClock()
    ch = FakeChannel(plat, auto=False)
    publisher(Source(site=ch), clock).run_once()
    clock.advance(minutes=11)
    publisher(Source(site=ch), clock).run_once()  # следующий проход: автосверки нет, строка уходит человеку
    return cid, aid, plat, clock, ch


def client_actions(db, cid):
    db.expire_all()
    return db.scalars(select(AuditLog.action).where(AuditLog.client_id == cid).order_by(AuditLog.id)).all()


# ---------- критерий 1: unknown у роли «Автор» снимается через маршрут ----------

def test_unknown_on_author_wordpress_is_resolved_through_route(db, web, monkeypatch):
    cid, aid, plat, clock, ch = unknown_on_author_wp(db)
    p = pub(db, aid)
    assert p.status == "unknown" and p.needs_human and plat.count() == 1
    a = admin(web, monkeypatch)
    q = a.get("/api/admin/publications/attention", headers=H)
    assert q.status_code == 200 and q.headers["cache-control"] == "no-store"
    rows = [r for r in q.json()["publications"] if r["id"] == str(p.id)]
    assert len(rows) == 1 and rows[0]["needs_human"] and rows[0]["actions"] == ["published", "not_published", "failed"]
    assert rows[0]["site_url"] == "https://kuhni.ru" and q.json()["counts"]["unknown_needs_human"] == 1
    # адрес не на сайте клиента, без https, с логином: отказ, строка не меняется
    for bad, code in (("https://evil.ru/p/", "foreign_host"), ("http://kuhni.ru/p/", "invalid_url"),
                      ("https://u:p@kuhni.ru/p/", "invalid_url"), ("", "invalid_url")):
        r = a.post(url(cid, p.id, "decision"), json={"outcome": "published", "url": bad}, headers=H)
        assert (r.status_code, r.json()) == (400, {"error": code}), bad
    r = a.post(url(cid, p.id, "decision"), json={"outcome": "not_published"}, headers=H)
    assert (r.status_code, r.json()) == (400, {"error": "confirm_required"})
    r = a.post(url(cid, p.id, "decision"), json={"outcome": "published", "url": "https://kuhni.ru/kak-vybrat/"},
               headers=H)
    assert (r.status_code, r.json()) == (200, {"status": "published"})
    p = pub(db, aid)
    assert p.status == "published" and p.url == "https://kuhni.ru/kak-vybrat/" and not p.needs_human
    assert p.published_sha256 == p.attempt_sha256 and not p.alert_pending
    # второе решение по той же строке: уже решено
    r = a.post(url(cid, p.id, "decision"), json={"outcome": "failed"}, headers=H)
    assert (r.status_code, r.json()) == (409, {"error": "not_waiting"})
    assert "publication_resolved" in client_actions(db, cid)
    plat_acts = db.execute(select(PlatformAuditLog.action, PlatformAuditLog.detail)
                           .where(PlatformAuditLog.action.like("publication.%"))).all()
    assert [x for x, _ in plat_acts] == ["publication.decision"] and "kuhni.ru" not in str(plat_acts)
    # публикатор больше ничего не шлет
    clock.advance(hours=2)
    publisher(Source(site=ch), clock).run_once()
    assert plat.count() == 1


def test_not_published_confirmed_returns_row_to_queue_and_publishes_once(db, web, monkeypatch):
    cid, aid, plat, clock, ch = unknown_on_author_wp(db, script="late")  # пост не появился: человек проверил сайт
    p = pub(db, aid)
    assert p.status == "unknown" and plat.count() == 0
    a = admin(web, monkeypatch)
    r = a.post(url(cid, p.id, "decision"), json={"outcome": "not_published", "confirmed": True}, headers=H)
    assert (r.status_code, r.json()) == (200, {"status": "pending"})
    clock.advance(minutes=30)
    publisher(Source(site=ch), clock).run_once()
    assert pub(db, aid).status == "published" and plat.count() == 1


def test_failed_outcome_and_awaiting(db, web, monkeypatch):
    cid, aid, plat, clock, ch = unknown_on_author_wp(db)
    a = admin(web, monkeypatch)
    p = pub(db, aid)
    r = a.post(url(cid, p.id, "decision"), json={"outcome": "failed"}, headers=H)
    assert (r.status_code, r.json()) == (200, {"status": "failed"})
    listed = a.get("/api/admin/publications/attention", headers=H).json()["publications"]
    row = [x for x in listed if x["id"] == str(p.id)]
    assert row[0]["status"] == "failed" and row[0]["actions"] == ["retry_confirmed"]  # пост мог выйти
    # awaiting (канал «репозиторий сайта»): только «вышло» и «не выйдет»
    aid2 = new_article(db, cid, slug="vtoraya")
    db.execute(text("UPDATE publication SET status='awaiting', needs_human=true, maybe_posted=true, "
                    "url='https://github.com/o/r/pull/1' WHERE article_id=:a"), {"a": aid2})
    db.commit()
    p2 = pub(db, aid2)
    # приемка С2: awaiting без needs_human ведет публикатор (PR открыт): ни в списке, ни в решениях
    db.execute(text("UPDATE publication SET needs_human=false WHERE id=:p"), {"p": p2.id})
    db.commit()
    listed = a.get("/api/admin/publications/attention", headers=H).json()["publications"]
    assert str(p2.id) not in {x["id"] for x in listed}
    r = a.post(url(cid, p2.id, "decision"), json={"outcome": "published", "url": "https://kuhni.ru/vtoraya/"},
               headers=H)
    assert (r.status_code, r.json()) == (409, {"error": "not_waiting"})
    assert pub(db, aid2).status == "awaiting"
    db.execute(text("UPDATE publication SET needs_human=true WHERE id=:p"), {"p": p2.id})
    db.commit()
    r = a.post(url(cid, p2.id, "decision"), json={"outcome": "not_published", "confirmed": True}, headers=H)
    assert (r.status_code, r.json()) == (400, {"error": "bad_outcome"})
    r = a.post(url(cid, p2.id, "decision"), json={"outcome": "published", "url": "https://www.kuhni.ru/blog/vtoraya/"},
               headers=H)
    assert (r.status_code, r.json()) == (200, {"status": "published"})
    p2 = pub(db, aid2)
    assert p2.status == "published" and p2.published_sha256 is None  # версия текста на сайте не подтверждена


# ---------- критерий 1б: повтор failed не дает дубля ----------

def test_retry_failed_once_without_duplicate(db, web, monkeypatch):
    cid, aid, plat, clock, ch = unknown_on_author_wp(db, script="reject")
    p = pub(db, aid)
    assert p.status == "failed" and not p.maybe_posted and plat.count() == 0
    a = admin(web, monkeypatch)
    r = a.post(url(cid, p.id, "retry"), json={}, headers=H)
    assert (r.status_code, r.json()) == (200, {"status": "pending"})
    r = a.post(url(cid, p.id, "retry"), json={}, headers=H)  # двойное нажатие
    assert (r.status_code, r.json()) == (409, {"error": "not_waiting"})
    clock.advance(minutes=5)
    publisher(Source(site=ch), clock).run_once()
    clock.advance(minutes=5)
    publisher(Source(site=ch), clock).run_once()
    assert pub(db, aid).status == "published" and plat.count() == 1
    assert "publication_retry" in client_actions(db, cid)


def test_retry_after_possible_post_needs_confirm_and_reconciles_first(db, web, monkeypatch):
    """Прошлая попытка могла выйти (maybe_posted): без подтверждения повтора нет; на площадке с автосверкой публикатор
    сначала находит прежний пост и второго не шлет."""
    cid = make_client(db)
    aid = new_article(db, cid)
    plat, clock = Platform(script=["timeout_after_accept"]), FakeClock()
    ch = FakeChannel(plat, auto=True)
    publisher(Source(site=ch), clock).run_once()
    p = pub(db, aid)
    assert p.status == "unknown" and plat.count() == 1
    a = admin(web, monkeypatch)
    assert a.post(url(cid, p.id, "decision"), json={"outcome": "failed"}, headers=H).status_code == 200
    r = a.post(url(cid, p.id, "retry"), json={}, headers=H)
    assert (r.status_code, r.json()) == (400, {"error": "confirm_required"})
    assert pub(db, aid).status == "failed"
    r = a.post(url(cid, p.id, "retry"), json={"confirmed": True}, headers=H)
    assert (r.status_code, r.json()) == (200, {"status": "pending"})
    for _ in range(3):
        clock.advance(minutes=11)
        publisher(Source(site=ch), clock).run_once()
    assert pub(db, aid).status == "published" and plat.count() == 1 and plat.calls == 1


# ---------- критерий 2: запрос доработки виден в очереди и в выгрузке автору ----------

def test_revision_request_is_in_queue_and_export(db, web, monkeypatch):
    cid = make_client(db)
    r1 = imp(db, cid, slug="pravki")
    r2 = imp(db, cid, slug="otkaz")
    r3 = imp(db, cid, slug="pdn")
    assert c.request_revision(db, cid, r1.article_id, "Уберите абзац про доставку,\nдобавьте таблицу размеров",
                              user_id=None, role="client", now=c.utcnow())
    assert c.reject_article(db, cid, r2.article_id, "Тема не наша", user_id=None, role="client", now=c.utcnow())
    r4 = imp(db, cid, slug="metki")
    assert c.request_revision(db, cid, r3.article_id, "Позвоните мне, почта ivan sobaka mail tochka ru", user_id=None,
                              role="client", now=c.utcnow())
    assert c.request_revision(db, cid, r4.article_id, "Мастера зовут не ольга, а Марина. Просит петров, "
                              "+7 916 123-45-67", user_id=None, role="client", now=c.utcnow())
    db.commit()
    a = admin(web, monkeypatch)
    body = a.get("/api/admin/publications/attention", headers=H).json()
    arts = {x["slug"]: x for x in body["articles"]}
    assert set(arts) == {"pravki", "otkaz", "pdn", "metki"}
    assert arts["metki"]["comment_pii"] == [] and "Марина" in arts["metki"]["comment"]  # сотруднику виден целиком
    assert arts["pravki"]["status"] == "revision_requested" and "таблицу размеров" in arts["pravki"]["comment"]
    assert arts["otkaz"]["status"] == "rejected" and arts["pdn"]["comment_pii"] == ["email"]
    assert body["counts"]["revision_requested"] == 3 and body["counts"]["rejected"] == 1
    r = a.post(f"/api/admin/publications/{cid}/revisions.md", headers=H)
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/markdown")
    assert 'filename="revisions-kuhni.md"' in r.headers["content-disposition"]
    md = r.text
    assert "## pravki" in md and "> добавьте таблицу размеров" in md and "## otkaz" in md and "> Тема не наша" in md
    # телефон не остается ни текстом, ни цифрами; «916» ищем вне sha256, времени и заголовка (в них цифры случайны)
    stable = "\n".join(x for x in md.splitlines() if not x.startswith(("- Версия текста", "- Когда:", "Выгружено из")))
    assert "916" not in stable
    assert "> Мастера зовут не ИМЯ1, а ИМЯ2. Просит ИМЯ3, ЛИЧНОЕ1" in md and "Метки ИМЯ1" in md
    assert "ольга" not in md and "Марина" not in md
    assert "Позвоните" not in md and "sobaka" not in md and "9161234567" not in re.sub(r"\D", "", md)
    assert "Комментарий не выгружен" in md
    db.expire_all()
    det = db.scalar(select(PlatformAuditLog.detail).where(PlatformAuditLog.action == "publication.revisions_export"))
    assert det == {"articles": 4, "withheld": 1}
    # новая версия файла снимает статью с правок: из очереди уходит
    imp(db, cid, slug="pravki", body="v2")
    assert "pravki" not in {x["slug"] for x in a.get("/api/admin/publications/attention", headers=H).json()["articles"]}


def test_export_refused_under_service_hold(db, web, monkeypatch):
    cid = make_client(db)
    a = admin(web, monkeypatch)
    db.execute(text("UPDATE client SET status='suspended' WHERE id=:c"), {"c": cid})
    db.commit()
    r = a.post(f"/api/admin/publications/{cid}/revisions.md", headers=H)
    assert (r.status_code, r.json()) == (409, {"error": "service_hold"})
    assert a.post("/api/admin/publications/00000000-0000-0000-0000-000000000000/revisions.md",
                  headers=H).status_code == 404
    assert a.post("/api/admin/publications/bad/revisions.md", headers=H).status_code == 404


# ---------- права, чужой клиент ----------

def test_rights_and_foreign_client(db, web, gw, monkeypatch):
    assert not [p for p in guarded(app) if "/publications" in p]
    cid, aid, plat, clock, ch = unknown_on_author_wp(db)
    other = make_client(db, slug="drugoi", site="https://drugoi.ru")
    p = pub(db, aid)
    a = admin(web, monkeypatch)
    # строка другого клиента под чужим client_id: не найдена, не изменена
    r = a.post(url(other, p.id, "decision"), json={"outcome": "failed"}, headers=H)
    assert (r.status_code, r.json()) == (404, {"error": "not_found"})
    assert a.post(url("bad", p.id, "retry"), json={}, headers=H).status_code == 404
    r = a.post(url(cid, p.id, "decision"), json={"outcome": "failed", "extra": 1}, headers=H)
    assert r.status_code == 422
    assert pub(db, aid).status == "unknown"
    # клиент и аноним
    gw.info = y.YandexUser("4004", "petr", "Петр")
    petr = TestClient(app, follow_redirects=False)
    sign_in(petr, "code-3")
    assert petr.get("/api/admin/publications/attention", headers=H).json() == {"error": "admin_only"}
    assert TestClient(app).get("/api/admin/publications/attention", headers=H).status_code == 401
    # admin без раздела «Клиенты»
    gw.info = y.YandexUser("3003", "olga", "Ольга")
    olga = TestClient(app, follow_redirects=False)
    sign_in(olga, "code-2")
    a.post("/api/admin/admins", json={"login": "olga"}, headers=H)
    sign_in(olga)  # выдача роли закрыла прежний сеанс
    assert olga.get("/api/admin/publications/attention", headers=H).status_code == 200
    uid = db.scalar(select(AppUser.id).where(AppUser.yandex_login == "olga"))
    a.put(f"/api/admin/admins/{uid}/sections", json={"sections": []}, headers=H)
    assert olga.post(url(cid, p.id, "decision"), json={"outcome": "failed"}, headers=H).json() == {
        "error": "section_closed"}
    for r in (olga.post(url(cid, p.id, "undo-published"), json={"reason": "ошибка"}, headers=H),
              olga.get(f"/api/admin/publications/{cid}/manual", headers=H)):
        assert r.json() == {"error": "section_closed"}
    assert pub(db, aid).status == "unknown"
    assert a.get(f"/api/admin/publications/{cid}/revisions.md", headers=H).status_code == 405


# ---------- команды без админки ----------

def test_cli_attention_decide_retry(db, capsys, monkeypatch):
    cid, aid, plat, clock, ch = unknown_on_author_wp(db)
    p = pub(db, aid)
    db.execute(text("UPDATE publication SET last_reason='reconcile_first: HTTPError https://kuhni.ru/secret' "
                    "WHERE id=:p"), {"p": p.id})
    db.commit()
    assert cli.main(["attention"]) == 0
    out = capsys.readouterr().out
    assert "attention_unknown_needs_human 1" in out and str(p.id) in out
    assert "actions published,not_published,failed" in out
    assert "kuhni.ru" not in out and "reason reconcile_first " in out
    monkeypatch.setattr("sys.stdin", io.StringIO("https://evil.ru/x/\n"))
    assert cli.main(["decide", str(cid), str(p.id), "published"]) == 3
    assert "foreign_host" in capsys.readouterr().err
    assert cli.main(["decide", str(cid), str(p.id), "not_published"]) == 3
    assert cli.main(["decide", str(cid), str(p.id), "maybe"]) == 2
    assert cli.main(["decide", "bad", str(p.id), "failed"]) == 2
    assert cli.main(["decide", str(cid), str(p.id), "failed"]) == 0
    assert pub(db, aid).status == "failed"
    assert cli.main(["retry", str(cid), str(p.id)]) == 3  # пост мог выйти: нужно --confirm
    assert cli.main(["retry", str(cid), str(p.id), "--confirm"]) == 0
    p = pub(db, aid)
    assert p.status == "pending"
    db.expire_all()
    who = db.execute(select(AuditLog.actor_role, AuditLog.actor_user_id).where(
        AuditLog.client_id == cid, AuditLog.action.in_(("publication_resolved", "publication_retry")))).all()
    assert who == [("admin", None), ("admin", None)]
    capsys.readouterr()
    assert cli.main(["status"]) == 0
    assert "attention_unknown 0" in capsys.readouterr().out


def test_counts_skip_withdrawn_and_resolved_rows(db):
    cid, aid, plat, clock, ch = unknown_on_author_wp(db)
    assert attention.counts(db)["unknown"] == 1
    db.execute(text("UPDATE publication SET status='published' WHERE article_id=:a"), {"a": aid})
    db.commit()
    assert attention.counts(db) == {"unknown": 0, "unknown_needs_human": 0, "failed": 0, "awaiting_needs_human": 0,
                                    "revision_requested": 0, "rejected": 0}
    assert db.scalar(select(Publication.status).where(Publication.article_id == aid)) == "published"


def test_published_url_must_be_on_channel_platform(db):
    """Приемка С1: адрес «вышло» канала проверяется по площадке канала; канал без списка площадок адрес не принимает."""
    cid = make_client(db)
    for channel, good, bad in (("tg", "https://t.me/kuhni/15", "https://evil.example/phish"),
                               ("vk", "https://vk.com/wall-1_2", "https://t.me/kuhni/15"),
                               ("site", "https://www.kuhni.ru/a/", "https://kuhni.ru.evil.example/a/")):
        assert attention.check_url(db, cid, channel, good) == good
        try:
            attention.check_url(db, cid, channel, bad)
        except attention.DecisionError as e:
            assert e.code == "foreign_host", (channel, bad)
        else:
            raise AssertionError((channel, bad))
    try:
        attention.check_url(db, cid, "fax", "https://t.me/x")
    except attention.DecisionError as e:
        assert e.code == "foreign_host"
    else:
        raise AssertionError("канал без площадок принял адрес")


def test_site_url_must_be_valid_announcement_link(db, web, monkeypatch):
    """Приемка С6: адрес «вышло» сайта становится ссылкой в анонсах; с # или utm_ или длиннее 400 знаков анонсы
    падали бы навсегда (article_url_invalid), поэтому он отклоняется, а строка остается в очереди."""
    for bad in ("https://kuhni.ru/kak-vybrat/#comments", "https://kuhni.ru/kak-vybrat/?utm_source=x",
                "https://kuhni.ru/" + "a" * 400):
        try:
            attention.check_url(db, make_client(db, slug="k%d" % len(bad)), "site", bad)
        except attention.DecisionError as e:
            assert (e.code, e.status) == ("invalid_url", 400), bad
        else:
            raise AssertionError(bad)
    cid, aid, plat, clock, ch = unknown_on_author_wp(db)
    p = pub(db, aid)
    a = admin(web, monkeypatch)
    frag = {"outcome": "published", "url": "https://kuhni.ru/kak-vybrat/#comments"}
    r = a.post(url(cid, p.id, "decision"), json=frag, headers=H)
    assert (r.status_code, r.json()) == (400, {"error": "invalid_url"}) and pub(db, aid).status == "unknown"
    ok = {"outcome": "published", "url": "https://kuhni.ru/kak-vybrat/"}
    r = a.post(url(cid, p.id, "decision"), json=ok, headers=H)
    assert r.status_code == 200 and pub(db, aid).status == "published"


# ---------- файлы блога echo-ai.tech, которые держит выкладка (решение 895, часть 5в) ----------

def test_blog_files_listed_and_decided_through_route(db, web, monkeypatch):
    import uuid as _uuid

    from echo_api import site_blog
    from echo_api.models import RepoAccess, RepoBlobApproval, now

    cid = make_client(db, slug="echo-ai", site="https://echo-ai.tech")
    db.add(RepoAccess(client_id=cid, status="active", method="app", repo="o/echo-ai-blog", installation_id=7,
                      repository_id=site_blog.REPO_ID, consented_at=now()))
    row = RepoBlobApproval(client_id=cid, repository_id=site_blog.REPO_ID, path="blog/chuzhaya.md", base_sha="",
                           blob_sha="3" * 40, state="pending", first_seen_at=now(), last_seen_at=now())
    db.add(row)
    db.commit()
    a = admin(web, monkeypatch)
    body = a.get("/api/admin/publications/attention", headers=H).json()
    assert body["counts"]["blog_files"] == 1
    assert [(f["path"], f["kind"], f["client_slug"]) for f in body["files"]] == [("blog/chuzhaya.md", "new", "echo-ai")]
    fid = body["files"][0]["id"]
    furl = f"/api/admin/publications/files/{fid}/decision"
    r = a.post(furl, json={"outcome": "approve"}, headers=H)
    assert (r.status_code, r.json()) == (409, {"error": "confirm_required"})
    assert a.post(f"/api/admin/publications/files/{_uuid.uuid4()}/decision", json={"outcome": "reject"},
                  headers=H).status_code == 404
    assert a.post("/api/admin/publications/files/bad/decision", json={"outcome": "reject"},
                  headers=H).status_code == 404
    assert a.post(furl, json={"outcome": "approve", "confirmed": True, "x": 1}, headers=H).status_code == 422
    # решение доступно и в давней сессии
    db.execute(text("UPDATE user_session SET created_at = now() - interval '2 hours'"))
    db.commit()
    r = a.post(furl, json={"outcome": "approve", "confirmed": True}, headers=H)
    assert (r.status_code, r.json()) == (200, {"status": "approved"})
    db.expire_all()
    got = db.get(RepoBlobApproval, row.id)
    assert got.state == "approved" and got.decided_at is not None and got.decided_by is not None
    r = a.post(furl, json={"outcome": "reject"}, headers=H)
    assert (r.status_code, r.json()) == (409, {"error": "not_waiting"})
    audit = db.scalars(select(PlatformAuditLog).where(PlatformAuditLog.action == "repo_blob.decision")).all()
    assert len(audit) == 1 and "chuzhaya" not in str(audit[0].detail)
    assert a.get("/api/admin/publications/attention", headers=H).json()["files"] == []


def test_exhausted_balance_visible_without_changing_queue(db, web, monkeypatch):
    from datetime import timedelta

    from notify_support import make_client as new_project
    from test_service_package import make_pkg, publish
    from test_work_access import END, START, pay

    from echo_api import service_package

    a = admin(web, monkeypatch)
    monkeypatch.setenv("ECHO_PAID_ACCESS", "enforce")
    day = END + timedelta(days=2)
    monkeypatch.setattr(service_package, "today", lambda: day)
    project, _ = new_project(db)
    make_pkg(db, project, START, apm=1, term=1)
    pay(db, project)
    queued = publish(db, project, day, status="pending")
    publish(db, project, day, status="pending", withdrawn=True)
    path = "/api/admin/publications/attention"
    assert a.get(path, headers=H).json()["exhausted"] == []  # остаток еще не выпущен
    publish(db, project, day)
    assert a.get(path, headers=H).json()["exhausted"] == [
        {"client_id": str(project.id), "client_name": project.name, "title": queued.title, "slug": queued.slug}]
    db.expire_all()
    assert queued.status == "approved" and queued.approved_sha256 == queued.content_sha256
    assert db.scalar(select(Publication.status).where(Publication.article_id == queued.id)) == "pending"
    monkeypatch.setenv("ECHO_PAID_ACCESS", "observe")
    assert a.get(path, headers=H).json()["exhausted"] == []


# ---------- отмена ошибочной отметки «вышло» (Issue #426, п. 2) ----------

def marked(db, slug="kuhni", site="https://kuhni.ru", variants=()):
    cid = make_client(db, slug=slug, site=site)
    aid = new_article(db, cid, variants=variants)
    rid = pub(db, aid).id
    who = dict(user_id=None, role="client", now=T0)
    c.take_manual(db, cid, rid, **who)
    c.show_manual_text(db, cid, rid, secret=None, **who)
    assert c.mark_manual_published(db, cid, rid, url=site + "/oshibka/", **who)
    db.commit()
    return cid, aid, rid


def test_undo_manual_mark(db, web, monkeypatch):
    cid, aid, rid = marked(db)
    a = admin(web, monkeypatch)
    listed = a.get(f"/api/admin/publications/{cid}/manual").json()["items"]
    assert [(i["id"], i["channel"], i["url"], i["published_at"]) for i in listed] == [
        (str(rid), "site", "https://kuhni.ru/oshibka/", T0.isoformat())]
    for body, code in (({}, 422), ({"reason": " \n "}, 400), ({"reason": "\x00"}, 400),
                       ({"reason": "x" * 501}, 422), ({"reason": 1}, 422)):
        assert a.post(url(cid, rid, "undo-published"), json=body, headers=H).status_code == code
    assert pub(db, aid).status == "published"
    r = a.post(url(cid, rid, "undo-published"), json={"reason": "  вставили адрес\nдругой\x00 статьи "}, headers=H)
    assert (r.status_code, r.json()) == (200, {"status": "pending", "sent_channels": []})
    p = pub(db, aid)
    assert (p.status, p.mode, p.url, p.published_at, p.published_sha256, p.attempt_started_at, p.last_reason) == (
        "pending", "manual", None, None, None, None, "human:manual_undone")
    log = db.scalar(select(AuditLog).where(AuditLog.action == "manual_published_undone"))
    assert (log.client_id, log.actor_role, log.object_id) == (cid, "admin", str(rid)) and log.actor_user_id is not None
    assert log.detail == {"channel": "site", "reason": "вставили адрес другой статьи", "url": "https://kuhni.ru/oshibka/",
                          "published_at": T0.isoformat()}
    assert "publication.undo_published" in db.scalars(select(PlatformAuditLog.action)).all()
    assert a.get(f"/api/admin/publications/{cid}/manual").json()["items"] == []
    # второй раз отменять нечего; отметить верный адрес можно; публикатору строка не достается
    r = a.post(url(cid, rid, "undo-published"), json={"reason": "еще раз"}, headers=H)
    assert (r.status_code, r.json()["error"]) == (409, "not_marked")
    plat = Platform()
    publisher(Source(site=FakeChannel(plat)), FakeClock()).run_once()
    assert plat.calls == 0
    assert c.mark_manual_published(db, cid, rid, url="https://kuhni.ru/kak-vybrat/", user_id=None, role="client",
                                   now=T0)
    db.commit()


def test_undo_names_channels_where_posts_went_out(db):
    cid, aid, rid = marked(db, variants=[variant("tg"), variant("vk")])
    pub(db, aid, "tg").status = "published"
    pub(db, new_article(db, cid, slug="drugaya", variants=[variant("vk")]), "vk").status = "published"
    db.commit()
    assert c.undo_manual_published(db, cid, rid, reason="ошибка", user_id=None, now=T0) == ["tg"]
    vk = pub(db, aid, "vk")
    vk.mode, vk.status, vk.url = "manual", "published", "https://vk.com/wall-1_1"
    db.flush()
    assert c.undo_manual_published(db, cid, vk.id, reason="ошибка", user_id=None, now=T0) == []


def test_undo_only_own_manual_mark(db, web, monkeypatch):
    cid, aid, rid = marked(db)
    other = make_client(db, slug="sosed", site="https://sosed.ru")
    auto = new_article(db, other)
    p = pub(db, auto)
    p.status, p.url = "published", "https://sosed.ru/kak-vybrat/"
    db.commit()
    a = admin(web, monkeypatch)
    for client_id, pid, code in ((other, rid, 404), (other, p.id, 409), ("x", rid, 404), (cid, "x", 404)):
        assert a.post(url(client_id, pid, "undo-published"), json={"reason": "ошибка"}, headers=H).status_code == code
    assert a.get(f"/api/admin/publications/{other}/manual").json()["items"] == []
    assert a.get("/api/admin/publications/x/manual").status_code == 404
    assert pub(db, aid).status == "published" and pub(db, auto).status == "published"


def decided(db, status="unknown", channel="site"):
    """«Вышла», отмеченная в «Ждет решения»."""
    cid = make_client(db)
    aid = new_article(db, cid, variants=[variant("tg")])
    p = pub(db, aid, channel)
    p.status, p.needs_human, p.maybe_posted, p.attempts, p.attempt_started_at = status, True, True, 1, T0
    db.commit()
    link = "https://kuhni.ru/oshibka/" if channel == "site" else "https://t.me/kuhni/7"
    attention.decide(db, cid, p.id, "published", url=link, user_id=None, role="admin", now=T0)
    p.maybe_posted, p.reconcile_after = False, T0  # отмена обязана выставить их сама
    db.commit()
    return cid, aid, p.id


@pytest.mark.parametrize("status,channel", [("unknown", "site"), ("awaiting", "site"), ("unknown", "tg")])
def test_undo_published_decision_returns_to_attention(db, web, monkeypatch, status, channel):
    cid, aid, rid = decided(db, status, channel)
    assert pub(db, aid, channel).status == "published"
    a = admin(web, monkeypatch)
    assert [i["id"] for i in a.get(f"/api/admin/publications/{cid}/manual").json()["items"]] == [str(rid)]
    r = a.post(url(cid, rid, "undo-published"), json={"reason": "не та статья"}, headers=H)
    assert (r.status_code, r.json()) == (200, {"status": "unknown", "sent_channels": []})
    db.expire_all()
    p = pub(db, aid, channel)
    assert (p.status, p.mode, p.last_reason) == ("unknown", "auto", "human:published_undone")
    assert (p.url, p.published_at, p.published_sha256, p.needs_human, p.maybe_posted) == (None, None, None, True, True)
    assert p.reconcile_after is None
    log = db.scalar(select(AuditLog).where(AuditLog.action == "decision_published_undone"))
    assert (log.actor_role, log.object_id, log.detail["channel"], log.detail["reason"]) == (
        "admin", str(rid), channel, "не та статья")
    waiting = a.get("/api/admin/publications/attention").json()["publications"]
    assert [(i["id"], "published" in i["actions"]) for i in waiting] == [(str(rid), True)]
    assert a.get(f"/api/admin/publications/{cid}/manual").json()["items"] == []
    # публикатор сам ее не отправляет и не «находит», пока не решит человек; второй раз отменять нечего
    plat, clock = Platform(), FakeClock()
    clock.advance(days=2)
    publisher(Source(**{channel: FakeChannel(plat, channel=channel)}), clock).run_once()
    assert plat.calls == 0 and pub(db, aid, channel).status == "unknown"
    r = a.post(url(cid, rid, "undo-published"), json={"reason": "еще раз"}, headers=H)
    assert (r.status_code, r.json()["error"]) == (409, "not_marked")


def test_published_by_service_is_not_undone(db, web, monkeypatch):
    """Статью, вышедшую через сервис, отменой не вернуть, даже если раньше ее решал человек."""
    cid, aid, rid = decided(db)
    pub(db, aid).last_reason = ""
    db.commit()
    r = admin(web, monkeypatch).post(url(cid, rid, "undo-published"), json={"reason": "ошибка"}, headers=H)
    assert (r.status_code, r.json()["error"]) == (409, "not_marked")


# ---------- вышедшие статьи с прежней ценой (Issue #388) ----------

def test_old_prices_listed_and_checked(db, web, monkeypatch, capsys):
    from test_article_prices import NEW, out, save

    cid, aid, pid = out(db)
    other = make_client(db, slug="sosed", site="https://sosed.ru")
    save(db, cid, NEW)
    a = admin(web, monkeypatch)

    def listing():
        d = a.get("/api/admin/publications/attention").json()
        assert d["counts"]["old_prices"] == len(d["old_prices"])
        return d["old_prices"]

    row, = listing()
    assert (row["id"], row["client_id"], row["brief_prices"]) == (str(pid), str(cid), [NEW])
    assert cli.main(["status"]) == 0 and "attention_old_prices 1" in capsys.readouterr().out
    path = url(cid, pid, "prices-checked")
    good = {"prices": row["prices"]}
    for body in ({}, {"prices": None}, {"prices": "x" * 65}, {**good, "extra": 1}):
        assert a.post(path, json=body, headers=H).status_code == 422
    for client_id, p, code in ((other, pid, 404), ("x", pid, 404), (cid, "x", 404)):
        assert a.post(url(client_id, p, "prices-checked"), json=good, headers=H).status_code == code
    r = a.post(path, json={"prices": "0" * 64}, headers=H)
    assert (r.status_code, r.json()["error"]) == (409, "prices_changed")
    assert len(listing()) == 1  # отказ отметку не ставит
    r = a.post(path, json=good, headers=H)
    assert (r.status_code, r.json()) == (200, {"status": "checked"})
    assert listing() == []
    log = db.scalar(select(PlatformAuditLog).where(PlatformAuditLog.action == "publication.prices_checked"))
    assert log.object_id == str(pid) and log.detail == {"client": str(cid)}
    r = a.post(path, json=good, headers=H)
    assert (r.status_code, r.json()["error"]) == (409, "not_waiting")


@pytest.mark.parametrize("undone", [True, False])
@pytest.mark.parametrize("refused", [True, False])
@pytest.mark.parametrize("external_id,connected,manual", [
    ("17", True, False), ("17", False, True), ("", True, True), ("", False, True)])
def test_row_with_record_number_after_restore(db, external_id, connected, manual, refused, undone):
    """Строка после восстановления базы (версии попытки нет): человек решил «не вышла» или «не выйдет» и «Повторить».
    Номер записи известен, это может быть открытый PR: сначала сверяет публикатор. Без площадки сверять некому, и строка
    идет на ручную публикацию, а не теряется."""
    cid = make_client(db)
    if connected:
        wpc.save(db, cid, None, "https://kuhni.ru", "echo-ai", "app pass word", wpc.CheckResult(None))
    p = pub(db, new_article(db, cid))
    p.status, p.needs_human, p.maybe_posted, p.attempt_started_at = "unknown", True, True, T0
    p.external_id, p.attempt_sha256 = external_id, None
    db.commit()
    who = dict(user_id=None, now=T0)
    if undone:
        attention.decide(db, cid, p.id, "published", url="https://kuhni.ru/a/", role="admin", **who)
        c.undo_manual_published(db, cid, p.id, reason="ошибка", **who)
    if refused:
        attention.decide(db, cid, p.id, "failed", role="admin", **who)
        attention.retry(db, cid, p.id, confirmed=True, role="admin", **who)
    else:
        attention.decide(db, cid, p.id, "not_published", confirmed=True, role="admin", **who)
    db.commit()
    p = db.get(Publication, p.id, populate_existing=True)
    assert (p.status, p.maybe_posted, p.reconcile_first) == ("pending", not manual, not manual)
    if manual:
        c.take_manual(db, cid, p.id, role="client", **who)
    else:
        with pytest.raises(c.ManualError, match="мог выйти"):
            c.take_manual(db, cid, p.id, role="client", **who)
