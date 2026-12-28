"""Диагностика сайта через бота: привязка сотрудника, кому отвечает, повторы, доставка PDF. Без сети."""
import json
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta

import pytest
from notify_support import (
    BOT,
    HEADERS,
    TOKEN,
    channel_post,
    configure_bot,
    fail,
    group_msg,
    make_user,
    member_update,
    post_update,
    private_msg,
    restore_hold,
    tg_now,
    web_user,
)
from sqlalchemy import select, text
from test_audit_api import Deferred
from test_audit_v2 import CrawlingProber

from echo_api import access, admin_routes, audit_offer_pdf, audit_service, sales_audit
from echo_api.database import session_factory
from echo_api.models import AppUser, AuditReport, NotifyTgUpdate, PlatformAuditLog, StaffAuditSend, StaffChat, now
from echo_api.notify import bot as bot_mod
from echo_api.notify import profile, sender, site_bot, webhook
from echo_api.telegram_publisher import PostError, TelegramApi, TelegramConfig

URL = "/api/admin/site-audits/bot"
CHAT = 5_550_001_234  # длиннее долей секунды: иначе номер изредка находился внутри времени в ответе
HOW, LINKED = (site_bot.how(words, BOT) for words in (site_bot.TEXT_HOW, site_bot.TEXT_OK))


class Bot:
    """Сотрудник с привязанным личным чатом. Проверка сайта ждет finish(), доставка идет без потоков."""

    def __init__(self, web, db, tg, staff, probe, queue):
        self.web, self.db, self.tg, self.staff, self.probe, self.queue = web, db, tg, staff, probe, queue
        self.uid = 100

    def post(self, update):
        r = post_update(self.web, update)
        assert r.status_code == 200, r.text
        self.db.rollback()
        self.db.expire_all()
        body = r.json()
        return body if "method" in body else None

    def say(self, message, chat_id=CHAT):
        self.uid += 1
        return self.post(private_msg(self.uid, message, chat_id))

    def text(self, message, chat_id=CHAT):
        return self.say(message, chat_id)["text"]

    def finish(self):
        jobs, self.queue.jobs[:] = list(self.queue.jobs), []
        for job in jobs:
            job()
        self.db.expire_all()

    def deliver(self):
        self.db.rollback()
        counts = site_bot.deliver(session_factory(), bot_mod.api_for(bot_mod.get_row(self.db), self.tg.transport))
        self.db.rollback()
        self.db.expire_all()
        return dict(counts)

    def statuses(self):
        self.db.expire_all()
        return sorted(self.db.scalars(select(StaffAuditSend.status)))


@pytest.fixture
def tg(tg, monkeypatch):
    real = bot_mod.api_for
    monkeypatch.setattr(bot_mod, "api_for", lambda row, transport=None: real(row, transport or tg.transport))
    return tg


@pytest.fixture
def bot(web, gw, db, tg, monkeypatch):
    monkeypatch.setenv("ECHO_SIGNUP", "open")
    configure_bot(db, tg)
    staff = web_user(gw, "9001", "darina")
    person = db.scalar(select(AppUser).where(AppUser.yandex_login == "darina"))
    person.platform_role = "admin"
    access.set_sections(db, person, ["clients"], None)
    db.commit()
    probe, queue = CrawlingProber(), Deferred()
    monkeypatch.setattr(audit_service, "get_prober", lambda: probe)
    monkeypatch.setattr(audit_service, "get_runner", lambda: queue)
    monkeypatch.setattr(sales_audit, "pdf_limiter", audit_service.MemoryLimiter(*audit_service.LIMIT_PDF[0]))
    monkeypatch.setattr(site_bot, "deliver_async", site_bot.deliver_quietly)
    monkeypatch.setattr(site_bot, "menu_async", site_bot.set_menu)
    monkeypatch.setattr(site_bot, "_menus", {})
    b = Bot(web, db, tg, staff, probe, queue)
    b.person = person
    return b


def code_for(bot):
    r = bot.staff.post(URL + "/code", headers=HEADERS)
    assert r.status_code == 200, r.text
    assert r.headers["cache-control"] == "no-store"
    return r.json()["link"].split("start=")[1]


@pytest.fixture
def linked(bot):
    assert bot.text("/start " + code_for(bot)) == LINKED
    return bot


# ---------------------------------------------------------------- главный путь

def test_site_address_brings_the_pdf(linked, db, tg):
    ask = linked.say("Диагностика")
    assert ask["text"] == site_bot.TEXT_ASK and ask["reply_markup"]["keyboard"] == [[{"text": "Диагностика"}]]
    assert linked.text("https://Lead-Site.ru/catalog?x=1") == site_bot.TEXT_STARTED % "lead-site.ru"
    assert tg.files() == [] and linked.statuses() == ["pending"]
    linked.finish()
    [sent] = tg.files()
    assert sent["chat_id"] == str(CHAT) and sent["file"][:5] == b"%PDF-" and sent["mime"] == "application/pdf"
    assert sent["filename"] == "audit-lead-site.ru.pdf" and sent["caption"] == site_bot.CAPTION % "lead-site.ru"
    assert linked.statuses() == ["sent"] and linked.deliver() == {} and len(tg.files()) == 1
    logged = [x for x in db.scalars(select(PlatformAuditLog)) if x.action.startswith(("site_audit", "staff_chat"))]
    assert sorted(x.action for x in logged) == ["site_audit.create", "site_audit.pdf", "staff_chat.code",
                                                "staff_chat.linked"]
    assert all(x.actor_user_id == linked.person.id and x.detail == {} for x in logged)
    row = db.scalar(select(AuditReport))
    assert row.staff_by == linked.person.id  # отчет виден и на экране «Аудит для продаж»


def test_check_finished_before_the_request_is_saved(linked, tg, monkeypatch):
    monkeypatch.setattr(audit_service, "get_runner", audit_service.InlineRunner)
    linked.say("lead-site.ru")
    assert len(tg.files()) == 1 and linked.statuses() == ["sent"]


# ---------------------------------------------------------------- повтор и двойное нажатие

def test_repeat_while_running_and_right_after(linked, tg):
    linked.say("lead-site.ru")
    assert linked.text("www.lead-site.ru") == site_bot.TEXT_ALREADY % "lead-site.ru"
    assert len(linked.queue.jobs) == 1
    linked.finish()
    assert len(tg.files()) == 1 and len(linked.probe.calls) == 1
    assert linked.text("lead-site.ru") == site_bot.TEXT_JUST % "lead-site.ru"
    assert len(tg.files()) == 2 and linked.queue.jobs == [] and len(linked.probe.calls) == 1


