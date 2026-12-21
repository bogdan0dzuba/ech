"""Делегированное подключение ресурсов сайта. Состояние OAuth проверяет вызывающий маршрут."""

import hmac
import urllib.parse

from sqlalchemy import select

from echo_api import access_invites, connections
from echo_api import google_api as ga
from echo_api import google_oauth as g
from echo_api import resource_match as match
from echo_api import yandex_api as ya
from echo_api import yandex_oauth as y
from echo_api.models import AppUser, Site


class AccessError(y.OAuthError):
    """Подключение не соответствует приглашению."""


def start(provider, state):
    """Адрес OAuth с одноразовым state, созданным и сохраненным маршрутом."""
    if not isinstance(state, str) or not state:
        raise AccessError("Нет state")
    if provider == "yandex":
        params = {
            "response_type": "code",
            "client_id": y._env("YANDEX_CLIENT_ID"),
            "redirect_uri": y.REDIRECT_URI,
            "state": state,
            "scope": " ".join((*y.SCOPES, y.EMAIL_SCOPE)),
            "force_confirm": "yes",
        }
        endpoint = y.AUTHORIZE_URL
    elif provider == "google":
        scopes = g.requested_for(True)
        if not g.configured() or not scopes:
            raise AccessError("Google не настроен")
        params = {
            "response_type": "code",
            "client_id": y._env("GOOGLE_CLIENT_ID"),
            "redirect_uri": g.REDIRECT_URI,
            "state": state,
            "scope": " ".join(("openid", "email", *scopes)),
            "access_type": "offline",
            "prompt": "consent",
            "include_granted_scopes": "false",
        }
        endpoint = g.AUTHORIZE_URL
    else:
        raise AccessError("Неизвестный сервис")
    return endpoint + "?" + urllib.parse.urlencode(params)


def _email(value):
    return y._email_of({"default_email": value})


def _identity(provider, token):
    if provider == "yandex":
        user = y.fetch_user_info(token, get=ya._http_get)
        return user.uid, user.email
    reply = ga._http("GET", "https://openidconnect.googleapis.com/v1/userinfo", {"Authorization": "Bearer " + token})
    uid = reply.get("sub")
    if reply.get("email_verified") is not True or not isinstance(uid, str) or not uid or len(uid) > 64:
        raise AccessError("Google не подтвердил получателя")
    return uid, _email(reply.get("email"))


def exclusive_ga4(prop, domain):
    streams = prop.get("streams")
    return bool(domain and streams) and all(ya.host_of(s.get("uri")) == domain for s in streams)


def _matches(provider, token, site_url, db, others, scopes):
    """Возвращает только ресурсы приглашенного сайта, свободные в других проектах."""
    if not ya.host_of(site_url):
        raise AccessError("Нет домена сайта")
    if provider == "yandex":
        api = ya.YandexApi()
        counters = [
            str(c["id"])
            for c in api.metrika_counters(token)
            if ya.host_of(c.get("site")) == ya.host_of(site_url) and not match.counter_holder(db, others, c)
        ]
        hosts = [
            h["host_id"] for h in api.webmaster_hosts(token) if h.get("verified") and match.webmaster_fits(h, site_url)
        ]
        return {"metrika_counter_id": counters, "webmaster_host_id": hosts}
    if provider == "google":
        api = ga.GoogleApi()
        sites = (
            [
                s["site_url"]
                for s in api.gsc_sites(token)
                if s.get("verified")
                and match.gsc_fits(s, site_url)
                and ya.host_of(s["site_url"].removeprefix("sc-domain:")) == ya.host_of(site_url)
            ]
            if scopes is None or g.GSC_SCOPE in scopes
            else []
        )
        props = (
            [
                p["property_id"]
                for p in api.ga4_properties(token)
                if exclusive_ga4(p, ya.host_of(site_url)) and not match.ga4_holder(db, others, p)
            ]
            if scopes is None or g.GA4_SCOPE in scopes
            else []
        )
        return {"gsc_site_url": sites, "ga4_property_id": props}
    raise AccessError("Неизвестный сервис")


def is_delegated(conn):
    return conn is not None and bool(conn.delegated_domain)


def finish(db, provider, code, expected_email, client_id, user_id, site_url):
    """Проверить получателя и ресурсы, сохранить в текущей транзакции. Commit делает маршрут.

    При отсутствии совпадений ничего не записывает. При нескольких совпадениях
    сохраняет доступ, оставляя выбор ресурса сотруднику.
    """
    expected = expected_email
    if not expected or not code or provider not in connections.PROVIDERS:
        raise AccessError("Неверные данные подключения")
    if provider == "yandex":
        tokens = y.exchange_code(code, required=(*y.BASE_SCOPES, y.EMAIL_SCOPE))
    else:
        tokens = g.exchange_code(code, revoke_missing=False)
    uid, email = _identity(provider, tokens.access_token)
    if not email or not access_invites.email_matches(expected, email):
        raise AccessError("Аккаунт не совпадает с получателем приглашения")

    user = db.get(AppUser, user_id)
    if user is None:
        raise AccessError("Сотрудник не найден")
    others = match.other_projects(db, user, client_id)
    scopes = set(tokens.scope.split()) if tokens.scope is not None else None
    resources = _matches(provider, tokens.access_token, site_url, db, others, scopes)
    if not any(resources.values()):
        return "missing"

    # Проверяем адрес под блокировкой: его могли сменить во время OAuth.
    site = db.scalar(
        select(Site).where(Site.client_id == client_id).with_for_update().execution_options(populate_existing=True)
    )
    if site is None or site.url != site_url:
        raise AccessError("Адрес сайта изменился")
    for field, values in resources.items():
        selected = getattr(site, field, None)
        if selected is not None and str(selected) not in values:
            raise AccessError("Прежний выбор не подтвержден для этого сайта")
    existing = connections.get(db, client_id, lock=True, provider=provider)
    if existing is not None:
        old_uid = existing.provider_uid or ""
        if (old_uid and not hmac.compare_digest(old_uid.encode(), uid.encode())) or (
            not old_uid and existing.status != "revoked"
        ):
            raise AccessError("Подключен другой аккаунт")
    conn = connections.save_tokens(db, client_id, user_id, uid, tokens, provider=provider, commit=False)
    if conn.status != "active":
        raise AccessError("Требуется повторное согласие")
    conn.delegated_domain = ya.host_of(site_url)
    for field, values in resources.items():
        if len(values) == 1 and getattr(site, field) is None:
            value = int(values[0]) if field == "metrika_counter_id" else values[0]
            setattr(site, field, value)
    db.flush()
    return "connected"


def restrict_discovery(conn, site_url, **parts):
    """Учетная запись клиента может обслуживать другие компании. Скрываем и чужие потоки внутри GA4."""
    domain = getattr(conn, "delegated_domain", None)
    if not domain:
        return
    for kind, part in parts.items():
        visible = []
        for item in part["items"]:
            if domain != ya.host_of(site_url) or item.get("fits") is not True:
                continue
            if kind == "metrika" and ya.host_of(item.get("site")) != domain:
                continue
            if kind == "gsc" and ya.host_of(item["site_url"].removeprefix("sc-domain:")) != domain:
                continue
            if kind == "ga4" and not exclusive_ga4(item, domain):
                continue
            if "in_other_project" in item:
                item["in_other_project"] = None
            visible.append(item)
        part["items"] = visible
        if not visible and part["status"] == "ok":
            part["status"] = "none"
