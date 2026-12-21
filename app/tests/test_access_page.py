import re

from echo_api.access_page import page


def test_page_security_headers_and_nonce():
    response = page()
    html = response.body.decode()
    policy = response.headers["content-security-policy"]
    nonce = re.search(r"'nonce-([^']+)'", policy).group(1)
    assert html.count(f'nonce="{nonce}"') == 2
    assert "default-src 'none'" in policy
    assert "frame-ancestors 'none'" in policy
    assert response.headers["cache-control"] == "no-store"
    assert response.headers["referrer-policy"] == "no-referrer"
    assert nonce not in page().body.decode()


def test_page_uses_explicit_action_and_local_requests():
    html = page().body.decode()
    assert "if (fragment) { token = fragment; refresh(); }" in html
    assert "sessionStorage.setItem" in html
    assert "history.replaceState" in html
    assert "request('status'" in html
    assert "request('start'" in html
    assert "request('skip'" in html
    assert "textContent" in html
    assert "innerHTML" not in html
    assert 'src="http' not in html
