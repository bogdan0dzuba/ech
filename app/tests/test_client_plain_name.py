import pytest
from sqlalchemy import select

from echo_api.domain_names import plain_name
from echo_api.models import Client


@pytest.mark.parametrize(("raw", "shown"), [
    ("https://kuhnimsc.ru/", "kuhnimsc.ru"),
    ("http://www.Trendum.ru", "Trendum.ru"),
    ("www.site.ru/blog/", "site.ru/blog"),
    ("https://xn--e1afmkfd.xn--p1ai/", "пример.рф"),
    ("chuikoff-partners.ru", "chuikoff-partners.ru"),
    ("www.ru", "www.ru"),
    ("Кухни на заказ", "Кухни на заказ"),
    ("ООО «Ромашка» /", "ООО «Ромашка» /"),
    ("v.2.0", "v.2.0"),
    ("Node.js", "Node.js"),
])
def test_plain_name(raw, shown):
    assert plain_name(raw) == shown


def test_stored_address_is_read_plain_and_kept_as_typed(db):
    client = Client(name="https://kuhnimsc.ru/", slug="c-plain001")
    db.add(client)
    db.commit()
    assert db.scalar(select(Client.name).where(Client.id == client.id)) == "kuhnimsc.ru"
    db.expire(client)
    assert client.name == "kuhnimsc.ru"
    assert db.scalar(select(Client.slug).where(Client.name == "https://kuhnimsc.ru/")) == "c-plain001"