def test_same_update_twice_is_one_request(linked, db, tg):
    message = private_msg(7000, "lead-site.ru", CHAT)
    assert linked.post(message)["text"] == site_bot.TEXT_STARTED % "lead-site.ru"
    assert linked.post(message) is None
    assert len(linked.queue.jobs) == 1 and linked.statuses() == ["pending"]


def test_lost_answer_is_repeated_by_telegram_without_a_second_check(linked, db, monkeypatch):
    """Сбой после запуска проверки: отметка update_id откатывается, повтор Telegram находит ту же проверку."""
    real = audit_service.display_domain
    monkeypatch.setattr(audit_service, "display_domain", lambda _h: 1 / 0)
    message = private_msg(7001, "lead-site.ru", CHAT)
    with pytest.raises(ZeroDivisionError):
        post_update(linked.web, message)
    db.rollback()
    assert db.get(NotifyTgUpdate, 7001) is None and linked.statuses() == []
    monkeypatch.setattr(audit_service, "display_domain", real)
    assert linked.post(message)["text"] == site_bot.TEXT_STARTED % "lead-site.ru"
    assert len(linked.queue.jobs) == 1 and linked.statuses() == ["pending"]


def test_two_passes_at_once_send_one_file(linked, tg, monkeypatch):
    linked.say("lead-site.ru")
    jobs = list(linked.queue.jobs)
    called = []
    with monkeypatch.context() as patch:
        patch.setattr(site_bot, "deliver_async", lambda: called.append(1))
        for job in jobs:
            job()
    api = bot_mod.api_for(bot_mod.get_row(linked.db), tg.transport)
    linked.db.rollback()
    with ThreadPoolExecutor(4) as pool:
        list(pool.map(lambda _n: site_bot.deliver(session_factory(), api), range(4)))
    assert called == [1] and len(tg.files()) == 1 and linked.statuses() == ["sent"]


def test_report_started_on_the_screen_comes_to_the_chat(linked, db, tg):
    """Сайт уже проверяет коллега с экрана: второй проверки нет, файл приходит, как только та закончится."""
    mate = make_user(db, "mate", role="super_admin")
    db.commit()
    sales_audit.start(db, mate, "lead-site.ru", linked.probe, linked.queue)
    linked.say("lead-site.ru")
    assert len(linked.queue.jobs) == 1
    linked.finish()
    assert len(tg.files()) == 1


# ---------------------------------------------------------------- кому отчет не делается

def test_strangers_clients_and_groups_get_nothing(linked, gw, db, tg):
    web_user(gw, "9002", "plain")
    assert linked.say("lead-site.ru", chat_id=777) is None
    stranger = linked.say("Диагностика", chat_id=777)
    assert stranger["text"] == site_bot.TEXT_NOT_LINKED and stranger["reply_markup"] == {"remove_keyboard": True}
    for n, kind in enumerate(("group", "supergroup")):
        assert linked.post(group_msg(8000 + n, "lead-site.ru", chat_id=CHAT, kind=kind)) is None
        assert linked.post(group_msg(8010 + n, "Диагностика", chat_id=CHAT, kind=kind)) is None
    assert linked.post(channel_post(8020, "lead-site.ru", chat_id=CHAT)) is None
    assert linked.queue.jobs == [] and linked.probe.calls == [] and linked.statuses() == []


@pytest.mark.parametrize("closing", ["role", "section", "login"])
def test_right_is_checked_on_every_message_and_before_sending(linked, db, tg, closing):
    linked.say("lead-site.ru")
    person = db.get(AppUser, linked.person.id)
    if closing == "role":
        person.platform_role = "client"
    elif closing == "section":
        access.set_sections(db, person, ["finance"], None)
    else:
        person.disabled_at = now()
    db.commit()
    linked.finish()
    assert tg.files() == [] and tg.sent() == [] and linked.statuses() == ["cancelled"]
    for message in ("other-site.ru", "Диагностика"):
        answer = linked.say(message)
        assert answer["text"] == site_bot.TEXT_CLOSED and answer["reply_markup"] == {"remove_keyboard": True}
    assert linked.say("спасибо") is None and linked.text("/status") == webhook.TEXT_NOTHING
    assert linked.say("/start")["text"] == profile.welcome()["text"]
    assert linked.queue.jobs == [] and len(linked.probe.calls) == 1


def test_unlinked_chat_gets_no_file(linked, tg):
    linked.say("lead-site.ru")
    assert linked.staff.delete(URL, headers=HEADERS).json() == {"linked": False, "code_pending": False, "bot": BOT}
    linked.finish()
    assert tg.files() == [] and linked.statuses() == ["cancelled"]
    assert linked.say("lead-site.ru") is None
    assert linked.staff.delete(URL, headers=HEADERS).status_code == 200  # повтор безопасен


def test_new_code_after_unlinking_does_not_bring_the_old_file(linked, tg):
    linked.say("lead-site.ru")
    linked.staff.delete(URL, headers=HEADERS)
    code_for(linked)  # строка привязки есть, чата в ней еще нет
    linked.finish()
    assert tg.files() == [] and tg.sent() == [] and linked.statuses() == ["cancelled"]


def test_address_that_cannot_be_checked_is_not_called_busy(linked):
    assert linked.text("https://site.ru:99999/") == site_bot.TEXT_NO_SITE
    assert linked.statuses() == []


def test_file_name_and_caption_fit_telegram(tg):
    api = TelegramApi(TelegramConfig(TOKEN), tg.transport)
    for host in ("пример.рф", "xn--e1afmkfd.xn--p1ai", "a" * 78 + ".ru"):
        site_bot._send(api, "1", host, host, b"%PDF-1.4", "")
        assert tg.files()[-1]["filename"] == "echo-ai-audit.pdf"
    with pytest.raises(PostError):
        api.send_document("1", b"%PDF-1.4", "audit.pdf", "application/pdf", "я" * 1025)
    for name, mime in (('a"; name="chat_id".pdf', "application/pdf"), ("audit.pdf", "text/html")):
        with pytest.raises(PostError):
            api.send_document("1", b"%PDF-1.4", name, mime, "")


# ---------------------------------------------------------------- привязка

