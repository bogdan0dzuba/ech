"""Вызовы создания для исполнителя настройки. Транспорт передается из приложения.

Транспорт обязан запрещать перенаправления, не журналировать токены и проверять
коды ответов. Методы вызываются только после проверки согласия исполнителем.
"""

import re
import time
from dataclasses import dataclass, field

from echo_api.access_setup import Context, Permit, SetupError, _site


@dataclass(frozen=True)
class Grant:
    context: Context
    token: str = field(repr=False)
    scopes: frozenset[str]


def _require(grant, context, scope):
    if grant.context != context or scope not in grant.scopes or not grant.token:
        raise SetupError("write_scope_required")


def _id(value):
    if not isinstance(value, str) or not re.fullmatch(r"[1-9][0-9]*", value):
        raise SetupError("invalid_resource")
    return value


class CreationApi:
    def __init__(self, request):
        # request(method, url, headers, body) -> decoded JSON; no automatic retries.
        self.request = request

    def metrika(self, context, grant, name, permit=None):
        _require(grant, context, "metrika:write")
        if not isinstance(permit, Permit):
            raise SetupError("consent_required")
        permit.consume(context, "metrika", "create", None, time.time())
        if dict(permit.plan.context.settings).get("name") != name:
            raise SetupError("consent_required")
        host = _site(context.site_url)
        data = self.request(
            "POST",
            "https://api-metrika.yandex.net/management/v1/counters",
            {"Authorization": "OAuth " + grant.token},
            {"counter": {"name": name, "site2": {"site": host}}},
        )
        return _id(str((data.get("counter") or {}).get("id") or ""))

    def ga4_property_payload(self, context, grant, account_id, name, timezone, currency):
        """Подготовка параметров. Запись в Google отключена до отдельного допуска."""
        _require(grant, context, "https://www.googleapis.com/auth/analytics.edit")
        _site(context.site_url)
        return {
            "parent": "accounts/" + _id(account_id),
            "displayName": name,
            "timeZone": timezone,
            "currencyCode": currency,
            "propertyType": "PROPERTY_TYPE_ORDINARY",
        }

    def ga4_stream_payload(self, context, grant, property_id, name):
        _require(grant, context, "https://www.googleapis.com/auth/analytics.edit")
        _site(context.site_url)
        return {
            "parent": "properties/" + _id(property_id),
            "type": "WEB_DATA_STREAM",
            "displayName": name,
            "webStreamData": {"defaultUri": context.site_url},
        }
