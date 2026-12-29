"""Общий вид оповещения команде о клиенте (echo_api.alert_sites): сайт вместо кода проекта, своя ссылка на клиента."""
import uuid
from collections import Counter

import pytest
from sqlalchemy import select
from test_publisher import make_client

from echo_api import alert_sites, alerts, client_stall, hidden_projects, monthly_report, token_health
from echo_api.config import get_settings
from echo_api.database import session_factory
from echo_api.models import Client
from echo_api.publishing import publisher

ORIGIN = "https://app.example.test"
CODE = "c-75d143c2"


@pytest.fixture(autouse=True)
def origin(monkeypatch):
    changed = get_settings().__class__(**{**get_settings().__dict__, "app_origin": ORIGIN + "/"})
    monkeypatch.setattr(alert_sites, "get_settings", lambda: changed)


def card(n=1, **kw):
    return alert_sites.Card(uuid.UUID(int=n), "site%d.ru" % n, [("Что", "Почему")], **kw)


def test_site_instead_of_project_code():
    assert alert_sites.site_name("https://www.Example.ru/blog/x?a=1", CODE) == "example.ru"
    assert alert_sites.site_name("https://xn--e1afmkfd.xn--p1ai/", CODE) == "пример.рф"
    assert [alert_sites.site_name(url, CODE) for url in (None, "", "https://[")] == [CODE] * 3  # сайта нет


def test_link_opens_this_client_and_only_over_https(monkeypatch):
    cid = uuid.uuid4()
    assert alert_sites.client_link(cid) == "%s/admin/clients/%s" % (ORIGIN, cid)
    assert alert_sites.client_link(cid, "/search").endswith("/admin/clients/%s/search" % cid)
    changed = get_settings().__class__(**{**get_settings().__dict__, "app_origin": "http://localhost:5173"})
    monkeypatch.setattr(alert_sites, "get_settings", lambda: changed)
    message = alert_sites.compose("Заголовок", ("А", "Б"), [card()])
    assert "Открыть" not in message + message.rich


def test_each_client_has_own_table_and_link():
    message = alert_sites.compose("Заголовок", ("А", "Б"), [card(1), card(2)], intro=("Что <случилось>",), foot="Низ")
    for n in (1, 2):
        link = "%s/admin/clients/%s" % (ORIGIN, uuid.UUID(int=n))
        assert "\nsite%d.ru\n- Что. Почему.\nОткрыть: %s\n" % (n, link) in message
        assert '<a href="%s">Открыть site%d.ru в кабинете</a>' % (link, n) in message.rich
    assert message.rich.count("<table") == 2 and "Что &lt;случилось&gt;" in message.rich and message.endswith("\nНиз")


def test_long_listing_is_split_and_the_rest_is_counted():
    cards = [alert_sites.Card(uuid.UUID(int=n), "site%d.ru" % n, [("д" * 300,)]) for n in range(25)]
    out = alert_sites.listing("Заголовок", ("А",), cards)
    assert len(out) > 1 and all(len(m) <= alerts.MAX_TEXT for m in out)
    said = "".join(out)
    assert all("\nsite%d.ru\n" % n in said for n in range(20)) and "site20.ru" not in said
    assert "И еще клиентов: 5." in out[0]
    assert Counter(said.count("/admin/clients/%s\n" % uuid.UUID(int=n)) for n in range(20)) == Counter({1: 20})


def test_hidden_project_keeps_its_name_out_of_the_chat(db):
    cid = make_client(db, slug="secret-shop", site="https://secret-shop.ru")
    db.get(Client, cid).hidden = True
    db.commit()
    message = alert_sites.compose("Заголовок", ("А",), [alert_sites.Card(cid, alert_sites.site_names(db, [cid])[cid],
                                                                          [("Что",)])])
    with session_factory()() as other:
        change = hidden_projects.masker(other)
    said = change(str(message)) + change(message.rich)
    assert "secret-shop" not in said and "/admin/clients/%s" % cid in said  # ссылку откроет только суперадмин


@pytest.mark.parametrize("slug", ["admin", "clients", "search"])
def test_hidden_project_named_like_a_part_of_the_link_does_not_break_it(db, slug):
    cid = make_client(db, slug=slug, site="https://secret-shop.ru")
    db.get(Client, cid).hidden = True
    db.commit()
    link = "https://app.example.ru/admin/clients/%s/search" % cid
    with session_factory()() as other:
        change = hidden_projects.masker(other)
    assert change('<a href="%s">secret-shop.ru</a> %s' % (link, slug)) == (
        '<a href="%s">скрытый проект</a> скрытый проект' % link)


