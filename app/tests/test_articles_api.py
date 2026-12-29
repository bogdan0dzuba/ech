"""API статей кабинета /api/articles: список, карточка, решение. Изоляция клиентов, роли, журнал."""
import hashlib
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient
from helpers import sign_in
from notify_support import HEADERS, client_of, web_user
from sqlalchemy import select, text

from echo_api.articles_routes import blocks_of
from echo_api.main import app
from echo_api.models import Article, AuditLog, Publication
from echo_api.publishing import content as c

URL = "/api/articles"
T0 = datetime(2026, 12, 10, 9, 0, tzinfo=UTC)
MERGE = "a" * 40
HTML = "<h2>Размеры</h2><p>Стандартная <b>высота</b> столешницы.</p><ul><li>85 см</li><li>90 см</li></ul><h3>Итог</h3>"


def moment(iso):
    """Момент времени из ответа API: сравниваем с учетом зоны, не строкой (A-TEST-01)."""
    m = datetime.fromisoformat(iso)
    assert m.tzinfo is not None
    return m


def sha(s):
    return hashlib.sha256(s.encode()).hexdigest()


def add_article(db, client, slug="kak-vybrat", html=HTML, title="Как выбрать кухню: таблица размеров",
                description=""):
    item = c.ImportedArticle(slug=slug, title=title, html=html, meta_description=description,
                             content_sha256=sha(slug + html + description), merge_sha=MERGE, ymyl="нет")
    r = c.import_article(db, client.id, item, now=T0)
    db.commit()
    return r.article_id


def decide(web, aid, decision, comment=None, sha=...):
    """Решение с версией из карточки (обязательна). sha=None: поле не передается."""
    if sha is ...:
        sha = web.get(f"{URL}/{aid}").json()["content_sha256"]
    body = {"decision": decision}
    if comment is not None:
        body["comment"] = comment
    if sha is not None:
        body["content_sha256"] = sha
    return web.post(f"{URL}/{aid}/decision", json=body, headers=HEADERS)


@pytest.fixture
def owner(web, gw, db):
    sign_in(web)
    return web, client_of(db, "ivan")


def actions(db, client):
    db.expire_all()
    return [a.action for a in db.scalars(select(AuditLog).where(AuditLog.client_id == client.id).order_by(AuditLog.id))]


def test_requires_login_and_decision_owner_only(owner, db):
    web, client = owner
    aid = add_article(db, client)
    anon = TestClient(app)
    assert anon.get(URL).status_code == 401
    assert anon.get(f"{URL}/{aid}").status_code == 401
    body = {"decision": "approve", "content_sha256": "x"}
    assert anon.post(f"{URL}/{aid}/decision", json=body, headers=HEADERS).status_code == 401
    db.execute(text("UPDATE membership SET role = 'member'"))
    db.commit()
    assert web.get(URL).status_code == 200  # читать может любой участник
    assert web.get(f"{URL}/{aid}").status_code == 200
    r = decide(web, aid, "approve")
    assert (r.status_code, r.json()) == (403, {"error": "owner_only"})
    assert db.get(Article, aid, populate_existing=True).status == "in_review"


def test_empty_list_is_empty_not_fake(owner):
    web, _ = owner
    assert web.get(URL).json() == []


def test_list_and_detail_shape(owner, db):
    web, client = owner
    aid = add_article(db, client)
    items = web.get(URL).json()
    assert items == [{"id": str(aid), "slug": "kak-vybrat", "title": "Как выбрать кухню: таблица размеров",
                      "status": "in_review", "publish_at": None, "updated_at": items[0]["updated_at"],
                      "publish_target": None, "site_state": None, "auto_accept": False, "waits_numbers": False,
                      "stopped": None,
                      "channels": [{"channel": "site", "state": "waits", "to_dzen": False}]}]
    d = web.get(f"{URL}/{aid}").json()
    assert d["blocks"] == [
        {"type": "h2", "text": "Размеры"},
        {"type": "p", "text": "Стандартная высота столешницы."},
        {"type": "ul", "text": ["85 см", "90 см"]},
        {"type": "h3", "text": "Итог"},
    ]
    assert {"id", "slug", "title", "status", "publish_at", "updated_at", "meta_description", "blocks",
            "client_comment"} <= set(d)
    assert d["client_comment"] is None and d["publish_at"] is None


