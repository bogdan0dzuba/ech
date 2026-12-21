"""Проверки делегированного OAuth без обращений к провайдерам."""

from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from echo_api import access_providers as p

RECIPIENT = p.access_invites._hash("owner@example.org")


def test_start_uses_registered_redirect(monkeypatch):
    monkeypatch.setenv("YANDEX_CLIENT_ID", "test")
    url = p.start("yandex", "one-time")
    assert p.y.REDIRECT_URI in __import__("urllib.parse", fromlist=["unquote"]).unquote(url)
    assert "login%3Aemail" in url
    with pytest.raises(p.AccessError):
        p.start("unknown", "state")
    with pytest.raises(p.AccessError):
        p.start("yandex", "")


def test_google_requires_verified_email(monkeypatch):
    monkeypatch.setattr(p.ga, "_http", lambda *a: {"sub": "123", "email": "a@example.org"})
    with pytest.raises(p.AccessError):
        p._identity("google", "token")
    monkeypatch.setattr(
        p.ga,
        "_http",
        lambda *a: {
            "sub": "123",
            "email": "A@example.org",
            "email_verified": True,
        },
    )
    assert p._identity("google", "token") == ("123", "a@example.org")


def test_wrong_recipient_never_saves(monkeypatch):
    monkeypatch.setattr(p.y, "exchange_code", lambda *a, **kw: SimpleNamespace(access_token="token"))
    monkeypatch.setattr(p, "_identity", lambda *a: ("uid", "other@example.org"))
    db = Mock()
    with pytest.raises(p.AccessError):
        p.finish(db, "yandex", "code", RECIPIENT, "client", "user", "https://example.org")
    db.flush.assert_not_called()
    db.get.assert_not_called()


def test_missing_does_not_save(monkeypatch):
    monkeypatch.setattr(p.y, "exchange_code", lambda *a, **kw: SimpleNamespace(access_token="token", scope=None))
    monkeypatch.setattr(p, "_identity", lambda *a: ("uid", "owner@example.org"))
    monkeypatch.setattr(p.match, "other_projects", lambda *a: {})
    monkeypatch.setattr(p, "_matches", lambda *a: {"metrika_counter_id": []})
    db = Mock()
    assert p.finish(db, "yandex", "code", RECIPIENT, "client", "user", "https://example.org") == "missing"
    db.flush.assert_not_called()
    db.scalar.assert_not_called()


def test_only_matching_resources_returned(monkeypatch):
    api = Mock()
    api.metrika_counters.return_value = [
        {"id": 1, "site": "example.org"},
        {"id": 2, "site": "other.org"},
    ]
    api.webmaster_hosts.return_value = [
        {"verified": True, "host_id": "a", "url": "https://example.org"},
        {"host_id": "b", "url": "https://other.org"},
    ]
    monkeypatch.setattr(p.ya, "YandexApi", lambda: api)
    monkeypatch.setattr(p.match, "counter_holder", lambda *a: None)
    assert p._matches("yandex", "token", "https://example.org", None, {}, None) == {
        "metrika_counter_id": ["1"],
        "webmaster_host_id": ["a"],
    }


def test_google_partial_consent_does_not_query_unapproved_service(monkeypatch):
    api = Mock()
    api.gsc_sites.return_value = [{"verified": True, "site_url": "sc-domain:example.org"}]
    monkeypatch.setattr(p.ga, "GoogleApi", lambda: api)
    result = p._matches("google", "token", "https://example.org", None, {}, {p.g.GSC_SCOPE})
    assert result == {"gsc_site_url": ["sc-domain:example.org"], "ga4_property_id": []}
    api.ga4_properties.assert_not_called()


def test_finish_preserves_existing_selection_and_uses_transaction(monkeypatch):
    monkeypatch.setattr(p.y, "exchange_code", lambda *a, **kw: SimpleNamespace(access_token="token", scope=None))
    monkeypatch.setattr(p, "_identity", lambda *a: ("uid", "owner@example.org"))
    monkeypatch.setattr(p.match, "other_projects", lambda *a: {})
    monkeypatch.setattr(
        p,
        "_matches",
        lambda *a: {
            "metrika_counter_id": ["123"],
            "webmaster_host_id": ["new"],
        },
    )
    monkeypatch.setattr(p.connections, "get", lambda *a, **kw: None)
    conn = SimpleNamespace(delegated_domain=None)
    save = Mock(return_value=conn)
    monkeypatch.setattr(p.connections, "save_tokens", save)
    site = SimpleNamespace(url="https://example.org", metrika_counter_id=None, webmaster_host_id="old")
    db = Mock()
    db.scalar.return_value = site
    assert p.finish(db, "yandex", "code", RECIPIENT, "client", "user", site.url) == "connected"
    assert site.metrika_counter_id == 123
    assert site.webmaster_host_id == "old"
    assert conn.delegated_domain == "example.org"
    assert save.call_args.kwargs["commit"] is False
    db.commit.assert_not_called()


def test_finish_rejects_different_existing_account(monkeypatch):
    monkeypatch.setattr(p.y, "exchange_code", lambda *a, **kw: SimpleNamespace(access_token="token", scope=None))
    monkeypatch.setattr(p, "_identity", lambda *a: ("uid", "owner@example.org"))
    monkeypatch.setattr(p.match, "other_projects", lambda *a: {})
    monkeypatch.setattr(p, "_matches", lambda *a: {"metrika_counter_id": ["123"]})
    monkeypatch.setattr(p.connections, "get", lambda *a, **kw: SimpleNamespace(provider_uid="other", status="active"))
    save = Mock()
    monkeypatch.setattr(p.connections, "save_tokens", save)
    db = Mock()
    db.scalar.return_value = SimpleNamespace(url="https://example.org")
    with pytest.raises(p.AccessError):
        p.finish(db, "yandex", "code", RECIPIENT, "client", "user", "https://example.org")
    save.assert_not_called()
