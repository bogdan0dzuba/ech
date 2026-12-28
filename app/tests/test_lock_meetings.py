"""Действия, которые брали одни и те же строки в разном порядке (Issue #1514). Каждая встреча задана шагами (`meet`):
в прежнем порядке база отменяла одно из двух, человек видел ошибку 500 или терялась фоновая работа."""
import time
from datetime import UTC, datetime, timedelta

import pytest
from notify_support import make_chat
from sqlalchemy import delete, select, text, update
from sqlalchemy.orm import Session
from test_client_invites import URL as INVITES
from test_client_invites import _pay, _prepare_paid, boss, box, invite  # noqa: F401
from test_client_payments import add, clean, tx  # noqa: F401
from test_person_locks import PUT_SITE, H, act, meet, staff_site
from test_service_package import make_pkg
from test_strategy_next import cycle, deliver, planned, tick, versions, write  # noqa: F401
from test_team_project import enroll

from echo_api import (
    access,
    auth_service,
    client_mail,
    connections,
    google_metrics,
    mfa,
    service_package,
    site_health,
    strategy_service,
    support,
    team_project,
    totp,
    webmaster_queries,
)
from echo_api.config import get_settings
from echo_api.database import session_factory
from echo_api.finance import finance_db
from echo_api.finance.models import ClientPayment, FinTransaction
from echo_api.models import AppUser, Client, Connection, Membership, Site, StrategyTopicSet, UserTotp
from echo_api.notify.sender import Runner

LABEL = "/api/admin/finance/transactions/label"
REPORT_LOCK = r"pg_advisory_xact_lock\(%\(pg_advisory"  # замок сборки отчета: ключ числами, а не hashtext


def connect(db, cid, provider="yandex"):
    db.add(Connection(client_id=cid, provider=provider, provider_uid="", status="active", scopes=""))
    db.commit()


def test_letters_switch_and_handing_the_project_to_the_team(web, db, monkeypatch):
    cid, own = staff_site(web, db, monkeypatch)
    monkeypatch.setattr(mfa, "_clock", lambda: 1_800_000_015.0)
    enroll(web)
    db.execute(update(AppUser).values(email="ivan@example.ru"))
    db.commit()
    letters, team = meet(db, lambda: web.put("/api/notify/mail", json={"on": True}, headers=own),
                         r"^INSERT INTO audit_log",
                         lambda: web.put("/api/projects/team", json={"project_id": str(cid)}, headers=own))
    assert (letters.status_code, team.status_code) == (200, 200), (letters.text, team.text)


def test_letters_switch_and_joining_the_accounts_of_the_person(web, db, monkeypatch):
    cid, own = staff_site(web, db, monkeypatch)
    db.execute(update(AppUser).values(email="ivan@example.ru"))
    db.commit()

    def join(s):  # порядок строк auth_service.link_identity
        s.scalar(select(AppUser.id).with_for_update())
        return s.scalar(select(Client.id).where(Client.id == cid).with_for_update())

    letters, seen = meet(db, lambda: web.put("/api/notify/mail", json={"on": True}, headers=own),
                         r"FROM membership .*FOR UPDATE$", act(db, join))
    assert (letters.status_code, seen) == (200, cid), letters.text


def test_joining_accounts_and_the_collector_of_google_numbers(web, db, monkeypatch):
    """Человек привязывает способ входа аккаунта, где есть сайт, а сборщик в эту секунду пишет его числа Google."""
    cid, _ = staff_site(web, db, monkeypatch)
    connect(db, cid, "google")
    db.execute(update(Site).where(Site.client_id == cid).values(gsc_site_url="sc-domain:shop.ru"))
    db.execute(update(AppUser).values(platform_role="client"))
    db.commit()

    def collect(s):
        assert google_metrics.guard(s, cid, "google_search", "sc-domain:shop.ru")
        return site_health.record_error(s, cid, "google_search", "sc-domain:shop.ru", "error")

    def join(s):
        return auth_service._droppable(s, s.scalar(select(AppUser)))

    assert meet(db, act(db, collect), r"^INSERT INTO site_metric", act(db, join)) == (True, False)


def test_topics_delivery_and_yandex_given_by_the_link(cycle, db, tmp_path):  # noqa: F811
    """Доставка набора держит сайт и ждет подключение, а сохранение доступа по ссылке держит подключение и ждет сайт."""
    cid, _ = cycle
    db.execute(delete(Connection))
    connect(db, cid)
    db.execute(text("DELETE FROM strategy"))  # первый план собирается в транзакции доставки
    db.commit()
    was = len(db.scalars(select(StrategyTopicSet.id)).all())

    def link(s):  # порядок строк access_routes._save
        s.scalar(select(Client.id).where(Client.id == cid).with_for_update(key_share=True))
        connections.get(s, cid, lock=True)
        return s.scalar(select(Site.url).where(Site.client_id == cid).with_for_update())

    def delivery():
        with Session(bind=db.get_bind()) as s:
            deliver(s, tmp_path, cid, ("размеры дверных петель", "выбор дверных ручек"))

    _, url = meet(db, delivery, r"FROM connection .*FOR SHARE$", act(db, link))
    db.expire_all()
    assert url and len(db.scalars(select(StrategyTopicSet.id)).all()) == was + 1


