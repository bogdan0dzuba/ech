"""Почта в заявке диагностики (echo_api.lead_mail): письмо с отчетом и отдельное согласие на советы и предложения.

Инварианты:
- почта необязательна, хранится зашифрованной и только вместе с заявкой: отзыв, срок, замена заявки ее стирают;
- советы и предложения можно слать, только если человек отметил галочку И нажал кнопку по ссылке из письма;
- открытие ссылки ничего не меняет, чужая и прежняя ссылка чужой адрес не подпишет;
- адреса нет ни в списке заявок, ни в журналах; письмо не уходит на один адрес больше трех раз в сутки.
"""
import hashlib
import pathlib
import re
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select, update
from test_audit_api import Prober, prober, pub, start  # noqa: F401
from test_audit_leads import H, boss, log_rows  # noqa: F401

from echo_api import audit_leads, crypto, lead_mail, mail
from echo_api.models import AuditHit, AuditMail, AuditReport, PlatformSetting

V = lead_mail.MAIL_SINCE
ADDRESS = "Ivan.Petrov@Pochta.example"


class Box:
    def __init__(self):
        self.sent, self.fail = [], None

    def __call__(self, to, subject, text, html=None):
        if self.fail:
            raise self.fail
        self.sent.append((to, subject, text, html))


@pytest.fixture
def box(pub, db, monkeypatch):  # noqa: F811
    db.add(PlatformSetting(key="audit_consent_version", value=V))
    db.commit()
    b = Box()
    monkeypatch.setattr(lead_mail, "send_async", lambda mail_id, key: lead_mail.send_report(mail_id, key, send=b))
    return b


def ask(c, key, address=ADDRESS, news=False, phone="+79990000000", version=V, news_version=lead_mail.NEWS_VERSION):
    body = {"contact": {"kind": "phone", "value": phone}, "consent": {"version": version}}
    if address is not None:
        body["mail"] = {"address": address, "news": news, "news_version": news_version if news else None}
    return c.post("/public/audit/%s/lead" % key, json=body)


def one(db):
    db.expire_all()
    return db.scalars(select(AuditMail)).one()


def links(box):
    return dict(re.findall(r"/mail/news/(confirm|stop)(\?t=[\w-]+)", box.sent[-1][2]))


def test_report_letter_opens_the_full_pdf(pub, db, box, caplog):  # noqa: F811
    key = start(pub).json()["key"]
    r = ask(pub, key)
    assert r.status_code == 200 and r.json()["locked"] is False
    (to, subject, text, html), = box.sent
    assert to == ADDRESS.lower() and "отчет о сайте" in subject and "/mail/news" not in text + html
    path = re.search(r"https?://[^/]+(/public/audit/\S+)", text).group(1)
    assert path.endswith("/pdf?scope=full")
    pdf = pub.get(path)
    assert pdf.status_code == 200 and pdf.content.startswith(b"%PDF")
    item = one(db)
    assert (item.state, lead_mail.news_state(item), lead_mail.address_of(item)) == ("sent", "none", ADDRESS.lower())
    assert b"pochta" not in item.email_enc.lower() and "pochta" not in r.text + caplog.text.lower()
    assert lead_mail.subscribed(db) == []


@pytest.mark.parametrize("address", [None, "", "  "])
def test_mail_is_optional(pub, db, box, address):  # noqa: F811
    assert ask(pub, start(pub).json()["key"], address, news=address is not None).status_code == 200
    assert db.scalars(select(AuditMail)).all() == [] and box.sent == []


@pytest.mark.parametrize("address", [
    "ivan", "a@b", "a@b.ru\nBcc: x@y.ru", "a@b.ru, c@d.ru", "\x00@b.ru", "a" * 250 + "@b.ru"])
def test_bad_address_leaves_no_lead(pub, db, box, address):  # noqa: F811
    r = ask(pub, start(pub).json()["key"], address)
    assert r.status_code == 422
    assert db.scalar(select(AuditReport.lead_at)) is None and box.sent == []


def test_older_consent_does_not_name_mail(pub, db, box):  # noqa: F811
    db.execute(update(PlatformSetting).values(value="2026-12-28"))
    db.commit()
    key = start(pub).json()["key"]
    assert ask(pub, key, version="2026-12-28").json() == {"error": "bad_mail"}
    assert ask(pub, key, None, version="2026-12-28").status_code == 200


@pytest.mark.parametrize("news_version", [None, "", "2026-12-28", "2099-01-01"])
def test_news_needs_the_current_text(pub, db, box, news_version):  # noqa: F811
    r = ask(pub, start(pub).json()["key"], news=True, news_version=news_version)
    assert r.status_code == 409 and r.json() == {"error": "consent_version_mismatch"}
    assert db.scalar(select(AuditReport.lead_at)) is None


