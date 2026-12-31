"""«Что отправить клиенту» (client_asks): что просим, что нет, отправка в группу, файл. Настоящего Telegram нет."""
import uuid
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient
from helpers import ORIGIN, sign_in
from notify_support import configure_bot, fail, make_chat
from sqlalchemy import delete, select, update
from test_client_stage import make
from test_search_problems import problem, snap

from echo_api import client_asks, clients_routes, search_problems, site_probe, tg_channel, webmaster_sitemap
from echo_api import yandex_oauth as y
from echo_api.admin_routes import get_notify_transport
from echo_api.main import app
from echo_api.models import (
    AppUser,
    AuditLog,
    Brief,
    Client,
    ClientBlog,
    CompanyProfileChange,
    CompanyProfileDraft,
    CompanyProfileRun,
    Membership,
    NotifyChat,
    SearchProblem,
    Site,
    SitePlan,
    SiteProbe,
    WmSnapshot,
    WmSync,
    now,
)

H = {"Origin": ORIGIN}
HOST = "https:kuhni.example:443"
GROUP = -1001234567890


@pytest.fixture
def kuhni(web, db, tg, monkeypatch):
    """Сотрудник владеет проектом клиента; карты сайта нет, Яндекс говорит о том же."""
    monkeypatch.setenv("ECHO_SUPERADMIN_YANDEX_LOGIN", "ivan")
    sign_in(web)
    cid = make(db, "Кухни", url="https://kuhni.example")
    db.execute(update(Site).where(Site.client_id == cid).values(engine="other", webmaster_host_id=HOST))
    db.add(WmSync(client_id=cid, host_id=HOST, read_status="not_found"))
    user = db.scalar(select(AppUser.id).where(AppUser.yandex_login == "ivan"))
    db.execute(delete(Membership).where(Membership.client_id == cid))
    db.add(Membership(user_id=user, client_id=cid, role="owner"))
    db.commit()
    configure_bot(db, tg)
    app.dependency_overrides[get_notify_transport] = lambda: tg.transport
    tg.calls.clear()
    yield cid
    app.dependency_overrides.pop(get_notify_transport, None)


def trouble(db, cid, code, subject=HOST, engine="yandex", at=None, first=None):
    at = at or now()
    db.add(SearchProblem(client_id=cid, engine=engine, code=code, subject=subject, first_seen=first or at,
                         last_seen=at))
    db.commit()


def url(cid, tail=""):
    return "/api/admin/clients/%s/asks%s" % (cid, tail)


def codes(db, cid, at=None):
    db.expire_all()
    return [a.code for a in client_asks.found(db, [cid], at)[cid]]


def group(db, cid, tg=GROUP, **kw):
    return make_chat(db, db.get(Client, cid), tg, chat_type="supergroup", title="Кухни и Echo AI", **kw)


def send(web, cid, chat, what=("sitemap",), version=None):
    version = version or web.get(url(cid)).json()["version"]
    return web.post(url(cid, "/telegram"), json={"chat_id": str(chat.id), "codes": list(what), "version": version},
                    headers=H)


# ---------- что просим ----------

def test_sitemap_is_asked_only_when_there_is_none(db, kuhni):
    assert codes(db, kuhni) == ["sitemap"]
    db.execute(update(WmSync).values(read_status="ok"))  # карта есть: в Вебмастер отправим сами, клиента не трогаем
    db.commit()
    trouble(db, kuhni, "NO_SITEMAPS")
    assert codes(db, kuhni) == []
    db.execute(update(WmSync).values(read_status="empty"))
    db.commit()
    assert codes(db, kuhni) == ["sitemap"]
    assert codes(db, kuhni, now() + timedelta(days=8)) == []  # старое чтение: могли уже исправить


def test_yandex_uses_a_sitemap_we_did_not_find(db, kuhni):
    snap(db, kuhni, "diagnostics", {"problems": [problem("NO_SITEMAPS", state="ABSENT")]}, host=HOST)
    assert codes(db, kuhni) == []
    trouble(db, kuhni, "NO_SITEMAPS")
    assert codes(db, kuhni) == ["sitemap"]


@pytest.mark.parametrize(("code", "ask"), sorted(client_asks.YANDEX.items()))
def test_every_reason_becomes_one_clear_ask(db, kuhni, code, ask):
    db.execute(delete(WmSync))
    trouble(db, kuhni, code)
    found, = client_asks.found(db, [kuhni])[kuhni]
    assert found.code == ask and found.steps and "kuhni.example" in (found.forward or "")
    words = {"domain": "домен", "unavailable": "не открывается", "ssl": "сертификат", "threats": "угроз",
             "robots": "закрыт от Яндекса", "sitemap_errors": "ошибки", "pages": "Часть страниц", "slow": "медленно"}
    assert words[ask] in found.title


@pytest.mark.parametrize("code", ["DUPLICATE_PAGES", "removed:LOW_QUALITY", "removed:NO_INDEX", "SOFT_404",
                                  "NO_ROBOTS_TXT", "DISALLOWED_URLS_ALERT"])
def test_what_we_do_ourselves_is_not_asked(db, kuhni, code):
    db.execute(delete(WmSync))
    trouble(db, kuhni, code)
    assert codes(db, kuhni) == []


def test_old_closed_foreign_and_stopped_are_not_asked(db, kuhni):
    db.execute(delete(WmSync))
    trouble(db, kuhni, "SSL_CERTIFICATE_ERROR")
    assert codes(db, kuhni) == ["ssl"]
    assert codes(db, kuhni, now() + timedelta(days=8)) == []
    db.execute(update(SearchProblem).values(subject="https:old.example:443"))
    db.commit()
    assert codes(db, kuhni) == []
    db.execute(update(SearchProblem).values(subject=HOST, resolved_at=now()))
    db.commit()
    assert codes(db, kuhni) == []
    db.execute(update(SearchProblem).values(resolved_at=None))
    db.execute(update(Client).where(Client.id == kuhni).values(status="suspended"))
    db.commit()
    assert codes(db, kuhni) == []


