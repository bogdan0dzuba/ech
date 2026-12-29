"""Постоянный секрет ECHO_MARKER_SECRET, ключи повтора и подстановка ссылки в вариант канала (решения 19, 39, 42, 47).

Один секрет на все площадки: маркер WordPress `<!-- ref:<токен> -->` и токен `utm_content` в ссылке варианта канала
считаются одинаково: первые 24 знака hex от HMAC-SHA256(секрет, ключ). Секрет 32 случайных байта в base64url,
создается на сервере один раз (решение 39: secrets.env, зашифрованная копия #18), служба читает его из окружения.
Смена или потеря оставляет уже опубликованные посты в unknown: сверка их не опознает, решает человек.
"""
import base64
import binascii
import hashlib
import hmac
import os
import re
import uuid
from urllib.parse import urlsplit

MIN_SECRET = 32
TOKEN_LEN = 24
ARTICLE_URL_MARK = "{{article_url}}"
# После ссылки допустим только знак препинания перед пробелом или концом текста: продолжить адрес им нельзя.
# То же правило проверяет готовый вариант в scripts/check_articles.py
LINK_START = r"(?<![0-9A-Za-z/._~%?&=:;,+!*@$#-])"  # ссылка не вложена в чужой адрес
LINK_END = r"""(?=[.,;:!?)\]»"'”“’…]*(?:\s|$))"""
_URL_BAD = re.compile(r"[\s\x00-\x1f\x7f\\]")  # обратная косая: браузер читает ее как разделитель пути (WHATWG)


class MarkerSecretMissing(RuntimeError):
    """Нет ECHO_MARKER_SECRET или он короче 32 байт: публикатор не стартует."""


class VariantError(ValueError):
    """Вариант нельзя собрать (нет метки, адрес статьи не на домене клиента): failed без вызова площадки."""


def marker_secret_from_env(env=None) -> bytes:
    raw = (os.environ if env is None else env).get("ECHO_MARKER_SECRET", "").strip()
    try:
        secret = base64.urlsafe_b64decode(raw + "=" * (-len(raw) % 4)) if raw else b""
    except (binascii.Error, ValueError):
        secret = b""
    if len(secret) < MIN_SECRET:
        raise MarkerSecretMissing("ECHO_MARKER_SECRET не задан или короче 32 байт (base64url)")
    return secret


def site_key(client_id, article_id) -> str:
    return "echo-%s-%s" % (uuid.UUID(str(client_id)), uuid.UUID(str(article_id)))


def channel_key(client_id, article_id, channel: str) -> str:
    if channel == "site":
        return site_key(client_id, article_id)
    return "%s-%s" % (site_key(client_id, article_id), channel)


def token(secret: bytes, key: str) -> str:
    """Совпадает с маркером WordPressAdapter._token: один токен на ключ, стабилен между попытками."""
    if not isinstance(secret, bytes) or len(secret) < MIN_SECRET:
        raise MarkerSecretMissing("секрет короче 32 байт")
    return hmac.new(secret, key.encode(), hashlib.sha256).hexdigest()[:TOKEN_LEN]


def _host(url: str) -> str:
    try:
        return (urlsplit(url).hostname or "").lower().rstrip(".")
    except ValueError:
        return ""


def host_belongs(url: str, site_url: str) -> bool:
    """Адрес статьи на сайте клиента или его поддомене (blog.<сайт>): иначе ссылка не уходит в канал."""
    host, site = _host(url), _host(site_url)
    if site.startswith("www."):
        site = site[4:]
    return bool(host and site) and (host == site or host.endswith("." + site))


def article_link(article_url: str, channel: str, tok: str) -> str:
    """Адрес статьи с метками. Адрес без ЧПУ (WordPress `?p=123`) допустим: метки добавляются через `&`."""
    if (not isinstance(article_url, str) or len(article_url) > 400 or _URL_BAD.search(article_url)
            or "#" in article_url or "utm_" in article_url):
        raise VariantError("article_url_invalid")
    parts = urlsplit(article_url)
    if parts.scheme != "https" or not parts.hostname or "@" in parts.netloc or article_url.endswith(("?", "&")):
        raise VariantError("article_url_invalid")
    sep = "&" if parts.query else "?"
    return "%s%sutm_source=%s&utm_medium=social&utm_campaign=echo&utm_content=%s" % (article_url, sep, channel, tok)


def render_variant(body: str, *, article_url: str, site_url: str, key: str, channel: str, secret: bytes) -> str:
    """Подстановка {{article_url}} (раздел 14.6): детерминирована, остальной текст не меняется."""
    if not isinstance(body, str) or body.count(ARTICLE_URL_MARK) != 1:
        raise VariantError("variant_mark_count")
    if not host_belongs(article_url, site_url):
        raise VariantError("article_url_foreign_host")
    return body.replace(ARTICLE_URL_MARK, article_link(article_url, channel, token(secret, key)))


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def post_sha(body_sha256: str, picture_sha256: str | None) -> str:
    """Версия поста, который менял клиент: текст и своя картинка вместе, согласие дается обоим сразу."""
    return body_sha256 if picture_sha256 is None else sha256_text(body_sha256 + "\n" + picture_sha256)