def test_news_works_only_after_the_button_in_the_letter(pub, db, box):  # noqa: F811
    assert ask(pub, start(pub).json()["key"], news=True).status_code == 200
    url = "/mail/news/confirm" + links(box)["confirm"]
    assert lead_mail.news_state(one(db)) == "waiting" and lead_mail.subscribed(db) == []
    seen = pub.get(url)  # почтовая служба открывает ссылки сама
    assert seen.status_code == 200 and "Подтвердить" in seen.text and lead_mail.news_state(one(db)) == "waiting"
    assert pub.post(url).status_code == 200 and pub.post(url).status_code == 200
    item = one(db)
    assert lead_mail.news_state(item) == "on" and [x.id for x in lead_mail.subscribed(db)] == [item.id]
    assert [e.action for e in log_rows(db, "audit_mail")] == ["audit_mail.confirm"]
    assert "Отписаться" in pub.get(url).text

    stop = url.replace("confirm", "stop")
    assert "Отписаться от писем" in pub.get(stop).text and lead_mail.news_state(one(db)) == "on"
    assert pub.post(stop, data={"List-Unsubscribe": "One-Click"}).status_code == 200
    assert pub.post(stop).status_code == 200
    assert lead_mail.news_state(one(db)) == "off" and lead_mail.subscribed(db) == []
    assert [e.action for e in log_rows(db, "audit_mail")] == ["audit_mail.confirm", "audit_mail.stop"]
    assert pub.post(url).status_code == 200 and lead_mail.news_state(one(db)) == "on"  # передумал


def test_stop_ends_letters_to_this_address_from_every_lead(pub, db, box):  # noqa: F811
    urls = []
    for i, address in enumerate(("mine@example.ru", "Mine@example.ru", "other@example.ru")):
        ask(pub, start(pub, "site-%d.ru" % i).json()["key"], address, news=True, phone="+7999000000%d" % i)
        urls.append("/mail/news/confirm" + links(box)["confirm"])
        pub.post(urls[-1])

    def now_on():
        db.expire_all()
        return sorted(lead_mail.address_of(x) for x in lead_mail.subscribed(db))

    assert now_on() == ["mine@example.ru", "other@example.ru"]  # две заявки одной почты это одно письмо
    first = urls[0].replace("confirm", "stop")
    assert "Вы отписаны" in pub.post(first).text and now_on() == ["other@example.ru"]
    assert "Вы отписаны" in pub.get(first).text
    assert [e.action for e in log_rows(db, "audit_mail")].count("audit_mail.stop") == 2
    # подписался снова из второго письма: ссылка первого снова предлагает отписку и выполняет ее
    pub.post(urls[1])
    assert now_on() == ["mine@example.ru", "other@example.ru"] and "Отписаться от писем" in pub.get(first).text
    pub.post(first)
    assert now_on() == ["other@example.ru"]


def test_unreadable_address_is_stopped_but_not_promised(pub, db, box):  # noqa: F811
    ask(pub, start(pub).json()["key"], news=True)
    url = "/mail/news/confirm" + links(box)["confirm"]
    pub.post(url)
    db.execute(update(AuditMail).values(email_enc=b"broken"))
    db.commit()
    assert lead_mail.subscribed(db) == []
    assert "По этой заявке писем не будет" in pub.post(url.replace("confirm", "stop")).text
    assert lead_mail.news_state(one(db)) == "off"


def test_limit_counter_does_not_give_the_address_away(pub, db, box):  # noqa: F811
    ask(pub, start(pub).json()["key"])
    hits = db.scalars(select(AuditHit.subject).where(AuditHit.kind == "mail_to")).all()
    plain = {hashlib.sha256(x.encode()).hexdigest() for x in (ADDRESS.lower(), "mail|" + ADDRESS.lower())}
    assert len(hits) == 1 and not plain & set(hits) and "pochta" not in hits[0]


def test_letter_without_news_gives_no_way_to_subscribe(pub, db, box):  # noqa: F811
    ask(pub, start(pub).json()["key"])
    url = lead_mail.link(lead_mail.CONFIRM, one(db).id).split("//", 1)[1]
    assert pub.post(url[url.index("/"):]).status_code == 404 and lead_mail.news_state(one(db)) == "none"


def test_link_of_the_previous_address_does_not_sign_up_the_new_one(pub, db, box):  # noqa: F811
    key = start(pub).json()["key"]
    ask(pub, key, "mine@example.ru", news=True)
    old = "/mail/news/confirm" + links(box)["confirm"]
    assert ask(pub, key, "victim@example.ru", news=True, phone="+79990000001").status_code == 200
    assert pub.post(old).status_code == 404
    item = one(db)
    assert lead_mail.address_of(item) == "victim@example.ru" and lead_mail.news_state(item) == "waiting"


