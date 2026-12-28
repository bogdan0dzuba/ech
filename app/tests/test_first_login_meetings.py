"""Два первых входа одного человека в одну и ту же секунду (Issue #916): телефон и компьютер, почта и второй код.
Один и тот же код или одна вкладка дважды сюда не доходят: код и ответ Яндекса одноразовые.

Настоящие две сессии PostgreSQL. Первый вход останавливается перед каждой своей командой, где он держит или вот-вот
возьмет строку, второй идет навстречу. Оба входят в один аккаунт, приглашение срабатывает один раз."""
from datetime import timedelta

import pytest
from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from test_client_invites import _pay, _prepare_paid, boss, box, invite  # noqa: F401
from test_client_seat import H, give, hire, olga  # noqa: F401
from test_person_locks import meet

from echo_api import auth_service, yandex_oauth
from echo_api.config import get_settings
from echo_api.models import AccessGrant, AppUser, Membership, now

MAIL = "shop@mail.ru"
STEPS = (r"FROM access_grant .*FOR UPDATE", r"^INSERT INTO app_user", r"^INSERT INTO client",
         r"^INSERT INTO membership", r"^INSERT INTO consent")
READY = [x for x in STEPS if x != r"^INSERT INTO client"]  # проект уже есть, новый не заводится


def by_mail(s):
    return auth_service.sign_in_email(s, MAIL, get_settings(), offer=True)


def by_yandex(s):
    return auth_service.sign_in(s, yandex_oauth.YandexUser("7007", "shop", "Анна"), get_settings(), offer=True)


def entry(db, login):
    def run():
        with Session(bind=db.get_bind()) as s:
            return login(s).id
    return run


def twice(db, login, step):
    one, two = meet(db, entry(db, login), step, entry(db, login))
    db.expire_all()
    assert one == two
    assert db.scalar(select(func.count()).select_from(Membership).where(Membership.user_id == one)) == 1
    return one


@pytest.mark.parametrize("login", [by_mail, by_yandex])
@pytest.mark.parametrize("step", STEPS)
def test_invited_person_enters_twice_at_once(boss, box, db, login, step):  # noqa: F811
    assert invite(boss, MAIL if login is by_mail else "shop@yandex.ru").status_code == 201
    who = twice(db, login, step)
    assert db.scalar(select(AccessGrant.used_by)) == who


@pytest.mark.parametrize("login", [by_mail, by_yandex])
@pytest.mark.parametrize("step", STEPS[1:])
def test_open_registration_twice_at_once(web, db, monkeypatch, login, step):
    monkeypatch.setenv("ECHO_SIGNUP", "open")
    twice(db, login, step)
    assert db.scalar(select(func.count()).select_from(AppUser)) == 1


@pytest.mark.parametrize("step", READY)
def test_paid_card_twice_at_once(boss, box, db, monkeypatch, step):  # noqa: F811
    monkeypatch.setenv("ECHO_PAID_ACCESS", "enforce")
    cid = _prepare_paid(boss, db)
    _pay(boss, cid)
    assert invite(boss, prepared_client_id=cid).status_code == 201
    who = twice(db, by_mail, step)
    assert str(db.scalar(select(Membership.client_id).where(Membership.user_id == who))) == cid


@pytest.mark.parametrize("step", READY)
def test_cabinet_of_the_employee_twice_at_once(olga, box, db, monkeypatch, step):  # noqa: F811
    monkeypatch.setenv("ECHO_SIGNUP", "allowlist")
    assert give(olga, olga.cid).status_code == 201
    who = twice(db, by_mail, step)
    assert db.scalar(select(Membership.client_id).where(Membership.user_id == who)) == olga.cid


def test_login_of_an_account_and_a_repeated_letter(olga, box, db, monkeypatch):  # noqa: F811
    """Человек завел аккаунт сам и входит, а сотрудник в эту секунду повторяет ему письмо: карточку оба берут раньше
    приглашения."""
    monkeypatch.setenv("ECHO_SIGNUP", "allowlist")
    letter = give(olga, olga.cid).json()["invite_id"]
    db.add(AppUser(email=MAIL, email_verified_at=now(), display_name="Анна"))
    db.execute(update(AccessGrant).values(mail_sent_at=now() - timedelta(hours=1)))
    db.commit()
    who, again = meet(db, entry(db, by_mail), r"^INSERT INTO (membership|audit_log)",
                      lambda: olga.post(f"/api/admin/client-invites/{letter}/resend", headers=H))
    assert (again.status_code, again.json()) == (409, {"error": "already_registered"})
    assert db.scalar(select(Membership.client_id).where(Membership.user_id == who)) == olga.cid


def test_two_ways_in_with_two_invitations(web, db, monkeypatch):
    """Человека позвали и в клиенты, и в администраторы. Вход по почте идет от первого приглашения ко второму, вход
    через Яндекс наоборот: база снимает одного из них, и он повторяет попытку, а не показывает ошибку."""
    monkeypatch.setenv("ECHO_SIGNUP", "open")
    db.add(AppUser(email="shop@yandex.ru", display_name="Анна"))
    db.add_all([AccessGrant(kind=kind, identity="ya:shop", label="shop", expires_at=now() + timedelta(days=1))
                for kind in ("client_invite", "admin_invite")])
    db.commit()
    mail, yandex = meet(
        db, entry(db, lambda s: auth_service.sign_in_email(s, "shop@yandex.ru", get_settings(), offer=True)),
        r"FROM access_grant (?!.*ORDER BY).*FOR UPDATE$", entry(db, by_yandex))
    db.expire_all()
    assert mail != yandex and db.scalar(select(func.count()).select_from(AccessGrant).where(
        AccessGrant.used_at.is_(None))) == 0


def test_our_own_mistake_is_not_hidden_as_a_failed_login(web, db, monkeypatch):
    """Повторяем только встречу двух входов. Поломку базы видно в журнале, а не как «попробуйте позже»."""
    monkeypatch.setenv("ECHO_SIGNUP", "open")
    calls = []

    def broken(s, user, *_):
        calls.append(1)
        s.flush()
        s.execute(update(AppUser).where(AppUser.id == user.id).values(display_name=None))

    monkeypatch.setattr(auth_service, "_record_consents", broken)
    with pytest.raises(IntegrityError):
        entry(db, by_mail)()
    assert calls == [1]


def test_closed_registration_stays_closed(web, db, monkeypatch):
    monkeypatch.setenv("ECHO_SIGNUP", "closed")
    with pytest.raises(auth_service.AuthError, match="signup_closed"):
        entry(db, by_mail)()
    assert db.scalar(select(func.count()).select_from(AppUser)) == 0