def test_site_that_opens_again_is_not_reported_as_down(db, kuhni):
    db.execute(delete(WmSync))
    trouble(db, kuhni, "MAIN_PAGE_ERROR", first=now() - timedelta(days=2))
    probe = SiteProbe(client_id=kuhni, host="kuhni.example", result={"status": "ok"},
                      result_at=now() - timedelta(days=1))
    db.add(probe)
    db.commit()
    assert codes(db, kuhni) == []
    probe.result_at = now() - timedelta(days=2, hours=1)  # проверяли до жалобы Яндекса
    db.commit()
    assert codes(db, kuhni) == ["unavailable"]
    probe.result, probe.result_at = {"status": "no_data"}, now()
    db.commit()
    assert codes(db, kuhni) == ["unavailable"]


def test_address_that_is_not_found_is_asked_from_client(db, kuhni):
    db.execute(delete(WmSync))
    month_ago = now() - timedelta(days=30)
    plan = SitePlan(client_id=kuhni, host="kuhni.example", site_url="https://kuhni.example", started_at=month_ago,
                    finished_at=month_ago, running=False,
                    result={"status": "no_data", "reason": site_probe.DNS_MISSING})
    other = make(db, "Соседи", url="https://sosedi.example")  # чужие проверки и пробы в просьбы этого клиента не идут
    db.add_all([plan, SitePlan(client_id=other, host="sosedi.example", site_url="https://sosedi.example",
                               started_at=month_ago, running=False,
                               result={"status": "no_data", "reason": site_probe.DNS_MISSING}),
                SiteProbe(client_id=other, host="sosedi.example", result={"status": "ok"}, result_at=now())])
    db.commit()
    assert codes(db, kuhni) == ["address"]
    ask, = client_asks.found(db, [kuhni])[kuhni]
    assert "kuhni.example" in ask.why and any("оплачен" in x for x in ask.steps)
    advice(db, kuhni, "PRESENT", "PRESENT")
    assert codes(db, kuhni) == ["address"]  # в карточку и Вебмастер впишут этот же адрес: сначала верный
    db.execute(delete(WmSnapshot))
    db.commit()
    trouble(db, kuhni, "DNS_ERROR")  # о домене уже просим по словам Яндекса: одной просьбы хватит
    assert codes(db, kuhni) == ["domain"]
    db.execute(delete(SearchProblem))
    probe = SiteProbe(client_id=kuhni, host="kuhni.example", result={"status": "ok"},
                      result_at=month_ago - timedelta(days=1))
    db.add(probe)
    db.commit()
    assert codes(db, kuhni) == ["address"]  # открывался до той проверки
    probe.result_at = month_ago + timedelta(days=1)
    for host, result in (("drugoy.example", {"status": "ok"}), ("kuhni.example", {"status": "no_data"}),
                         ("kuhni.example", None)):
        probe.host, probe.result = host, result
        db.commit()
        assert codes(db, kuhni) == ["address"]  # открылся не этот сайт или не открылся
    db.execute(update(SiteProbe).where(SiteProbe.client_id == other).values(host="kuhni.example"))
    db.commit()
    assert codes(db, kuhni) == ["address"]  # удачная проба соседа того же адреса не наша
    probe.host, probe.result = "kuhni.example", {"status": "ok"}
    db.commit()
    assert codes(db, kuhni) == []  # с тех пор открылся, пусть и давно
    db.delete(probe)
    db.commit()
    for change in ({"reason": "Сайт не ответил вовремя"}, {"status": "ok"}):
        plan.result = {"status": "no_data", "reason": site_probe.DNS_MISSING, **change}
        db.commit()
        assert codes(db, kuhni) == []
    plan.result = {"status": "no_data", "reason": site_probe.DNS_MISSING}
    plan.site_url = "https://old.kuhni.example"  # адрес уже сменили: ждем проверку нового
    db.commit()
    assert codes(db, kuhni) == []


def test_address_ask_for_constructor_does_not_mention_domain_payment():
    ask = client_asks._build("address", "tilda", "kuhni.tilda.ws")
    assert not any("оплачен" in x for x in ask.steps)


def test_site_is_named_in_letters():
    assert client_asks.site_name(Site(url="https://xn--80atjc.xn--p1ai/")) == "окна.рф"


def test_blog_record_is_asked_with_its_value(db, kuhni):
    db.execute(delete(WmSync))
    db.add(ClientBlog(client_id=kuhni, host="blog.kuhni.example", verify_token="t" * 32, enabled=True))
    db.commit()
    found, = client_asks.found(db, [kuhni])[kuhni]
    assert found.code == "dns" and "blog.kuhni.example" in found.why
    assert any("имя blog, значение" in x for x in found.steps)


def test_google_reasons_never_appear(web, db, kuhni):
    """Решение 110: причину Google не видит ни сотрудник без кабинета, ни Telegram."""
    db.execute(update(Site).values(gsc_site_url="sc-domain:kuhni.example"))
    for code in search_problems.GOOGLE_TEXTS:
        trouble(db, kuhni, code, subject="sc-domain:kuhni.example", engine="google")
    body = web.get(url(kuhni))
    assert [i["code"] for i in body.json()["items"]] == ["sitemap"] and "oogle" not in body.text


def test_steps_follow_the_engine(db, kuhni):
    said = {}
    for engine in ("wordpress", "tilda", "bitrix", "static", "unknown"):
        db.execute(update(Site).values(engine=engine))
        db.commit()
        said[engine] = client_asks.found(db, [kuhni])[kuhni][0]
    assert any("Чтение" in x for x in said["wordpress"].steps) and said["wordpress"].forward is None
    assert any("Опубликуйте" in x for x in said["tilda"].steps) and said["tilda"].forward is None
    assert "sitemap.xml" in said["bitrix"].forward and said["bitrix"] == said["static"] == said["unknown"]


