from urllib.parse import parse_qs, urlsplit

import httpx
import pytest

from echo_api.threads_oauth import ThreadsOAuthError, authorization_url, callback_code, exchange_code

URI = "https://example.com/threads/callback"


def test_authorization_and_state():
    query = parse_qs(urlsplit(authorization_url("123", URI, "nonce")).query)
    assert query["scope"] == ["threads_basic,threads_content_publish"]
    assert query["redirect_uri"] == [URI] and query["state"] == ["nonce"]
    assert callback_code({"state": "nonce", "code": "code"}, "nonce") == "code"
    for params in ({"state": "other", "code": "code"}, {"state": "nonce", "error": "access_denied"}):
        with pytest.raises(ThreadsOAuthError):
            callback_code(params, "nonce")


def test_exchange_once():
    calls = []

    def handler(request):
        calls.append(request)
        assert parse_qs(request.content.decode())["redirect_uri"] == [URI]
        return httpx.Response(200, json={"access_token": "test", "user_id": "456"})

    assert exchange_code("123", "secret", URI, "code", transport=httpx.MockTransport(handler)) == ("test", "456")
    assert len(calls) == 1


@pytest.mark.parametrize("response", [httpx.Response(400, json={"error": "secret"}), httpx.Response(200, json={}),
                                     httpx.ReadTimeout("secret")])
def test_exchange_failure_redacted(response):
    def handler(request):
        if isinstance(response, Exception):
            raise response
        return response

    with pytest.raises(ThreadsOAuthError) as error:
        exchange_code("123", "secret", URI, "code", transport=httpx.MockTransport(handler))
    assert "secret" not in str(error.value)


def test_project_session_expiry_and_replay():
    from urllib.parse import parse_qs, urlsplit

    from echo_api.threads_oauth import finish_flow, start_flow
    from echo_api.yandex_oauth import STATE_TTL

    class Store:
        def __init__(self):
            self.used = set()

        def add(self, nonce, expires):
            pass

        def consume(self, nonce, now, expires):
            if nonce in self.used or now > expires:
                return False
            self.used.add(nonce)
            return True

    project = "00000000-0000-0000-0000-000000000001"
    other = "00000000-0000-0000-0000-000000000002"
    store = Store()
    url, nonce = start_flow("123", URI, project, "owner-session", b"s" * 32, store, 100)
    state = parse_qs(urlsplit(url).query)["state"][0]
    params = {"state": state, "code": "code"}
    for project_id, session, now in ((other, "owner-session", 101), (project, "other-session", 101),
                                      (project, "owner-session", 101 + STATE_TTL)):
        with pytest.raises(ThreadsOAuthError):
            finish_flow(params, nonce, project_id, session, b"s" * 32, store, now)
    # Чужой проект погасил nonce. Повтор не разрешен даже владельцу.
    with pytest.raises(ThreadsOAuthError):
        finish_flow(params, nonce, project, "owner-session", b"s" * 32, store, 102)
    url, nonce = start_flow("123", URI, project, "owner-session", b"s" * 32, store, 100)
    params["state"] = parse_qs(urlsplit(url).query)["state"][0]
    assert finish_flow(params, nonce, project, "owner-session", b"s" * 32, store, 102) == "code"
    with pytest.raises(ThreadsOAuthError):
        finish_flow(params, nonce, project, "owner-session", b"s" * 32, store, 103)


def test_refresh_lifetime_and_failure():
    from echo_api.threads_oauth import refresh_long_token

    calls = []

    def get(path, params):
        calls.append((path, params))
        return 200, {"access_token": "new", "expires_in": 100}

    for now in (1, 200000):
        with pytest.raises(ThreadsOAuthError):
            refresh_long_token("old", 0, 200000, now=now, get=get)
    assert not calls
    assert refresh_long_token("old", 0, 200000, now=90000, get=get) == ("new", 90100)
    assert calls[0][1]["grant_type"] == "th_refresh_token"

    def fail(path, params):
        raise RuntimeError("secret")

    with pytest.raises(ThreadsOAuthError) as error:
        refresh_long_token("old", 0, 200000, now=90000, get=fail)
    assert "secret" not in str(error.value)
