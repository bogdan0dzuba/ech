"""Группа Telegram для недельного отчета из списка сайтов: ссылка, включение, отвязка, чужой сайт в той же группе."""
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor

import pytest
from helpers import ORIGIN
from notify_support import BOT, configure_bot, group_msg, make_chat, make_client, post_update, private_msg, reload
from sqlalchemy import select, text, update
from test_notify_report import KIND, built, rows, run, tgw  # noqa: F401
from test_person_locks import act, meet, paused_at
from test_site_report import chat_of, mine, send, url  # noqa: F401
from test_weekly_report import cid, clock, full  # noqa: F401

from echo_api.database import session_factory
from echo_api.models import AppUser, AuditLog, Client, Membership, NotifyChat, NotifyLinkCode, NotifyReportMessage, Site
from echo_api.notify import link
from echo_api.notify.webhook import (
    TEXT_BAD_CODE,
    TEXT_BAD_LINK,
    TEXT_GROUP_BUSY,
    TEXT_LIMIT,
    TEXT_LIMIT_REPORT,
    migrate,
)

H = {"Origin": ORIGIN}
GROUP = -4001
MONTH = link.MONTH_KIND


def ask(web, client_id, with_id=False):
    r = web.post(url(client_id, "/group"), headers=H)
    assert r.status_code == 201 and r.headers["cache-control"] == "no-store", r.text
    head, code = r.json()["link"].split("?startgroup=")
    assert head == "https://t.me/" + BOT
    return (code, r.json()["id"]) if with_id else code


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
    assert "отчет по сайту %s:" % host in said and "на паузе" not in said
    chat, = groups(db)
    assert (chat.client_id, chat.tg_chat_id, chat.kinds, chat.consent_by) == (client_id, GROUP, [KIND, MONTH], user)
    assert chat.consent_at is not None
    log = {a.action: a.detail for a in db.scalars(select(AuditLog).where(AuditLog.client_id == client_id))}
    assert log["notify.code"]["report"] is True and log["notify.link"]["report"] is True
    listed, = web.get(url(client_id)).json()["chats"]
    assert (listed["type"], listed["weekly"], listed["state"]) == ("group", True, "active")
    assert send(web, client_id, chat.id).status_code == 202
    run(tgw)
    message, = [m for m in tgw.sent() if m["chat_id"] == GROUP]
    assert "Сайт: <b>%s</b>" % host in message["rich_message"]["html"]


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


def test_group_of_another_site_is_refused_and_the_link_dies(web, db, bot):
    """Сотрудник открыл ссылку второго клиента в группе первого. Команду с кодом видят люди первого: в своей группе с
    ботом они получили бы отчет второго, поэтому отказ гасит код."""
    first, anna = make_client(db, "Первый", "anna")
    second, boris = make_client(db, "Второй", "boris")
    enter(web, 1, code_for(db, first, anna))
    code = code_for(db, second, boris)
    said = enter(web, 2, code)
    assert said == TEXT_GROUP_BUSY and "Первый" not in said
    assert [c.client_id for c in groups(db)] == [first.id]
    assert enter(web, 3, code, -4002) == TEXT_BAD_LINK and len(groups(db)) == 1
    assert enter(web, 4, code, GROUP) == TEXT_BAD_LINK  # потраченная ссылка не говорит, занята ли группа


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
    assert (got.kinds, got.consent_at) == (["published", KIND, MONTH], agreed) and got.paused_at is not None
    enter(web, 2, code_for(db, client, user))
    assert reload(db, chat).kinds == ["published", KIND, MONTH]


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


@pytest.mark.parametrize("change", ["disabled", "member", "gone"])
def test_link_of_a_former_owner_is_dead(web, db, bot, change):
    client, user = make_client(db)
    code = code_for(db, client, user)
    member = db.scalar(select(Membership).where(Membership.client_id == client.id))
    if change == "disabled":
        user.disabled_at = user.created_at
    elif change == "member":
        member.role = "member"
    else:
        db.delete(member)
    db.commit()
    assert enter(web, 1, code) == TEXT_BAD_LINK and groups(db) == []


@pytest.mark.parametrize("ours,theirs,moved", [
    ((KIND,), ("published",), False), (("published",), (KIND,), False), (("published",), ("published",), True)])
def test_supergroup_taken_by_another_site(db, bot, ours, theirs, moved):
    """Весть о переходе в супергруппу запоздала, и новую группу успел занять другой сайт."""
    first, _ = make_client(db, "Первый", "anna")
    second, _ = make_client(db, "Второй", "boris")
    old = make_chat(db, first, GROUP, chat_type="group", kinds=ours)
    make_chat(db, second, -1001234567890, chat_type="supergroup", kinds=theirs)
    migrate(db, GROUP, -1001234567890)
    db.commit()
    got = reload(db, old)
    assert (got.status, got.tg_chat_id) == (("active", -1001234567890) if moved else ("blocked", GROUP))