def test_stall_and_report_messages_name_the_site(db):
    cid = make_client(db, slug=CODE, site="https://kuhni.ru")
    item = {"client_id": cid, "slug": CODE, "site": "kuhni.ru", "title": "Шаг", "who": "team", "text": "Причина.",
            "age": client_stall.THRESHOLD["team"]}
    stall = client_stall.message([item], 0)
    digest = client_stall.digest_message([{"client_id": str(cid), "slug": CODE, "site_url": "https://kuhni.ru",
                                           "title": "Шаг", "who": "team", "hours": 30}])
    for message in (stall, digest):
        assert "kuhni.ru" in message and CODE not in message + message.rich
        assert "%s/admin/clients/%s" % (ORIGIN, cid) in message and 'href="%s' % ORIGIN in message.rich
    assert db.scalar(select(Client.slug).where(Client.id == cid)) == CODE


def test_monthly_report_failure_names_the_site(db, monkeypatch):
    cid = make_client(db, slug=CODE, site="https://kuhni.ru")
    monkeypatch.setattr(monthly_report, "_candidates", lambda *a: [cid])

    def broken(*_):
        raise RuntimeError("нет чисел")

    monkeypatch.setattr(monthly_report, "plan_client", broken)
    said = []
    assert monthly_report.run(session_factory(), said.append, alert_errors=True)["error"] == 1
    assert len(said) == 1 and "\nkuhni.ru\n- Отчет за месяц: не собран." in said[0]
    assert "%s/admin/clients/%s" % (ORIGIN, cid) in said[0] and CODE not in said[0] + said[0].rich


def test_unreadable_neighbour_address_does_not_break_the_mask(db):
    """Чужой сайт, имя которого IDNA не разбирает (ab--cd.ru принимает форма), не снимает маску со скрытых."""
    cid = make_client(db, slug="secret-shop", site="https://secret-shop.ru")
    db.get(Client, cid).hidden = True
    db.commit()
    make_client(db, slug="odd", site="https://ab--cd.ru", baseline=False)
    with session_factory()() as other:
        change = hidden_projects.masker(other)
    assert change("secret-shop.ru упал") == "скрытый проект упал"
    assert alert_sites.site_name("https://ab--cd.ru/", CODE) == "ab--cd.ru"


def test_publisher_redaction_keeps_table_and_link(monkeypatch):
    sent = []
    monkeypatch.setattr(alerts, "send", lambda text: sent.append(text) or True)
    token = "123456789:" + "A" * 35
    message = alert_sites.compose("Заголовок", ("А",), [alert_sites.Card(uuid.UUID(int=1), "site.ru", [(token,)])],
                                  button=("Открыть", "/admin"))
    assert publisher.telegram_notifier(message) is True
    assert token not in sent[0] + sent[0].rich and "<table" in sent[0].rich and "/admin/clients/" in sent[0].rich
    assert sent[0].button == ("Открыть", "/admin")


def test_site_names_reads_only_the_asked_clients(db):
    one = make_client(db, slug="one", site="https://one.ru")
    make_client(db, slug="two", site="https://two.ru", baseline=False)
    assert alert_sites.site_names(db, [one]) == {one: "one.ru"}


def test_digest_has_no_links_without_https(monkeypatch):
    changed = get_settings().__class__(**{**get_settings().__dict__, "app_origin": "http://localhost:5173"})
    monkeypatch.setattr(alert_sites, "get_settings", lambda: changed)
    message = client_stall.digest_message([{"client_id": "1", "slug": "a", "title": "Шаг", "who": "team", "hours": 30}])
    assert "Открыть:" not in message and "href" not in message.rich


def test_connection_disconnected_by_client_is_marked_without_message(db, monkeypatch):
    """Отметка без сообщения (клиент сам отключил во время прогона): пустая строка от decide не становится карточкой."""
    items = []
    monkeypatch.setattr(token_health, "record", lambda *a: None)
    monkeypatch.setattr(token_health, "decide", lambda *a: ("", None, None, None))
    token_health._note(db, uuid.uuid4(), token_health.Result("ok"), items)
    assert [card for card, _ in items] == [None]
