"""Сообщество ВКонтакте клиента для анонсов (Issue #1131, docs/VK.md): ключ доступа сообщества.

Владелец создает ключ в своем сообществе (Управление, «Дополнительно», «Работа с API», право «Стена») и вставляет
его в кабинет. Ключ принадлежит ровно одному сообществу и создать его может только администратор, поэтому он сразу и
доказывает владение, и выбирает сообщество. Вход через VK ID права «Стена» не дает, пока ВКонтакте не одобрит
приложение (docs/VK.md).
- Принимается только ключ сообщества с правом «Стена»; непроверенный ключ не сохраняется, прежний доступ остается.
- Ключ хранится зашифрованным (crypto.py, в AAD клиент и сообщество), не попадает в ответы, журналы и исключения.
- Одно сообщество у одного клиента; строка с недействующим ключом уступает тому, кто принес действующий.
- Подключение и есть разрешение на анонсы новых статей (`crosspost.grant`), дальше переключатель.
- Обращения к ВКонтакте из кабинета не чаще раза в CHECK_INTERVAL секунд на клиента и не больше MAX_PARALLEL на процесс.
"""
import re
import threading
import unicodedata
from dataclasses import dataclass
from datetime import timedelta
from typing import Any

import httpx
from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from echo_api import auth_service as svc
from echo_api import crypto, shown_version
from echo_api.models import AuditLog, Client, Site, VkChannelAccess, now
from echo_api.publishing import crosspost
from echo_api.publishing.content import lock_clients
from echo_api.publishing.vk_channel import ACCESS, API_ROOT, API_VERSION
from echo_api.support import ADMIN_ROLES

PROVIDER = "vk"
CHANNEL = "vk"
# версия текста согласия из сборки кабинета (web/src/vkChannel.ts): меняется вместе с текстом, пишется в журнал
CONSENT_VERSION = "2026-12-22.1"
# Открыто всем владельцам проектов после живой проверки (docs/VK.md, решение 1596). False снова
# закроет новые подключения: останутся сотрудники Echo AI и внутренние проекты, подключенные сообщества работают дальше.
OPEN = True
CHECK_INTERVAL = 10
TIMEOUT = 8.0
MAX_PARALLEL = 4
_SLOTS = threading.BoundedSemaphore(MAX_PARALLEL)
_KEY = re.compile(r"[A-Za-z0-9._-]{40,512}")
WALL = 8192  # бит права «Стена» в маске ключа
# отказы, после которых без действия владельца публиковать нельзя (needs_action); остальное временный сбой
PERMANENT = frozenset({"key_invalid", "not_community_key", "no_wall_right"})


def available(user, client: Client) -> bool:
    """Можно ли подключить сообщество сейчас."""
    return OPEN or client.internal or user.platform_role in ADMIN_ROLES


class ConnectError(Exception):
    def __init__(self, code: str, status: int = 422):
        super().__init__(code)
        self.code, self.status = code, status


class Busy(Exception):
    """Слоты проверок заняты: к ВКонтакте не обращались."""


@dataclass(frozen=True)
class Report:
    problem: str | None
    group_id: int | None = None
    group_name: str | None = None
    screen_name: str | None = None


def _clean(value, limit: int) -> str | None:
    """Название от ВКонтакте: без управляющих, невидимых и меняющих направление знаков."""
    if not isinstance(value, str):
        return None
    return "".join(c for c in value if unicodedata.category(c) not in
                   ("Cc", "Cf", "Cs", "Co", "Zl", "Zp"))[:limit].strip() or None


class Checker:
    """Проверка ключа двумя запросами чтения. Тесты подменяют transport."""

    def __init__(self, transport=None):
        self._transport = transport

    def _call(self, client, method: str, token: str):
        """(ответ, None) или (None, причина). Текст ответа и ключ наружу не выходят."""
        try:
            reply = client.post(API_ROOT + method, data={"access_token": token, "v": API_VERSION})
            body = reply.json() if reply.status_code == 200 else None
        except (httpx.HTTPError, ValueError):
            return None, "network"
        if not isinstance(body, dict):
            return None, "network"
        if "error" in body:
            error = body["error"]
            return None, ACCESS.get(error.get("error_code") if isinstance(error, dict) else None, "network")
        return body.get("response"), None

    def check(self, token: str) -> Report:
        if not _SLOTS.acquire(blocking=False):
            raise Busy()
        try:
            with httpx.Client(transport=self._transport, timeout=TIMEOUT, follow_redirects=False,
                              trust_env=False) as client:
                rights, problem = self._call(client, "groups.getTokenPermissions", token)
                if problem is not None:
                    # этот метод работает только с ключом сообщества: отказ в доступе значит, что ключ другого вида
                    return Report("not_community_key" if problem == "no_wall_right" else problem)
                mask = rights.get("mask") if isinstance(rights, dict) else None
                if type(mask) is not int:
                    return Report("network")
                info, problem = self._call(client, "groups.getById", token)
                if problem is not None:
                    return Report(problem)
        finally:
            _SLOTS.release()
        groups = info.get("groups") if isinstance(info, dict) else None
        group = groups[0] if isinstance(groups, list) and len(groups) == 1 and isinstance(groups[0], dict) else {}
        gid = group.get("id")
        if type(gid) is not int or not 0 < gid < 2**53:
            return Report("network")
        return Report(None if mask & WALL else "no_wall_right", gid, _clean(group.get("name"), 256),
                      _clean(group.get("screen_name"), 64))