def test_supergroup_keeps_those_who_shared_the_group(db, bot):
    """Группу делили еще до правила: переход в супергруппу никого не отключает."""
    pairs = [make_client(db, "Сайт %d" % n, "user%d" % n) for n in range(2)]
    for client, _ in pairs:
        make_chat(db, client, GROUP, chat_type="group", kinds=(KIND,))
    migrate(db, GROUP, -1001234567890)
    db.commit()
    assert [(c.status, c.tg_chat_id) for c in groups(db)] == [("active", -1001234567890)] * 2


def test_screen_learns_what_became_of_the_link(web, db, mine, ready):  # noqa: F811
    client_id, _ = mine
    other, boris = make_client(db, "Второй", "boris")
    own = web.headers["X-Echo-Project"]

    def state(code_id, project=client_id):
        return web.get(url(project, "/group/%s" % code_id))

    code, first = ask(web, client_id, with_id=True)
    assert state(first).json() == {"state": "waiting", "chat": None} and code not in state(first).text
    assert state(first, own).status_code == state(uuid.uuid4()).status_code == 404
    enter(web, 1, code)
    assert state(first).json() == {"state": "connected", "chat": {"type": "group", "title": "Наша группа"}}
    make_chat(db, other, -4002, chat_type="group")
    code, second = ask(web, client_id, with_id=True)
    enter(web, 2, code, -4002)
    assert state(second).json() == {"state": "refused", "chat": None}
    _, third = ask(web, client_id, with_id=True)
    db.execute(text("UPDATE notify_link_code SET expires_at = now() - interval '1 second' WHERE used_at IS NULL"))
    db.commit()
    assert state(third).json()["state"] == "expired"
    plain = link.issue(db, client_id, db.get(AppUser, mine[1]), "group", "@" + BOT)["id"]
    db.commit()
    assert state(plain).status_code == 404  # обычный код «Уведомлений» этот маршрут не показывает


def test_neighbours_are_not_touched(web, db, mine, ready):  # noqa: F811
    """Другой клиент и другой чат того же сайта: отчет, согласие и отвязка их не задевают."""
    client_id, user = mine
    other, _ = make_client(db, "Сосед", "boris")
    theirs = make_chat(db, other, -5001, chat_type="group", consent=False, paused=True)
    second = chat_of(db, client_id, -5002, chat_type="group", consent=False)
    said = enter(web, 1, ask(web, client_id))
    assert "на паузе" not in said
    for chat in (theirs, second):
        got = reload(db, chat)
        assert (got.kinds, got.consent_at) == (["published"], None)
    linked = db.scalar(select(NotifyChat).where(NotifyChat.tg_chat_id == GROUP))
    assert web.delete(url(client_id, "/chats/%s" % linked.id), headers=H).status_code == 204
    assert [reload(db, c).status for c in (linked, second, theirs)] == ["unlinked", "active", "active"]


def test_owner_of_another_site_does_not_vouch_for_the_link(web, db, bot):
    """Выдавший больше не владелец этого сайта, хотя владеет другим, а у этого сайта есть другой владелец."""
    client, anna = make_client(db, "Первый", "anna")
    other, boris = make_client(db, "Второй", "boris")
    code = code_for(db, client, anna)
    mine_ = db.scalar(select(Membership).where(Membership.user_id == anna.id))
    theirs = db.scalar(select(Membership).where(Membership.user_id == boris.id))
    db.delete(mine_)
    db.delete(theirs)
    db.flush()
    db.add_all([Membership(user_id=anna.id, client_id=other.id, role="owner"),
                Membership(user_id=boris.id, client_id=client.id, role="owner")])
    db.commit()
    assert enter(web, 1, code) == TEXT_BAD_LINK and groups(db) == []


def test_ordinary_code_is_not_marked_as_report(web, db, bot):
    client, user = make_client(db)
    enter(web, 1, code_for(db, client, user, report=False))
    chat, = groups(db)
    assert (chat.kinds, chat.consent_at) == ([], None)
    assert not [a for a in db.scalars(select(AuditLog)) if "report" in (a.detail or {})]


def test_supergroup_moves_only_that_group(db, bot):
    client, _ = make_client(db)
    moved = make_chat(db, client, GROUP, chat_type="group")
    beside = make_chat(db, client, -4002, chat_type="group")
    other, _ = make_client(db, "Второй", "boris")
    private = make_chat(db, other, GROUP)  # тот же номер у личного чата: переход группы его не касается
    migrate(db, GROUP, -1001234567890)
    db.commit()
    assert [(c.tg_chat_id, c.status) for c in (reload(db, m) for m in (moved, beside, private))] == [
        (-1001234567890, "active"), (-4002, "active"), (GROUP, "active")]


def test_bot_names_the_site_of_the_link(web, db, bot):
    """Сайтов несколько: в группе назван тот, для которого взяли ссылку, даже если он заведен позже."""
    for number, login in enumerate(("anna", "boris"), 1):
        client, user = make_client(db, login, login)
        db.add(Site(client_id=client.id, url="https://%s.example" % login))
        said = enter(web, number, code_for(db, client, user), chat_id=GROUP - number)
        assert "отчет по сайту %s.example:" % login in said