def test_any_single_ask_fits_one_message():
    for engine in ("wordpress", "tilda", "other"):
        for code in client_asks.ORDER:
            if (ask := client_asks._build(code, engine, "очень-длинное-имя-сайта.example")) is not None:
                assert len(client_asks.message("очень-длинное-имя-сайта.example", [ask])) < 1500


# ---------- экран ----------

def test_list_and_card_show_what_to_send(web, db, kuhni, monkeypatch):
    row = next(i for i in web.get("/api/admin/clients").json()["items"] if i["id"] == str(kuhni))
    card = web.get("/api/admin/clients/%s/overview" % kuhni).json()["row"]
    assert row["asks"] == card["asks"] == [{"code": "sitemap", "title": "На сайте нет карты сайта"}]
    db.execute(update(Client).where(Client.id == kuhni).values(test=True))
    db.commit()
    row = next(i for i in web.get("/api/admin/clients?view=tests").json()["items"] if i["id"] == str(kuhni))
    assert row["asks"] == []

    def broken(*_):
        raise RuntimeError

    monkeypatch.setattr(clients_routes.client_asks, "briefly", broken)
    assert web.get("/api/admin/clients/%s/overview" % kuhni).json()["row"]["asks"] is None


def test_colleague_reads_and_downloads_but_does_not_send(web, db, gw, tg, kuhni):
    chat = group(db, kuhni)
    gw.info = y.YandexUser("3003", "olga", "Ольга")
    olga = TestClient(app, follow_redirects=False)
    sign_in(olga, "code-2")
    assert olga.get(url(kuhni)).json() == {"error": "admin_only"}
    web.post("/api/admin/admins", json={"login": "olga"}, headers=H)
    sign_in(olga)  # выдача роли закрыла прежний сеанс
    seen = olga.get(url(kuhni)).json()
    assert (seen["can_send"], seen["groups"], len(seen["items"])) == (False, [], 1)
    pdf = olga.get(url(kuhni, ".pdf"), params={"version": seen["version"], "codes": ["sitemap"]})
    assert pdf.status_code == 200 and pdf.content.startswith(b"%PDF") and pdf.headers["cache-control"] == "no-store"
    assert send(olga, kuhni, chat).json() == {"error": "owner_only"} and tg.sent() == []
    uid = db.scalar(select(AppUser.id).where(AppUser.yandex_login == "olga"))
    web.put("/api/admin/admins/%s/sections" % uid, json={"sections": []}, headers=H)
    assert olga.get(url(kuhni)).json() == {"error": "section_closed"}
    assert web.get(url(uuid.uuid4())).status_code == 404


# ---------- отправка ----------

def test_group_gets_exactly_what_was_shown(web, db, tg, kuhni):
    trouble(db, kuhni, "SSL_CERTIFICATE_ERROR")
    chat = group(db, kuhni, tg_thread_id=77)
    shown = web.get(url(kuhni)).json()
    assert (shown["can_send"], shown["bot"]) == (True, True) and shown["groups"][0]["title"] == "Кухни и Echo AI"
    r = send(web, kuhni, chat)
    assert (r.status_code, r.json()) == (200, {"result": "sent"})
    body, = tg.sent()
    said = body["rich_message"]["html"]
    ask = next(i for i in shown["items"] if i["code"] == "sitemap")
    assert (int(body["chat_id"]), body["message_thread_id"]) == (GROUP, 77)
    assert all(x in said for x in (ask["why"], *ask["steps"], ask["forward"])) and "ертификат" not in said
    log = db.scalars(select(AuditLog).where(AuditLog.action.in_((client_asks.SEND, client_asks.RESULT)))
                     .order_by(AuditLog.id)).all()
    assert [a.action for a in log] == [client_asks.SEND, client_asks.RESULT] and log[1].detail["result"] == "sent"
    assert "kuhni" not in str([a.detail for a in log])  # в журнале ни текста, ни адреса
    after = web.get(url(kuhni)).json()
    assert {i["code"]: bool(i["sent_at"]) for i in after["items"]} == {"sitemap": True, "ssl": False}
    # второе нажатие и второй сотрудник не шлют то же самое; в строке списка осталась неотправленная просьба
    assert send(web, kuhni, chat).json() == {"error": "already_sent"} and len(tg.sent()) == 1
    assert [a["code"] for a in client_asks.briefly(db, [kuhni])[kuhni]] == ["ssl"]
    assert [a["code"] for a in client_asks.briefly(db, [kuhni], now() + timedelta(days=6, hours=23))[kuhni]] == ["ssl"]
    db.execute(update(WmSync).values(updated_at=now() + timedelta(days=5)))
    db.commit()
    assert "sitemap" in [a["code"] for a in client_asks.briefly(db, [kuhni], now() + timedelta(days=7, hours=1))[kuhni]]


def test_what_changed_on_the_way_is_shown_first(web, db, tg, kuhni):
    chat = group(db, kuhni)
    seen = web.get(url(kuhni)).json()["version"]
    db.execute(update(Site).values(engine="tilda"))
    db.commit()
    assert send(web, kuhni, chat, version=seen).json() == {"error": "asks_changed"}
    assert web.get(url(kuhni, ".pdf"), params={"version": seen, "codes": ["sitemap"]}).json() == {
        "error": "asks_changed"}
    assert send(web, kuhni, chat, what=["ssl"]).json() == {"error": "asks_changed"}
    assert send(web, kuhni, chat, what=[]).status_code == 422 and tg.sent() == []


@pytest.mark.parametrize(("change", "error"), [
    ({"chat_type": "private", "tg_chat_id": 555}, "not_group"), ({"chat_type": "channel"}, "not_group"),
    ({"status": "blocked"}, "chat_stopped"), ({"paused_at": now()}, "chat_paused"),
])
def test_only_a_living_group_of_this_client(web, db, tg, kuhni, change, error):
    chat = group(db, kuhni)
    db.execute(update(NotifyChat).values(**change))
    db.commit()
    assert send(web, kuhni, chat).json() == {"error": error} and tg.sent() == []