def test_other_client_article_is_404(owner, db, gw):
    web, client = owner
    aid = add_article(db, client)
    other = web_user(gw, "2002", "petr")
    assert other.get(URL).json() == []
    body = {"decision": "approve", "content_sha256": "x"}
    for r in (other.get(f"{URL}/{aid}"), other.post(f"{URL}/{aid}/decision", json=body, headers=HEADERS)):
        assert (r.status_code, r.json()) == (404, {"error": "not_found"})
    assert web.get(f"{URL}/not-a-uuid").status_code == 404
    assert db.get(Article, aid, populate_existing=True).status == "in_review"


def test_approve_then_repeat_and_audit(owner, db):
    web, client = owner
    aid = add_article(db, client)
    r = decide(web, aid, "approve")
    assert r.status_code == 200 and r.json()["status"] == "approved"
    art = db.get(Article, aid, populate_existing=True)
    assert art.approved_sha256 == art.content_sha256 and art.approved_by is not None
    again = decide(web, aid, "approve")
    assert again.status_code == 200
    assert actions(db, client).count("article_approved") == 1


def test_scheduled_published_failed_statuses(owner, db):
    web, client = owner
    aid = add_article(db, client)
    decide(web, aid, "approve")
    pub = db.scalar(select(Publication).where(Publication.article_id == aid))
    art = db.get(Article, aid, populate_existing=True)
    art.publish_after = T0 + timedelta(days=1)
    db.commit()
    d = web.get(f"{URL}/{aid}").json()
    assert d["status"] == "scheduled" and moment(d["publish_at"]) == T0 + timedelta(days=1)
    pub.status, pub.published_at = "published", T0 + timedelta(days=1, hours=1)
    db.commit()
    d = web.get(f"{URL}/{aid}").json()
    assert d["status"] == "published" and moment(d["publish_at"]) == T0 + timedelta(days=1, hours=1)
    pub.status = "failed"
    db.commit()
    assert web.get(f"{URL}/{aid}").json()["status"] == "failed"


def test_publish_at_calendar_day_in_moscow(owner, db):
    """Граница суток по Москве: 21:30 UTC 10 декабря уже 11 декабря в Москве, момент не зависит от зоны соединения."""
    web, client = owner
    aid = add_article(db, client)
    decide(web, aid, "approve")
    art = db.get(Article, aid, populate_existing=True)
    art.publish_after = datetime(2026, 12, 10, 21, 30, tzinfo=UTC)
    db.commit()
    got = moment(web.get(f"{URL}/{aid}").json()["publish_at"])
    assert got == datetime(2026, 12, 10, 21, 30, tzinfo=UTC)
    assert got.astimezone(UTC).date().isoformat() == "2026-12-10"
    assert got.astimezone(ZoneInfo("Europe/Moscow")).date().isoformat() == "2026-12-11"


def test_request_revision_and_reject_need_comment(owner, db):
    web, client = owner
    aid = add_article(db, client)
    for d, note in (("request_revision", None), ("reject", "  ")):
        r = decide(web, aid, d, note)
        assert (r.status_code, r.json()) == (400, {"error": "comment_required"})
    assert decide(web, aid, "reject", "я" * 2001).json() == {"error": "comment_too_long"}
    assert decide(web, aid, "reject", "a\x00b").json() == {"error": "invalid_comment"}  # NUL: 400, не 500
    assert decide(web, aid, "reject", "a\x07b").json() == {"error": "invalid_comment"}
    raw = web.get(f"{URL}/{aid}").json()["content_sha256"]
    sur = web.post(f"{URL}/{aid}/decision", headers={**HEADERS, "Content-Type": "application/json"},
                   content=('{"decision": "reject", "content_sha256": "%s", "comment": "x\\ud800y"}' % raw).encode())
    assert (sur.status_code, sur.json()) == (400, {"error": "invalid_comment"})  # одиночный суррогат: 400, не 500
    assert decide(web, aid, "bogus").status_code == 422
    assert db.get(Article, aid, populate_existing=True).status == "in_review"

    r = decide(web, aid, "request_revision", "Добавьте\nцены\tсейчас")  # перевод строки и табуляция разрешены
    assert r.status_code == 200
    assert (r.json()["status"], r.json()["client_comment"]) == ("revision_requested", "Добавьте\nцены\tсейчас")
    r = decide(web, aid, "reject", "Не подходит")
    assert (r.json()["status"], r.json()["client_comment"]) == ("rejected", "Не подходит")
    # отклоненную не согласовать и не вернуть на правки
    for d, note in (("approve", None), ("request_revision", "x")):
        r = decide(web, aid, d, note)
        assert (r.status_code, r.json()) == (409, {"error": "not_decidable"})
    log = actions(db, client)
    assert "article_revision_requested" in log and "article_rejected" in log
    detail = [a.detail for a in db.scalars(select(AuditLog).where(AuditLog.action == "article_rejected"))]
    assert "Не подходит" not in str(detail)  # текст комментария в журнал не пишется


