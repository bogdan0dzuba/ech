"""Вызовы создания для исполнителя настройки. Транспорт передается из приложения.

Транспорт обязан запрещать перенаправления, не журналировать токены и проверять
коды ответов. Методы вызываются только после проверки согласия исполнителем.
"""

import re
from dataclasses import dataclass, field

from echo_api.access_setup import Context, SetupError, _site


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

    def metrika(self, context, grant, name):
        _require(grant, context, "metrika:write")
        host = _site(context.site_url)
        data = self.request(
            "POST",
            "https://api-metrika.yandex.net/management/v1/counters",
            {"Authorization": "OAuth " + grant.token},
            {"counter": {"name": name, "site": host}},
        )
        return _id(str((data.get("counter") or {}).get("id") or ""))

    def ga4_property(self, context, grant, account_id, name, timezone, currency):
        _require(grant, context, "https://www.googleapis.com/auth/analytics.edit")
        _site(context.site_url)
        data = self.request(
            "POST",
            "https://analyticsadmin.googleapis.com/v1beta/properties",
            {"Authorization": "Bearer " + grant.token},
            {
                "parent": "accounts/" + _id(account_id),
                "displayName": name,
                "timeZone": timezone,
                "currencyCode": currency,
                "propertyType": "PROPERTY_TYPE_ORDINARY",
            },
        )
        match = re.fullmatch(r"properties/([1-9][0-9]*)", data.get("name") or "")
        if not match:
            raise SetupError("invalid_resource")
        return match.group(1)

    def ga4_stream(self, context, grant, property_id, name):
        _require(grant, context, "https://www.googleapis.com/auth/analytics.edit")
        _site(context.site_url)
        data = self.request(
            "POST",
            "https://analyticsadmin.googleapis.com/v1beta/properties/" + _id(property_id) + "/dataStreams",
            {"Authorization": "Bearer " + grant.token},
            {"type": "WEB_DATA_STREAM", "displayName": name, "webStreamData": {"defaultUri": context.site_url}},
        )
        match = re.fullmatch(r"properties/" + property_id + r"/dataStreams/([1-9][0-9]*)", data.get("name") or "")
        measurement = (data.get("webStreamData") or {}).get("measurementId")
        if not match or not isinstance(measurement, str) or not re.fullmatch(r"G-[A-Z0-9]+", measurement):
            raise SetupError("invalid_resource")
        return measurement