def test_foreign_and_shared_groups_are_refused(web, db, tg, kuhni):
    other = make(db, "Двери", url="https://dveri.example")
    foreign = group(db, other)
    assert send(web, kuhni, foreign).status_code == 404
    mine = group(db, kuhni)  # та же группа привязана и к другому сайту
    assert send(web, kuhni, mine).json() == {"error": "group_busy"} and tg.sent() == []


@pytest.mark.parametrize(("answers", "status", "error"), [
    ([fail(403, "Forbidden: bot was kicked"), fail(403, "Forbidden: bot was kicked")], 409, "chat_refused"),
    ([fail(429, "Too Many Requests", retry_after=5)], 503, "telegram_unavailable"),
])
def test_refusal_can_be_repeated_at_once(web, db, tg, kuhni, answers, status, error):
    chat = group(db, kuhni)
    tg.on("sendRichMessage", answers[0])
    if len(answers) > 1:
        tg.on("sendMessage", answers[1])
    r = send(web, kuhni, chat)
    assert (r.status_code, r.json()) == (status, {"error": error})
    assert web.get(url(kuhni)).json()["items"][0]["sent_at"] is None
    assert send(web, kuhni, chat).json() == {"result": "sent"}


def test_lost_answer_is_not_repeated(web, db, tg, kuhni):
    chat = group(db, kuhni)
    tg.on("sendRichMessage", (502, b"bad gateway"))
    assert send(web, kuhni, chat).json() == {"result": "unknown"}
    assert web.get(url(kuhni)).json()["items"][0]["sent_at"] and len(tg.sent()) == 1
    assert send(web, kuhni, chat).json() == {"error": "already_sent"} and len(tg.sent()) == 1


def test_plain_text_when_telegram_refuses_the_layout(web, db, tg, kuhni):
    chat = group(db, kuhni)
    tg.on("sendRichMessage", fail(400, "Bad Request: can't parse"))
    assert send(web, kuhni, chat).json() == {"result": "sent"}
    plain = tg.sent()[-1]["text"]
    assert plain.startswith("Нужна ваша помощь с сайтом kuhni.example") and "Текст для пересылки:" in plain


def test_attempt_is_recorded_before_telegram_and_no_locks_are_held(web, db, tg, kuhni):
    from echo_api.database import session_factory
    chat = group(db, kuhni)
    seen = {}

    def look():
        with session_factory()() as other:
            seen["log"] = other.scalar(select(AuditLog.action).where(AuditLog.action == client_asks.SEND))
            seen["chat"] = other.scalar(select(NotifyChat.id).with_for_update(nowait=True))

    real = tg.transport

    def transport(path, body, *a):
        look()
        return real(path, body, *a)

    app.dependency_overrides[get_notify_transport] = lambda: transport
    assert send(web, kuhni, chat).json() == {"result": "sent"}
    assert seen == {"log": client_asks.SEND, "chat": chat.id}


def test_too_long_and_busy_channel_send_nothing(web, db, tg, kuhni, monkeypatch):
    chat = group(db, kuhni)
    monkeypatch.setattr(tg_channel._SLOTS, "acquire", lambda blocking: False)
    r = send(web, kuhni, chat)
    assert (r.status_code, r.json()) == (503, {"error": "telegram_unavailable"})
    monkeypatch.setattr(client_asks, "OUTRO", "х" * 4000)
    assert send(web, kuhni, chat).json() == {"error": "too_long"}
    assert tg.sent() == [] and db.scalar(select(AuditLog.id).where(AuditLog.action == client_asks.SEND)) is None


# ---------- что нашла самопроверка ----------

def test_ask_is_not_repeated_in_another_set(web, db, tg, kuhni):
    chat = group(db, kuhni)
    assert send(web, kuhni, chat).json() == {"result": "sent"}
    trouble(db, kuhni, "SSL_CERTIFICATE_ERROR")
    assert send(web, kuhni, chat, what=("sitemap", "ssl")).json() == {"error": "already_sent"}
    assert send(web, kuhni, chat, what=("ssl",)).json() == {"result": "sent"}
    items = {i["code"]: i for i in web.get(url(kuhni)).json()["items"]}
    assert items["sitemap"]["recent"] and items["sitemap"]["confirmed"]
    db.execute(update(AuditLog).values(created_at=AuditLog.created_at - timedelta(hours=25)))
    db.commit()  # через сутки повторить можно, но сама просьба не отмечена
    assert {i["code"]: i["recent"] for i in web.get(url(kuhni)).json()["items"]} == {"sitemap": True, "ssl": True}
    assert send(web, kuhni, chat, what=("sitemap", "ssl")).json() == {"result": "sent"}


def test_hidden_neighbour_still_makes_the_group_busy(web, db, gw, tg, kuhni):
    gw.info = y.YandexUser("3003", "olga", "Ольга")
    olga = TestClient(app, follow_redirects=False)
    sign_in(olga, "code-2")
    web.post("/api/admin/admins", json={"login": "olga"}, headers=H)
    sign_in(olga)  # выдача роли закрыла прежний сеанс
    user = db.scalar(select(AppUser.id).where(AppUser.yandex_login == "olga"))
    db.execute(update(Membership).where(Membership.client_id == kuhni).values(user_id=user))
    group(db, make(db, "Двери", url="https://dveri.example"))
    db.execute(update(Client).where(Client.id != kuhni, Client.name == "Двери").values(hidden=True))
    db.commit()
    r = send(olga, kuhni, group(db, kuhni))
    assert r.json() == {"error": "group_busy"} and tg.sent() == []


def test_unknown_outcome_is_not_shown_as_sent(web, db, tg, kuhni):
    tg.on("sendRichMessage", (502, b"bad gateway"))
    assert send(web, kuhni, group(db, kuhni)).json() == {"result": "unknown"}
    item, = web.get(url(kuhni)).json()["items"]
    assert (bool(item["sent_at"]), item["confirmed"], item["recent"]) == (True, False, True)
    later = client_asks.view(db, kuhni, now() + timedelta(hours=25))["items"][0]
    assert later["recent"] is False and client_asks.briefly(db, [kuhni], now() + timedelta(hours=25))[kuhni]