def test_strategy_build_and_starting_the_link_over(cycle, web, db):  # noqa: F811
    """Яндекса еще нет, общей строки у двух действий нет: сборка держит замок отчета, «начать заново» держит сайт."""
    cid, _ = cycle
    db.execute(delete(Connection))
    db.commit()

    def start_over(s):  # порядок строк access_routes.issue
        s.scalar(select(Site.id).where(Site.client_id == cid).with_for_update())
        webmaster_queries.erase(s, cid)

    built, _ = meet(db, lambda: web.post("/api/strategy", headers=H), r"^INSERT INTO strategy ", act(db, start_over))
    assert built.status_code == 201, built.text


def test_erasing_google_and_erasing_yandex_under_the_site_lock(web, db, monkeypatch):
    """Подключения Google нет, остаток данных стирают; передача проекта в это время держит сайт и стирает Яндекс."""
    cid, _ = staff_site(web, db, monkeypatch)  # вход уже подключил Яндекс

    def handoff(s):  # порядок строк project_handoff_routes._locked
        s.scalars(select(Connection).where(Connection.client_id == cid).with_for_update()).all()
        s.scalar(select(Site.id).where(Site.client_id == cid).with_for_update(key_share=True))
        return connections.revoke(s, cid, commit=False)

    assert meet(db, act(db, handoff), REPORT_LOCK,
                act(db, lambda s: connections.revoke(s, cid, provider=connections.GOOGLE))) == (True, False)


@pytest.mark.parametrize("work", ["plan", "letter"])
def test_checking_payments_and_moving_paid_periods(cycle, db, monkeypatch, work):  # noqa: F811
    """Согласование плана и сводка в Telegram держат оплаты до проверки, а начало срока тарифа держит клиента и
    переносит те же оплаты."""
    cid, first = cycle
    write(db, cid, planned(first))
    assert tick(db) == 1
    plan = versions(db, cid)[-1]
    today = service_package.today()
    db.add(ClientPayment(client_id=cid, amount_minor=1, paid_on=today, period_from=today,
                         period_to=today + timedelta(days=70)))
    if service_package.open_package(db, cid) is None:
        make_pkg(db, db.get(Client, cid), today, term=2)
    db.commit()
    monkeypatch.setenv("ECHO_PAID_ACCESS", "enforce")
    version, sha = plan.version, plan.plan_sha

    def start(s):  # порядок строк service_package.lock_package
        s.scalar(select(Client.id).where(Client.id == cid).with_for_update())
        return len(finance_db.start_payments(s, cid, today, today))

    chat = make_chat(db, db.get(Client, cid), kinds=("awaiting",)).id
    letters = Runner(session_factory())
    works = {"plan": act(db, lambda s: strategy_service.approve(s, cid, None, version, sha) is not None),
             "letter": lambda: letters._create_slot(chat, datetime.now(UTC)) or letters.counts["slot_created"] == 1}
    done, moved = meet(db, works[work], r"^(INSERT INTO (audit_log|notify_message)|UPDATE strategy SET)",
                       act(db, start))
    assert (done, moved) == (True, 1)


def paid_period(db, cid):
    """Оплаченный срок: с ECHO_PAID_ACCESS=enforce план можно согласовать."""
    today = service_package.today()
    db.add(ClientPayment(client_id=cid, amount_minor=1, paid_on=today, period_from=today,
                         period_to=today + timedelta(days=70)))
    if service_package.open_package(db, cid) is None:
        make_pkg(db, db.get(Client, cid), today, term=2)


def test_letter_about_the_plan_and_handing_the_project_to_the_team(cycle, db, monkeypatch):  # noqa: F811
    """Письмо «план ждет согласования» держит членство и проверяет оплату, а проект в эту секунду отдают команде."""
    cid, first = cycle
    write(db, cid, planned(first))
    assert tick(db) == 1
    paid_period(db, cid)
    uid = db.scalar(select(Membership.user_id).where(Membership.client_id == cid))
    db.execute(update(AppUser).values(platform_role="client"))  # суперадмин один
    db.execute(update(AppUser).where(AppUser.id == uid).values(email="ivan@example.ru", platform_role="super_admin"))
    db.execute(update(Membership).where(Membership.client_id == cid).values(mail_notify=True))
    db.commit()
    monkeypatch.setenv("ECHO_PAID_ACCESS", "enforce")
    sent = []

    def letter():
        return client_mail._one(session_factory(), lambda *a, **k: sent.append(a), uid, cid, datetime.now(UTC),
                                "https://app.example.ru")

    out = meet(db, letter, r"FROM notify_chat", act(db, lambda s: team_project.assign(s, s.get(AppUser, uid), cid)))
    assert out == ("sent", True) and "план" in sent[0][2].lower()