def test_code_works_once_only_in_private_and_only_for_staff(bot, db):
    code = code_for(bot)
    assert bot.staff.get(URL).json() == {"linked": False, "code_pending": True, "bot": BOT}
    assert bot.post(group_msg(9000, "/start " + code))["text"] == site_bot.TEXT_BAD
    assert bot.text("/start " + code) == LINKED
    assert bot.staff.get(URL).json() == {"linked": True, "code_pending": False, "bot": BOT}
    assert bot.text("/start " + code, chat_id=777) == site_bot.TEXT_BAD
    stored = db.scalar(select(StaffChat))
    assert stored.tg_chat_id == CHAT and stored.code_sha256 is None
    old, fresh = code_for(bot), code_for(bot)
    assert bot.text("/start " + old, chat_id=777) == site_bot.TEXT_BAD
    db.execute(text("UPDATE staff_chat SET code_expires_at = now() - interval '1 second'"))
    db.commit()
    assert bot.text("/start " + fresh, chat_id=777) == site_bot.TEXT_BAD
    last = code_for(bot)
    db.get(AppUser, bot.person.id).platform_role = "client"
    db.commit()
    assert bot.text("/start " + last, chat_id=777) == site_bot.TEXT_BAD


def test_moving_the_chat_tells_the_previous_one(linked, db, monkeypatch):
    from echo_api import alerts

    told = []
    monkeypatch.setattr(alerts, "send_async_to", lambda chat, message: told.append((chat, message)))
    assert linked.text("/start " + code_for(linked)) == LINKED and told == []  # тот же чат
    assert linked.text("/start " + code_for(linked), chat_id=777) == LINKED
    assert told == [(str(CHAT), site_bot.TEXT_MOVED)]
    assert linked.say("lead-site.ru") is None
    assert linked.text("lead-site.ru", chat_id=777) == site_bot.TEXT_STARTED % "lead-site.ru"


def test_one_telegram_belongs_to_one_employee(linked, db):
    mate = make_user(db, "mate", role="super_admin")
    db.commit()
    code, _ = site_bot.issue(db, mate)
    assert linked.text("/start " + code) == LINKED
    linked.say("lead-site.ru")
    assert db.scalar(select(AuditReport.staff_by)) == mate.id
    assert linked.staff.get(URL).json() == {"linked": False, "code_pending": False, "bot": BOT}


def test_two_employees_get_their_own_files(linked, db, tg):
    mate = make_user(db, "mate", role="super_admin")
    db.commit()
    assert linked.text("/start " + site_bot.issue(db, mate)[0], chat_id=777) == LINKED
    linked.say("a-shop.ru")
    linked.say("b-shop.ru", chat_id=777)
    linked.finish()
    assert {(f["chat_id"], f["filename"]) for f in tg.files()} == {(str(CHAT), "audit-a-shop.ru.pdf"),
                                                                 ("777", "audit-b-shop.ru.pdf")}
    assert len(tg.files()) == 2 and linked.statuses() == ["sent", "sent"]


def test_screen_needs_bot_section_and_hides_ids(bot, db, tg):
    stored = json.dumps(bot.staff.get(URL).json()) + json.dumps(bot.staff.post(URL + "/code", headers=HEADERS).json())
    assert TOKEN not in stored and str(CHAT) not in stored
    access.set_sections(db, db.get(AppUser, bot.person.id), ["finance"], None)
    db.commit()
    for method, path in (("GET", URL), ("POST", URL + "/code"), ("DELETE", URL)):
        assert bot.staff.request(method, path, headers=HEADERS).status_code == 403
        assert bot.web.request(method, path, headers=HEADERS).status_code == 401
    boss = db.get(AppUser, bot.person.id)
    boss.platform_role = "super_admin"
    db.commit()
    bot_mod.remove(db, boss, tg.transport)
    assert bot.staff.get(URL).json()["bot"] is None
    r = bot.staff.post(URL + "/code", headers=HEADERS)
    assert r.status_code == 409 and r.json() == {"error": "not_configured"}


def test_changed_removed_or_blocked_bot_unlinks(linked, db, tg):
    boss = make_user(db, "boss", role="super_admin")
    db.commit()
    off = {"linked": False, "code_pending": False, "bot": BOT}
    linked.post(member_update(9100, 777, "kicked"))
    linked.post(member_update(9101, CHAT, "kicked", date=tg_now() - 3600))  # запоздавшая весть о прежней блокировке
    assert linked.staff.get(URL).json()["linked"] is True
    linked.post(member_update(9102, CHAT, "kicked"))
    assert linked.staff.get(URL).json() == off
    for change in ("other", "remove"):
        name = bot_mod.get_row(db).model
        assert linked.text("/start " + code_for(linked)) == site_bot.how(site_bot.TEXT_OK, name)
        code_for(linked)
        if change == "other":
            tg.on("getMe", (200, {"ok": True, "result": {"username": "other_echo_bot"}}))
            bot_mod.set_token(db, boss, TOKEN, "https://api.echo-ai.tech", tg.transport)
        else:
            bot_mod.remove(db, boss, tg.transport)
        assert linked.staff.get(URL).json() == {**off, "bot": "other_echo_bot" if change == "other" else None}
    code_for_nobody = site_bot.issue(db, boss)[0]
    site_bot.unlink_chat(db)  # только выданный код: чата не было, в журнале отвязки нет
    db.commit()
    assert not site_bot.redeem(db, code_for_nobody, CHAT, "private")
    actions = [x.action for x in db.scalars(select(PlatformAuditLog))]
    assert actions.count("staff_chat.unlinked") == actions.count("staff_chat.linked") == 3


def test_without_a_bot_the_request_waits(linked, db, tg):
    boss = make_user(db, "boss", role="super_admin")
    db.commit()
    linked.say("lead-site.ru")
    bot_mod.remove(db, boss, tg.transport)
    linked.finish()
    assert site_bot.deliver() == {} and linked.statuses() == ["pending"]


def test_same_bot_with_a_new_token_keeps_the_chat(linked, db, tg):
    boss = make_user(db, "boss", role="super_admin")
    db.commit()
    bot_mod.set_token(db, boss, TOKEN, "https://api.echo-ai.tech", tg.transport)
    assert linked.staff.get(URL).json()["linked"] is True


