"""План и исполнение настройки. Запись доступна только через явно подключенные порты.

Хранилище журнала должно атомарно резервировать ключи и хранить результаты между
процессами. Порты обязаны проверять принадлежность ресурсов текущему аккаунту.
"""

import json
from dataclasses import dataclass
from hashlib import sha256
from typing import Protocol
from urllib.parse import urlsplit


class SetupError(RuntimeError):
    """Безопасный код ошибки без ответа внешнего сервиса."""


@dataclass(frozen=True)
class Context:
    client_id: str
    site_url: str
    connection_id: str
    revision: str
    settings: tuple[tuple[str, str], ...] = ()


@dataclass(frozen=True)
class Snapshot:
    context: Context
    provider: str
    observed_at: float
    complete: bool
    # None означает неизвестное состояние. Пустой tuple подтверждает отсутствие.
    matching_ids: tuple[str, ...] | None
    installed_ids: tuple[str, ...] | None


@dataclass(frozen=True)
class Operation:
    action: str
    resource_id: str | None = None


@dataclass(frozen=True)
class Plan:
    context: Context
    provider: str
    operations: tuple[Operation, ...]


@dataclass(frozen=True)
class Consent:
    # Создается сервером после проверки владельца и явного выбора действий.
    plan_key: str
    actions: frozenset[str]
    expires_at: float


def _site(value):
    try:
        u = urlsplit(value)
        port = u.port
    except (ValueError, TypeError):
        raise SetupError("invalid_site") from None
    if u.scheme != "https" or not u.hostname or u.username or u.password or port or u.query or u.fragment:
        raise SetupError("invalid_site")
    if u.path not in ("", "/"):
        raise SetupError("invalid_site")
    return u.hostname.lower().encode("idna").decode("ascii")


def plan_setup(snapshot: Snapshot, now: float, max_age: float = 300, *, allow_ga4_creation=False) -> Plan:
    _site(snapshot.context.site_url)
    if not all((snapshot.context.client_id, snapshot.context.connection_id, snapshot.context.revision)):
        raise SetupError("invalid_context")
    if snapshot.provider not in ("metrika", "ga4"):
        raise SetupError("unsupported_provider")
    if not snapshot.complete or not 0 <= now - snapshot.observed_at <= max_age:
        raise SetupError("discovery_stale")
    if snapshot.matching_ids is None or snapshot.installed_ids is None:
        raise SetupError("discovery_unknown")
    ids = tuple(dict.fromkeys(snapshot.matching_ids))
    if len(ids) > 1:
        raise SetupError("ambiguous_resource")
    if not ids:
        if snapshot.provider == "ga4" and not allow_ga4_creation:
            raise SetupError("creation_disabled")
        if snapshot.installed_ids:
            raise SetupError("unresolved_installed_resource")
        ops = (Operation("create"), Operation("install"))
    elif any(i != ids[0] for i in snapshot.installed_ids):
        raise SetupError("conflicting_installation")
    elif ids[0] not in snapshot.installed_ids:
        if snapshot.installed_ids:
            raise SetupError("conflicting_installation")
        ops = (Operation("install", ids[0]),)
    else:
        ops = ()
    return Plan(snapshot.context, snapshot.provider, ops)


def plan_key(plan: Plan) -> str:
    c = plan.context
    body = [
        c.client_id,
        c.site_url,
        c.connection_id,
        c.revision,
        c.settings,
        plan.provider,
        [(op.action, op.resource_id) for op in plan.operations],
    ]
    return sha256(json.dumps(body, ensure_ascii=True, separators=(",", ":")).encode()).hexdigest()


class Journal(Protocol):
    def claim(self, key: str) -> str:
        """Atomically return acquired, done, or uncertain. Never reclaim uncertain."""
        ...

    def record(self, key: str, state: str, result: str | None = None) -> None: ...


_SEAL = object()


class Permit:
    """Краткоживущее разрешение конкретного этапа внутри исполнителя."""

    def __init__(self, seal, plan, action, resource, expires_at):
        if seal is not _SEAL:
            raise SetupError("consent_required")
        self._seal = seal
        self.plan = plan
        self.action = action
        self.resource = resource
        self.expires_at = expires_at
        self.used = False

    def consume(self, context, provider, action, resource, now):
        if (
            self._seal is not _SEAL
            or self.used
            or now >= self.expires_at
            or self.plan.context != context
            or self.plan.provider != provider
            or self.action != action
            or self.resource != resource
        ):
            raise SetupError("consent_required")
        self.used = True


class SetupPort(Protocol):
    def discover(self, context: Context, provider: str) -> Snapshot: ...
    def create(self, context: Context, provider: str, idempotency_key: str, permit: Permit) -> str: ...
    def install(self, context: Context, provider: str, resource_id: str, idempotency_key: str, permit: Permit) -> str:
        """Return opaque backup receipt after conditional installation."""
        ...

    def verify(self, context: Context, provider: str, resource_id: str) -> bool: ...
    def rollback_install(self, context: Context, receipt: str, permit: Permit) -> bool:
        """Restore only if current content still equals the installed version."""
        ...


def execute_setup(
    plan: Plan, consent: Consent, port: SetupPort, journal: Journal, now: float, *, allow_ga4_creation=False
) -> str:
    key = plan_key(plan)
    if (
        consent.plan_key != key
        or now >= consent.expires_at
        or not {o.action for o in plan.operations} <= consent.actions
    ):
        raise SetupError("consent_required")
    if plan.provider == "ga4" and any(o.action == "create" for o in plan.operations) and not allow_ga4_creation:
        raise SetupError("creation_disabled")
    if not plan.operations:
        return "unchanged"
    state = journal.claim(key)
    if state == "done":
        return "already_done"
    if state != "acquired":
        raise SetupError("reconciliation_required")
    receipt = None
    try:
        fresh = port.discover(plan.context, plan.provider)
        if (
            fresh.context != plan.context
            or fresh.provider != plan.provider
            or plan_setup(fresh, now, allow_ga4_creation=allow_ga4_creation) != plan
        ):
            raise SetupError("plan_changed")
        resource = next((o.resource_id for o in plan.operations if o.resource_id), None)
        for op in plan.operations:
            if op.action == "create":
                journal.record(key, "creating")
                permit = Permit(_SEAL, plan, "create", None, consent.expires_at)
                resource = port.create(plan.context, plan.provider, key + ":create", permit)
                if not resource:
                    raise SetupError("invalid_resource")
                journal.record(key, "created", resource)
            elif op.action == "install":
                if not resource:
                    raise SetupError("invalid_resource")
                journal.record(key, "installing", resource)
                permit = Permit(_SEAL, plan, "install", resource, consent.expires_at)
                receipt = port.install(plan.context, plan.provider, resource, key + ":install", permit)
                if not receipt:
                    raise SetupError("backup_required")
                journal.record(key, "installed", receipt)
            else:
                raise SetupError("unsupported_action")
        if not port.verify(plan.context, plan.provider, resource):
            raise SetupError("verification_failed")
        journal.record(key, "done", resource)
        return "done"
    except Exception:
        # A write may have succeeded despite a timeout. Never blindly repeat it.
        restored = False
        if receipt:
            try:
                permit = Permit(_SEAL, plan, "rollback", receipt, consent.expires_at)
                restored = port.rollback_install(plan.context, receipt, permit)
            except Exception:
                pass
        journal.record(key, "rolled_back" if restored else "uncertain")
        raise SetupError("reconciliation_required") from None
