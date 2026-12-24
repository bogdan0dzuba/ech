"""Группа Telegram для недельного отчета прямо из списка сайтов: ссылка, включение, отвязка и чужой сайт в той же группе."""
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor

import pytest
from helpers import ORIGIN
from notify_support import BOT, configure_bot, group_msg, make_chat, make_client, post_update, private_msg, reload
from sqlalchemy import select, text
from test_notify_report import KIND, built, rows, run, tgw  # noqa: F401
from test_site_report import chat_of, mine, send, url  # noqa: F401
from test_weekly_report import cid, clock, full  # noqa: F401

from echo_api.database import session_factory
from echo_api.models import AuditLog, Client, Membership, NotifyChat, NotifyLinkCode, NotifyReportMessage, Site
from echo_api.notify import link
from echo_api.notify.webhook import TEXT_BAD_CODE, TEXT_GROUP_BUSY

H = {"Origin": ORIGIN}
GROUP = -4001


def ask(web, client_id):
    r = web.post(url(client_id, "/group"), headers=H)
    assert r.status_code == 201 and r.headers["cache-control"] == "no-store", r.text
    head, code = r.json()["link"].split("?startgroup=")
    assert head == "https://t.me/" + BOT
    return code


def code_for(db, client, user, report=True):
    code = link.issue(db, client.id, user, "group", "@" + BOT, report=report)["code"]
    db.commit()
    return code


def enter(web, number, code, chat_id=GROUP):
    r = post_update(web, group_msg(number, "/start@%s %s" % (BOT, code), chat_id=chat_id))
    assert r.status_code == 200
    return r.json().get("text")


def groups(db):
    db.expire_all()
    return list(db.scalars(select(NotifyChat).order_by(NotifyChat.linked_at, NotifyChat.id)))


@pytest.fixture
def ready(db, tgw):  # noqa: F811
    configure_bot(db, tgw)


def test_group_gets_the_report_of_its_site(web, db, mine, ready, tgw):  # noqa: F811
    """Весь путь: ссылка из списка, бот в группе, отчет включен без захода в «Уведомления» и уходит в эту группу."""
    client_id, user = mine
    said = enter(web, 1, ask(web, client_id))
    host = db.scalar(select(Site.url).where(Site.client_id == client_id)).split("//")[1].strip("/")
    assert "отчет по сайту %s." % host in said and "на паузе" not in said
    chat, = groups(db)
    assert (chat.client_id, chat.tg_chat_id, chat.kinds, chat.consent_by) == (client_id, GROUP, [KIND], user)
    assert chat.consent_at is not None
    log = {a.action: a.detail for a in db.scalars(select(AuditLog).where(AuditLog.client_id == client_id))}
    assert log["notify.code"]["report"] is True and log["notify.link"]["report"] is True
    listed, = web.get(url(client_id)).json()["chats"]
    assert (listed["type"], listed["weekly"], listed["state"]) == ("group", True, "active")
    assert send(web, client_id, chat.id).status_code == 202
    run(tgw)
    message, = [m for m in tgw.sent() if m["chat_id"] == GROUP]
    assert "Сайт: " + host in message["text"]


def test_next_week_goes_to_the_group_by_itself(web, db, full, ready, tgw):  # noqa: F811
    client = db.get(Client, full)
    _, user = make_client(db, "Чужой", "anna")
    db.add(Membership(user_id=user.id, client_id=full, role="owner"))
    db.commit()
    enter(web, 1, code_for(db, client, user))
    assert built(full)[0] == "built"
    assert [(r.client_id, r.status) for r in rows(db)] == [(full, "pending")]


def test_only_the_owner_connects_and_disconnects(web, db, mine, ready):  # noqa: F811
    client_id, user = mine
    chat = chat_of(db, client_id, GROUP, chat_type="group")
    member = db.scalar(select(Membership).where(Membership.client_id == client_id, Membership.user_id == user))
    member.role = "member"
    db.commit()
    tail = "/chats/%s" % chat.id
    assert web.post(url(client_id, "/group"), headers=H).json()["error"] == "owner_only"
    assert web.delete(url(client_id, tail), headers=H).json()["error"] == "owner_only"
    db.delete(member)
    db.commit()
    assert web.post(url(client_id, "/group"), headers=H).status_code == 404
    assert web.delete(url(client_id, tail), headers=H).status_code == 404
    assert reload(db, chat).status == "active" and db.scalar(select(NotifyLinkCode.id)) is None