def get_checker() -> Checker:
    return Checker()


# ---------- строка клиента ----------


def get(db: Session, client_id, lock: bool = False) -> VkChannelAccess | None:
    query = select(VkChannelAccess).where(VkChannelAccess.client_id == client_id)
    if lock:
        query = query.with_for_update().execution_options(populate_existing=True)
    return db.scalar(query)


def _audit(db: Session, client_id, user_id, action: str, role: str = "client", **detail) -> None:
    """Журнал клиента: без ключа и номера сообщества."""
    db.add(AuditLog(client_id=client_id, actor_user_id=user_id, actor_role=role, action=action, detail=detail))


def _allow_call(db: Session, client_id) -> None:
    """Одно обращение к ВКонтакте в CHECK_INTERVAL секунд на клиента; строка клиента заводится пустой (revoked)."""
    if get(db, client_id) is None:
        try:
            with db.begin_nested():
                db.add(VkChannelAccess(client_id=client_id, status="revoked"))
        except IntegrityError:
            pass
    done = db.execute(update(VkChannelAccess).where(
        VkChannelAccess.client_id == client_id,
        (VkChannelAccess.last_check_at.is_(None))
        | (VkChannelAccess.last_check_at < func.now() - timedelta(seconds=CHECK_INTERVAL)))
        .values(last_check_at=func.now())).rowcount
    db.commit()
    if not done:
        raise ConnectError("rate_limited", 429)


def _still_owner(db: Session, client_id, user_id, link_valid=None) -> None:
    """Проект передали другому сотруднику, пока запрос ждал ВКонтакте или блокировку (решение 1263). Вызывать до
    блокировки строк vk_channel, как у tg_channel. link_valid: сообщество подключает клиент по ссылке этого сотрудника
    (access_social), ссылка тоже должна действовать."""
    if not svc.lock_owner(db, user_id, client_id):
        db.rollback()
        raise ConnectError("owner_only", 403)
    if link_valid is not None and not link_valid(db):
        db.rollback()
        raise ConnectError("invalid_link", 410)


def _keep_active(db: Session, row: VkChannelAccess | None, link_valid) -> None:
    """По ссылке работающее сообщество не меняют, для этого есть кабинет."""
    if link_valid is not None and row is not None and row.status == "active":
        db.rollback()
        raise ConnectError("already_connected", 409)


def _has_site(db: Session, client_id) -> None:
    """Разрешение дается для сайта клиента: без него анонсы молча не начнутся."""
    if not db.scalar(select(Site.url).where(Site.client_id == client_id)):
        raise ConnectError("no_site", 409)


def _field(group_id: int) -> str:
    return "group:%d" % group_id


def target(group_id: int) -> str:
    """Площадка разрешения: та же строка, что у адаптера (VkChannel.target)."""
    return "vk:%d" % group_id


_ERASED = {"token_enc": None, "group_id": None, "group_name": None, "screen_name": None}


def _release_stale(db: Session, client_id, group_id: int) -> None:
    """Чужая строка этого сообщества в needs_action (ключ удалили) не держит его вечно: есть новый ключ."""
    others = db.scalars(select(VkChannelAccess).where(
        VkChannelAccess.group_id == group_id, VkChannelAccess.client_id != client_id,
        VkChannelAccess.status == "needs_action")).all()
    if others:
        lock_clients(db, [client_id, *(o.client_id for o in others)])
    for other in others:
        db.execute(update(VkChannelAccess).where(VkChannelAccess.id == other.id).values(
            status="revoked", reason="group_released", revoked_at=now(), updated_at=now(), **_ERASED))
        _audit(db, other.client_id, None, "vk.disconnect", role="system", reason="group_released")
        crosspost.revoke(db, other.client_id, CHANNEL, user_id=None, now=now(), role="system")


