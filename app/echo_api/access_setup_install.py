"""Подготовка тегов и условная установка через порт CMS с резервированием."""

import re
import time
from hashlib import sha256
from typing import Protocol

from echo_api.access_setup import Context, Permit, SetupError


def digest(content: str) -> str:
    return sha256(content.encode()).hexdigest()


def render_tag(provider: str, resource: str) -> str:
    if provider == "metrika" and re.fullmatch(r"[1-9][0-9]*", resource):
        return (
            f'<script async src="https://mc.yandex.ru/metrika/tag.js"></script>'
            f"<script>window.ym=window.ym||function(){{(window.ym.a=window.ym.a||[]).push(arguments)}};"
            f'window.ym.l=Date.now();ym({resource},"init",{{}});</script>'
        )
    if provider == "ga4" and re.fullmatch(r"G-[A-Z0-9]+", resource):
        return (
            f'<script async src="https://www.googletagmanager.com/gtag/js?id={resource}"></script>'
            f"<script>window.dataLayer=window.dataLayer||[];function gtag(){{dataLayer.push(arguments)}};"
            f'gtag("js",new Date());gtag("config","{resource}");</script>'
        )
    raise SetupError("invalid_resource")


class CmsStore(Protocol):
    def read(self, context: Context) -> str: ...
    def backup(self, context: Context, content: str, installed_hash: str) -> str:
        """Сохранить копию до записи, вернуть защищенную квитанцию."""
        ...

    def compare_swap(self, context: Context, expected_hash: str, content: str) -> bool:
        """Атомарная запись при совпадении версии содержимого."""
        ...

    def backup_read(self, context: Context, receipt: str) -> tuple[str, str]:
        """Вернуть исходное содержимое и хеш установленной версии."""
        ...


class TagInstaller:
    def __init__(self, store: CmsStore):
        self.store = store

    def install(self, context, provider, resource, permit=None):
        if not isinstance(permit, Permit):
            raise SetupError("consent_required")
        permit.consume(context, provider, "install", resource, time.time())
        tag = render_tag(provider, resource)
        original = self.store.read(context)
        # Консервативно остановиться при любых признаках существующего тега.
        patterns = (
            (r"mc\.yandex\.(?:ru|com)/metrika|\bym\s*\(",)
            if provider == "metrika"
            else (r"googletagmanager\.com/(?:gtag/js|gtm\.js)|\bgtag\s*\(",)
        )
        if any(re.search(p, original, re.I) for p in patterns):
            raise SetupError("existing_tag")
        matches = list(re.finditer(r"</head\s*>", original, re.I))
        if len(matches) != 1:
            raise SetupError("unsupported_template")
        pos = matches[0].start()
        updated = original[:pos] + tag + "\n" + original[pos:]
        receipt = self.store.backup(context, original, digest(updated))
        if not receipt:
            raise SetupError("backup_required")
        if not self.store.compare_swap(context, digest(original), updated):
            raise SetupError("site_changed")
        return receipt

    def rollback(self, context, receipt, permit=None):
        if not isinstance(permit, Permit):
            raise SetupError("consent_required")
        permit.consume(context, permit.plan.provider, "rollback", receipt, time.time())
        original, installed_hash = self.store.backup_read(context, receipt)
        return self.store.compare_swap(context, installed_hash, original)