def test_no_bot_no_link(web, db, mine):  # noqa: F811
    client_id, _ = mine
    r = web.post(url(client_id, "/group"), headers=H)
    assert (r.status_code, r.json()["error"]) == (409, "bot_not_configured")


def test_too_many_links(web, db, mine, ready):  # noqa: F811
    client_id, _ = mine
    for _ in range(link.CODES_PER_HOUR):
        ask(web, client_id)
    r = web.post(url(client_id, "/group"), headers=H)
    assert (r.status_code, r.json()["error"], r.headers["retry-after"]) == (429, "rate_limited", "3600")


def test_disconnect_frees_the_group_and_drops_the_queue(web, db, mine, ready):  # noqa: F811
    client_id, _ = mine
    enter(web, 1, ask(web, client_id))
    chat, = groups(db)
    assert send(web, client_id, chat.id).status_code == 202
    own = uuid.UUID(web.headers["X-Echo-Project"])
    # чат этого сайта через другой свой сайт не отвязать
    assert web.delete(url(own, "/chats/%s" % chat.id), headers=H).status_code == 404
    assert web.delete(url(client_id, "/chats/%s" % chat.id), headers=H).status_code == 204
    assert reload(db, chat).status == "unlinked"
    assert [(r.status, r.error) for r in rows(db)] == [("cancelled", "unlinked")]
    assert web.get(url(client_id)).json()["chats"] == []
    assert web.delete(url(client_id, "/chats/%s" % chat.id), headers=H).status_code == 404
    assert "отчет по сайту" in enter(web, 2, ask(web, own))  # группа свободна для другого сайта


def test_group_of_another_site_is_refused_and_the_link_survives(web, db, bot):
    """Сотрудник открыл ссылку второго клиента в группе первого: отчет второго туда не попадает, ссылка еще годится."""
    first, anna = make_client(db, "Первый", "anna")
    second, boris = make_client(db, "Второй", "boris")
    enter(web, 1, code_for(db, first, anna))
    code = code_for(db, second, boris)
    said = enter(web, 2, code)
    assert said == TEXT_GROUP_BUSY and "Первый" not in said
    assert [c.client_id for c in groups(db)] == [first.id]
    assert "«" not in enter(web, 3, code, -4002) and [c.tg_chat_id for c in groups(db)] == [GROUP, -4002]
    assert enter(web, 4, code, -4003) == TEXT_BAD_CODE  # и работает один раз
    assert enter(web, 5, code, GROUP) == TEXT_BAD_CODE  # потраченная ссылка не говорит, занята ли группа


@pytest.mark.parametrize("theirs,report,busy", [
    ({"kinds": ("published",)}, True, True),       # в группе люди другого сайта: наш отчет им не показываем
    ({"kinds": (KIND,)}, False, True),             # в группе чужой отчет: наши люди в нее не входят
    ({"kinds": (KIND,), "paused": True}, False, True),
    ({"kinds": ("published",)}, False, False),     # обычные сводки делят группу, как раньше
    ({"kinds": (KIND,), "status": "stopped"}, True, False),
    ({"kinds": (KIND,), "status": "unlinked"}, True, False),
])
def test_when_the_group_is_taken(web, db, bot, theirs, report, busy):
    first, _ = make_client(db, "Первый", "anna")
    second, boris = make_client(db, "Второй", "boris")
    make_chat(db, first, GROUP, chat_type="group", **theirs)
    said = enter(web, 1, code_for(db, second, boris, report))
    assert (said == TEXT_GROUP_BUSY) is busy
    assert [c.client_id for c in groups(db)].count(second.id) == (0 if busy else 1)


