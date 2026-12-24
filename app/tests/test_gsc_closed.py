"""Одно правило «числа Search Console читать нельзя» (echo_api/site_health.gsc_closed, Issue #1352)."""
from types import SimpleNamespace as N

import pytest

from echo_api import google_oauth as go
from echo_api.site_health import gsc_closed

SITE = N(gsc_site_url="sc-domain:site.example")


@pytest.mark.parametrize("site, status, scopes, code", [
    (SITE, None, "", "not_connected"),
    (SITE, "revoked", go.GSC_SCOPE, "not_connected"),
    (SITE, "needs_action", go.GSC_SCOPE, "action_required"),
    (SITE, "active", "openid", "no_permission"),
    (None, "active", go.GSC_SCOPE, "no_site"),
    (N(gsc_site_url=None), "active", go.GSC_SCOPE, "no_site"),
    (SITE, "active", "openid " + go.GSC_SCOPE, None),
])
def test_reason_by_connection_and_site(site, status, scopes, code):
    conn = None if status is None else N(status=status, scopes=scopes)
    assert gsc_closed(site, conn) == code