def test_agreeing_the_plan_and_joining_the_accounts(cycle, db, monkeypatch):  # noqa: F811
    """Клиент согласует план, а в другой вкладке привязывает способ входа аккаунта, где лежит этот проект."""
    cid, first = cycle
    write(db, cid, planned(first))
    assert tick(db) == 1
    plan = versions(db, cid)[-1]
    paid_period(db, cid)
    person = AppUser(yandex_uid="77", yandex_login="ivan", display_name="Иван")
    db.add(person)
    db.commit()
    monkeypatch.setenv("ECHO_PAID_ACCESS", "enforce")
    version, sha, uid = plan.version, plan.plan_sha, person.id

    def join(s):  # порядок строк auth_service.link_identity
        s.scalar(select(AppUser.id).where(AppUser.id == uid).with_for_update())
        return s.scalar(select(Client.id).where(Client.id == cid).with_for_update())

    agreed, joined = meet(db, act(db, lambda s: strategy_service.approve(s, cid, uid, version, sha).version),
                          r"^(INSERT INTO audit_log|UPDATE strategy SET)", act(db, join))
    assert (agreed, joined) == (version, cid)


def test_marking_a_receipt_and_entering_the_payment(web, db, monkeypatch):
    """Операции выписки ставят клиента, а в другой вкладке по ней же вводят его оплату."""
    cid, _ = staff_site(web, db, monkeypatch)
    op = tx(db, None)
    marked, added = meet(db, lambda: web.post(LABEL, json={"ids": [op], "client_id": str(cid), "note": "x"}, headers=H),
                         r"^UPDATE finance.fin_transaction SET|^INSERT INTO platform_audit_log",
                         lambda: add(web, cid, fin_transaction_id=op))
    assert (marked.status_code, added.status_code) == (200, 200), (marked.text, added.text)


def test_linking_a_payment_and_marking_its_receipt(web, db, monkeypatch):
    """Прежняя операция удалена, оплату привязывают к новой, а новую в эту секунду размечают."""
    cid, _ = staff_site(web, db, monkeypatch)
    old, link = tx(db, cid), "/api/admin/finance/payments/%s/link"
    paid = add(web, cid, fin_transaction_id=old).json()["id"]
    db.execute(text("UPDATE finance.fin_transaction SET deleted_at = now()"))
    db.commit()
    op = tx(db, cid)

    def label(s):  # порядок строк ledger_routes.label
        s.execute(select(FinTransaction.id).where(FinTransaction.id == op).with_for_update())
        return len(s.execute(select(ClientPayment.id).where(ClientPayment.client_id == cid).with_for_update()).all())

    linked, seen = meet(db, lambda: web.post(link % paid, json={"transaction_id": op}, headers=H),
                        r"^SELECT finance.fin_transaction.id, .*FOR UPDATE$", act(db, label))
    assert (linked.status_code, seen) == (200, 1), linked.text


def test_new_session_and_ending_the_sessions_of_the_person(web, db, monkeypatch):
    """Вход чистит истекшие сеансы, а снятие роли в эту секунду держит человека и закрывает его сеансы."""
    staff_site(web, db, monkeypatch)
    uid = db.scalar(select(AppUser.id))
    db.execute(text("UPDATE user_session SET expires_at = now() - interval '1 minute'"))
    db.commit()

    def close_all(s):  # порядок строк team_routes.remove_admin
        s.scalar(select(AppUser.id).where(AppUser.id == uid).with_for_update())
        return auth_service.end_user_sessions(s, uid)

    def enter(s):
        return auth_service.create_session(s, s.get(AppUser, uid), get_settings(), method="email")

    raw, closed = meet(db, act(db, enter), r"^INSERT INTO user_session", act(db, close_all))
    assert raw and closed == 1


def test_support_mode_and_inviting_the_same_admin(boss, box, db, monkeypatch):  # noqa: F811
    """Сотрудник открывает кабинет готовой карточки, а в другой вкладке по ошибке приглашает на нее свой адрес."""
    monkeypatch.setenv("ECHO_PAID_ACCESS", "enforce")
    cid = _prepare_paid(boss, db)
    _pay(boss, cid)
    opened, invited = meet(
        db, lambda: boss.post("/api/support/start", json={"client_id": cid, "reason": "вопрос"}, headers=H),
        r"^INSERT INTO support_session", lambda: invite(boss, "ivan@yandex.ru", prepared_client_id=cid))
    assert (opened.status_code, invited.json()) == (200, {"error": "already_registered"}), opened.text