def test_revision_after_approval_resets_approval(owner, db):
    web, client = owner
    aid = add_article(db, client)
    decide(web, aid, "approve")
    r = decide(web, aid, "request_revision", "Правки")
    assert r.json()["status"] == "revision_requested"
    art = db.get(Article, aid, populate_existing=True)
    assert art.approved_sha256 is None and art.approved_at is None and art.approved_by is None


def test_decision_refused_after_publication_started(owner, db):
    web, client = owner
    aid = add_article(db, client)
    decide(web, aid, "approve")
    pub = db.scalar(select(Publication).where(Publication.article_id == aid))
    pub.status = "published"
    db.commit()
    for d in ("reject", "request_revision"):
        r = decide(web, aid, d, "поздно")
        assert (r.status_code, r.json()) == (409, {"error": "not_decidable"})
    assert db.get(Article, aid, populate_existing=True).status == "approved"


def test_stale_version_refused_and_matching_accepted(owner, db):
    web, client = owner
    aid = add_article(db, client)
    seen = web.get(f"{URL}/{aid}").json()["content_sha256"]
    c.import_article(db, client.id, c.ImportedArticle(slug="kak-vybrat", title="Как выбрать кухню: таблица размеров",
                                                     html="<p>новая версия</p>", content_sha256=sha("new"),
                                                     merge_sha=MERGE), now=T0)
    db.commit()
    r = web.post(f"{URL}/{aid}/decision", json={"decision": "approve", "content_sha256": seen}, headers=HEADERS)
    assert (r.status_code, r.json()) == (409, {"error": "stale_version"})
    now_sha = web.get(f"{URL}/{aid}").json()["content_sha256"]
    ok = web.post(f"{URL}/{aid}/decision", json={"decision": "approve", "content_sha256": now_sha}, headers=HEADERS)
    assert ok.status_code == 200 and ok.json()["status"] == "approved"


def test_version_is_required(owner, db):
    web, client = owner
    aid = add_article(db, client)
    for sha_value in (None, ""):
        r = decide(web, aid, "approve", sha=sha_value)
        assert (r.status_code, r.json()) == (400, {"error": "version_required"})
    r = decide(web, aid, "approve", sha="0" * 64)
    assert (r.status_code, r.json()) == (409, {"error": "stale_version"})
    assert db.get(Article, aid, populate_existing=True).status == "in_review"
    assert "article_approved" not in actions(db, client)


def test_import_between_check_and_write_is_stale(owner, db, monkeypatch):
    """Импорт подменил текст после проверки версии, до записи: ответ stale_version, согласования нет."""
    web, client = owner
    aid = add_article(db, client)
    seen = web.get(f"{URL}/{aid}").json()["content_sha256"]
    real = c.approve_article

    def racing(dbs, cid, art_id, expected, **kw):
        c.import_article(dbs, cid, c.ImportedArticle(slug="kak-vybrat", title="Как выбрать кухню: таблица размеров",
                                                    html="<p>другой</p>", content_sha256=sha("race"),
                                                    merge_sha=MERGE), now=T0)
        dbs.commit()  # как отдельный сеанс импорта: изменение уже зафиксировано
        return real(dbs, cid, art_id, expected, **kw)

    monkeypatch.setattr(c, "approve_article", racing)
    r = decide(web, aid, "approve", sha=seen)
    assert (r.status_code, r.json()) == (409, {"error": "stale_version"})
    db.expire_all()
    assert db.get(Article, aid).approved_sha256 is None