def test_forwarded_post_with_a_picture_or_a_hidden_link(linked):
    post = private_msg(9200, "", CHAT)
    del post["message"]["text"]
    post["message"].update(caption="Наш новый сайт: lead-site.ru", photo=[{"file_id": "x"}])
    assert linked.post(post)["text"] == site_bot.TEXT_STARTED % "lead-site.ru"
    post = private_msg(9201, "Наш сайт", CHAT)
    post["message"]["entities"] = [{"type": "bold"}, "x", {"type": "text_link", "url": "https://hidden-site.ru/a.php"}]
    assert linked.post(post)["text"] == site_bot.TEXT_STARTED % "hidden-site.ru"
    sticker = private_msg(9202, "", CHAT)
    sticker["message"].update(text=None, entities="x")
    assert linked.post(sticker) is None


def test_start_status_and_stop_in_staff_chat(linked):
    assert linked.text("/start") == HOW
    assert linked.text("/status") == site_bot.TEXT_STATUS
    assert linked.text("/stop") == site_bot.TEXT_STATUS  # сводок здесь нет, а диагностику отключают на экране
    assert linked.say("/stop", chat_id=777) is None
    assert linked.text("/help") == HOW + "\n\n" + profile.welcome()["text"]
    assert linked.text("/help", chat_id=777) == profile.welcome()["text"]
    assert linked.text("/start", chat_id=777) == profile.welcome()["text"]
    assert linked.text("lead-site.ru") == site_bot.TEXT_STARTED % "lead-site.ru"


def test_stop_of_client_digests_is_not_replaced(linked, monkeypatch):
    monkeypatch.setattr(webhook, "_stop", lambda *_a: webhook.TEXT_STOPPED)
    assert linked.text("/stop") == webhook.TEXT_STOPPED


# ---------------------------------------------------------------- адрес в сообщении

@pytest.mark.parametrize("message,sites", [
    ("отчет report.pdf", []), ("report.PDF и company.ru", ["company.ru"]), ("ivan.petrov+x@shop.ru", []),
    ("company.ru", ["company.ru"]), ("Наш сайт: https://company.ru/about?a=1.", ["https://company.ru"]),
    ("диагностика Company.RU!", ["Company.RU"]), ("пример.рф", ["пример.рф"]), ("shop.company.ru", ["shop.company.ru"]),
    ("company.ru и www.company.ru", ["company.ru"]), ("a-shop.ru, b-shop.ru", ["a-shop.ru", "b-shop.ru"]),
    ("https://company.ru/index.php", ["https://company.ru"]), ("company.ru/kontakty.html", ["company.ru"]),
    ("https://a-shop.ru/?utm_source=ads.google.com&u=ivan@b.ru", ["https://a-shop.ru"]),
    ("company.ru?a=b.ru", ["company.ru"]), ("ул.Ленина, Т.Иванов. Спасибо.Пока", []),
    ("пишите ivan.petrov@company.ru", []), ("localhost", []), ("http://127.0.0.1/", []), ("10.0.0.1", []),
    ("company.ru:8080", []), ("https://user:pw@company.ru", []), ("спасибо", []), ("12.12.2026", []), ("", []),
    ("и т.д.", []), ("a\0.ru", []), ("x" * 60000, []), ("a." * 30000, []), ("a@" * 30000, []), ("-." * 30000, []),
])
def test_find_sites(message, sites):
    assert site_bot.find_sites(message) == sites


def test_unclear_messages_are_explained(linked):
    assert linked.text("привет") == site_bot.TEXT_NO_SITE
    assert linked.text("a-shop.ru b-shop.ru") == site_bot.TEXT_MANY
    assert linked.text("localhost") == site_bot.TEXT_NO_SITE
    assert linked.queue.jobs == []


# ---------------------------------------------------------------- отказы словами

def test_limits_are_explained(linked, monkeypatch):
    for n in range(3):
        linked.say("h%d.one-domain.ru" % n)
    assert linked.text("h9.one-domain.ru") == site_bot.TEXT_LIMIT_DOMAIN % "через 60 мин"
    monkeypatch.setattr(sales_audit, "LIMIT_STAFF", ((3600, 3),))
    assert linked.text("next-site.ru") == site_bot.TEXT_LIMIT_STAFF % "через 60 мин"
    monkeypatch.setattr(audit_service, "MAX_PENDING", 3)
    assert linked.text("next-site.ru") == site_bot.TEXT_BUSY
    assert linked.statuses() == ["pending"] * 3


def test_files_have_one_limit_with_the_screen(linked, monkeypatch):
    monkeypatch.setattr(sales_audit, "pdf_limiter", audit_service.MemoryLimiter(3600, 1))
    linked.say("lead-site.ru")
    linked.finish()
    rid = linked.db.scalar(select(AuditReport.id))
    assert linked.staff.post("/api/admin/site-audits/%s/pdf" % rid, headers=HEADERS).status_code == 429
    assert linked.text("other-site.ru") == site_bot.TEXT_LIMIT_STAFF % "через 60 мин"
    assert linked.queue.jobs == []


@pytest.mark.parametrize("reason,status,words", [
    ("timeout", "unavailable", site_bot.TEXT_SITE_DOWN), (None, "bot_check", site_bot.TEXT_SITE["bot_check"]),
    (None, "bad_response", site_bot.TEXT_SITE["bad_response"])])
def test_closed_site_is_explained(linked, tg, reason, status, words):
    linked.probe.result = {"status": status, "reason_code": reason, "checked_at": "2026-12-24T10:00:00Z"}
    linked.say("lead-site.ru")
    linked.finish()
    [answer] = tg.sent()
    assert answer["text"] == words % "lead-site.ru" and answer["chat_id"] == str(CHAT) and tg.files() == []
    assert linked.statuses() == ["sent"]
    assert linked.text("lead-site.ru") == site_bot.TEXT_STARTED % "lead-site.ru"  # совет выполним


def test_check_lost_in_a_restart_is_explained(linked, db, tg):
    linked.say("lead-site.ru")
    linked.queue.jobs.clear()
    assert linked.deliver() == {} and linked.statuses() == ["pending"]
    db.execute(text("UPDATE audit_report SET created_at = now() - interval '1 hour'"))
    db.commit()
    assert linked.deliver() == {"sent": 1}
    assert tg.sent()[-1]["text"] == site_bot.TEXT_TIMEOUT % "lead-site.ru"
    assert linked.text("lead-site.ru") == site_bot.TEXT_STARTED % "lead-site.ru"


