"""«Написать нам» из кабинета (echo_api.help_requests, Issue #560): письмо команде, номер клиенту, уведомление без слов
клиента, пределы, изоляция. Почта и Telegram подменяются списками."""
import dataclasses
import re
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from pathlib import Path

import pytest
from helpers import ORIGIN, sign_in
from sqlalchemy import delete, select, update
from sqlalchemy.exc import OperationalError
from test_blog import second_client
from test_strategy_api import client_of, sign_boss

from echo_api import alert_sites, help_requests, mail
from echo_api.config import get_settings
from echo_api.email_routes import get_mailer
from echo_api.main import app
from echo_api.models import AppUser, AuditLog, Site, now

H = {"Origin": ORIGIN}
SECRET = "Не пускает в Метрику, пишите на katya@example.com,\nпароль Qwerty12345"


class Postbox:
    def __init__(self):
        self.sent, self.error = [], None

    def __call__(self, to, subject, text, *, reply_to=None):
        if self.error:
            raise self.error
        self.sent.append((to, subject, text, reply_to))


def ask(web, note=SECRET, step="metrika", **more):
    return web.post("/api/help", json={"step": step, "note": note, **more}, headers=H)


def rows(db):
    db.expire_all()
    return db.scalars(select(AuditLog).where(AuditLog.action == "help.sent").order_by(AuditLog.id)).all()


@pytest.fixture
def box():
    b = Postbox()
    app.dependency_overrides[get_mailer] = lambda: b
    yield b
    app.dependency_overrides.pop(get_mailer, None)


@pytest.fixture
def told(monkeypatch):
    said = []
    monkeypatch.setattr(help_requests.alerts, "send_async", said.append)
    return said


@pytest.fixture
def client(web, db, gw, box, told):
    sign_in(web)
    assert web.put("/api/site", json={"url": "acme.ru", "engine": "tilda"}, headers=H).status_code == 200
    db.execute(update(AppUser).where(AppUser.yandex_login == "ivan").values(yandex_email="ivan@example.com"))
    db.commit()
    return client_of(db)


def test_team_gets_letter_client_gets_number(web, db, client, box, told):
    r = ask(web, code="counter_missing")
    assert r.status_code == 201
    number = r.json()["number"]
    (to, subject, text, reply_to), = box.sent
    assert (to, reply_to) == ("info@echo-ai.tech", "ivan@example.com")
    assert subject == "Обращение № %d: acme.ru, Яндекс Метрика" % number
    assert text.endswith("Что пишет клиент:\n\n%s\n" % SECRET)
    for part in ("https://acme.ru", "Tilda", "Шаг: Яндекс Метрика", "Последняя ошибка: counter_missing",
                 "Кому ответить: ivan@example.com", "/admin/clients/%s" % client, "Ответ на это письмо уйдет клиенту"):
        assert part in text
    config = mail.MailConfig("k", "s", "noreply@echo-ai.tech")  # такое письмо настоящая почта собирает
    letter = mail.build(config, to, subject, text, reply_to=reply_to)
    assert letter["Reply-To"] == "ivan@example.com" and SECRET in letter.get_content()

    row, = rows(db)
    assert (row.id, row.client_id, row.actor_role) == (number, client, "client")
    assert row.detail == {"step": "metrika", "code": "counter_missing"}  # слов клиента у нас нет

    said, = told
    for body in (said, said.rich):
        for part in ("acme.ru", "№ %d" % number, "Яндекс Метрика", "info@echo-ai.tech"):
            assert part in body
        for hidden in ("katya", "Qwerty", "Не пускает", "counter_missing", "ivan"):
            assert hidden not in body


@pytest.mark.parametrize("email", [None, "ivan@почта.рф"])
def test_no_usable_address_is_said_in_the_letter(web, db, client, box, email):
    db.execute(update(AppUser).where(AppUser.yandex_login == "ivan").values(email=None, yandex_email=email))
    db.execute(delete(Site))
    db.commit()
    assert ask(web, step="site").status_code == 201
    _, subject, text, reply_to = box.sent[0]
    assert reply_to is None and "Ответ на это письмо уйдет клиенту" not in text and "Сайт: еще не указан" in text
    assert "Кому ответить: " + (email or "почты нет, логин Яндекса ivan") in text


@pytest.mark.parametrize("error", [mail.MailDisabled("нет"), mail.MailRejected("нет"), mail.MailError("нет")])
def test_letter_not_accepted_is_honest_refusal(web, db, client, box, told, error):
    box.error = error
    for _ in range(7):  # неудачи предел не тратят
        r = ask(web)
        assert (r.status_code, r.json()) == (503, {"error": "help_unavailable"})
    assert rows(db) == [] and told == []
    box.error = None
    assert ask(web).status_code == 201 and len(told) == 1


def test_letter_accepted_but_journal_failed(web, db, client, box, told, monkeypatch):
    """Письмо у команды: говорить «не отправилось» неправда. Теряется строка журнала, не обращение."""
    def broken(*_):
        raise OperationalError("insert", {}, Exception("нет связи"))

    monkeypatch.setattr(help_requests, "client_first", broken)
    r = ask(web)
    assert r.status_code == 201 and "№ %d" % r.json()["number"] in box.sent[0][1]
    assert rows(db) == [] and len(told) == 1