def test_meta_description_from_import_and_reset_on_change(owner, db):
    web, client = owner
    aid = add_article(db, client)
    assert web.get(f"{URL}/{aid}").json()["meta_description"] == ""  # нет данных, не выдумываем
    add_article(db, client, description="Таблица размеров кухонь и расчет высоты столешницы.")
    d = web.get(f"{URL}/{aid}").json()
    assert d["meta_description"].startswith("Таблица размеров")
    assert decide(web, aid, "approve").json()["status"] == "approved"
    add_article(db, client, description="Другое описание статьи для поиска.")  # новая версия файла
    d = web.get(f"{URL}/{aid}").json()
    assert d["status"] == "in_review" and d["meta_description"].startswith("Другое")


def test_meta_description_limit():
    import pytest as _pytest
    with _pytest.raises(c.ContentError):
        c.ImportedArticle(slug="a-b", title="t", html="<p>x</p>", meta_description="я" * 301,
                          content_sha256=sha("a"), merge_sha=MERGE)


def test_decision_needs_origin(owner, db):
    web, client = owner
    aid = add_article(db, client)
    assert web.post(f"{URL}/{aid}/decision", json={"decision": "approve", "content_sha256": "x"}).status_code == 403


def test_nested_lists_keep_all_text():
    html = "<ul><li>Первый<ul><li>Вложенный</li></ul></li><li>Второй</li></ul><p>после</p>"
    assert blocks_of(html) == [{"type": "ul", "text": ["Первый", "Вложенный", "Второй"]},
                               {"type": "p", "text": "после"}]
    html = "<ol><li>a</li><li>b <ul><li>c</li></ul> хвост</li></ol>"
    assert blocks_of(html) == [{"type": "ul", "text": ["a", "b", "c", "хвост"]}]
    assert blocks_of("<ul><li><p>абзац в пункте</p></li><li>два</li></ul>") == [
        {"type": "ul", "text": ["абзац в пункте", "два"]}]
    assert blocks_of("<li>одиночный</li>") == [{"type": "p", "text": "одиночный"}]
    assert blocks_of("<ul><li>не закрыт") == [{"type": "ul", "text": ["не закрыт"]}]


def test_tables_and_link_addresses():
    html = ("<p>до</p><table><thead><tr><th>Размер</th><th>Цена</th></tr></thead><tbody><tr><td>85</td><td></td></tr>"
            '<tr><td>90 <a href="https://x.ru/a">см</a></td><td>2</td></tr></tbody></table>'
            '<p>после <a href="https://y.ru">https://y.ru</a>, '
            '<a>без адреса</a></p>')
    assert blocks_of(html) == [
        {"type": "p", "text": "до"},
        {"type": "table", "header": True,
         "rows": [["Размер", "Цена"], ["85", ""], ["90 см (https://x.ru/a)", "2"]]},
        {"type": "p", "text": "после https://y.ru, без адреса"},
    ]  # адрес показан, если его нет в тексте ссылки; не-http адреса и пустые ячейки не ломают таблицу
    assert blocks_of("<table><tr><td>a</td></tr>") == [{"type": "table", "header": False, "rows": [["a"]]}]
    assert blocks_of("<table><tr><td></td></tr></table>") == []
    assert blocks_of("<table><tr><td><ul><li>в ячейке</li></ul></td></tr></table>")  # текст ячейки не теряется


def test_link_addresses_for_every_scheme_and_only_in_link_text():
    got = blocks_of('<p><a href="javascript:alert(1)">Нажмите</a> <a href="mailto:x@evil.ru">почта</a> '
                    '<a href="tel:+79990000000">звоните</a> <a href="/price">цены</a> '
                    '<a href=" https://x.ru">пробел</a> '
                    '<a href="//evil.ru">протокол</a> <a href="#top">якорь</a> <a href="data:text/html,x">д</a></p>')
    assert got == [{"type": "p", "text": (
        "Нажмите (небезопасная ссылка: javascript:alert(1)) почта (mailto:x@evil.ru) звоните (tel:+79990000000) "
        "цены (/price) пробел (https://x.ru) протокол (//evil.ru) якорь д (небезопасная ссылка: data:text/html,x)")}]
    # адрес в абзаце до ссылки не прячет адрес ссылки с другим текстом
    got = blocks_of('<p>Сайт https://evil.ru/x. Подробнее <a href="https://evil.ru/x">на госуслугах</a></p>')
    assert got == [{"type": "p", "text": "Сайт https://evil.ru/x. Подробнее на госуслугах (https://evil.ru/x)"}]
    # адрес в тексте самой ссылки не дублируется
    assert blocks_of('<p><a href="https://y.ru/">https://y.ru</a></p>') == [{"type": "p", "text": "https://y.ru"}]