def test_broken_check_and_broken_pdf_are_explained(linked, tg, monkeypatch):
    monkeypatch.setattr(audit_offer_pdf, "render", lambda *_a, **_k: 1 / 0)
    linked.say("lead-site.ru")
    linked.finish()
    monkeypatch.setattr(linked.probe, "crawl", None, raising=False)
    monkeypatch.setattr(audit_service.audit_checks, "build", lambda *_a, **_k: 1 / 0)
    linked.say("other-site.ru")
    linked.finish()
    assert [m["text"] for m in tg.sent()] == [site_bot.TEXT_FAILED % x for x in ("lead-site.ru", "other-site.ru")]


# ---------------------------------------------------------------- отказы Telegram

def later(db):
    db.execute(text("UPDATE staff_audit_send SET not_before = not_before - interval '1 hour'"))
    db.commit()


def test_telegram_limit_and_silence_are_retried_three_times(linked, db, tg):
    tg.on("sendDocument", fail(429, "Too Many Requests", retry_after=120), TimeoutError(), (502, b"bad gateway"))
    linked.say("lead-site.ru")
    linked.finish()
    row = db.scalar(select(StaffAuditSend))
    assert row.status == "pending" and row.attempts == 1
    assert timedelta(seconds=100) < row.not_before - now() <= timedelta(seconds=120)
    assert linked.deliver() == {} and len(tg.files()) == 1  # пауза Telegram соблюдается
    assert linked.text("lead-site.ru") == site_bot.TEXT_ALREADY % "lead-site.ru"
    later(db)
    assert linked.deliver() == {"retry": 1}
    later(db)
    assert linked.deliver() == {"failed": 1} and len(tg.files()) == 3 and linked.deliver() == {}
    assert [m["text"] for m in tg.sent()] == [site_bot.TEXT_NO_FILE % "lead-site.ru"]


def test_revoked_token_waits_for_a_new_one(linked, db, tg):
    tg.on("sendDocument", fail(401, "Unauthorized"))
    linked.say("lead-site.ru")
    linked.finish()
    row = db.scalar(select(StaffAuditSend))
    assert row.status == "pending" and row.not_before - now() > timedelta(minutes=29) and tg.sent() == []
    later(db)
    assert linked.deliver() == {"sent": 1}


def test_retry_succeeds(linked, db, tg):
    tg.on("sendDocument", TimeoutError())
    linked.say("lead-site.ru")
    linked.finish()
    later(db)
    assert linked.deliver() == {"sent": 1} and tg.files()[-1]["file"][:5] == b"%PDF-"


def test_refused_file_is_explained_and_blocked_bot_is_not_bothered(linked, tg):
    tg.on("sendDocument", fail(400, "Bad Request: file"), fail(403, "Forbidden: bot was blocked by the user"))
    linked.say("lead-site.ru")
    linked.finish()
    assert [m["text"] for m in tg.sent()] == [site_bot.TEXT_NO_FILE % "lead-site.ru"]
    linked.say("other-site.ru")
    linked.finish()
    assert len(tg.sent()) == 1 and linked.statuses() == ["failed", "failed"]


def test_interrupted_sending_is_taken_again(linked, db, tg, monkeypatch):
    with monkeypatch.context() as patch:
        patch.setattr(site_bot, "_send", lambda *_a: 1 / 0)
        linked.say("lead-site.ru")
        linked.finish()
    assert linked.statuses() == ["sending"] and linked.deliver() == {}
    db.execute(text("UPDATE staff_audit_send SET claimed_at = now() - interval '11 minutes'"))
    db.commit()
    assert linked.deliver() == {"sent": 1}
    db.execute(text("UPDATE staff_audit_send SET status = 'sending', attempts = 3, "
                    "claimed_at = now() - interval '11 minutes'"))
    db.commit()
    assert linked.deliver() == {} and linked.statuses() == ["failed"] and len(tg.files()) == 1


def test_sent_long_ago_is_not_sent_again(linked, db, tg):
    linked.say("lead-site.ru")
    linked.finish()
    db.execute(text("UPDATE staff_audit_send SET claimed_at = now() - interval '1 day'"))
    db.commit()
    linked.say("other-site.ru")
    linked.finish()
    assert [f["filename"] for f in tg.files()] == ["audit-lead-site.ru.pdf", "audit-other-site.ru.pdf"]


def test_late_result_does_not_touch_the_next_attempt_or_a_neighbour(linked, db):
    linked.say("a-shop.ru")
    linked.say("b-shop.ru")
    first, second = db.scalars(select(StaffAuditSend.id).order_by(StaffAuditSend.created_at))
    db.execute(text("UPDATE staff_audit_send SET status = 'sending', attempts = 2"))
    db.commit()
    site_bot._finish(session_factory(), first, 1, "failed")
    assert linked.statuses() == ["sending", "sending"]
    site_bot._finish(session_factory(), first, 2, "sent")
    site_bot._finish(session_factory(), first, 2, "failed")
    assert linked.statuses() == ["sending", "sent"] and db.get(StaffAuditSend, second).status == "sending"


def test_no_database_lock_while_telegram_is_answering(linked, tg):
    linked.say("lead-site.ru")
    real = tg.transport

    def transport(*args):
        with session_factory()() as other:
            for table in ("app_user", "audit_report", "staff_chat", "staff_audit_send"):
                other.execute(text("SELECT 1 FROM %s FOR UPDATE NOWAIT" % table))
        return real(*args)

    tg.transport = transport
    linked.finish()
    assert len(tg.files()) == 1


def test_timer_sends_what_was_left_and_prints_no_domain(linked, db, tg, capsys, monkeypatch):
    tg.on("sendDocument", TimeoutError())
    linked.say("lead-site.ru")
    linked.finish()
    later(db)
    sender.main()
    out = capsys.readouterr()
    assert "site_sent=1" in out.out and "lead-site" not in out.out + out.err and len(tg.files()) == 2


def test_cyrillic_domain(linked, tg):
    assert linked.text("пример.рф") == site_bot.TEXT_STARTED % "пример.рф"
    linked.finish()
    assert tg.files()[0]["filename"] == "echo-ai-audit.pdf" and "пример.рф" in tg.files()[0]["caption"]


def test_deleting_the_employee_or_the_report_removes_requests(linked, db):
    linked.say("a-shop.ru")
    linked.say("b-shop.ru")
    db.execute(text("DELETE FROM audit_report WHERE host = 'a-shop.ru'"))
    db.commit()
    assert linked.statuses() == ["pending"]
    db.execute(text("DELETE FROM app_user WHERE yandex_login = 'darina'"))
    db.commit()
    assert linked.statuses() == [] and db.scalar(select(StaffChat)) is None
    linked.finish()


