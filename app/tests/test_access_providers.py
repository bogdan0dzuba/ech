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
            "webmaster_host_id": ["old", "new"],
        },
    )
    monkeypatch.setattr(p.connections, "get", lambda *a, **kw: None)
    conn = SimpleNamespace(delegated_domain=None, status="active")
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


def test_mixed_streams_and_retained_selection(monkeypatch):
    api = Mock()
    api.ga4_properties.return_value = [
        {"property_id": "12345", "streams": [{"uri": "https://example.org"}, {"uri": "https://other.org"}]},
        {"property_id": "99999", "streams": [{"uri": "https://example.org"}]},
    ]
    monkeypatch.setattr(p.ga, "GoogleApi", lambda: api)
    monkeypatch.setattr(p.match, "ga4_holder", lambda *a: None)
    result = p._matches("google", "token", "https://example.org", None, {}, {p.g.GA4_SCOPE})
    assert result["ga4_property_id"] == ["99999"]


@pytest.mark.parametrize("old,status", [(123, "active"), (None, "needs_action")])
def test_reject_foreign_selection_and_incomplete_grant(monkeypatch, old, status):
    monkeypatch.setattr(p.g, "exchange_code", lambda *a, **kw: SimpleNamespace(access_token="token", scope=None))
    monkeypatch.setattr(p, "_identity", lambda *a: ("uid", "owner@example.org"))
    monkeypatch.setattr(p.match, "other_projects", lambda *a: {})
    monkeypatch.setattr(p, "_matches", lambda *a: {"ga4_property_id": ["234"]})
    monkeypatch.setattr(p.connections, "get", lambda *a, **kw: None)
    save = Mock(return_value=SimpleNamespace(status=status))
    monkeypatch.setattr(p.connections, "save_tokens", save)
    db = Mock()
    db.scalar.return_value = SimpleNamespace(url="https://example.org", ga4_property_id=old)
    with pytest.raises(p.AccessError):
        p.finish(db, "google", "code", RECIPIENT, "client", "user", "https://example.org")
    assert save.called == (old is None)
    db.flush.assert_not_called()


@pytest.mark.parametrize("method", ["ga4_daily", "ga4_totals"])
def test_domain_filter_even_if_new_stream_appears(method):
    request = Mock(return_value={})
    api = p.ga.GoogleApi(request=request)
    getattr(api, method)("token", "12345", "2026-01-01", "2026-01-02", domain="example.org")
    rule = request.call_args.args[3]["dimensionFilter"]["filter"]
    assert rule["fieldName"] == "hostName"
    assert rule["inListFilter"]["values"] == ["example.org", "www.example.org"]
