"""Чтение Метрики и Вебмастера клиента: только списки счетчиков и сайтов для подключения (права на чтение).

Форматы ответов взяты из документации Яндекса (api-metrika.yandex.net/management/v1/counters,
api.webmaster.yandex.net/v4/user и /v4/user/{id}/hosts) и НЕ проверены на живом аккаунте.
Наружу отдаются только нужные поля, без логинов владельцев и прочих данных.
"""
import http.client
import json
import urllib.error
import urllib.parse
import urllib.request

METRIKA_COUNTERS = "https://api-metrika.yandex.net/management/v1/counters?per_page=100"
METRIKA_PING = "https://api-metrika.yandex.net/management/v1/counters?per_page=1"
WEBMASTER_USER = "https://api.webmaster.yandex.net/v4/user"
WEBMASTER_HOSTS = "https://api.webmaster.yandex.net/v4/user/%s/hosts"
MAX_ITEMS = 100


class ApiError(RuntimeError):
    """code: token_rejected (401, 403: токен отозван или нет прав), unavailable (остальное). Без тел ответов."""

    def __init__(self, code):
        super().__init__(code)
        self.code = code


def _http_get(url, headers):
    req = urllib.request.Request(url, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            return json.load(r)
    except urllib.error.HTTPError as e:
        code = e.code
        e.close()
        raise ApiError("token_rejected" if code in (401, 403) else "unavailable") from None
    except (OSError, ValueError, http.client.HTTPException):
        raise ApiError("unavailable") from None


def host_of(url):
    """Имя сайта без схемы, пути и www: для сравнения счетчика и сайта."""
    value = (url or "").strip().lower()
    if "//" not in value:
        value = "//" + value
    host = urllib.parse.urlsplit(value).hostname or ""
    return host[4:] if host.startswith("www.") else host


class YandexApi:
    def __init__(self, get=_http_get):
        self.get = get

    def _auth(self, token):
        return {"Authorization": "OAuth " + token}

    def metrika_counters(self, token):
        data = self.get(METRIKA_COUNTERS, self._auth(token))
        out = []
        try:
            for c in data["counters"][:MAX_ITEMS]:
                site = (c.get("site2") or {}).get("site") or c.get("site") or ""
                out.append({"id": int(c["id"]), "name": str(c.get("name") or "")[:200], "site": str(site)[:255]})
        except (KeyError, TypeError, ValueError, AttributeError):
            raise ApiError("unavailable") from None
        return out

    def webmaster_hosts(self, token):
        auth = self._auth(token)
        try:
            user_id = int(self.get(WEBMASTER_USER, auth)["user_id"])
            data = self.get(WEBMASTER_HOSTS % user_id, auth)
            out = []
            for h in data["hosts"][:MAX_ITEMS]:
                out.append(
                    {
                        "host_id": str(h["host_id"])[:300],
                        "url": str(h.get("unicode_host_url") or h["ascii_host_url"])[:255],
                        "verified": bool(h.get("verified")),
                    }
                )
        except (KeyError, TypeError, ValueError, AttributeError):
            raise ApiError("unavailable") from None
        return out


    def check(self, token):
        """Жив ли токен для обоих сервисов: самые дешевые запросы чтения (один счетчик Метрики, id в Вебмастере).

        Возвращает "ok", "token_rejected" (хотя бы один сервис ответил 401 или 403) или "unavailable".
        Ответы не разбираются и наружу не отдаются.
        """
        results = []
        for url in (METRIKA_PING, WEBMASTER_USER):
            try:
                self.get(url, self._auth(token))
                results.append("ok")
            except ApiError as e:
                results.append(e.code)
        for worst in ("token_rejected", "unavailable"):
            if worst in results:
                return worst
        return "ok"


def get_api() -> YandexApi:
    return YandexApi()