def test_texts_have_no_yo():
    texts = [v for k, v in vars(site_bot).items() if k.startswith(("TEXT_", "CAPTION")) and isinstance(v, str)]
    assert len(texts) > 15 and not any("ё" in t for t in [*texts, *site_bot.TEXT_SITE.values()])
    assert admin_routes.access.ADMIN_DEFAULT >= {site_bot.SECTION}


# ---------------------------------------------------------------- команда в меню

def menus(tg):
    """Что ушло в Telegram про меню: (чат, есть ли команда)."""
    return [(body["scope"]["chat_id"], method == "setMyCommands") for method, body in tg.calls
            if method in ("setMyCommands", "deleteMyCommands")]


def test_command_does_the_same_as_the_button(linked, tg):
    assert linked.text("/diagnostika") == linked.text("/диагностика") == site_bot.TEXT_ASK
    assert linked.text("/diagnostika привет") == site_bot.TEXT_ASK
    assert linked.text("/diagnostika one.ru two.ru") == site_bot.TEXT_MANY
    assert linked.text("/diagnostika lead-site.ru") == site_bot.TEXT_STARTED % "lead-site.ru"
    linked.finish()
    assert len(tg.files()) == 1
    for words in ("/diagnostika", "/diagnostika lead-site.ru"):
        assert linked.text(words, chat_id=777) == site_bot.TEXT_NOT_LINKED
    assert linked.post(group_msg(9100, "/diagnostika lead-site.ru", chat_id=CHAT)) is None
    assert linked.queue.jobs == [] and linked.statuses() == ["sent"]


def test_only_the_staff_chat_has_the_command(linked, tg):
    [(method, body)] = [c for c in tg.calls if c[0] == "setMyCommands"]
    assert body["scope"] == {"type": "chat", "chat_id": CHAT}
    assert [c["command"] for c in body["commands"]] == ["diagnostika", "help", "status", "stop"]
    assert "diagnostika" not in json.dumps(profile.COMMANDS)
    linked.say("Диагностика")
    linked.say("Диагностика", chat_id=777)
    linked.say("Диагностика", chat_id=777)
    linked.say("привет", chat_id=778)
    assert menus(tg) == [(CHAT, True), (777, False)]  # второй раз не отправляем, чужому чату не ставим, а убираем
    tg.calls[:] = [c for c in tg.calls if c[1].get("scope", {}).get("chat_id") != 777]
    linked.staff.delete(URL, headers=HEADERS)
    linked.staff.delete(URL, headers=HEADERS)
    assert menus(tg) == [(CHAT, True), (CHAT, False)]
    for _ in range(2):  # привязка ставит команду всегда: прежнее меню Telegram мог стереть
        linked.text("/start " + code_for(linked))
    assert menus(tg)[2:] == [(CHAT, True)] * 2


def test_chat_linked_before_the_command_gets_it_with_the_next_message(linked, tg):
    for message in ("привет", "/start"):
        site_bot._menus.clear()  # служба перезапущена
        tg.calls.clear()
        tg.on("setMyCommands", (500, {"ok": False, "error_code": 500, "description": "x"}))
        linked.say(message)
        linked.say(message)  # сбой повторит следующее сообщение
        linked.say(message)
        assert menus(tg) == [(CHAT, True)] * 2


def test_new_chat_and_lost_right_take_the_command_away(linked, db, tg):
    linked.text("/start " + code_for(linked), chat_id=556)
    assert sorted(menus(tg)[1:]) == [(556, True), (CHAT, False)]
    db.get(AppUser, linked.person.id).disabled_at = now()
    db.commit()
    linked.say("спасибо", chat_id=556)
    linked.say("спасибо", chat_id=556)
    assert menus(tg)[3:] == [(556, False)]


def test_menu_failure_does_not_touch_the_answer(linked, monkeypatch):
    monkeypatch.setattr(bot_mod, "get_row", lambda _db: 1 / 0)
    site_bot.set_menu(CHAT, True, again=True)


def test_message_without_words_is_ignored(linked):
    for extra in ({"voice": {"file_id": "x"}}, {"photo": [], "media_group_id": "1"},
                  {"pinned_message": {"text": "a.ru"}}):
        update = private_msg(9200 + len(json.dumps(extra)), "", CHAT)
        del update["message"]["text"]
        update["message"].update(extra)
        assert linked.post(update) is None


def test_pause_after_an_unclear_answer(linked, tg):
    tg.on("sendDocument", (502, {"ok": False, "error_code": 502, "description": "x"}))
    linked.say("lead-site.ru")
    before = now()
    linked.finish()
    send = linked.db.scalar(select(StaffAuditSend))
    assert send.status == "pending" and 59 <= (send.not_before - before).total_seconds() <= 70


# ---------------------------------------------------------------- один сайт проверяем раз в месяц

def aged(bot, days):
    bot.db.execute(text("UPDATE audit_report SET finished_at = finished_at - make_interval(days => :d)"), {"d": days})
    bot.db.commit()


READY = site_bot.TEXT_READY % ("lead-site.ru", "09.12.2026", "lead-site.ru")


def test_ready_report_comes_without_a_new_check(linked, tg):
    linked.say("lead-site.ru")
    linked.finish()
    aged(linked, 29)
    assert linked.text("lead-site.ru") == READY
    assert linked.queue.jobs == [] and len(linked.probe.calls) == 1 and len(tg.files()) == 2
    aged(linked, 1)
    assert linked.text("lead-site.ru") == site_bot.TEXT_STARTED % "lead-site.ru" and len(linked.queue.jobs) == 1


@pytest.mark.parametrize("message", ["lead-site.ru заново", "/diagnostika https://lead-site.ru Заново."])
def test_new_check_on_request(linked, tg, message):
    linked.say("lead-site.ru")
    linked.finish()
    assert linked.text(message) == site_bot.TEXT_JUST % "lead-site.ru" and linked.queue.jobs == []
    aged(linked, 1)
    assert linked.text("Мы начнем заново, вот lead-site.ru") == READY  # слово в чужом тексте не просьба
    assert linked.text(message) == site_bot.TEXT_STARTED % "lead-site.ru"
    linked.finish()
    assert len(linked.probe.calls) == 2 and len(tg.files()) == 4