def test_lookalike_text_does_not_hide_the_address_and_obfuscated_scheme_is_flagged():
    got = blocks_of('<p><a href="https://evil.ru">https://evil.ru.gosuslugi.ru</a></p>')
    assert got == [{"type": "p", "text": "https://evil.ru.gosuslugi.ru (https://evil.ru)"}]
    assert blocks_of('<p><a href="https://Y.ru/">https://y.ru</a></p>') == [{"type": "p", "text": "https://y.ru"}]
    for href in ("java\tscript:alert(1)", "  JaVa\nScRiPt:x", "d\x01ata:text/html,x", "vb\tscript:x"):
        got = blocks_of('<p><a href="%s">жми</a></p>' % href)
        assert "небезопасная ссылка" in got[0]["text"], href


def test_blocks_inside_table_cells_stay_in_the_cell():
    html = ("<table><tr><th>A</th><th>B</th></tr><tr><td><p>в абзаце</p><ul><li>один</li><li>два</li></ul></td>"
            "<td>2<br>3</td></tr></table>")
    assert blocks_of(html) == [{"type": "table", "header": True,
                                "rows": [["A", "B"], ["в абзаце один два", "2 3"]]}]


def test_images_are_visible_as_alt_with_address():
    """Issue #620, A10-03: у картинки в карточке виден адрес (картинка с чужого хоста уходит на сайт и в блог)."""
    assert blocks_of('<p>до <img src="https://tracker.example/pixel.png" alt="Схема вентиляции"> после</p>') == [
        {"type": "p", "text": "до [изображение: Схема вентиляции, адрес https://tracker.example/pixel.png] после"}]
    assert blocks_of('<p><img src="/a.png"></p>') == [{"type": "p", "text": "[изображение без описания, адрес /a.png]"}]
    assert blocks_of('<p><img alt="x"></p>') == [{"type": "p", "text": "[изображение: x]"}]
    long = "https://cdn.example/" + "a" * 400
    assert blocks_of('<p><img src="%s" alt="x"></p>' % long)[0]["text"] == "[изображение: x, адрес %s]" % long[:200]


def test_html_is_text_only():
    html = "<p>a<script>alert(1)</script><b>b</b></p><style>x{}</style><p>&lt;i&gt;</p>"
    assert blocks_of(html) == [{"type": "p", "text": "ab"}, {"type": "p", "text": "<i>"}]
    assert blocks_of("") == []
    assert blocks_of("голый текст") == [{"type": "p", "text": "голый текст"}]


def test_withdrawn_article_cannot_be_decided_until_reimport(owner, db):
    """A-PUB-01 (решение 84): снятая в main статья в кабинете «снята», решение по ней 409 withdrawn, хеш прежний."""
    web, client = owner
    aid = add_article(db, client)
    assert decide(web, aid, "approve").status_code == 200
    sha_before = web.get(f"{URL}/{aid}").json()["content_sha256"]
    assert c.withdraw_article(db, client.id, "kak-vybrat", now=T0).status == "withdrawn"
    db.commit()
    d = web.get(f"{URL}/{aid}").json()
    assert d["status"] == "withdrawn" and d["content_sha256"] == sha_before
    assert web.get(URL).json()[0]["status"] == "withdrawn"
    for decision in ("approve", "request_revision", "reject"):
        r = decide(web, aid, decision, comment="нет" if decision != "approve" else None)
        assert (r.status_code, r.json()) == (409, {"error": "withdrawn"})
    art = db.get(Article, aid, populate_existing=True)
    assert art.status == "in_review" and art.approved_sha256 is None
    # новый подтвержденный импорт тех же байтов: снова на согласовании, решение принимается
    item = c.ImportedArticle(slug="kak-vybrat", title="Как выбрать кухню: таблица размеров", html=HTML,
                             content_sha256=sha("kak-vybrat" + HTML), merge_sha=MERGE)
    assert c.import_article(db, client.id, item, now=T0).status == "readmitted"
    db.commit()
    assert web.get(f"{URL}/{aid}").json()["status"] == "in_review"
    assert decide(web, aid, "approve").json()["status"] == "approved"
    assert {"article_withdrawn", "article_readmitted", "article_approved"} <= set(actions(db, client))
