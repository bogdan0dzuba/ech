"""Отписка по ссылке из письма (echo_api.mail_unsubscribe): без входа, один человек и один проект, только выключает."""
import re
import uuid

import pytest
from fastapi.testclient import TestClient
from notify_support import make_article
from sqlalchemy import select
from test_client_mail import DAY, Box, go, world

from echo_api import mail_unsubscribe
from echo_api.main import app
from echo_api.models import AuditLog, Membership


@pytest.fixture
def out():
    """Человек без входа: ни cookie, ни Origin кабинета, как у почтовой службы."""
    with TestClient(app) as c:
        yield c


def path_of(url):
    assert url.startswith("https://api.echo-ai.tech/mail/unsubscribe?t=")
    return url.removeprefix("https://api.echo-ai.tech")


def member_of(db, client, user):
    db.expire_all()
    return db.get(Membership, (user.id, client.id))


def notes(db):
    return [x.detail for x in db.scalars(select(AuditLog).where(AuditLog.action == "notify.mail"))]


def test_letter_carries_link_and_one_click_turns_it_off(db, out):
    client, user = world(db)
    db.get(Membership, (user.id, client.id)).mail_reports = True
    db.commit()
    make_article(db, client)
    box = Box()
    go(box)
    html, url = box.parts
    assert url in box.sent[0][2] and 'href="%s"' % url in html
    r = out.post(path_of(url), data={"List-Unsubscribe": "One-Click"}, follow_redirects=False)
    assert r.status_code == 200 and "Вы отписаны" in r.text
    member = member_of(db, client, user)
    assert member.mail_notify is False and member.mail_reports is False
    assert notes(db) == [{"via": "letter", "on": False, "reports_on": False}]
    make_article(db, client, "Новая статья")
    after = Box()
    go(after, DAY.replace(day=20))
    assert after.sent == []


def test_opening_the_link_changes_nothing(db, out):
    """Почтовые службы сами открывают ссылки из писем ради проверки: отписывает только кнопка."""
    client, user = world(db, name="Кухни <b>")
    path = path_of(mail_unsubscribe.link(user.id, client.id))
    r = out.get(path)
    assert r.status_code == 200 and "Кухни &lt;b&gt;" in r.text and 'method="post"' in r.text
    assert r.headers["cache-control"] == "no-store" and "form-action 'self'" in r.headers["content-security-policy"]
    assert member_of(db, client, user).mail_notify is True
    action = re.search(r'action="([^"]+)"', r.text).group(1)
    assert "Вы отписаны" in out.post(action).text
    assert member_of(db, client, user).mail_notify is False


def test_second_click_is_harmless(db, out):
    client, user = world(db)
    path = path_of(mail_unsubscribe.link(user.id, client.id))
    for _ in range(2):
        assert out.post(path).status_code == 200
    assert "Вы отписаны" in out.get(path).text
    assert len(notes(db)) == 1


def test_link_touches_only_its_person_and_project(db, out):
    client, user = world(db)
    other, other_user = world(db, name="Второй", owner="petr", email="petr@example.ru")
    db.add_all([Membership(user_id=user.id, client_id=other.id, role="owner", mail_notify=True),  # второй проект
                Membership(user_id=other_user.id, client_id=client.id, role="owner", mail_notify=True)])  # совладелец
    db.commit()
    assert out.post(path_of(mail_unsubscribe.link(user.id, client.id))).status_code == 200
    assert member_of(db, client, user).mail_notify is False
    for project, person in ((client, other_user), (other, user), (other, other_user)):
        assert member_of(db, project, person).mail_notify is True


@pytest.mark.parametrize("bad", ["", "x", "A" * 64, "ж" * 64, "\x00" * 64, "=" * 64])
def test_forged_link_is_refused(db, out, bad):
    client, user = world(db)
    for r in (out.get(mail_unsubscribe.PATH, params={"t": bad}), out.post(mail_unsubscribe.PATH, params={"t": bad})):
        assert r.status_code == 404 and "Ссылка не сработала" in r.text
    assert member_of(db, client, user).mail_notify is True


def test_every_byte_of_the_link_is_signed(db):
    client, user = world(db)
    token = mail_unsubscribe.link(user.id, client.id).rsplit("=", 1)[1]
    assert mail_unsubscribe.read(token) == (user.id, client.id)
    for n in range(len(token)):
        assert mail_unsubscribe.read(token[:n] + ("A" if token[n] != "A" else "B") + token[n + 1:]) is None, n


def test_person_who_left_the_project_sees_done(db, out):
    path = path_of(mail_unsubscribe.link(uuid.uuid4(), uuid.uuid4()))
    assert "Вы отписаны" in out.get(path).text and out.post(path).status_code == 200
    assert notes(db) == []


def test_reports_only_person_can_leave_too(db, out):
    client, user = world(db)
    member = db.get(Membership, (user.id, client.id))
    member.mail_notify, member.mail_reports = False, True
    db.commit()
    path = path_of(mail_unsubscribe.link(user.id, client.id))
    assert 'method="post"' in out.get(path).text and out.post(path).status_code == 200
    assert member_of(db, client, user).mail_reports is False and notes(db) == [{"via": "letter", "reports_on": False}]