# ---------------------------------------------------------------- группа

GROUP = -1001234


def ask(bot, message, sender=CHAT, thread=None, kind="supergroup"):
    bot.uid += 1
    return bot.post(group_msg(bot.uid, message, chat_id=GROUP, kind=kind, sender=sender, thread=thread))


@pytest.mark.parametrize("message", ["@%s lead-site.ru" % BOT, "lead-site.ru, @%s" % BOT.upper(),
                                     "/diagnostika@%s lead-site.ru" % BOT, "/diagnostika lead-site.ru"])
def test_employee_calls_the_bot_in_a_group(linked, tg, message):
    answer = ask(linked, message, thread=7)
    assert answer["text"] == site_bot.TEXT_STARTED % "lead-site.ru" and "reply_markup" not in answer
    assert (answer["chat_id"], answer["message_thread_id"]) == (GROUP, 7)
    assert answer["reply_parameters"] == {"message_id": 1, "allow_sending_without_reply": True}
    linked.finish()
    [sent] = tg.files()
    assert (sent["chat_id"], sent["message_thread_id"]) == (str(GROUP), "7") and linked.statuses() == ["sent"]


def test_group_without_topics_and_words_for_the_employee(linked, tg):
    name = "@" + BOT
    assert ask(linked, name)["text"] == site_bot.TEXT_ASK_GROUP % (BOT, BOT)
    assert ask(linked, name + " a.ru b.ru")["text"] == site_bot.TEXT_MANY
    assert ask(linked, name + " lead-site.ru", kind="group")["text"] == site_bot.TEXT_STARTED % "lead-site.ru"
    linked.finish()
    assert tg.files()[0]["chat_id"] == str(GROUP) and "message_thread_id" not in tg.files()[0]
    aged(linked, 1)
    assert ask(linked, name + " lead-site.ru")["text"] == READY.replace(": lead", ": %s lead" % name)
    assert ask(linked, name + " lead-site.ru заново")["text"] == site_bot.TEXT_STARTED % "lead-site.ru"
    linked.probe.result = {"status": "unavailable", "reason_code": "timeout", "checked_at": "2026-12-24T10:00:00Z"}
    linked.finish()
    assert tg.sent()[-1]["text"] == site_bot.TEXT_SITE_DOWN % "lead-site.ru" and tg.sent()[-1]["chat_id"] == str(GROUP)


def test_group_hears_only_the_employee_and_only_when_called(linked, db, tg):
    name = "@" + BOT
    for stranger in (777, None, True, str(CHAT)):
        for message in (name + " lead-site.ru", "/diagnostika@%s lead-site.ru" % BOT, name):
            assert ask(linked, message, sender=stranger) is None
    for message in ("lead-site.ru", name + "2 lead-site.ru", "x" + name + " lead-site.ru", "@other_bot lead-site.ru",
                    "/diagnostika@other_bot lead-site.ru"):
        assert ask(linked, message) is None
    post = channel_post(9300, name + " lead-site.ru", chat_id=GROUP)
    post["channel_post"]["from"] = {"id": CHAT}
    assert linked.post(post) is None
    post = channel_post(9301, "/diagnostika lead-site.ru", chat_id=GROUP)
    post["channel_post"]["from"] = {"id": CHAT}
    assert linked.post(post) is None
    db.get(AppUser, linked.person.id).disabled_at = now()
    db.commit()
    assert ask(linked, name + " lead-site.ru") is None
    assert linked.queue.jobs == [] and linked.statuses() == []


def test_right_is_checked_before_the_file_goes_to_the_group(linked, tg):
    ask(linked, "@%s lead-site.ru" % BOT)
    linked.staff.delete(URL, headers=HEADERS)
    linked.finish()
    assert tg.files() == [] and linked.statuses() == ["cancelled"]


def test_file_goes_where_it_was_asked_last(linked, tg):
    linked.say("lead-site.ru")
    assert ask(linked, "@%s lead-site.ru" % BOT, thread=7)["text"] == site_bot.TEXT_ALREADY % "lead-site.ru"
    linked.finish()
    assert [f["chat_id"] for f in tg.files()] == [str(GROUP)]
    ask(linked, "@%s other-site.ru" % BOT, thread=7)
    linked.say("other-site.ru")
    linked.finish()
    assert tg.files()[-1]["chat_id"] == str(CHAT) and "message_thread_id" not in tg.files()[-1]


@pytest.mark.parametrize("params,target", [({}, CHAT), ({"migrate_to_chat_id": -1009}, -1009)])
def test_group_refused_the_file(linked, tg, params, target):
    tg.on("sendDocument", (400, {"ok": False, "error_code": 400, "description": "x", "parameters": params}))
    ask(linked, "@%s lead-site.ru" % BOT, thread=7)
    linked.finish()
    assert [f["chat_id"] for f in tg.files()] == [str(GROUP), str(target)] and "message_thread_id" not in tg.files()[1]
    assert linked.statuses() == ["sent"] and tg.sent() == []


def test_refusals_everywhere_end_after_three_attempts(linked, tg):
    refused = (400, {"ok": False, "error_code": 400, "description": "x"})
    tg.on("sendDocument", refused, refused, refused)
    ask(linked, "@%s lead-site.ru" % BOT)
    linked.finish()
    assert [f["chat_id"] for f in tg.files()] == [str(GROUP), str(CHAT)] and linked.statuses() == ["failed"]
    assert tg.sent()[-1]["chat_id"] == str(CHAT)


@pytest.mark.parametrize("code", [400, 403, 502])
@pytest.mark.parametrize("site_open", [True, False])
def test_last_words_go_to_the_private_chat(linked, db, tg, code, site_open):
    """В группе бывают клиенты: про админку пишем только сотруднику, и он не остается без ответа."""
    if not site_open:
        linked.probe.result = {"status": "unavailable", "reason_code": "timeout", "checked_at": "2026-12-24T10:00:00Z"}
    silent, last = [(c, {"ok": False, "error_code": c, "description": "x"}) for c in (502, code)]
    tg.on("sendDocument" if site_open else "sendMessage", silent, silent, last)
    ask(linked, "@%s lead-site.ru" % BOT, thread=7)
    linked.finish()
    for _ in range(2):
        later(db)
        linked.deliver()
    assert linked.statuses() == ["failed"]
    tries = tg.files() if site_open else tg.sent()[:-1]
    assert [m["chat_id"] for m in tries] == [str(GROUP)] * 3
    words = site_bot.TEXT_NO_FILE if site_open else site_bot.TEXT_SITE_DOWN
    assert (tg.sent()[-1]["chat_id"], tg.sent()[-1]["text"]) == (str(CHAT), words % "lead-site.ru")
    assert "message_thread_id" not in tg.sent()[-1]


