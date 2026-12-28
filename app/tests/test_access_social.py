"""Соцсети клиента по ссылке сотрудника (access_social): выбор, ВКонтакте и Дзен без входа в кабинет."""
import httpx
import pytest
from sqlalchemy import select, update
from test_access_link import H, browser, cid, issue, seen, staff, status  # noqa: F401
from test_tg_channel import bot  # noqa: F401
from test_vk_access import GROUP, KEY, FakeVk

from echo_api import access_invites, access_social, service_hold, vk_access
from echo_api.main import app
from echo_api.models import AuditLog, ChannelAutopost, Client, Membership, VkChannelAccess

URL = "https://dzen.ru/kuhni"


@pytest.fixture
def fake(monkeypatch):
    monkeypatch.setattr(vk_access, "CHECK_INTERVAL", 0)
    fake = FakeVk()
    app.dependency_overrides[vk_access.get_checker] = lambda: vk_access.Checker(httpx.MockTransport(fake))
    yield fake
    app.dependency_overrides.pop(vk_access.get_checker, None)


@pytest.fixture
def link(web, staff, bot):  # noqa: F811
    return issue(web, staff)


def call(token, path, **body):
    return browser().post("/access-link/social/" + path, headers=H, json={"token": token, **body})


def vk(token, **over):
    return call(token, "vk", **{"key": KEY, "consent": True, "consent_version": vk_access.CONSENT_VERSION, **over})


def refused(resp):
    return resp.status_code, resp.json()["error"]


def group(db, headers):
    db.rollback()
    return db.scalar(select(VkChannelAccess).where(VkChannelAccess.client_id == cid(headers))
                     .execution_options(populate_existing=True))


def test_client_names_his_channels_and_staff_sees_them(web, db, staff, link):  # noqa: F811
    assert seen(browser(), link)["social"] == {"offer": ["tg", "vk", "dzen"], "chosen": None, "vk": {"status": "none"},
                                               "dzen": None}
    assert status(web, staff)["social"]["chosen"] is None
    assert call(link, "choose", channels=["dzen"]).json()["social"]["chosen"] == ["tg", "dzen"]  # Дзен через Telegram
    assert status(web, staff)["social"] == {"chosen": ["tg", "dzen"], "vk": "none", "vk_group": None, "dzen": None}
    assert call(link, "choose", channels=[]).json()["social"]["chosen"] == []  # соцсетей нет: это тоже ответ
    assert seen(browser(), link)["social"]["chosen"] == []
    assert refused(call(link, "choose", channels=["max"])) == (422, "bad_channel")
    logs = db.scalars(select(AuditLog).where(AuditLog.client_id == cid(staff),
                                             AuditLog.action == "social.chosen")).all()
    assert len(logs) == 2 and all(x.actor_user_id is None and x.detail == {"by_link": True} for x in logs)


def test_client_connects_vk_by_link(web, db, staff, link, fake):  # noqa: F811
    done = vk(link)
    assert done.status_code == 200, done.text
    assert done.json()["social"]["vk"]["status"] == "connected" and KEY not in done.text
    row = group(db, staff)
    assert (row.status, row.group_id, row.created_by) == ("active", GROUP, None) and KEY.encode() not in row.token_enc
    allowed = db.get(ChannelAutopost, (cid(staff), "vk"))
    assert allowed.enabled and allowed.updated_by is None
    log = db.scalar(select(AuditLog).where(AuditLog.client_id == cid(staff), AuditLog.action == "vk.connect"))
    assert log.actor_user_id is None and log.detail["by_link"] is True
    assert status(web, staff)["social"]["vk"] == "connected" and status(web, staff)["social"]["vk_group"]
    # работающее сообщество ссылка не меняет, потерянное подключает заново
    assert refused(vk(link)) == (409, "already_connected")
    db.execute(update(VkChannelAccess).values(status="needs_action", reason="key_invalid"))
    db.commit()
    assert seen(browser(), link)["social"]["vk"]["status"] == "lost"
    assert vk(link).status_code == 200 and group(db, staff).status == "active"