def test_limits_hold(web, db, client, box):
    db.add_all(AuditLog(client_id=client, actor_role="client", action="site.saved") for _ in range(20))  # не обращения
    db.commit()
    for n in range(5):
        assert ask(web, "вопрос %d" % n).status_code == 201
    r = ask(web, "шестой за час")
    assert r.status_code == 429 and r.json()["error"] == "rate_limited" and 3500 < int(r.headers["Retry-After"]) <= 3600
    assert len(box.sent) == 5
    for _ in range(2):
        db.execute(update(AuditLog).where(AuditLog.action == "help.sent").values(created_at=now() - timedelta(hours=2)))
        db.commit()
        for n in range(5):
            assert ask(web, "день %d" % n).status_code == 201
    db.execute(update(AuditLog).where(AuditLog.action == "help.sent").values(created_at=now() - timedelta(hours=2)))
    db.commit()
    r = ask(web, "шестнадцатый за день")
    assert r.status_code == 429 and int(r.headers["Retry-After"]) > 3600 and len(box.sent) == 15


def test_second_request_does_not_wait_for_the_first_letter(web, db, client):
    """Предел не обойти разом: пока письмо идет, второй запрос проекта получает отказ сразу."""
    going, go_on, sent = threading.Event(), threading.Event(), []

    def slow(*args, **_):
        going.set()
        assert go_on.wait(20)
        sent.append(args)

    app.dependency_overrides[get_mailer] = lambda: slow
    with ThreadPoolExecutor(1) as pool:
        first = pool.submit(ask, web)
        assert going.wait(20)
        second = ask(web, "второе")
        saved = web.put("/api/site", json={"url": "acme.ru", "engine": "other"}, headers=H)  # письма не ждет
        go_on.set()
        assert first.result().status_code == 201
    assert saved.status_code == 200
    assert (second.status_code, second.json()["error"], second.headers["Retry-After"]) == (429, "help_busy", "10")
    assert len(sent) == 1


def test_limit_belongs_to_one_client(web, db, gw, client, box):
    for n in range(5):
        ask(web, "вопрос %d" % n)
    assert ask(web, "лишний").status_code == 429
    other = second_client(gw, db)
    assert ask(other, "чужой вопрос").status_code == 201
    text = box.sent[-1][2]
    assert str(client_of(db, "petr")) in text and str(client) not in text and "ivan" not in text


def test_staff_view_cannot_write(web, db, gw, client, box, monkeypatch):
    team = sign_boss(gw, monkeypatch)
    r = team.post("/api/help", json={"step": "site", "note": "от чужого имени"},
                  headers={**H, "X-Echo-Project": str(client)})
    assert r.status_code == 403 and rows(db) == [] and box.sent == []


@pytest.mark.parametrize("body,code", [({"note": " \n\t"}, "note_required"), ({"note": "\x00\x01"}, "note_required"),
                                       ({"note": "ж" * 2001}, "note_too_long"), ({"step": "secret"}, "step_unknown"),
                                       ({"note": None}, None), ({"to": "other@example.com"}, None)])
def test_bad_input_is_refused(web, db, client, box, body, code):
    r = web.post("/api/help", json={"step": "site", "note": "вопрос", **body}, headers=H)
    assert r.status_code == 422 and rows(db) == [] and box.sent == []
    if code:
        assert r.json() == {"error": code}


def test_broken_letters_do_not_stop_the_mail(web, db, client, box):
    raw = '{"step": "site", "note": "\\ud800 вопрос"}'.encode()
    assert web.post("/api/help", content=raw, headers={**H, "Content-Type": "application/json"}).status_code == 201
    assert box.sent[0][2].endswith("\n\nвопрос\n")


@pytest.mark.parametrize("code", ["token=ya29.SECRET", "9" * 11, "x" * 65])
def test_strange_code_is_dropped_and_text_kept(web, db, client, box, code):
    assert ask(web, "ж" * 1990 + "\r\nвопрос\x07", code=code).status_code == 201
    text = box.sent[0][2]
    assert "Последняя ошибка: кабинет не передал" in text and code not in text and text.endswith("жж\nвопрос\n")
    assert rows(db)[0].detail == {"step": "metrika", "code": None}


def test_steps_are_topics_of_the_cabinet():
    """Новая тема помощи без слов для команды: кабинет получил бы отказ 422 вместо номера."""
    source = (Path(__file__).parents[2] / "web/src/help.ts").read_text()
    topics = re.search(r"export type TopicId =(.*?);", source, re.S).group(1)
    assert set(re.findall(r'"([a-z]+)"', topics)) == set(help_requests.STEPS)


def test_cabinet_names_the_same_mailbox():
    source = (Path(__file__).parents[2] / "web/src/config.ts").read_text()
    assert 'SUPPORT_EMAIL = "%s"' % mail.SUPPORT in source


def test_team_notice_opens_the_client_card(monkeypatch):
    changed = dataclasses.replace(get_settings(), app_origin="https://app.example.test")
    monkeypatch.setattr(alert_sites, "get_settings", lambda: changed)
    said = help_requests.notice(7, "a.ru", "metrika", "1")
    link = "https://app.example.test/admin/clients/1"
    assert said.endswith("\nОткрыть: " + link)
    assert '<p><a href="%s">Открыть a.ru в кабинете</a></p><footer>' % link in said.rich
