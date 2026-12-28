"""Срок хранения приглашения клиента (Issue #997): по чему не вошли, удаляется через 30 дней после конца срока, у
сработавшего через 30 дней стираются имя и телефон. Ходит ежедневная уборка audit_retention."""
from datetime import timedelta

import pytest
from sqlalchemy import select, text, update
from sqlalchemy.orm import Session
from test_client_invites import actions

from echo_api import audit_retention, client_invites
from echo_api.database import session_factory
from echo_api.models import AccessGrant, AppUser, Client, now

DAY = timedelta(days=1)
CONTACT = {"contact_name": "Анна", "contact_phone": "+79990000000", "note": "с вебинара"}


def grant(db, who, *, kind="client_invite", **over):
    row = AccessGrant(kind=kind, identity="email:%s@mail.ru" % who, label="%s@mail.ru" % who,
                      expires_at=over.pop("expires_at", now() + DAY), **over)
    db.add(row)
    db.commit()
    return row.id


def left(db):
    db.expire_all()
    return {g.label.split("@")[0]: g for g in db.scalars(select(AccessGrant))}


@pytest.fixture
def person(db):
    user = AppUser(email="ready@mail.ru", display_name="Клиент")
    db.add(user)
    db.commit()
    return user.id


def test_unused_invite_lives_thirty_days_after_its_end(db):
    old, edge = now() - 30 * DAY, timedelta(minutes=5)
    grant(db, "gone", expires_at=old - edge, **CONTACT)
    grant(db, "almost", expires_at=old + edge, **CONTACT)
    grant(db, "waiting", **CONTACT)
    grant(db, "team", kind="admin_invite", expires_at=old - edge)
    grant(db, "open", kind="signup", expires_at=None)
    out = audit_retention.run(session_factory())
    assert (out["invites_purged"], out["invite_contacts_cleared"]) == (1, 0)
    rows = left(db)
    assert set(rows) == {"almost", "waiting", "team", "open"}
    assert rows["almost"].contact_name == rows["waiting"].contact_name == "Анна"
    assert actions(db) == [("client.invite_expired", {"count": 1})]  # в журнале только число, адреса нет
    assert audit_retention.run(session_factory())["invites_purged"] == 0
    assert len(actions(db)) == 1


def test_contact_of_a_used_invite_is_erased(db, person):
    """Срок самого приглашения для вошедшего не важен: строка остается, она показывает, как он пришел."""
    project = Client(name="Проект", slug="c-kept0001")
    db.add(project)
    db.commit()
    long, late = now() - 31 * DAY, now() - 29 * DAY
    grant(db, "own", used_at=long, used_by=person, expires_at=long, invited_client_id=project.id, **CONTACT)
    grant(db, "other", used_at=long, used_by=person, expires_at=long, **CONTACT)
    grant(db, "fresh", used_at=late, used_by=person, expires_at=long, **CONTACT)
    grant(db, "bare", used_at=long, used_by=person, expires_at=long)
    grant(db, "phone", used_at=long, used_by=person, expires_at=long, contact_phone="+79990000000")
    grant(db, "name", used_at=long, used_by=person, expires_at=long, contact_name="Анна")
    out = audit_retention.run(session_factory())
    assert (out["invites_purged"], out["invite_contacts_cleared"]) == (0, 4)
    seen = {k: (g.contact_name, g.contact_phone, g.note) for k, g in left(db).items()}
    everything = tuple(CONTACT.values())
    assert seen == {"own": (None, None, "с вебинара"), "other": (None, None, None), "fresh": everything,
                    "bare": (None, None, None), "phone": (None, None, None), "name": (None, None, None)}
    assert audit_retention.run(session_factory())["invite_contacts_cleared"] == 0


def test_busy_invite_waits_for_the_next_day(db):
    """Его в эту минуту отправляют заново: уборка не ждет и не удаляет продленное."""
    row = grant(db, "busy", expires_at=now() - 31 * DAY)
    grant(db, "gone", expires_at=now() - 31 * DAY)
    with Session(bind=db.get_bind()) as resend, Session(bind=db.get_bind()) as job:
        resend.execute(update(AccessGrant).where(AccessGrant.id == row).values(expires_at=now() + DAY))
        job.execute(text("SET LOCAL lock_timeout = '2s'"))
        assert client_invites.purge_expired(job) == (1, 0)
        job.commit()
        resend.commit()
    assert set(left(db)) == {"busy"}