@pytest.mark.parametrize("token", ["", "x", "A" * 43, "я" * 43, "A" * 42 + "=", "A" * 500])
def test_forged_link(pub, box, token):  # noqa: F811
    for path in (lead_mail.CONFIRM, lead_mail.STOP):
        for method in (pub.get, pub.post):
            r = method(path, params={"t": token})
            assert r.status_code == 404 and "Ссылка не сработала" in r.text
            assert r.headers["cache-control"] == "no-store"
            assert "default-src 'none'" in r.headers["content-security-policy"]


def test_replaced_lead_forgets_the_mail(pub, db, box):  # noqa: F811
    key = start(pub).json()["key"]
    ask(pub, key)
    assert ask(pub, key, None, phone="+79990000001").status_code == 200
    db.expire_all()
    assert db.scalars(select(AuditMail)).all() == []


def test_expired_lead_forgets_the_mail_and_its_link(pub, db, box):  # noqa: F811
    ask(pub, start(pub).json()["key"], news=True)
    url = "/mail/news/confirm" + links(box)["confirm"]
    pub.post(url)
    db.execute(update(AuditReport).values(lead_at=datetime.now(UTC) - timedelta(days=366)))
    db.commit()
    assert db.scalars(select(AuditMail)).all() == []  # смена lead_at и есть смена заявки
    stop = url.replace("confirm", "stop")
    assert pub.post(url).status_code == 404
    for r in (pub.get(stop), pub.post(stop)):  # адреса уже нет: не обещаем того, чего не знаем
        assert r.status_code == 200 and "По этой заявке писем не будет" in r.text and "Вы отписаны" not in r.text


@pytest.mark.parametrize("fail,state", [
    (mail.MailRejected("x"), "failed"), (mail.MailDisabled("x"), "failed"), (mail.MailUnreachable("x"), "failed"),
    (mail.MailError("x"), "unknown"), (ValueError("x"), "unknown")])
def test_failed_letter_keeps_the_lead(pub, db, box, fail, state):  # noqa: F811
    box.fail = fail
    r = ask(pub, start(pub).json()["key"])
    assert r.status_code == 200 and r.json()["locked"] is False and one(db).state == state


def test_one_address_gets_three_letters_a_day(pub, db, box, monkeypatch):  # noqa: F811
    for i in range(4):
        assert ask(pub, start(pub, "site-%d.ru" % i).json()["key"], phone="+7999000000%d" % i).status_code == 200
    assert len(box.sent) == 3
    assert sorted(x.state for x in db.scalars(select(AuditMail))) == ["limited", "sent", "sent", "sent"]


def test_all_letters_together_stay_within_the_free_quota(pub, db, box, monkeypatch):  # noqa: F811
    assert max(n for period, n in lead_mail.LIMIT_ALL if period == 86400) * 31 <= 1300
    monkeypatch.setattr(lead_mail, "LIMIT_ALL", ((86400, 1),))
    for i in range(2):
        ask(pub, start(pub, "site-%d.ru" % i).json()["key"], "a%d@example.ru" % i, phone="+7999000000%d" % i)
    assert len(box.sent) == 1 and sorted(x.state for x in db.scalars(select(AuditMail))) == ["limited", "sent"]


def test_repeat_with_mail_added_sends_the_promised_letter(pub, db, box):  # noqa: F811
    key = start(pub).json()["key"]
    ask(pub, key, None)
    at = db.scalar(select(AuditReport.lead_at))
    assert ask(pub, key).status_code == 200 and len(box.sent) == 1
    assert ask(pub, key).status_code == 200 and len(box.sent) == 1  # то же самое второй раз
    assert ask(pub, key, None).status_code == 200 and lead_mail.address_of(one(db)) == ADDRESS.lower()
    assert ask(pub, key, news=True).status_code == 200 and lead_mail.news_state(one(db)) == "waiting"
    old = "/mail/news/confirm" + links(box)["confirm"]
    assert ask(pub, key, "new@example.ru", news=True).status_code == 200
    assert pub.post(old).status_code == 404 and lead_mail.address_of(one(db)) == "new@example.ru"
    db.expire_all()
    assert len(box.sent) == 3 and db.scalar(select(AuditReport.lead_at)) == at  # срок хранения не сдвинулся


def test_subscription_ends_with_the_storage_term(pub, db, box, monkeypatch):  # noqa: F811
    ask(pub, start(pub).json()["key"], news=True)
    url = "/mail/news/confirm" + links(box)["confirm"]
    pub.post(url)
    assert len(lead_mail.subscribed(db)) == 1
    monkeypatch.setattr(audit_leads, "KEEP", timedelta(0))  # срок вышел, а очистка еще не прошла
    assert lead_mail.subscribed(db) == [] and pub.post(url).status_code == 404