def _verdict(checker: Checker, blob: bytes, client_id, group_id: int) -> tuple[str | None, Report | None]:
    """Действует ли сохраненный ключ: (причина или None, ответ ВКонтакте). Нечитаемый у нас ключ не действует."""
    try:
        key = crypto.decrypt(blob, client_id, PROVIDER, _field(group_id))
    except crypto.KeyUnavailable:
        raise
    except crypto.CryptoError:
        return "key_invalid", None
    report = checker.check(key)
    return ("key_invalid" if report.problem is None and report.group_id != group_id else report.problem), report


def _check_holder(db: Session, checker: Checker, client_id, group_id: int) -> None:
    """Сообщество числится за другим клиентом. Его ключ могли удалить, а мы об этом не знаем: проверяем, прежде чем
    отказать тому, кто принес действующий. Сбой сети ничего не меняет. Вызывать без блокировок строк."""
    holder = db.scalar(select(VkChannelAccess).where(
        VkChannelAccess.group_id == group_id, VkChannelAccess.client_id != client_id,
        VkChannelAccess.status == "active"))
    if holder is None:
        return
    holder_id, blob = holder.client_id, holder.token_enc
    db.commit()  # запрос к ВКонтакте идет без открытой транзакции
    problem, _ = _verdict(checker, blob, holder_id, group_id)
    if problem is not None:
        mark_problem(db, holder_id, blob, problem)


def connect(db: Session, checker: Checker, client_id, user_id, key: str, *, consent: bool,
            consent_version: str, link_valid=None) -> VkChannelAccess:
    """Проверить ключ и подключить сообщество, которому он принадлежит. Отказ ничего не меняет. link_valid: ключ дал
    клиент по ссылке сотрудника user_id, в журнале автора нет, есть отметка by_link."""
    if not consent:
        raise ConnectError("consent_required")
    if consent_version != CONSENT_VERSION:
        raise ConnectError("consent_outdated", 409)
    key = (key or "").strip()
    if not _KEY.fullmatch(key):
        raise ConnectError("key_format")
    _has_site(db, client_id)
    _keep_active(db, get(db, client_id), link_valid)
    _allow_call(db, client_id)
    try:
        report = checker.check(key)
        if report.problem is not None:
            raise ConnectError(report.problem, 502 if report.problem == "network" else 422)
        gid = report.group_id
        _check_holder(db, checker, client_id, gid)
    except Busy:
        raise ConnectError("busy", 503) from None
    holders = db.scalars(select(VkChannelAccess.client_id).where(VkChannelAccess.group_id == gid)).all()
    crosspost.lock_change(db, [client_id, *holders], user_id)
    _still_owner(db, client_id, user_id, link_valid)
    by_link: dict[str, Any] = {"by_link": True} if link_valid is not None else {}
    if by_link:
        user_id = None  # разрешение дал клиент по ссылке, а не сотрудник, который ее выпустил
    # свою строку и строку, которая держит сообщество, берем в порядке id: встречные подключения не ждут друг друга
    db.execute(select(VkChannelAccess.id).where((VkChannelAccess.client_id == client_id)
                                                | (VkChannelAccess.group_id == gid))
               .order_by(VkChannelAccess.id).with_for_update())
    _release_stale(db, client_id, gid)
    if db.scalar(select(VkChannelAccess.id).where(VkChannelAccess.group_id == gid,
                                                  VkChannelAccess.client_id != client_id)) is not None:
        db.rollback()
        raise ConnectError("group_taken", 409)
    row = get(db, client_id, lock=True)
    _keep_active(db, row, link_valid)
    replaced, same = row.status != "revoked", row.group_id == gid
    row.token_enc, row.group_id = crypto.encrypt(key, client_id, PROVIDER, _field(gid)), gid
    row.group_name, row.screen_name = report.group_name, report.screen_name
    row.status, row.reason, row.revoked_at, row.created_by = "active", None, None, user_id
    row.created_at = row.updated_at = row.checked_at = now()
    _audit(db, client_id, user_id, "vk.connect", replaced=replaced, same_group=same, consent_version=consent_version,
           **by_link)
    try:
        crosspost.grant(db, client_id, CHANNEL, target(gid), user_id=user_id, now=now())
        db.commit()
    except IntegrityError:  # два клиента одновременно: последний рубеж, уникальный индекс group_id
        db.rollback()
        raise ConnectError("group_taken", 409) from None
    return row