def test_request_of_one_employee_does_not_move_the_file_of_another(linked, db, tg):
    mate = make_user(db, "mate", role="super_admin")
    db.commit()
    assert linked.text("/start " + site_bot.issue(db, mate)[0], chat_id=777) == LINKED
    linked.say("lead-site.ru")
    linked.say("lead-site.ru", chat_id=777)
    assert ask(linked, "@%s lead-site.ru" % BOT, sender=777, thread=7)["text"] == site_bot.TEXT_ALREADY % "lead-site.ru"
    linked.finish()
    places = sorted((f["chat_id"], f.get("message_thread_id")) for f in tg.files())
    assert places == [(str(GROUP), "7"), (str(CHAT), None)]


def test_request_from_another_place_while_the_file_is_leaving(linked, db, tg):
    """Файл уже уходит в прежнее место: сюда его не обещаем, а просьба после отправки приносит его сюда."""
    linked.say("lead-site.ru")
    real, answers = tg.transport, []

    def transport(url, *args):
        if url.endswith("/sendDocument") and not answers:
            answers.append(ask(linked, "@%s lead-site.ru" % BOT, thread=7)["text"])
        return real(url, *args)

    tg.transport = transport
    linked.finish()
    assert answers == [site_bot.TEXT_SENDING % "lead-site.ru"]
    assert [f["chat_id"] for f in tg.files()] == [str(CHAT)] and linked.statuses() == ["sent"]
    ask(linked, "@%s lead-site.ru" % BOT, thread=7)
    linked.deliver()
    assert [f["chat_id"] for f in tg.files()] == [str(CHAT), str(GROUP)]


def test_menu_is_sent_again_for_another_bot(linked, db, tg):
    tg.calls.clear()
    site_bot.set_menu(CHAT, True)
    assert menus(tg) == []
    bot_mod.get_row(db).model = "another_bot"
    db.commit()
    site_bot.set_menu(CHAT, True)
    site_bot.set_menu(CHAT, True)
    assert menus(tg) == [(CHAT, True)]


def test_words_refused_in_the_private_chat_are_not_repeated(linked, tg):
    linked.probe.result = {"status": "unavailable", "reason_code": "timeout", "checked_at": "2026-12-24T10:00:00Z"}
    tg.on("sendMessage", fail(400, "Bad Request"))
    linked.say("lead-site.ru")
    linked.finish()
    assert len(tg.sent()) == 1 and linked.statuses() == ["failed"]


def test_every_promise_of_a_file_asks_to_check_the_channel():
    for words in (site_bot.TEXT_STARTED, site_bot.TEXT_READY, site_bot.TEXT_JUST):
        assert "те ли каналы компании" in words


@pytest.mark.parametrize("vk, said", [
    ({"status": "no_data", "code": 6}, "ВКонтакте не ответил, поэтому записей сообщества в файле нет (отказ 6)"),
    ({"status": "no_data", "code": 0}, "записей сообщества в файле нет. Пришлите адрес"),
    ({"status": "no_key", "code": 5}, "не принял наш ключ (отказ 5)"),
    ({"status": "no_key"}, None), ({"status": "ok"}, None), (None, None)])
def test_staff_is_told_why_vk_is_missing(vk, said):
    note = site_bot._vk_note({"activity": {"vk": vk}}, "lead-site.ru")
    assert said in note if said else note == ""
    assert site_bot._vk_note(None, "x") == site_bot._vk_note({"activity": None}, "x") == ""


def test_note_about_vk_is_a_message_of_its_own(linked, tg, monkeypatch):
    """Подпись файла при пересылке видит клиент: слова для сотрудника туда не попадают."""
    probe = audit_service.get_prober()
    lost = {"vk": {"status": "no_data", "code": 6}, "telegram": {"status": "no_link"}, "articles": None}
    probe.staff_crawl = lambda result, progress=None: {**probe.crawl(result, progress), "activity": lost}
    linked.text("lead-site.ru")
    linked.finish()
    [sent] = tg.files()
    assert sent["caption"] == site_bot.CAPTION % "lead-site.ru"
    [note] = [m for m in tg.sent() if "ВКонтакте" in m["text"]]
    assert note["text"].startswith("Про lead-site.ru: ") and "(отказ 6)" in note["text"]
    assert note["chat_id"] == str(CHAT)
    linked.deliver()
    assert len(tg.files()) == 1 and len(tg.sent()) == 1
    ask(linked, "@%s other-site.ru" % BOT)  # просили из группы: файл туда, слова о сбое только сотруднику
    linked.finish()
    assert [f["chat_id"] for f in tg.files()] == [str(CHAT), str(GROUP)]
    assert [m["chat_id"] for m in tg.sent()] == [str(CHAT)] * 2


def test_again_after_a_new_vk_key_checks_at_once(linked, tg):
    """Бот сам советует прислать адрес со словом «заново», когда ключ заменят: прежний файл тогда не годится."""
    probe, seen = audit_service.get_prober(), {"vk": {"status": "no_key", "code": 5}, "telegram": {"status": "no_link"}}
    probe.staff_crawl = lambda result, progress=None: {**probe.crawl(result, progress), "activity": dict(seen)}
    linked.text("lead-site.ru")
    linked.finish()
    assert linked.text("lead-site.ru") != site_bot.TEXT_STARTED % "lead-site.ru"  # без просьбы файл прежний
    seen["vk"] = {"status": "no_key"}
    assert linked.text("lead-site.ru заново") == site_bot.TEXT_STARTED % "lead-site.ru"
    linked.finish()
    assert linked.text("lead-site.ru заново") != site_bot.TEXT_STARTED % "lead-site.ru"  # ключа нет совсем: 15 минут


def test_audit_file_waits_after_restore(linked, db, tg):
    """Issue #1635: файл мог уйти после копии базы."""
    linked.say("lead-site.ru")
    restore_hold(db)
    linked.finish()
    assert linked.deliver() == {"restore_hold": 1} and tg.files() == [] and linked.statuses() == ["pending"]
    restore_hold(db, None)
    assert linked.deliver() == {"sent": 1} and len(tg.files()) == 1