def test_private_chat_of_the_employee_may_hold_many_sites(web, db, bot):
    first, _ = make_client(db, "Первый", "anna")
    second, boris = make_client(db, "Второй", "boris")
    make_chat(db, first, 77, kinds=(KIND,))
    code = link.issue(db, second.id, boris, "private", "@" + BOT)["code"]
    db.commit()
    post_update(web, private_msg(1, "/start " + code, chat_id=77))
    assert len(groups(db)) == 2


def test_stopped_group_does_not_come_back_into_someone_elses(web, db, bot):
    """Группу первого остановили, ее занял второй; обычный код первого вернул бы его прежний отчет в чужую группу."""
    first, anna = make_client(db, "Первый", "anna")
    second, _ = make_client(db, "Второй", "boris")
    old = make_chat(db, first, GROUP, chat_type="group", kinds=(KIND,), status="stopped")
    make_chat(db, second, GROUP, chat_type="group", kinds=("published",))
    assert enter(web, 1, code_for(db, first, anna, report=False)) == TEXT_GROUP_BUSY
    assert reload(db, old).status == "stopped"


def test_report_is_not_switched_on_in_a_shared_group(web, db, mine, ready):  # noqa: F811
    """Группу уже делят два сайта: отчет в ней не включить ни отправкой из списка, ни галочкой в «Уведомлениях»."""
    client_id, _ = mine
    other, _ = make_client(db, "Второй", "boris")
    make_chat(db, other, GROUP, chat_type="group")
    chat = chat_of(db, client_id, GROUP, chat_type="group")
    r = send(web, client_id, chat.id)
    assert (r.status_code, r.json()["error"]) == (409, "group_busy")
    r = web.patch("/api/notify/telegram/chats/%s" % chat.id, json={"kinds": ["published", KIND]},
                  headers=H | {"X-Echo-Project": str(client_id)})
    assert (r.status_code, r.json()["error"]) == (409, "group_busy")
    assert reload(db, chat).kinds == ["published"] and rows(db) == []


def test_reconnect_keeps_other_kinds_and_the_pause(web, db, bot):
    client, user = make_client(db)
    chat = make_chat(db, client, GROUP, chat_type="group", kinds=("published",), paused=True)
    agreed = chat.consent_at
    assert "на паузе" in enter(web, 1, code_for(db, client, user))
    got = reload(db, chat)
    assert (got.kinds, got.consent_at) == (["published", KIND], agreed) and got.paused_at is not None
    enter(web, 2, code_for(db, client, user))
    assert reload(db, chat).kinds == ["published", KIND]


def test_two_sites_enter_one_group_at_once(db, bot):
    """Две ссылки разных клиентов погашены в одной группе одновременно: отчет включен только у одного."""
    pairs = [make_client(db, "Сайт %d" % n, "user%d" % n) for n in range(2)]
    codes = [code_for(db, client, user) for client, user in pairs]
    barrier = threading.Barrier(2)

    def hit(code):
        with session_factory()() as other:
            other.execute(text("SELECT 1"))
            barrier.wait()
            result = link.redeem(other, code, GROUP, "group", "Г")
            other.commit()
            return result.status

    with ThreadPoolExecutor(2) as pool:
        assert sorted(pool.map(hit, codes)) == ["group_busy", "ok"]
    assert len(groups(db)) == 1


def test_switching_on_and_entering_do_not_deadlock(web, db, mine, ready):  # noqa: F811
    """Кнопка «Отправить» и повторная ссылка в той же группе берут замок чата раньше строки: ждут, а не падают."""
    client_id, user = mine
    chat = chat_of(db, client_id, GROUP, chat_type="group")
    code = ask(web, client_id)
    order = []
    with session_factory()() as first:
        link.lock_client(first, client_id)
        link.lock_group(first, GROUP)
        worker = threading.Thread(target=lambda: order.append(send(web, client_id, chat.id).status_code))
        worker.start()
        worker.join(1)
        assert worker.is_alive()  # кнопка ждет замок чата и строку еще не держит
        first.execute(text("SET LOCAL lock_timeout = '2s'"))
        assert link.redeem(first, code, GROUP, "group", "Г").status == "ok"
        first.commit()
    worker.join(20)
    assert order == [202]
    assert db.scalar(select(NotifyReportMessage.status)) == "pending"