def test_staff_sees_the_mask_and_reveals_the_address(boss, pub, db, box):  # noqa: F811
    ask(pub, start(pub).json()["key"], news=True)
    page = boss.get("/api/admin/audit-leads")
    lead = page.json()["items"][0]
    assert lead["mail"] == {"masked": "iv***@pochta.example", "report": "sent", "news": "waiting"}
    assert "petrov" not in page.text
    r = boss.post("/api/admin/audit-leads/%s/contact" % lead["id"], headers=H,
                  json={"expected_lead_at": lead["lead_at"]})
    assert r.json()["email"] == ADDRESS.lower()
    assert "pochta" not in str([(e.object_id, e.detail) for e in log_rows(db)])


def test_erase_by_mail_removes_every_lead_of_the_person(boss, pub, db, box):  # noqa: F811
    for i, address in enumerate(("Ivan@example.ru", "ivan@example.ru", "other@example.ru")):
        ask(pub, start(pub, "site-%d.ru" % i).json()["key"], address, phone="+7999000000%d" % i)
    r = boss.post("/api/admin/audit-leads/erase-by-contact", headers=H,
                  json={"kind": "email", "value": " IVAN@example.ru"})
    assert r.status_code == 200 and r.json()["erased"] == 2
    assert lead_mail.address_of(one(db)) == "other@example.ru"
    assert db.scalars(select(AuditReport.host).where(AuditReport.lead_at.is_not(None))).all() == ["site-2.ru"]


def stop_mail(boss, email):  # noqa: F811
    return boss.post("/api/admin/audit-leads/stop-mail", headers=H, json={"email": email})


def test_staff_stops_letters_and_keeps_the_leads(boss, pub, db, box):  # noqa: F811
    """Отказ письмом на info@: выключены подтвержденная и еще не подтвержденная заявки этой почты, чужая на месте."""
    for i, address in enumerate((ADDRESS, "other@example.ru", ADDRESS, ADDRESS)):
        ask(pub, start(pub, "site-%d.ru" % i).json()["key"], address, news=i < 3, phone="+7999000000%d" % i)
        if i < 2:
            pub.post("/mail/news/confirm" + links(box)["confirm"])
    r = stop_mail(boss, " %s " % ADDRESS.upper())
    assert (r.status_code, r.json()) == (200, {"stopped": 2, "unreadable": 0})
    db.expire_all()
    assert [lead_mail.address_of(x) for x in lead_mail.subscribed(db)] == ["other@example.ru"]
    assert sorted(x["mail"]["news"] for x in boss.get("/api/admin/audit-leads").json()["items"]) == [
        "none", "off", "off", "on"]
    assert stop_mail(boss, ADDRESS).json() == {"stopped": 0, "unreadable": 0}  # повтор безвреден
    entries = [e for e in log_rows(db, "audit_mail") if e.action != "audit_mail.confirm"]
    assert [(e.action, e.object_id, e.detail) for e in entries] == [
        ("audit_mail.stop_by_staff", "", {"count": n, "unreadable": 0}) for n in (2, 0)]
    assert all(e.actor_user_id for e in entries)
    assert "pochta" not in str([(e.object_id, e.detail) for e in log_rows(db)]).lower()


def test_staff_stop_names_what_it_could_not_check(boss, pub, db, box, monkeypatch):  # noqa: F811
    assert (stop_mail(boss, "@ivan").status_code, stop_mail(boss, "@ivan").json()) == (422, {"error": "bad_contact"})
    ask(pub, start(pub).json()["key"], news=True)
    db.execute(update(AuditMail).values(email_enc=b"broken"))
    db.commit()
    assert stop_mail(boss, ADDRESS).json() == {"stopped": 0, "unreadable": 1}

    def no_key(item):
        raise crypto.KeyUnavailable("нет ключа")

    monkeypatch.setattr(lead_mail, "address_of", no_key)
    r = stop_mail(boss, ADDRESS)
    assert (r.status_code, r.json()) == (503, {"error": "key_unavailable"})


def test_letter_after_the_lead_is_gone_is_not_sent(pub, db, box, monkeypatch):  # noqa: F811
    late = []
    monkeypatch.setattr(lead_mail, "send_async", lambda *a: late.append(a))
    ask(pub, start(pub).json()["key"])
    audit_leads.purge_expired(db, days=0)
    lead_mail.send_report(*late[0], send=box)
    assert box.sent == [] and db.scalars(select(AuditMail)).all() == []


def test_site_shows_the_text_versions_the_server_expects():
    site = (pathlib.Path(__file__).resolve().parents[2] / "site" / "consent.mjs").read_text(encoding="utf-8")
    consent, news = re.findall(r"^  version: '([\d-]{10})'", site, re.M)
    assert consent >= lead_mail.MAIL_SINCE and news == lead_mail.NEWS_VERSION