def recheck(db: Session, checker: Checker, client_id, user_id) -> tuple[VkChannelAccess, str | None]:
    """Кнопка «Проверить»: (строка, временный сбой). Сбой сети статус не меняет."""
    row = get(db, client_id)
    if row is None or row.status == "revoked":
        raise ConnectError("not_connected", 409)
    used, blob, gid = row.id, row.token_enc, row.group_id
    _allow_call(db, client_id)
    try:
        problem, report = _verdict(checker, blob, client_id, gid)
    except Busy:
        raise ConnectError("busy", 503) from None
    values, transient = {"checked_at": now()}, None
    if problem is None:
        values.update(status="active", reason=None, group_name=report.group_name, screen_name=report.screen_name,
                      updated_at=now())
    elif problem in PERMANENT:
        values.update(status="needs_action", reason=problem, updated_at=now())
    else:
        transient = problem
    # пока шла проверка, доступ могли заменить или отключить: тогда итог не о нем
    db.execute(update(VkChannelAccess).where(VkChannelAccess.id == used, VkChannelAccess.token_enc == blob)
               .values(**values))
    _audit(db, client_id, user_id, "vk.check", problem=problem)
    db.commit()
    db.refresh(row)
    return row, transient


def set_autopost(db: Session, client_id, user_id, on: bool) -> VkChannelAccess:
    if on:
        _has_site(db, client_id)
    crosspost.lock_change(db, [client_id], user_id)
    _still_owner(db, client_id, user_id)
    row = get(db, client_id, lock=True)
    if row is None or row.status == "revoked":
        db.rollback()
        raise ConnectError("not_connected", 409)
    if on:
        crosspost.grant(db, client_id, CHANNEL, target(row.group_id), user_id=user_id, now=now())
    else:
        crosspost.revoke(db, client_id, CHANNEL, user_id=user_id, now=now())
    db.commit()
    return row


def revoke(db: Session, client_id, user_id, reason: str = "client", expected: str | None = None) -> bool:
    """Стереть ключ у нас. True, если доступ был. Сам ключ в сообществе удаляет владелец.
    expected: версия с экрана (shown_version); доступ уже другой: Changed, ничего не стерто.
    user_id None: удаление данных клиента (deletion_revoke), владелец не нужен."""
    crosspost.lock_change(db, [client_id], user_id)
    if user_id is not None:
        _still_owner(db, client_id, user_id)
    row = get(db, client_id, lock=True)
    shown_version.check(db, row, expected)
    had = row is not None and row.status != "revoked"
    if had:
        db.execute(update(VkChannelAccess).where(VkChannelAccess.id == row.id).values(
            status="revoked", reason=reason, revoked_at=now(), updated_at=now(), **_ERASED))
        _audit(db, client_id, user_id, "vk.disconnect", reason=reason)
        crosspost.revoke(db, client_id, CHANNEL, user_id=user_id, now=now())
    db.commit()
    return had


# ---------- публикатор и служебное ----------


@dataclass(frozen=True, repr=False)
class Loaded:
    token: str
    group_id: int


def load(row: VkChannelAccess | None) -> Loaded | None:
    """Действующий доступ для публикатора, иначе None (строки ждут). CryptoError и KeyUnavailable идут наружу."""
    if row is None or row.status != "active":
        return None
    return Loaded(crypto.decrypt(row.token_enc, row.client_id, PROVIDER, _field(row.group_id)), row.group_id)


def mark_problem(db: Session, client_id, token_enc: bytes | None, reason: str) -> bool:
    """Ключ больше не дает публиковать: needs_action, если ключ в строке тот же самый."""
    if reason not in PERMANENT:
        return False
    done = db.execute(update(VkChannelAccess).where(
        VkChannelAccess.client_id == client_id, VkChannelAccess.status == "active",
        VkChannelAccess.token_enc == token_enc)
        .values(status="needs_action", reason=reason, updated_at=now())).rowcount
    if done:
        _audit(db, client_id, None, "vk.needs_action", role="system", reason=reason)
    db.commit()
    return bool(done)


def rewrap_all(db: Session) -> tuple[int, int]:
    """После смены TOKEN_ENC_KEY: перешифровать ключи сообществ."""
    rows = select(VkChannelAccess).where(VkChannelAccess.token_enc.is_not(None))
    return crypto.rewrap_rows(db, rows, lambda row: [("token_enc", row.client_id, PROVIDER, _field(row.group_id))])


def view(db: Session, row: VkChannelAccess | None, user, client: Client) -> dict:
    """Для кабинета: ключа в ответе нет никогда."""
    out = {"status": "none", "reason": row.reason if row is not None else None, "consent_version": CONSENT_VERSION,
           "available": available(user, client)}
    if row is not None and row.status != "revoked":
        out.update(status=row.status, version=shown_version.of(row), group=row.group_name,
                   group_url="https://vk.com/club%d" % row.group_id,
                   checked_at=row.checked_at.isoformat() if row.checked_at else None,
                   autopost=crosspost.enabled(db, row.client_id, CHANNEL))
    return out