def test_second_project_and_saving_the_first_site(web, db, monkeypatch):
    """Владелец оплаченного проекта заводит второй, а в другой вкладке сохраняет сайт первого."""
    cid, own = staff_site(web, db, monkeypatch)
    today = service_package.today()
    make_pkg(db, db.get(Client, cid), today, term=1)
    db.add(ClientPayment(client_id=cid, amount_minor=1, paid_on=today, period_from=today,
                         period_to=today + timedelta(days=40)))
    db.commit()
    monkeypatch.setenv("ECHO_PAID_ACCESS", "enforce")
    saved, made = meet(db, lambda: web.put("/api/site", json=PUT_SITE, headers=own), r"FROM client .*FOR UPDATE$",
                       lambda: web.post("/api/projects", json={"name": "Второй"}, headers=H))
    assert (saved.status_code, made.status_code) == (200, 201), (saved.text, made.text)


def test_support_mode_and_switching_the_admin_off(web, db, monkeypatch):
    """Админ заходит в кабинет клиента второй раз, а суперадмин в эту секунду отключает его."""
    cid, _ = staff_site(web, db, monkeypatch)
    uid = db.scalar(select(AppUser.id))

    def start(s):
        return support.start_session(s, s.get(AppUser, uid), s.get(Client, cid), "вопрос клиента")

    def switch_off(s):  # порядок строк team_routes._set_disabled
        s.scalar(select(AppUser.id).where(AppUser.id == uid).with_for_update())
        return support.end_open(s, uid)

    assert act(db, start)()
    token, ended = meet(db, act(db, start), r"^INSERT INTO support_session", act(db, switch_off))
    assert token and ended == 1


@pytest.mark.parametrize("path, code", [("verify", "000000"), ("disable", None), ("recovery", None)])
def test_code_of_the_admin_and_resetting_the_application(web, db, monkeypatch, path, code):
    staff_site(web, db, monkeypatch)
    clock = [1_800_000_015.0]
    monkeypatch.setattr(mfa, "_clock", lambda: clock[0])
    secret = enroll(web)
    uid = db.scalar(select(AppUser.id))
    db.execute(update(UserTotp).values(failed_count=mfa.MAX_FAILS - 1))  # следующая ошибка пишет журнал
    db.commit()
    clock[0] += 60
    body = {"code": code or totp.code_at(secret, totp.step_at(clock[0]))} if path != "recovery" else None

    def reset(s):  # порядок строк team_routes.reset_totp
        s.scalar(select(AppUser.id).where(AppUser.id == uid).with_for_update())
        return mfa.reset(s, uid)

    done, _ = meet(db, lambda: web.post("/api/account/totp/" + path, json=body, headers=H),
                   r"^INSERT INTO platform_audit_log", act(db, reset))
    assert done.status_code == (429 if path == "verify" else 200), done.text


def test_repeated_letter_and_a_new_invitation(boss, box, db, monkeypatch):  # noqa: F811
    """Приглашение истекло. В одной вкладке его отправляют снова, в другой выдают новое на тот же адрес."""
    monkeypatch.setenv("ECHO_PAID_ACCESS", "enforce")
    cid = _prepare_paid(boss, db)
    _pay(boss, cid)
    iid = invite(boss, prepared_client_id=cid).json()["item"]["id"]
    db.execute(text("UPDATE access_grant SET expires_at = now() - interval '1 minute', "
                    "mail_sent_at = now() - interval '1 hour'"))
    db.commit()
    again, new = meet(db, lambda: boss.post(f"{INVITES}/{iid}/resend", headers=H), r"^INSERT INTO platform_audit_log",
                      lambda: invite(boss, prepared_client_id=cid))
    assert (again.status_code, new.status_code) == (200, 409), (again.text, new.text)


def test_first_login_and_a_new_invitation(boss, box, db, monkeypatch):  # noqa: F811
    """Человек входит в последнюю секунду срока, а сотрудник выдает той же карточке новое приглашение."""
    monkeypatch.setenv("ECHO_PAID_ACCESS", "enforce")
    cid = _prepare_paid(boss, db)
    _pay(boss, cid)
    assert invite(boss, prepared_client_id=cid).status_code == 201
    db.execute(text("UPDATE access_grant SET expires_at = clock_timestamp() + interval '2 seconds'"))
    db.commit()

    def login():
        with session_factory()() as s:
            return access.registration_target(s, get_settings(), {"email:shop@mail.ru"})[0]

    def renew():
        time.sleep(2.2)
        return invite(boss, prepared_client_id=cid)

    came, new = meet(db, login, r"FROM client WHERE client.id = .*FOR UPDATE$", renew)
    assert (came, new.status_code) == (True, 201), new.text  # впускает уже новое приглашение