def test_group_that_became_a_supergroup_is_followed(web, db, tg, kuhni):
    chat = group(db, kuhni, tg=-77)
    db.execute(update(NotifyChat).values(chat_type="group"))
    db.commit()
    moved = fail(400, "Bad Request: group chat was upgraded", migrate_to_chat_id=GROUP)
    tg.on("sendRichMessage", moved)
    tg.on("sendMessage", moved)
    assert send(web, kuhni, chat).json() == {"error": "chat_moved"}
    assert send(web, kuhni, chat).json() == {"result": "sent"} and int(tg.sent()[-1]["chat_id"]) == GROUP


def test_revoked_token_is_not_blamed_on_the_group(web, db, tg, kuhni):
    tg.on("sendRichMessage", fail(401, "Unauthorized"))
    tg.on("sendMessage", fail(401, "Unauthorized"))
    assert send(web, kuhni, group(db, kuhni)).json() == {"error": "telegram_unavailable"}


def test_some_failing_pages_are_not_a_dead_site(db, kuhni):
    db.execute(delete(WmSync))
    trouble(db, kuhni, "URL_ALERT_5XX", at=now() - timedelta(hours=2))
    db.add(SiteProbe(client_id=kuhni, host="kuhni.example", result={"status": "ok"}, result_at=now()))
    db.commit()
    ask, = client_asks.found(db, [kuhni])[kuhni]
    assert ask.code == "pages" and "Часть страниц" in ask.title


def test_builder_address_and_closed_site_ask_only_what_client_can_do(db, kuhni):
    trouble(db, kuhni, "DISALLOWED_IN_ROBOTS")
    assert codes(db, kuhni) == ["robots", "sitemap"]
    db.execute(update(Site).values(engine="tilda"))
    db.commit()
    assert codes(db, kuhni) == ["robots"]  # на Тильде про карту в том же сообщении были бы те же шаги
    db.execute(delete(WmSync))
    db.execute(update(SearchProblem).values(resolved_at=now()))
    db.execute(update(Site).values(url="https://kuhni.tilda.ws", engine="tilda"))
    db.commit()
    trouble(db, kuhni, "DNS_ERROR")
    trouble(db, kuhni, "SSL_CERTIFICATE_ERROR")
    assert codes(db, kuhni) == []


def test_empty_answer_says_why(web, db, kuhni):
    db.execute(delete(WmSync))
    db.commit()
    assert web.get(url(kuhni)).json()["nothing"] == "no_data"
    snap(db, kuhni, "diagnostics", {"problems": []}, host=HOST)
    assert web.get(url(kuhni)).json()["nothing"] == "ok"
    db.execute(update(Client).where(Client.id == kuhni).values(status="suspended"))
    db.commit()
    assert web.get(url(kuhni)).json()["nothing"] == "held"


@pytest.mark.parametrize("mark", ["test", "internal", "archived"])
def test_own_projects_are_not_highlighted(web, db, kuhni, mark):
    values = {"test": {"test": True}, "internal": {"internal": True}, "archived": {"archived_at": now()}}[mark]
    values = {k: v for k, v in values.items() if hasattr(Client, k)}
    assert values, "поле переименовали"
    db.execute(update(Client).where(Client.id == kuhni).values(**values))
    db.commit()
    assert web.get("/api/admin/clients/%s/overview" % kuhni).json()["row"]["asks"] == []


def test_engine_steps_and_what_builder_owner_cannot_do():
    built = {(c, e): client_asks._build(c, e, "kuhni.example") for c in client_asks.ORDER
             if c not in ("dns", "blog_link", "facts", "sitemap_robots") for e in ("wordpress", "tilda", "other")}
    assert {k for k, v in built.items() if v is None} == {("slow", "tilda"), ("pages", "tilda")}
    said = {k: " ".join(v.steps) for k, v in built.items() if v}
    assert "/wp-admin" in said["sitemap", "wordpress"]
    for code in ("sitemap", "robots"):
        assert "Тильду" in said[code, "tilda"]
        assert "Перешлите текст ниже" in said[code, "other"]
    assert "Тильду" in said["sitemap_errors", "tilda"] and "Перешлите" in said["sitemap_errors", "wordpress"]
    assert said["robots", "wordpress"] == said["robots", "other"]  # галочка WordPress robots.txt не меняет


def test_neighbour_clients_do_not_mix(web, db, tg, kuhni):
    """Причины, отправленное и группы соседнего клиента не попадают в чужую строку."""
    other = make(db, "Двери", url="https://dveri.example")
    db.execute(update(Site).where(Site.client_id == other).values(engine="other", webmaster_host_id=HOST))
    db.commit()
    trouble(db, other, "SSL_CERTIFICATE_ERROR")
    group(db, other, tg=-1009999999999)
    assert codes(db, kuhni) == ["sitemap"] and codes(db, other) == ["ssl"]
    seen = web.get(url(kuhni)).json()
    assert seen["site"] == "kuhni.example" and seen["groups"] == []
    assert send(web, kuhni, group(db, kuhni)).json() == {"result": "sent"}
    brief = client_asks.briefly(db, [kuhni, other])
    assert brief[kuhni] == [] and [a["code"] for a in brief[other]] == ["ssl"]


def test_unlinked_group_is_not_offered_and_second_group_gets_its_own(web, db, tg, kuhni):
    first = group(db, kuhni)
    group(db, kuhni, tg=-1005555555555)
    assert send(web, kuhni, first).json() == {"result": "sent"}
    db.execute(update(NotifyChat).where(NotifyChat.id == first.id).values(status="unlinked"))
    db.commit()
    left, = web.get(url(kuhni)).json()["groups"]
    second = db.scalar(select(NotifyChat).where(NotifyChat.tg_chat_id == -1005555555555))
    assert left["id"] == str(second.id)
    assert send(web, kuhni, second).json() == {"result": "sent"}  # другим людям то же можно


