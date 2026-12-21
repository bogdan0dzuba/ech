"""Вход владельца, выбор каналов и отправка через настоящие адаптеры на заглушках."""

from datetime import timedelta
from urllib.parse import parse_qs

import httpx
from helpers import seal_baseline, sign_in
from test_publisher import SECRET, T0, FakeChannel, FakeClock, Platform, imp, pub, publisher, variant
from test_service_publication import activate
from test_tg_autopost import toggle
from test_tg_channel import CHAT, connect, row
from test_tg_channel import bot as bot
from test_threads_connection import configure, fake_graph, start
from test_vk_access import H, begin
from test_vk_access import mock_vk as mock_vk

from echo_api import models, social_autopost_routes, tg_channel, vk_access
from echo_api.models import Brief, Site
from echo_api.publishing.live import LiveSource


def test_owner_connects_channels_and_publishes_once(monkeypatch, db, web, bot, mock_vk):
    sign_in(web)
    monkeypatch.setattr(tg_channel, "now", lambda: T0 - timedelta(seconds=20))
    state = connect(web).json()
    cid = row(db).client_id
    db.add(Site(client_id=cid, url="https://kuhni.ru", engine="wordpress"))
    db.commit()
    seal_baseline(db, cid)
    activate(db, monkeypatch, cid)
    monkeypatch.setattr(tg_channel, "now", lambda: T0 - timedelta(seconds=10))
    assert toggle(web, state["connection_version"], True).json()["autopost_enabled"]
    db.add(Brief(client_id=cid, data={"channels": "tg, vk, dzen, threads"}))
    db.commit()
    configure(monkeypatch)
    fake_graph(monkeypatch)
    assert web.get(vk_access.CALLBACK, params=begin(web)).headers["location"].endswith("?vk=connected")
    assert web.put("/api/connections/vk/group", headers=H, json={"group_id": 55}).json()["status"] == "connected"
    assert (
        web.get("/api/connections/threads/callback", params={"state": start(web), "code": "synthetic-code"})
        .headers["location"]
        .endswith("?threads=connected")
    )
    monkeypatch.setattr(social_autopost_routes, "now", lambda: T0 - timedelta(seconds=5))
    for name in ("vk", "threads"):
        route = f"/api/connections/{name}/autopost"
        assert web.get(route).json()["available"] is False
        monkeypatch.setenv(f"ECHO_{name.upper()}_AUTOPOST", "1")
        data = web.get(route).json()
        assert data["available"] and not data["enabled"], data
        response = web.put(
            route,
            headers=H,
            json={"enabled": True, "target": data["target"], "consent_version": data["consent_version"]},
        )
        assert response.json()["enabled"], response.text
    lead = ("Как выбрать кухню и не ошибиться с размерами? Проверьте длину рабочей поверхности, "
            "глубину шкафов и свободное место для прохода. В статье разбираем расчет на примере.")
    variants = tuple(variant(name, lead + "\n\n{{article_url}}") for name in ("tg", "vk", "threads", "dzen"))
    aid = imp(db, cid, variants=variants).article_id
    platform = Platform()
    tg = LiveSource(SECRET, telegram_transport=bot.transport).get(db, cid, "tg")
    clock = FakeClock()
    live = False
    monkeypatch.setattr(models, "now", clock)
    calls = []

    def reply(self, request, *args, **kwargs):
        host = request.url.host
        if host not in ("api.vk.com", "graph.threads.net", "graph.threads.com"):
            raise AssertionError("неожиданный сетевой запрос")
        path = request.url.path.split("/")[-1]
        calls.append((path, parse_qs(request.content.decode())))
        fixture = {
            "wall.post": {"response": {"post_id": 99}},
            "threads": {"id": "333"},
            "333": {"status": "FINISHED"},
            "threads_publish": {"id": "444"},
            "444": {"permalink": "https://www.threads.com/@test/post/one"},
        }
        return httpx.Response(200, json=fixture[path], request=request)

    monkeypatch.setattr(httpx.Client, "send", reply)
    real = LiveSource(SECRET)

    class Adapters:
        def get(self, db, client_id, channel):
            if channel == "site":
                return FakeChannel(platform)
            if channel == "tg":
                return tg
            return real.get(db, client_id, channel)

    worker = publisher(Adapters(), clock, page_ok=lambda url: live)
    for _ in range(2):
        worker.run_once()
    assert pub(db, aid).status == "published" and not [b for m, b in bot.calls if m == "sendMessage"]
    assert not calls
    live = True
    for _ in range(4):
        clock.advance(hours=1)
        worker.run_once()
    sent = [b for m, b in bot.calls if m == "sendMessage"]
    assert len(sent) == platform.calls == 1, (pub(db, aid, "tg").status, pub(db, aid, "tg").last_reason)
    assert str(sent[0]["chat_id"]) == str(CHAT) and "?utm_source=tg" in sent[0]["text"]
    assert "{{article_url}}" not in sent[0]["text"] and pub(db, aid, "tg").status == "published"
    assert pub(db, aid, "dzen").status == "pending" and pub(db, aid, "dzen").mode == "manual"
    for name in ("vk", "threads"):
        p = pub(db, aid, name)
        assert p.status == "published", (name, p.mode, p.status, p.last_reason, [x[0] for x in calls])
    assert [p for p, _ in calls].count("wall.post") == 1
    assert [p for p, _ in calls].count("threads_publish") == 1
    assert dict(calls)["wall.post"]["owner_id"] == ["-55"]
    assert "utm_source=vk" in dict(calls)["wall.post"]["message"][0]
    assert "utm_source=threads" in dict(calls)["threads"]["text"][0]
