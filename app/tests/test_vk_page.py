"""Ссылка на ключи сообщества по его адресу (vk_page): номер из адреса и по короткому имени."""
import threading

import pytest
from sqlalchemy import func, select, update
from test_access_link import H, browser, issue, staff  # noqa: F401
from test_tg_channel import bot  # noqa: F401

from echo_api import crypto, service_hold, vk_page
from echo_api.models import Membership, VkChannelAccess

URL = "https://vk.ru/%s?act=tokens"


@pytest.fixture(autouse=True)
def fresh(monkeypatch):
    monkeypatch.setattr(vk_page, "_recent", {})
    monkeypatch.setattr(vk_page.vk_reader, "_saved_key", lambda: "service-key")


def answer(monkeypatch, found, code=None):
    asked = []

    def call(key, method, params, transport=None, until=None):
        asked.append((method, params))
        return found, code

    monkeypatch.setattr(vk_page.vk_reader, "_call", call)
    return asked


@pytest.mark.parametrize("address,name", [
    ("https://vk.ru/club244657570", "club244657570"), ("m.vk.com/public123", "club123"), ("123", "club123"),
    (" https://www.vk.com/event77/?from=x ", "club77"), ("vk.com/kuhni_msk", "kuhni_msk"), ("@kuhni", "kuhni")])
def test_name_from_address(address, name):
    assert vk_page.name_in(address) == name


@pytest.mark.parametrize("address", [
    "", "vk.com", "https://vk.com/", "vk.com/id5", "vk.com/feed", "https://t.me/kanal", "site.ru", "vk.com/a/wall",
    "javascript:alert(1)", "кухни", "vk.com.evil.ru/x", "vk.com/..", "vk.com/kuhni%0a", "0"])
def test_foreign_address_gives_no_link(monkeypatch, address):
    asked = answer(monkeypatch, None)
    assert vk_page.find(address, "p") == {"url": None, "problem": "bad_address"} and asked == []


def test_number_in_address_asks_nothing(monkeypatch):
    asked = answer(monkeypatch, None)
    assert vk_page.find("vk.com/club5", "p") == {"url": URL % "club5", "problem": None} and asked == []


def test_short_name_gets_number(monkeypatch):
    asked = answer(monkeypatch, {"groups": [{"id": 244657570}]})
    assert vk_page.find("vk.com/lida", "p") == {"url": URL % "club244657570", "problem": None}
    assert asked == [("groups.getById", {"group_id": "lida"})]


@pytest.mark.parametrize("found,code", [(None, 100), (None, 125), ({"groups": []}, None)])
def test_no_such_community(monkeypatch, found, code):
    answer(monkeypatch, found, code)
    assert vk_page.find("vk.com/ivan", "p") == {"url": None, "problem": "not_group"}


@pytest.mark.parametrize("found,code", [
    (None, 0), (None, 5), (None, 6), ("?", None), ({"groups": [{"id": "1"}]}, None), ({"groups": [None]}, None),
    ({"groups": [{"id": 0}]}, None), ({"groups": [{"id": -5}]}, None), ({"groups": [{"id": 2**53}]}, None)])
def test_unknown_number_gives_no_guessed_link(monkeypatch, found, code):
    answer(monkeypatch, found, code)
    assert vk_page.find("vk.com/kuhni", "p") == {"url": None, "problem": "unknown"}


def test_without_service_key_no_link(monkeypatch):
    monkeypatch.setattr(vk_page.vk_reader, "_saved_key", lambda: None)
    asked = answer(monkeypatch, None)
    assert vk_page.find("vk.com/kuhni", "p")["problem"] == "unknown" and asked == []


def test_one_project_cannot_spend_the_shared_key(monkeypatch):
    asked = answer(monkeypatch, {"groups": [{"id": 7}]})
    got = [vk_page.find("vk.com/kuhni", "p") for _ in range(vk_page.PER_WINDOW + 3)]
    assert len(asked) == vk_page.PER_WINDOW and got[-1] == {"url": None, "problem": "unknown"}
    assert vk_page.find("vk.com/kuhni", "q")["url"] == URL % "club7"


def test_cabinet_and_link_give_the_page_and_save_nothing(monkeypatch, web, db, staff, bot):  # noqa: F811
    answer(monkeypatch, {"groups": [{"id": 9}]})
    link = issue(web, staff)
    body = {"address": "vk.com/kuhni"}
    expected = {"url": URL % "club9", "problem": None}
    assert web.post("/api/connections/vk/page", headers=staff, json=body).json() == expected
    assert browser().post("/access-link/social/vk-page", headers=H, json={"token": link, **body}).json() == expected
    assert browser().post("/api/connections/vk/page", headers=H, json=body).status_code in (401, 403)  # без входа
    dead = browser().post("/access-link/social/vk-page", headers=H, json={"token": "x" * 43, **body})
    assert dead.status_code == 410
    db.rollback()
    assert db.scalar(select(func.count()).select_from(VkChannelAccess)) == 0


def test_unreadable_key_and_busy_service_give_no_link(monkeypatch):
    def broken():
        raise crypto.CryptoError("ключ не читается")

    asked = answer(monkeypatch, {"groups": [{"id": 7}]})
    monkeypatch.setattr(vk_page.vk_reader, "_saved_key", broken)
    assert vk_page.find("vk.com/kuhni", "p")["problem"] == "unknown"
    slots = threading.BoundedSemaphore(1)
    slots.acquire()
    monkeypatch.setattr(vk_page, "_SLOTS", slots)
    assert vk_page.find("vk.com/kuhni", "q")["problem"] == "unknown" and asked == [] and "q" not in vk_page._recent


def test_limit_opens_again_after_a_minute(monkeypatch):
    clock = [1000.0]
    monkeypatch.setattr(vk_page.time, "monotonic", lambda: clock[0])
    asked = answer(monkeypatch, {"groups": [{"id": 7}]})
    for _ in range(vk_page.PER_WINDOW + 1):
        vk_page.find("vk.com/kuhni", "p")
    clock[0] += vk_page.WINDOW
    assert vk_page.find("vk.com/kuhni", "p")["url"] == URL % "club7" and len(asked) == vk_page.PER_WINDOW + 1


def test_only_owner_asks_in_cabinet(monkeypatch, web, db, staff):  # noqa: F811
    asked = answer(monkeypatch, {"groups": [{"id": 9}]})
    db.execute(update(Membership).values(role="member"))
    db.commit()
    refused = web.post("/api/connections/vk/page", headers=staff, json={"address": "vk.com/kuhni"})
    assert refused.status_code == 403 and asked == []


def test_stopped_project_link_does_not_ask(monkeypatch, web, staff, bot):  # noqa: F811
    asked = answer(monkeypatch, {"groups": [{"id": 9}]})
    link = issue(web, staff)
    monkeypatch.setattr(service_hold, "is_held", lambda *args, **kwargs: True)
    held = browser().post("/access-link/social/vk-page", headers=H, json={"token": link, "address": "vk.com/kuhni"})
    assert held.status_code == 409 and held.json() == {"error": "service_hold"} and asked == []