def test_member_who_does_not_own_the_project_does_not_send(web, db, tg, kuhni):
    chat = group(db, kuhni)
    db.execute(update(Membership).where(Membership.client_id == kuhni).values(role="member"))
    db.commit()
    assert web.get(url(kuhni)).json()["can_send"] is False
    r = send(web, kuhni, chat)
    assert (r.status_code, r.json()) == (403, {"error": "owner_only"}) and tg.sent() == []


def test_google_row_with_a_yandex_code_is_ignored(db, kuhni):
    db.execute(delete(WmSync))
    trouble(db, kuhni, "SSL_CERTIFICATE_ERROR", engine="google")
    assert codes(db, kuhni) == []


def test_second_client_gets_its_own_text(web, db, kuhni):
    other = make(db, "Двери", url="https://dveri.example")
    user = db.scalar(select(AppUser.id).where(AppUser.yandex_login == "ivan"))
    db.execute(update(Site).where(Site.client_id == other).values(engine="other", webmaster_host_id="https:dveri:443"))
    db.add(Membership(user_id=user, client_id=other, role="owner"))
    db.add(WmSync(client_id=other, host_id="https:dveri:443", read_status="not_found"))
    db.commit()
    seen = web.get(url(other)).json()
    assert seen["head"].endswith("dveri.example") and "dveri.example" in seen["items"][0]["forward"]
    assert web.get(url(other, ".pdf"), params={"version": seen["version"], "codes": ["sitemap"]}).status_code == 200
    db.execute(delete(WmSync))
    snap(db, kuhni, "diagnostics", {"problems": []}, host=HOST)  # свежая проверка соседа не выдана за свою
    assert web.get(url(other)).json()["nothing"] == "no_data"


def test_old_checks_prove_nothing(db, kuhni):
    snap(db, kuhni, "diagnostics", {"problems": []}, host=HOST)
    assert codes(db, kuhni) == [] and client_asks.view(db, kuhni)["nothing"] == "ok"
    db.execute(update(WmSnapshot).values(fetched_at=now() - timedelta(days=4)))
    db.commit()
    assert codes(db, kuhni) == ["sitemap"]
    db.execute(delete(WmSync))
    db.commit()
    assert client_asks.view(db, kuhni)["nothing"] == "no_data"
    db.add(SiteProbe(client_id=kuhni, host="kuhni.example", result={"status": "ok"},
                     result_at=now() - timedelta(days=3, hours=1)))
    trouble(db, kuhni, "CONNECT_FAILED", first=now() - timedelta(days=5))
    assert codes(db, kuhni) == ["unavailable"]


def test_private_chat_is_not_listed_as_a_group(web, db, kuhni):
    make_chat(db, db.get(Client, kuhni), 555, chat_type="private", title="Личный")
    assert web.get(url(kuhni)).json()["groups"] == []


def test_blog_record_is_not_asked_when_nothing_to_do(db, kuhni):
    db.execute(delete(WmSync))
    blog = ClientBlog(client_id=kuhni, host="blog.kuhni.example", verify_token="t" * 32, enabled=False)
    db.add(blog)
    db.commit()
    assert codes(db, kuhni) == []
    db.execute(update(ClientBlog).values(enabled=True, verified_at=now(), verify_method="txt", dns_status="ok"))
    db.commit()
    assert codes(db, kuhni) == []
    db.execute(update(ClientBlog).values(dns_status=None, dns_problems=None))  # резолверы не ответили: ждем, не просим
    db.commit()
    assert codes(db, kuhni) == []
    db.execute(update(ClientBlog).values(dns_status="problem", dns_problems=["a_missing"]))
    db.commit()
    ask, = client_asks.found(db, [kuhni])[kuhni]
    assert any(x.startswith("Нужная запись: тип A") for x in ask.steps)


def test_probe_of_the_previous_address_does_not_count(db, kuhni):
    db.execute(delete(WmSync))
    trouble(db, kuhni, "CONNECT_FAILED", first=now() - timedelta(hours=2))
    db.add(SiteProbe(client_id=kuhni, host="staryj.example", result={"status": "ok"}, result_at=now()))
    db.commit()
    assert codes(db, kuhni) == ["unavailable"]


def test_project_handed_over_during_sending_is_not_written_to(web, db, tg, kuhni, monkeypatch):
    """Право проверено маршрутом, а до отправки проект передали: решает проверка под замком."""
    chat = group(db, kuhni)
    version = web.get(url(kuhni)).json()["version"]
    db.execute(delete(Membership).where(Membership.client_id == kuhni))
    db.commit()
    monkeypatch.setattr("echo_api.client_asks_routes._owns", lambda *_: True)
    assert send(web, kuhni, chat, version=version).status_code == 404 and tg.sent() == []


def test_group_without_digest_choice_gets_the_ask_but_not_after_stop(web, db, tg, kuhni):
    """Решение 51 о рассылках: разовую просьбу разрешает само нажатие владельца, а /stop держит и ее."""
    chat = group(db, kuhni, kinds=[])
    db.execute(update(NotifyChat).values(consent_at=None))
    db.commit()
    assert send(web, kuhni, chat).json() == {"result": "sent"}
    db.execute(update(NotifyChat).values(status="stopped"))
    db.execute(delete(AuditLog))
    db.commit()
    assert send(web, kuhni, chat).json() == {"error": "chat_stopped"} and len(tg.sent()) == 1


def advice(db, cid, card=None, region=None, **kw):
    rows = [problem(c, "RECOMMENDATION", s) for c, s in (("NOT_IN_SPRAV", card), ("NO_REGIONS", region)) if s]
    snap(db, cid, "diagnostics", {"problems": rows}, host=kw.pop("host", HOST), **kw)


@pytest.mark.parametrize(("card", "region", "want"), [
    ("PRESENT", "PRESENT", ["card", "region"]), ("PRESENT", "ABSENT", ["card"]),
    ("ABSENT", "PRESENT", ["region", "reviews"]),
    ("ABSENT", "ABSENT", ["reviews"]), ("UNDEFINED", "UNDEFINED", []), (None, None, [])])