def test_ordinary_code_answer_has_no_internal_id(web, db, mine, ready):  # noqa: F811
    r = web.post("/api/notify/telegram/codes", json={"purpose": "group"}, headers=H | {"X-Echo-Project": str(mine[0])})
    assert r.status_code == 201 and "id" not in r.json(), r.text


def test_ticking_the_box_waits_for_the_group_lock(web, db, mine, ready):  # noqa: F811
    """Галочка «Недельный отчет» ждет того, кто сейчас занимает эту группу, и после него получает отказ."""
    client_id, _ = mine
    other, _ = make_client(db, "Второй", "boris")
    chat_of(db, client_id, -4002, chat_type="group")  # замок берется по номеру своей группы, а не первой попавшейся
    chat = chat_of(db, client_id, GROUP, chat_type="group")
    answer = []

    def tick():
        r = web.patch("/api/notify/telegram/chats/%s" % chat.id, json={"kinds": [KIND]},
                      headers=H | {"X-Echo-Project": str(client_id)})
        answer.append((r.status_code, r.json().get("error")))

    with session_factory()() as first:
        link.lock_group(first, GROUP)
        worker = threading.Thread(target=tick)
        worker.start()
        worker.join(1)
        assert worker.is_alive()
        make_chat(first, first.get(Client, other.id), GROUP, chat_type="group")  # фиксирует и отпускает замок
    worker.join(20)
    assert answer == [(409, "group_busy")]


@pytest.mark.parametrize("press", ["tick", "send"])
def test_group_becomes_supergroup_while_the_report_is_switched_on(web, db, mine, ready, press):  # noqa: F811
    """Группа переехала, пока нажимали: замок взят по прежнему номеру, соседа по новому не видно. Отчет не включаем."""
    new_id = -1001234567890
    client_id, _ = mine
    chat = chat_of(db, client_id, GROUP, chat_type="group", kinds=("published",))
    chat_id = chat.id

    def pressed():
        if press == "send":
            return send(web, client_id, chat_id)
        return web.patch("/api/notify/telegram/chats/%s" % chat_id, json={"kinds": [KIND]},
                         headers=H | {"X-Echo-Project": str(client_id)})

    db.rollback()
    with ThreadPoolExecutor(1) as pool, paused_at(r"FROM notify_chat .*FOR UPDATE") as (reached, go):
        job = pool.submit(pressed)
        assert reached.wait(10)
        with session_factory()() as s:
            migrate(s, GROUP, new_id)
            s.commit()
        go.set()
        r = job.result(20)
    assert (r.status_code, r.json().get("error") or r.json().get("detail")) == (409, "chat_moved")
    got = reload(db, chat)
    assert (got.tg_chat_id, got.kinds) == (new_id, ["published"])


def test_plain_code_of_former_owner_does_not_restart_the_report(web, db, bot):
    client, user = make_client(db)
    chat = make_chat(db, client, GROUP, chat_type="group", kinds=(KIND,), status="stopped")
    code = code_for(db, client, user, report=False)
    db.delete(db.scalar(select(Membership).where(Membership.user_id == user.id)))
    db.commit()
    assert enter(web, 1, code) == TEXT_BAD_CODE and reload(db, chat).status == "stopped"


def test_move_to_supergroup_waits_for_the_other_site(db, bot):
    """Второй сайт занимает новую группу, в этот миг приходит весть о переходе первой: отчет туда не переносится."""
    new_id = -1001234567890
    first, _ = make_client(db, "Первый", "anna")
    second, user = make_client(db, "Второй", "boris")
    chat = make_chat(db, first, GROUP, chat_type="group", kinds=(KIND,))
    code = code_for(db, second, user, report=False)
    got, _ = meet(db, act(db, lambda s: link.redeem(s, code, new_id, "supergroup", "Г").status),
                  r"INSERT INTO notify_chat", act(db, lambda s: migrate(s, GROUP, new_id)))
    moved = reload(db, chat)
    assert (got, moved.status, moved.tg_chat_id) == ("ok", "blocked", GROUP)


def test_link_state_is_for_the_owner_only(web, db, mine, ready):  # noqa: F811
    client_id, user = mine
    _, code_id = ask(web, client_id, with_id=True)
    db.execute(update(Membership).where(Membership.client_id == client_id, Membership.user_id == user)
               .values(role="member"))
    db.commit()
    r = web.get(url(client_id, "/group/%s" % code_id))
    assert r.status_code == 403, r.text


def test_chat_limit_burns_the_report_link(web, db, bot):
    """Ссылку показали в группе, а места нет: в другой группе она потом не сработает."""
    client, user = make_client(db)
    code = code_for(db, client, user)
    chats = [make_chat(db, client, -5000 - n, chat_type="group") for n in range(link.MAX_CHATS)]
    assert enter(web, 1, code) == TEXT_LIMIT + TEXT_LIMIT_REPORT
    chats[0].status = "unlinked"
    db.commit()
    assert enter(web, 2, code, chat_id=-7777) == TEXT_BAD_LINK
