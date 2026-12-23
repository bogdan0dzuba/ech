import re
import shutil
import subprocess
from pathlib import Path

import pytest

from echo_api import access_invites, repo_access
from echo_api.access_page import page


def script():
    return re.search(r'<script nonce="[^"]+">(.*?)</script>', page().body.decode(), re.S).group(1)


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


def test_page_never_renders_markup_from_data():
    html = page().body.decode()
    assert "innerHTML" not in html and "textContent" in html
    assert 'src="http' not in html


def test_every_reason_has_words():
    text = script()
    for reason in access_invites.REASONS:
        assert re.search(rf"^\s*{reason}:'", text, re.M), reason


def test_every_github_code_has_words():
    """Коды возврата с GitHub и причины отказа: у каждого свои слова, а не общее «не подключился»."""
    text = script()
    codes = {*repo_access.PERMANENT, "denied", "state_invalid", "oauth_failed", "requested", "updated", "choose",
             "no_repo", "not_this_site", "repo_taken", "no_choice", "superseded", "site_changed", "already_connected",
             "disconnected", "not_offered", "consent_outdated", "consent_required", "network", "busy", "service_hold",
             "invalid_link", "failed"}
    for code in codes:
        assert re.search(rf"^   {code}: '", text, re.M), code


@pytest.mark.skipif(shutil.which("node") is None, reason="нет node")
def test_page_behaviour(tmp_path):
    """Переходы страницы в node без браузера: сценарии в access_page_js.cjs."""
    source = tmp_path / "page.js"
    source.write_text(script(), encoding="utf-8")
    done = subprocess.run(["node", str(Path(__file__).with_name("access_page_js.cjs")), str(source)],
                          capture_output=True, text=True, timeout=30)
    assert done.returncode == 0, done.stderr
    assert "проверены" in done.stdout