def test_yandex_advice_becomes_an_ask_and_goes_away_itself(db, kuhni, card, region, want):
    advice(db, kuhni, card, region)
    assert codes(db, kuhni) == want
    assert not db.scalar(select(SearchProblem.code))  # это не причина непопадания в поиск
    advice(db, kuhni, "UNDEFINED", "ABSENT")
    assert codes(db, kuhni) == []


def test_old_and_foreign_advice_is_not_used(db, kuhni):
    db.execute(delete(WmSync))
    advice(db, kuhni, "PRESENT", "PRESENT", at=now() - timedelta(days=4))
    assert codes(db, kuhni) == []
    advice(db, kuhni, "ABSENT", "PRESENT", host="https:prezhniy.example:443")
    assert codes(db, kuhni) == []


@pytest.mark.parametrize(("card", "want", "words"), [
    ("PRESENT", ["card", "region"], ("yandex.ru/sprav", "«Россия»")),
    ("ABSENT", ["region", "reviews"], ("честный отзыв", "каждому заказчику"))])
def test_advice_is_sent_to_the_group_and_rests_for_ninety_days(web, db, tg, kuhni, card, want, words):
    db.execute(delete(WmSync))
    advice(db, kuhni, card, "PRESENT")
    assert send(web, kuhni, group(db, kuhni), want).json() == {"result": "sent"}
    assert all(w in str(tg.calls[-1]) for w in words)
    for days, again in ((1, False), (60, False), (91, True)):
        at = now() + timedelta(days=days)
        advice(db, kuhni, card, "PRESENT", at=at)
        assert [a["code"] for a in client_asks.briefly(db, [kuhni], at)[kuhni]] == (want if again else []), days


def test_reviews_are_highlighted_only_with_a_group_to_send_to(db, kuhni):
    db.execute(delete(WmSync))
    advice(db, kuhni, "ABSENT", "ABSENT")
    assert codes(db, kuhni) == ["reviews"] and client_asks.briefly(db, [kuhni])[kuhni] == []
    chat = group(db, kuhni)
    assert [a["code"] for a in client_asks.briefly(db, [kuhni])[kuhni]] == ["reviews"]
    chat.status = "unlinked"
    db.commit()
    assert client_asks.briefly(db, [kuhni])[kuhni] == []
    make_chat(db, db.get(Client, kuhni), 555, chat_type="private")
    assert client_asks.briefly(db, [kuhni])[kuhni] == []


def test_facts_are_asked_once_and_only_when_nobody_else_has_them(web, db, tg, kuhni):
    """Статье нужны сведения компании: сначала сайт и сотрудник, клиента просим последним и один раз."""
    db.add(Brief(client_id=kuhni, data={"services": "Кухни", "experience": " "}))
    db.add(CompanyProfileDraft(client_id=kuhni, host="kuhni.example"))
    db.commit()
    assert "facts" not in codes(db, kuhni)  # «О компании» еще не подтвердили: может, на сайте все есть
    db.execute(update(CompanyProfileDraft).values(confirmed_at=now()))
    site = db.scalar(select(Site.id).where(Site.client_id == kuhni))
    run = CompanyProfileRun(client_id=kuhni, site_id=site, host="kuhni.example", trigger="refresh", status="done",
                            extractor_version=9)
    db.add(run)
    db.commit()
    assert "facts" not in codes(db, kuhni)  # сайт читали правилами, которые примеров и вопросов не знали
    run.extractor_version, run.status = 10, "unavailable"
    db.commit()
    assert "facts" not in codes(db, kuhni)
    run.status, run.host = "partial", "prezhniy.example"
    db.commit()
    assert "facts" not in codes(db, kuhni)  # читали прежний сайт
    run.host = "kuhni.example"
    db.commit()
    assert codes(db, kuhni) == ["sitemap", "facts"]
    run.status = "done"
    db.commit()
    assert codes(db, kuhni) == ["sitemap", "facts"]
    old = db.scalar(select(Site.url).where(Site.client_id == kuhni))
    db.execute(update(Site).where(Site.client_id == kuhni).values(url="https://novyy.example/"))
    db.commit()
    assert "facts" not in codes(db, kuhni)  # адрес сменили, новый сайт еще не читали
    db.execute(update(Site).where(Site.client_id == kuhni).values(url=old))
    db.commit()
    db.execute(update(CompanyProfileDraft).values(confirmed_at=None))
    db.commit()
    assert "facts" not in codes(db, kuhni)  # сайт прочитан, а человек еще не подтвердил
    db.execute(update(CompanyProfileDraft).values(confirmed_at=now()))
    found = CompanyProfileChange(client_id=kuhni, field="facts", action="add", status="pending")
    db.add(found)
    db.commit()
    assert "facts" not in codes(db, kuhni)  # нашли на сайте, ждет сотрудника
    found.status = "rejected"
    db.commit()
    assert "facts" in codes(db, kuhni)  # находка не подошла: осталось спросить клиента
    found.field, found.status = "services", "pending"
    db.commit()
    assert "facts" in codes(db, kuhni)
    for field in ("experience", "facts"):
        db.execute(update(Brief).values(data={field: "Работаем с 2011 года"}))
        db.commit()
        assert "facts" not in codes(db, kuhni)
    db.execute(update(Brief).values(data={}))
    db.commit()
    shown = client_asks.view(db, kuhni)["items"][1]
    assert shown["code"] == "facts" and not shown["forward"] and "Имена, телефоны" in shown["steps"][-1]
    assert send(web, kuhni, group(db, kuhni), ["facts"]).json() == {"result": "sent"}
    for days in (1, 60, 91, 400):  # ответа и нового набора тем нет: test_facts_need
        rows = client_asks.briefly(db, [kuhni], now() + timedelta(days=days))[kuhni]
        assert "facts" not in [a["code"] for a in rows], days


# ---------- карта в robots.txt (Issue #2191) ----------

SITEMAP = "https://kuhni.example/sitemap.xml"