def test_vk_refusals_save_nothing(web, db, staff, link, fake, monkeypatch):  # noqa: F811
    assert refused(vk(link, key="short")) == (422, "key_format")
    assert refused(vk(link, consent=False)) == (422, "consent_required")
    assert refused(vk(link, consent_version="old")) == (409, "consent_outdated")
    monkeypatch.setattr(vk_access, "OPEN", False)
    assert refused(vk(link)) == (403, "not_open") and seen(browser(), link)["social"]["offer"] == ["tg", "dzen"]
    assert group(db, staff) is None


def test_client_names_dzen_channel_once(web, db, staff, link):  # noqa: F811
    assert refused(call(link, "dzen", url="https://dzen.ru/a/azIxYV4m3T8yAuua")) == (422, "bad_url")
    assert call(link, "dzen", url="dzen.ru/kuhni/").json()["social"]["dzen"] == URL
    assert call(link, "dzen", url=URL).status_code == 200  # повтор того же адреса
    assert refused(call(link, "dzen", url="https://dzen.ru/drugoy")) == (409, "already_connected")
    assert status(web, staff)["social"]["dzen"] == URL
    assert db.scalar(select(Client.dzen_url).where(Client.id == cid(staff))) == URL


STEPS = [("choose", {"channels": ["vk"]}), ("dzen", {"url": URL}),
         ("vk", {"key": KEY, "consent": True, "consent_version": vk_access.CONSENT_VERSION})]


@pytest.mark.parametrize("spoil", ["revoked", "owner", "held"])
@pytest.mark.parametrize("path,body", STEPS)
def test_dead_link_and_hold_save_nothing(web, db, staff, link, fake, monkeypatch, spoil, path, body):  # noqa: F811
    if spoil == "revoked":
        access_invites.revoke(db, cid(staff))
    elif spoil == "owner":
        db.execute(update(Membership).where(Membership.client_id == cid(staff)).values(role="member"))
    else:
        monkeypatch.setattr(service_hold, "is_held", lambda *a, **k: True)
    db.commit()
    assert refused(call(link, path, **body)) == ((409, "service_hold") if spoil == "held" else (410, "invalid_link"))
    client = db.get(Client, cid(staff), populate_existing=True)
    row = group(db, staff)
    assert (client.social_chosen, client.dzen_url) == (None, None) and (row is None or row.token_enc is None)


@pytest.mark.parametrize("late", ["revoked", "held"])
def test_link_dies_while_vk_answers(web, db, staff, link, fake, monkeypatch, late):  # noqa: F811
    real = vk_access.Checker.check

    def slow(self, token):
        report = real(self, token)
        if late == "held":
            monkeypatch.setattr(service_hold, "is_held", lambda *a, **k: True)
        else:
            assert web.post("/api/access-link/revoke", headers=staff, json={"domain": "example.org"}).status_code == 200
        return report

    monkeypatch.setattr(vk_access.Checker, "check", slow)
    assert refused(vk(link)) == ((409, "service_hold") if late == "held" else (410, "invalid_link"))
    assert group(db, staff).token_enc is None and db.get(ChannelAutopost, (cid(staff), "vk")) is None


@pytest.mark.parametrize("path,body", STEPS[:2])
def test_link_dies_before_the_answer_is_written(web, db, staff, link, monkeypatch, path, body):  # noqa: F811
    real = access_social._open

    def late(session, token):
        opened = real(session, token)
        assert web.post("/api/access-link/revoke", headers=staff, json={"domain": "example.org"}).status_code == 200
        return opened

    monkeypatch.setattr(access_social, "_open", late)
    assert refused(call(link, path, **body)) == (410, "invalid_link")
    client = db.get(Client, cid(staff), populate_existing=True)
    assert (client.social_chosen, client.dzen_url) == (None, None)


def test_group_connected_in_cabinet_while_vk_answers_stays(web, db, staff, link, fake, monkeypatch):  # noqa: F811
    real = vk_access.Checker.check

    def slow(self, token):
        monkeypatch.setattr(vk_access.Checker, "check", real)
        report = real(self, token)
        fake.group = GROUP + 1
        assert web.put("/api/connections/vk", headers=staff, json={
            "key": KEY, "consent": True, "consent_version": vk_access.CONSENT_VERSION}).status_code == 200
        return report

    monkeypatch.setattr(vk_access.Checker, "check", slow)
    assert refused(vk(link)) == (409, "already_connected")
    assert group(db, staff).group_id == GROUP + 1