def refused(db, cid, *entries, status="yandex_unavailable", url=SITEMAP, engine="other", key=None):
    """Карта читается, отправки записаны в журнал по порядку (старая первой)."""
    db.execute(update(Site).where(Site.client_id == cid).values(engine=engine))
    db.execute(update(WmSync).where(WmSync.client_id == cid).values(
        read_status="ok", sitemap_url=url, submit_status=status, updated_at=now()))
    key = key or webmaster_sitemap.map_key(db.scalar(select(WmSync.host_id).where(WmSync.client_id == cid)), url)
    for n, (result, robots, listed) in enumerate(entries):
        db.add(AuditLog(client_id=cid, actor_role="system", action="webmaster.sitemap_submit", object_id="x",
                        detail={"result": result, "robots": robots, "listed": listed, "map": key},
                        created_at=now() - timedelta(days=len(entries) - n)))
    db.commit()


FAIL = ("yandex_unavailable", False, False)


def test_refused_sitemap_is_asked_to_be_written_into_robots(db, kuhni):
    refused(db, kuhni, FAIL, FAIL)
    ask = client_asks.found(db, [kuhni])[kuhni][0]
    assert ask.code == "sitemap_robots" and "«Sitemap: %s»" % SITEMAP in ask.forward
    assert any("kuhni.example/robots.txt" in s for s in ask.steps)


@pytest.mark.parametrize("entries", [
    (FAIL,),  # одна неудача
    (FAIL, ("ok", False, False), FAIL),  # не подряд
    (FAIL, ("error", False, False)),  # отказ не по вине Яндекса
    (FAIL, ("yandex_unavailable", True, False)),  # строка уже есть
    (FAIL, ("yandex_unavailable", None, False)),  # robots.txt не прочитали
    (FAIL, ("yandex_unavailable", False, None)),  # список Вебмастера не прочитали
])
def test_refused_sitemap_needs_every_condition(db, kuhni, entries):
    refused(db, kuhni, *entries)
    assert "sitemap_robots" not in codes(db, kuhni)


def test_refused_sitemap_goes_away_when_yandex_has_it(db, kuhni):
    refused(db, kuhni, FAIL, FAIL, status="known")
    assert "sitemap_robots" not in codes(db, kuhni)


def test_refused_sitemap_needs_a_fresh_read_of_the_same_site(db, kuhni):
    refused(db, kuhni, FAIL, FAIL)
    assert "sitemap_robots" not in codes(db, kuhni, now() + timedelta(days=8))
    db.execute(update(Site).where(Site.client_id == kuhni).values(webmaster_host_id="https:new.example:443"))
    db.commit()
    assert "sitemap_robots" not in codes(db, kuhni)


@pytest.mark.parametrize("engine, word", [("wordpress", "Yoast"), ("bitrix", "Настройка robots.txt"),
                                          ("static", "Перешлите"), ("tilda", None)])
def test_refused_sitemap_steps_follow_the_engine(db, kuhni, engine, word):
    refused(db, kuhni, FAIL, FAIL, engine=engine)
    asks = [a for a in client_asks.found(db, [kuhni])[kuhni] if a.code == "sitemap_robots"]
    assert (word in asks[0].steps[0]) if word else not asks


def test_refused_sitemap_ignores_old_and_foreign_records(db, kuhni):
    """Старое чтение, нечитаемая сейчас карта, чужие записи журнала и адрес конструктора просьбы не дают."""
    refused(db, kuhni, FAIL, FAIL)
    for change in ({"updated_at": now() - timedelta(days=8)}, {"read_status": "not_found"}):
        db.execute(update(WmSync).values(**change))
        db.commit()
        assert "sitemap_robots" not in codes(db, kuhni)
        db.execute(update(WmSync).values(read_status="ok", updated_at=now()))
        db.commit()
    db.execute(update(AuditLog).values(created_at=AuditLog.created_at - timedelta(days=6)))  # первая старше 7 дней
    db.commit()
    assert "sitemap_robots" not in codes(db, kuhni)
    other = make(db, "Двери", url="https://dveri.example")
    for _ in range(2):
        db.add(AuditLog(client_id=other, actor_role="system", action="webmaster.sitemap_submit", object_id="x",
                        detail={"result": "yandex_unavailable", "robots": False, "listed": False,
                                "map": webmaster_sitemap.map_key(HOST, SITEMAP)}))
    db.add(AuditLog(client_id=kuhni, actor_role="system", action="webmaster.other", object_id="x",
                    detail={"result": "ok"}))
    db.commit()
    assert "sitemap_robots" not in codes(db, kuhni)


def test_refused_sitemap_does_not_count_other_journal_actions(db, kuhni):
    refused(db, kuhni, FAIL, FAIL)
    db.add(AuditLog(client_id=kuhni, actor_role="system", action="webmaster.other", object_id="x", detail={}))
    db.commit()
    assert "sitemap_robots" in codes(db, kuhni)


def test_refused_sitemap_is_not_asked_from_a_builder_address(db, kuhni):
    host = "https:kuhni.tilda.ws:443"
    db.execute(update(Site).where(Site.client_id == kuhni).values(url="https://kuhni.tilda.ws",
                                                                  webmaster_host_id=host))
    db.execute(update(WmSync).values(host_id=host))
    refused(db, kuhni, FAIL, FAIL, url="https://kuhni.tilda.ws/sitemap.xml")
    assert "sitemap_robots" not in codes(db, kuhni)


def test_refused_sitemap_counts_only_this_map_in_a_row(db, kuhni):
    refused(db, kuhni, FAIL, key="drugaya-karta")
    refused(db, kuhni, FAIL)
    assert "sitemap_robots" not in codes(db, kuhni)
    refused(db, kuhni, FAIL)
    assert "sitemap_robots" in codes(db, kuhni)
    db.add(AuditLog(client_id=kuhni, actor_role="system", action="webmaster.sitemap_known", object_id="x", detail={}))
    refused(db, kuhni)
    assert "sitemap_robots" not in codes(db, kuhni)
